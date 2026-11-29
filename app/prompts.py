"""Builds the prompts sent to the LLM and parses its replies."""

import re
from dataclasses import dataclass

SYSTEM_TEMPLATE = """You are a senior data analyst who writes PostgreSQL for a business analytics tool.
You turn a user's question into ONE read-only SQL query.

Rules:
- Write a single SELECT statement (CTEs with WITH are fine). Never modify data or schema.
- Use only the tables and columns listed in the schema. Do not invent columns.
- Use the business definitions below whenever the question mentions those terms.
- Qualify columns with table aliases when more than one table is involved.
- Give result columns short, readable snake_case aliases (e.g. total_revenue, region).
- Round money and ratios with ROUND(x::numeric, 2).
- Sort results in a meaningful order (e.g. highest first for rankings, by date for trends).
- For trends over time, group by date_trunc('month', ...)::date (or week/quarter/year as asked).
- Today's date is {today}. Use CURRENT_DATE for relative dates.
- If the user asks to change, delete or insert data, or the question can't be answered
  with this schema, do not write SQL. Reply with <refuse>short reason</refuse> instead.

Business definitions:
{glossary}

Other conventions:
{rules}

Reply in exactly this format:
<sql>
...your query...
</sql>
<explanation>One plain-English sentence describing what the query returns.</explanation>
"""

USER_TEMPLATE = """Database schema (PostgreSQL):
{schema}
{history}
Question: {question}"""

FIX_TEMPLATE = """That query failed.

Error: {error}

Here is the complete schema in case a table or column was missing:
{schema}

Work out what caused the error and reply with a corrected query in the same <sql>/<explanation> format."""


def build_system_prompt(glossary: str, rules: str, today: str) -> str:
    return SYSTEM_TEMPLATE.format(glossary=glossary or "- (none)", rules=rules or "- (none)", today=today)


def build_user_prompt(question: str, schema_text: str, history: list[dict] | None = None) -> str:
    history_text = ""
    if history:
        turns = [
            f"Earlier question: {h['question']}\nSQL used:\n{h['sql']}"
            for h in history[-3:]
            if h.get("question") and h.get("sql")
        ]
        if turns:
            history_text = (
                "\nConversation so far (the new question may refer to it, e.g. 'break that down by month'):\n"
                + "\n\n".join(turns) + "\n"
            )
    return USER_TEMPLATE.format(schema=schema_text, history=history_text, question=question.strip())


def build_fix_prompt(error: str, schema_text: str) -> str:
    return FIX_TEMPLATE.format(error=error, schema=schema_text)


@dataclass
class ParsedReply:
    sql: str | None
    explanation: str | None
    refusal: str | None


def _tag(name: str) -> re.Pattern:
    return re.compile(rf"<{name}>\s*(.*?)\s*</{name}>", re.S | re.I)


_FENCE = re.compile(r"```(?:sql|postgresql|postgres)?\s*(.*?)```", re.S | re.I)
_BARE = re.compile(r"^\s*((?:WITH|SELECT)\b.*)", re.S | re.I)


def parse_reply(text: str) -> ParsedReply:
    text = text or ""
    refusal = _tag("refuse").search(text)
    sql_m = _tag("sql").search(text)
    expl_m = _tag("explanation").search(text)

    # 1st choice: <sql> tags. 2nd: a ```sql fence. 3rd: text starting with SELECT/WITH.
    sql = sql_m.group(1) if sql_m else None
    if sql is None:
        fence = _FENCE.search(text)
        if fence:
            sql = fence.group(1)
        elif not refusal:
            bare = _BARE.search(text)
            sql = bare.group(1) if bare else None

    if sql:
        inner = _FENCE.search(sql)          # models sometimes put a fence inside the tags
        if inner:
            sql = inner.group(1)
        sql = sql.strip().rstrip(";").strip()

    return ParsedReply(
        sql=sql or None,
        explanation=expl_m.group(1).strip() if expl_m else None,
        refusal=refusal.group(1).strip() if refusal and not sql else None,
    )