"""Sisense -> ThoughtSpot Model TML assembly (joins, columns, calc-column formulas).

Ported from the standalone converter (map/model.py). Pure functions, no I/O. The
top-level entry point is assemble(): parsed inventory -> (files, mapping), mirroring
the Power BI converter's assemble. build_model_tml builds the Model TML itself.

Join orientation: every join runs from the fact (MANY) side to the dimension (ONE) side,
with cardinality read from the relation (default MANY_TO_ONE). Sisense exports no
cardinality, so the fact side is inferred by ranking every table once (_fact_rank) and
orienting each relation from the higher-ranked table to the lower. One global ranking
makes the graph acyclic by construction and, unlike a per-relation sort over a set of two
table ids, never depends on hash order (BL-398 — the join set used to vary with
PYTHONHASHSEED, so `ts tml lint` I17 passed on one run and failed on the next).

Model columns: every table's columns are kept. When several tables share a column name
("Name" on Company_D, Candidate_D, JobOwner, ...), the copy on the MOST-CONNECTED table
keeps the plain name and every other copy is named "Table Name" (column_display_map), so
no widget silently reads another table's column. The Liveboard path rewrites widget refs to
these names before resolving them (qualify_inventory_refs).

Tables: one Table TML per PHYSICAL table. A physical table that plays several roles in the
cube (Recruiter_D as JobOwner, RecruitingManager, ...) gets one aliased model_tables entry
per role; joins select the role with ``with:`` and name physical tables in ``on:`` (I19).

Serialization is NOT done here (assemble returns dicts); the command module serializes
with the shared ts_cli.tml_common.dump_tml_yaml. Formula-name transforms reuse the
shared ts_cli.formula_common helpers (never re-implemented per platform).
"""
from __future__ import annotations

from collections import Counter

from ts_cli.formula_common import (add_formula_prefix, expr_is_aggregated,
                                    fix_double_aggregation, resolve_name_collisions)
from ts_cli.sisense.functions import translate_jaql
from ts_cli.spotql_ops import declare_formula_aggregations
from ts_cli.sisense.functions import _DATE_LEVEL_WORDS as _DATE_LEVELS
from ts_cli.sisense.tables import (_cardinality, _clean, _col_role, _dim_key, _ref_key, _slug,
                                   build_table_tml, widget_aggregations)
import re


def _connectivity(relations: list) -> Counter:
    """table_id -> number of relation endpoints it participates in (the fact is highest)."""
    part: Counter = Counter()
    for rel in relations:
        for ep in rel.get("endpoints", []) or []:
            if ep.get("table"):
                part[ep["table"]] += 1
    return part


def _malformed_relation_note(eps: list, table_ids: set) -> str:
    """Why a relation cannot become a join, or "" when it is a well-formed binary one."""
    if len(eps) < 2 or len(eps) % 2 != 0:
        return "relation does not have an even number (>= 2) of endpoints"
    if any(ep.get("table") not in table_ids for ep in eps):
        return "relation references an unknown table"
    rel_tables = {ep.get("table") for ep in eps if ep.get("table")}
    if len(rel_tables) != 2:
        return f"relation spans {len(rel_tables)} tables; expected a binary relation"
    return ""


def _binary_relation_tables(rel: dict, table_ids: set):
    """The two table ids a well-formed relation joins, else None (the caller flags it)."""
    eps = rel.get("endpoints") or []
    if _malformed_relation_note(eps, table_ids):
        return None
    return {ep["table"] for ep in eps}


def _join_key_uses(relations: list, table_ids: set) -> dict:
    """table_id -> Counter{frozenset(join columns): relations joined on that key set}."""
    uses: dict = {}
    for rel in relations:
        if _binary_relation_tables(rel, table_ids) is None:
            continue
        keys: dict = {}
        for ep in rel["endpoints"]:
            keys.setdefault(ep["table"], set()).add(ep.get("column"))
        for tid, cols in keys.items():
            uses.setdefault(tid, Counter())[frozenset(cols)] += 1
    return uses


