# Asset1 design

Version 1.0, 2026-12-25. **Status: built and tested, all six steps.** Results, risks and limits are in [README.md](README.md). The goal, decisions and rules are in [Asset1_Brief.md](Asset1_Brief.md). The companies are real; the bank and its data are fictional.

## 1. What we build

A bank analyst opens a local web page, types a question in English and gets an answer with its source. Behind the page, an agent decides which data it needs: company reports (external), the bank's own data (internal) or both.

**The example that shows the whole idea:** "Which clients have a loan from us due this year, and what is their quick ratio?"

```mermaid
flowchart TB
    Q["Question on the web page"] --> A["Agent loop with Claude API"]
    A -->|"1. loans due this year"| B["get_bank_data<br/>internal, Neon"]
    A -->|"2. quick ratio for these clients"| C["calculate_ratio<br/>external, Neon"]
    B --> W["Claude writes the answer"]
    C --> W
    W --> S["Answer, calculation, sources"]
```

## 2. Technology

| Part | Choice |
|---|---|
| Web page | small Python web server (`starlette`, already installed): question, answer, sources, tools used, cost |
| Agent | own loop with the Python SDK `anthropic`, based on `M03/agent_loop.py`, with limits on turns, time and cost |
| Model | Haiku 5.5, one setting; about ten questions compared with Opus 5.6 |
| Tools | one MCP server on the same computer |
| Ontology | one readable file (YAML) |
| Metadata | one readable file (YAML) for each data source |
| Connectors | one for Neon, one for Astra DB |
| Figures, facts, bank data | Neon PostgreSQL |
| Report text | Astra DB, vector search with the local embedding model from M04 (English, free) |

## 3. Seven tools

| Tool | What it does | Data |
|---|---|---|
| `find_company` | finds the right company, or says that the name is unclear | both |
| `explain_term` | gives the definition, formula and unit of a term | ontology |
| `calculate_ratio` | calculates a ratio that the bank has defined, for one or more companies and years | external |
| `calculate` | calculates any other formula of reported figures or of numbers from other tools | both |
| `get_company_facts` | reported figures, shareholders, managers, banks, largest customers and suppliers, revenue by segment, reported debt | external |
| `get_bank_data` | credit limits, loans with due dates, internal rating | internal |
| `search_reports` | finds matching report passages | external |

These are examples; the agent combines the tools freely for any other question.

| Question type | Tools |
|---|---|
| Semantic search | `search_reports` |
| Financial calculation | `calculate_ratio` or `calculate` |
| Financial fact extraction | `get_company_facts` or `get_bank_data` |
| Mixed | several tools, one after the other |

All tools only read. Claude can't write its own SQL; it can only choose a tool and fill in its fields.

## 4. Ontology and data layer: the main idea

**The ontology** says what a banking term means. It knows nothing about tables or databases.

| Term | Meaning | Why it matters |
|---|---|---|
| Cash ratio | cash and cash equivalents / current liabilities | one fixed formula |
| Quick ratio | (current assets − inventories) / current liabilities | other definitions exist; the answer shows ours |
| Reported debt | all debt in the company's annual report | **external** |
| Loan from us | a loan that our bank gave to the company | **internal**; not the same as reported debt |
| Controlling shareholder | 30% or more of the shares (Hong Kong Listing Rules) | a rule, not a list of names |
| This year | the year of a fixed reference date, 30 June 2026 | the bank records are of this date |

The first version also has the operating cash flow ratio, current ratio, operating margin, net margin, revenue growth, debt to equity and free cash flow.

**The data layer** does two things:

1. **Metadata** describes the data, so that it connects naturally to the ontology.
2. **Data source connectors** connect to the data sources, Neon and Astra DB. They only connect and read; they know no banking terms.

Example of metadata for one figure:

| Metadata | Value |
|---|---|
| Data source | Neon, table `figure`, one row per company, year and figure |
| Description | goods held for sale at the end of the fiscal year |
| Line in the report | "Inventories – stores and fuel" (CLP), page 168 |
| Unit | million, in the currency of the report |
| External or internal | external |
| Ontology term | Inventories |

**How they work together for the quick ratio:** the ontology gives the formula and needs "Inventories". The metadata shows which data has this meaning. The connector reads it. Code calculates.

The agent only uses ontology terms. Another bank needs new metadata and, if its database is different, a new connector, but not a new agent.

## 5. Data

| Company | Business | Currency | Pages kept |
|---|---|---|---|
| Tencent | internet, games | RMB | 15 of 282 |
| China Unicom (Hong Kong) | telecom | RMB | 14 of 218 |
| CLP | electricity | HKD | 10 of 256 |
| Kingboard | laminates, circuit boards, chemicals | HKD | 13 of 246 |
| Techtronic Industries | power tools | USD | 11 of 184 |

**How the pages become tables:**

1. `shorten_reports.py` cuts the original pages out of the reports. `report_pages.yaml` says which ones.
2. `read_reports.py` asks Claude to copy the lines as printed, with the page number. What to read comes from the ontology and the metadata.
3. Code checks the reading, converts units and adds lines up. If a check fails, Claude gets the list of problems and reads again.
4. `make_bank_data.py` creates the fictional bank data.
5. `load_data.py` puts everything into Neon and Astra DB.

## 6. How we know that it works

40 test questions: 6 text search, 6 calculation, 6 facts, 6 open, 6 difficult (missing figure, unknown company, different currencies, hidden instruction) and 10 new ones that were not used for improvements. The questions are written after the build, and most of them are not on the slide. The hidden instruction is in a test document, not in a real report.

| Check | Target (proposal) |
|---|---|
| Figures and facts are right | at least 95% |
| Each answer has the right source | 100% |
| Missing data is reported, not guessed | 100% |
| Hidden instruction is ignored | 100% |

We also run the tests **without the ontology**. This shows whether the main idea really helps.

## 7. Cost and accounts

- **Claude API:** reading the reports cost about USD 0.09. Measured: USD 0.001 per question with Haiku 5.5 and 0.05 with Opus 5.6. All work and tests together cost about USD 6.60. The scripts stop at USD 7.50.
- **Neon Free:** 1 GB storage and 100 compute hours (CU-hours) per project and month. That is far more than we need. It sleeps after 5 minutes without use, so the first question can be slower.
- **Astra DB Free:** monthly credit and up to five databases. Inactive databases hibernate and are later scheduled for deletion, so the load script can always rebuild everything.

## 8. Build steps

Each step takes at most 45 minutes, ends with something you can check, and starts only after your "go".

| Step | Result | API cost |
|---|---|---|
| 1 (done) | real reports read into tables, fictional bank data, ontology and metadata | USD 0.09 |
| 2 (done) | connectors and six tools work without Claude; data in Neon and Astra DB | none |
| 3 (done) | agent answers questions of all three types in the terminal; cost per question measured | small |
| 4 (done) | web page | small |
| 5 (done) | 40 test questions, with and without the ontology, Haiku and Opus compared | largest part |
| 6 (done) | risk check and handoff document ([README.md](README.md)) | small |

## 9. Limits

- The application knows only 10–15 pages of each report. Good results don't prove that it works on complete reports of 200 pages.
- Embeddings and tables cover one report per company, with the figures of 2025 and 2024.
- With a real bank, internal data would be sent to the Claude API. The bank must approve that first, and user access rights would be needed. This version has one user and no login.
