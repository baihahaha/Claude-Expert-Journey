"""Offline tests for rag_pipeline (M04.8): no API calls, no model download (a fake embedder)."""
import json
import re
from types import SimpleNamespace as NS

import numpy as np

from integrationkit import rag_pipeline as rp
from integrationkit import retrieval_arch as ra

LIB = ra.build_library()
Q = {q.qid: q for q in rp.ALL_QUERIES}


class FakeMessages:
    def __init__(self, replies):
        self.replies, self.requests = list(replies), []

    def create(self, **req):
        self.requests.append(req)
        stop, payload = self.replies.pop(0) if self.replies else ("end_turn", "done")
        content = payload if isinstance(payload, list) else [NS(type="text", text=payload, citations=None)]
        return NS(content=content, stop_reason=stop, model=ra.MODEL,
                  usage=NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0))


def fake(*replies):
    return NS(messages=FakeMessages(replies))


class HashEmbedder:
    """Deterministic bag-of-words vectors: enough to test the plumbing."""
    name, dim = "hash:64", 64

    def embed(self, texts, input_type="document"):
        v = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, t in enumerate(texts):
            for w in ra.tokens(t):
                v[i, hash(w) % self.dim] += 1
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


EMB = HashEmbedder()


def cite(text, source, cited):
    return NS(type="text", text=text, citations=[{"type": "search_result_location", "source": source, "title": "t",
                                                  "cited_text": cited, "search_result_index": 0,
                                                  "start_block_index": 0, "end_block_index": 1}])


# ---- chunking --------------------------------------------------------------------------------------
def test_chunkers_cover_the_text_and_overlap_repeats_words():
    d = LIB.docs["QLMR-AR-FY2025"]
    words = sum(len(t.split()) for _, t in d.sections)
    plain = rp.chunk_fixed(d, 120, 0)
    over = rp.chunk_fixed(d, 120, 30)
    assert sum(rp.words_of(c.text) for c in plain) == words
    assert sum(rp.words_of(c.text) for c in over) > words and len(over) > len(plain)
    assert len(rp.chunk_document(d)) == 1 and len(rp.chunk_sections(d)) == len(d.sections)
    assert all(c.chunk_id.startswith("QLMR-AR-FY2025") for c in rp.chunk_sentences(d))


def test_evidence_is_the_answer_sentence_and_sentence_chunks_lose_the_subject():
    ev = rp.evidence_for(Q["L3"], LIB)
    assert ev == ["The principal facilities are subject to a leverage covenant requiring net debt to EBITDA of not "
                  "more than 3.25x, tested semi-annually."]
    sent = rp.chunk_sentences(LIB.docs["QLMR-AR-FY2025"])
    assert any("2.95x" in c.text and "Quillmere" not in c.text for c in sent)


def test_evidence_recall_counts_only_whole_evidence():
    docs = LIB.index_view()
    whole = [c for d in docs for c in rp.chunk_document(d)]
    ix = ra.BM25Index(whole, lambda c: f"{c.title}. {c.text}")
    r = rp.evidence_recall(ix.search, [Q["L3"]], LIB, 1)
    assert r["recall"]["L3"] == 1.0 and r["words_per_query"] > 1000      # right, but it sends the whole report


# ---- vectors and fusion ----------------------------------------------------------------------------
def test_vector_index_is_tied_to_its_embedder_and_respects_filters():
    ch = ra.chunks_of([LIB.docs["QLMR-AR-FY2025"], LIB.docs["ALDR-AR-FY2025"]])
    v = rp.VectorIndex(ch, EMB, ra.title_prefix)
    assert v.embedder_id == "hash:64" and v.vecs.shape == (len(ch), 64)
    hits = v.search("Quillmere covenant", 3, where=lambda c: c.company_id == "ALDR")
    assert hits and all(c.company_id == "ALDR" for c, _ in hits)


