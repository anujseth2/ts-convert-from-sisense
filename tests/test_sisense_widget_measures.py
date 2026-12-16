"""Widget measures -> Answer formulas: measured values, ignored dashboard filters, tile
filters shadowed by a Liveboard filter, KPI axis, pivot flattening, disabled items.

Pure functions, synthetic bundles (an order-lines table). Each behaviour here was
verified by importing the generated TML on a cluster and reading every tile back
(numbers reconciled with direct SQL); these tests pin the emitted shapes.
"""
from ts_cli.sisense.answers import build_liveboard_result
from ts_cli.sisense.functions import translate_jaql
from ts_cli.sisense.parsing import parse_inventory
from ts_cli.sisense.scope import Scope, filter_condition, search_filter_tokens

COLS = ["Order Id", "Status", "Region", "Amount", "Flag", "Customer"]
MEAS = {"Amount"}
ID = "[Orders.Order Id]"


def _ctx(**extra):
    ctx = {"[K]": {"dim": ID, "datatype": "numeric"}}
    ctx.update(extra)
    return ctx


def _status(members, key="[S]"):
    return {key: {"dim": "[Orders.Status]", "datatype": "text",
                  "filter": {"explicit": True, "multiSelection": True, "members": members}}}


# --------------------------------------------------------------------------- #
# Measured values (the 2026-11-19 "copied verbatim" bug)
# --------------------------------------------------------------------------- #
def test_measured_value_becomes_group_aggregate_over_conditional():
    out, status, note = translate_jaql("(count([K]),[S])", _ctx(**_status(["SHIPPED"])))
    assert out == ("group_aggregate ( unique_count_if ( [Status] = 'SHIPPED' , [Order Id] ) , "
                   "query_groups ( ) , query_filters ( ) - { [Status] } )")
    assert status == "Migrated" and "measured value" in note


def test_measured_value_ratio_keeps_plain_denominator():
    out, _, _ = translate_jaql("(count([K]),[S])/(count([K]))", _ctx(**_status(["A", "B"])),
                               Scope(groups="{ }"))
    assert out.startswith("group_aggregate ( unique_count_if ( [Status] in { 'A' , 'B' } ,")
    assert out.endswith("/(unique count([Order Id]))")
    assert "(count(" not in out                      # no Sisense tuple left behind


def test_measured_value_numeric_member_is_bare():
    ctx = _ctx(**{"[F]": {"dim": "[Orders.Flag]", "datatype": "numeric",
                          "filter": {"members": ["1"]}}},
               **{"[A]": {"dim": "[Orders.Amount]", "datatype": "numeric"}})
    out, _, _ = translate_jaql("(sum([A]),[F])", ctx, Scope(groups="{ }"))
    assert "sum_if ( [Flag] = 1 , [Amount] )" in out


def test_measured_value_on_date_members_needs_review():
    ctx = _ctx(**{"[D]": {"dim": "[Orders.Day]", "datatype": "datetime",
                          "filter": {"members": ["2026-01-01T00:00:00"]}}})
    out, status, note = translate_jaql("(count([K]),[D])", ctx)
    assert out is None and status == "NEEDS REVIEW" and "date" in note


def test_count_in_formula_is_distinct():
    assert translate_jaql("count([K])", _ctx())[0] == "unique count([Order Id])"


# --------------------------------------------------------------------------- #
# Conditions and search tokens
# --------------------------------------------------------------------------- #
def test_filter_condition_shapes():
    assert filter_condition("[S]", {"members": ["a"]}) == ("[S] = 'a'", "")
    assert filter_condition("[S]", {"exclude": {"members": ["a", "b"]}}) == \
        ("not ( [S] in { 'a' , 'b' } )", "")
    assert filter_condition("[N]", {"from": 1, "toNotEqual": 5}) == ("[N] >= 1 and [N] < 5", "")
    assert filter_condition("[S]", {"all": True}) == (None, "")
    assert filter_condition("[S]", {"last": {"count": 1}})[1]


def test_search_tokens():
    assert search_filter_tokens("[S]", {"members": ["a", "b"]}) == ("[S] = 'a' 'b'", "")
    assert search_filter_tokens("[S]", {"exclude": {"members": ["a"]}}) == ("[S] != 'a'", "")
    assert search_filter_tokens("[S]", {"members": ["it's"]})[0] is None   # no escape in search


# --------------------------------------------------------------------------- #
# Whole-widget behaviour through build_liveboard_result
# --------------------------------------------------------------------------- #
def _count_item(title, **jaql):
    return {"jaql": dict({"title": title, "formula": "count([K])",
                          "context": {"[K]": {"dim": ID, "datatype": "numeric"}}}, **jaql)}


