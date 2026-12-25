"""Load step 2 and the six tools, without Claude. Each tool test runs with the local files, and with Neon and Astra DB if .env is filled in."""
import asyncio
import os
import re
import sys
from pathlib import Path

import pytest
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import server  # noqa: E402
from connectors import ConnectorError, NeonConnector  # noqa: E402
from data_layer import DataLayer  # noqa: E402
from fakes import FileAstra, FileNeon  # noqa: E402
from load_data import passages, with_vectors  # noqa: E402
from ontology import Ontology  # noqa: E402
from tools import ToolProblem, Tools  # noqa: E402

NAMES = ("NEON_DATABASE_URL", "ASTRA_DB_API_ENDPOINT", "ASTRA_DB_APPLICATION_TOKEN")
LIVE = all(os.environ.get(n) or dotenv_values(ROOT / ".env").get(n) for n in NAMES)


def file_tools():
    layer = DataLayer(neon=object(), astra=object())
    layer.neon, layer.astra = FileNeon(layer.tables), FileAstra(with_vectors(passages(layer), layer.embedder))
    return Tools(layer)


@pytest.fixture(scope="module", params=["files", pytest.param("live", marks=pytest.mark.skipif(not LIVE, reason="Asset1/.env is empty"))])
def t(request):
    return Tools() if request.param == "live" else file_tools()


# Calculated here from the printed numbers, not with the application.
@pytest.mark.parametrize("ratio,cid,year,want", [
    ("cash_ratio", "tencent", 2025, 141041 / 412751), ("quick ratio", "clp", 2025, (22838 - 3717) / 38414),
    ("acid-test ratio", "techtronic", 2025, (8420100 - 4451941) / 5033821), ("current_ratio", "kingboard", 2024, 39500965 / 19511178),
    ("cash flow ratio", "unicom", 2025, 90175 / 266990), ("operating_margin", "clp", 2025, 100 * 14272 / 88018),
    ("net_margin", "kingboard", 2025, 100 * 5106118 / 45375014), ("revenue_growth", "techtronic", 2025, 100 * (15259533 / 14621616 - 1)),
    ("debt_to_equity", "tencent", 2025, (208369 + 126204 + 42618 + 10542) / 1241065), ("free_cash_flow", "techtronic", 2025, 1979.181 - 288.961)])
def test_ratios(t, ratio, cid, year, want):
    r = t.calculate_ratio(ratio, [cid], [year])["results"][0]
    assert r["value"] == pytest.approx(want, abs=.0051) and all("PDF page" in f["source"] for f in r["figures_used"])


def test_every_ratio_has_a_value_or_a_reason(t):
    for rid in t.ont.ratios:
        for r in t.calculate_ratio(rid, fiscal_years=[2024, 2025])["results"]:
            assert (r["value"] is None) == ("missing" in r)
    assert t.calculate_ratio("operating_margin", ["unicom"])["results"][0]["missing"] [0].startswith("the financial statements have no line for Operating profit in 2025")
    assert t.calculate_ratio("revenue_growth", ["clp"], [2024])["results"][0]["missing"] == ["no data for 2023, so Revenue is missing"]
    money = t.calculate_ratio("free_cash_flow")["results"]
    assert {r["company_id"]: r["unit"] for r in money}["techtronic"] == "USD million"


def test_the_two_meanings_of_debt_due_this_year(t):
    y = t.ont.reference_date.year
    ours, theirs = t.get_bank_data("loan_from_us", due_year=y), t.get_company_facts("reported_debt", due_year=y)
    assert ours["fictional"] and all(r["source"].startswith("internal: fictional bank record FICTIONAL-") for r in ours["rows"])
    assert ours["rows"] and all(r["due_date"].startswith(str(y)) for r in ours["rows"])
    assert theirs["total_per_company"] == {
        "Tencent Holdings Limited 2025, RMB million": 53160, "China Unicom (Hong Kong) Limited 2025, RMB million": 1555,
        "CLP Holdings Limited 2025, HKD million": 9673, "Kingboard Holdings Limited 2025, HKD million": 12103.219,
        "Techtronic Industries Company Limited 2025, USD million": 345.063}


