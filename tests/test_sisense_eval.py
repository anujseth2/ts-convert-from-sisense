"""ts sisense eval: filter parity, tile comparison, known differences, change detection.

Made-up dashboard and model (orders by region); no customer data."""
from ts_cli.sisense import evaluate as ev


# ---------------------------------------------------------------- normalisation

def test_norm_dates_nulls_padding_numbers():
    assert ev.norm(1790812800) == "2026-10-01"                   # ThoughtSpot epoch seconds
    assert ev.norm("2026-10-01T00:00:00") == "2026-10-01"        # Sisense data value
    assert ev.norm(None) == ev.norm("N\\A") == ev.norm("{Null}")
    assert ev.norm("") != ev.norm(None)                           # empty text is not a null
    assert ev.norm("  <15") == "<15"                              # Sisense sort padding
    assert ev.norm(3.0) == "3" and ev.norm(0.1234567) == "0.123457"
    assert ev.norm(4161) == "4161"                                # an id, not a date


def test_row_order_does_not_matter():
    assert ev.row_key(["East", 5, "Open"]) == ev.row_key(["Open", "East", 5])


# ---------------------------------------------------------------- widget queries

DASH = {"filters": [
    {"jaql": {"dim": "[orders.channel]", "filter": {"exclude": {"members": ["Test"]}}}},
    {"jaql": {"dim": "[region.name]", "filter": {"all": True}}},
    {"disabled": True, "jaql": {"dim": "[orders.status]", "filter": {"members": ["Open"]}}},
    {"levels": [{"dim": "[customer.segment]", "filter": {"members": ["Retail"]}},
                {"dim": "[customer.name]", "filter": {"all": True}}]},
]}
WIDGET = {"title": "Orders by Region", "type": "chart/column", "metadata": {"panels": [
    {"name": "categories", "items": [{"jaql": {"dim": "[region.name]", "title": "Region"}}]},
    {"name": "values", "items": [{"jaql": {"dim": "[orders.id]", "agg": "count", "title": "# Orders"}},
                                 {"disabled": True, "jaql": {"dim": "[orders.amt]", "agg": "sum"}}]},
    {"name": "filters", "items": [{"jaql": {"dim": "[orders.channel]", "filter": {"members": ["Web"]}}}]},
]}}


def test_dashboard_filters_flatten_levels_and_skip_disabled():
    dims = [(f["dim"], f["restriction"]) for f in ev.dashboard_filters(DASH)]
    assert ("[orders.status]", ("in", frozenset({"Open"}))) not in dims
    assert ("[customer.segment]", ("in", frozenset({"Retail"}))) in dims
    assert ("[region.name]", None) in dims


def test_widget_query_columns_and_scope():
    md, cols = ev.widget_query(WIDGET, ev.dashboard_filters(DASH))
    assert cols == [{"title": "Region", "measure": False, "level": None},
                    {"title": "# Orders", "measure": True, "level": None}]
    scoped = [m["jaql"]["dim"] for m in md if m.get("panel") == "scope"]
    # Sisense applies the widget's channel filter AND the dashboard's; "all" restricts nothing
    assert scoped == ["[orders.channel]", "[orders.channel]", "[customer.segment]"]


def test_widget_ignoring_dashboard_filters():
    w = dict(WIDGET, metadata=dict(WIDGET["metadata"], ignore={"dimensions": ["[customer.segment]"], "ids": [], "all": False}))
    md, _ = ev.widget_query(w, ev.dashboard_filters(DASH))
    assert "[customer.segment]" not in [m["jaql"]["dim"] for m in md if m.get("panel") == "scope"]
    w = dict(WIDGET, metadata=dict(WIDGET["metadata"], ignore={"all": True}))
    md, _ = ev.widget_query(w, ev.dashboard_filters(DASH))
    assert [m["jaql"]["dim"] for m in md if m.get("panel") == "scope"] == ["[orders.channel]"]


