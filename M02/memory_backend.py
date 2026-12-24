"""memory_backend.py - M02.7 a production-minded backend for the memory tool (memory_20250818),
plus context-lifecycle helpers.

* ``DictStore`` / ``SqliteStore``  where memory files live (swap for your object store / table)
* ``LakehouseMemoryTool``          subclass of the SDK's ``BetaAbstractMemoryTool``:
      - the six commands with the documented return strings (view, create, str_replace, insert,
        delete, rename), errors raised as ``ToolError`` -> ``is_error: true``
      - path traversal protection (canonical paths under /memories only; encoded '..' too)
      - per-user/tenant namespace, size caps, secret guard, audit log, expiry
* ``Lifecycle`` / ``choose_lifecycle``  workload profile -> context lifecycle strategy, with reasons
* ``effort_message``               per-message effort change (beta) that keeps the prompt cache
"""
from __future__ import annotations

import re
import sqlite3
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol

from anthropic.lib.tools import BetaAbstractMemoryTool, ToolError

ROOT = "/memories"


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #

class MemoryStore(Protocol):
    def get(self, ns: str, path: str) -> Optional[str]: ...
    def put(self, ns: str, path: str, text: str) -> None: ...
    def remove(self, ns: str, path: str) -> None: ...
    def paths(self, ns: str) -> list[str]: ...
    def touched(self, ns: str) -> dict[str, float]: ...


class DictStore:
    def __init__(self):
        self.data: dict[tuple[str, str], tuple[str, float]] = {}

    def get(self, ns, path):
        v = self.data.get((ns, path))
        if v is None:
            return None
        self.data[(ns, path)] = (v[0], time.time())
        return v[0]

    def put(self, ns, path, text):
        self.data[(ns, path)] = (text, time.time())

    def remove(self, ns, path):
        self.data.pop((ns, path), None)

    def paths(self, ns):
        return sorted(p for n, p in self.data if n == ns)

    def touched(self, ns):
        return {p: t for (n, p), (_, t) in self.data.items() if n == ns}


class SqliteStore:
    """One table: a lakehouse team would point this at a governed table instead."""

    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("create table if not exists memory (ns text, path text, body text, accessed real, "
                        "primary key (ns, path))")

    def get(self, ns, path):
        row = self.db.execute("select body from memory where ns=? and path=?", (ns, path)).fetchone()
        if row:
            self.db.execute("update memory set accessed=? where ns=? and path=?", (time.time(), ns, path))
        return row[0] if row else None

    def put(self, ns, path, text):
        self.db.execute("insert or replace into memory values (?,?,?,?)", (ns, path, text, time.time()))
        self.db.commit()

    def remove(self, ns, path):
        self.db.execute("delete from memory where ns=? and path=?", (ns, path))
        self.db.commit()

    def paths(self, ns):
        return [r[0] for r in self.db.execute("select path from memory where ns=? order by path", (ns,))]

    def touched(self, ns):
        return dict(self.db.execute("select path, accessed from memory where ns=?", (ns,)).fetchall())


# --------------------------------------------------------------------------- #
# The memory tool
# --------------------------------------------------------------------------- #

SECRET_PATTERNS = [r"sk-ant-[A-Za-z0-9_-]{8,}", r"AKIA[0-9A-Z]{16}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
                   r"(?i)\b(password|passwd|secret|api[_-]?key|token)\s*[:=]\s*\S{6,}"]


def _size(n: int) -> str:
    return f"{n / 1024 / 1024:.1f}M" if n >= 1024 * 1024 else f"{max(n, 1) / 1024:.1f}K"


@dataclass
class AuditEntry:
    at: float
    ns: str
    command: str
    path: str
    ok: bool
    detail: str = ""


