"""Static (no database) SQL checks with sqlglot.

1. Syntax: parse with the T-SQL dialect.
2. Catalog: every table / column referenced must be documented in the ontology.
   This is a deterministic backstop to the LLM validator's hallucination check.
   Columns of curated views, CTEs and sub-queries are not documented, so
   references through them are not checked.
"""

from __future__ import annotations

import re

import sqlglot
from sqlglot import exp

from app.ontology import Catalog

_EXEC_RE = re.compile(r"\bEXEC(?:UTE)?\s+([\[\]\w\.]+)", re.IGNORECASE)


def check_syntax(sql: str) -> tuple[bool, str | None]:
    """Parse SQL as T-SQL. Returns (ok, error_message)."""
    try:
        statements = sqlglot.parse(sql, read="tsql")
    except sqlglot.errors.ParseError as exc:
        return False, str(exc).splitlines()[0][:500]
    except Exception as exc:  # sqlglot can raise TokenError etc.
        return False, f"{type(exc).__name__}: {exc}"[:500]
    if not [s for s in statements if s is not None]:
        return False, "No SQL statement found."
    return True, None


def _name(node: exp.Table) -> str:
    return ".".join(p for p in (node.catalog, node.db, node.name) if p)


def find_unknown_objects(sql: str, catalog: Catalog) -> list[str]:
    """Return tables/columns referenced in `sql` that the ontology does not document.

    Returns an empty list if the SQL cannot be parsed (syntax is reported separately).
    """
    unknown: list[str] = []

    procs = _EXEC_RE.findall(sql)
    proc_names = {proc.replace("[", "").replace("]", "").lower() for proc in procs}
    for proc in procs:
        if catalog.resolve(proc) is None:
            unknown.append(f"procedure {proc}")

    try:
        statements = [s for s in sqlglot.parse(sql, read="tsql") if s is not None]
    except Exception:
        return unknown

    for stmt in statements:
        cte_names = {c.alias_or_name.lower() for c in stmt.find_all(exp.CTE)}
        subquery_aliases = {s.alias.lower() for s in stmt.find_all(exp.Subquery) if s.alias}
        select_aliases = {a.alias.lower() for a in stmt.find_all(exp.Alias) if a.alias}

        # alias / name -> catalog key (None = not checkable: CTE, view, unknown)
        sources: dict[str, str | None] = {}
        all_sources_checkable = not subquery_aliases
        for table in stmt.find_all(exp.Table):
            full = _name(table)
            if full.lower() in proc_names:
                continue
            if not full or (not table.db and full.lower() in cte_names):
                all_sources_checkable = False
                if table.alias:
                    sources[table.alias.lower()] = None
                continue
            key = catalog.resolve(full)
            if key is None:
                unknown.append(f"table {full}")
            checkable = key if key in catalog.tables else None
            if checkable is None:
                all_sources_checkable = False
            for ref in {table.alias.lower() if table.alias else "", table.name.lower(), full.lower()} - {""}:
                sources[ref] = checkable

        for col in stmt.find_all(exp.Column):
            if isinstance(col.this, exp.Star):
                continue
            col_name = col.name.lower()
            qualifier = col.table.lower() if col.table else ""
            if qualifier:
                key = sources.get(qualifier)
                if key is not None and col_name not in catalog.tables[key]:
                    unknown.append(f"column {key}.{col.name}")
            elif all_sources_checkable and col_name not in select_aliases:
                keys = [k for k in set(sources.values()) if k]
                if keys and not any(col_name in catalog.tables[k] for k in keys):
                    unknown.append(f"column {col.name}")

    return list(dict.fromkeys(unknown))  # de-duplicate, keep order
