from collections import Counter

from evalkit import observe as ob


def q(**kw):
    base = {"latency_s": 3.0, "cost": 0.0004, "tool_calls": 1, "not_found_calls": 0, "false_absence": False,
            "has_error": False, "segment": "lookup_full"}
    return {**base, **kw}


def test_window_alerts_and_psi():
    base = ob.window_metrics([q() for _ in range(19)] + [q(not_found_calls=1)])
    cur = ob.window_metrics([q() for _ in range(10)] + [q(not_found_calls=1, false_absence=True) for _ in range(10)])
    fired = ob.evaluate_alerts(cur, base)
    assert any("false_absence_rate" in f for f in fired) and any("not_found_rate" in f for f in fired)
    assert ob.evaluate_alerts(base, base) == []
    assert ob.psi(Counter(a=50, b=50), Counter(a=50, b=50)) == 0
    assert ob.psi(Counter(a=80, b=20), Counter(a=40, b=60)) > 0.2


def test_sampling_estimate_and_calibration():
    qs = [q(correct=1) for _ in range(900)] + [q(not_found_calls=1, correct=0) for _ in range(100)]
    smp = ob.stratified_review(qs)
    est = ob.ht_estimate(smp)
    assert est["naive"] < est["weighted"] and abs(est["weighted"] - 0.9) < 0.05
    pairs = [(0.95, 1)] * 9 + [(0.95, 0)] * 1 + [(0.6, 0)] * 5 + [(0.6, 1)] * 5
    c = ob.calibration(pairs)
    assert c["ece"] < 0.1
    rc = ob.routing_curve(pairs)
    assert rc[-2]["auto_accuracy"] == 0.9
    assert ob.parse_conf("answer\nCONFIDENCE: 85") == 0.85 and ob.strip_conf("x\nCONFIDENCE: 85") == "x"


def test_redact_and_hash():
    assert ob.redact("mail dana@bank.com acct 12345678901") == "mail <email> acct <account>"
    assert ob.user_hash("a") == ob.user_hash("a") != ob.user_hash("b")