class LakehouseMemoryTool(BetaAbstractMemoryTool):
    """Memory tool backend with the documented behaviours and the safeguards the docs leave to you."""

    def __init__(self, store: MemoryStore, namespace: str, *, max_file_chars: int = 20_000,
                 max_files: int = 100, view_chars: int = 16_000, overwrite_on_create: bool = True):
        super().__init__()
        self.store, self.ns = store, namespace
        self.max_file_chars, self.max_files, self.view_chars = max_file_chars, max_files, view_chars
        self.overwrite_on_create = overwrite_on_create
        self.audit: list[AuditEntry] = []

    # ---- helpers ------------------------------------------------------------------------------
    def _fail(self, command: str, path: str, msg: str):
        self.audit.append(AuditEntry(time.time(), self.ns, command, path, False, msg))
        raise ToolError(msg)

    def _ok(self, command: str, path: str, msg: str, detail: str = "") -> str:
        self.audit.append(AuditEntry(time.time(), self.ns, command, path, True, detail))
        return msg

    def norm(self, path: Optional[str], command: str = "?") -> str:
        """Canonical path under /memories, or ToolError. Decodes %-encoding (repeatedly) first."""
        raw = path or ""
        for _ in range(3):
            dec = urllib.parse.unquote(raw)
            if dec == raw:
                break
            raw = dec
        if "\x00" in raw or "\\" in raw or any(ord(c) < 32 for c in raw):
            self._fail(command, str(path), f"Error: invalid path {path!r}")
        if not (raw == ROOT or raw.startswith(ROOT + "/")):
            self._fail(command, str(path), f"Error: path must be inside {ROOT}: {path!r}")
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if ".." in parts:
            self._fail(command, str(path), f"Error: path traversal is not allowed: {path!r}")
        return "/" + "/".join(parts)

    def _is_dir(self, p: str) -> bool:
        return p == ROOT or any(k.startswith(p + "/") for k in self.store.paths(self.ns))

    def _guard_text(self, command: str, path: str, text: str) -> None:
        for rx in SECRET_PATTERNS:
            if re.search(rx, text or ""):
                self._fail(command, path, "Error: refusing to store what looks like a credential or secret. "
                                          "Store a reference to where it is kept instead.")
        if len(text or "") > self.max_file_chars:
            self._fail(command, path, f"Error: file would exceed {self.max_file_chars} characters; "
                                      f"summarize or split it.")

    # ---- commands -----------------------------------------------------------------------------
    def view(self, command) -> str:
        p = self.norm(command.path, "view")
        text = self.store.get(self.ns, p)
        if text is not None:
            lines = text.split("\n")
            if text.endswith("\n"):
                lines = lines[:-1]
            rng = getattr(command, "view_range", None)
            start, end = (1, len(lines)) if not rng else (rng[0], len(lines) if rng[1] == -1 else rng[1])
            body = "\n".join(f"{i:>6}\t{lines[i - 1]}" for i in range(max(start, 1), min(end, len(lines)) + 1))
            if len(body) > self.view_chars:
                body = body[: self.view_chars] + "\n[... truncated: use view_range to page ...]"
            return self._ok("view", p, f"Here's the content of {p} with line numbers:\n{body}")
        if self._is_dir(p):
            depth = p.count("/")
            entries = {}
            for k in self.store.paths(self.ns):
                if not k.startswith(p + "/") or any(seg.startswith(".") for seg in k.split("/")):
                    continue
                segs = k.split("/")
                for d in range(depth + 1, min(depth + 2, len(segs) - 1) + 1):       # sub-directories, 2 levels
                    entries.setdefault("/".join(segs[: d + 1]), 0)
                if k.count("/") - depth <= 2:
                    entries[k] = len(self.store.get(self.ns, k) or "")
            total = sum(len(self.store.get(self.ns, k) or "") for k in self.store.paths(self.ns) if k.startswith(p + "/"))
            rows = [f"{_size(total)}\t{p}"] + [f"{_size(n)}\t{k}" for k, n in sorted(entries.items())]
            return self._ok("view", p, f"Here're the files and directories up to 2 levels deep in {p}, "
                                       f"excluding hidden items and node_modules:\n" + "\n".join(rows))
        self._fail("view", p, f"The path {p} does not exist. Please provide a valid path.")

    def create(self, command) -> str:
        p = self.norm(command.path, "create")
        if p == ROOT or self._is_dir(p):
            self._fail("create", p, f"Error: {p} is a directory")
        exists = self.store.get(self.ns, p) is not None
        if exists and not self.overwrite_on_create:
            self._fail("create", p, f"Error: File {p} already exists")
        if not exists and len(self.store.paths(self.ns)) >= self.max_files:
            self._fail("create", p, f"Error: memory holds the maximum of {self.max_files} files; "
                                    f"consolidate or delete files first")
        self._guard_text("create", p, command.file_text)
        self.store.put(self.ns, p, command.file_text)
        return self._ok("create", p, f"File created successfully at: {p}", "overwrite" if exists else "new")

    def str_replace(self, command) -> str:
        p = self.norm(command.path, "str_replace")
        text = self.store.get(self.ns, p)
        if text is None:
            self._fail("str_replace", p, f"Error: The path {p} does not exist. Please provide a valid path.")
        old, new = command.old_str, command.new_str or ""
        n = text.count(old)
        if n == 0:
            self._fail("str_replace", p, f"No replacement was performed, old_str `{old}` did not appear verbatim in {p}.")
        if n > 1:
            lines = [i for i, l in enumerate(text.split("\n"), 1) if old.split("\n")[0] in l]
            self._fail("str_replace", p, f"No replacement was performed. Multiple occurrences of old_str `{old}` "
                                         f"in lines: {lines}. Please ensure it is unique")
        updated = text.replace(old, new, 1)
        self._guard_text("str_replace", p, updated)
        self.store.put(self.ns, p, updated)
        at = updated[: updated.find(new) if new else 0].count("\n") + 1
        snippet = "\n".join(f"{i:>6}\t{l}" for i, l in enumerate(updated.split("\n"), 1) if abs(i - at) <= 2)
        return self._ok("str_replace", p, f"The memory file has been edited.\n{snippet}")

    def insert(self, command) -> str:
        p = self.norm(command.path, "insert")
        text = self.store.get(self.ns, p)
        if text is None:
            self._fail("insert", p, f"Error: The path {p} does not exist")
        lines = text.split("\n")
        k = command.insert_line
        if k < 0 or k > len(lines):
            self._fail("insert", p, f"Error: Invalid `insert_line` parameter: {k}. It should be within the range "
                                    f"of lines of the file: [0, {len(lines)}]")
        lines[k:k] = command.insert_text.rstrip("\n").split("\n")
        updated = "\n".join(lines)
        self._guard_text("insert", p, updated)
        self.store.put(self.ns, p, updated)
        return self._ok("insert", p, f"The file {p} has been edited.")

    def delete(self, command) -> str:
        p = self.norm(command.path, "delete")
        if p == ROOT:
            self._fail("delete", p, f"Error: cannot delete the {ROOT} directory itself")
        victims = [k for k in self.store.paths(self.ns) if k == p or k.startswith(p + "/")]
        if not victims:
            self._fail("delete", p, f"Error: The path {p} does not exist")
        for k in victims:
            self.store.remove(self.ns, k)
        return self._ok("delete", p, f"Successfully deleted {p}", f"{len(victims)} file(s)")

    def rename(self, command) -> str:
        old, new = self.norm(command.old_path, "rename"), self.norm(command.new_path, "rename")
        if old == ROOT:
            self._fail("rename", old, f"Error: cannot rename the {ROOT} directory itself")
        moving = [k for k in self.store.paths(self.ns) if k == old or k.startswith(old + "/")]
        if not moving:
            self._fail("rename", old, f"Error: The path {old} does not exist")
        if self.store.get(self.ns, new) is not None or self._is_dir(new):
            self._fail("rename", old, f"Error: The destination {new} already exists")
        for k in moving:
            self.store.put(self.ns, new + k[len(old):], self.store.get(self.ns, k))
            self.store.remove(self.ns, k)
        return self._ok("rename", old, f"Successfully renamed {old} to {new}")

    def clear_all_memory(self) -> str:
        for k in self.store.paths(self.ns):
            self.store.remove(self.ns, k)
        return self._ok("clear", ROOT, "All memory cleared")

    # ---- operations ---------------------------------------------------------------------------
    def expire(self, max_idle_s: float, now: Optional[float] = None) -> list[str]:
        """Delete files not accessed for max_idle_s seconds (the docs recommend periodic expiry)."""
        now = now or time.time()
        gone = [p for p, t in self.store.touched(self.ns).items() if now - t > max_idle_s]
        for p in gone:
            self.store.remove(self.ns, p)
        return gone

    def dump(self) -> str:
        return "\n".join(f"--- {p}\n{self.store.get(self.ns, p)}" for p in self.store.paths(self.ns))

    def run(self, tool_input: dict) -> tuple[str, bool]:
        """For a manual tool loop: (content, is_error)."""
        try:
            return str(self.call(tool_input)), False
        except ToolError as e:
            return str(e.content if hasattr(e, "content") else e), True


