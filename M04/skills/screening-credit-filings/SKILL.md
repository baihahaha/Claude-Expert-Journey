---
name: screening-credit-filings
description: Screens a company's annual-report figures for credit risk using the bank's credit-desk rubric, and writes a one-page credit screen memo with a GREEN, AMBER, RED or DATA rating. Use when asked to credit-screen, triage or flag a borrower from its filing (revenue, segments, cash, borrowings, revolving facility, maturities, covenants, going-concern language).
---

# Screening credit filings

Produces a credit screen memo for one or more borrowers. The rating comes from a deterministic
script, never from judgement: you extract the figures, the script applies the rubric.

## Workflow

Copy this checklist and tick it off:

```
- [ ] 1. Extract figures for each company into figures.json (schema below)
- [ ] 2. Run: python scripts/screen.py figures.json   (path relative to this skill's directory)
- [ ] 3. If any company is rated DATA, report the failed check and do not rate it
- [ ] 4. Write the memo using reference/memo_template.md
```

**Step 1: figures.json.** A JSON list, one object per company. Figures in USD millions.

```json
[{"company_id": "ALDR", "as_of": "2025-12-31",
  "total_revenue": 4820, "segments": {"Road": 3010, "Rail": 1210, "Air": 600},
  "cash": 610, "borrowings": 1900,
  "revolver_limit": 800, "revolver_drawn": 0,
  "nearest_maturity": "2027-01", "refinancing_agreed": false,
  "covenant_headroom_x": null, "going_concern_uncertainty": false}]
```

- Use `null` for a figure the filing does not state. Never estimate a missing figure.
- `nearest_maturity` is the earliest borrowing or facility maturity, as `YYYY-MM`.
- `going_concern_uncertainty` is true only if the filing says a *material uncertainty* exists.

**Step 2: run the script.** It prints one JSON result per company: `rating`, `checks`, `metrics`,
`rubric_version`. Do not re-derive or override the rating. If the script exits non-zero,
read its error, fix figures.json and run it again.

**Step 4: memo.** Follow [reference/memo_template.md](reference/memo_template.md) exactly. Quote
each failed check's `reason` verbatim. The thresholds behind each check are in
[reference/rubric.md](reference/rubric.md): read it only when asked why a threshold applies.

## Sources

If the finance MCP server is connected, fetch sections with `finance:filings_get_section`
(sections `revenue` and `liquidity`, plus `risk_factors` for going-concern language).
Otherwise use the figures the user provides.
