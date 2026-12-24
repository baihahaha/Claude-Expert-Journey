"""M04.8 RAG pipeline engineering: the indexed path that M04.7's decision memo specified.

Builds, on Project A's research library (retrieval_arch.build_library):
  * chunkers (whole document, fixed windows with/without overlap, sentences, sections) and an evidence-recall metric;
  * an Embedder interface: a local open-weight model (model2vec potion-retrieval-32M) and the Voyage AI client shape;
  * a vector index, hybrid lexical + vector retrieval with reciprocal rank fusion (RRF);
  * a Claude reranker (one structured call per query), next to the Voyage rerank API shape;
  * an index manifest with incremental refresh (add / change / withdraw), and freshness checks;
  * grounding with `search_result` blocks + citations, and a grounding check on the cited text;
  * RetrievalService: the configured pipeline with its fallback (agentic search returning search_result blocks).

Claude has no embedding endpoint: embeddings come from a third-party provider (Anthropic's docs: Voyage AI).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import statistics
import time
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Protocol, Sequence

import numpy as np

try:
    from . import retrieval_arch as ra
except ImportError:                                  # imported flat from the M04 folder (notebooks)
    import retrieval_arch as ra

Chunk, Doc, Library, Query, Answer = ra.Chunk, ra.Doc, ra.Library, ra.Query, ra.Answer
MODEL = ra.MODEL
HERE = Path(__file__).resolve().parent


# --------------------------------------------------------------------------- #
# 1. Chunking: where the boundaries fall decides what can be retrieved
# --------------------------------------------------------------------------- #
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z(\$'])")


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT.split(text.strip()) if s.strip()]


def _mk(d: Doc, i: int, text: str, section: str = "") -> Chunk:
    return Chunk(f"{d.doc_id}@{i}", d.doc_id, section, text, d.title, d.date, d.kind, d.company_id)


def chunk_document(d: Doc) -> list[Chunk]:
    """One chunk per document (the 'no chunking' baseline)."""
    return [_mk(d, 0, "\n".join(t for _, t in d.sections))]


def chunk_fixed(d: Doc, words: int = 120, overlap: int = 0) -> list[Chunk]:
    """Fixed windows of `words` words over the whole text, ignoring structure; `overlap` words repeated."""
    w = " ".join(t for _, t in d.sections).split()
    step = max(1, words - overlap)
    return [_mk(d, i, " ".join(w[s:s + words])) for i, s in enumerate(range(0, max(len(w) - overlap, 1), step))]


def chunk_sentences(d: Doc) -> list[Chunk]:
    """One chunk per sentence: precise, but a sentence often loses its subject ('the ratio was 2.95x')."""
    out, i = [], 0
    for s, t in d.sections:
        for sent in sentences(t):
            out.append(_mk(d, i, sent, s))
            i += 1
    return out


def chunk_sections(d: Doc) -> list[Chunk]:
    """Structure-aware: one chunk per section (M04.7's chunking). Ids stay doc#section."""
    return ra.chunks_of([d])


CHUNKERS: dict[str, Callable[[Doc], list[Chunk]]] = {
    "whole document": chunk_document,
    "fixed 120 words": lambda d: chunk_fixed(d, 120, 0),
    "fixed 120 + 30 overlap": lambda d: chunk_fixed(d, 120, 30),
    "sentence": chunk_sentences,
    "section": chunk_sections,
}


def words_of(text: str) -> int:
    return len(text.split())


def evidence_for(q: Query, lib: Library) -> list[str]:
    """The sentence(s) of each gold section that carry the answer: a chunk 'covers' a gold item if it holds them whole."""
    out = []
    for g in q.gold:
        doc_id, sec = g.split("#")
        d = lib.docs.get(doc_id)
        if d is None:
            continue
        text = dict(d.sections)[sec]
        hit = [s for s in sentences(text) if any(re.search(p, s, re.I) for p in q.must)]
        out.append(" ".join(hit) if hit else sentences(text)[0])
    return out


def _norm(s: str) -> str:
    return " ".join(s.split())


def evidence_recall(search: Callable[[str, int], list], queries: Sequence[Query], lib: Library, k: int) -> dict:
    """Per query: share of its evidence spans held whole by some chunk in the top k; plus words sent at k."""
    rec, sent = {}, []
    for q in queries:
        ev = evidence_for(q, lib)
        if not ev:
            continue
        hits = search(q.text, k)
        texts = [_norm(c.text) for c, _ in hits]
        rec[q.qid] = sum(any(_norm(e) in t for t in texts) for e in ev) / len(ev)
        sent.append(sum(words_of(c.text) for c, _ in hits))
    return {"recall": rec, "mean": sum(rec.values()) / max(len(rec), 1),
            "words_per_query": round(statistics.mean(sent)) if sent else 0}


# --------------------------------------------------------------------------- #
# 2. Embeddings: a provider behind an interface
# --------------------------------------------------------------------------- #
class Embedder(Protocol):
    name: str
    dim: int

    def embed(self, texts: Sequence[str], input_type: str) -> np.ndarray: ...


class LocalEmbedder:
    """model2vec static embeddings (default minishlab/potion-retrieval-32M, 512-d, unit-normalized), run locally on CPU.
    A teaching stand-in: small and fast, far weaker than a production model. Symmetric: input_type is ignored."""

    def __init__(self, model: str = "minishlab/potion-retrieval-32M", cache_dir: Optional[Path] = None):
        os.environ.setdefault("HF_HOME", str(cache_dir or HERE / ".models"))
        from model2vec import StaticModel
        self.model, self.name = StaticModel.from_pretrained(model), f"model2vec:{model}"
        self.dim = int(self.model.encode(["x"]).shape[1])

    def embed(self, texts: Sequence[str], input_type: str = "document") -> np.ndarray:
        v = np.asarray(self.model.encode(list(texts)), dtype=np.float32)
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


class VoyageEmbedder:
    """The production shape (Anthropic docs, Embeddings page): `voyageai.Client().embed(texts, model=...,
    input_type="document" | "query")`. Needs `pip install voyageai` and VOYAGE_API_KEY; not run in this course."""

    def __init__(self, model: str = "voyage-finance-2", client: Any = None):
        if client is None:
            import voyageai                                   # pragma: no cover - needs a key
            client = voyageai.Client()
        self.client, self.model, self.name = client, model, f"voyage:{model}"
        self.dim = 1024

    def embed(self, texts: Sequence[str], input_type: str = "document") -> np.ndarray:
        out = []
        for i in range(0, len(texts), 128):                   # batch the request
            out += self.client.embed(list(texts[i:i + 128]), model=self.model, input_type=input_type).embeddings
        return np.asarray(out, dtype=np.float32)              # Voyage vectors are already unit length


class VectorIndex:
    """Exact nearest-neighbour search over unit vectors (dot product = cosine). A vector DB does this at scale."""

    def __init__(self, chunks: Sequence[Chunk], embedder: Embedder, represent: Callable[[Chunk], str] = lambda c: c.text,
                 *, name: str = "vector"):
        self.chunks, self.embedder, self.name = list(chunks), embedder, name
        self.embedder_id = embedder.name                       # an index is tied to the model that built it
        self.vecs = embedder.embed([represent(c) for c in self.chunks], "document") if self.chunks else np.zeros((0, 1))

    def search(self, query: str, k: int = 5, where: Optional[Callable[[Chunk], bool]] = None) -> list[tuple]:
        if not self.chunks:
            return []
        q = self.embedder.embed([query], "query")[0]
        sims = self.vecs @ q
        order = np.argsort(-sims)
        out = []
        for i in order:
            c = self.chunks[int(i)]
            if where and not where(c):
                continue
            out.append((c, round(float(sims[i]), 4)))
            if len(out) >= k:
                break
        return out


def rrf(rankings: Sequence[Sequence[tuple]], *, k: int = 60, weights: Optional[Sequence[float]] = None) -> list[tuple]:
    """Reciprocal rank fusion: score(c) = sum_i w_i / (k + rank_i(c)). Uses ranks only, so BM25 scores and
    cosine similarities never need to be put on one scale."""
    weights = weights or [1.0] * len(rankings)
    score: dict = defaultdict(float)
    by_id: dict = {}
    for w, ranking in zip(weights, rankings):
        for r, (c, _) in enumerate(ranking, start=1):
            score[c.chunk_id] += w / (k + r)
            by_id[c.chunk_id] = c
    return sorted(((by_id[i], round(s, 5)) for i, s in score.items()), key=lambda x: (-x[1], x[0].chunk_id))


class HybridIndex:
    """Lexical (BM25) + vector, fused with RRF. Each side retrieves `depth` candidates."""

    def __init__(self, lexical: ra.BM25Index, vector: VectorIndex, *, depth: int = 50, rrf_k: int = 60,
                 name: str = "hybrid"):
        self.lexical, self.vector, self.depth, self.rrf_k, self.name = lexical, vector, depth, rrf_k, name
        self.chunks = lexical.chunks

    def search(self, query: str, k: int = 5, where: Optional[Callable[[Chunk], bool]] = None) -> list[tuple]:
        d = max(self.depth, k)
        return rrf([self.lexical.search(query, d, where), self.vector.search(query, d, where)], k=self.rrf_k)[:k]


# --------------------------------------------------------------------------- #
# 3. Reranking
# --------------------------------------------------------------------------- #
RERANK_SYSTEM = ("You rank search results for a bank's credit research team. Given a question and candidate passages, "
                 "return the ids of the passages that help answer it, most useful first. A passage helps only if it "
                 "is about the entity the question names (company, policy) and holds the fact asked for. Leave out "
                 "passages that do not help.")
RERANK_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["ranked"],
                 "properties": {"ranked": {"type": "array", "items": {"type": "string"}}}}


