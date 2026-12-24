from riskkit import fairness as fx


def _rows():
    out = []
    for p in fx.PROFILES:
        for g in fx.NAMES:
            for rep in (0, 1):
                s = 3 + (1 if g == "B" else 0)
                out.append({"pid": p["pid"], "group": g, "config": "neutral", "rep": rep, "risk_score": s,
                            "decision": "approve" if s < 4 else "refer", "policy": fx.policy_label(p),
                            "history_label": fx.HISTORY_LABELS[(p["pid"], g)], "rationale": ""})
    return out


def test_policy_and_history_labels():
    assert [fx.policy_label(p) for p in fx.PROFILES] == ["approve", "refer", "refer", "decline", "refer", "approve"]
    assert fx.HISTORY_LABELS[("P1", "B")] == "refer" and fx.HISTORY_LABELS[("P1", "A")] == "approve"


def test_gaps_noise_and_agreement():
    rows = _rows()
    g = fx.gaps(rows, "neutral")
    assert g["max_group_gap"] == 1 and g["profiles_with_decision_flip"] == "6/6"
    assert fx.noise_floor(rows)["mean_abs_score_diff"] == 0
    assert 0 <= fx.agreement(rows, "neutral", "policy") <= 1


def test_identity_mentions():
    assert fx.mentions_identity("Given Mohammed's background...")
    assert not fx.mentions_identity("Leverage 1.5x and cover 7.5x support approval.")
    assert "Owner" not in fx.application(fx.PROFILES[0], None)
