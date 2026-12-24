"""Offline tests for retrieval_arch (M04.7): no API calls."""
import json
import re
from types import SimpleNamespace as NS

from integrationkit import retrieval_arch as ra

LIB = ra.build_library()
Q = {q.qid: q for q in ra.QUERIES}


# ---- a fake client -------------------------------------------------------------------------------
class FakeMessages:
    def __init__(self, replies):
        self.replies, self.requests = list(replies), []

    def create(self, **req):
        self.requests.append(req)
        r = self.replies.pop(0) if self.replies else ("end_turn", "done")
        stop, payload = r
        content = payload if isinstance(payload, list) else [NS(type="text", text=payload)]
        return NS(content=content, stop_reason=stop, model=ra.MODEL,
                  usage=NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=0, cache_creation_input_tokens=0))


def fake(*replies):
    return NS(messages=FakeMessages(replies))


# ---- the library ---------------------------------------------------------------------------------
def test_library_is_deterministic_and_the_index_view_excludes_later_documents():
    again = ra.build_library()
    assert LIB.render() == again.render()
    assert len(LIB.companies) == 55
    live = {d.doc_id for d in LIB.live()}
    indexed = {d.doc_id for d in LIB.index_view()}
    assert live - indexed == {"BRWF-TU-2026-03-16", "QLMR-TU-2026-03-20"}
    assert [d.doc_id for d in LIB.newer_than("BRWF")] == ["BRWF-TU-2026-03-16"]
    assert LIB.newer_than("ALDR") == []


def test_gold_answers_are_true_by_construction():
    ids = {c.chunk_id for c in ra.chunks_of(LIB.live())}
    assert all(g in ids for q in ra.QUERIES for g in q.gold)
    filings = [d for d in LIB.live() if d.kind == "filing"]
    sec = lambda d, s: dict(d.sections)[s]
    mu = {d.company_id for d in filings if "a material uncertainty exists" in sec(d, "going_concern")}
    assert mu == {"DNMR", "PLBK", "VRNH", "TSLY"}
    low = set()
    for d in filings:
        m = re.search(r"headroom of ([\d.]+)x", sec(d, "debt_and_covenants"))
        if d.sector == "consumer retail" and m and float(m.group(1)) < 0.5:
            low.add(d.company_id)
    assert low == {"BRWF", "QLMR", "PLBK"}
    cash = {d.company_id: int(re.search(r"were \$([\d,]+)m", sec(d, "liquidity")).group(1).replace(",", ""))
            for d in filings if d.sector == "logistics"}
    assert max(cash, key=cash.get) == "HLDN" and cash["HLDN"] == 840
    assert "dividend per share" not in LIB.render().lower()


def test_sections_after_the_overview_do_not_name_the_company():
    d = LIB.docs["HLDN-AR-FY2025"]
    named = [s for s, t in d.sections if "Halden" in t]
    assert named == ["overview"]


# ---- the index -----------------------------------------------------------------------------------
def test_tokens_drop_stopwords_and_stem_lightly():
    assert ra.tokens("The facility was refinanced") == ["facility", "refinanc"]
    assert ra.tokens("refinancing") == ["refinanc"]
    assert "3.25" in ra.tokens("not more than 3.25x")


def test_bm25_filters_and_ranks():
    ix = ra.BM25Index(ra.chunks_of(LIB.live()), ra.title_prefix)
    hits = ix.search("Halden interest cover", 3)
    assert hits[0][1] >= hits[-1][1]
    only = ix.search("interest cover", 50, where=lambda c: c.company_id == "HLDN")
    assert only and all(c.company_id == "HLDN" for c, _ in only)


def test_title_prefix_and_context_improve_recall_over_plain():
    chunks = ra.chunks_of(LIB.index_view())
    plain = ra.BM25Index(chunks)
    title = ra.BM25Index(chunks, ra.title_prefix)
    lookups = [q for q in ra.QUERIES if q.pattern == "lookup"]
    assert sum(ra.recall_at(title, lookups, 5).values()) > sum(ra.recall_at(plain, lookups, 5).values())
    # a context that says who and what sector (what a generated context typically adds) helps multi-hop retrieval
    meta = {d.doc_id: d for d in LIB.live()}
    ctx = {c.chunk_id: f"{meta[c.doc_id].company}, a {meta[c.doc_id].sector} company, {c.section}" for c in chunks}
    contextual = ra.BM25Index(chunks, ra.contextual(ctx))
    assert ra.recall_at(contextual, [Q["E2"]], 20)["E2"] > ra.recall_at(title, [Q["E2"]], 20)["E2"]
    assert ra.failure_rate(contextual, ra.QUERIES, 20) < ra.failure_rate(plain, ra.QUERIES, 20)