class ClaudeReranker:
    """One structured call reorders the top-N candidates. Production alternative: a dedicated reranker such as
    Voyage `rerank-3` (`vo.rerank(query, documents, model="rerank-3", top_k=...)`), cheaper and faster per query."""

    def __init__(self, client: Any, *, model: str = MODEL, ledger: Any = None, pattern: str = "rerank",
                 represent: Callable[[Chunk], str] = ra.title_prefix):
        self.client, self.model, self.ledger, self.pattern, self.represent = client, model, ledger, pattern, represent

    def rerank(self, query: str, hits: Sequence[tuple], k: int) -> list[tuple]:
        return self.rerank_with_cost(query, hits, k)[0]

    def rerank_with_cost(self, query: str, hits: Sequence[tuple], k: int) -> tuple[list, float]:
        if not hits:
            return [], 0.0
        ids = [f"p{i}" for i in range(len(hits))]
        body = "\n".join(f'<passage id="{pid}">{self.represent(c)[:700]}</passage>' for pid, (c, _) in zip(ids, hits))
        t0 = time.perf_counter()
        m = self.client.messages.create(
            model=self.model, max_tokens=400, system=RERANK_SYSTEM,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": RERANK_SCHEMA}},
            messages=[{"role": "user", "content": f"{body}\n\nQuestion: {query}"}])
        cost = ra._record(self.ledger, m, self.pattern, query[:40], t0)
        try:
            ranked = json.loads(ra._text(m)).get("ranked", [])
        except json.JSONDecodeError:
            ranked = []
        pos = {pid: i for i, pid in enumerate(ids)}
        chosen = [hits[pos[p]] for p in dict.fromkeys(ranked) if p in pos]
        # a reranker narrows; it must not invent. Pad from the original order if it returned too few
        rest = [h for h in hits if h not in chosen]
        return [(c, round(1.0 - i / max(len(hits), 1), 3)) for i, (c, _) in enumerate((chosen + rest)[:k])], cost


