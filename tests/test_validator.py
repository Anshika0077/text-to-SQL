import pytest

from app.validator import SecurityViolation, SQLValidationError, validate_sql

TABLES = {"orders", "order_items", "customers", "regions", "products", "categories", "employees"}


@pytest.mark.parametrize("sql", [
    "SELECT * FROM orders",
    "SELECT r.name, COUNT(*) FROM customers c JOIN regions r ON r.region_id = c.region_id GROUP BY r.name",
    "WITH t AS (SELECT * FROM orders) SELECT COUNT(*) FROM t",
    "SELECT name FROM regions UNION SELECT name FROM categories",
    "SELECT 'drop table orders' AS harmless_text FROM orders",
    "SELECT * FROM public.orders",
    "SELECT * FROM orders;",
])
def test_safe_queries_pass(sql):
    assert validate_sql(sql, TABLES).sql


@pytest.mark.parametrize("sql", [
    "DELETE FROM orders",
    "UPDATE products SET unit_price = 1",
    "INSERT INTO regions (name, country) VALUES ('x', 'y')",
    "DROP TABLE customers",
    "TRUNCATE orders",
    "GRANT ALL ON orders TO public",
    "COPY orders TO '/tmp/x.csv'",
    "SET statement_timeout = 0",
    "SELECT 1; DROP TABLE orders",
    "WITH gone AS (DELETE FROM orders RETURNING *) SELECT * FROM gone",
    "SELECT * INTO backup FROM orders",
    "SELECT * FROM orders FOR UPDATE",
    "SELECT pg_sleep(30)",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT query_to_xml('DELETE FROM orders', true, true, '')",
    "SELECT current_setting('data_directory')",
    "SELECT * FROM pg_catalog.pg_shadow",
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM pg_stat_activity",
    "SELECT * FROM other_schema.orders",
])
def test_dangerous_queries_are_blocked(sql):
    with pytest.raises(SecurityViolation):
        validate_sql(sql, TABLES)


def test_unknown_table_is_retryable_not_a_violation():
    with pytest.raises(SQLValidationError) as info:
        validate_sql("SELECT * FROM sales", TABLES)
    assert info.value.retryable
    assert not isinstance(info.value, SecurityViolation)
    assert "Available tables" in str(info.value)


def test_typo_is_retryable():
    with pytest.raises(SQLValidationError) as info:
        validate_sql("SELEC * FRM orders", TABLES)
    assert info.value.retryable


def test_limit_added_capped_or_kept():
    assert "LIMIT 50" in validate_sql("SELECT * FROM orders", TABLES, max_rows=50).sql
    assert "LIMIT 100" in validate_sql("SELECT * FROM orders LIMIT 99999", TABLES, max_rows=100).sql
    kept = validate_sql("SELECT * FROM orders LIMIT 5", TABLES, max_rows=100)
    assert "LIMIT 5" in kept.sql and not kept.warnings


def test_cte_names_are_not_unknown_tables():
    r = validate_sql("WITH monthly AS (SELECT order_date FROM orders) SELECT * FROM monthly", TABLES)
    assert r.tables == ["orders"]