def test_widget_query_drop_and_override():
    md, _ = ev.widget_query(WIDGET, ev.dashboard_filters(DASH), drop_dims={"[customer.segment]"},
                            override={"[region.name]": {"exclude": {"members": ["Lab"]}}})
    scoped = {m["jaql"]["dim"]: m["jaql"]["filter"] for m in md if m.get("panel") == "scope"}
    assert "[customer.segment]" not in scoped
    assert scoped["[region.name]"] == {"exclude": {"members": ["Lab"]}}


# ---------------------------------------------------------------- filter check

MODEL = {"model": {"model_tables": [{"name": "orders"}, {"name": "region"},
                                    {"name": "region", "alias": "ship_region"}],
                   "columns": [{"name": "Channel", "column_id": "orders::channel"},
                               {"name": "Region Name", "column_id": "region::Region Name"},
                               {"name": "Ship Region Name", "column_id": "ship_region::Region Name"}]}}
TABLES = [{"table": {"name": "orders", "db_table": "ORDERS", "columns": [{"name": "channel", "db_column_name": "CHANNEL"}]}},
          {"table": {"name": "region", "db_table": "region", "columns": [{"name": "Region Name", "db_column_name": "name"}]}}]


def test_column_map_reads_db_names_and_aliases():
    cm = ev.column_map(MODEL, TABLES)
    assert cm[("orders", "channel")] == {"Channel"}
    assert cm[("region", "name")] == {"Region Name", "Ship Region Name"}


def _sis(dim, flt):
    return {"dim": dim, "jaql": {"dim": dim, "filter": flt}, "restriction": ev.restriction(flt)}


def test_filter_check_catches_a_missing_chip_and_an_extra_one():
    sis = [_sis("[orders.channel]", {"exclude": {"members": ["Test"]}}),
           _sis("[region.name]", {"all": True})]
    chips = [{"column": ["Channel"]},                                         # no restriction
             {"column": ["Ship Region Name"], "oper": "not in", "values": ["Lab"]}]
    res = {(r["sisense"], r["chip"]): r["status"] for r in ev.filter_check(sis, chips, ev.column_map(MODEL, TABLES), {})}
    assert res[("[orders.channel]", "Channel")] == "MISMATCH"
    assert res[("[region.name]", "Ship Region Name")] == "MISMATCH"


def test_filter_check_ok_exception_ignore_and_unmapped():
    sis = [_sis("[orders.channel]", {"exclude": {"members": ["Test"]}}),
           _sis("[region.name]", {"all": True}),
           _sis("[customer.segment]", {"members": ["Retail"]}),
           _sis("[Order_Date.date_day (Calendar)]", {"last": {"count": 3}})]
    chips = [{"column": ["Channel"], "oper": "not in", "values": ["Test"]},
             {"column": ["Region Name"], "oper": "not in", "values": ["Lab"]}]
    cfg = {"ignore_sisense_filters": ["[customer.segment]"],
           "filter_exceptions": [{"chip": "Region Name", "reason": "test region is not real"}]}
    res = {(r["sisense"], r["chip"]): r["status"] for r in ev.filter_check(sis, chips, ev.column_map(MODEL, TABLES), cfg)}
    assert res[("[orders.channel]", "Channel")] == "OK"
    assert res[("[region.name]", "Region Name")] == "EXCEPTION"
    assert ("[customer.segment]", None) not in res
    assert res[("[Order_Date.date_day (Calendar)]", None)] == "UNMAPPED"


def test_filter_map_maps_a_role_copy_by_hand():
    sis = [_sis("[Order_Date.date_day (Calendar)]", {"members": ["2026"]})]
    chips = [{"column": ["Order Date"], "oper": "in", "values": ["2026"]}]
    r = ev.filter_check(sis, chips, {}, {"filter_map": {"[Order_Date.date_day (Calendar)]": "Order Date"}})
    assert [x["status"] for x in r] == ["OK"]


def test_align_override_turns_a_chip_into_a_sisense_filter():
    assert ev.align_override({"oper": "not in", "values": ["Lab"]}) == \
        {"explicit": False, "multiSelection": True, "exclude": {"members": ["Lab"]}}


# ---------------------------------------------------------------- tiles

def test_tile_match_ignores_column_order_and_dates():
    s = [["East", 10, "2026-10-01T00:00:00"], ["West", 4, "2026-10-01T00:00:00"]]
    t = [[1790812800, "West", 4], [1790812800, "East", 10]]
    assert ev.compare_tile(s, t)["match"]