def test_a_period_longer_than_the_year_is_not_counted(t):
    f = t.get_company_facts("reported_debt", ["kingboard"], due_year=2029)
    assert [r["in_due_year"] for r in f["rows"]] == ["period is longer than this year"] and f["total_per_company"] == {}


def test_facts_with_a_rule(t):
    assert {r["holder"] for r in t.get_company_facts("controlling_shareholder", ["kingboard"])["rows"]} == {"Hallgain Management Limited"}
    none = t.get_company_facts("controlling shareholder", ["tencent", "clp", "techtronic"])
    assert none["rows"] == [] and len(none["nothing_found_for"]) == 3
    assert all(r["share_percent"] >= 30 for r in t.get_company_facts("controlling_shareholder")["rows"])
    assert {r["role"] for r in t.get_company_facts("top 5 buyers")["rows"]} == {"customer"}
    assert [r["is_current"] for r in t.get_bank_data("internal_rating", ["clp"])["rows"]] == [False, True]


def test_missing_facts_are_reported(t):
    f = t.get_company_facts("principal banker", ["clp", "tencent"])
    assert f["nothing_found_for"] == ["CLP Holdings Limited 2025"] and "full annual report" in f["about_nothing_found"]
    assert "no line for" in t.get_company_facts("gross_profit", ["clp"])["rows"][0]["missing"]
    assert t.get_company_facts("revenue", ["clp"], [2019])["rows"][0]["amount"] is None


@pytest.mark.parametrize("name,want", [("Tencent", "tencent"), ("china unicom", "unicom"), ("CLP", "clp"), ("Kingbord", "kingboard"), ("0669", "techtronic"),
                                       ("Techtronic Industries Co. Ltd.", "techtronic")])
def test_find_company(t, name, want):
    assert t.find_company(name)["company"]["company_id"] == want


@pytest.mark.parametrize("name", ["MTR", "", "Alibaba Group"])
def test_unknown_company(t, name):
    assert t.find_company(name)["status"] == "not_found"


@pytest.mark.parametrize("query,cid,word", [("demand for laminates used in AI servers", "kingboard", "laminate"), ("MILWAUKEE sales growth by region", "techtronic", "MILWAUKEE"),
                                            ("hydrogen as a low-carbon fuel", "clp", "hydrogen"), ("evergreen games", "tencent", "games"), ("cloud computing for government", "unicom", "loud")])
def test_search_over_all_reports(t, query, cid, word):
    p = t.search_reports(query)["passages"]
    assert p[0]["company_id"] == cid and word in p[0]["text"] and re.search(r"external: annual report \w+-AR-2025, PDF page \d+", p[0]["source"])
    assert {x["company_id"] for x in t.search_reports(query, ["clp"])["passages"]} == {"clp"}


def test_problems_have_a_hint(t):
    for call in (lambda: t.calculate_ratio("beta"), lambda: t.calculate_ratio("cash_ratio", ["MTR"]), lambda: t.get_company_facts("loan_from_us"),
                 lambda: t.get_bank_data("reported_debt"), lambda: t.get_company_facts("revenue", due_year=2026), lambda: t.get_bank_data("credit_limit", due_year=2026)):
        with pytest.raises(ToolProblem):
            call()
    assert t.explain_term("quick rate")["term"] == "quick_ratio" and t.explain_term("loan from us")["data"] == "internal"
    assert t.explain_term("EBITDA")["status"] == "not_found"


def test_formulas_allow_only_simple_arithmetic():
    o = Ontology()
    o.ratios["bad"] = {"formula": "__import__('os').getcwd()", "unit": "ratio"}
    with pytest.raises(ValueError):
        o.calculate("bad", lambda t, s: 1)


# ---- nothing hard-coded --------------------------------------------------------------------------------------------
def test_code_contains_no_term_and_no_company():
    o, meta = Ontology(), DataLayer(neon=object(), astra=object())
    companies = [r["company_id"] for r in FileNeon(meta.tables).select("company", ["company_id"])]
    for file in ("tools.py", "server.py", "data_layer.py", "connectors.py", "ontology.py"):
        code = (ROOT / file).read_text()
        words = set(re.findall(r"[a-z_]+", "\n".join(re.findall(r"\"[^\"\n]*\"|'[^'\n]*'", code))))
        assert not words & ({x for g in (o.ratios, o.facts) for x in g if "_" in x} | {x for x in o.figures if "_" in x} | set(companies)), file


