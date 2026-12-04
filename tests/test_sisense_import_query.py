"""Import queries and warehouse column case (1.3.0).

Sisense tables imported through a query carry the SQL in ``configOptions.importQuery``.
A plain single-table select reads that table (renamed copies included); anything else needs
a warehouse view and is flagged with its SQL. Snowflake stores unquoted column names upper.
"""
from ts_cli.sisense.build_model import assemble
from ts_cli.sisense.import_query import read_import_query
from ts_cli.sisense.parsing import parse_inventory


def test_star_select_reads_the_named_table():
    r = read_import_query("SELECT * FROM `dwh`.`Company_D`")
    assert r == {"kind": "table", "table": "Company_D", "schema": "dwh", "columns": None}


def test_column_list_with_alias_and_trailing_semicolon():
    r = read_import_query("select c.Id, c.Name as CompanyName -- note\n from Company_D c ;")
    assert r["kind"] == "table" and r["table"] == "Company_D" and r["schema"] is None
    assert r["columns"] == {"CompanyName": "Name"}


def test_joins_filters_and_functions_need_a_view():
    for sql, reason in [
        ("SELECT a.x FROM A a LEFT JOIN B b ON a.id=b.id", "uses JOIN"),
        ("Select CompanyID from Company where ParentCompanyID = 0;", "uses WHERE"),
        ("SELECT COUNT(*) AS n FROM T", "uses functions or expressions"),
        ("WITH RECURSIVE n AS (SELECT 1) SELECT * FROM n", "uses WITH"),
        ("SELECT DISTINCT d FROM T UNION SELECT e FROM U", "uses UNION"),
    ]:
        r = read_import_query(sql)
        assert r["kind"] == "query", sql
        assert r["sql"] == sql


def test_no_query_is_none():
    assert read_import_query(None) is None and read_import_query("  ") is None


def _bundle():
    def col(oid, name, typ=18):
        return {"oid": oid, "id": name, "name": name, "type": typ}
    star = {"importQuery": "SELECT * FROM `dwh`.`Company_D`"}
    return {
        "dashboard": {"title": "Jobs", "filters": []}, "widgets": [],
        "datamodel": {"title": "Jobs", "relations": [
            {"columns": [{"table": "t_f", "column": "f_co"}, {"table": "t_co", "column": "co_id"}]},
            {"columns": [{"table": "t_f", "column": "f_jc"}, {"table": "t_jc", "column": "jc_id"}]},
            {"columns": [{"table": "t_f", "column": "f_jp"}, {"table": "t_jp", "column": "jp_id"}]},
        ], "datasets": [{"oid": "ds", "schema": {"tables": [
            {"oid": "t_f", "id": "Fact_F", "name": "Fact_F", "type": "base", "columns": [
                col("f_co", "CompanyId", 8), col("f_jc", "JobCompanyId", 8),
                col("f_jp", "JobPostingId", 8)]},
            {"oid": "t_co", "id": "tq_a", "name": "Company_D", "type": "base",
             "configOptions": star, "columns": [col("co_id", "CompanyId", 8), col("co_n", "Name")]},
            # a renamed copy of Company_D: same SQL, different cube name
            {"oid": "t_jc", "id": "tq_b", "name": "JobCompany_D", "type": "base",
             "configOptions": star, "columns": [col("jc_id", "CompanyId", 8), col("jc_n", "Name")]},
            {"oid": "t_jp", "id": "tq_c", "name": "JobPosting_D", "type": "base",
             "configOptions": {"importQuery": "SELECT j.JobPostingId, f.City FROM JobPosting_D j "
                                              "LEFT JOIN Facility_D f ON f.FacilityId=j.FacilityId"},
             "columns": [col("jp_id", "JobPostingId", 8), col("jp_c", "City")]},
        ]}}]},
    }


def test_renamed_copy_points_at_its_source_table():
    inv = parse_inventory(_bundle())
    phys = {t["id"]: t["physical"] for t in inv["tables"]}
    assert phys["Company_D"] == "Company_D" and phys["JobCompany_D"] == "Company_D"
    files, mapping = assemble(inv, {}, "conn", "DB", "S")
    tables = [t for f, t in files if f.endswith(".table.tml")]
    assert sorted(t["table"]["db_table"] for t in tables) == ["Company_D", "Fact_F",
                                                              "JobPosting_D"]
    model = next(t for f, t in files if f.endswith(".model.tml"))["model"]
    jc = next(m for m in model["model_tables"] if m.get("alias") == "JobCompany_D")
    assert jc["name"] == "Company_D"


def test_query_table_is_flagged_with_its_sql():
    files, mapping = assemble(parse_inventory(_bundle()), {}, "conn", "DB", "S")
    row = next(r for r in mapping["tables"] if r["name"] == "JobPosting_D")
    assert row["status"] == "NEEDS REVIEW" and "uses JOIN" in row["note"]
    assert mapping["import_queries"][0]["table"] == "JobPosting_D"
    assert "LEFT JOIN Facility_D" in mapping["import_queries"][0]["sql"]


def test_db_column_case_upper_keeps_names_and_table_case():
    files, _ = assemble(parse_inventory(_bundle()), {}, "conn", "DB", "S",
                        db_column_case="upper")
    co = next(t for f, t in files if f == "company_d.table.tml" or
              (f.endswith(".table.tml") and t["table"]["db_table"] == "Company_D"))["table"]
    assert co["db_table"] == "Company_D"
    assert {c["name"]: c["db_column_name"] for c in co["columns"]} == {
        "CompanyId": "COMPANYID", "Name": "NAME"}


def test_renamed_column_keeps_source_db_name():
    b = _bundle()
    co = b["datamodel"]["datasets"][0]["schema"]["tables"][1]
    co["configOptions"] = {"importQuery": "select CompanyId, Name as CompanyName from Company_D"}
    co["columns"][1].update(id="CompanyName", name="CompanyName")
    files, _ = assemble(parse_inventory(b), {}, "conn", "DB", "S", db_column_case="upper")
    t = next(t for f, t in files if f.endswith(".table.tml")
             and t["table"]["db_table"] == "Company_D")["table"]
    assert {c["name"]: c["db_column_name"] for c in t["columns"]}["CompanyName"] == "NAME"