def test_tile_difference_is_paired_by_labels():
    r = ev.compare_tile([["East", 10], ["West", 4]], [["East", 12], ["West", 4], ["North", 1]])
    assert not r["match"]
    assert r["pairs"] == [{"labels": ["East"], "sisense": [10.0], "thoughtspot": [12.0]}]
    assert r["only_thoughtspot"] == [("1", "North")]


def test_weekly_labels_line_up():
    # Sisense labels each week by its Thursday, ThoughtSpot by its Monday
    s = [["2026-10-01T00:00:00", 5], ["2026-10-08T00:00:00", 7]]
    t = [[1790553600, 5], [1791158400, 7]]          # 2026-09-28, 2026-10-05 (Mondays)
    r = ev.compare_tile(s, t, weekly=True)
    assert r["match"] and r["week_shift_days"] == -3


def test_sisense_row_cap_checks_containment():
    s = [[f"P{i}", 1] for i in range(5)]
    t = s + [["P9", 1], ["P8", 2]]
    r = ev.compare_tile(s, t, sis_cap=5)
    assert r["match"] and r["capped"] == "sisense"
    bad = ev.compare_tile([["P0", 2]] + s[1:], t, sis_cap=5)
    assert not bad["match"]


# ---------------------------------------------------------------- known differences

def _res(s, t):
    return ev.compare_tile([["", s]], [["", t]])


def test_known_difference_statuses():
    k = {"tile": "x", "reason": "route", "higher": "thoughtspot", "max_abs": 5}
    assert ev.known_status(_res(10, 10), None) == "MATCH"
    assert ev.known_status(_res(10, 12), None) == "DIFF"
    assert ev.known_status(_res(10, 12), k) == "KNOWN"
    assert ev.known_status(_res(12, 10), k) == "EXCEEDED"           # wrong direction
    assert ev.known_status(_res(10, 20), k) == "EXCEEDED"           # too big
    assert ev.known_status(_res(10, 10), k) == "RESOLVED"           # listed, now matches
    assert ev.known_status(_res(100, 104), {"higher": "either", "max_rel": 0.05}) == "KNOWN"


def test_known_difference_unmatched_rows_need_permission():
    r = ev.compare_tile([["a", 1]], [["a", 1], ["b", 2]])
    assert ev.known_status(r, {"higher": "either"}) == "EXCEEDED"
    assert ev.known_status(r, {"higher": "either", "allow_unmatched_rows": True}) == "KNOWN"


# ---------------------------------------------------------------- tiles, changes, report

def test_match_tiles_by_map_title_then_tabs():
    w = [{"title": "Orders by Region"}, {"title": "Orders Over Time (Weekly)"},
         {"title": "Orders Over Time (Daily)"}, {"title": "Total Orders"}]
    m = dict(ev.match_tiles(["orders by region ", "Orders Over Time", "Case List", "Sum"], w,
                            {"Sum": "Total Orders"}))
    assert [x["title"] for x in m["orders by region "]] == ["Orders by Region"]
    assert {x["title"] for x in m["Orders Over Time"]} == {"Orders Over Time (Weekly)", "Orders Over Time (Daily)"}
    assert m["Case List"] == [] and [x["title"] for x in m["Sum"]] == ["Total Orders"]


def test_best_candidate_without_a_match_prefers_the_tiles_own_grain():
    # A daily tile against Daily/Quarterly tabs, neither matching: Quarterly has fewer rows but the wrong grain.
    daily = {"match": False, "pairs": [1, 2], "only_sisense": [1] * 40, "only_thoughtspot": [1] * 40}
    quarterly = {"match": False, "pairs": [1], "only_sisense": [1] * 5, "only_thoughtspot": [1] * 600}
    cands = [({"title": "Orders (Quarterly)"}, quarterly), ({"title": "Orders (Daily)"}, daily)]
    assert ev.best_candidate(cands, ev.tile_grain(["Day(Order Date)", "Orders"]))[0]["title"] == "Orders (Daily)"
    assert ev.tile_grain(["Quarter(Order Date)"]) == "quarterly" and ev.tile_grain(["Region"]) is None
    # a renamed date column: the grain comes from the dates
    assert ev.tile_grain(["Order Date", "Orders"], [[1719792000, 3], [1719878400, 5]]) == "daily"
    assert ev.tile_grain(["Order Date", "Orders"], [["2024-01-01", 3], ["2024-04-01", 5]]) == "quarterly"
    assert ev.tile_grain(["Order Date", "Orders"], [["2024-01-01", 3], ["2024-02-01", 5]]) == "monthly"


