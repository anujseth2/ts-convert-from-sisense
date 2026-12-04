"""ts sisense — Sisense (offline bundle) -> ThoughtSpot conversion commands.

I/O + typer live here; the conversion logic is pure functions in ts_cli/sisense/*.
Conventions (.claude/rules/ts-cli.md): structured JSON to stdout, diagnostics to stderr,
connection by display name (never GUID). Consumes the offline bundle JSON
``{dashboard, widgets, datamodel}`` — no live Sisense/ThoughtSpot connection required.

Both paths are complete. build-liveboard emits Answer + tabbed-Liveboard TML via the shared
emitter's ``build_answer`` using the Sisense-resolved ts_chart per widget (see
``ts_cli.sisense.answers.build_liveboard_result``), then injects the dashboard filter bar as
Liveboard filter chips.
"""
from __future__ import annotations

import json
from pathlib import Path

import typer

app = typer.Typer(help="Sisense (offline bundle) -> ThoughtSpot conversion commands.")


def _load_bundle(input_file: str) -> dict:
    from ts_cli.io_helpers import load_json_file
    try:
        return load_json_file(input_file, "bundle")
    except (FileNotFoundError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise SystemExit(1)


@app.command("parse")
def parse_cmd(
    input_file: str = typer.Option(..., "--input", "-i",
                                   help="Path to the offline Sisense bundle JSON "
                                        "({dashboard, widgets, datamodel})"),
    output_file: str = typer.Option(None, "--output", "-o",
                                    help="Optional path to also write the inventory JSON"),
) -> None:
    """Parse an offline Sisense bundle into a structured inventory.

    Emits tables/columns/relations (from the datamodel) plus a best-effort parse of
    widgets and dashboard filters — the inventory ``build-model`` consumes. The full
    inventory JSON goes to stdout; anything the parser could not confidently read is
    listed under ``warnings`` (echoed to stderr) rather than guessed.
    """
    from ts_cli.sisense.parsing import parse_inventory

    bundle = _load_bundle(input_file)
    inv = parse_inventory(bundle)

    if output_file:
        Path(output_file).write_text(json.dumps(inv, indent=2), encoding="utf-8")

    typer.echo(json.dumps(inv))
    for w in inv.get("warnings", []):
        typer.echo(f"warning: {w}", err=True)


@app.command("build-model")
def build_model_cmd(
    input_file: str = typer.Option(..., "--input", "-i",
                                   help="Path to the offline Sisense bundle JSON"),
    connection: str = typer.Option(..., "--connection", "-c",
                                   help="ThoughtSpot connection display name the tables bind to"),
    database: str = typer.Option(..., "--database", help="Warehouse database"),
    schema: str = typer.Option(..., "--schema", help="Warehouse schema"),
    out: str = typer.Option(..., "--out", "-o",
                            help="Output dir for .tml + mapping.json"),
    model_name: str = typer.Option(None, "--model-name", help="Name for the generated Model"),
    join_type: str = typer.Option("LEFT_OUTER", "--join-type",
                                  help="Join type for relations (LEFT_OUTER keeps fact rows)"),
    lower_db_table: bool = typer.Option(False, "--lower-db-table",
                                        help="Lowercase db_table (Databricks folds unquoted names)"),
    db_column_case: str = typer.Option("as-is", "--db-column-case",
                                       help="as-is | upper | lower: case of db_column_name, to "
                                            "match the warehouse (Snowflake usually upper)"),
    overrides: str = typer.Option(None, "--overrides",
                                  help="overrides.json (connection / model_name / spotter_enabled)"),
) -> None:
    """Build Table + Model TML (and mapping.json) from an offline Sisense bundle.

    Parses the datamodel, emits a Table TML per source table + one Model TML with joins
    (most-connected table = fact, cardinality read from the relation), dedups duplicate
    column names to the fact table, translates any calculated-column formulas, and
    enables Spotter. Serialized via the shared dump_tml_yaml; the connection block
    carries name only (never fqn).
    """
    from ts_cli.tml_common import dump_tml_yaml
    from ts_cli.sisense.parsing import parse_inventory
    from ts_cli.sisense.build_model import assemble

    bundle = _load_bundle(input_file)
    inv = parse_inventory(bundle)
    ov = json.loads(Path(overrides).read_text(encoding="utf-8")) if overrides else {}
    if db_column_case not in ("as-is", "upper", "lower"):
        typer.echo("--db-column-case must be as-is, upper or lower", err=True)
        raise SystemExit(2)
    files, mapping = assemble(inv, ov, connection, database, schema, join_type,
                              lower_db_table, model_name, db_column_case)

    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for fname, tml in files:
        (out_dir / fname).write_text(dump_tml_yaml(tml), encoding="utf-8")
    if mapping["import_queries"]:
        from ts_cli.sisense.tables import _slug
        qdir = out_dir / "import_queries"
        qdir.mkdir(exist_ok=True)
        for q in mapping["import_queries"]:
            (qdir / f"{_slug(q['table'])}.sql").write_text(
                f"-- Sisense import query for {q['table']} ({q['reason']}).\n"
                f"-- Create a warehouse view with this result, translated to its dialect.\n"
                f"{q['sql']}\n", encoding="utf-8")
    (out_dir / "mapping.json").write_text(json.dumps(mapping, indent=2), encoding="utf-8")

    mr = mapping["measures"]

    def _n(rows, s):
        return sum(1 for r in rows if r.get("status") == s)
    typer.echo(json.dumps({
        "tables": _n(mapping["tables"], "Migrated"),
        "tables_need_view": _n(mapping["tables"], "NEEDS REVIEW"), "model": 1, "measures": len(mr),
        "migrated": _n(mr, "Migrated"), "approximated": _n(mr, "Approximated"),
        "needs_review": _n(mr, "NEEDS REVIEW")}))
    for w in mapping.get("warnings", []):
        typer.echo(f"warning: {w}", err=True)


def _model_names(inv, ov, connection, database, schema, join_type, lower_db_table, model_name):
    """Build the model in-memory to derive the (column_names, measure_names) the report spec
    resolves widget fields against. Mirrors powerbi.build_liveboard's _model_names helper."""
    from ts_cli.sisense.build_model import assemble
    files, _ = assemble(inv, ov, connection or "conn", database, schema, join_type,
                        lower_db_table, model_name)
    model = next(tml for fn, tml in files if fn.endswith(".model.tml"))["model"]
    cols = model["columns"]
    return ([c["name"] for c in cols],
            {c["name"] for c in cols
             if (c.get("properties") or {}).get("column_type") == "MEASURE"})


@app.command("build-liveboard")
def build_liveboard_cmd(
    input_file: str = typer.Option(..., "--input", "-i",
                                   help="Path to the offline Sisense bundle JSON"),
    model_name: str = typer.Option(..., "--model-name",
                                   help="Model name the answers bind to (must match `build-model`)"),
    out: str = typer.Option(None, "--out", "-o",
                            help="Output dir for the emitted .tml (required once the emitter lands)"),
    model_fqn: str = typer.Option(None, "--model-fqn", help="Model GUID to bind to (optional; more robust)"),
    report_name: str = typer.Option(None, "--report-name", help="Liveboard name (default: dashboard title)"),
    connection: str = typer.Option("", "--connection", "-c",
                                   help="Connection name (for the in-memory model build)"),
    database: str = typer.Option("db", "--database"),
    schema: str = typer.Option("schema", "--schema"),
    join_type: str = typer.Option("LEFT_OUTER", "--join-type"),
    lower_db_table: bool = typer.Option(False, "--lower-db-table"),
    overrides: str = typer.Option(None, "--overrides",
                                  help="overrides.json (report_name / extra_visuals)"),
) -> None:
    """Emit Answer + tabbed-Liveboard TML from a Sisense dashboard's widgets, then inject the
    Sisense dashboard filter bar as cross-viz Liveboard filter chips.

    Each widget's Answer is emitted via the shared emitter's ``build_answer`` using the
    Sisense-resolved ``ts_chart`` (COLUMN/PIE/KPI/…) directly, so the widget-type mapping and
    the Approximated/NEEDS-REVIEW signal are honoured (main's build_from_spec would otherwise
    re-infer the chart from a mark and report everything as Migrated).
    """
    from ts_cli.sisense.parsing import parse_inventory
    from ts_cli.sisense.answers import build_liveboard_result, extract_liveboard_filters
    from ts_cli.sisense.tables import _slug
    from ts_cli.tml_common import dump_tml_yaml

    from ts_cli.sisense.build_model import _connectivity, qualify_inventory_refs

    bundle = _load_bundle(input_file)
    inv = parse_inventory(bundle)
    # A column name several tables share is "Table Name" on the model for all but one
    # table; point each widget/filter ref at its own table's column before resolving.
    qualify_inventory_refs(inv, _connectivity(inv.get("relations", [])))
    ov = json.loads(Path(overrides).read_text(encoding="utf-8")) if overrides else {}
    if report_name:
        ov["report_name"] = report_name

    column_names, measure_names = _model_names(inv, ov, connection, database, schema,
                                               join_type, lower_db_table, model_name)
    result = build_liveboard_result(inv, model_name, model_fqn, column_names, measure_names, ov)
    chips = extract_liveboard_filters(inv, column_names, measure_names)

    for w in inv.get("warnings", []):
        typer.echo(f"warning: {w}", err=True)

    lb_tml = result.get("liveboard")
    if lb_tml and chips:  # inject the Sisense dashboard filter bar as cross-viz chips
        lb_tml["liveboard"]["filters"] = chips

    if not out:
        typer.echo("Provide --out to write the emitted TML.", err=True)
        raise SystemExit(1)
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for a in result.get("answers", []):
        (out_dir / f"{_slug(a['answer']['name'])}.answer.tml").write_text(
            dump_tml_yaml(a), encoding="utf-8")
    if lb_tml:
        (out_dir / f"{_slug(result['report_name'])}.liveboard.tml").write_text(
            dump_tml_yaml(lb_tml), encoding="utf-8")

    vr = result["visual_rows"]

    def _c(rows, s):
        return sum(1 for r in rows if r.get("status") == s)
    typer.echo(json.dumps({
        "report_name": result["report_name"], "answers": len(result["answers"]),
        "visuals_migrated": _c(vr, "Migrated"), "approximated": _c(vr, "Approximated"),
        "needs_review": _c(vr, "NEEDS REVIEW"), "filter_chips": len(chips),
        "liveboard": bool(lb_tml)}))


@app.command("compare")
def compare_cmd(
    checks: str = typer.Option(..., "--checks", help="checks.json (see references/validate-against-sisense.md)"),
    profile: str = typer.Option(None, "--profile", help="ThoughtSpot profile"),
    out: str = typer.Option(None, "--out", "-o", help="Write the full report JSON here"),
) -> None:
    """Run each check in Sisense (JAQL) and ThoughtSpot (search data) and diff the numbers.

    Sisense connection: env SISENSE_URL (e.g. https://acme.sisense.com) and SISENSE_TOKEN
    (an API token for a user who sees the data). ThoughtSpot: the --profile (TS_ORG selects
    a non-default org). Exits 1 when any check differs."""
    import os

    import requests

    from ts_cli.client import ThoughtSpotClient, resolve_profile
    from ts_cli.sisense.compare import compare_rows, sisense_rows

    base, token = os.environ.get("SISENSE_URL", "").rstrip("/"), os.environ.get("SISENSE_TOKEN")
    if not base or not token:
        typer.echo("Set SISENSE_URL and SISENSE_TOKEN.", err=True)
        raise SystemExit(2)
    spec = json.loads(Path(checks).read_text(encoding="utf-8"))
    client = ThoughtSpotClient(resolve_profile(profile))
    report, all_ok = [], True
    for chk in spec:
        s, t = chk["sisense"], chk["thoughtspot"]
        ds = s["datasource"]
        resp = requests.post(f"{base}/api/datasources/{requests.utils.quote(ds)}/jaql",
                             headers={"Authorization": f"Bearer {token}"}, timeout=300,
                             json={"datasource": ds, "metadata": s["metadata"],
                                   "count": s.get("count", 100000)})
        resp.raise_for_status()
        srows = sisense_rows(resp.json())
        tr = client.post("/api/rest/2.0/searchdata", json={
            "query_string": t["query"], "logical_table_identifier": t["source"],
            "record_size": t.get("record_size", 100000), "data_format": "COMPACT"}).json()
        trows = (tr.get("contents") or [{}])[0].get("data_rows") or []
        res = compare_rows(srows, trows, int(chk.get("dimensions", 0)),
                           float(chk.get("tolerance", 0)), bool(chk.get("relative", False)))
        res.update({"name": chk.get("name", "?"), "sisense_rows": len(srows),
                    "thoughtspot_rows": len(trows)})
        report.append(res)
        all_ok = all_ok and res["ok"]
        typer.echo(f"{'OK  ' if res['ok'] else 'DIFF'} {res['name']}: {res['matched']} rows "
                   f"matched, {len(res['mismatched'])} values differ, "
                   f"{len(res['only_sisense'])} only in Sisense, "
                   f"{len(res['only_thoughtspot'])} only in ThoughtSpot")
    if out:
        Path(out).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    raise SystemExit(0 if all_ok else 1)


_AUTH_TYPES = ("SERVICE_ACCOUNT", "KEY_PAIR", "OAUTH_WITH_SERVICE_PRINCIPAL",
               "PERSONAL_ACCESS_TOKEN", "IAM", "OAUTH_CLIENT_CREDENTIALS")


@app.command("fit-warehouse")
def fit_warehouse_cmd(
    tml_dir: str = typer.Option(..., "--dir", help="build-model output dir (Table TML)"),
    profile: str = typer.Option(None, "--profile", help="ThoughtSpot profile"),
    auth_type: str = typer.Option("auto", "--auth-type",
                                  help="The connection's authentication type (SERVICE_ACCOUNT, "
                                       "KEY_PAIR, ...); auto tries each until one answers"),
) -> None:
    """Fit Table TML to the warehouse: real column names and types from the connection.

    Asks the ThoughtSpot connection for the columns of every table (its stored credentials;
    nothing is created) and rewrites each Table TML: columns take the warehouse's name and
    data type, a measure on a non-numeric column becomes an attribute, and a table name that
    differs only in case takes the warehouse's spelling. Tables and columns the warehouse
    lacks are reported in warehouse_fit.json, never dropped. Run after build-model, before
    lint and import. TS_ORG selects a non-default org."""
    import yaml

    from ts_cli.client import ThoughtSpotClient, resolve_profile
    from ts_cli.sisense.fit_warehouse import (fit_table, match_table_case, warehouse_columns,
                                              warehouse_tables)
    from ts_cli.tml_common import dump_tml_yaml

    d = Path(tml_dir)
    files = sorted(d.glob("*.table.tml"))
    docs = {f: yaml.safe_load(f.read_text(encoding="utf-8")) for f in files}
    client = ThoughtSpotClient(resolve_profile(profile))
    groups: dict = {}
    for f, doc in docs.items():
        t = doc["table"]
        groups.setdefault(t["connection"]["name"], []).append(f)

    def search(conn, objs, typ, auth):
        body = {"connections": [{"identifier": conn, "data_warehouse_objects": objs}],
                "data_warehouse_object_type": typ}
        if auth:
            body["authentication_type"] = auth
        return client.post("/api/rest/2.0/connection/search", json=body).json()

    report = []
    for conn, fl in groups.items():
        objs = [{"database": docs[f]["table"]["db"], "schema": docs[f]["table"]["schema"],
                 "table": docs[f]["table"]["db_table"]} for f in fl]
        auth = None if auth_type == "auto" else auth_type
        if auth is None:                     # find the type the connection answers to
            for a in _AUTH_TYPES:
                probe = search(conn, [{"database": objs[0]["database"]}], "SCHEMA", a)
                if probe and probe[0].get("data_warehouse_objects"):
                    auth = a
                    break
            if auth is None:
                typer.echo(f"connection '{conn}': no authentication type answered; pass "
                           "--auth-type", err=True)
                raise SystemExit(2)
        cols = warehouse_columns(search(conn, objs, "COLUMN", auth))
        missing = [f for f in fl if (docs[f]["table"]["db"], docs[f]["table"]["schema"],
                                     docs[f]["table"]["db_table"]) not in cols]
        if missing:                          # a table spelled in another case?
            schemas = sorted({(docs[f]["table"]["db"], docs[f]["table"]["schema"])
                              for f in missing})
            names = warehouse_tables(search(
                conn, [{"database": a, "schema": b} for a, b in schemas], "TABLE", auth))
            fixed = []
            for f in missing:
                t = docs[f]["table"]
                real = match_table_case(t["db_table"], names.get((t["db"], t["schema"]), []))
                if real:
                    t["db_table"] = real
                    fixed.append({"database": t["db"], "schema": t["schema"], "table": real})
            if fixed:
                cols.update(warehouse_columns(search(conn, fixed, "COLUMN", auth)))
        for f in fl:
            t = docs[f]["table"]
            rep = fit_table(docs[f], cols.get((t["db"], t["schema"], t["db_table"])))
            report.append(rep)
            f.write_text(dump_tml_yaml(docs[f]), encoding="utf-8")
            if not rep["found"]:
                typer.echo(f"NOT IN WAREHOUSE {t['db']}.{t['schema']}.{t['db_table']}")
            elif rep["missing"]:
                typer.echo(f"MISSING COLUMNS  {t['db_table']}: {', '.join(rep['missing'])}")
    (d / "warehouse_fit.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    typer.echo(json.dumps({
        "tables": len(report), "not_in_warehouse": sum(1 for r in report if not r["found"]),
        "columns_renamed": sum(len(r["renamed"]) for r in report),
        "columns_retyped": sum(len(r["retyped"]) for r in report),
        "measures_to_attribute": sum(len(r["to_attribute"]) for r in report),
        "columns_missing": sum(len(r["missing"]) for r in report)}))
