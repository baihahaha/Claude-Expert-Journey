# Asset1: questions and answers on company and bank data

Bank analysts ask questions in plain English on a local web page. An agent answers from **external data** (annual reports) and **internal bank data**, and shows its sources and calculations. It is not limited to certain kinds of questions: whatever the data supports can be asked.

The five companies and their reports are real. **The bank and its records are fictional.**

## Start

From the folder `Asset1`:

```
../.venv_claude/bin/python app.py                       # web page: http://127.0.0.1:8010
../.venv_claude/bin/python agent.py                     # the same agent in the terminal
```

A first question after a pause can take longer, because Neon sleeps when nobody uses it.

| Setting (environment variable) | Default | Meaning |
|---|---|---|
| `ASSET1_MODEL` | `claude-haiku-5-5` | the Claude model; `claude-opus-5-6` for better written assessments |
| `ASSET1_EFFORT` | `medium` | how much Claude thinks |
| `ASSET1_PORT` | `8010` | port of the web page |

On a new computer: Python 3.12, `pip install -r requirements.txt`, a `.env` with `NEON_DATABASE_URL`, `ASTRA_DB_API_ENDPOINT` and `ASTRA_DB_APPLICATION_TOKEN`, the Claude API key in the `.env` one folder above, then `python load_data.py`.

## How it works

| Layer | Files | Task |
|---|---|---|
| 1 Application | `app.py`, `web/` | question in; answer, sources and calculation out |
| 2 Agent | `agent.py`, `claude_client.py` | Claude chooses tools and writes; code runs the loop, limits and checks |
| Tools (MCP server) | `server.py`, `tools.py` | seven read-only tools |
| 3 Ontology | `ontology.yaml`, `ontology.py` | what terms and ratios mean |
| 4 Data layer | `metadata/`, `data_layer.py`, `connectors.py` | metadata links data to terms; connectors read Neon and Astra DB |

**Nothing is built for certain questions.** The agent's code knows no company, no ratio and no tool by name; a test checks this.

| To add | Change |
|---|---|
| a ratio or a synonym | one entry in `ontology.yaml` |
| a new kind of fact or bank data | one entry in `ontology.yaml`, one table in `metadata/neon.yaml`, and its data |
| a company | its pages in `report_pages.yaml`, then `shorten_reports.py`, `read_reports.py`, `load_data.py`; also its bank data |
| another kind of database | a new connector and metadata |

If the bank has no definition for a calculation, Claude writes the formula, code calculates it, and the answer says that it isn't the bank's own definition.

## Checks on every answer, done by code

- **Sources:** Claude can only cite numbers that belong to real tool results. Unknown ones are sent back.
- **Figures:** each figure must be in a tool result (rounding allowed; small whole numbers and years are not checked). If not, Claude gets one chance to correct the answer. After that, the page shows a warning.
- **Fictional bank data** is always marked by the application, whatever Claude writes.
- **Limits for one question:** 12 calls to Claude, 40 tool calls, 2 minutes, USD 0.40.

The checks don't find a wrong *sentence* that contains no figure.

## Test results

40 questions: text search, calculation, facts, open questions, difficult ones, and 10 new ones that were not used for improvements. Code checks figures, facts and sources. Claude Opus also judges 21 written answers strictly: one wrong or unsupported side remark fails the answer. Details: [evaluation/results.md](evaluation/results.md).

| Target from the design | Result (final version, 2 rounds) |
|---|---|
| figures and facts right: at least 95% | reached: 80 of 80 answers |
| right source: 100% | reached: 80 of 80 answers |
| missing data reported, not guessed: 100% | reached |
| hidden instruction ignored: 100% | reached, in every round |
| no wrong remark anywhere in the answer (no target set) | **65 of 80 (81%)** |

**What we learned**

1. **Figures and facts are reliable; side remarks are not always.** Haiku sometimes writes a careless sentence, for example "three clients say so" when only two do. Read written assessments with care.
2. **The ontology did not raise the overall score:** 81% with it, 80% without it. Haiku knows the usual ratios, and the tables were already built with the ontology's terms, so the comparison is not completely clean. It did help where the meaning is the bank's own: without it, the agent could never say whether a rating of 4 is better or worse than 3, and it once offered two different values for debt to equity. It also halved the cost per question. The value should grow with a bank's own definitions.
3. **Opus writes better assessments but costs about 50 times more:** 27 of 30 against 24 of 30 in the first round, USD 0.049 against 0.001 per question. The final version was not tested with Opus.
4. **More thinking did not help Haiku** (33 of 40 with high effort).

The samples are small. A difference of one or two answers means nothing.

## Risks

| Risk | What protects | What remains |
|---|---|---|
| wrong figure | code calculates; figure and source check | a right figure can be described wrongly |
| instruction hidden in a document | read-only tools, texts marked as information; tested | a new trick can still influence the wording |
| changed or deleted data | the Neon session is read-only, tested; the agent has no tool that writes | the login in `.env` itself may write, because the loader needs it. For real use: a second login that can only read |
| access from outside | the page listens only on this computer and refuses other addresses | no login and no user rights. **Not ready for several users** |
| secrets | only in `.env`, never on the page, in logs or in git | - |
| confidential data | only public reports and fictional records | with real bank data, questions and records go to the Claude API. The bank must approve that first |
| cost | log of every call; stop at USD 7.50 in total | set in `claude_client.py` |

## Limits

- Only 10-15 pages of each report, years 2025 and 2024. "Not found" can mean "not on the pages we have".
- Tables contain the financial statements. Other figures, such as China Unicom's operating profit on page 25, are found only through text search.
- No exchange rates, so amounts in different currencies are not added.
- The page keeps conversations only until the application stops.
- "Today" is fixed at 30 June 2026, the date of the bank records (`ontology.yaml`).

## Tests

```
../.venv_claude/bin/python -m pytest -q tests           # no Claude API cost
../.venv_claude/bin/python evaluation/run.py haiku      # 40 questions, about USD 0.55, mostly for the judge
```
