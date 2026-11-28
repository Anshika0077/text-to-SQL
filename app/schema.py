"""Schema understanding: read the database structure, choose relevant tables,
and write them out as text for the LLM."""

import re
from collections import deque
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

from app.db import get_pool

CONTEXT_PATH = Path(__file__).with_name("business_context.yaml")
MAX_SAMPLE_VALUES = 12   # text columns with this many distinct values or fewer get listed


# ---------------------------------------------------------------- data classes

@dataclass
class Column:
    name: str
    data_type: str
    nullable: bool
    is_pk: bool = False
    fk: tuple[str, str] | None = None          # (table, column) it points to
    comment: str | None = None
    sample_values: list[str] = field(default_factory=list)


@dataclass
class Table:
    name: str
    comment: str | None
    columns: list[Column]
    row_estimate: int = 0

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)


@dataclass
class SchemaInfo:
    tables: dict[str, Table]
    context: dict

    @property
    def table_names(self) -> set[str]:
        return set(self.tables)


    def join_hints(self, tables: set[str]) -> list[str]:
        """Every foreign key between the chosen tables, written as a join condition."""
        hints = []
        for t in sorted(tables):
            for c in self.tables[t].columns:
                if c.fk and c.fk[0] in tables:
                    hints.append(f"{t}.{c.name} = {c.fk[0]}.{c.fk[1]}")
        return hints

    def render(self, tables: set[str] | None = None) -> str:
        """Describe the chosen tables (default: all of them) as text for the prompt."""
        tables = tables or set(self.tables)
        notes = self.context.get("column_notes", {})
        lines: list[str] = []
        for name in sorted(tables):
            t = self.tables[name]
            header = f"TABLE {t.name}"
            if t.comment:
                header += f"  -- {t.comment}"
            if t.row_estimate:
                header += f" (~{t.row_estimate:,} rows)"
            lines.append(header)
            for c in t.columns:
                parts = [f"  {c.name} {c.data_type}"]
                if c.is_pk:
                    parts.append("PRIMARY KEY")
                if c.fk:
                    parts.append(f"REFERENCES {c.fk[0]}({c.fk[1]})")
                extra = []
                note = notes.get(f"{t.name}.{c.name}") or c.comment
                if note:
                    extra.append(note.rstrip("."))
                if c.sample_values:
                    extra.append("values: " + ", ".join(f"'{v}'" for v in c.sample_values))
                line = " ".join(parts)
                if extra:
                    line += "  -- " + "; ".join(extra)
                lines.append(line)
            lines.append("")
        joins = self.join_hints(tables)
        if joins:
            lines.append("JOINS: " + "; ".join(joins))
        return "\n".join(lines).strip()


    def neighbours(self) -> dict[str, set[str]]:
        """Which tables are directly linked, by a foreign key in either direction."""
        graph: dict[str, set[str]] = {t: set() for t in self.tables}
        for t in self.tables.values():
            for c in t.columns:
                if c.fk and c.fk[0] in graph:
                    graph[t.name].add(c.fk[0])
                    graph[c.fk[0]].add(t.name)
        return graph

    def relevant_tables(self, question: str) -> tuple[set[str], dict[str, float]]:
        """Score each table against the question; return the chosen tables and the scores."""
        words = _tokens(question)
        text = " " + " ".join(words) + " "
        scores: dict[str, float] = {t: 0.0 for t in self.tables}

        for t in self.tables.values():
            for variant in _name_variants(t.name):          # table name: 3 points
                if f" {variant} " in text:
                    scores[t.name] += 3
            for c in t.columns:
                if c.is_pk or c.fk:
                    continue                                 # id columns match too often
                for variant in _name_variants(c.name):      # column name: 1.5 points
                    if f" {variant} " in text:
                        scores[t.name] += 1.5
                for v in c.sample_values:                    # a known value like 'North': 2 points
                    if f" {' '.join(_tokens(v))} " in text:
                        scores[t.name] += 2

        for term, info in self.context.get("glossary", {}).items():   # glossary term: 3 points
            phrases = [term, *info.get("synonyms", [])]
            if any(f" {' '.join(_tokens(p))} " in text for p in phrases):
                for t in info.get("tables", []):
                    if t in scores:
                        scores[t] += 3

        chosen = {t for t, s in scores.items() if s > 0}
        if not chosen:
            return set(self.tables), scores      # no clue at all: send everything
        return self._connect(chosen), scores

    def _connect(self, chosen: set[str]) -> set[str]:
        """Add the bridge tables needed so every chosen table can be joined."""
        graph = self.neighbours()
        result = set(chosen)
        anchor = sorted(chosen)[0]
        for target in sorted(chosen - {anchor}):
            result.update(_shortest_path(graph, anchor, target))
        return result

    def render_glossary(self) -> str:
        out = []
        for term, info in self.context.get("glossary", {}).items():
            syn = info.get("synonyms", [])
            label = term + (f" (also: {', '.join(syn)})" if syn else "")
            out.append(f"- {label}: {' '.join(info['definition'].split())}")
        return "\n".join(out)

    def render_rules(self) -> str:
        return "\n".join(f"- {' '.join(r.split())}" for r in self.context.get("rules", []))

