# Credit screen memo template

Use this structure exactly, one block per company, in the order given by the user:

```
## <Company name> (<company_id>): <RATING>
As of: <as_of>  |  Rubric: v<rubric_version>
Failed checks: <check name>: <reason>; ... (or "none")
Not assessed: <check names> (or "none")
Net debt: $<net_debt_musd>m  |  Revolver utilisation: <revolver_utilisation_pct>%
Action: <one line: GREEN "no action"; AMBER "add to watchlist"; RED "escalate to credit officer"; DATA "request restated figures">
```

End with one line: `Screened <n> companies: <g> GREEN, <a> AMBER, <r> RED, <d> DATA.`