def _indicator(title, ignore=None, filters=()):
    return {"oid": title, "type": "indicator", "title": "", "metadata": {
        "ignore": ignore or {"dimensions": [], "ids": [], "all": False},
        "panels": [{"name": "value", "items": [_count_item(title)]},
                   {"name": "secondary", "items": []},
                   {"name": "filters", "items": list(filters)}]}}


def _bundle(widgets):
    return {"dashboard": {"title": "Orders", "filters": [
        {"instanceid": "F-STATUS", "jaql": {"dim": "[Orders.Status]", "datatype": "text",
                                            "filter": {"all": True}}},
        {"instanceid": "F-REGION", "jaql": {"dim": "[Orders.Region]", "datatype": "text",
                                            "filter": {"all": True}}}]},
        "widgets": widgets}


def _result(widgets, dash=None):
    inv = parse_inventory(_bundle(widgets) if dash is None else dict(_bundle(widgets),
                                                                       dashboard=dash))
    return build_liveboard_result(inv, "Orders Model", None, COLS, MEAS, {})


def _answers(widgets):
    res = _result(widgets)
    return {a["answer"]["name"]: a["answer"] for a in res["answers"]}, res["visual_rows"]


def _excluded(res):
    return {c["column"][0]: c.get("excluded_visualizations", []) for c in res["filters"]}


def test_indicator_formula_is_a_kpi_with_y_axis():
    ans, rows = _answers([_indicator("Total Orders")])
    a = ans["Total Orders"]                          # untitled widget named after its value
    assert a["chart"]["type"] == "KPI"
    assert a["chart"]["axis_configs"] == [{"y": ["Total Orders"]}]   # "Index: 0" without it
    assert a["formulas"] == [{"id": "formula_Total Orders", "name": "Total Orders",
                              "expr": "unique count([Order Id])"}]
    assert rows[0]["status"] == "Migrated"


def test_ignored_dashboard_filter_excludes_the_tile_from_it():
    res = _result([_indicator("All Statuses",
                              {"dimensions": [], "ids": ["F-STATUS"], "all": False})])
    a = res["answers"][0]["answer"]
    assert a["formulas"][0]["expr"] == "unique count([Order Id])"     # no group_aggregate
    assert _excluded(res) == {"Status": ["Viz_1"], "Region": []}
    assert "excluded from that Liveboard filter" in res["visual_rows"][0]["note"]


def test_ignore_all_excludes_the_tile_from_every_filter():
    res = _result([_indicator("Everything", {"dimensions": [], "ids": [], "all": True})])
    assert res["answers"][0]["answer"]["formulas"][0]["expr"] == "unique count([Order Id])"
    assert _excluded(res) == {"Status": ["Viz_1"], "Region": ["Viz_1"]}


def test_tile_filter_on_liveboard_filter_column_stays_in_search():
    f = {"jaql": {"dim": "[Orders.Status]", "datatype": "text", "title": "Status",
                  "filter": {"members": ["SHIPPED"]}}}
    res = _result([_indicator("Shipped", filters=[f])])
    a = res["answers"][0]["answer"]
    assert a["formulas"][0]["expr"] == "unique count([Order Id])"
    assert "[Status] = 'SHIPPED'" in a["search_query"]
    assert _excluded(res) == {"Status": ["Viz_1"], "Region": []}
    assert "the widget's own filter wins" in res["visual_rows"][0]["note"]


def _status_bars(title="Orders by Status", oid="bars"):
    """A grouped tile: Status on the x-axis, widget filter Status = SHIPPED."""
    return {"oid": oid, "type": "chart/column", "title": title, "metadata": {
        "ignore": {"dimensions": [], "ids": [], "all": False},
        "panels": [{"name": "categories", "items": [
                       {"jaql": {"dim": "[Orders.Status]", "datatype": "text",
                                 "title": "Status"}}]},
                   {"name": "values", "items": [_count_item("Orders")]},
                   {"name": "filters", "items": [
                       {"jaql": {"dim": "[Orders.Status]", "datatype": "text",
                                 "title": "Status", "filter": {"members": ["SHIPPED"]}}}]}]}}


def test_grouped_tile_under_a_chip_with_values_keeps_its_rows_restricted():
    # The reviewer's case: a dashboard filter on Status that HAS a selection. Folding the
    # widget filter into the measure would list every status, the others at 0.
    dash = {"title": "Orders", "filters": [
        {"instanceid": "F-STATUS", "jaql": {"dim": "[Orders.Status]", "datatype": "text",
                                            "filter": {"members": ["OPEN"]}}}]}
    res = _result([_status_bars(), _indicator("Total Orders")], dash)
    bars = next(a["answer"] for a in res["answers"] if a["answer"]["name"] == "Orders by Status")
    assert "[Status] = 'SHIPPED'" in bars["search_query"]
    assert all("_if" not in f["expr"] for f in bars.get("formulas", []))
    assert _excluded(res) == {"Status": ["Viz_1"]}      # the indicator still takes the chip


