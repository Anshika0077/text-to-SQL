# AI-Powered Text-to-SQL Analytics Assistant

Ask a business question in plain English and get the answer as a chart.

> **"Which region generated the highest revenue last quarter?"**
> The assistant picks the relevant tables, has an LLM write the SQL, checks the query is safe, runs it on PostgreSQL, fixes it automatically if Postgres returns an error, and draws the result.

![Demo](docs/Project_Demo-GIF.gif)

**Stack:** Python · FastAPI · PostgreSQL · SQLGlot · Pandas · Streamlit · Plotly · Docker · pytest
**Model:** `openai/gpt-oss-120b` on Groq (any OpenAI-compatible API works: OpenAI, Groq, OpenRouter, Ollama)

---

## Results

Measured with my own evaluation harness: 30 questions with hand-written gold SQL, plus 8 harmful requests.

| Metric | Result |
| --- | --- |
| Execution accuracy (30 questions) | **90%** (27/30) |
| Easy / medium / hard | 100% / 100% / 79% |
| Harmful requests refused or blocked | **8/8** |
| Median / p95 response time | 1.3s / 3.0s |
| Automated tests | 57 passing |

An answer counts as correct when its **result** matches the gold query's result. Column names and order don't matter, and extra columns are allowed. LLM output varies a little between runs, even at temperature 0, so hard questions can pass in one run and fail in the next.

**Where it fails:** the most common miss is period-over-period growth ("percentage change from the previous month"). The model forgets to fetch the month *before* the first one, so the first growth value comes out empty. The other misses come from ambiguous wording, such as whether a cancelled order counts as "placing an order".

---

## How it works

```mermaid
flowchart TD
    Q[Question] --> L[Schema linking:<br/>pick relevant tables + join path]
    L --> G[LLM writes SQL]
    G --> V{SQLGlot validator}
    V -- unsafe --> B[Blocked, never retried]
    V -- unknown table / syntax error --> F[Send the error + full schema back to the LLM]
    V -- safe --> E[Run on Postgres:<br/>read-only user, read-only transaction, timeout]
    E -- database error --> F
    F --> G
    E -- rows --> C[Pick a chart] --> UI[Streamlit: chart, table, SQL, CSV]
```

**1. Schema understanding** (`app/schema.py`). The app reads the real database structure from Postgres: tables, columns, primary and foreign keys, comments, and example values for short text columns (so the model knows `status` is `'Cancelled'`, not `'canceled'`). For each question it scores which tables are relevant, using names, example values and a business glossary, then uses breadth-first search over the foreign keys to add the tables needed to join them. Only that slice of the schema goes into the prompt.

**2. Business knowledge** (`app/business_context.yaml`). Definitions the database can't express: revenue is `quantity × unit_price × (1 − discount)` excluding cancelled orders, "last quarter" is the previous calendar quarter, and so on.

**3. Security, in three independent layers:**

| Layer | What it does |
| --- | --- |
| SQLGlot validator (`app/validator.py`) | Parses the SQL into a syntax tree and allows exactly one `SELECT`. Blocks INSERT/UPDATE/DELETE, DDL, GRANT, COPY, SET, `SELECT INTO`, `FOR UPDATE`, a DELETE hidden inside a CTE, system catalogs, and functions like `pg_sleep`, `pg_read_file` and `query_to_xml`. Adds or caps `LIMIT`. The SQL that runs is regenerated from the checked tree, so what was validated is exactly what executes. |
| Read-only transaction (`app/db.py`) | Every query runs in `SET TRANSACTION READ ONLY` with a statement timeout. |
| Read-only database user (`db/03_readonly_role.sql`) | The app connects as `analyst_ro`, which only has `SELECT`. Even if both layers above failed, Postgres itself would refuse to change anything. |

**4. Self-correction** (`app/pipeline.py`). If the SQL has a syntax error, uses an unknown table, or Postgres rejects it, the model gets its own failed query, the exact error and the full schema, and tries again (up to 3 attempts). Safety blocks are never retried, so the model can't rephrase its way past one.

**5. Charts** (`app/charts.py`). One number becomes a metric tile, dates plus numbers a line chart, categories plus numbers a bar chart, two numbers a scatter plot. Measures on very different scales (revenue in crores, growth in %) are never forced onto one axis.