# ---------------------------------------------------------------- helpers

_WORD = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> list[str]:
    """'Which regions?' -> ['which', 'region']"""
    return [_singular(w) for w in _WORD.findall(text.lower())]


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"                    # categories -> category
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]                          # orders -> order
    return word


def _name_variants(identifier: str) -> set[str]:
    """order_items -> {'order item', 'item'}; unit_price -> {'unit price', 'price'}"""
    words = [_singular(w) for w in identifier.lower().split("_") if w]
    variants = {" ".join(words)}
    if len(words) > 1 and words[-1] not in {"id", "date", "name", "at", "on"}:
        variants.add(words[-1])
    return variants


def _shortest_path(graph: dict[str, set[str]], start: str, goal: str) -> list[str]:
    """Breadth-first search: the shortest chain of tables linking start to goal."""
    prev: dict[str, str | None] = {start: None}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        if node == goal:
            path = []
            while node is not None:
                path.append(node)
                node = prev[node]
            return path
        for nxt in sorted(graph.get(node, ())):
            if nxt not in prev:
                prev[nxt] = node
                queue.append(nxt)
    return [goal]

# ---------------------------------------------------------------- introspection

_TABLES_SQL = """
SELECT c.relname, obj_description(c.oid, 'pg_class'), c.reltuples::bigint
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v', 'm')
ORDER BY c.relname
"""

_COLUMNS_SQL = """
SELECT c.table_name, c.column_name, c.data_type, c.is_nullable = 'YES',
       col_description(format('%I.%I', c.table_schema, c.table_name)::regclass, c.ordinal_position)
FROM information_schema.columns c
WHERE c.table_schema = 'public'
ORDER BY c.table_name, c.ordinal_position
"""

# pg_constraint, NOT information_schema: information_schema hides keys from
# users who only have SELECT, which is exactly our analyst_ro user.
_KEYS_SQL = """
SELECT CASE con.contype WHEN 'p' THEN 'PRIMARY KEY' ELSE 'FOREIGN KEY' END,
       cl.relname, att.attname, fcl.relname, fatt.attname
FROM pg_constraint con
JOIN pg_class cl ON cl.oid = con.conrelid
JOIN pg_namespace n ON n.oid = cl.relnamespace
CROSS JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
JOIN pg_attribute att ON att.attrelid = con.conrelid AND att.attnum = k.attnum
LEFT JOIN pg_class fcl ON fcl.oid = con.confrelid
LEFT JOIN pg_attribute fatt ON fatt.attrelid = con.confrelid AND fatt.attnum = con.confkey[k.ord]
WHERE n.nspname = 'public' AND con.contype IN ('p', 'f')
"""


def load_context() -> dict:
    if CONTEXT_PATH.exists():
        return yaml.safe_load(CONTEXT_PATH.read_text()) or {}
    return {}


def introspect() -> SchemaInfo:
    tables: dict[str, Table] = {}
    with get_pool().connection() as conn, conn.cursor() as cur:
        # 1. tables
        cur.execute(_TABLES_SQL)
        for name, comment, rows in cur.fetchall():
            tables[name] = Table(name=name, comment=comment, columns=[], row_estimate=max(int(rows or 0), 0))

        # 2. columns
        cur.execute(_COLUMNS_SQL)
        for tname, cname, dtype, nullable, comment in cur.fetchall():
            if tname in tables:
                tables[tname].columns.append(Column(cname, dtype, nullable, comment=comment))

        # 3. primary and foreign keys
        cur.execute(_KEYS_SQL)
        for ctype, tname, cname, ftable, fcol in cur.fetchall():
            col = tables.get(tname) and tables[tname].column(cname)
            if not col:
                continue
            if ctype == "PRIMARY KEY":
                col.is_pk = True
            elif ftable:
                col.fk = (ftable, fcol)

        # 4. example values for short text columns (status, segment, region name...)
        for t in tables.values():
            for c in t.columns:
                if c.data_type not in ("text", "character varying") or c.is_pk:
                    continue
                cur.execute(
                    f'SELECT DISTINCT "{c.name}" FROM "{t.name}" WHERE "{c.name}" IS NOT NULL '
                    f"ORDER BY 1 LIMIT {MAX_SAMPLE_VALUES + 1}"
                )
                values = [r[0] for r in cur.fetchall()]
                if len(values) <= MAX_SAMPLE_VALUES:
                    c.sample_values = values
        conn.rollback()
    return SchemaInfo(tables=tables, context=load_context())


@lru_cache
def get_schema() -> SchemaInfo:
    return introspect()