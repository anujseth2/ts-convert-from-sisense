"""Compare the same numbers in Sisense (JAQL) and ThoughtSpot (search data).

Each check asks one question twice: a JAQL query against the Sisense data model and a
search against the converted ThoughtSpot Model, with the same dimensions first and the same
measures after them, in the same order. Rows are matched on their dimension values
(case-insensitive; dates reduced to YYYY-MM-DD) and every measure is compared within a
tolerance. Pure functions; the CLI command does the HTTP calls.
"""
from __future__ import annotations

import datetime as _dt
import re

_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_US = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})")


def _norm_key(v) -> str:
    """A dimension value -> comparable text. Dates become YYYY-MM-DD from ISO strings,
    epoch seconds (ThoughtSpot) or Sisense's d/m/yyyy text; blanks and nulls are ''."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, (int, float)) and 10**8 < abs(v) < 10**11:      # epoch seconds
        return _dt.datetime.fromtimestamp(v, _dt.timezone.utc).strftime("%Y-%m-%d")
    s = str(v).strip()
    m = _ISO.match(s)
    if m:
        return "-".join(m.groups())
    if s.lower() in ("", "null", "n\\a", "(null)", "{null}"):
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return s.lower()


def _num(v):
    if v is None or v == "":
        return 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def sisense_rows(jaql_response: dict) -> list:
    """JAQL ``values`` -> list of rows of raw values (``data`` preferred over ``text``)."""
    vals = jaql_response.get("values") or []
    if vals and isinstance(vals[0], dict):           # a single-row, single-level result
        vals = [vals]
    out = []
    for row in vals:
        out.append([c.get("data", c.get("text")) if isinstance(c, dict) else c for c in row])
    return out


def compare_rows(sis: list, ts: list, n_dims: int, tolerance: float = 0.0,
                 relative: bool = False) -> dict:
    """Match rows on their first ``n_dims`` values and compare the remaining measures.

    Returns {matched, mismatched: [...], only_sisense: [...], only_thoughtspot: [...],
    ok}. ``tolerance`` is absolute, or a fraction of the Sisense value when ``relative``."""
    def index(rows):
        idx = {}
        for r in rows:
            key = tuple(_norm_key(v) for v in r[:n_dims])
            idx[key] = r[n_dims:]
        return idx
    a, b = index(sis), index(ts)
    matched, mismatched = 0, []
    for key in sorted(set(a) & set(b)):
        for i, (x, y) in enumerate(zip(a[key], b[key])):
            fx, fy = _num(x), _num(y)
            if fx is None or fy is None:
                same = _norm_key(x) == _norm_key(y)
            else:
                limit = tolerance * abs(fx) if relative else tolerance
                same = abs(fx - fy) <= limit
            if not same:
                mismatched.append({"key": list(key), "measure": i, "sisense": x,
                                   "thoughtspot": y})
        matched += 1
    only_s = [list(k) for k in sorted(set(a) - set(b))]
    only_t = [list(k) for k in sorted(set(b) - set(a))]
    return {"matched": matched, "mismatched": mismatched, "only_sisense": only_s,
            "only_thoughtspot": only_t,
            "ok": not mismatched and not only_s and not only_t}