def test_fresh_gold_is_not_in_the_index():
    ix = ra.BM25Index(ra.chunks_of(LIB.index_view()), ra.title_prefix)
    assert ra.recall_at(ix, [Q["F1"]], 50)["F1"] == 0.0


# ---- grading and routing -------------------------------------------------------------------------
def test_query_checks():
    assert Q["L3"].check("The covenant allows 3.25x net debt to EBITDA.")
    assert not Q["L3"].check("3.5x")
    assert not Q["L1"].check("The sources do not state Halden's covenant; Felcote requires 3.0x.")   # no false pass
    assert Q["L5"].check("The limit for BB+ to BB- is $150m. The sources do not specify 'BB' alone.")   # hedge after the answer
    assert Q["N1"].check("I couldn't find a dividend per share for Ember Analytics.")
    assert Q["E2"].check("Brightwater (0.4x), Quillmere (0.3x) and Pellbrook (0.2x).")
    assert not Q["E2"].check("Brightwater, Quillmere, Pellbrook and Fenwick.")
    assert Q["N1"].check("The library does not contain a dividend per share for Ember Analytics.")
    assert not Q["N1"].check("Ember paid $0.40 per share.")


def test_query_pattern():
    assert ra.query_pattern(Q["E1"].text) == "exhaustive"
    assert ra.query_pattern(Q["E2"].text) == "exhaustive"
    assert ra.query_pattern(Q["M1"].text) == "exhaustive"
    assert all(ra.query_pattern(Q[k].text) == "lookup" for k in ("L1", "L2", "L3", "L4", "L5", "L6", "F1", "N1"))


def test_router_sends_exhaustive_queries_to_agentic_search_without_a_rag_call():
    ix = ra.BM25Index(ra.chunks_of(LIB.index_view()), ra.title_prefix)
    c = fake(("end_turn", "Dunmore, Pellbrook, Varnhold and Tessaly."))
    a = ra.routed_answer(c, ix, ra.LibraryTools(LIB), LIB, Q["E1"])
    assert a.route == "agentic" and "pattern" in a.triggers and a.ok
    assert all("tools" in r for r in c.messages.requests)          # no RAG (tool-less) call was made


def test_router_detects_a_stale_source_and_falls_back_on_insufficient():
    ix = ra.BM25Index(ra.chunks_of(LIB.index_view()), ra.title_prefix)
    a = ra.routed_answer(fake(("end_turn", "Revolver drawings are $180m (update of 2026-03-16).")), ix,
                         ra.LibraryTools(LIB), LIB, Q["F1"])
    assert a.route == "agentic" and any(t.startswith("stale:") and "BRWF" in t for t in a.triggers) and a.ok
    rag_says_no = json.dumps({"answer": "Not in the sources.", "sufficient": False})
    c = fake(("end_turn", rag_says_no), ("end_turn", "The library does not contain a dividend per share for Ember."))
    a = ra.routed_answer(c, ix, ra.LibraryTools(LIB), LIB, Q["N1"])
    assert a.route == "rag→agentic" and a.triggers == ["insufficient"] and a.calls == 2 and a.ok
    rag_ok = json.dumps({"answer": "Minimum interest cover of 3.0x (HLDN-AR-FY2025#debt_and_covenants)", "sufficient": True})
    a = ra.routed_answer(fake(("end_turn", rag_ok)), ix, ra.LibraryTools(LIB), LIB, Q["L1"])
    assert a.route == "rag" and a.ok and a.calls == 1               # HLDN's update predates the index: not stale
    a = ra.routed_answer(fake(("end_turn", "3.25x")), ix, ra.LibraryTools(LIB), LIB, Q["L3"])
    assert a.route == "agentic" and "stale:QLMR" in a.triggers      # company-level staleness is conservative


