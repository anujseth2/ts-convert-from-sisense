"""Fit converted Table TML to the warehouse the connection actually reads.

Sisense reports column names and types from its own source (often an application database),
not from the warehouse ThoughtSpot connects to. A Sisense boolean can be a VARCHAR or NUMBER
column in the warehouse, and the warehouse may store names in another case. ThoughtSpot then
refuses the import ("DataType BOOL does not match CDW DataType", "External column ... does
not exist").

``ts sisense fit-warehouse`` asks the connection for the real columns of every table
(``POST /api/rest/2.0/connection/search`` with ``data_warehouse_object_type: COLUMN``) and
applies them here: each column matched case-insensitively takes the warehouse's name and
type. Nothing is dropped: a table or column the warehouse lacks is reported, not removed.
Pure functions; the CLI command does the HTTP calls.
"""
from __future__ import annotations

_NUMERIC = {"INT64", "INT32", "DOUBLE", "FLOAT", "DECIMAL"}


def warehouse_columns(search_response: list) -> dict:
    """connection/search COLUMN response -> {(database, schema, table): [{name, data_type}]}."""
    out: dict = {}
    for conn in search_response or []:
        objs = conn.get("data_warehouse_objects") or {}
        for d in objs.get("databases") or []:
            for s in d.get("schemas") or []:
                for t in s.get("tables") or []:
                    out[(d["name"], s["name"], t["name"])] = [
                        {"name": c["name"], "data_type": c.get("data_type")}
                        for c in t.get("columns") or []]
    return out


def warehouse_tables(search_response: list) -> dict:
    """connection/search TABLE response -> {(database, schema): [table names]}."""
    out: dict = {}
    for conn in search_response or []:
        for d in (conn.get("data_warehouse_objects") or {}).get("databases") or []:
            for s in d.get("schemas") or []:
                out[(d["name"], s["name"])] = [t["name"] for t in s.get("tables") or []]
    return out


def fit_table(tml: dict, wh_cols: list | None) -> dict:
    """Apply the warehouse's columns to one Table TML in place. Returns what changed.

    ``wh_cols`` None means the warehouse has no such table. A column matched
    case-insensitively on ``db_column_name`` takes the warehouse name and data type; a
    measure whose warehouse type is not numeric becomes an attribute."""
    t = tml["table"]
    rep = {"table": t["name"], "db_table": t["db_table"], "found": wh_cols is not None,
           "renamed": [], "retyped": [], "to_attribute": [], "missing": []}
    if wh_cols is None:
        return rep
    idx = {c["name"].lower(): c for c in wh_cols}
    for col in t.get("columns", []):
        w = idx.get(str(col.get("db_column_name", "")).lower())
        if not w:
            rep["missing"].append(col.get("db_column_name"))
            continue
        if col["db_column_name"] != w["name"]:
            rep["renamed"].append([col["db_column_name"], w["name"]])
            col["db_column_name"] = w["name"]
        dcp = col.setdefault("db_column_properties", {})
        if w.get("data_type") and dcp.get("data_type") != w["data_type"]:
            rep["retyped"].append([col["name"], dcp.get("data_type"), w["data_type"]])
            dcp["data_type"] = w["data_type"]
        props = col.get("properties") or {}
        if props.get("column_type") == "MEASURE" and dcp.get("data_type") not in _NUMERIC:
            props["column_type"] = "ATTRIBUTE"
            props.pop("aggregation", None)
            rep["to_attribute"].append(col["name"])
    return rep


def match_table_case(db_table: str, names: list) -> str | None:
    """The warehouse's spelling of a table name that differs only in case, else None."""
    hits = [n for n in names if n.lower() == db_table.lower()]
    return hits[0] if len(hits) == 1 else None
