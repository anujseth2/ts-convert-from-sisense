"""Table identity, table roles, shared column names and number-column roles (1.1.1).

Covers the four defects found converting a real Sisense cube:
1. tables imported through a query have a generated ``tq_...`` id; the real table is the name;
2. one physical table playing several roles must become aliased model tables, not one table;
3. a column name several tables share must keep every copy, each widget reading its own;
4. a number column is summed only when a widget aggregates it (rates stay per row).
"""
from collections import Counter

from ts_cli.sisense.answers import _model_col
from ts_cli.sisense.build_model import (_connectivity, assemble, column_display_map,
                                        qualify_inventory_refs)
from ts_cli.sisense.parsing import parse_inventory
from ts_cli.sisense.tables import widget_aggregations
from ts_cli.tml_lint import lint_tml


def _bundle(widgets=()):
    def col(oid, name, typ=18):
        return {"oid": oid, "id": name, "name": name, "type": typ}
    return {
        "dashboard": {"title": "Pipeline", "filters": []},
        "widgets": list(widgets),
        "datamodel": {"title": "Pipeline", "relations": [
            {"columns": [{"table": "t_f", "column": "f_co"}, {"table": "t_co", "column": "co_id"}]},
            {"columns": [{"table": "t_f", "column": "f_own"}, {"table": "t_own", "column": "own_id"}]},
            {"columns": [{"table": "t_f", "column": "f_mgr"}, {"table": "t_mgr", "column": "mgr_id"}]},
        ], "datasets": [{"oid": "ds", "schema": {"tables": [
            {"oid": "t_f", "id": "Fact_F", "name": "Fact_F", "type": "base", "columns": [
                col("f_co", "CompanyId", 8), col("f_own", "OwnerId", 8), col("f_mgr", "ManagerId", 8),
                col("f_pay", "PayRate", 5), col("f_amt", "Amount", 5), col("f_name", "Name")]},
            # imported through a query: generated id, real table in the name
            {"oid": "t_co", "id": "tq_h7R9cuNeB", "name": "Company_D", "type": "base", "columns": [
                col("co_id", "CompanyId", 8), col("co_name", "Name")]},
            # one physical table, two roles
            {"oid": "t_own", "id": "Recruiter_D", "name": "JobOwner", "type": "base", "columns": [
                col("own_id", "RecruiterId", 8), col("own_name", "Name")]},
            {"oid": "t_mgr", "id": "Recruiter_D", "name": "RecruitingManager", "type": "base",
             "columns": [col("mgr_id", "RecruiterId", 8), col("mgr_name", "Name")]},
        ]}}]},
    }


def _measure_widget(expr, ctx):
    return {"oid": "w1", "title": "Pay", "type": "indicator", "metadata": {"panels": [
        {"name": "value", "items": [{"jaql": {"type": "measure", "formula": expr,
                                              "context": ctx, "title": "Pay"}}]}]}}


def _assemble(bundle):
    inv = parse_inventory(bundle)
    files, mapping = assemble(inv, {}, "Conn", "DB", "SCH", "LEFT_OUTER", False, "Pipeline")
    model = next(t for f, t in files if f.endswith(".model.tml"))["model"]
    tables = {t["table"]["name"]: t["table"] for f, t in files if f.endswith(".table.tml")}
    return inv, model, tables, mapping


# 1. tq_ ids -------------------------------------------------------------------------------
def test_tq_table_uses_its_name_as_the_physical_table():
    inv = parse_inventory(_bundle())
    co = next(t for t in inv["tables"] if t["id"] == "Company_D")
    assert co["physical"] == "Company_D"
    _, model, tables, _ = _assemble(_bundle())
    assert "Company_D" in tables and tables["Company_D"]["db_table"] == "Company_D"
    assert not any(n.startswith("tq_") for n in tables)
    assert {"name": "Company_D"}.items() <= next(
        t for t in model["model_tables"] if t["name"] == "Company_D").items()


# 2. roles of one physical table -----------------------------------------------------------
def test_roles_of_one_table_become_aliases_with_physical_on_clauses():
    _, model, tables, mapping = _assemble(_bundle())
    assert list(tables).count("Recruiter_D") == 1                 # one Table TML
    roles = {t.get("alias"): t["name"] for t in model["model_tables"] if t["name"] == "Recruiter_D"}
    assert roles == {"JobOwner": "Recruiter_D", "RecruitingManager": "Recruiter_D"}
    joins = {j["with"]: j["on"] for t in model["model_tables"] for j in t.get("joins", [])}
    assert joins["JobOwner"] == "[Fact_F::OwnerId] = [Recruiter_D::RecruiterId]"
    assert joins["RecruitingManager"] == "[Fact_F::ManagerId] = [Recruiter_D::RecruiterId]"
    assert lint_tml({"model": model}) == []                       # no I14 / I17 / I19
    note = next(r["note"] for r in mapping["tables"] if r["name"] == "Recruiter_D")
    assert "JobOwner" in note and "RecruitingManager" in note


