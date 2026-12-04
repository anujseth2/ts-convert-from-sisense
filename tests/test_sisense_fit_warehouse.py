"""Fitting Table TML to the warehouse's real column names and types (1.3.0)."""
from ts_cli.sisense.fit_warehouse import (fit_table, match_table_case, warehouse_columns,
                                          warehouse_tables)


def _tml():
    return {"table": {"name": "Company_D", "db_table": "Company_D", "columns": [
        {"name": "CompanyId", "db_column_name": "CompanyId",
         "properties": {"column_type": "ATTRIBUTE"},
         "db_column_properties": {"data_type": "INT64"}},
        {"name": "IsDeleted", "db_column_name": "IsDeleted",
         "properties": {"column_type": "ATTRIBUTE"},
         "db_column_properties": {"data_type": "BOOL"}},
        {"name": "Score", "db_column_name": "Score",
         "properties": {"column_type": "MEASURE", "aggregation": "SUM"},
         "db_column_properties": {"data_type": "DOUBLE"}},
        {"name": "Notes", "db_column_name": "Notes",
         "properties": {"column_type": "ATTRIBUTE"},
         "db_column_properties": {"data_type": "VARCHAR"}},
    ]}}


WH = [{"name": "COMPANYID", "data_type": "INT64"}, {"name": "ISDELETED", "data_type": "VARCHAR"},
      {"name": "SCORE", "data_type": "VARCHAR"}]


def test_columns_take_warehouse_name_and_type():
    tml = _tml()
    rep = fit_table(tml, WH)
    cols = {c["name"]: c for c in tml["table"]["columns"]}
    assert cols["CompanyId"]["db_column_name"] == "COMPANYID"
    assert cols["IsDeleted"]["db_column_properties"]["data_type"] == "VARCHAR"
    assert ["IsDeleted", "BOOL", "VARCHAR"] in rep["retyped"]
    assert len(rep["renamed"]) == 3


def test_measure_on_text_column_becomes_attribute():
    tml = _tml()
    rep = fit_table(tml, WH)
    score = next(c for c in tml["table"]["columns"] if c["name"] == "Score")
    assert score["properties"] == {"column_type": "ATTRIBUTE"}
    assert rep["to_attribute"] == ["Score"]


def test_missing_column_is_reported_not_dropped():
    tml = _tml()
    rep = fit_table(tml, WH)
    assert rep["missing"] == ["Notes"]
    assert any(c["name"] == "Notes" for c in tml["table"]["columns"])


def test_table_not_in_warehouse():
    tml = _tml()
    rep = fit_table(tml, None)
    assert rep["found"] is False
    assert tml["table"]["columns"][0]["db_column_name"] == "CompanyId"


def test_parse_search_responses_and_table_case():
    resp = [{"data_warehouse_objects": {"databases": [{"name": "DB", "schemas": [
        {"name": "s", "tables": [{"name": "Company_D", "columns": [
            {"name": "COMPANYID", "data_type": "INT64", "can_import": True}]}]}]}]}}]
    assert warehouse_columns(resp) == {("DB", "s", "Company_D"):
                                       [{"name": "COMPANYID", "data_type": "INT64"}]}
    assert warehouse_tables(resp) == {("DB", "s"): ["Company_D"]}
    assert match_table_case("company_d", ["Company_D", "Other"]) == "Company_D"
    assert match_table_case("x", ["X", "x2"]) == "X"
    assert match_table_case("nope", ["Company_D"]) is None
    assert warehouse_columns([{"data_warehouse_objects": None}]) == {}
