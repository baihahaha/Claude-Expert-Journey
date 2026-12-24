"""Offline tests for orchestration (M03.4): briefs, partitions, provenance, coverage, conflicts, retries, review."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import filings  # noqa: E402
import orchestration as o  # noqa: E402
from test_agent_loop import Msg, Script, Text, Use  # noqa: E402


def claim(metric, value, quote, kind="filing", section="liquidity", item=""):
    return {"metric": metric, "item": item, "value": value, "quote": quote, "source_kind": kind, "section": section}


def submit(status, claims, errors=()):
    return Use("submit_findings", {"status": status, "claims": claims, "coverage_notes": "n", "errors": list(errors)})


BRIEF = o.make_brief("DNMR", ["liquidity"], as_of="2026-12-22")
CASH = claim("cash", "$35m", "Cash of $35m.")
UPD = claim("going_concern", "no longer exists", "material uncertainty disclosed in the FY2025 annual report no longer exists",
            kind="trading_update", section="")


def test_brief_full_is_explicit_thin_is_not():
    full, thin = BRIEF.render(), o.make_brief("DNMR", ["liquidity"], style="thin").render()
    assert "2026-12-22" in full and "Trading updates" in full and "verbatim" not in thin
    assert "Look into DNMR" in thin and "As of" not in thin


def test_partition_detects_overlap_and_gaps():
    bs = [o.make_brief("BRWF", ["liquidity"]), o.make_brief("BRWF", ["revenue"]), o.make_brief("XXXX", ["revenue"])]
    p = o.check_partition(bs, ["BRWF", "DNMR"])
    assert p["overlap"] == {"BRWF": ["sub-BRWF", "sub-BRWF"]} and p["missing"] == ["DNMR"] and p["outside"] == ["XXXX"]


def test_verify_claim_paths():
    read = {("filing", "liquidity"), ("trading_update", "")}
    assert o.verify_claim("DNMR", CASH, read) == ("2025-12-31", None)
    assert o.verify_claim("DNMR", UPD, read) == ("2026-02-20", None)                      # date from the source
    assert "never read" in o.verify_claim("DNMR", UPD, {("filing", "liquidity")})[1]
    assert "quote not found" in o.verify_claim("DNMR", claim("cash", "$53m", "Cash of $53m."), read)[1]
    assert "not in the quote" in o.verify_claim("DNMR", claim("cash", "$350m", "Cash of $35m."), read)[1]


def test_coverage_from_trace_overrides_self_report():
    c = Script([Msg("tool_use", Use("get_section", {"company_id": "DNMR", "section": "liquidity"})),
                Msg("tool_use", submit("complete", [CASH, UPD])),           # cites an update it never read
                Msg("end_turn", Text("done"))])
    r = o.run_subagent(c, BRIEF)
    assert r.reported_status == "complete" and r.status == "partial"
    assert r.missing == ["trading_update"] and len(r.claims) == 1 and "never read" in r.rejected[0][1]
    assert r.claims[0].source_date == filings.FILING_DATE


def test_scope_guard_denies_other_company_and_section():
    c = Script([Msg("tool_use", Use("get_section", {"company_id": "BRWF", "section": "liquidity"}),
                    Use("get_section", {"company_id": "DNMR", "section": "outlook"})),
                Msg("end_turn", Text("gave up"))])
    r = o.run_subagent(c, BRIEF)
    blocked = [b for b in c.requests[1]["messages"][-1]["content"] if b.get("type") == "tool_result"]
    assert all(b["is_error"] and "outside" in b["content"] for b in blocked)
    assert r.read == [] and r.status == "failed" and r.errors[-1]["type"] == "no_submission"


def test_subagent_crash_becomes_structured_failure():
    class Boom:
        class messages:
            @staticmethod
            def create(**kw):
                raise TimeoutError("request timeout")
    r = o.run_subagent(Boom(), BRIEF)
    assert r.status == "failed" and r.errors[0]["type"] == "TimeoutError" and r.retryable


def mk(cid, metric, value, date, item="", n=1):
    return o.Claim(f"{cid}-{n}", cid, metric, item, value, "q", "filing", "", date, "s")


def test_conflicts_need_different_dates_and_values():
    cs = [mk("BRWF", "covenant_headroom", "0.4x", "2025-12-31", item="net debt / EBITDA"),
          mk("BRWF", "covenant_headroom", "0.6x", "2026-03-16", n=2),                      # item drift ignored
          mk("CBGE", "segment_revenue", "$4,100m", "2025-12-31", "Generation"),
          mk("CBGE", "segment_revenue", "$2,900m", "2026-01-30", "Networks"),              # different segment
          mk("ALDR", "cash", "$610m", "2025-12-31"), mk("ALDR", "cash", "$610m", "2026-01-01", n=2)]
    k = o.find_conflicts(cs)
    assert [(x.company_id, x.metric) for x in k] == [("BRWF", "covenant_headroom")]
    assert k[0].current[:2] == ("2026-03-16", "0.6x")


def test_unsupported_numbers():
    cs = [mk("BRWF", "covenant_headroom", "0.6x", "2026-03-16"), mk("BRWF", "cash", "$140m", "2025-12-31")]
    assert o.unsupported_numbers("Headroom 0.6x, cash $140m, borrowings $990m, ratio 1.2x.", cs) == ["$990m", "1.2x"]


class Fake:
    """Thread-safe fake: subagents read every source then submit verbatim claims; synthesis and review succeed."""

    def __init__(self):
        self.messages, self.calls = self, []

    def create(self, **kw):
        self.calls.append(kw.get("system", "")[:20])
        msgs = kw["messages"]
        if "independent reviewer" in kw.get("system", ""):
            return Msg("end_turn", Text(json.dumps({"verdict": "pass", "issues": []})))
        if "credit committee notes" in kw.get("system", ""):
            return Msg("end_turn", Text("note"))
        brief = msgs[0]["content"] if isinstance(msgs[0]["content"], str) else msgs[0]["content"][0]["text"]
        cid = brief.split("Scope: company ")[1].split(";")[0]
        secs = brief.split("filing sections ")[1].split(".")[0].split(", ")
        if len(msgs) == 1:
            return Msg("tool_use", *[Use("get_section", {"company_id": cid, "section": s}) for s in secs],
                       Use("get_trading_update", {"company_id": cid}))
        last = msgs[-1]["content"]
        if any(b.get("tool_use_id") and "Submission recorded" in str(b.get("content")) for b in last):
            return Msg("end_turn", Text("done"))
        claims = []
        for s in secs:
            txt = filings.get_section(cid, s)
            q = txt.split(". ")[0].rstrip(".") + "."
            claims.append(claim("other", (o._numbers(q) or ["x"])[0] if o._numbers(q) else "", q, section=s))
        return Msg("tool_use", submit("complete", claims))


def test_orchestrate_retry_wave_recovers_flaky_subagent():
    f = Fake()
    r = o.orchestrate_research(f, "q", sector="consumer retail", sections=("liquidity",), as_of="2026-12-22",
                               registry_factory=o.flaky_registry({"FNWK": 1}), max_workers=3)
    events = [e["event"] for e in r.trace]
    assert "retry_wave" in events and events[-1] == "review"
    first = [a for a in r.attempts if a.brief.company_id == "FNWK"]
    assert [a.attempt for a in first] == [1, 2] and first[0].status != "complete" and first[0].retryable
    assert r.coverage == {"BRWF": "complete", "DNMR": "complete", "FNWK": "complete"}
    assert r.report == "note" and r.reviews[0]["verdict"] == "pass" and r.partition["overlap"] == {}
