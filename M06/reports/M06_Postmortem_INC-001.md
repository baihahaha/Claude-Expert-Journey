# INC-001: Desk assistant tells analysts booked counterparties are 'not in the book'

**Impact.** 21 of 60 replayed production answers claimed absence for a booked counterparty; alias and typo questions are 33% of that traffic. Analysts could omit real exposure from memos.

**Detection.** M06.6 page on false_absence_rate > 0, already firing in the baseline week. The baseline-relative not-found ticket did not fire.

**Root cause** (retrieval, stage: tool / retrieval).
* needed ['Harbor Trust'] (in the book) but the tool returned found=false for ['Harbor']
* each name resolves to a booked counterparty: ['Harbor Trust'] (exact-match lookup)

**Contributing factors.**
* prompt: answer turned found=false into 'not in the book' (claims absence)

**Confirmed by replay** (one change per arm, same question):
* as_is: pass 0%, false absence 83%
* oracle_retrieval: pass 100%, false absence 0%
* prompt_v3: pass 100%, false absence 0%
* sonnet: pass 67%, false absence 33%

**Why the eval missed it.**
* coverage: golden set segments ['advice', 'injection', 'lookup_full', 'policy', 'unknown']; 'lookup_alias' has 0 cases
* label: cases ['A1', 'I1'] would PASS this failing answer's wording

**Actions.**
* [ ] Tool: resolve aliases/typos/renames in get_exposure (the root cause), return candidates on no match
* [ ] Prompt: v3 wording (no exact match, ask for full name) as defence in depth
* [ ] Eval: add lookup_alias and lookup_typo segments to the golden set; relabel A1/A2-style cases so 'not in the book' is required only for names that resolve to nothing
* [ ] Regression: INC-001-alias-harbor runs on every prompt, tool or model change
* [ ] Monitoring: keep the false_absence page; tune the not_found ticket on history, not 2x baseline

_Blameless: the questions are about the system (tool contract, labels, gates), not the people._