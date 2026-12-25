"""Load step 1: are the tables a true copy of the report pages? The expected numbers were read from the PDF pages by hand."""
import csv
import sys
from decimal import Decimal as D
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]
import read_reports as rr  # noqa: E402
from ontology import Ontology  # noqa: E402


def table(name, kind="external"):
    return list(csv.DictReader((ROOT / f"data/{kind}/tables/{name}.csv").open()))


FIG = {(r["company_id"], int(r["fiscal_year"]), r["term"]): r for r in table("figure")}
BY_HAND = {  # in million, from the pages of the reports
    ("tencent", 2025): dict(revenue="751766", current_assets="595460", inventories="530", cash="141041", current_liabilities="412751",
                            short_term_debt="53160", long_term_debt="334573", equity="1241065", operating_profit="241562"),
    ("tencent", 2024): dict(revenue="660257", current_liabilities="396909", net_change_in_cash="-40160", operating_cash_flow="258521"),
    ("unicom", 2025): dict(revenue="392223", current_assets="168959", inventories="2431", cash="25109", current_liabilities="266990",
                           short_term_debt="1555", long_term_debt="3928", equity="370867", capital_expenditure="67641"),
    ("unicom", 2024): dict(revenue="389589", net_change_in_cash="-19318", total_liabilities="307667"),
    ("clp", 2025): dict(revenue="88018", current_assets="22838", inventories="3717", cash="3905", current_liabilities="38414",
                        short_term_debt="9673", long_term_debt="52156", equity="117425", capital_expenditure="15539", dividends_paid="7958"),
    ("clp", 2024): dict(revenue="90964", operating_profit="14903", total_assets="233713", total_liabilities="123595"),
    ("kingboard", 2025): dict(revenue="45375.014", current_assets="42466.919", inventories="4613.125", cash="3474.539", equity="69838.716",
                              current_liabilities="22925.566", capital_expenditure="3734.022", total_assets="103876.082"),
    ("kingboard", 2024): dict(revenue="43093.252", net_profit="2103.331", net_change_in_cash="688.037"),
    ("techtronic", 2025): dict(revenue="15259.533", current_assets="8420.1", inventories="4451.941", cash="1677.729", equity="6958.454",
                               current_liabilities="5033.821", short_term_debt="345.063", long_term_debt="629.671", operating_cash_flow="1979.181"),
    ("techtronic", 2024): dict(revenue="14621.616", dividends_paid="486.103", total_assets="12890.489")}


@pytest.mark.parametrize("cid,year,term,want", [(c, y, t, v) for (c, y), f in BY_HAND.items() for t, v in f.items()])
def test_figures_match_the_pages(cid, year, term, want):
    assert D(FIG[cid, year, term]["amount"]) == D(want)


def test_figures_that_a_report_does_not_have_are_not_invented():
    without = {c for c in rr.REPORTS if (c, 2025, "operating_profit") not in FIG}
    assert without == {"unicom", "kingboard", "techtronic"}       # their income statements have no such line
    assert ("clp", 2025, "gross_profit") not in FIG and ("kingboard", 2025, "trade_receivables") not in FIG


def test_currencies():
    assert {r["company_id"]: r["currency"] for r in table("company")} == {
        "tencent": "RMB", "unicom": "RMB", "clp": "HKD", "kingboard": "HKD", "techtronic": "USD"}


def test_saved_readings_pass_all_checks():
    """Each number and name is on its page, the accounting rules hold, segments and debt add up to the statements."""
    for key in rr.REPORTS:
        figures, facts, problems = rr.read_company(key, Ontology(), again=False)
        assert problems == [] and len(figures) >= 40


def test_the_checks_find_wrong_readings():
    pages = {7: "Revenue 1,234 1,100\nABC Holdings Limited 12.10"}
    assert rr.on_page("1,234", 7, pages) is None and rr.on_page(12.1, 7, pages) is None and rr.on_page("ABC Holdings\nLimited", 7, pages) is None
    assert rr.on_page("1,235", 7, pages) and rr.on_page("ABD Holdings", 7, pages) and rr.on_page("1,234", 8, pages) and rr.on_page(234, 7, pages)
    line = lambda n: [{"label": "x", "printed": n, "page": 1}]
    read = {"currency": "HKD", "unit": "thousand", "figures": [{"term": t, "fiscal_year": 2025, "lines": line(n)} for t, n in
            (("revenue", "10,000,000"), ("cost_of_sales", "(4,000,000)"), ("gross_profit", "7,000,000"))]}
    rows, problems = rr.figure_rows("clp", read, {1: "10,000,000 (4,000,000) 7,000,000"}, Ontology())
    assert len(problems) == 1 and "gross_profit is not true" in problems[0] and rows[1]["amount"] == 4000


@pytest.mark.parametrize("text,want", [("(1,513.5)", "-1513.5"), ("( 589,422)", "-589422"), ("– 12", "-12"), ("7", "7"), ("HK$5", "5")])
def test_printed_numbers(text, want):
    assert rr.amount(text) == D(want)


def test_facts_match_the_pages():
    s = {(r["company_id"], r["holder"], r["position"]): r["share_percent"] for r in table("shareholder")}
    assert s["kingboard", "Hallgain Management Limited", "long"] == "43.57" and s["techtronic", "BlackRock, Inc.", "short"] == "0.05"
    assert sum(c == "clp" for c, _, _ in s) == 12
    p = {(r["company_id"], r["role"], r["item"]): (r["comparison"], r["share_percent"], r["partner"]) for r in table("trading_partner")}
    assert p["techtronic", "customer", "largest"] == ("about", "45.4", "")
    assert p["clp", "supplier", "third largest"][1:] == ("11.02", "PetroChina International South China Co., Ltd. (PCISC)")
    assert p["unicom", "customer", "five largest together"][0] in ("less than", "not more than")
    assert {r["bank"] for r in table("cooperating_bank") if r["company_id"] == "tencent"} == {
        "Bank of China Limited", "The Hongkong and Shanghai Banking Corporation Limited"}
    assert {(r["person"].split()[-1], r["change"], r["change_date"]) for r in table("management_change") if r["company_id"] == "kingboard"} == {
        ("Maosheng", "left", "2025-10-17"), ("Man", "left", "2026-02-28"), ("Liyin", "joined", "2026-02-28")}


def test_bank_data_is_labelled_fictional_and_makes_sense():
    limit = {r["company_id"]: int(r["amount"]) for r in table("credit_limit", "internal")}
    today = str(Ontology().reference_date)
    for name in ("credit_limit", "loan", "internal_rating"):
        assert all(r["record_id"].startswith("FICTIONAL-") for r in table(name, "internal"))
    for c in rr.REPORTS:
        loans = [r for r in table("loan", "internal") if r["company_id"] == c]
        assert loans and sum(int(r["amount"]) for r in loans) <= limit[c]
        assert all(r["start_date"] < today < r["due_date"] for r in loans)
