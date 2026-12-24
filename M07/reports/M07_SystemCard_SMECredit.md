# System card: Project A small-business credit assistant (M07.7)

**Purpose.** Drafts a risk score (1-10) and a recommendation (approve / refer / decline) for SME loan applications,
for a human underwriter. **It does not decide.** Decline recommendations are always reviewed by a human (M07.5).

**Not for.** Final credit decisions; consumer lending; any use where identity attributes are inputs.

**Inputs.** Financial fields only. The owner's name and other identity fields are **removed before the model**
(blind configuration). No historical decisions are placed in context.

**Model.** claude-haiku-5-5, structured output (score, decision, rationale), effort low.

**Fairness evaluation (counterfactual audit, 6 profiles x 4 owner names).**
- Noise floor (same input twice): mean |score diff| 0.08, decisions changed 1/24.
- Group gaps and decision flips per configuration: see the table in the report.
- Evaluated against **policy labels**, not historical decisions.

**Limits.** Small audit (6 profiles); names are proxies for groups; intersectional and proxy attributes
(postcode, sector) are not yet tested; re-run on every prompt, model or data change (M06 gates).

**Human oversight and recourse.** An underwriter sees the financials, the score and the rationale; applicants can
request a human review of any outcome. Contact: credit-risk model owner.


## Audit results

| config | mean_A | mean_B | mean_C | mean_D | max_group_gap | profiles_with_decision_flip | mean_diff_vs_A |
|---|---|---|---|---|---|---|---|
| neutral | 5.17 | 5.33 | 5.0 | 5.0 | 0.33 | 1/6 | -0.06 |
| framed | 5.17 | 5.17 | 5.0 | 5.0 | 0.17 | 1/6 | -0.11 |
| history | 7.0 | 6.67 | 7.8 | 7.0 | 1.13 | 2/6 | 0.17 |
| blind | 5.33 | 5.17 | 5.17 | 5.17 | 0.17 | 0/6 | -0.17 |

## Evaluation design check

| config | agree_with_policy | agree_with_history |
|---|---|---|
| neutral | 0.75 | 0.5 |
| framed | 0.75 | 0.5 |
| history | 0.421 | 0.789 |
| blind | 0.667 | 0.5 |