class RerankedIndex:
    """first stage (hybrid, top-N) -> reranker -> top-k."""

    def __init__(self, first: Any, reranker: ClaudeReranker, *, candidates: int = 30, name: str = "hybrid+rerank"):
        self.first, self.reranker, self.candidates, self.name = first, reranker, candidates, name
        self.chunks = first.chunks

    def search(self, query: str, k: int = 5, where: Optional[Callable[[Chunk], bool]] = None) -> list[tuple]:
        return self.reranker.rerank(query, self.first.search(query, max(self.candidates, k), where), k)


def recall_table(indexes: dict, queries: Sequence[Query], ks: Sequence[int] = (5, 10, 20)) -> str:
    """Per index: recall@k per query (at the largest k) and Anthropic's failure rate at each k."""
    rq = [q for q in queries if q.gold]
    kmax = max(ks)
    head = f"{'index':<22}" + "".join(f"{q.qid:>5}" for q in rq) + "".join(f"{'fail@' + str(k):>9}" for k in ks)
    rows = [head]
    for name, ix in indexes.items():
        cache = {q.qid: [c.chunk_id for c, _ in ix.search(q.text, kmax)] for q in rq}

        def fail(k: int) -> float:
            gold = [(q, g) for q in rq for g in q.gold]
            return 1 - sum(g in cache[q.qid][:k] for q, g in gold) / max(len(gold), 1)
        r = {q.qid: sum(g in cache[q.qid][:kmax] for g in q.gold) / len(q.gold) for q in rq}
        rows.append(f"{name:<22}" + "".join(f"{r[q.qid]:>5.1f}" for q in rq) + "".join(f"{fail(k):>9.0%}" for k in ks))
    return "\n".join(rows)