def _fact_rank(tables: list, relations: list, part: Counter) -> dict:
    """table_id -> sort key; ascending order = most fact-like first (the join source).

    Sisense exports no cardinality, so the MANY side is inferred from the shape of the
    relations, strongest signal first:
      1. more distinct join keys — a fact carries one foreign key per dimension it
         references, while a dimension is joined on its one key however many tables
         reference it (two facts sharing Product and Calendar: facts 2, dimensions 1);
      2. fewer shared keys — a key set a table joins on in two or more relations is its
         own key, referenced from several sides, which makes it the ONE side there (a
         snowflaked Product joined by two facts and to Category out-counts the facts on
         relations, but its ProductID is shared);
      3. more measure columns (the side holding the numbers is the fact);
      4. more relation endpoints (the standalone converter's original signal);
      5. table id — a total, hash-independent tie-break.
    """
    table_ids = {t["id"] for t in tables}
    uses = _join_key_uses(relations, table_ids)
    rank: dict = {}
    for t in tables:
        tid = t["id"]
        keys = uses.get(tid, Counter())
        shared = sum(1 for n in keys.values() if n > 1)
        measures = sum(1 for c in t.get("columns", []) if _col_role(c)[0] == "MEASURE")
        rank[tid] = (-len(keys), shared, -measures, -part[tid], str(tid))
    return rank


def _col_name_index(tables: list) -> dict:
    """(table_id, column_id) -> column display name — resolves join endpoints (which carry
    the column *id*) to the display *name* the model columns register under (Finding 6)."""
    idx: dict = {}
    for t in tables:
        tid = t["id"]
        for c in t.get("columns", []):
            idx[(tid, c["id"])] = c["name"]
    return idx


def _pair_on_token(pair: tuple, src_table, name_idx: dict, phys: dict | None = None) -> tuple:
    """One (from,to) endpoint pair -> ('[S::name] = [D::name]', None) or (None, note).

    Resolves each endpoint's column *id* to its display *name* so the ON token matches the
    model column_id exactly ({Table}::{name}); an unresolvable id yields a review note."""
    src_ep = next((e for e in pair if e.get("table") == src_table), None)
    dst_ep = next((e for e in pair if e.get("table") != src_table), None)
    if src_ep is None or dst_ep is None:
        return None, "a composite-key pair does not span both join tables"
    s_name = name_idx.get((src_ep.get("table"), src_ep.get("column")))
    d_name = name_idx.get((dst_ep.get("table"), dst_ep.get("column")))
    if not s_name or not d_name:
        return None, "a join key column id could not be resolved to a column name"
    phys = phys or {}
    s_tab = phys.get(src_ep["table"], src_ep["table"])
    d_tab = phys.get(dst_ep["table"], dst_ep["table"])
    # ON names the PHYSICAL tables; `with:` on the join selects the role's alias (I19).
    return f"[{_clean(s_tab)}::{s_name}] = [{_clean(d_tab)}::{d_name}]", None


def _join_on_clause(eps: list, src_table, name_idx: dict, phys: dict | None = None) -> tuple:
    """All endpoint pairs -> a conjoined ON clause (composite keys AND'd), or (None, note).

    Endpoints arrive as consecutive (from,to) pairs; every pair is emitted so a two-column
    key produces '[S::c1] = [D::c1] AND [S::c2] = [D::c2]' (Finding 3 — no dropped pair)."""
    tokens: list = []
    for i in range(0, len(eps) - 1, 2):
        tok, err = _pair_on_token((eps[i], eps[i + 1]), src_table, name_idx, phys)
        if err:
            return None, err
        tokens.append(tok)
    return " AND ".join(tokens), None


def _build_one_join(rel: dict, rank: dict, table_ids: set, join_type: str,
                    name_idx: dict, joins_by_src: dict, phys: dict | None = None) -> dict:
    """Emit one relation's join (into joins_by_src) and return its status row."""
    eps = rel.get("endpoints") or []
    bad = _malformed_relation_note(eps, table_ids)
    if bad:
        return {"name": "?", "status": "NEEDS REVIEW", "note": bad}
    # The more fact-like table (lower _fact_rank key) is the source (MANY) side.
    src_table, dst_table = sorted(_binary_relation_tables(rel, table_ids), key=rank.__getitem__)
    nm = f"{_clean(src_table)}_to_{_clean(dst_table)}"
    on, err = _join_on_clause(eps, src_table, name_idx, phys)
    if err:
        return {"name": nm, "status": "NEEDS REVIEW", "note": err}
    card, defaulted = _cardinality(rel)
    if card == "MANY_TO_MANY":
        # A Model join cannot be MANY_TO_MANY (error 14528, lint I20); as MANY_TO_ONE it
        # would fan out silently. Leave it out and say why (BL-397).
        return {"name": nm, "status": "NEEDS REVIEW",
                "note": "many-to-many relation has no Model join (ThoughtSpot rejects "
                        "MANY_TO_MANY); join skipped — model a bridge table in the warehouse "
                        "and join it MANY_TO_ONE from each side"}
    joins_by_src.setdefault(src_table, []).append({
        "with": _clean(dst_table), "on": on, "type": join_type, "cardinality": card})
    if defaulted:
        return {"name": nm, "status": "NEEDS REVIEW",
                "note": (f"{join_type}, {card}; cardinality defaulted to MANY_TO_ONE "
                         "(Sisense exports none) — verify; a many-to-many bridge will fan out")}
    return {"name": nm, "status": "Migrated", "note": f"{join_type}, {card}"}