def test_a_new_ratio_needs_only_an_ontology_entry(tmp_path):
    new = "ratios:\n  equity_ratio: {name: Equity ratio, meaning: share of equity, formula: equity / total_assets, unit: percent}\n"
    (tmp_path / "o.yaml").write_text((ROOT / "ontology.yaml").read_text().replace("ratios:\n", new, 1))
    layer = DataLayer(neon=object(), astra=object())
    layer.neon = FileNeon(layer.tables)
    tools = Tools(layer, Ontology(tmp_path / "o.yaml"))
    assert tools.calculate_ratio("equity ratio", ["clp"])["results"][0]["value"] == pytest.approx(100 * 117425 / 238644, abs=.0051)
    listed = asyncio.run(server.build_server(tools).list_tools())
    assert "equity_ratio" in str(next(x for x in getattr(listed, "tools", listed) if x.name == "calculate_ratio"))


def test_every_amount_has_a_unit(t):
    for fid in t.ont.facts:
        rows = (t.get_bank_data if t.data.is_internal(fid) else t.get_company_facts)(fid)["rows"]
        assert all(r["unit"] == f"{r['currency']} million" for r in rows if r.get("amount") is not None), fid


def test_free_formula(t):
    """Not in the ontology: the user of the tool brings the formula."""
    r = t.calculate("Asset turnover", "revenue / total_assets", ["clp"])["results"][0]
    assert r["value"] == pytest.approx(88018 / 238644, abs=.0051) and r["unit"] == "number" and len(r["figures_used"]) == 2
    r = t.calculate("Working capital", "current_assets - current_liabilities", ["clp"], [2025])["results"][0]
    assert (r["value"], r["unit"]) == (22838 - 38414, "HKD million")
    assert t.calculate("Share", "610 / 800 * 100")["results"][0]["value"] == 76.25
    assert t.calculate("Growth", "(turnover / previous(turnover) - 1) * 100", ["clp"], [2024])["results"][0]["missing"]
    for bad in ("revenue + 5", "__import__('os')", "revenue ** 2", "revenue.x", "profit_of_apple / 2", "1 / 0", "(", "", "'a' * 9", "1+" * 400 + "1"):
        with pytest.raises(ToolProblem):
            t.calculate("x", bad, ["clp"])


def test_mcp_server(t):
    """The same tools through a real MCP client connection."""
    from mcp import Client

    async def go():
        async with Client(server.build_server(t)) as c:
            return ((await c.list_tools()).tools, await c.call_tool("calculate_ratio", {"ratio": "cash_ratio", "company_ids": ["clp"]}),
                    await c.call_tool("calculate_ratio", {"ratio": "cash_ratio", "company_ids": ["XXX"]}))
    listed, good, bad = asyncio.run(go())
    assert len(listed) == 7 and all(x.annotations.read_only_hint for x in listed)
    props = {x.name: x.input_schema["properties"] for x in listed}
    assert set(props["calculate_ratio"]["ratio"]["enum"]) == set(t.ont.ratios)
    assert set(props["get_company_facts"]["fact"]["enum"]) | set(props["get_bank_data"]["item"]["enum"]) == set(t.ont.figures) | set(t.ont.facts)
    assert not good.is_error and good.structured_content["results"][0]["value"] == .1
    assert bad.is_error and "find_company" in bad.content[0].text


@pytest.mark.skipif(not LIVE, reason="Asset1/.env is empty")
def test_live_connection_refuses_changes():
    import psycopg
    layer = DataLayer()
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        layer.neon.connection().execute("DELETE FROM asset1.loan WHERE false")     # deletes nothing, even if it were allowed


def test_connection_problem_shows_no_details(monkeypatch):
    monkeypatch.setenv("NEON_DATABASE_URL", "postgresql://someone@localhost:1/none")
    with pytest.raises(ConnectorError) as e:
        NeonConnector("asset1").select("loan", ["loan_id"])
    assert "someone" not in str(e.value) and "localhost" not in str(e.value)