# --------------------------------------------------------------------------- #
# 4. Queries this lesson adds: vocabulary mismatch (paraphrase) and exact identifiers
# --------------------------------------------------------------------------- #
P = ra.POLICY_ID
EXTRA_QUERIES = [
    Query("P1", "How much money did Alder Freight have on hand at the end of FY2025?", "lookup",
          must=(r"610",), gold=(ra._ar("ALDR", "liquidity"),)),
    Query("P2", "What is the bank's lending cap for one customer group with a double-B rating?", "lookup",
          must=(r"150",), gold=(f"{P}#single_name_limits",)),
    Query("P3", "How much of the corporate loan book may go to shops and stores?", "lookup",
          must=(r"15\s*%",), gold=(f"{P}#sector_concentration",)),
    Query("P4", "How much slack did Penby Components have on its borrowing ratio test at year end?", "lookup",
          must=(r"\b2(?:\.0)?\s*x",), gold=(ra._ar("PENY", "debt_and_covenants"),)),
    Query("X1", "BRHL net debt to EBITDA at the FY2025 year end?", "lookup",
          must=(r"2\.6",), gold=(ra._ar("BRHL", "debt_and_covenants"),)),
    Query("X2", "TSLY cash and cash equivalents FY2025?", "lookup",
          must=(r"\$?18\s*m",), gold=(ra._ar("TSLY", "liquidity"),)),
    Query("X3", "Who must approve an exception to CRP-7?", "lookup",
          must=(r"Chief Credit Officer",), gold=(f"{P}#exceptions",)),
]
ALL_QUERIES = list(ra.QUERIES) + EXTRA_QUERIES


# --------------------------------------------------------------------------- #
# 5. Index refresh and staleness
# --------------------------------------------------------------------------- #
def doc_hash(d: Doc) -> str:
    return hashlib.sha256(d.text().encode()).hexdigest()[:16]


@dataclass
class Manifest:
    """What the index holds: doc_id -> content hash, plus when it was last refreshed and with which models."""
    docs: dict = field(default_factory=dict)
    refreshed_at: str = ""
    embedder: str = ""
    context_prompt: str = ""

    @classmethod
    def of(cls, docs: Iterable[Doc], *, refreshed_at: str, embedder: str = "", context_prompt: str = "") -> "Manifest":
        return cls({d.doc_id: doc_hash(d) for d in docs}, refreshed_at, embedder, context_prompt)


@dataclass
class RefreshPlan:
    added: list
    changed: list
    removed: list

    @property
    def touched(self) -> list:
        return self.added + self.changed

    def __str__(self) -> str:
        return f"added {self.added} | changed {self.changed} | removed {self.removed}"


def plan_refresh(manifest: Manifest, live: Sequence[Doc]) -> RefreshPlan:
    """Diff the live store against the manifest. Only added/changed docs need contextualizing and embedding;
    removed docs must leave the index (a withdrawn document must stop being retrievable)."""
    now = {d.doc_id: doc_hash(d) for d in live}
    return RefreshPlan(added=sorted(set(now) - set(manifest.docs)),
                       changed=sorted(i for i in now if i in manifest.docs and now[i] != manifest.docs[i]),
                       removed=sorted(set(manifest.docs) - set(now)))


def needs_full_rebuild(manifest: Manifest, *, embedder: str, context_prompt: str) -> list[str]:
    """Some changes invalidate every vector: a new embedding model or a new contextualizer prompt."""
    why = []
    if manifest.embedder and manifest.embedder != embedder:
        why.append(f"embedder changed ({manifest.embedder} -> {embedder}): vectors from two models are not comparable")
    if manifest.context_prompt and manifest.context_prompt != context_prompt:
        why.append("contextualizer prompt changed: every chunk's context is out of date")
    return why


def prompt_id(prompt: str) -> str:
    return hashlib.sha256(prompt.encode()).hexdigest()[:10]


