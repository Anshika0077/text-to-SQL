"""SQL safety checks on the parsed syntax tree, not on the raw text.

Blocked: anything but a single SELECT, data-changing statements anywhere in
the tree, system tables, and dangerous functions. Fixed automatically: a
LIMIT is added or capped. The SQL that runs is regenerated from the checked
tree, so what was validated is exactly what executes."""

import logging
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

# sqlglot warns when it can't fully parse a statement; we block those anyway
logging.getLogger("sqlglot").setLevel(logging.ERROR)


class SQLValidationError(Exception):
    """Wrong but harmless (bad syntax, unknown table). The LLM may try again."""
    retryable = True


class SecurityViolation(SQLValidationError):
    """Tried something forbidden. Never retried."""
    retryable = False


@dataclass
class ValidationResult:
    sql: str
    tables: list[str]
    warnings: list[str] = field(default_factory=list)


def _types(*names: str) -> tuple:
    """sqlglot renames classes between versions; collect only the ones that exist."""
    return tuple(getattr(exp, n) for n in names if hasattr(exp, n))


FORBIDDEN_NODES = _types(
    "Insert", "Update", "Delete", "Merge", "Drop", "Create", "Alter", "AlterTable",
    "TruncateTable", "Command", "Copy", "Grant", "Revoke", "Set", "SetItem",
    "Transaction", "Commit", "Rollback", "Use", "Pragma", "LoadData", "Analyze",
    "Into", "Lock",
)
QUERY_ROOTS = _types("Select", "SetOperation", "Union", "Intersect", "Except")
BLOCKED_SCHEMAS = {"pg_catalog", "information_schema", "pg_toast"}
BLOCKED_FUNCTIONS = {
    "pg_sleep", "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file",
    "pg_terminate_backend", "pg_cancel_backend", "pg_reload_conf",
    "lo_import", "lo_export", "dblink", "dblink_exec", "set_config", "current_setting",
    "query_to_xml", "query_to_xml_and_xmlschema", "cursor_to_xml", "table_to_xml",
    "database_to_xml", "schema_to_xml", "copy", "system", "exec", "execute",
}
BLOCKED_PREFIXES = ("pg_", "lo_", "dblink")


def validate_sql(sql: str, allowed_tables: set[str], max_rows: int = 1000) -> ValidationResult:
    text = (sql or "").strip()
    if not text:
        raise SQLValidationError("The model returned an empty query.")

    # 1. Parse
    try:
        statements = [s for s in sqlglot.parse(text, read="postgres") if s is not None]
    except ParseError as exc:
        first = exc.errors[0]["description"] if getattr(exc, "errors", None) else str(exc)
        raise SQLValidationError(f"SQL syntax error: {first}") from exc

    # 2. Exactly one statement
    if not statements:
        raise SQLValidationError("No SQL statement found.")
    if len(statements) > 1:
        raise SecurityViolation("Only one statement is allowed per query.")

    # 3. It must be a query
    root = statements[0]
    if not isinstance(root, QUERY_ROOTS):
        kind = root.key.upper()
        if isinstance(root, FORBIDDEN_NODES):
            raise SecurityViolation(f"Only SELECT queries are allowed (got {kind}).")
        raise SQLValidationError(f"That is not a valid SELECT query (parsed as {kind}). Check the syntax.")

    # 4. Nothing harmful anywhere inside it (CTEs, subqueries...)
    for node in root.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise SecurityViolation(f"Operation not allowed: {node.key.upper()}.")

    # 5. Functions and 6. tables
    _check_functions(root)
    tables = _check_tables(root, allowed_tables)

    # 7. LIMIT
    warnings: list[str] = []
    root = _enforce_limit(root, max_rows, warnings)

    # 8. Run the SQL regenerated from the checked tree
    return ValidationResult(sql=root.sql(dialect="postgres", pretty=True), tables=sorted(tables), warnings=warnings)


def _function_name(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.this).lower()
    return node.sql_name().lower()


def _check_functions(root: exp.Expression) -> None:
    for node in root.find_all(exp.Func):
        name = _function_name(node)
        if name in BLOCKED_FUNCTIONS or name.startswith(BLOCKED_PREFIXES):
            raise SecurityViolation(f"Function not allowed: {name}().")


def _check_tables(root: exp.Expression, allowed: set[str]) -> set[str]:
    allowed_lower = {t.lower() for t in allowed}
    ctes = {cte.alias_or_name.lower() for cte in root.find_all(exp.CTE)}
    used: set[str] = set()
    for table in root.find_all(exp.Table):
        if isinstance(table.this, exp.Func):          # FROM generate_series(...) is a function, not a table
            continue
        name = (table.name or "").lower()
        schema = (table.db or "").lower()
        if not name:
            continue
        if schema in BLOCKED_SCHEMAS or name.startswith("pg_"):
            raise SecurityViolation(f"Access to system tables is not allowed ({table.sql()}).")
        if schema and schema != "public":
            raise SecurityViolation(f"Only the public schema can be queried ({table.sql()}).")
        if name in ctes and not schema:
            continue
        if name not in allowed_lower:
            raise SQLValidationError(
                f"Unknown table '{name}'. Available tables: {', '.join(sorted(allowed_lower))}."
            )
        used.add(name)
    return used


def _limit_value(node: exp.Expression) -> int | None:
    limit = node.args.get("limit")
    if limit is None:
        return None
    value = limit.expression if isinstance(limit, exp.Limit) else limit
    if isinstance(value, exp.Literal) and value.is_int:
        return int(value.this)
    return -1


def _enforce_limit(root: exp.Expression, max_rows: int, warnings: list[str]) -> exp.Expression:
    current = _limit_value(root)
    if current is not None and 0 <= current <= max_rows:
        return root
    warnings.append(f"Added LIMIT {max_rows}." if current is None else f"LIMIT reduced to {max_rows}.")
    if isinstance(root, exp.Select):
        return root.limit(max_rows, copy=True)
    # UNION etc: wrap it so the limit applies to the whole result
    return exp.select("*").from_(root.subquery("q")).limit(max_rows)