# --------------------------------------------------------------------------- #
# Context lifecycle choice
# --------------------------------------------------------------------------- #

@dataclass
class Workload:
    name: str
    turns_per_session: int                 # model calls in one session / agentic loop
    tool_result_share: float               # share of context that is tool output (0..1)
    must_persist_across_sessions: bool     # facts needed in a LATER session
    needs_full_narrative: bool             # the conversation itself (not only facts) must stay coherent
    peak_context_tokens: int               # without management
    latency_sensitive: bool = False


@dataclass
class Lifecycle:
    strategies: list
    reasons: list = field(default_factory=list)

    def __str__(self) -> str:
        return " + ".join(self.strategies) + "\n    " + "\n    ".join(self.reasons)


def choose_lifecycle(w: Workload, window: int = 1_000_000, comfortable: int = 150_000) -> Lifecycle:
    s, r = [], []
    if w.must_persist_across_sessions:
        s.append("memory tool")
        r.append("facts must survive the session: only memory (or your own store) outlives the context window")
    if w.peak_context_tokens <= comfortable and not w.must_persist_across_sessions:
        return Lifecycle(["none (keep full history, cache it)"],
                         [f"peak {w.peak_context_tokens:,} tokens is comfortable; every lifecycle tool loses something"])
    if w.tool_result_share >= 0.5 and w.peak_context_tokens > comfortable:
        s.insert(0, "context editing (clear old tool results)")
        r.append(f"{w.tool_result_share:.0%} of the context is stale tool output: clearing removes it without "
                 f"summarizing the conversation")
        if "memory tool" not in s:
            s.append("memory tool")
            r.append("record findings before their tool results are cleared, or they are gone")
    if w.needs_full_narrative and w.peak_context_tokens > comfortable:
        s.append("compaction (threshold or on-demand)")
        r.append("the conversation itself must stay coherent past the comfortable size: summarize old turns")
    if w.peak_context_tokens > window:
        r.append(f"peak {w.peak_context_tokens:,} exceeds the {window:,} window: some lifecycle strategy is mandatory")
    if w.latency_sensitive and any("compaction" in x for x in s):
        r.append("compaction adds a summarization step: prefer on-demand compaction between user turns, "
                 "or clearing, on latency-critical paths")
    if not s:
        s.append("fresh session + handoff summary")
        r.append("long but separable work: start each unit fresh from a short structured handoff")
    return Lifecycle(s, r)


