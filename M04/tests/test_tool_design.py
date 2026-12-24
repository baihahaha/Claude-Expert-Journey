"""Offline tests for M04.1: tool_design, finance_tools, lakehouse. No API calls."""
import json
from types import SimpleNamespace

import pytest

from claudekit.tool_exchange import ExchangePolicy, ToolExchange, ToolFailure
from integrationkit import finance_tools as ft
from integrationkit import lakehouse as lh
from integrationkit import tool_design as td


# ---- error contract ---------------------------------------------------------------------
def test_tool_error_is_a_toolfailure_with_json_payload():
    e = td.ToolError("not_found", "No company 'BWF'.", hint="Call filings_list_companies.")
    assert isinstance(e, ToolFailure) and e.kind == "not_found" and not e.retryable
    body = json.loads(e.message)["error"]
    assert body == {"category": "not_found", "retryable": False, "message": "No company 'BWF'.",
                    "hint": "Call filings_list_companies."}
    assert td.ToolError("unavailable", "down", retry_after_s=30).retryable


def test_wire_forms():
    e = td.ToolError("rate_limited", "slow down", retry_after_s=5)
    r = td.as_tool_result("toolu_1", e)
    assert r["is_error"] is True and json.loads(r["content"])["error"]["retry_after_s"] == 5
    m = td.as_mcp_result(e)
    assert m["isError"] is True and m["structuredContent"]["error"]["category"] == "rate_limited"
    ok = td.as_mcp_result({"total": 0})
    assert ok["isError"] is False and ok["structuredContent"] == {"total": 0}


def _tool_use(name, inp, id_="toolu_1"):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=inp)


def test_exchange_sends_structured_error_unchanged():
    reg = ft.build_registry()
    ex = ToolExchange(None, reg, reg.compile(model="claude-haiku-5-5"), ExchangePolicy())
    msg = SimpleNamespace(content=[_tool_use("filings_get_section", {"company_id": "BWF", "section": "liquidity"})],
                          stop_reason="tool_use")
    recs, _ = ex.execute(msg)
    assert recs[0].status == "failed" and recs[0].is_error
    assert json.loads(recs[0].content)["error"]["category"] == "not_found"


# ---- empty vs failure -------------------------------------------------------------------------
def test_empty_exposure_is_success_not_error():
    out = ft.h_exposures(ft.ExposuresIn(company_id="EMBR"))
    assert out["total"] == 0 and out["results"] == [] and "no such exposure" in out["note"]
    with pytest.raises(ToolFailure):
        ft.empty_as_error(ft.h_exposures)(ft.ExposuresIn(company_id="EMBR"))
    assert ft.masked_failure(ft.h_exposures)(ft.ExposuresIn(company_id="BRWF")) == []   # the anti-pattern


def test_no_update_is_empty_result():
    out = ft.h_update(ft.CompanyIn(company_id="ALDR"))
    assert out["total"] == 0 and "normal" in out["note"]


# ---- shaping --------------------------------------------------------------------------------
def test_exposures_totals_cover_all_rows_and_cursor_pages():
    a = ft.ExposuresIn(company_id="BRWF", limit=10)
    first = ft.h_exposures(a)
    truth = lh.drawn_by_desk("BRWF")
    assert first["totals"]["drawn_musd"] == pytest.approx(sum(truth.values()), abs=0.2)
    assert first["returned"] == 10 and set(first["results"][0]) == set(ft.CONCISE_FIELDS)
    second = ft.h_exposures(a.model_copy(update={"cursor": first["next_cursor"]}))
    assert second["results"][0]["facility_id"] != first["results"][0]["facility_id"]
    with pytest.raises(td.ToolError):                       # cursor bound to the query
        ft.h_exposures(ft.ExposuresIn(company_id="BRWF", desk="markets", cursor=first["next_cursor"]))


def test_group_by_desk_matches_truth_and_is_small():
    out = ft.h_exposures(ft.ExposuresIn(company_id="BRWF", group_by="desk"))
    got = {r["desk"]: r["drawn_musd"] for r in out["results"]}
    assert got == lh.drawn_by_desk("BRWF")
    dump = json.dumps(lh.exposures("BRWF"))
    assert td.result_tokens(out) * 10 < td.result_tokens(dump)