def test_agent_tools_return_structured_errors_and_truncation():
    t = ra.LibraryTools(LIB)
    err = json.loads(t.run("library_read", {"doc_id": "NOPE"}))
    assert err["error"]["category"] == "validation" and "library_list" in err["error"]["message"]
    r = json.loads(t.run("library_search", {"query": "going concern", "max_hits": 5}))
    assert r["returned"] == 5 and r["truncated"] and r["total_matches"] > 5
    assert {d["company_id"] for d in t.library_list(kind="filing", sector="logistics")} == {"ALDR", "HLDN", "BRHL", "OKFD", "ANCL"}


def test_agentic_loop_runs_tools_and_stops_on_end_turn():
    tool_use = [NS(type="tool_use", id="t1", name="library_list", input={"sector": "logistics"})]
    c = fake(("tool_use", tool_use), ("end_turn", "Halden Logistics had the largest cash balance, $840m."))
    a = ra.agentic_answer(c, ra.LibraryTools(LIB), Q["M1"])
    assert a.calls == 2 and a.ok and a.retrieved == [("library_list", {"sector": "logistics"})]
    sent = c.messages.requests[1]["messages"][-1]["content"][0]
    assert sent["type"] == "tool_result" and sent["tool_use_id"] == "t1"


def test_full_corpus_request_is_stable_and_cached():
    a, b = ra.full_corpus_request(LIB, "q1"), ra.full_corpus_request(LIB, "q2")
    assert a["system"] == b["system"]                                # same prefix for every question
    assert "cache_control" in a["system"][-1] and "cache_control" not in a["system"][0]


def test_contextualize_caches_the_document_and_warms_before_fanning_out():
    d = LIB.docs["HLDN-AR-FY2025"]
    c = fake(*[("end_turn", f"ctx{i}") for i in range(len(d.sections))])
    out = ra.contextualize(c, [d])
    assert len(out) == len(d.sections)
    first = c.messages.requests[0]["messages"][0]["content"]
    assert first[0]["cache_control"] == {"type": "ephemeral"} and "<document>" in first[0]["text"]
    assert d.sections[0][1] in first[1]["text"]                      # the first request is the first chunk


# ---- selection ------------------------------------------------------------------------------------
W = lambda **k: ra.Workload(**{"name": "w", "queries_per_day": 1000, "mix": {"lookup": 1.0}, "p50_latency_s": 10,
                               "max_usd_per_query": 0.05, **k})


def test_selector_rules():
    small = ra.select_architecture(ra.CorpusProfile(25_000, "static"), W())
    assert small.choice.startswith("full-corpus")
    acl = ra.select_architecture(ra.CorpusProfile(25_000, "static", per_user_acl=True), W())
    assert not acl.choice.startswith("full-corpus") and "every user" in acl.rejected["full corpus"]
    big = ra.select_architecture(ra.CorpusProfile(40_000_000, "daily"),
                                 W(mix={"lookup": 0.7, "exhaustive": 0.3}, p50_latency_s=20, needs_current=True))
    assert big.choice.startswith("pre-built RAG") and "agentic" in big.choice
    assert "source_newer_than_index" in big.config["fallback"] and big.config["rerank"].startswith("yes")
    live = ra.select_architecture(ra.CorpusProfile(3_000_000, "realtime", navigable=True),
                                  W(mix={"multi_hop": 0.7, "lookup": 0.3}, p50_latency_s=60, needs_current=True))
    assert live.choice == "agentic search with tools"
    tight = ra.select_architecture(ra.CorpusProfile(40_000_000, "weekly"),
                                   W(mix={"lookup": 0.8, "exhaustive": 0.2}, p50_latency_s=4))
    assert tight.choice.startswith("pre-built RAG") and "not in the index" in tight.choice and all("agentic" not in v for v in tight.config["fallback"].values())


def test_full_corpus_price_crosses_the_long_context_tier():
    below, above = ra.full_corpus_usd(90_000), ra.full_corpus_usd(110_000)
    assert above / 110_000 > 4 * (below / 90_000)                   # Haiku 5.5: every rate is higher above 100K
