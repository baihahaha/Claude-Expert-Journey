"""cache_layout.py - M02.6 cache strategy: layered prompts, breakpoints by stability, and a
call-pattern simulator to choose layout and TTL before spending money.

* ``Layer``                 a prompt module with a stability scope: global < domain < session < turn
* ``build_request``         layers -> request with one breakpoint per scope boundary (max 4),
                            refuses a less-stable layer before a more-stable one
* ``volatile_markers``      silent invalidators inside text meant to be stable (dates, uuids, ...)
* ``first_divergence``      where two requests stop sharing a prefix (cache_control ignored)
* ``blast_radius``          which layers are re-written when one layer changes
* ``simulate``              replay a request stream against a TTL cache model: reads, writes, cost
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence

from claudekit.token_budget import PRICE_BOOK

SCOPES = ("global", "domain", "session", "turn")
MAX_BREAKPOINTS = 4


class LayoutError(ValueError):
    pass


@dataclass(frozen=True)
class Layer:
    name: str
    text: str
    scope: str = "global"          # global | domain | session | turn

    def __post_init__(self):
        if self.scope not in SCOPES:
            raise LayoutError(f"{self.name}: unknown scope {self.scope!r}")


_VOLATILE = [
    (r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", "timestamp"),
    (r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", "uuid"),
    (r"(?i)\b(today is|current (date|time)|as of now)\b", "current-date phrase"),
    (r"(?i)\b(user(name)?|session|request)[ _-]?id\s*[:=]\s*\S+", "per-user/request id"),
]


def volatile_markers(text: str) -> list[str]:
    """Content that changes per request and would break any cache prefix it sits in."""
    return [f"{label}: {m.group(0)!r}" for rx, label in _VOLATILE for m in re.finditer(rx, text)]


def _cc(ttl: str) -> dict:
    return {"type": "ephemeral", **({"ttl": "1h"} if ttl == "1h" else {})}


def build_request(layers: Sequence[Layer], *, question: str, history: Sequence[dict] = (),
                  tools: Optional[list] = None, ttl: str = "5m", check_volatile: bool = True,
                  **fields: Any) -> dict:
    """Render layers in stability order with a breakpoint at each scope boundary.

        tools                                         (render first; cached with the first breakpoint)
        system:   global layers  [bp]  domain layers [bp]
        messages: user[ session layers [bp] ] + history ... + user[ turn layers + question [bp] ]

    The last breakpoint (on the newest user turn) lets the next turn of the same conversation
    read everything so far.
    """
    order = [SCOPES.index(l.scope) for l in layers]
    if order != sorted(order):
        bad = next(l for l, a, b in zip(layers[1:], order, order[1:]) if b < a)
        raise LayoutError(f"'{bad.name}' ({bad.scope}) comes after a less stable layer: "
                          f"everything after a changing layer cannot be shared")
    if check_volatile:
        for l in layers:
            if l.scope in ("global", "domain") and (v := volatile_markers(l.text)):
                raise LayoutError(f"'{l.name}' is {l.scope} but contains volatile content: {v[:2]}")

    by = {s: [l for l in layers if l.scope == s] for s in SCOPES}
    system = []
    for s in ("global", "domain"):
        blocks = [{"type": "text", "text": l.text} for l in by[s]]
        if blocks:
            blocks[-1]["cache_control"] = _cc(ttl)
        system += blocks
    messages: list = []
    if by["session"]:
        sess = [{"type": "text", "text": f"<{l.name}>\n{l.text}\n</{l.name}>"} for l in by["session"]]
        sess[-1]["cache_control"] = _cc("5m" if ttl == "5m" else ttl)
        messages.append({"role": "user", "content": sess})
        messages.append({"role": "assistant", "content": "Understood."})
    messages += list(history)
    final = [{"type": "text", "text": f"<{l.name}>\n{l.text}\n</{l.name}>"} for l in by["turn"]]
    final.append({"type": "text", "text": question, "cache_control": {"type": "ephemeral"}})
    messages.append({"role": "user", "content": final})
    req = {**fields, "messages": messages}
    if system:
        req["system"] = system
    if tools:
        req["tools"] = sorted(tools, key=lambda t: t["name"])        # deterministic order
    n_bp = json.dumps(req, default=_jsonable).count('"cache_control"')
    if n_bp > MAX_BREAKPOINTS:
        raise LayoutError(f"{n_bp} breakpoints > {MAX_BREAKPOINTS}")
    return req


def _jsonable(o: Any) -> Any:
    """SDK content blocks (pydantic models) in a replayed history -> plain dicts."""
    return o.model_dump(exclude_none=True) if hasattr(o, "model_dump") else str(o)


def _strip(o: Any) -> Any:
    if hasattr(o, "model_dump"):
        o = o.model_dump(exclude_none=True)
    if isinstance(o, dict):
        return {k: _strip(v) for k, v in o.items() if k != "cache_control"}
    if isinstance(o, list):
        return [_strip(v) for v in o]
    return o


def first_divergence(a: dict, b: dict) -> Optional[str]:
    """First position (render order tools -> system -> messages) where two requests differ."""
    a, b = _strip(a), _strip(b)
    for part in ("model", "tools", "system"):
        if json.dumps(a.get(part), sort_keys=True) != json.dumps(b.get(part), sort_keys=True):
            if part == "model":
                return "model (caches are per model)"
            xs, ys = a.get(part) or [], b.get(part) or []
            if isinstance(xs, str) or isinstance(ys, str):
                return part
            for i, (x, y) in enumerate(zip(xs, ys)):
                if x != y:
                    return f"{part}[{i}]"
            return f"{part}[{min(len(xs), len(ys))}] (length differs)"
    for i, (x, y) in enumerate(zip(a["messages"], b["messages"])):
        if x != y:
            return f"messages[{i}]"
    return None


def blast_radius(layers: Sequence[Layer], changed: str) -> list[str]:
    """A change to one layer invalidates it and everything rendered after it."""
    names = [l.name for l in layers]
    return names[names.index(changed):]


# --------------------------------------------------------------------------- #
# Call-pattern simulator
# --------------------------------------------------------------------------- #

@dataclass
class Req:
    """One request: the time it is sent and its prefix as (key, tokens) segments, each segment
    ending at a breakpoint, plus uncached tail tokens and output tokens."""
    t: float
    segments: Sequence[tuple[str, int]]
    tail: int = 0
    output: int = 0


@dataclass
class SimResult:
    requests: int = 0
    read: int = 0
    write: int = 0
    uncached: int = 0
    output: int = 0
    cost: float = 0.0
    cost_no_cache: float = 0.0
    rows: list = field(default_factory=list)

    @property
    def hit_ratio(self) -> float:
        tot = self.read + self.write + self.uncached
        return self.read / tot if tot else 0.0

    def summary(self) -> str:
        return (f"{self.requests:>6} req | read {self.read:>11,} | write {self.write:>10,} | uncached {self.uncached:>10,} | "
                f"hit {self.hit_ratio:>5.1%} | ${self.cost:,.2f} (no cache ${self.cost_no_cache:,.2f})")


def simulate(requests: Iterable[Req], *, model: str = "claude-haiku-5-5", ttl: str = "5m",
             min_cacheable: int = 512, book: dict = PRICE_BOOK, keep_rows: bool = False) -> SimResult:
    """Prefix cache with TTL (reads refresh the TTL). Ignores the 20-block lookback, concurrency
    (an entry is readable only once its writer has started responding) and eviction."""
    life = 3600 if ttl == "1h" else 300
    rates = book[model].standard
    w_rate = rates.cache_write_1h if ttl == "1h" else rates.cache_write_5m
    expiry: dict = {}
    res = SimResult()
    for r in sorted(requests, key=lambda r: r.t):
        keys, cum, tot = [], [], 0
        for k, n in r.segments:
            keys.append(k)
            tot += n
            cum.append((tuple(keys), tot))
        cacheable = [(k, c) for k, c in cum if c >= min_cacheable]
        read = 0
        for k, c in reversed(cacheable):
            if expiry.get(k, -1) >= r.t:
                read = c
                break
        last = cacheable[-1][1] if cacheable else 0
        write = last - read
        uncached = (tot - last) + r.tail
        for k, c in cacheable:
            expiry[k] = r.t + life
        res.requests += 1
        res.read += read
        res.write += write
        res.uncached += uncached
        res.output += r.output
        res.cost += (read * rates.cache_read + write * w_rate + uncached * rates.input + r.output * rates.output) / 1e6
        res.cost_no_cache += ((tot + r.tail) * rates.input + r.output * rates.output) / 1e6
        if keep_rows:
            res.rows.append((r.t, read, write, uncached))
    return res


# --------------------------------------------------------------------------- #
# self-test (offline)
# --------------------------------------------------------------------------- #

def self_test() -> str:
    L = [Layer("platform", "P" * 100, "global"), Layer("finance", "F" * 50, "domain"),
         Layer("facts", "x", "session"), Layer("telemetry", "t", "turn")]
    req = build_request(L, question="q?", model="m", max_tokens=5)
    assert json.dumps(req).count("cache_control") == 4
    assert req["system"][0]["cache_control"] and req["messages"][-1]["content"][-1]["text"] == "q?"
    try:
        build_request([L[1], L[0]], question="q")
        raise AssertionError("order not checked")
    except LayoutError:
        pass
    try:
        build_request([Layer("p", "Today is 2026-12-21 10:00", "global")], question="q")
        raise AssertionError("volatile not checked")
    except LayoutError:
        pass
    assert volatile_markers("session_id: abc123") and not volatile_markers("Name tables fully qualified.")

    other = build_request([L[0], Layer("retail", "R" * 50, "domain"), L[2], L[3]], question="q?", model="m", max_tokens=5)
    assert first_divergence(req, other) == "system[1]"
    assert first_divergence(req, build_request(L, question="other?", model="m", max_tokens=5)) == "messages[2]"
    assert blast_radius(L, "finance") == ["finance", "facts", "telemetry"]

    seg = lambda dom, user: [("G", 1000), (dom, 1000), (user, 100)]
    stream = [Req(0, seg("fin", "a")), Req(10, seg("fin", "b")), Req(20, seg("ret", "c")),
              Req(250, seg("fin", "a")), Req(1000, seg("fin", "a"))]
    s = simulate(stream, keep_rows=True)
    assert s.rows[0][1:] == (0, 2100, 0)            # cold: write everything
    assert s.rows[1][1:] == (2000, 100, 0)          # same domain: read global+domain
    assert s.rows[2][1:] == (1000, 1100, 0)         # other domain: read global only
    assert s.rows[3][1:] == (2100, 0, 0)            # same user within 5 min: read all
    assert s.rows[4][1:] == (0, 2100, 0)            # 750 s idle: 5-minute entries expired
    h = simulate(stream, ttl="1h", keep_rows=True)
    assert h.rows[4][1:] == (2100, 0, 0)             # 1h TTL survives the gap (writes cost 2x, not 1.25x)
    assert simulate([Req(0, [("G", 300)])]).write == 0       # below the minimum: never cached
    return "cache_layout self_test: OK"


if __name__ == "__main__":
    print(self_test())