def test_quoted_value_on_a_grouped_tile_is_flagged_not_folded():
    w = _status_bars()
    w["metadata"]["panels"][2]["items"][0]["jaql"]["filter"] = {"members": ["O'Neil"]}
    res = _result([w])
    row = res["visual_rows"][0]
    assert row["status"] == "NEEDS REVIEW"
    assert "holds a quote" in row["note"]


def test_quoted_value_on_an_indicator_goes_into_the_measure():
    f = {"jaql": {"dim": "[Orders.Customer]", "datatype": "text", "title": "Customer",
                  "filter": {"members": ["O'Neil"]}}}
    ans, rows = _answers([_indicator("ONeil Orders", filters=[f])])
    assert ans["ONeil Orders"]["formulas"][0]["expr"] == \
        "unique_count_if ( [Customer] = \"O'Neil\" , [Order Id] )"
    assert rows[0]["status"] == "Migrated"


def test_measured_value_in_a_nested_formula_takes_the_widget_grouping():
    ctx = {"[N]": {"formula": "(count([K]), [S])", "context": dict(_ctx(), **_status(["HIRED"]))}}
    out, status, _ = translate_jaql("[N] / 2", ctx, Scope(groups="{ }"))
    assert status != "NEEDS REVIEW"
    assert "group_aggregate ( unique_count_if ( [Status] = 'HIRED' , [Order Id] ) , { } ," in out


def test_tile_filter_on_other_column_stays_in_search():
    f = {"jaql": {"dim": "[Orders.Customer]", "datatype": "text", "title": "Customer",
                  "filter": {"members": ["Acme"]}}}
    ans, _ = _answers([_indicator("Acme Orders", filters=[f])])
    a = ans["Acme Orders"]
    assert a["search_query"] == "[Acme Orders] [Customer] = 'Acme'"
    assert a["formulas"][0]["expr"] == "unique count([Order Id])"


def _pivot(columns_item=None, rows=("Customer",)):
    panels = [{"name": "rows", "items": [
        {"jaql": {"dim": f"[Orders.{r}]", "datatype": "text", "title": r}} for r in rows]},
        {"name": "values", "items": [_count_item("Orders")]}]
    if columns_item:
        panels.append({"name": "columns", "items": [columns_item]})
    return {"oid": "p", "type": "pivot2", "title": "Pivot", "metadata": {"panels": panels}}


def test_pivot_without_columns_panel_is_a_table_mode_grid():
    ans, rows = _answers([_pivot()])
    a = ans["Pivot"]
    assert a["chart"]["type"] == "GRID_TABLE"
    assert a["display_mode"] == "TABLE_MODE"   # CHART_MODE grid returns no data on a Liveboard
    assert "flat GRID_TABLE" in rows[0]["note"]


def test_pivot_columns_with_members_flattened_to_conditional_measures():
    col = {"jaql": {"dim": "[Orders.Status]", "datatype": "text", "title": "Status",
                    "filter": {"members": ["OPEN", "SHIPPED"]}}}
    ans, _ = _answers([_pivot(col)])
    a = ans["Pivot"]
    assert a["chart"]["type"] == "GRID_TABLE"
    assert [f["name"] for f in a["formulas"]] == ["OPEN", "SHIPPED"]
    # Status also has a Liveboard filter here, so the pivot's member list is folded into
    # the measures too (a search filter on it would be replaced by the Liveboard filter).
    assert a["formulas"][1]["expr"] == "unique_count_if ( [Status] = 'SHIPPED' , [Order Id] )"
    assert a["search_query"] == "[Customer] [OPEN] [SHIPPED] [Status] = 'OPEN' 'SHIPPED'"


def test_pivot_columns_without_members_kept_and_flagged():
    col = {"jaql": {"dim": "[Orders.Status]", "datatype": "text", "title": "Status"}}
    ans, rows = _answers([_pivot(col)])
    assert ans["Pivot"]["chart"]["type"] == "PIVOT_TABLE"
    assert "too many results" in rows[0]["note"]


def test_disabled_items_are_not_converted():
    w = _pivot(rows=("Customer", "Order Id"))
    w["metadata"]["panels"][0]["items"][1]["disabled"] = True   # hidden row changes grain
    inv = parse_inventory(_bundle([w]))
    assert [f["title"] for f in inv["widgets"][0]["fields"]] == ["Customer", "Orders"]
    assert inv["widgets"][0]["disabled_items"] == 1


def test_formula_named_like_model_column_is_renamed():
    ans, _ = _answers([_indicator("Status")])
    assert ans["Status"]["formulas"][0]["name"] == "Status Value"
