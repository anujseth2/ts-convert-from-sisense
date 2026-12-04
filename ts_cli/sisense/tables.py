"""Sisense -> ThoughtSpot Table TML + naming/type/cardinality helpers.

Ported from the standalone converter (map/model.py). Pure functions, no I/O.
Repo invariant: a table TML connection block carries the connection display NAME
only, never a GUID (.claude/rules/ts-cli.md, the "connection_name" convention).

Physical-name conventions (from the standalone converter):
  db_table       = SourceTable.id with a trailing ".csv" stripped (optionally lowered)
  db_column_name = column display name with spaces -> underscores
  logical name   = the Sisense display name (kept, may contain spaces)
"""
from __future__ import annotations

import re

from ts_cli.sisense.functions import _DATE_LEVEL_WORDS as _DATE_LEVELS

# Normalized type token (from parsing._to_datatype) -> TML data_type enum.
_TML_TYPE = {
    "int64": "INT64",
    "double": "DOUBLE",
    "bool": "BOOL",
    "string": "VARCHAR",
    "date": "DATE",
    "datetime": "DATE_TIME",
    "unknown": "VARCHAR",
}

# Sisense v2 `relations` does NOT export cardinality (defaults to UNKNOWN), so this
# maps a known value through and defaults the rest to MANY_TO_ONE (fact -> dimension).
_CARD = {
    "many_to_one": "MANY_TO_ONE", "one_to_one": "ONE_TO_ONE",
    "one_to_many": "ONE_TO_MANY", "many_to_many": "MANY_TO_MANY",
}


def _slug(name) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", str(name)).strip("-").lower() or "obj"


def _clean(table_id) -> str:
    """Table id -> logical table name: strip a trailing '.csv' (Sisense CSV datasets)."""
    s = str(table_id)
    return s[:-4] if s.lower().endswith(".csv") else s


def _dbname(name, case: str = "as-is") -> str:
    """Display name -> a warehouse-safe physical column name (spaces -> underscores),
    optionally upper- or lower-cased to match how the warehouse stores column names."""
    s = str(name).replace(" ", "_")
    return s.upper() if case == "upper" else s.lower() if case == "lower" else s


# A numeric column whose name looks dimensional is an ATTRIBUTE, not a SUM measure.
# Suffixes are matched on the whole (lowercased) name; terms are matched as whole
# tokens (camelCase- and separator-split) so "Info" is not mistaken for a "...no" key.
_DIM_SUFFIXES = ("id", "key", "code", "number", "zip", "postal")
_DIM_TERMS = frozenset({
    "year", "quarter", "month", "week", "day", "date", "datetime",
    "age", "rank", "rating", "status", "flag",
    "id", "key", "code", "no", "number", "zip", "postal",
})


def _dim_tokens(name) -> list:
    """Split a name into lowercase tokens on separators AND camelCase boundaries."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name))
    return re.findall(r"[a-z0-9]+", spaced.lower())


def _is_dimensional_name(name) -> bool:
    """True when a numeric column's name reads as a key/date/category rather than a metric."""
    lower = str(name).strip().lower()
    if lower.endswith(_DIM_SUFFIXES):
        return True
    return any(tok in _DIM_TERMS for tok in _dim_tokens(name))


def _tml_type(data_type) -> str:
    return _TML_TYPE.get((data_type or "").strip().lower(), "VARCHAR")


# Value aggregations that make a numeric column a measure. Counts are left out on purpose:
# counting rows/ids is the widget's own `unique count(...)` / `count(...)` formula, and an
# id column must stay an attribute (lint I5).
_AGG_TML = {"sum": "SUM", "avg": "AVERAGE", "average": "AVERAGE", "min": "MIN", "max": "MAX",
            "median": "MEDIAN", "stdev": "STD_DEVIATION", "var": "VARIANCE"}
_AGG_CALL = re.compile(r"([A-Za-z_]\w*)\s*\(\s*$")


def _ref_key(table, column) -> tuple:
    return (str(table or "").strip().lower(), str(column or "").strip().lower())


def _dim_key(dim) -> tuple | None:
    """'[Table.Column (Calendar)]' -> ('table', 'column'), or None for an unqualified ref."""
    inner = str(dim or "").strip().strip("[]")
    if "." not in inner:
        return None
    table, col = inner.split(".", 1)
    m = re.search(r"^(.*?)\s*\(([^)]*)\)\s*$", col)
    if m and m.group(2).strip().lower() in _DATE_LEVELS:
        col = m.group(1)
    return _ref_key(table, col)