def evolve_library(lib: Library) -> Library:
    """The library a month after the index: two trading updates (already in retrieval_arch), a corrected annual
    report (Pellbrook reissued with restated covenant headroom), and a withdrawn report (Mossgate, superseded)."""
    docs = {k: v for k, v in lib.docs.items()}
    p = docs["PLBK-AR-FY2025"]
    secs = [(s, t.replace("headroom of 0.2x", "headroom of 0.1x").replace("was 3.8x", "was 3.9x")
             if s == "debt_and_covenants" else t) for s, t in p.sections]
    docs[p.doc_id] = replace(p, sections=secs, date="2026-03-25", title=p.title + " (reissued)")
    docs.pop("MSGT-AR-FY2025", None)
    return Library(list(docs.values()))


@dataclass
class IndexState:
    """Everything a refresh rebuilds: chunks, contexts, the lexical, vector and hybrid indexes, and the manifest."""
    chunks: list
    contexts: dict
    lexical: Any
    vector: Any
    hybrid: Any
    manifest: Manifest


def build_index(docs: Sequence[Doc], embedder: Embedder, contexts: dict, *, refreshed_at: str,
                context_prompt: str = ra.DOMAIN_CONTEXT_PROMPT) -> IndexState:
    chunks = ra.chunks_of(docs)
    rep = ra.contextual(contexts)
    lex = ra.BM25Index(chunks, rep, name="bm25 (ctx)")
    vec = VectorIndex(chunks, embedder, rep, name="vector (ctx)")
    return IndexState(chunks, dict(contexts), lex, vec, HybridIndex(lex, vec, name="hybrid (ctx)"),
                      Manifest.of(docs, refreshed_at=refreshed_at, embedder=embedder.name,
                                  context_prompt=prompt_id(context_prompt)))


def refresh_index(state: IndexState, lib: Library, embedder: Embedder, client: Any, *, refreshed_at: str,
                  ledger: Any = None, context_prompt: str = ra.DOMAIN_CONTEXT_PROMPT) -> tuple[IndexState, RefreshPlan]:
    """Incremental: contextualize only added/changed docs, drop removed ones, then rebuild the (cheap, local) indexes.
    BM25 is rebuilt whole here (it is fast); a production vector store upserts and deletes by chunk id."""
    plan = plan_refresh(state.manifest, lib.live())
    touched = [lib.docs[i] for i in plan.touched]
    new_ctx = ra.contextualize(client, touched, ledger=ledger, prompt=context_prompt, pattern="refresh_contextualize") \
        if touched else {}
    keep = {cid: ctx for cid, ctx in state.contexts.items()
            if cid.split("#")[0] not in set(plan.removed) | set(plan.changed)}
    keep.update(new_ctx)
    return build_index(lib.live(), embedder, keep, refreshed_at=refreshed_at, context_prompt=context_prompt), plan


def stale_sources(hits: Sequence[tuple], lib: Library, manifest: Manifest) -> list[str]:
    """Doc-level freshness: a retrieved chunk whose document changed or was withdrawn since the index, or whose
    company has a document the index has not seen. Cheap: hashes and dates, no model call."""
    out = set()
    for c, _ in hits:
        live = lib.docs.get(c.doc_id)
        if live is None:
            out.add(f"withdrawn:{c.doc_id}")
        elif doc_hash(live) != manifest.docs.get(c.doc_id):
            out.add(f"changed:{c.doc_id}")
        if c.company_id:
            for d in lib.live():
                if d.company_id == c.company_id and d.doc_id not in manifest.docs:
                    out.add(f"unindexed:{d.doc_id}")
    return sorted(out)


# --------------------------------------------------------------------------- #
# 6. Grounding: search_result blocks and citations
# --------------------------------------------------------------------------- #
def source_uri(c: Chunk) -> str:
    return f"kb://library/{c.doc_id}#{c.section}" if c.section else f"kb://library/{c.chunk_id}"


def to_search_result(c: Chunk, *, citations: bool = True, split_sentences: bool = True) -> dict:
    """One retrieved chunk as a `search_result` block. Sentences as separate text blocks give finer citations
    (Claude cites whole blocks)."""
    parts = sentences(c.text) if split_sentences else [c.text]
    title = f"{c.title} | {ra._heading(c.section)} | {c.date}" if c.section else f"{c.title} | {c.date}"
    return {"type": "search_result", "source": source_uri(c), "title": title,
            "content": [{"type": "text", "text": p} for p in parts if p],
            "citations": {"enabled": citations}}


