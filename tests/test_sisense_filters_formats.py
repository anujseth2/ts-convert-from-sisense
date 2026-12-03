"""Relative-date filter chips, percent formats and widgets on another data model (1.2.0)."""
from ts_cli.sisense.answers import build_liveboard_result, extract_liveboard_filters, \
    relative_date_filter
from ts_cli.sisense.parsing import parse_inventory


def _rel(count, offset=0, level="months", op="last"):
    return {"kind": "relative_date", "operator": op, "level": level,
            "values": [{"count": count, "offset": offset}]}


# Relative dates: Sisense "last N" includes the current period; ThoughtSpot's
# LAST_N_PERIOD does not (live-verified 2026-12-03).
def test_last_one_period_is_this_period():
    assert relative_date_filter(_rel(1)) == {"type": "THIS_PERIOD", "date_period": "MONTH",
                                             "oper": "="}


def test_last_n_periods_include_the_current_one():
    assert relative_date_filter(_rel(6)) == {"type": "LAST_N_PERIOD", "date_period": "MONTH",
                                             "number": 5, "oper": "=",
                                             "include_current_period": True}


def test_offset_one_ends_with_the_previous_period():
    assert relative_date_filter(_rel(3, 1, "days")) == {"type": "LAST_N_PERIOD",
                                                        "date_period": "DAY", "number": 3,
                                                        "oper": "="}


def test_unverified_shapes_stay_bare():
    assert relative_date_filter(_rel(3, 2)) is None
    assert relative_date_filter(_rel(3, op="next")) is None
    assert relative_date_filter(_rel(3, level="minutes")) is None


def _bundle(widgets, filters=()):
    return {
        "dashboard": {"title": "D", "filters": list(filters)},
        "widgets": widgets,
        "datamodel": {"title": "Sales", "relations": [], "datasets": [{"schema": {"tables": [
            {"oid": "t", "id": "Orders", "name": "Orders", "columns": [
                {"oid": "c1", "id": "Hired", "name": "Hired", "type": 8},
                {"oid": "c2", "id": "Apps", "name": "Apps", "type": 8},
                {"oid": "c3", "id": "Created", "name": "Created", "type": 4}]}]}}]},
    }


def test_dashboard_relative_date_filter_becomes_a_date_chip():
    inv = parse_inventory(_bundle([], [{"jaql": {
        "dim": "[Orders.Created (Calendar)]", "level": "months", "datatype": "datetime",
        "filter": {"last": {"count": 1, "offset": 0}}}}]))
    chips = extract_liveboard_filters(inv, ["Created", "Hired", "Apps"])
    assert chips[0]["column"] == ["Created"]
    assert chips[0]["date_filter"]["type"] == "THIS_PERIOD"


def _rate_widget(datasource="Sales"):
    return {"oid": "w", "title": "Hire Rate", "type": "indicator",
            "datasource": {"title": datasource},
            "metadata": {"panels": [{"name": "value", "items": [{
                "jaql": {"type": "measure", "title": "Hire Rate",
                         "formula": "sum([h]) / sum([a])",
                         "context": {"[h]": {"dim": "[Orders.Hired]"},
                                     "[a]": {"dim": "[Orders.Apps]"}}},
                "format": {"mask": {"percent": True, "decimals": 1}}}]}]}}


def test_percent_mask_becomes_a_percentage_column():
    inv = parse_inventory(_bundle([_rate_widget()]))
    res = build_liveboard_result(inv, "M", None, ["Hired", "Apps", "Created"], set())
    ans = res["answers"][0]["answer"]
    col = next(c for c in ans["answer_columns"] if c["name"] == "Hire Rate")
    assert col["format"]["category"] == "PERCENTAGE"
    assert col["format"]["percentageFormatConfig"]["decimals"] == 1.0
    assert all("_percent" not in f for f in ans["formulas"])     # display marker stripped


def test_widget_on_another_data_model_is_flagged_not_converted():
    inv = parse_inventory(_bundle([_rate_widget("OtherCube")]))
    res = build_liveboard_result(inv, "M", None, ["Hired", "Apps", "Created"], set())
    assert res["answers"] == []
    row = res["visual_rows"][0]
    assert row["status"] == "NEEDS REVIEW" and "OtherCube" in row["note"]
