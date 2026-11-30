"""Shared fakes and fixtures for all tests."""

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # so "app" can be imported

from app.config import Settings  # noqa: E402
from app.db import ExecutionResult, QueryExecutionError  # noqa: E402
from app.llm import LLMResponse  # noqa: E402
from app.schema import Column, SchemaInfo, Table, load_context  # noqa: E402


@pytest.fixture
def schema() -> SchemaInfo:
    """A copy of the real schema built in memory, so unit tests need no database."""
    t = {
        "regions": Table("regions", "Sales regions", [
            Column("region_id", "integer", False, is_pk=True),
            Column("name", "text", False, sample_values=["Central", "East", "North", "South", "West"]),
            Column("country", "text", False, sample_values=["India"]),
        ]),
        "employees": Table("employees", "Sales staff", [
            Column("employee_id", "integer", False, is_pk=True),
            Column("full_name", "text", False),
            Column("role", "text", False, sample_values=["Regional Manager", "Sales Rep", "Senior Sales Rep"]),
            Column("region_id", "integer", False, fk=("regions", "region_id")),
            Column("hire_date", "date", False),
        ]),
        "customers": Table("customers", "Customers", [
            Column("customer_id", "integer", False, is_pk=True),
            Column("name", "text", False),
            Column("segment", "text", False, sample_values=["Consumer", "Corporate", "Small Business"]),
            Column("city", "text", False),
            Column("region_id", "integer", False, fk=("regions", "region_id")),
            Column("signup_date", "date", False),
        ]),
        "categories": Table("categories", "Product categories", [
            Column("category_id", "integer", False, is_pk=True),
            Column("name", "text", False, sample_values=["Electronics", "Furniture", "Office Supplies"]),
        ]),
        "products": Table("products", "Products", [
            Column("product_id", "integer", False, is_pk=True),
            Column("name", "text", False),
            Column("category_id", "integer", False, fk=("categories", "category_id")),
            Column("unit_price", "numeric", False),
            Column("unit_cost", "numeric", False),
        ]),
        "orders": Table("orders", "Orders", [
            Column("order_id", "integer", False, is_pk=True),
            Column("customer_id", "integer", False, fk=("customers", "customer_id")),
            Column("sales_rep_id", "integer", False, fk=("employees", "employee_id")),
            Column("order_date", "date", False),
            Column("status", "text", False, sample_values=["Cancelled", "Delivered", "Processing", "Returned", "Shipped"]),
            Column("channel", "text", False, sample_values=["Online", "Partner", "Retail"]),
        ]),
        "order_items": Table("order_items", "Line items", [
            Column("order_item_id", "integer", False, is_pk=True),
            Column("order_id", "integer", False, fk=("orders", "order_id")),
            Column("product_id", "integer", False, fk=("products", "product_id")),
            Column("quantity", "integer", False),
            Column("unit_price", "numeric", False),
            Column("discount", "numeric", False),
        ]),
    }
    return SchemaInfo(tables=t, context=load_context())


class ScriptedLLM:
    """A fake LLM: returns pre-written replies in order and remembers what it was sent."""

    def __init__(self, *replies: str):
        self.replies = list(replies)
        self.calls: list[list[dict]] = []

    def complete(self, system, messages):
        self.calls.append([dict(m) for m in messages])
        return LLMResponse(text=self.replies.pop(0), latency_ms=5, input_tokens=100, output_tokens=20)


def sql_reply(sql: str, explanation: str = "Returns the answer.") -> str:
    return f"<sql>\n{sql}\n</sql>\n<explanation>{explanation}</explanation>"


class FakeExecutor:
    """A fake database. Give it outcomes in order: a DataFrame (success) or a string (an error)."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.executed: list[str] = []

    def __call__(self, sql, max_rows=None, timeout_ms=None):
        self.executed.append(sql)
        out = self.outcomes.pop(0)
        if isinstance(out, str):
            raise QueryExecutionError(out)
        return ExecutionResult(df=out, row_count=len(out), truncated=False, elapsed_ms=3)


@pytest.fixture
def settings() -> Settings:
    return Settings(database_url="postgresql://unused", llm_api_key="x", max_attempts=3, max_rows=1000)


@pytest.fixture
def region_df() -> pd.DataFrame:
    return pd.DataFrame({"region": ["North", "West"], "revenue": [200.0, 150.0]})