def test_rrf_uses_ranks_not_scores():
    a, b, c = (ra.Chunk(i, i, "", "", "", "", "filing") for i in "abc")
    fused = rp.rrf([[(a, 900.0), (b, 1.0)], [(b, 0.99), (c, 0.5)]], k=60)
    assert [x.chunk_id for x, _ in fused] == ["b", "a", "c"]          # b is ranked by both lists


# ---- reranking -------------------------------------------------------------------------------------
def test_reranker_reorders_pads_and_ignores_unknown_ids():
    ch = ra.chunks_of([LIB.docs["QLMR-AR-FY2025"]])[:4]
    hits = [(c, 1.0) for c in ch]
    client = fake(("end_turn", json.dumps({"ranked": ["p2", "bogus", "p2", "p0"]})))
    out = rp.ClaudeReranker(client).rerank("q", hits, 3)
    assert [c.chunk_id for c, _ in out] == [ch[2].chunk_id, ch[0].chunk_id, ch[1].chunk_id]
    req = client.messages.requests[0]
    assert req["output_config"]["format"]["type"] == "json_schema"


# ---- refresh and staleness -------------------------------------------------------------------------
def test_refresh_plan_finds_added_changed_and_withdrawn_documents():
    m = rp.Manifest.of(LIB.index_view(), refreshed_at=ra.INDEX_DATE)
    live = rp.evolve_library(LIB)
    plan = rp.plan_refresh(m, live.live())
    assert plan.added == ["BRWF-TU-2026-03-16", "QLMR-TU-2026-03-20"]
    assert plan.changed == ["PLBK-AR-FY2025"] and plan.removed == ["MSGT-AR-FY2025"]


def test_model_or_prompt_change_forces_a_full_rebuild():
    m = rp.Manifest.of([], refreshed_at="x", embedder="a", context_prompt="p1")
    assert rp.needs_full_rebuild(m, embedder="a", context_prompt="p1") == []
    assert len(rp.needs_full_rebuild(m, embedder="b", context_prompt="p2")) == 2


def test_incremental_refresh_contextualizes_only_touched_documents():
    docs = LIB.index_view()
    st = rp.build_index(docs, EMB, {}, refreshed_at=ra.INDEX_DATE)
    live = rp.evolve_library(LIB)
    n = sum(len(live.docs[i].sections) for i in ("BRWF-TU-2026-03-16", "QLMR-TU-2026-03-20", "PLBK-AR-FY2025"))
    client = fake(*[("end_turn", "ctx")] * n)
    st2, plan = rp.refresh_index(st, live, EMB, client, refreshed_at="2026-03-31")
    assert len(client.messages.requests) == n
    assert not any(c.doc_id == "MSGT-AR-FY2025" for c in st2.chunks)
    assert rp.plan_refresh(st2.manifest, live.live()).touched == []


def test_stale_sources_flags_changed_withdrawn_and_unindexed():
    m = rp.Manifest.of(LIB.index_view(), refreshed_at=ra.INDEX_DATE)
    live = rp.evolve_library(LIB)
    ch = {c.chunk_id: c for c in ra.chunks_of(LIB.index_view())}
    hits = [(ch["PLBK-AR-FY2025#debt_and_covenants"], 1), (ch["MSGT-AR-FY2025#liquidity"], 1),
            (ch["BRWF-AR-FY2025#liquidity"], 1), (ch["ALDR-AR-FY2025#liquidity"], 1)]
    s = rp.stale_sources(hits, live, m)
    assert s == ["changed:PLBK-AR-FY2025", "unindexed:BRWF-TU-2026-03-16", "withdrawn:MSGT-AR-FY2025"]