def test_best_candidate_prefers_the_fitting_tab():
    good, bad = ev.compare_tile([["a", 1]], [["a", 1]]), ev.compare_tile([["a", 1], ["b", 1]], [["a", 1]])
    assert ev.best_candidate([("daily", bad), ("weekly", good)])[0] == "weekly"


def test_changes_since_last_run():
    now = {"dashboard_updated": "2026-11-23", "widgets": "a", "dashboard_filters": "f2", "liveboard": "l"}
    assert ev.changes(None, now) == ["first run: baseline recorded"]
    prev = dict(now, dashboard_updated="2026-11-06", dashboard_filters="f1")
    out = ev.changes(prev, now)
    assert len(out) == 2 and out[0].startswith("Sisense dashboard edited")


def test_report_renders():
    rep = {"run_at": "2026-12-06T00:00:00+00:00", "pairs": [{
        "name": "Orders", "dashboard_title": "Orders", "liveboard": "lb", "ok": False,
        "changes": ["first run: baseline recorded"],
        "filters": [{"status": "MISMATCH", "sisense": "[orders.channel]", "chip": None,
                     "detail": "no chip", "sisense_restriction": "not in ['Test']", "chip_restriction": "no restriction"}],
        "tiles": [{"tile": "Total Orders", "widget": "Total Orders", "status": "DIFF",
                   "result": _res(10, 12)}]}]}
    html = ev.render_html(rep)
    assert "Total Orders" in html and "MISMATCH" in html and "Sisense [10.0] vs ThoughtSpot [12.0]" in html


def test_split_indicator_compares_the_matching_column():
    # Sisense indicator: value + secondary; the Liveboard shows them as two tiles
    r = ev.compare_tile([[1200, 0.25]], [[0.25]])
    assert r["match"] and r["projected"].startswith("compared 1 of 2 sisense columns")
    assert not ev.compare_tile([[1200, 0.25]], [[0.3]])["match"]


def test_chip_choice_prefers_the_one_that_matches():
    cm = {("region", "name"): {"Region Name", "Ship Region Name"}}
    sis = [_sis("[region.name]", {"exclude": {"members": ["Lab"]}})]
    chips = [{"column": ["Ship Region Name"]}, {"column": ["Region Name"], "oper": "not in", "values": ["Lab"]}]
    r = ev.filter_check(sis, chips, cm, {})
    assert [(x["status"], x["chip"]) for x in r] == [("OK", "Region Name")]


def test_cache_bust_appends_a_unique_constant_measure_over_a_column_already_read():
    md = [{"jaql": {"dim": "[region.name]", "datatype": "text", "title": "Region"}},
          {"jaql": {"dim": "[orders.id]", "agg": "count"}},
          {"jaql": {"dim": "[orders.channel]", "datatype": "text", "filter": {"members": ["Web"]}}, "panel": "scope"}]
    out = ev.cache_bust(md, "123")
    assert len(out) == 4 and out[:3] == md
    extra = out[-1]["jaql"]
    assert extra["formula"].endswith("+ 123") and extra["context"]["[X]"]["dim"] == "[region.name]"
    assert out[-1].get("panel") is None                      # a measure, never a filter
    assert ev.cache_bust(md, "124")[-1]["jaql"]["formula"] != extra["formula"]
    assert ev.strip_cache_bust([["East", 5, 123], ["West", 7, 123]]) == [["East", 5], ["West", 7]]