def widget_aggregations(inv: dict) -> dict:
    """{(table, column): TML aggregation} for every column a widget aggregates.

    Sisense columns carry no role: a widget decides whether a number is summed, averaged
    or shown as is. A numeric column becomes a Model MEASURE only when some widget
    aggregates it (with that widget's aggregation); otherwise it stays a per-row ATTRIBUTE,
    so a rate or price is never silently summed."""
    out: dict = {}

    def note(key, agg):
        tml = _AGG_TML.get(str(agg or "").lower())
        if key and tml and key not in out:
            out[key] = tml

    for w in inv.get("widgets", []) or []:
        for f in w.get("fields", []) or []:
            if f.get("kind") != "measure":
                continue
            if f.get("dim") and f.get("agg"):
                note(_dim_key(f["dim"]), f["agg"])
            fm = f.get("formula") or {}
            expr = fm.get("expression") or ""
            for key, ctx in (fm.get("context") or {}).items():
                if not isinstance(ctx, dict):
                    continue
                ref = _ref_key(ctx.get("table"), ctx.get("column")) if ctx.get("table") \
                    else _dim_key(ctx.get("dim"))
                agg = ctx.get("agg")
                if not agg:
                    token = key if key.startswith("[") else f"[{key}]"
                    pos = expr.find(token)
                    m = _AGG_CALL.search(expr[:pos]) if pos >= 0 else None
                    agg = m.group(1) if m and m.group(1).lower() in _AGG_TML else None
                if agg:
                    note(ref, agg)
    return out


def _col_role(col: dict, aggregated: dict | None = None, table_id=None) -> tuple:
    """Infer (column_type, aggregation, review_note) for a parsed Sisense column.

    An explicit `role` wins. A numeric column that a widget aggregates is a MEASURE with
    that aggregation (``aggregated`` from widget_aggregations). Every other column, numeric
    or not, is an ATTRIBUTE: Sisense has no column roles, so a number nobody aggregates
    (a rate, a price, a flag) is shown per row rather than summed. When ``aggregated`` is
    None (no widget context at all) a numeric, non-dimensional column falls back to a SUM
    measure carrying a review note (flag, don't downgrade)."""
    role = (col.get("role") or "").strip().upper() if col.get("role") else None
    if role in ("ATTRIBUTE", "MEASURE"):
        return role, ("SUM" if role == "MEASURE" else None), None
    numeric = (col.get("data_type") or "").strip().lower() in ("int64", "double")
    if not numeric:
        return "ATTRIBUTE", None, None
    if aggregated is not None:
        agg = aggregated.get(_ref_key(table_id, col.get("name"))) \
            or aggregated.get(_ref_key(table_id, col.get("id")))
        return ("MEASURE", agg, None) if agg else ("ATTRIBUTE", None, None)
    if not _is_dimensional_name(col.get("name", "")):
        return "MEASURE", "SUM", (
            "auto-classified as a SUM measure (numeric column, source gave no role) — "
            "verify it is a metric and not a dimensional attribute (e.g. a code/year)")
    return "ATTRIBUTE", None, None


def _cardinality(rel: dict) -> tuple:
    """Relation cardinality -> (TML cardinality, defaulted?).

    Sisense v2 exports carry no cardinality, so an absent/unknown value defaults to
    MANY_TO_ONE with defaulted=True — the caller flags the relation NEEDS REVIEW because a
    true many-to-many bridge silently defaulted to MANY_TO_ONE will fan out / double-count."""
    card = _CARD.get((rel.get("cardinality") or "").strip().lower())
    if card is None:
        return "MANY_TO_ONE", True
    return card, False


def build_table_tml(table: dict, connection_name: str, db: str, schema: str,
                    warnings: list, lower_db_table: bool = False,
                    aggregated: dict | None = None, roles: list | None = None,
                    db_column_case: str = "as-is") -> tuple:
    """Build a Table TML. Returns (tml_dict, dropped_column_display_names).

    One Table TML per PHYSICAL table: ``roles`` lists every cube table (role) that reads it,
    their columns are merged, and a column is a measure if any role's widgets aggregate it.
    Logical column names stay the Sisense display names (the model references those);
    db_table / db_column_name are the warehouse-safe physical names: a column an import
    query renamed keeps its source name, and ``db_column_case`` upper/lower-cases column
    names for warehouses that store them that way (Snowflake upper). The connection block
    carries name only (never fqn) per the repo invariant.
    """
    roles = roles or [table]
    cols, seen = [], {}
    for r in roles:
        for c in r.get("columns", []):
            ctype, agg, _note = _col_role(c, aggregated, r.get("id"))
            if c["name"] in seen:                     # same column on another role
                if ctype == "MEASURE":
                    seen[c["name"]]["properties"] = {"column_type": ctype, "aggregation": agg}
                continue
            props = {"column_type": ctype}
            if agg:
                props["aggregation"] = agg
            entry = {
                "name": c["name"],
                "db_column_name": _dbname(c.get("db_name") or c["name"], db_column_case),
                "properties": props,
                "db_column_properties": {"data_type": _tml_type(c.get("data_type"))},
            }
            seen[c["name"]] = entry
            cols.append(entry)
    name = _clean(table.get("physical") or table.get("id") or table.get("name"))
    db_table = name.lower() if lower_db_table else name
    tbl = {
        "name": name,
        "db": db,
        "schema": schema,
        "db_table": db_table,
        "connection": {"name": connection_name},
        "columns": cols,
    }
    obj = {"obj_id": f"{_slug(name)}-sisense", "table": tbl}
    return obj, []