# ---- grounding -------------------------------------------------------------------------------------
def test_search_result_block_shape():
    c = next(x for x in ra.chunks_of([LIB.docs["QLMR-AR-FY2025"]]) if x.section == "debt_and_covenants")
    b = rp.to_search_result(c)
    assert b["type"] == "search_result" and b["source"] == "kb://library/QLMR-AR-FY2025#debt_and_covenants"
    assert b["citations"] == {"enabled": True} and len(b["content"]) == 3
    assert all(x["type"] == "text" and x["text"] for x in b["content"])


def test_grounded_answer_sends_search_results_without_a_format():
    c = next(x for x in ra.chunks_of([LIB.docs["QLMR-AR-FY2025"]]) if x.section == "debt_and_covenants")
    client = fake(("end_turn", [cite("The covenant allows 3.25x.", "kb://x", "not more than 3.25x, tested")]))
    cited, _, _ = rp.grounded_answer(client, [(c, 1.0)], "q")
    req = client.messages.requests[0]
    assert "format" not in req["output_config"]                        # citations + structured outputs: never
    assert req["messages"][0]["content"][0]["type"] == "search_result"
    assert cited.sources == ["kb://x"] and cited.ungrounded == []


def test_ungrounded_figures_are_flagged():
    msg = NS(content=[cite("Headroom was 0.3x", "kb://a", "giving covenant headroom of 0.3x."),
                      NS(type="text", text=" and drawings were $180m.", citations=None)])
    c = rp.parse_cited(msg)
    assert c.ungrounded == ["$180m"]


def test_cited_tools_return_only_search_results_or_text_and_enforce_entitlements():
    t = rp.CitedLibraryTools(LIB, allow=lambda d: d.kind != "policy")
    out = t.blocks("library_search", {"query": "Quillmere covenant", "max_hits": 3})
    assert isinstance(out, list) and all(b["type"] == "search_result" for b in out)
    assert t.blocks("library_search", {"query": "single name limits", "kind": "policy"}) == "No results found."
    assert "error" in json.loads(t.blocks("library_read", {"doc_id": ra.POLICY_ID, "section": "exceptions"}))


# ---- the service -----------------------------------------------------------------------------------
def _state():
    return rp.build_index(LIB.index_view(), EMB, {}, refreshed_at=ra.INDEX_DATE)


def test_service_answers_from_the_index_with_citations():
    client = fake(("end_turn", json.dumps({"ranked": []})),
                  ("end_turn", [cite("Quillmere's covenant allows 3.25x.", "kb://q", "not more than 3.25x")]))
    svc = rp.RetrievalService(client, _state(), LIB, cfg=rp.ServiceConfig(stale_check=False))
    a = svc.answer(Q["L3"])
    assert a.route == "rag" and a.ok and a.calls == 2 and a.citations


def test_service_routes_patterns_and_insufficient_answers_to_the_fallback():
    client = fake(("end_turn", [cite("Dunmore, Pellbrook, Varnhold and Tessaly.", "kb://e", "material uncertainty")]))
    svc = rp.RetrievalService(client, _state(), LIB, cfg=rp.ServiceConfig(stale_check=False))
    a = svc.answer(Q["E1"])
    assert a.route == "fallback" and a.triggers == ["pattern"] and a.ok
    client = fake(("end_turn", json.dumps({"ranked": []})), ("end_turn", "NOT IN SOURCES. No dividend is given."),
                  ("end_turn", "The library does not contain a dividend for Ember."))
    a = rp.RetrievalService(client, _state(), LIB, cfg=rp.ServiceConfig(stale_check=False)).answer(Q["N1"])
    assert a.route == "rag→fallback" and a.triggers == ["insufficient"] and a.ok and a.calls == 3


def test_service_degrades_when_the_index_is_down_and_refuses_honestly_if_configured():
    svc = rp.RetrievalService(fake(), _state(), LIB, cfg=rp.ServiceConfig(fallback="refuse"), index_up=lambda: False)
    a = svc.answer(Q["L1"])
    assert a.triggers == ["index_unavailable"] and a.text.startswith("NOT IN THE INDEX") and a.calls == 0
