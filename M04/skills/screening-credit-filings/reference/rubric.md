# Credit-desk screening rubric

Rubric version 1. Owned by Credit Risk Policy. The script `scripts/screen.py` implements every
rule below; this page explains them for reviewers.

| Check | Rule | Outcome |
|---|---|---|
| segment_integrity | Segment revenues sum to total revenue within 1% | fail: rating **DATA** (figures cannot be trusted; nothing else is rated) |
| maturity_wall | Nearest maturity within 12 months of `as_of` and no refinancing agreed | fail: **RED** |
| going_concern | Filing states a material uncertainty about going concern | fail: **RED**, escalate to a credit officer |
| revolver_utilisation | Revolver drawn / limit at or above 80% | fail: **AMBER** |
| covenant_headroom | Covenant headroom below 0.5x | fail: **AMBER** |

The rating is the worst outcome across checks: DATA > RED > AMBER > GREEN. A check whose
inputs are `null` is reported as `not_assessed`; it never passes silently.

Informational metrics (not rated): net debt = borrowings - cash; cash cover = cash / borrowings.