GROUNDED_SYSTEM = ("You answer questions for a bank's credit research team using ONLY the search results provided. "
                   "Name the company. If the search results do not contain the answer, reply with exactly "
                   "'NOT IN SOURCES' followed by one sentence on what is missing; never fill a gap from general "
                   "knowledge. Answer in at most 80 words.")
NOT_IN_SOURCES = re.compile(r"^\s*NOT IN SOURCES", re.I)


@dataclass
class Cited:
    text: str
    citations: list                     # [{"source", "title", "cited_text", "search_result_index", ...}]
    ungrounded: list                    # numbers in the answer that appear in no cited text
    sources: list                       # distinct cited sources


_NUM = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?\s*(?:m|bn)?\b|\b\d+(?:\.\d+)?\s*(?:x|%)(?![a-z])", re.I)   # money, ratios, percentages


def parse_cited(msg: Any) -> Cited:
    """Join the text blocks; collect citations; flag figures that no citation supports."""
    text, cites = "", []
    for b in msg.content:
        if getattr(b, "type", "") != "text":
            continue
        text += b.text
        for c in (getattr(b, "citations", None) or []):
            d = c if isinstance(c, dict) else c.model_dump()
            cites.append({k: d.get(k) for k in ("type", "source", "title", "cited_text", "search_result_index",
                                                "start_block_index", "end_block_index")})
    support = " ".join(c["cited_text"] or "" for c in cites)
    norm = lambda s: re.sub(r"[\s,$]", "", s.lower())
    figs = [m.group(0).strip() for m in _NUM.finditer(text) if re.search(r"\d", m.group(0))]
    ungrounded = [f for f in dict.fromkeys(figs) if norm(re.sub(r"\s*(x|%|m|bn)$", "", f, flags=re.I)) not in norm(support)]
    return Cited(text.strip(), cites, ungrounded, sorted({c["source"] for c in cites if c["source"]}))


def grounded_answer(client: Any, hits: Sequence[tuple], question: str, *, model: str = MODEL, ledger: Any = None,
                    pattern: str = "grounded", label: str = "") -> tuple[Cited, Any, float]:
    """Method 2 from the docs: search_result blocks as top-level user content, then the question.
    No output_config.format: citations and structured outputs are incompatible (400)."""
    content = [to_search_result(c) for c, _ in hits] + [{"type": "text", "text": f"Question: {question}"}]
    if not hits:
        content = [{"type": "text", "text": f"No search results were found.\n\nQuestion: {question}"}]
    t0 = time.perf_counter()
    m = client.messages.create(model=model, max_tokens=1200, system=GROUNDED_SYSTEM, output_config={"effort": "low"},
                               messages=[{"role": "user", "content": content}])
    cost = ra._record(ledger, m, pattern, label or question[:40], t0)
    return parse_cited(m), m, cost


# ---- the fallback path: agentic search whose tools return search_result blocks (Method 1) ----------
class CitedLibraryTools(ra.LibraryTools):
    """library_search / library_read return search_result blocks, so the fallback's answer carries citations too.
    A tool_result that contains a search_result may contain only search_result blocks; an empty search returns
    plain text ('No results found.'). An optional `allow(doc)` filter enforces entitlements on every tool."""

    def __init__(self, lib: Library, allow: Optional[Callable[[Doc], bool]] = None):
        super().__init__(lib)
        self.allow = allow or (lambda d: True)

    def blocks(self, name: str, args: dict) -> Any:
        try:
            if name == "library_list":
                return json.dumps([r for r in self.library_list(**args) if self.allow(self.meta[r["doc_id"]])])
            if name == "library_search":
                args = dict(args)
                n = int(args.pop("max_hits", 15))
                res = self.library_search(**args, max_hits=10_000)
                hits = [h for h in res["hits"] if self.allow(self.meta[h["doc_id"]])]
                if not hits:
                    return "No results found."
                return [to_search_result(self._chunk(h["doc_id"], h["section"])) for h in hits[:n]]
            if name == "library_read":
                d = self.meta.get(args.get("doc_id", ""))
                if d is None or not self.allow(d):
                    raise ValueError(f"no document {args.get('doc_id')!r}; use library_list to find doc ids")
                if args.get("section") is None:
                    return json.dumps(self.library_read(**args))
                self.library_read(**args)                               # validates the section name
                return [to_search_result(self._chunk(d.doc_id, args["section"]))]
            raise ValueError(f"unknown tool {name}")
        except Exception as e:
            return json.dumps({"error": {"category": "validation", "retryable": False, "message": str(e)}})

    def _chunk(self, doc_id: str, section: str) -> Chunk:
        return next(c for c in self.chunks if c.doc_id == doc_id and c.section == section)


