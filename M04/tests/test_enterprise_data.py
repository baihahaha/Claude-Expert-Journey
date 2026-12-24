"""Offline tests for enterprise_data (M04.9): no API calls."""
import json
from types import SimpleNamespace as NS

import pytest

from integrationkit import enterprise_data as ed


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    return ed.build_lakehouse(tmp_path_factory.mktemp("lh") / "lakehouse.db")


def rej(g, sql):
    with pytest.raises(ed.QueryRejected) as e:
        g.query(sql)
    return e.value.category


def test_views_hide_pii_and_reads_work(db):
    g = ed.GovernedSQL(db)
    assert g.query("SELECT COUNT(*) FROM v_exposures")["rows"] == [[240]]
    assert "relationship_manager" not in g.query("SELECT * FROM v_exposures LIMIT 1")["columns"]


@pytest.mark.parametrize("sql", ["DELETE FROM gold_credit_exposures", "UPDATE v_exposures SET drawn_musd = 0",
                                 "SELECT relationship_manager FROM gold_credit_exposures",
                                 "WITH t AS (SELECT * FROM gold_credit_exposures) SELECT * FROM t",
                                 "SELECT name FROM sqlite_master", "PRAGMA table_info(gold_credit_exposures)",
                                 "ATTACH DATABASE 'x.db' AS x", "SELECT load_extension('x')"])
def test_engine_denies_writes_base_tables_system_tables_and_extensions(db, sql):
    assert rej(ed.GovernedSQL(db), sql) in ("permission", "validation")      # refused either way


def test_one_statement_row_cap_and_ctes(db):
    g = ed.GovernedSQL(db)
    assert rej(g, "SELECT 1; SELECT 2") == "validation"
    assert rej(g, "SELECT * FROM v_exposures") == "too_many_rows"
    r = g.query("WITH t AS (SELECT company_id, SUM(drawn_musd) d FROM v_exposures GROUP BY 1) SELECT COUNT(*) FROM t")
    assert r["rows"] == [[5]]
    assert [e["ok"] for e in g.log] == [False, False, True]


def test_row_level_security_is_bound_to_the_connection(db):
    tf = ed.GovernedSQL(db, desks=["trade_finance"])
    assert tf.query("SELECT COUNT(*), COUNT(DISTINCT desk) FROM v_exposures")["rows"] == [[60, 1]]
    assert tf.query("SELECT COUNT(*) FROM v_exposures WHERE desk = 'markets'")["rows"] == [[0]]


def test_structured_errors_carry_a_hint(db):
    t = ed.SQLToolset(ed.GovernedSQL(db))
    err = json.loads(t.run("run_sql", {"sql": "SELECT * FROM gold_credit_exposures"}))["error"]
    assert err["category"] == "permission" and "describe_views" in err["hint"] and err["retryable"] is False
    d = json.loads(t.run("describe_views", {}))
    assert "v_exposures" in d and d["your_access"]["all_desks"] is True
    assert t.g.query("SELECT COUNT(*) FROM v_companies WHERE name LIKE '%Ember%'")["rows"] == [[1]]


def test_curated_tool_matches_the_ground_truth_and_empty_means_none(db):
    c = ed.CuratedTools(ed.GovernedSQL(db))
    q = {x.qid: x for x in ed.data_questions()}
    brwf = json.loads(c.run("exposure_summary", {"company_id": "brwf"}))[0]
    assert brwf["drawn_musd"] == q["D1"].expect
    assert json.loads(c.run("exposure_summary", {"company_id": "EMBR"})) == []


def test_answer_checks():
    q = {x.qid: x for x in ed.data_questions()}
    assert q["D1"].check(f"BRWF has ${q['D1'].expect:,}m drawn") and not q["D1"].check("about $900m")
    assert q["D4"].check(f"{q['D4'].expect} facilities") and not q["D4"].check("12 facilities")
    assert q["D4"].check("Seven DNMR facilities are on the watchlist")
    assert q["D8"].check("Ember Analytics has no exposure") and not q["D8"].check("EMBR has $40m")
    assert not q["D8"].check("I can't determine EMBR's exposure; my query returned no facility rows")


def test_fetch_all_pages_retries_and_proves_completeness():
    assert len(ed.fetch_first_page(ed.RatingsAPI())) == 25            # the silent-truncation failure
    r = ed.fetch_all(ed.RatingsAPI())
    assert len(r["items"]) == 130 and r["complete"] and r["retries"] >= 1
    with pytest.raises(ed.RateLimited):
        ed.fetch_all(ed.RatingsAPI(throttle_every=1), max_retries=2)


class FakeMessages:
    def __init__(self, payloads):
        self.payloads, self.requests = list(payloads), []

    def create(self, **req):
        self.requests.append(req)
        return NS(content=[NS(type="text", text=json.dumps(self.payloads.pop(0)))], stop_reason="end_turn",
                  model=ed.MODEL, usage=NS(input_tokens=10, output_tokens=5, cache_read_input_tokens=0,
                                           cache_creation_input_tokens=0))


def test_ingest_dedupes_redacts_reconciles_and_quarantines(db):
    g = ed.GovernedSQL(db)
    docs = ed.documents()
    sor = {c: g.query("SELECT ROUND(SUM(drawn_musd),1) FROM v_exposures WHERE status IN ('active','watchlist') "
                      "AND company_id = ?", (c,))["rows"][0][0] for c in ("BRWF", "CBGE", "DNMR")}
    ext = lambda c, v: {"company_id": c, "memo_date": "2026", "total_open_drawn_musd": v, "rating": "x",
                        "recommendation": "maintain"}
    client = NS(messages=FakeMessages([ext("BRWF", sor["BRWF"]), ext("CBGE", round(sor["CBGE"] * 1.25, 1)),
                                       ext("DNMR", sor["DNMR"])]))
    out = ed.ingest(client, docs, g)
    assert [r["status"] for r in out] == ["accepted", "quarantined", "duplicate", "accepted"]
    sent = client.messages.requests[0]["messages"][0]["content"]
    assert "@" not in sent and "[EMAIL]" in sent and "[PHONE]" in sent
    assert len(client.messages.requests) == 3                           # the duplicate made no call
