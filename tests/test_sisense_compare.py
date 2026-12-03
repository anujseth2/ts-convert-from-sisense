"""ts sisense compare: row matching and number comparison."""
from ts_cli.sisense.compare import _norm_key, compare_rows, sisense_rows


def test_dates_and_case_normalize():
    assert _norm_key(1793491200) == "2026-11-01"                 # ThoughtSpot epoch seconds
    assert _norm_key("2026-11-01T00:00:00") == "2026-11-01"      # Sisense data value
    assert _norm_key("HIRED") == _norm_key("hired")
    assert _norm_key(None) == _norm_key("N\\A") == ""


def test_matching_rows_and_differences():
    sis = [["2026-10-01T00:00:00", "HIRED", 26], ["2026-10-01T00:00:00", "APPLIED", 1000],
           ["2026-10-01T00:00:00", "OFFERED", 3]]
    ts = [[1790812800, "hired", 26], [1790812800, "applied", 998]]
    r = compare_rows(sis, ts, n_dims=2)
    assert r["matched"] == 2 and not r["ok"]
    assert r["mismatched"] == [{"key": ["2026-10-01", "applied"], "measure": 0,
                                "sisense": 1000, "thoughtspot": 998}]
    assert r["only_sisense"] == [["2026-10-01", "offered"]]


def test_relative_tolerance():
    assert compare_rows([["a", 1000]], [["a", 1004]], 1, tolerance=0.005, relative=True)["ok"]
    assert not compare_rows([["a", 1000]], [["a", 1006]], 1, tolerance=0.005, relative=True)["ok"]


def test_sisense_rows_prefers_data():
    resp = {"values": [[{"data": "2026-10-01T00:00:00", "text": "1/10/2026"}, {"data": 5}]]}
    assert sisense_rows(resp) == [["2026-10-01T00:00:00", 5]]