# 3. shared column names -------------------------------------------------------------------
def test_shared_column_name_keeps_every_table_copy():
    _, model, _, _ = _assemble(_bundle())
    names = {c["name"]: c["column_id"] for c in model["columns"]}
    assert names["Name"] == "Fact_F::Name"                        # most-connected keeps plain
    assert names["Company_D Name"] == "Company_D::Name"
    assert names["JobOwner Name"] == "JobOwner::Name"
    assert names["RecruitingManager Name"] == "RecruitingManager::Name"


def test_widget_refs_are_pointed_at_their_own_table():
    inv = parse_inventory(_bundle())
    inv["widgets"] = [{"fields": [{"dim": "[Company_D.Name]"}, {"dim": "[Fact_F.Name]"},
                                  {"dim": "[JobOwner.Name (Calendar)]"}]}]
    inv["dashboard"] = {"filters": [{"dim": "[RecruitingManager.Name]"}]}
    qualify_inventory_refs(inv, _connectivity(inv["relations"]))
    dims = [f["dim"] for f in inv["widgets"][0]["fields"]]
    assert dims == ["[Company_D.Company_D Name]", "[Fact_F.Name]",
                    "[JobOwner.JobOwner Name (Calendar)]"]
    assert inv["dashboard"]["filters"][0]["dim"] == "[RecruitingManager.RecruitingManager Name]"
    assert _model_col("[Company_D.Company_D Name]") == "Company_D Name"
    assert _model_col("[JobOwner.JobOwner Name (Calendar)]") == "JobOwner Name"


def test_calc_column_reads_its_own_tables_copy():
    tables = [
        {"id": "A", "columns": [{"id": "Name", "name": "Name", "data_type": "string"},
                                {"id": "K", "name": "K", "data_type": "int64"}]},
        {"id": "B", "columns": [{"id": "Name", "name": "Name", "data_type": "string"},
                                {"id": "Label", "name": "Label", "data_type": "string",
                                 "calculated": True, "expression": "[Name]"}]},
    ]
    inv = {"source": "X", "tables": tables, "relations": [
        {"endpoints": [{"table": "A", "column": "K"}, {"table": "B", "column": "Name"}]}]}
    display = column_display_map(tables, Counter({"A": 2, "B": 1}))
    assert display[("B", "Name")] == "B Name"
    files, _ = assemble(inv, {}, "C", "D", "S")
    model = next(t for f, t in files if f.endswith(".model.tml"))["model"]
    label = next(f for f in model["formulas"] if f["name"] == "Label")
    assert label["expr"] == "[B::Name]"                    # pinned to its own table


# 4. number columns ------------------------------------------------------------------------
def test_unaggregated_rate_stays_a_per_row_attribute():
    w = _measure_widget("sum([a])", {"[a]": {"table": "Fact_F", "column": "Amount",
                                             "dim": "[Fact_F.Amount]"}})
    _, model, tables, mapping = _assemble(_bundle([w]))
    cols = {c["name"]: c["properties"] for c in model["columns"]}
    assert cols["PayRate"] == {"column_type": "ATTRIBUTE"}
    assert cols["Amount"] == {"column_type": "MEASURE", "aggregation": "SUM"}
    tcols = {c["name"]: c["properties"] for c in tables["Fact_F"]["columns"]}
    assert tcols["PayRate"] == {"column_type": "ATTRIBUTE"}
    assert not [r for r in mapping["measures"] if r["status"] == "NEEDS REVIEW"]


def test_widget_aggregation_sets_the_measure_aggregation():
    inv = parse_inventory(_bundle([
        _measure_widget("avg([p])", {"[p]": {"table": "Fact_F", "column": "PayRate",
                                             "dim": "[Fact_F.PayRate]"}}),
        _measure_widget("count([c])", {"[c]": {"table": "Fact_F", "column": "CompanyId",
                                               "dim": "[Fact_F.CompanyId]"}})]))
    agg = widget_aggregations(inv)
    assert agg[("fact_f", "payrate")] == "AVERAGE"
    assert ("fact_f", "companyid") not in agg                      # a count is the widget's own


def test_column_names_differing_only_in_case_are_disambiguated():
    tables = [{"id": "F", "columns": [{"id": "RejectReasonId", "name": "RejectReasonId",
                                       "data_type": "int64"}]},
              {"id": "D", "columns": [{"id": "RejectReasonID", "name": "RejectReasonID",
                                       "data_type": "int64"}]}]
    display = column_display_map(tables, Counter({"F": 2, "D": 1}))
    assert display == {("F", "RejectReasonId"): "RejectReasonId",
                       ("D", "RejectReasonID"): "D RejectReasonID"}
