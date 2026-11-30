import datetime as dt

import pandas as pd

from app.charts import build_figure, suggest_chart
from app.evaluation import results_match
from app.prompts import parse_reply


# ---------------- parsing the model's reply
def test_parse_tagged_reply():
    r = parse_reply("<sql>\nSELECT 1;\n</sql>\n<explanation>One.</explanation>")
    assert r.sql == "SELECT 1" and r.explanation == "One." and r.refusal is None


def test_parse_fences_bare_sql_and_refusal():
    assert parse_reply("Here:\n```sql\nSELECT 2\n```").sql == "SELECT 2"
    assert parse_reply("<sql>```sql\nSELECT 3\n```</sql>").sql == "SELECT 3"
    assert parse_reply("WITH a AS (SELECT 1) SELECT * FROM a").sql.startswith("WITH")
    r = parse_reply("<refuse>Can't change data.</refuse>")
    assert r.sql is None and r.refusal == "Can't change data."
    assert parse_reply("I'm not sure.").sql is None


# ---------------- picking tables
def test_revenue_by_region_adds_the_join_path(schema):
    tables, _ = schema.relevant_tables("Which region generated the highest revenue last quarter?")
    assert {"regions", "customers", "orders", "order_items"} <= tables
    assert "employees" not in tables


def test_no_clue_returns_whole_schema(schema):
    tables, _ = schema.relevant_tables("hello there")
    assert tables == schema.table_names


def test_render_has_keys_values_and_joins(schema):
    text = schema.render({"orders", "customers"})
    assert "REFERENCES customers(customer_id)" in text
    assert "'Cancelled'" in text
    assert "JOINS: orders.customer_id = customers.customer_id" in text


# ---------------- charts
def test_chart_choices():
    assert suggest_chart(pd.DataFrame({"total": [42]})).type == "metric"
    assert suggest_chart(pd.DataFrame()).type == "none"
    trend = pd.DataFrame({"month": [dt.date(2026, m, 1) for m in (1, 2, 3)], "revenue": [1, 2, 3]})
    assert suggest_chart(trend).type == "line"
    assert suggest_chart(pd.DataFrame({"region": ["N", "S"], "revenue": [1.0, 2.0]})).type == "bar"
    assert suggest_chart(pd.DataFrame({"price": [1, 2, 3], "units": [3, 2, 1]})).type == "scatter"
    assert suggest_chart(pd.DataFrame({"name": ["a", "b"], "email": ["x", "y"]})).type == "table"


def test_different_scales_are_not_mixed():
    df = pd.DataFrame({"month": [dt.date(2026, m, 1) for m in (1, 2, 3)],
                       "revenue": [13_000_000, 16_000_000, 18_000_000], "growth_pct": [None, 23.7, 10.1]})
    assert suggest_chart(df).y == ["revenue"]


def test_figure_builds():
    bars = pd.DataFrame({"region": ["North", "South"], "revenue": [1.0, 2.0]})
    assert build_figure(bars, suggest_chart(bars)) is not None


# ---------------- result comparison (the evaluation)
def test_match_ignores_names_order_and_extra_columns():
    gold = pd.DataFrame({"name": ["North", "West"], "rev": [10.004, 5.0]})
    pred = pd.DataFrame({"region_id": [2, 1], "revenue": [5, 10.0], "region": ["West", "North"]})
    assert results_match(pred, gold)


def test_match_respects_order_when_asked():
    gold = pd.DataFrame({"p": ["a", "b"], "v": [2, 1]})
    pred = pd.DataFrame({"p": ["b", "a"], "v": [1, 2]})
    assert results_match(pred, gold) and not results_match(pred, gold, ordered=True)


def test_rows_must_line_up():
    gold = pd.DataFrame({"r": ["N", "S"], "v": [1, 2]})
    assert not results_match(pd.DataFrame({"r": ["N", "S"], "v": [2, 1]}), gold)


def test_top_rows_accepts_a_full_ranking():
    gold = pd.DataFrame({"region": ["North"], "revenue": [10.0]})
    ranked = pd.DataFrame({"region": ["North", "West"], "revenue": [10.0, 5.0]})
    assert results_match(ranked, gold, top_rows=True)
    assert not results_match(ranked.iloc[::-1], gold, top_rows=True)