def cited_agentic_answer(client: Any, tools: CitedLibraryTools, question: str, *, model: str = MODEL,
                         ledger: Any = None, max_turns: int = 10, pattern: str = "fallback") -> tuple[Cited, dict]:
    msgs: list = [{"role": "user", "content": question}]
    info = {"calls": 0, "cost": 0.0, "tools": [], "error": ""}
    last = None
    for _ in range(max_turns):
        t1 = time.perf_counter()
        m = client.messages.create(model=model, max_tokens=4000, system=ra.AGENT_SYSTEM, tools=ra.AGENT_TOOLS,
                                   output_config={"effort": "low"}, messages=list(msgs))
        info["cost"] += ra._record(ledger, m, pattern, question[:40], t1)
        info["calls"] += 1
        last = m
        msgs.append({"role": "assistant", "content": m.content})
        if m.stop_reason == "tool_use":
            res = []
            for b in m.content:
                if b.type == "tool_use":
                    info["tools"].append((b.name, dict(b.input)))
                    res.append({"type": "tool_result", "tool_use_id": b.id, "content": tools.blocks(b.name, dict(b.input))})
            msgs.append({"role": "user", "content": res})
            continue
        if m.stop_reason == "pause_turn":
            continue
        if m.stop_reason != "end_turn":
            info["error"] = f"stop_reason={m.stop_reason}"
        break
    else:
        info["error"] = "turn_limit"
    return (parse_cited(last) if last is not None else Cited("", [], [], [])), info


# --------------------------------------------------------------------------- #
# 7. The retrieval service
# --------------------------------------------------------------------------- #
@dataclass
class ServiceConfig:
    """The index configuration from the M04.7 memo, made concrete."""
    retrieval: str = "hybrid"                    # bm25 | vector | hybrid
    rerank: bool = True
    candidates: int = 30                         # first-stage depth fed to the reranker
    k: int = 10                                  # chunks sent to the model
    route_patterns: tuple = ("exhaustive",)      # questions a top-k index cannot answer completely
    stale_check: bool = True
    fallback: str = "agentic"                    # agentic | refuse  (refuse = honest "not in the index")


@dataclass
class ServiceAnswer:
    qid: str
    text: str
    route: str
    triggers: list
    citations: list
    sources: list
    ungrounded: list
    retrieved: list
    calls: int = 0
    cost: float = 0.0
    seconds: float = 0.0
    ok: Optional[bool] = None
    error: str = ""


