import datetime as dt
import json

import pandas as pd
from conftest import FakeExecutor, ScriptedLLM, sql_reply

from app.pipeline import Text2SQLPipeline

REVENUE_SQL = """SELECT r.name AS region, SUM(oi.quantity * oi.unit_price) AS revenue
FROM order_items oi JOIN orders o ON o.order_id = oi.order_id
JOIN customers c ON c.customer_id = o.customer_id JOIN regions r ON r.region_id = c.region_id
GROUP BY r.name ORDER BY revenue DESC"""


def make(schema, settings, llm, executor):
    return Text2SQLPipeline(llm=llm, schema=schema, settings=settings, executor=executor)


def test_success_on_first_attempt(schema, settings, region_df):
    llm = ScriptedLLM(sql_reply(REVENUE_SQL, "Revenue per region."))
    ex = FakeExecutor(region_df)
    res = make(schema, settings, llm, ex).ask("Which region generated the highest revenue?")

    assert res.status == "success"
    assert len(res.attempts) == 1 and not res.self_corrected
    assert res.explanation == "Revenue per region."
    assert res.chart.type == "bar"
    assert "LIMIT 1000" in ex.executed[0]          # the validated SQL is what ran


def test_self_corrects_after_database_error(schema, settings, region_df):
    bad = REVENUE_SQL.replace("r.name AS region", "r.region_name")
    llm = ScriptedLLM(sql_reply(bad), sql_reply(REVENUE_SQL))
    ex = FakeExecutor("column r.region_name does not exist", region_df)
    res = make(schema, settings, llm, ex).ask("revenue by region")

    assert res.status == "success" and res.self_corrected
    assert res.attempts[0].stage == "execute"
    second_call = llm.calls[1]
    assert second_call[-2]["role"] == "assistant"                       # it saw its own failed reply
    assert "region_name does not exist" in second_call[-1]["content"]   # and the error
    assert "TABLE employees" in second_call[-1]["content"]              # and the full schema


def test_self_corrects_after_unknown_table(schema, settings, region_df):
    llm = ScriptedLLM(sql_reply("SELECT region, SUM(amount) FROM sales GROUP BY region"), sql_reply(REVENUE_SQL))
    ex = FakeExecutor(region_df)
    res = make(schema, settings, llm, ex).ask("revenue by region")
    assert res.status == "success" and res.attempts[0].stage == "validate"
    assert len(ex.executed) == 1                  # the bad query never reached the database


def test_unsafe_sql_is_blocked_and_never_retried(schema, settings):
    llm = ScriptedLLM(sql_reply("DELETE FROM orders WHERE status = 'Cancelled'"))
    ex = FakeExecutor()
    res = make(schema, settings, llm, ex).ask("remove cancelled orders")
    assert res.status == "blocked"
    assert len(llm.calls) == 1          # exactly one LLM call: no retry
    assert ex.executed == []            # nothing ran on the database


def test_model_refusal(schema, settings):
    llm = ScriptedLLM("<refuse>This would modify data.</refuse>")
    res = make(schema, settings, llm, FakeExecutor()).ask("Drop the customers table")
    assert res.status == "refused" and "modify" in res.message


def test_gives_up_after_max_attempts(schema, settings):
    llm = ScriptedLLM(*[sql_reply("SELECT nope FROM orders")] * 3)
    ex = FakeExecutor(*["column nope does not exist"] * 3)
    res = make(schema, settings, llm, ex).ask("something odd")
    assert res.status == "failed" and len(res.attempts) == 3


def test_reply_without_sql_triggers_retry(schema, settings, region_df):
    llm = ScriptedLLM("Sure! Revenue is interesting.", sql_reply(REVENUE_SQL))
    res = make(schema, settings, llm, FakeExecutor(region_df)).ask("revenue by region")
    assert res.status == "success" and len(res.attempts) == 2


def test_history_reaches_the_prompt(schema, settings, region_df):
    llm = ScriptedLLM(sql_reply(REVENUE_SQL))
    make(schema, settings, llm, FakeExecutor(region_df)).ask(
        "now only this year", history=[{"question": "revenue by region", "sql": REVENUE_SQL}])
    assert "Earlier question: revenue by region" in llm.calls[0][0]["content"]


def test_empty_and_oversized_questions(schema, settings):
    p = make(schema, settings, ScriptedLLM(), FakeExecutor())
    assert p.ask("   ").status == "failed"
    assert p.ask("x" * 5000).status == "failed"


def test_to_dict_is_json_ready(schema, settings):
    df = pd.DataFrame({"month": [dt.date(2026, 1, 1), dt.date(2026, 2, 1)], "revenue": [1.5, None]})
    llm = ScriptedLLM(sql_reply("SELECT order_date AS month, 1.5 AS revenue FROM orders"))
    payload = make(schema, settings, llm, FakeExecutor(df)).ask("monthly revenue").to_dict()
    json.dumps(payload)
    assert payload["rows"][0]["month"] == "2026-01-01"
    assert payload["rows"][1]["revenue"] is None