def effort_message(level: str) -> dict:
    """Per-message effort (beta mid-conversation-output-config-2026-07-01): append after the latest
    user turn; keeps the prompt cache, unlike changing top-level effort."""
    return {"role": "system", "content": [], "output_config": {"effort": level}}


# --------------------------------------------------------------------------- #
# self-test (offline)
# --------------------------------------------------------------------------- #

def self_test() -> str:
    from types import SimpleNamespace as C

    for store in (DictStore(), SqliteStore()):
        m = LakehouseMemoryTool(store, "team-a", max_files=3)
        call = lambda **kw: m.run(kw)
        assert call(command="view", path="/memories")[0].startswith("Here're the files")
        assert call(command="create", path="/memories/inc/INC-1.md", file_text="row count: 41,382\nversion: 1196\n") == \
            ("File created successfully at: /memories/inc/INC-1.md", False)
        out, err = call(command="view", path="/memories/inc/INC-1.md")
        assert not err and "     1\trow count: 41,382" in out
        listing = call(command="view", path="/memories")[0]
        assert "\t/memories/inc\n" in listing and "\t/memories/inc/INC-1.md" in listing, listing
        assert call(command="str_replace", path="/memories/inc/INC-1.md", old_str="1196", new_str="1195")[0].startswith("The memory file has been edited.")
        assert "1195" in store.get("team-a", "/memories/inc/INC-1.md")
        assert call(command="str_replace", path="/memories/inc/INC-1.md", old_str="nope", new_str="x")[1]
        assert call(command="insert", path="/memories/inc/INC-1.md", insert_line=0, insert_text="# INC-1\n")[0].endswith("edited.")
        assert call(command="insert", path="/memories/inc/INC-1.md", insert_line=99, insert_text="x")[1]
        ranged = call(command="view", path="/memories/inc/INC-1.md", view_range=[1, 1])[0]
        assert "     1\t# INC-1" in ranged and "     2\t" not in ranged, ranged
        assert call(command="rename", old_path="/memories/inc", new_path="/memories/incidents")[0].startswith("Successfully renamed")
        assert store.get("team-a", "/memories/incidents/INC-1.md")
        # safeguards
        for bad in ["/memories/../secrets.env", "/etc/passwd", "/memories/%2e%2e/%2e%2e/x", "/memories/a\\..\\b",
                    "/memories/%252e%252e/x", "memories/x"]:
            out, err = call(command="view", path=bad)
            assert err and ("traversal" in out or "inside" in out or "invalid" in out), (bad, out)
        assert call(command="create", path="/memories/k.md", file_text="api_key = sk-ant-abc123456789")[1]
        assert call(command="delete", path="/memories")[1]
        assert call(command="create", path="/memories/big.md", file_text="x" * 30_000)[1]
        call(command="create", path="/memories/a.md", file_text="a")
        call(command="create", path="/memories/b.md", file_text="b")
        assert call(command="create", path="/memories/c.md", file_text="c")[1]          # max_files=3
        # namespaces are isolated
        other = LakehouseMemoryTool(store, "team-b")
        assert "incidents" not in other.run({"command": "view", "path": "/memories"})[0]
        assert call(command="delete", path="/memories/incidents")[0] == "Successfully deleted /memories/incidents"
        assert m.expire(0, now=time.time() + 10) and not store.paths("team-a")
        assert sum(not a.ok for a in m.audit) >= 8
    w = Workload("sre", 120, 0.8, False, False, 600_000)
    assert choose_lifecycle(w).strategies[0].startswith("context editing")
    assert choose_lifecycle(Workload("qa", 3, 0.1, False, False, 8_000)).strategies[0].startswith("none")
    assert "memory tool" in choose_lifecycle(Workload("proj", 40, 0.3, True, False, 90_000)).strategies
    assert effort_message("high")["output_config"]["effort"] == "high"
    return "memory_backend self_test: OK"


if __name__ == "__main__":
    print(self_test())