def _build_joins(relations: list, rank: dict, table_ids: set, join_type: str,
                 name_idx: dict, phys: dict | None = None) -> tuple:
    """Relations -> ({src_table_id: [join,...]} keyed by the fact/source side, rel status
    rows). The higher-ranked table (_fact_rank) is the source; cardinality via _cardinality."""
    joins_by_src: dict = {}
    rel_rows: list = [_build_one_join(rel, rank, table_ids, join_type, name_idx, joins_by_src,
                                      phys) for rel in relations]
    return joins_by_src, rel_rows


def _physical_cols(t: dict) -> list:
    return [c for c in t.get("columns", []) if not (c.get("calculated") and c.get("expression"))]


def column_display_map(tables: list, part: Counter) -> dict:
    """{(table_id, column_name): model display name} for every physical column.

    The copy of a shared name on the MOST-CONNECTED table keeps the plain name; every other
    copy becomes "Table Name" (no parentheses: ThoughtSpot formulas and searches would parse
    them as syntax). A name used by one table stays plain. Names are compared
    case-insensitively, as ThoughtSpot does ("RejectReasonId" and "RejectReasonID" collide)."""
    owners: dict = {}
    for t in tables:
        for c in _physical_cols(t):
            owners.setdefault(c["name"].lower(), []).append((t, c["name"]))
    out: dict = {}
    for copies in owners.values():
        best = max(copies, key=lambda tc: part[tc[0]["id"]])[0]   # first wins a tie (stable)
        for t, name in copies:
            out[(t["id"], name)] = name if t is best else f"{_clean(t['id'])} {name}"
    return out


def _build_model_columns(tables: list, part: Counter, aggregated: dict | None = None) -> tuple:
    """One model column per (table, physical column); shared names disambiguated per
    column_display_map. Number columns are MEASUREs only when a widget aggregates them.

    Returns (model_columns, review_rows). A numeric physical column that defaulted to a SUM
    measure (no widget context) gets a NEEDS REVIEW row (flag, don't silently sum)."""
    display = column_display_map(tables, part)
    mcols: list = []
    review_rows: list = []
    for t in tables:
        for c in _physical_cols(t):
            ctype, agg, note = _col_role(c, aggregated, t["id"])
            props = {"column_type": ctype}
            if agg:
                props["aggregation"] = agg
            name = display[(t["id"], c["name"])]
            mcols.append({"name": name, "column_id": f"{_clean(t['id'])}::{c['name']}",
                          "properties": props})
            if note:
                review_rows.append({"name": name, "original": "", "ts_formula": "",
                                    "status": "NEEDS REVIEW", "note": note})
    return mcols, review_rows


_REF = re.compile(r"\[([^\[\]]+)\]")


def _own_table_refs(expr: str, table_id, display: dict) -> str:
    """A calc column's bare [Column] ref to a name SEVERAL tables share -> '[Table::Column]'.

    Model formulas resolve column refs against the model's tables (the column_id form), not
    against Model display names, so a shared name is pinned to this table explicitly."""
    shared = Counter(c.lower() for (_t, c) in display)

    def sub(m):
        col = m.group(1)
        if (table_id, col) in display and shared[col.lower()] > 1:
            return f"[{_clean(table_id)}::{col}]"
        return m.group(0)
    return _REF.sub(sub, expr)


