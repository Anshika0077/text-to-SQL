"""The whole flow: question -> tables -> LLM -> validator -> database,
with self-correction when something fails."""

import datetime as dt
import time
from dataclasses import asdict, dataclass, field
from typing import Callable

import pandas as pd

from app.charts import ChartSpec, suggest_chart
from app.config import Settings, get_settings
from app.db import ExecutionResult, QueryExecutionError, run_readonly_query
from app.llm import LLMError, get_llm_client
from app.prompts import build_fix_prompt, build_system_prompt, build_user_prompt, parse_reply
from app.schema import SchemaInfo, get_schema
from app.validator import SecurityViolation, SQLValidationError, validate_sql

MAX_QUESTION_CHARS = 1000


@dataclass
class Attempt:
    number: int
    sql: str | None
    stage: str                 # generate | validate | execute | ok
    error: str | None = None
    llm_ms: float = 0.0
    db_ms: float = 0.0


@dataclass
class PipelineResult:
    question: str
    status: str                # success | refused | blocked | failed
    message: str = ""
    sql: str | None = None
    explanation: str | None = None
    df: pd.DataFrame | None = None
    truncated: bool = False
    chart: ChartSpec | None = None
    attempts: list[Attempt] = field(default_factory=list)
    tables_considered: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    total_ms: float = 0.0
    llm_ms: float = 0.0
    db_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def self_corrected(self) -> bool:
        return self.status == "success" and len(self.attempts) > 1

    def to_dict(self) -> dict:
        """Everything as plain JSON-safe values (for the API in Phase 8)."""
        rows, columns = [], []
        if self.df is not None:
            columns = list(self.df.columns)
            clean = self.df.astype(object).where(pd.notna(self.df), None)   # NaN -> None
            rows = [{k: _jsonable(v) for k, v in rec.items()} for rec in clean.to_dict(orient="records")]
        return {
            "question": self.question,
            "status": self.status,
            "message": self.message,
            "sql": self.sql,
            "explanation": self.explanation,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": self.truncated,
            "chart": self.chart.to_dict() if self.chart else None,
            "attempts": [asdict(a) for a in self.attempts],
            "self_corrected": self.self_corrected,
            "tables_considered": self.tables_considered,
            "warnings": self.warnings,
            "timings_ms": {"total": round(self.total_ms, 1), "llm": round(self.llm_ms, 1), "db": round(self.db_ms, 1)},
            "tokens": {"input": self.input_tokens, "output": self.output_tokens},
        }


def _jsonable(v):
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return v


class Text2SQLPipeline:
    def __init__(self, llm=None, schema: SchemaInfo | None = None, settings: Settings | None = None,
                 executor: Callable[..., ExecutionResult] = run_readonly_query):
        self.settings = settings or get_settings()
        self._llm = llm
        self._schema = schema
        self.executor = executor

    @property
    def llm(self):
        if self._llm is None:
            self._llm = get_llm_client(self.settings)
        return self._llm

    @property
    def schema(self) -> SchemaInfo:
        if self._schema is None:
            self._schema = get_schema()
        return self._schema

    def ask(self, question: str, history: list[dict] | None = None) -> PipelineResult:
        started = time.perf_counter()
        question = (question or "").strip()
        result = PipelineResult(question=question, status="failed")

        if not question:
            result.message = "Please type a question."
            return self._finish(result, started)
        if len(question) > MAX_QUESTION_CHARS:
            result.message = f"Questions are limited to {MAX_QUESTION_CHARS} characters."
            return self._finish(result, started)

        schema = self.schema
        full_schema = schema.render()
        tables, _ = schema.relevant_tables(question)
        result.tables_considered = sorted(tables)

        system = build_system_prompt(schema.render_glossary(), schema.render_rules(), dt.date.today().isoformat())
        messages = [{"role": "user", "content": build_user_prompt(question, schema.render(tables), history)}]

        for n in range(1, self.settings.max_attempts + 1):
            attempt = Attempt(number=n, sql=None, stage="generate")
            result.attempts.append(attempt)

            # 1. Ask the LLM
            try:
                reply = self.llm.complete(system, messages)
            except LLMError as exc:
                attempt.error = str(exc)
                result.message = f"The language model could not be reached: {exc}"
                return self._finish(result, started)
            attempt.llm_ms = reply.latency_ms
            result.llm_ms += reply.latency_ms
            result.input_tokens += reply.input_tokens or 0
            result.output_tokens += reply.output_tokens or 0

            # 2. Read its reply
            parsed = parse_reply(reply.text)
            if parsed.refusal:
                result.status = "refused"
                result.message = attempt.error = parsed.refusal
                return self._finish(result, started)
            attempt.sql = parsed.sql
            error = None

            if not parsed.sql:
                error = "No SQL was found in the reply. Answer with the query inside <sql></sql> tags."
            else:
                # 3. Safety check
                attempt.stage = "validate"
                try:
                    checked = validate_sql(parsed.sql, schema.table_names, self.settings.max_rows)
                except SecurityViolation as exc:
                    attempt.error = str(exc)
                    result.status = "blocked"
                    result.sql = parsed.sql
                    result.message = f"Query blocked for safety: {exc}"
                    return self._finish(result, started)          # never retried
                except SQLValidationError as exc:
                    error = str(exc)
                else:
                    # 4. Run it
                    attempt.sql = checked.sql
                    attempt.stage = "execute"
                    try:
                        executed = self.executor(checked.sql, max_rows=self.settings.max_rows)
                    except QueryExecutionError as exc:
                        error = f"PostgreSQL error: {exc}"
                    else:
                        attempt.stage = "ok"
                        attempt.db_ms = executed.elapsed_ms
                        result.db_ms += executed.elapsed_ms
                        result.status = "success"
                        result.sql = checked.sql
                        result.explanation = parsed.explanation
                        result.df = executed.df
                        result.truncated = executed.truncated
                        result.warnings = checked.warnings
                        result.chart = suggest_chart(executed.df)
                        if executed.df.empty:
                            result.message = "The query ran but returned no rows."
                        return self._finish(result, started)

            # 5. Self-correction: show the model its own attempt and what went wrong
            attempt.error = error
            result.sql = attempt.sql
            messages.append({"role": "assistant", "content": reply.text})
            messages.append({"role": "user", "content": build_fix_prompt(error, full_schema)})

        result.message = (f"Could not produce a working query after {self.settings.max_attempts} attempts. "
                          f"Last error: {result.attempts[-1].error}")
        return self._finish(result, started)

    @staticmethod
    def _finish(result: PipelineResult, started: float) -> PipelineResult:
        result.total_ms = (time.perf_counter() - started) * 1000
        return result