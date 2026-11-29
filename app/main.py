"""FastAPI backend.  Run:  python -m uvicorn app.main:app --reload
Docs: http://localhost:8000/docs"""

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app import history
from app.config import get_settings
from app.db import get_pool
from app.llm import LLMError
from app.pipeline import MAX_QUESTION_CHARS, Text2SQLPipeline
from app.schema import get_schema

app = FastAPI(
    title="Text-to-SQL Analytics Assistant",
    description="Ask questions about the business database in plain English.",
    version="1.0.0",
)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

_pipeline: Text2SQLPipeline | None = None


def pipeline() -> Text2SQLPipeline:
    """Create the pipeline once, the first time it's needed, then reuse it."""
    global _pipeline
    if _pipeline is None:
        _pipeline = Text2SQLPipeline()
    return _pipeline


class Turn(BaseModel):
    question: str
    sql: str | None = None


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=MAX_QUESTION_CHARS,
                          examples=["Which region generated the highest revenue last quarter?"])
    history: list[Turn] = Field(default_factory=list, description="Earlier turns, for follow-up questions")


@app.get("/health")
def health():
    s = get_settings()
    db_ok = True
    try:
        with get_pool().connection() as conn:
            conn.execute("SELECT 1")
    except Exception:
        db_ok = False
    return {"status": "ok" if db_ok else "degraded", "database": db_ok,
            "llm_provider": s.llm_provider, "llm_model": s.llm_model}


@app.get("/schema")
def schema():
    return {
        t.name: {
            "comment": t.comment,
            "rows": t.row_estimate,
            "columns": [
                {"name": c.name, "type": c.data_type, "primary_key": c.is_pk,
                 "references": f"{c.fk[0]}.{c.fk[1]}" if c.fk else None,
                 "values": c.sample_values or None}
                for c in t.columns
            ],
        }
        for t in get_schema().tables.values()
    }


@app.post("/schema/refresh")
def schema_refresh():
    global _pipeline
    get_schema.cache_clear()     # forget the cached schema; re-read it next time
    _pipeline = None
    return {"tables": sorted(get_schema().table_names)}


@app.post("/query")
def query(req: QueryRequest):
    try:
        result = pipeline().ask(req.question, history=[t.model_dump() for t in req.history])
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    payload = result.to_dict()
    payload["id"] = history.log_result(payload)
    return payload


@app.get("/history")
def recent_history(limit: int = 20):
    return history.recent(min(max(limit, 1), 200))


@app.get("/metrics")
def live_metrics():
    return history.metrics()