**6. Follow-up questions.** The last three questions and their SQL are sent along, so "now break that down by month" works.

---

## Quick start (Docker)

```bash
git clone https://github.com/<Anshika0077>/text_to_sql.git
cd text_to_sql
cp .env.example .env        # then add your LLM key (a free Groq key works)
docker compose up --build
```

- App: http://localhost:8501
- API docs: http://localhost:8000/docs

On first start, Postgres loads the schema, about 8,000 orders of sample data and the read-only user from `db/`. The Docker database is exposed on port **5433**, so it doesn't clash with a local Postgres on 5432.

## Running without Docker

You need Python 3.11+ and PostgreSQL 14+.

```bash
python -m venv .venv
.venv\Scripts\activate                # Mac/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt

# create the database and run db/01_schema.sql, 02_seed.sql, 03_readonly_role.sql (psql or pgAdmin)

python -m uvicorn app.main:app --reload            # terminal 1
python -m streamlit run ui/streamlit_app.py        # terminal 2
```

**Windows note:** if Windows Smart App Control blocks `pip.exe` or psycopg's DLL, run tools as `python -m pip`, `python -m uvicorn` and so on, uninstall `psycopg-binary`, and add PostgreSQL's `bin` folder to PATH. psycopg then uses Postgres's own `libpq.dll`.

## Evaluation and tests

```bash
python -m eval.run_eval --pause 6          # 30 questions + 8 harmful requests, report saved to eval/results/
python -m eval.run_eval --ids m08 x03      # specific questions
python -m pytest                           # 57 tests
```

Most tests use a scripted fake LLM and a fake database, so they need no API key. One test proves the security design: an unsafe query is blocked after exactly one LLM call, and nothing reaches the database. Integration tests against real Postgres run when the database is up and are skipped otherwise.

## The sample database

A company selling electronics, furniture and office supplies across five Indian regions. Dates are relative to the day the database is built, so "last quarter" always has data. The data includes growth over time and a festive-season spike every October to December.

| Table | Rows | Holds |
| --- | --- | --- |
| regions | 5 | North, West, South, East, Central |
| employees | 25 | sales staff, 5 per region |
| customers | 800 | segment, city, region |
| categories | 3 | Electronics, Furniture, Office Supplies |
| products | 30 | list price and unit cost |
| orders | ~8,100 | date, status, channel, customer, sales rep |
| order_items | ~20,000 | quantity, price charged, discount |

## API

| Method | Path | Does |
| --- | --- | --- |
| POST | `/query` | question (+ optional history) → SQL, explanation, rows, chart, attempts, timings, tokens |
| GET | `/schema` | tables, columns, keys, example values |
| POST | `/schema/refresh` | re-read the schema after the database changes |
| GET | `/history` | recent questions |
| GET | `/metrics` | live success rate, self-corrections, latency |
| GET | `/health` | database and model status |

## Project structure

```
app/
  config.py              settings from .env
  db.py                  connection pool, read-only execution with timeout
  schema.py              introspection, table selection, prompt rendering
  business_context.yaml  glossary and conventions
  prompts.py             prompt templates, reply parsing
  llm.py                 OpenAI-compatible LLM client with retries
  validator.py           SQLGlot safety checks, LIMIT enforcement
  pipeline.py            generate → validate → execute → self-correct
  charts.py              chart choice, Plotly figures
  history.py             SQLite query log and metrics
  evaluation.py          result matching, evaluation report
  main.py                FastAPI app
ui/streamlit_app.py      chat interface
db/                      schema, seed data, read-only user
eval/                    questions.yaml (gold SQL + harmful prompts), run_eval.py
tests/                   pytest suite
```

## Limitations and next steps

- **Schema linking is keyword-based.** It works well for a few dozen tables. For hundreds, embedding-based table retrieval would be the next step.
- **Follow-ups with no keywords** ("now break that down by month") currently send the whole schema. Using the previous question's words for table selection would keep prompts small.
- **Ambiguous questions** get one interpretation, shown in the explanation and the SQL. The app doesn't ask clarifying questions yet.
- **Period-over-period calculations** are the model's weakest area (see Results). A glossary rule or a few-shot example would likely fix it.
- **No row-level security.** Restricting each user to their own region would use Postgres RLS on the read-only user.
