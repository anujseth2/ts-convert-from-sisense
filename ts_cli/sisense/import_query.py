"""Read the SQL a Sisense cube table was imported with (``configOptions.importQuery``).

Sisense tables imported through a query get a generated ``tq_...`` id, so the table's own
id says nothing about which warehouse table it reads. The query does:

- A plain select from ONE table (``SELECT * FROM `dwh`.`Company_D```, or a list of
  columns, optionally ``col AS alias``) reads that table directly. The converter points the
  Table TML at it, and an aliased column keeps its source name as ``db_column_name``.
- Anything else (joins, WHERE, GROUP BY, UNION, CTEs, functions or expressions) builds a
  result no warehouse table holds. It needs a view in the warehouse; the converter flags it
  and writes the SQL out so the view can be written from it.

Pure functions, no I/O.
"""
from __future__ import annotations

import re

_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)
_SIMPLE = re.compile(
    r"^select\s+(?P<cols>.+?)\s+from\s+(?P<table>[`\"\[\]\w.]+)"
    r"(?:\s+(?:as\s+)?(?P<alias>[`\"\w]+))?$", re.I | re.S)
_IDENT = r"[`\"\[]?[\w ]+?[`\"\]]?"
_COL = re.compile(rf"^(?:(?P<q>{_IDENT})\.)?(?P<col>{_IDENT}|\*)"
                  rf"(?:\s+(?:as\s+)?(?P<alias>{_IDENT}|'[^']+'))?$", re.I)
_NOT_SIMPLE = re.compile(r"\b(join|where|group|union|having|order|limit|with|distinct|"
                         r"case|over)\b|\(", re.I)


def _unquote(s: str) -> str:
    return (s or "").strip().strip("`\"[]'").strip()


def clean_sql(sql: str) -> str:
    """Comments removed, whitespace collapsed, a trailing ';' dropped."""
    s = " ".join(_COMMENT.sub(" ", sql or "").split())
    return s.rstrip("; ").strip()


def read_import_query(sql: str) -> dict | None:
    """An import query -> what it reads.

    Returns None for no query, else
    ``{"kind": "table", "table", "schema", "columns": {name: source} | None}`` for a plain
    single-table select (``columns`` lists only renamed columns, None when none are), or
    ``{"kind": "query", "sql", "reason"}`` for SQL that needs a warehouse view."""
    if not (sql or "").strip():
        return None
    s = clean_sql(sql)
    m = _SIMPLE.match(s)
    hit = _NOT_SIMPLE.search(s)
    if hit:
        reason = ("uses functions or expressions" if hit.group(0) == "("
                  else f"uses {hit.group(0).upper()}")
        return {"kind": "query", "sql": sql.strip(), "reason": reason}
    if not m:
        return {"kind": "query", "sql": sql.strip(), "reason": "not a plain select"}
    parts = [_unquote(p) for p in re.split(r"\.(?=(?:[^`\"]*[`\"][^`\"]*[`\"])*[^`\"]*$)",
                                            m.group("table"))]
    table, schema = parts[-1], (parts[-2] if len(parts) > 1 else None)
    alias = _unquote(m.group("alias") or "")
    if alias.lower() in ("where", "join", "left", "inner"):
        return {"kind": "query", "sql": sql.strip(), "reason": "not a plain select"}
    renames = {}
    for item in (c.strip() for c in m.group("cols").split(",")):
        cm = _COL.match(item)
        if not cm:
            return {"kind": "query", "sql": sql.strip(), "reason": f"column '{item}'"}
        q = _unquote(cm.group("q") or "")
        if q and q.lower() not in (table.lower(), alias.lower()):
            return {"kind": "query", "sql": sql.strip(), "reason": f"column '{item}'"}
        col = _unquote(cm.group("col"))
        if col == "*":
            continue
        name = _unquote(cm.group("alias") or "") or col
        if name != col:
            renames[name] = col
    return {"kind": "table", "table": table, "schema": schema,
            "columns": renames or None}
