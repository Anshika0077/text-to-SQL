"""Runs against the real Postgres database. Skipped if it isn't reachable."""

import pytest
from conftest import ScriptedLLM, sql_reply

from app.config import get_settings

psycopg = pytest.importorskip("psycopg")


def _db_available() -> bool:
    try:
        with psycopg.connect(get_settings().database_url, connect_timeout=2) as conn:
            conn.execute("SELECT 1 FROM orders LIMIT 1")
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="Postgres sample database not running")


def test_introspection_finds_tables_keys_and_values():
    from app.schema import get_schema

    get_schema.cache_clear()
    s = get_schema()
    assert len(s.table_names) == 7
    assert s.tables["orders"].column("order_id").is_pk
    assert s.tables["orders"].column("customer_id").fk == ("customers", "customer_id")
    assert "Cancelled" in s.tables["orders"].column("status").sample_values


def test_app_user_cannot_write_even_without_the_validator():
    from app.db import QueryExecutionError, run_readonly_query

    with pytest.raises(QueryExecutionError, match="read-only"):
        run_readonly_query("DELETE FROM orders WHERE order_id = -1")
    with pytest.raises(QueryExecutionError):
        run_readonly_query("CREATE TABLE hacked (id int)")


def test_statement_timeout():
    from app.db import QueryExecutionError, run_readonly_query

    with pytest.raises(QueryExecutionError, match="cancelled"):
        run_readonly_query("SELECT pg_sleep(3)", timeout_ms=300)


def test_end_to_end_with_self_correction():
    from app.pipeline import Text2SQLPipeline

    wrong = "SELECT r.region_name, COUNT(*) FROM customers c JOIN regions r ON r.region_id = c.region_id GROUP BY 1"
    right = ("SELECT r.name AS region, COUNT(*) AS customers FROM customers c "
             "JOIN regions r ON r.region_id = c.region_id GROUP BY r.name ORDER BY customers DESC")
    res = Text2SQLPipeline(llm=ScriptedLLM(sql_reply(wrong), sql_reply(right))).ask("Customers per region?")

    assert res.status == "success" and res.self_corrected
    assert len(res.df) == 5 and res.df["customers"].sum() == 800