def test_cache_bust_on_a_kpi_reads_a_column_inside_the_formula():
    # An indicator: one formula measure over numeric columns and a dashboard filter.
    md = [{"jaql": {"type": "measure", "formula": "([C])", "context": {
              "[C]": {"dim": "[pa.approved_int]", "datatype": "numeric", "agg": "sum"}}}},
          {"jaql": {"dim": "[orders.channel]", "datatype": "text", "filter": {"exclude": {"members": ["Test"]}}}, "panel": "scope"}]
    out = ev.cache_bust(md, "9")
    assert len(out) == 3 and out[-1]["jaql"]["context"]["[X]"]["dim"] == "[pa.approved_int]"


def test_cache_bust_prefers_a_plain_column_and_keeps_a_date_level():
    # A date column without its level is "dimension not found" in Sisense.
    date = {"dim": "[calls.calldate (Calendar)]", "datatype": "datetime", "level": "weeks"}
    md = [{"jaql": date}, {"jaql": {"dim": "[calls.callid]", "agg": "count"}}]
    assert ev.cache_bust(md, "5")[-1]["jaql"]["context"]["[X]"] == {"dim": "[calls.callid]"}
    only_date = ev.cache_bust([{"jaql": date}], "5")[-1]["jaql"]["context"]["[X]"]
    assert only_date == {"dim": "[calls.calldate (Calendar)]", "level": "weeks"}


def test_date_chip_and_sisense_from_compare_equal():
    assert ev.chip_restriction({"oper": ">=", "values": ["02/23/2026"]}) == \
        ev.restriction({"from": "2026-02-23", "multiSelection": True})


def test_tabs_with_grain_inside_the_title_and_double_spaces():
    w = [{"title": "Orders Over Time (Daily) - Excludes Returns"},
         {"title": "Orders Over Time (Weekly) - Excludes Returns"}, {"title": "Total  Orders by Rep"}]
    m = dict(ev.match_tiles(["Orders Over Time - Excludes Returns", "Total Orders by Rep"], w, {}))
    assert len(m["Orders Over Time - Excludes Returns"]) == 2
    assert m["Total Orders by Rep"][0]["title"] == "Total  Orders by Rep"
    # a tile_map entry can also name a tab set
    m = dict(ev.match_tiles(["Trend"], w, {"Trend": "Orders Over Time - Excludes Returns"}))
    assert len(m["Trend"]) == 2


def test_projection_without_a_match_compares_like_with_like():
    r = ev.compare_tile([[13797, 0.0132]], [[0.0135]])
    assert not r["match"] and r["pairs"][0]["sisense"] == [0.0132]


def test_zero_groups_only_sisense_lists_are_ignored():
    assert ev.compare_tile([["F", 10], [None, 0]], [["F", 10]])["match"]


def test_date_filter_chip_reads_as_a_range():
    chip = {"column": ["Received"], "date_filter": {"date": "02/23/2026", "oper": ">=", "type": "EXACT_DATE"}}
    assert ev.chip_restriction(chip) == ("range", "2026-02-23", None)


def test_a_chip_pairs_with_one_sisense_filter():
    cm = {("facility", "name"): {"Facility Name", "Site Name"}}
    sis = [_sis("[facility.name]", {"exclude": {"members": ["Test"]}}),
           _sis("[site_copy.name]", {"exclude": {"members": ["Test"]}})]
    chips = [{"column": ["Facility Name"], "oper": "not in", "values": ["Test"]},
             {"column": ["Site Name"], "oper": "not in", "values": ["Test"]}]
    r = ev.filter_check(sis, chips, cm, {"filter_map": {"[site_copy.name]": "Site Name"}})
    assert sorted((x["status"], x["chip"]) for x in r) == [("OK", "Facility Name"), ("OK", "Site Name")]


def test_listed_sisense_error():
    assert ev.error_status({"sisense_error": True}) == "KNOWN" and ev.error_status(None) == "ERROR"


def test_zero_valued_group_with_a_counterpart_is_still_compared():
    r = ev.compare_tile([["2024-07-01T00:00:00", 0.146]], [[1719792000, 0.0]])
    assert not r["match"] and r["pairs"]


def test_decimals_within_tolerance_match_whole_numbers_do_not():
    assert ev.compare_tile([[0.0131884]], [[0.0131889]])["match"]
    assert not ev.compare_tile([[13797]], [[13798]])["match"]