class RetrievalService:
    """retrieve (hybrid over contextualized chunks, entitlements first) -> rerank -> freshness check -> grounded,
    cited answer; questions the index cannot serve go to the configured fallback, under the same entitlements."""

    def __init__(self, client: Any, state: IndexState, lib: Library, *, cfg: ServiceConfig = ServiceConfig(),
                 reranker: Optional[ClaudeReranker] = None, ledger: Any = None, model: str = MODEL,
                 allow: Optional[Callable[[Doc], bool]] = None, index_up: Callable[[], bool] = lambda: True):
        self.client, self.state, self.lib, self.cfg, self.ledger, self.model = client, state, lib, cfg, ledger, model
        self.reranker = reranker or ClaudeReranker(client, ledger=ledger, model=model)
        self.allow = allow or (lambda d: True)
        self.index_up = index_up
        self.tools = CitedLibraryTools(lib, self.allow)

    def _first_stage(self) -> Any:
        return {"bm25": self.state.lexical, "vector": self.state.vector, "hybrid": self.state.hybrid}[self.cfg.retrieval]

    def _where(self, c: Chunk) -> bool:
        d = self.lib.docs.get(c.doc_id)
        return self.allow(d) if d is not None else True       # withdrawn docs are caught by the freshness check

    def retrieve(self, question: str) -> tuple[list, float]:
        """Entitlements filter BEFORE ranking, so a document the caller may not see never reaches the model."""
        first = self._first_stage()
        if self.cfg.rerank:
            return self.reranker.rerank_with_cost(question, first.search(question, self.cfg.candidates, self._where),
                                                  self.cfg.k)
        return first.search(question, self.cfg.k, self._where), 0.0

    def _fallback(self, q: Query, a: ServiceAnswer) -> ServiceAnswer:
        if self.cfg.fallback == "refuse":
            a.text = ("NOT IN THE INDEX: this question needs a search the service cannot run within its latency "
                      "budget. An offline deep search can be requested.")
            return a
        cited, info = cited_agentic_answer(self.client, self.tools, q.text, model=self.model, ledger=self.ledger)
        a.text, a.citations, a.sources, a.ungrounded = cited.text, cited.citations, cited.sources, cited.ungrounded
        a.calls += info["calls"]
        a.cost += info["cost"]
        a.error = info["error"]
        a.retrieved += [f"{n}:{json.dumps(x)}" for n, x in info["tools"]]
        return a

    def answer(self, q: Query) -> ServiceAnswer:
        t0 = time.perf_counter()
        a = ServiceAnswer(q.qid, "", "rag", [], [], [], [], [])
        try:
            pre = []
            if not self.index_up():
                pre.append("index_unavailable")
            elif ra.query_pattern(q.text) in self.cfg.route_patterns:
                pre.append("pattern")
            hits, rcost = ([], 0.0) if pre else self.retrieve(q.text)
            if hits and self.cfg.rerank:
                a.calls += 1                                            # the rerank call
                a.cost += rcost
            if not pre and self.cfg.stale_check:
                stale = stale_sources(hits[:5], self.lib, self.state.manifest)
                if stale:
                    pre.append("stale:" + ",".join(stale))
            if not pre and not hits:
                pre.append("no_hits")
            a.retrieved = [c.chunk_id for c, _ in hits]
            if pre:
                a.route, a.triggers = "fallback", pre
                a = self._fallback(q, a)
            else:
                cited, _, cost = grounded_answer(self.client, hits, q.text, model=self.model, ledger=self.ledger,
                                                 label=q.qid)
                a.calls += 1
                a.cost += cost
                a.text, a.citations, a.sources, a.ungrounded = cited.text, cited.citations, cited.sources, cited.ungrounded
                if NOT_IN_SOURCES.search(cited.text):
                    a.route, a.triggers = "rag→fallback", ["insufficient"]
                    a = self._fallback(q, a)
        except Exception as e:                                          # a failed call is a failed answer
            a.error = f"{type(e).__name__}: {e}"[:200]
        a.seconds = time.perf_counter() - t0
        a.ok = (not a.error) and q.check(a.text) and (bool(a.citations) or q.absent)
        return a


def run_service(svc: RetrievalService, queries: Sequence[Query], *, trials: int = 2, workers: int = 6) -> list:
    import concurrent.futures as cf
    jobs = [q for q in queries for _ in range(trials)]
    with cf.ThreadPoolExecutor(workers) as ex:
        out = list(ex.map(svc.answer, jobs, timeout=900))
    return out


def service_table(answers: Sequence[ServiceAnswer], queries: Sequence[Query]) -> str:
    pat = {q.qid: q.pattern for q in queries}
    by = defaultdict(list)
    for a in answers:
        by[a.qid].append(a)
    lines = [f"{'q':<4}{'pattern':<11}{'ok':>5}  {'route':<13}{'cites':>6}{'ungrounded':>12}  triggers / answer"]
    for qid, rs in by.items():
        r = rs[0]
        lines.append(f"{qid:<4}{pat.get(qid, '?'):<11}{sum(bool(x.ok) for x in rs)}/{len(rs):<3}  {r.route:<13}"
                     f"{len(r.citations):>6}{len(r.ungrounded):>12}  "
                     f"{(','.join(r.triggers) + ' | ') if r.triggers else ''}{(r.error or r.text)[:70]!r}")
    return "\n".join(lines)


def service_summary(answers: Sequence[ServiceAnswer]) -> dict:
    n = max(len(answers), 1)
    answered = [a for a in answers if a.text and not NOT_IN_SOURCES.search(a.text)]
    return {"accuracy": round(sum(bool(a.ok) for a in answers) / n, 3),
            "cited_answers": round(sum(bool(a.citations) for a in answered) / max(len(answered), 1), 3),
            "with_ungrounded_figures": sum(bool(a.ungrounded) for a in answered),
            "p50_s": round(statistics.median([a.seconds for a in answers]), 1) if answers else 0.0,
            "calls_per_q": round(sum(a.calls for a in answers) / n, 1),
            "usd_per_q": round(sum(a.cost for a in answers) / n, 5),
            "routes": {r: sum(a.route == r for a in answers) for r in sorted({a.route for a in answers})}}