def qualify_inventory_refs(inv: dict, part: Counter) -> dict:
    """Rewrite every widget / filter ``dim`` '[Table.Column]' whose column was renamed
    "Table Column" so it resolves to THAT table's model column, not another table's copy
    of the same name. Returns the inventory (mutated in place)."""
    display = column_display_map(inv.get("tables", []), part)
    by_key = {_ref_key(t, c): (t, c, d) for (t, c), d in display.items() if d != c}
    if not by_key:
        return inv

    def fix(dim):
        key = _dim_key(dim)
        hit = by_key.get(key) if key else None
        if not hit:
            return dim
        table_txt, col_txt = str(dim).strip().strip("[]").split(".", 1)
        m = re.search(r"^(.*?)(\s*\(([^)]*)\))\s*$", col_txt)
        level = m.group(2) if m and m.group(3).strip().lower() in _DATE_LEVELS else ""
        return f"[{table_txt}.{hit[2]}{level}]"

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "dim" and isinstance(v, str):
                    node[k] = fix(v)
                else:
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(inv.get("widgets"))
    walk(inv.get("dashboard"))
    return inv


def _calc_formula_name(name: str, physical: set) -> tuple:
    """De-collide a calc-column name against physical column names.

    A calc column sharing a physical column's name would, via add_formula_prefix, rewrite its
    own physical reference [Amount] into a self-reference [formula_Amount] and then
    resolve_name_collisions would drop the base column. Renaming the formula preserves both.
    Returns (formula_name, collision_note|"").
    """
    if name not in physical:
        return name, ""
    fname = f"{name} (Calc)"
    return fname, (f"calc column name collided with physical column '{name}'; renamed formula "
                   f"to '{fname}' to preserve the base column")


def _collect_calc_formulas(tables: list, physical: set, display: dict | None = None) -> tuple:
    """Walk calc columns -> (formulas, measure_status_rows), de-colliding names vs physical."""
    formulas, measure_rows = [], []
    for t in tables:
        for c in t.get("columns", []):
            if not (c.get("calculated") and c.get("expression")):
                continue
            expr, status, note = translate_jaql(c["expression"])
            if expr and display:
                expr = _own_table_refs(expr, t["id"], display)
            fname, coll = _calc_formula_name(c["name"], physical)
            if coll:
                note = (note + "; " + coll) if note else coll
            measure_rows.append({"name": fname, "original": c["expression"],
                                 "ts_formula": expr or "", "status": status, "note": note})
            if expr:
                formulas.append({"id": f"formula_{fname}", "name": fname, "expr": expr})
    return formulas, measure_rows


def _build_formulas(tables: list, columns: list, display: dict | None = None) -> tuple:
    """Calculated columns (isCustom + expression) -> model formulas[] via translate_jaql.

    Sibling refs [Name] -> [formula_Name] id-refs (add_formula_prefix); a wrapped
    aggregation of an already-aggregated sibling is collapsed (fix_double_aggregation).
    Returns (formulas, formula_columns, measure_status_rows)."""
    physical = {c["name"] for c in columns}
    formulas, measure_rows = _collect_calc_formulas(tables, physical, display)
    if not formulas:
        return [], [], measure_rows

    formula_names = {f["name"] for f in formulas}
    for f in formulas:
        f["expr"] = add_formula_prefix(f["expr"], formula_names, set())
    fexprs = {f["name"]: f["expr"] for f in formulas}
    for f in formulas:
        f["expr"] = fix_double_aggregation(f["expr"], fexprs)

    formula_columns = []
    for f in formulas:
        ctype = "MEASURE" if expr_is_aggregated(f["expr"]) else "ATTRIBUTE"
        formula_columns.append({"name": f["name"], "formula_id": f["id"],
                                "properties": {"column_type": ctype}})
    # Every MEASURE formula column declares an aggregation, resolved through the final
    # formulas (an inner [formula_X] included) — BL-509.
    declare_formula_aggregations(formula_columns, formulas)
    return formulas, formula_columns, measure_rows


