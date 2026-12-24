"""Apply the credit-desk screening rubric to figures.json (standard library only).

Usage: python screen.py figures.json      (or "-" to read stdin)
Prints a JSON list with one result per company. Exit 2 on invalid input, with the reason on stderr.
"""
import json
import sys

RUBRIC_VERSION = 1
SEGMENT_TOLERANCE = 0.01        # 1% of total revenue
MATURITY_WINDOW_MONTHS = 12
REVOLVER_AMBER = 0.80
HEADROOM_AMBER_X = 0.5
ORDER = {"GREEN": 0, "AMBER": 1, "RED": 2, "DATA": 3}
REQUIRED = ("company_id", "as_of", "total_revenue", "segments", "cash", "borrowings")


def months_between(as_of, ym):
    y0, m0 = int(as_of[:4]), int(as_of[5:7])
    y1, m1 = int(ym[:4]), int(ym[5:7])
    return (y1 - y0) * 12 + (m1 - m0)


def check(name, status, reason="", outcome="GREEN"):
    return {"check": name, "status": status, "reason": reason, "outcome": outcome if status == "fail" else "GREEN"}


def screen(f):
    missing = [k for k in REQUIRED if k not in f]
    if missing:
        raise ValueError(f"{f.get('company_id', '?')}: missing fields {missing}")
    checks = []
    total, segs = f["total_revenue"], f["segments"] or {}
    if total is None or not segs:
        checks.append(check("segment_integrity", "not_assessed", "total or segments not stated"))
    else:
        s = sum(segs.values())
        gap = total - s
        ok = abs(gap) <= SEGMENT_TOLERANCE * total
        checks.append(check("segment_integrity", "pass" if ok else "fail",
                            "" if ok else f"segments sum to {s:,.0f} but total revenue is {total:,.0f} (gap {gap:,.0f})",
                            "DATA"))
    mat = f.get("nearest_maturity")
    if not mat:
        checks.append(check("maturity_wall", "not_assessed", "nearest maturity not stated"))
    else:
        m = months_between(f["as_of"], mat)
        bad = m <= MATURITY_WINDOW_MONTHS and not f.get("refinancing_agreed")
        checks.append(check("maturity_wall", "fail" if bad else "pass",
                            f"maturity {mat} is {m} months after {f['as_of']} with no refinancing agreed" if bad else "",
                            "RED"))
    gc = f.get("going_concern_uncertainty")
    checks.append(check("going_concern", "not_assessed" if gc is None else ("fail" if gc else "pass"),
                        "filing states a material uncertainty about going concern" if gc else "", "RED"))
    lim, drawn = f.get("revolver_limit"), f.get("revolver_drawn")
    util = None
    if not lim or drawn is None:
        checks.append(check("revolver_utilisation", "not_assessed", "revolver limit or drawn amount not stated"))
    else:
        util = drawn / lim
        bad = util >= REVOLVER_AMBER
        checks.append(check("revolver_utilisation", "fail" if bad else "pass",
                            f"revolver {util:.0%} drawn (threshold {REVOLVER_AMBER:.0%})" if bad else "", "AMBER"))
    hr = f.get("covenant_headroom_x")
    if hr is None:
        checks.append(check("covenant_headroom", "not_assessed", "covenant headroom not stated"))
    else:
        bad = hr < HEADROOM_AMBER_X
        checks.append(check("covenant_headroom", "fail" if bad else "pass",
                            f"covenant headroom {hr}x is below {HEADROOM_AMBER_X}x" if bad else "", "AMBER"))
    if checks[0]["status"] == "fail":
        rating = "DATA"
    else:
        rating = max((c["outcome"] for c in checks), key=ORDER.get)
    cash, debt = f["cash"], f["borrowings"]
    metrics = {
        "net_debt_musd": None if cash is None or debt is None else round(debt - cash, 1),
        "cash_cover": None if not debt or cash is None else round(cash / debt, 2),
        "revolver_utilisation_pct": None if util is None else round(100 * util, 1),
    }
    return {"company_id": f["company_id"], "as_of": f["as_of"], "rating": rating, "rubric_version": RUBRIC_VERSION,
            "checks": checks, "metrics": metrics}


def main(argv):
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        raw = sys.stdin.read() if argv[1] == "-" else open(argv[1]).read()
        data = json.loads(raw)
        data = data if isinstance(data, list) else [data]
        print(json.dumps([screen(f) for f in data], indent=1))
        return 0
    except (ValueError, KeyError, TypeError, OSError) as e:
        print(f"invalid input: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