# ---- idempotency ---------------------------------------------------------------------------------
def _req(**kw):
    base = dict(company_id="ALDR", case_id="CR-3107", new_limit_musd=900, explanation="Growth capex.")
    return ft.LimitChangeIn(**{**base, **kw})


def test_lost_response_retry_creates_one_effect_with_key_two_without():
    for idem, effects in ((True, 1), (False, 2)):
        sys_ = lh.CreditSystem()
        h = ft.lost_response(1)(ft.make_limit_change(sys_, idempotency=idem))
        with pytest.raises(td.ToolError) as e:
            h(_req())
        assert e.value.category is td.ErrorCategory.TIMEOUT and e.value.retryable
        out = h(_req(explanation="Reworded on retry."))
        assert sys_.effects == effects
        assert ("note" in out) == idem


def test_same_key_different_material_args_is_conflict():
    sys_ = lh.CreditSystem()
    h = ft.make_limit_change(sys_)
    h(_req())
    with pytest.raises(td.ToolError) as e:
        h(_req(new_limit_musd=950))
    assert e.value.category is td.ErrorCategory.CONFLICT and sys_.effects == 1


def test_semantic_key_ignores_transport_and_free_text():
    k1 = td.semantic_key("t", {"company_id": "ALDR", "case_id": "CR-1", "explanation": "a"}, ("company_id", "case_id"))
    k2 = td.semantic_key("t", {"company_id": "ALDR", "case_id": "CR-1", "explanation": "b"}, ("company_id", "case_id"))
    assert k1 == k2
    with pytest.raises(td.ToolError):
        td.semantic_key("t", {"company_id": "ALDR"}, ("company_id", "case_id"))


def test_idempotency_store_replay_and_conflict():
    st, calls = td.IdempotencyStore(), []
    fn = lambda: calls.append(1) or {"id": len(calls)}  # noqa: E731
    assert st.run("k", "fp1", fn) == ({"id": 1}, False)
    assert st.run("k", "fp1", fn) == ({"id": 1}, True) and len(calls) == 1
    with pytest.raises(td.ToolError):
        st.run("k", "fp2", fn)


# ---- review, MCP form, designs -----------------------------------------------------------------
def test_project_a_toolset_passes_review_and_contract_lint():
    issues = td.design_review(ft.SPECS, ft.META, contract_lint=True)
    assert [i for i in issues if i.level in ("error", "warning")] == []


def test_review_flags_bad_designs():
    frag = td.design_review(ft.FRAGMENTED)
    assert any(i.tool == "submit" and "idempotency" in i.message for i in frag)
    assert any("catch-all" in i.message for i in frag)
    assert any(i.tool == "*" and "30 tools" in i.message for i in td.design_review(ft.SPECS + ft.distractors()))


def test_mcp_tool_annotations():
    w = td.mcp_tool(ft.LIMIT_CHANGE, ft.META[ft.LIMIT_CHANGE.name])
    assert w["annotations"] == {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True,
                                "openWorldHint": False}
    assert w["inputSchema"]["required"] == ["company_id", "case_id", "new_limit_musd", "explanation"]
    assert td.mcp_tool(ft.SECTION)["annotations"]["readOnlyHint"] is True


def test_designs_compile_and_scoped_is_smaller():
    sizes = {n: len(json.dumps(d.tools("claude-haiku-5-5")[0])) for n, d in ft.designs().items()}
    assert sizes["scoped"] < sizes["consolidated"] < sizes["bloated"]


def test_selection_eval_with_fake_client():
    class Fake:
        class messages:
            @staticmethod
            def create(**req):
                name = "filings_get_section" if "revenue" in req["messages"][0]["content"] else None
                content = [_tool_use(name, {})] if name else [SimpleNamespace(type="text", text="x")]
                return SimpleNamespace(content=content, stop_reason="tool_use" if name else "end_turn",
                                       usage=SimpleNamespace(input_tokens=100))
    cases = [td.Case("a", "BRWF revenue?", "section"), td.Case("b", "define headroom", None),
             td.Case("c", "list retail", "list")]
    rows = td.selection_eval(Fake, ft.designs()["consolidated"], cases)
    assert [r["ok"] for r in rows] == [True, True, False]
    s = td.selection_summary(rows)[0]
    assert s["accuracy"] == "2/3" and s["misses"] == "c->None"