def build_model_tml(inv: dict, model_name: str, join_type: str, part: Counter,
                    overrides: dict, warnings: list) -> tuple:
    """Return (model_tml_dict, measure_status_rows, rel_status_rows)."""
    tables = inv.get("tables", [])
    relations = inv.get("relations", [])
    table_ids = {t["id"] for t in tables}
    phys = {t["id"]: t.get("physical") or t["id"] for t in tables}
    aggregated = widget_aggregations(inv) if inv.get("widgets") else None

    name_idx = _col_name_index(tables)
    rank = _fact_rank(tables, relations, part)
    joins_by_src, rel_rows = _build_joins(relations, rank, table_ids, join_type, name_idx, phys)
    model_tables = []
    for t in tables:
        entry = {"name": _clean(phys[t["id"]])}
        if phys[t["id"]] != t["id"]:           # a role of a physical table -> its own alias
            entry["alias"] = _clean(t["id"])
        if t["id"] in joins_by_src:
            entry["joins"] = joins_by_src[t["id"]]
        model_tables.append(entry)

    columns, col_review_rows = _build_model_columns(tables, part, aggregated)
    formulas, formula_columns, measure_rows = _build_formulas(
        tables, columns, column_display_map(tables, part))
    # Resolve collisions between physical columns and calc-column formulas (formula wins),
    # THEN add the formula columns: resolve_name_collisions drops every column named like
    # a formula, so run over all of them it dropped each formula's own column too.
    columns, formulas, _rename = resolve_name_collisions(columns, formulas, [])
    columns = columns + formula_columns

    model = {
        "obj_id": f"{_slug(model_name)}-sisense",
        "model": {"name": model_name, "model_tables": model_tables, "columns": columns},
    }
    if formulas:
        model["model"]["formulas"] = formulas
    # Enable Spotter (NL search): a TML-imported model defaults it off, so the ai/answer
    # APIs return "No answer found" until set true. Default on; override spotter_enabled.
    props = {"spotter_config": {"is_spotter_enabled": overrides.get("spotter_enabled", True)}}
    props.update(overrides.get("model_properties") or {})
    model["model"]["properties"] = props
    return model, measure_rows + col_review_rows, rel_rows


def assemble(inv: dict, overrides: dict, connection: str, db: str, schema: str,
             join_type: str = "LEFT_OUTER", lower_db_table: bool = False,
             model_name: str | None = None, db_column_case: str = "as-is") -> tuple:
    """Parsed inventory -> (files, mapping). Pure (no I/O): emits a Table TML per source
    table + one Model TML, and returns files = [(filename, tml_dict), ...] plus the
    mapping.json status dict. The connection block carries name only (never fqn)."""
    overrides = overrides or {}
    warnings = list(inv.get("warnings", []))
    m_name = (model_name or overrides.get("model_name") or inv.get("source")
              or "Converted Model")

    conn = overrides.get("connection") or {}
    conn_name = conn.get("name") or connection
    dbn, sch = conn.get("db") or db, conn.get("schema") or schema

    tables = inv.get("tables", [])
    relations = inv.get("relations", [])
    part = _connectivity(relations)

    aggregated = widget_aggregations(inv) if inv.get("widgets") else None
    by_phys: dict = {}
    for t in tables:
        by_phys.setdefault(t.get("physical") or t["id"], []).append(t)
    files: list = []
    table_rows: list = []
    import_queries: list = []
    for physical, roles in by_phys.items():
        tml, _dropped = build_table_tml(roles[0], conn_name, dbn, sch, warnings, lower_db_table,
                                        aggregated, roles, db_column_case)
        name = _clean(physical)
        files.append((f"{_slug(name)}.table.tml", tml))
        role_note = ("; roles in the cube: " + ", ".join(r["id"] for r in roles)
                     if len(roles) > 1 or roles[0]["id"] != physical else "")
        iq = next((r["import_query"] for r in roles if r.get("import_query")), None)
        if iq:
            import_queries.append({"table": name, "reason": iq["reason"], "sql": iq["sql"]})
            table_rows.append({"name": name, "status": "NEEDS REVIEW", "note": (
                f"Sisense builds this table with SQL ({iq['reason']}); no warehouse table "
                f"holds it. Create a view '{tml['table']['db_table']}' from "
                f"import_queries/{_slug(name)}.sql (written for the Sisense source, "
                f"translate to the warehouse dialect){role_note}")})
            continue
        table_rows.append({"name": name, "status": "Migrated",
                           "note": f"db_table '{tml['table']['db_table']}'{role_note}; verify"})

    model_tml, measure_rows, rel_rows = build_model_tml(
        inv, m_name, join_type, part, overrides, warnings)
    files.append((f"{_slug(m_name)}.model.tml", model_tml))

    mapping = {"model_name": m_name, "tables": table_rows, "relationships": rel_rows,
               "measures": measure_rows, "import_queries": import_queries,
               "warnings": warnings}
    return files, mapping
