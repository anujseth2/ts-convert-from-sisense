"""Whole-dashboard eval: a live Sisense dashboard against the ThoughtSpot Liveboard built from it.

On demand and separate from the conversion: `ts sisense eval --config eval.json`. For each
dashboard/Liveboard pair it runs four checks, in this order:

1. **Changes** since the last run: the Sisense dashboard (last-updated stamp, widget
   fingerprint) and the Liveboard (TML fingerprint).
2. **Filters**: every restricting Sisense dashboard filter must have a matching Liveboard
   chip, and every restricting chip a matching Sisense filter. Deliberate divergences are
   listed in the config with a reason.
3. **Numbers**: each widget's own query (its panels, widget filters and the dashboard
   filters) is run in Sisense, the Liveboard's served data is fetched, and every tile is
   compared row for row.
4. **Known differences**: a tile listed in the config with a reason, a direction and a size
   limit passes as KNOWN while it stays within them.

Pure functions only; the CLI command does the HTTP calls.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
from collections import Counter

_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NULL = "(null)"
SKIP_WIDGET_TYPES = ("richtexteditor", "WidgetsTabber")

# ---------------------------------------------------------------- normalisation


def norm(v):
    """A served value -> comparable text. Dates become YYYY-MM-DD (ISO text or ThoughtSpot
    epoch seconds), Sisense's N\\A and nulls become one null marker (an empty string stays
    distinct), labels lose surrounding spaces (Sisense pads some to force a sort order),
    numbers are rounded to 6 decimals."""
    if v is None:
        return NULL
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, (int, float)):
        if 10**8 < abs(v) < 10**11 and float(v).is_integer():
            return _dt.datetime.fromtimestamp(v, _dt.timezone.utc).strftime("%Y-%m-%d")
        r = round(float(v), 6)
        return str(int(r)) if r.is_integer() else repr(r)
    s = str(v)
    if s.strip().lower() in ("n\\a", "(null)", "{null}", "null"):
        return NULL
    m = _ISO.match(s.strip())
    if m and len(s.strip()) in (10, 19, 23, 24, 29):
        return "-".join(m.groups())
    return s.strip()


def _is_num(s: str) -> bool:
    try:
        float(s)
        return not _DATE.match(s)
    except ValueError:
        return False


def row_key(row) -> tuple:
    """Order-free form of a row: column order differs between the two tools."""
    return tuple(sorted(norm(v) for v in row))


def shift_weeks(rows: list, other: list) -> tuple[list, int]:
    """Sisense labels a week by a different weekday than ThoughtSpot does (seen: Thursday
    vs Monday). When every date on each side falls on one weekday, move the first side's
    dates onto the other's weekday, choosing the move that lines up more rows."""
    def weekdays(rs):
        return {_dt.date.fromisoformat(x).weekday() for r in rs for x in r if _DATE.match(x)}
    a, b = weekdays(rows), weekdays(other)
    if len(a) != 1 or len(b) != 1 or a == b:
        return rows, 0
    base = next(iter(b)) - next(iter(a))
    target = Counter(other)

    def moved(d):
        return [tuple(sorted((_dt.date.fromisoformat(x) + _dt.timedelta(days=d)).isoformat()
                             if _DATE.match(x) else x for x in r)) for r in rows]
    best = max((base, base - 7, base + 7), key=lambda d: sum((Counter(moved(d)) & target).values()))
    return moved(best), best


# ---------------------------------------------------------------- Sisense widget queries


def restriction(flt: dict | None):
    """A Sisense JAQL filter -> ('in'|'not in', frozenset) / ('range', lo, hi) /
    ('other', text), or None when it restricts nothing."""
    if not flt or flt.get("all"):
        return None
    if "members" in flt:
        return ("in", frozenset(str(m) for m in flt["members"]))
    if isinstance(flt.get("exclude"), dict) and "members" in flt["exclude"]:
        return ("not in", frozenset(str(m) for m in flt["exclude"]["members"]))
    if "from" in flt or "to" in flt:
        lo, hi = flt.get("from"), flt.get("to")
        return ("range", None if lo is None else _day(lo), None if hi is None else _day(hi))
    keys = {k: v for k, v in flt.items() if k not in ("explicit", "multiSelection", "level")}
    return ("other", json.dumps(keys, sort_keys=True)) if keys else None


def dashboard_filters(dash: dict) -> list:
    """Active dashboard filters, cascading levels flattened: [{dim, jaql, restriction}]."""
    out = []
    for f in dash.get("filters") or []:
        if f.get("disabled"):
            continue
        for j in ([f["jaql"]] if f.get("jaql") else (f.get("levels") or [])):
            if j and j.get("dim"):
                out.append({"dim": j["dim"], "jaql": j, "restriction": restriction(j.get("filter")),
                            "instanceid": f.get("instanceid") or j.get("instanceid")})
    return out


def widget_query(widget: dict, dash_filters: list, drop_dims=(), override: dict | None = None):
    """The JAQL a widget runs: its panel items, its widget filters and the dashboard
    filters. Sisense applies a widget filter and a dashboard filter on the same column both,
    so both are sent. Dashboard filters the widget ignores (``metadata.ignore``: all, by
    dimension or by filter instance id) are left out. ``drop_dims`` leaves dashboard filters
    out; ``override`` {dim: filter} replaces one. Returns (metadata, columns) with columns
    [{title, measure, level}] in result order."""
    meta = widget.get("metadata") or {}
    ign = meta.get("ignore") or {}
    md, cols = [], []
    for p in meta.get("panels") or []:
        for it in p.get("items") or []:
            if it.get("disabled") or not it.get("jaql"):
                continue
            j = dict(it["jaql"])
            if p.get("name") == "filters":
                md.append({"jaql": j, "panel": "scope"})
                continue
            md.append({"jaql": j})
            cols.append({"title": j.get("title"), "measure": bool(j.get("agg") or j.get("formula")),
                         "level": j.get("level")})
    if ign.get("all"):
        return md, cols
    skip = set(ign.get("dimensions") or [])
    skip_ids = set(ign.get("ids") or [])
    for f in dash_filters:
        if (f["dim"] in drop_dims or f["dim"] in skip or f.get("instanceid") in skip_ids
                or f["restriction"] is None and f["dim"] not in (override or {})):
            continue
        j = dict(f["jaql"])
        if override and f["dim"] in override:
            j["filter"] = override[f["dim"]]
        md.append({"jaql": j, "panel": "scope"})
    return md, cols


def cache_bust(md: list, tag: str) -> list:
    """Sisense caches JAQL results by the SQL it generates, and can serve a stale one
    (verified: a changed title or row count still hits the cache). Append a measure that is
    a constant unique to this call, over a column the query already reads, so the SQL
    changes but no join or filter does. The constant comes back as an extra LAST column:
    drop it with strip_cache_bust. Returns md unchanged when it reads no column."""
    cols = [m["jaql"] for m in md if not m["jaql"].get("formula") and m.get("panel") != "scope"]
    cols += [c for m in md if m["jaql"].get("formula") for c in (m["jaql"].get("context") or {}).values()]
    cols += [m["jaql"] for m in md if m.get("panel") == "scope"]
    # A date column only resolves with its level ("dimension not found" otherwise), so a plain
    # column is preferred and a date one keeps its level.
    cols = [j for j in cols if j.get("dim")]
    pick = next((j for j in cols if not j.get("level")), None) or next(iter(cols), None)
    if not pick:
        return md
    ctx = {"dim": pick["dim"], **({"level": pick["level"]} if pick.get("level") else {})}
    n = int(tag) if str(tag).isdigit() else abs(hash(tag))
    return md + [{"jaql": {"type": "measure", "title": "eval cache bust",
                           "formula": f"COUNT([X]) * 0 + {n % 1_000_000_007}",
                           "context": {"[X]": ctx}}}]


def strip_cache_bust(rows: list) -> list:
    """Drop the constant column cache_bust appended."""
    return [r[:-1] for r in rows]


def jaql_rows(resp: dict) -> list:
    vals = resp.get("values") or []
    if vals and isinstance(vals[0], dict):
        vals = [vals]
    return [[c.get("data", c.get("text")) if isinstance(c, dict) else c for c in row] for row in vals]


# ---------------------------------------------------------------- filter check


def _day(v):
    """A filter value as YYYY-MM-DD when it is a date (ISO or MM/DD/YYYY), else as text."""
    t = str(v).strip()
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})", t)
    if m:
        return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    m = _ISO.match(t)
    return "-".join(m.groups()) if m else t


def chip_restriction(chip: dict):
    vals = chip.get("values") or []
    if chip.get("oper") in (">=", ">") and len(vals) == 1:
        return ("range", _day(vals[0]), None)
    if chip.get("oper") in ("<=", "<") and len(vals) == 1:
        return ("range", None, _day(vals[0]))
    if chip.get("oper") == "between" and len(vals) == 2:
        return ("range", _day(vals[0]), _day(vals[1]))
    if chip.get("values") and chip.get("oper") in ("in", "not in", "=", "!="):
        op = {"=": "in", "!=": "not in"}.get(chip["oper"], chip["oper"])
        return (op, frozenset(str(v) for v in chip["values"]))
    if chip.get("oper") and chip.get("values"):
        return ("other", json.dumps([chip["oper"], chip["values"]]))
    df = chip.get("date_filter")
    if isinstance(df, dict) and df.get("date") and df.get("oper") in (">=", ">", "<=", "<"):
        d = _day(df["date"])
        return ("range", d, None) if df["oper"] in (">=", ">") else ("range", None, d)
    if df:
        return ("other", json.dumps(df, sort_keys=True))
    return None


def column_map(model_tml: dict, table_tmls: list) -> dict:
    """(database table, database column), lower-case -> model column names reading it.
    One database column can feed several model columns (role-playing aliases)."""
    tables = {}
    for t in table_tmls:
        tt = t.get("table") or {}
        db = (tt.get("db_table") or tt.get("name") or "").lower()
        tables[tt.get("name")] = (db, {c.get("name"): (c.get("db_column_name") or c.get("name") or "").lower()
                                       for c in tt.get("columns") or []})
    m = model_tml.get("model") or model_tml.get("worksheet") or {}
    alias = {}
    for mt in m.get("model_tables") or m.get("tables") or []:
        alias[mt.get("alias") or mt.get("name")] = mt.get("name")
    out = {}
    for c in m.get("columns") or []:
        cid = c.get("column_id") or ""
        if "::" not in cid:
            continue
        a, col = cid.split("::", 1)
        db, cols = tables.get(alias.get(a, a), (a.lower(), {}))
        out.setdefault((db, cols.get(col, col.lower())), set()).add(c["name"])
    return out


def _dim_parts(dim: str):
    m = re.match(r"^\[([^.\]]+)\.([^\]]+?)(?: \(Calendar\))?\]$", dim or "")
    return (m.group(1).lower(), m.group(2).lower()) if m else (None, None)


def filter_check(sis: list, chips: list, colmap: dict, cfg: dict) -> list:
    """[{status: OK|MISMATCH|EXCEPTION|UNMAPPED, sisense, chip, detail}] for every
    restricting filter on either side. cfg: ignore_sisense_filters [dim],
    filter_map {dim: chip}, filter_exceptions [{dim or chip, reason}]."""
    ignore = set(cfg.get("ignore_sisense_filters") or [])
    fmap = cfg.get("filter_map") or {}
    exc = cfg.get("filter_exceptions") or []
    chip_by = {(c.get("column") or [None])[0]: c for c in chips}

    def exception(dim, chip):
        return next((e for e in exc if (dim and e.get("dim") == dim) or (chip and e.get("chip") == chip)), None)

    def candidates(dim):
        if dim in fmap:
            return {fmap[dim]}
        return colmap.get(_dim_parts(dim), set())
    out, seen_chips = [], set()
    for f in sorted(sis, key=lambda f: f["dim"] not in fmap):
        cands = candidates(f["dim"])
        on_board = [n for n in sorted(cands) if n in chip_by and n not in seen_chips]
        chip_name = (next((n for n in on_board if chip_restriction(chip_by[n]) == f["restriction"]), None)
                     or next((n for n in on_board if chip_restriction(chip_by[n])), None)
                     or (on_board[0] if on_board else None))
        if chip_name:
            seen_chips.add(chip_name)
        if f["dim"] in ignore or f["restriction"] is None and not (chip_name and chip_restriction(chip_by[chip_name])):
            continue
        e = exception(f["dim"], chip_name)
        cr = chip_restriction(chip_by[chip_name]) if chip_name else None
        if not cands:
            st, d = "UNMAPPED", "no model column reads this Sisense column; map it in filter_map"
        elif cr == f["restriction"]:
            st, d = "OK", ""
        elif chip_name is None:
            st, d = "MISMATCH", "Sisense filters this column; the Liveboard has no chip on it"
        else:
            st, d = "MISMATCH", f"Sisense {_fmt(f['restriction'])}, Liveboard {_fmt(cr)}"
        if e and st == "MISMATCH":
            st, d = "EXCEPTION", e.get("reason", "")
        out.append({"status": st, "sisense": f["dim"], "chip": chip_name, "detail": d,
                    "sisense_restriction": _fmt(f["restriction"]), "chip_restriction": _fmt(cr)})
    for name, c in chip_by.items():
        cr = chip_restriction(c)
        if name in seen_chips or cr is None:
            continue
        e = exception(None, name)
        out.append({"status": "EXCEPTION" if e else "MISMATCH", "sisense": None, "chip": name,
                    "detail": e.get("reason", "") if e else "the Liveboard filters this column; Sisense does not",
                    "sisense_restriction": "-", "chip_restriction": _fmt(cr)})
    return out


def _fmt(r):
    if r is None:
        return "no restriction"
    if r[0] in ("in", "not in"):
        return f"{r[0]} {sorted(r[1])}"
    return " ".join(str(x) for x in r)


def align_override(chip: dict) -> dict | None:
    """A chip's restriction as a Sisense filter, to run Sisense the way the Liveboard runs
    (used for a filter exception marked ``align``)."""
    r = chip_restriction(chip)
    if not r or r[0] not in ("in", "not in"):
        return None
    if r[0] == "in":
        return {"explicit": True, "multiSelection": True, "members": sorted(r[1])}
    return {"explicit": False, "multiSelection": True, "exclude": {"members": sorted(r[1])}}


# ---------------------------------------------------------------- tile comparison


def _within(pair: dict, tol: float) -> bool:
    """Decimals (averages, ratios) equal within a relative tolerance; whole numbers exact."""
    for x, y in zip(pair["sisense"], pair["thoughtspot"]):
        if x == y:
            continue
        if float(x).is_integer() and float(y).is_integer():
            return False
        if abs(x - y) > tol * max(abs(x), abs(y)):
            return False
    return True


def compare_tile(sis_rows: list, ts_rows: list, weekly: bool = False,
                 sis_cap: int | None = None, ts_cap: int | None = None,
                 float_tolerance: float = 1e-4) -> dict:
    """Row-for-row comparison as multisets of order-free rows. A side that returned exactly
    its row cap is checked as contained in the other. Unmatched rows are paired where they
    differ only in numbers, for the report and the known-difference limits."""
    sis_rows, ts_rows, projected = project_columns(sis_rows, ts_rows)
    s = [row_key(r) for r in sis_rows]
    t = [row_key(r) for r in ts_rows]
    shift = 0
    if weekly:
        s, shift = shift_weeks(s, t)
    cs, ct = Counter(s), Counter(t)
    s_capped = sis_cap is not None and len(sis_rows) >= sis_cap and len(ts_rows) > len(sis_rows)
    t_capped = ts_cap is not None and len(ts_rows) >= ts_cap and len(sis_rows) > len(ts_rows)
    only_s = list((cs - ct).elements())
    only_t = [] if s_capped else list((ct - cs).elements())
    if t_capped:
        only_s = []
    def zero(r):
        nums = [x for x in r if _is_num(x)]
        return nums and all(float(x) == 0 for x in nums)
    pairs, us, ut = _pair(only_s, only_t)
    us = [r for r in us if not zero(r)]                  # Sisense lists empty groups with 0;
    ut = [r for r in ut if not zero(r)]                  # ThoughtSpot leaves them out
    pairs = [p for p in pairs if not _within(p, float_tolerance)]
    return {"sisense_rows": len(sis_rows), "thoughtspot_rows": len(ts_rows), "week_shift_days": shift,
            "projected": projected,
            "capped": "sisense" if s_capped else "thoughtspot" if t_capped else None,
            "pairs": pairs, "only_sisense": us, "only_thoughtspot": ut,
            "match": not pairs and not us and not ut}


def project_columns(sis_rows: list, ts_rows: list):
    """A Sisense indicator with a value and a secondary value is often split into two
    tiles, and a pivot can carry columns the tile leaves out. When one side has more
    columns, keep the subset of its columns that lines up the most rows with the other
    side. Returns (sis_rows, ts_rows, note or None)."""
    from itertools import combinations
    ws, wt = {len(r) for r in sis_rows}, {len(r) for r in ts_rows}
    if len(ws) != 1 or len(wt) != 1 or ws == wt:
        return sis_rows, ts_rows, None
    (a,), (b,) = ws, wt
    big, small, side = (sis_rows, ts_rows, "sisense") if a > b else (ts_rows, sis_rows, "thoughtspot")
    n, k = max(a, b), min(a, b)
    target = Counter(row_key(r) for r in small)
    def closeness(cols):
        """Lower is closer: relative gap between the numbers of the first rows, so a
        count is never compared with a percentage when nothing matches exactly."""
        if not big or not small:
            return 0.0
        x = [float(v) for v in row_key([big[0][i] for i in cols]) if _is_num(v)]
        y = [float(v) for v in row_key(small[0]) if _is_num(v)]
        return sum(abs(a - b) / max(abs(a), abs(b), 1e-12) for a, b in zip(sorted(x), sorted(y)))
    best = max(combinations(range(n), k), key=lambda cols: (
        sum((Counter(row_key([r[i] for i in cols]) for r in big) & target).values()), -closeness(cols)))
    big = [[r[i] for i in best] for r in big]
    note = f"compared {k} of {n} {side} columns ({', '.join(map(str, best))})"
    return (big, small, note) if side == "sisense" else (small, big, note)


def _pair(a: list, b: list):
    pairs, left = [], list(b)
    rest = []
    for r in a:
        sig = tuple(x for x in r if not _is_num(x))
        hit = next((x for x in left if tuple(y for y in x if not _is_num(y)) == sig
                    and len(x) == len(r)), None)
        if hit is None:
            rest.append(r)
            continue
        left.remove(hit)
        sn = [float(x) for x in r if _is_num(x)]
        tn = [float(x) for x in hit if _is_num(x)]
        pairs.append({"labels": list(sig), "sisense": sn, "thoughtspot": tn})
    return pairs, rest, left


def known_status(res: dict, known: dict | None) -> str:
    """MATCH / KNOWN / RESOLVED (listed but now matching) / EXCEEDED / DIFF."""
    if res["match"]:
        return "RESOLVED" if known else "MATCH"
    if not known:
        return "DIFF"
    if (res["only_sisense"] or res["only_thoughtspot"]) and not known.get("allow_unmatched_rows"):
        return "EXCEEDED"
    hi = known.get("higher", "either")
    for p in res["pairs"]:
        for x, y in zip(p["sisense"], p["thoughtspot"]):
            if x == y:
                continue
            if hi == "sisense" and not x > y or hi == "thoughtspot" and not y > x:
                return "EXCEEDED"
            gap = abs(x - y)
            if "max_abs" in known and gap > known["max_abs"]:
                return "EXCEEDED"
            if "max_rel" in known and gap > known["max_rel"] * max(abs(x), abs(y), 1e-12):
                return "EXCEEDED"
    return "KNOWN"


FAILING = ("DIFF", "EXCEEDED", "ERROR")


def error_status(known: dict | None) -> str:
    """A Sisense widget whose own query fails passes only when listed with sisense_error."""
    return "KNOWN" if known and known.get("sisense_error") else "ERROR"


_GRAIN = re.compile(r"\s*\((daily|weekly|monthly|quarterly|yearly)\)", re.I)


def match_tiles(ts_tiles: list, widgets: list, tile_map: dict) -> list:
    """[(ts tile name, [candidate widgets])]: widgets titled like the tile_map entry (or the
    tile name), comparing case-insensitively with runs of spaces collapsed; failing that,
    the tabs of a Sisense tab set, whose titles carry a grain such as "(Daily)" anywhere
    ("Orders (Daily)", "Orders (Weekly) - All"). The caller tries each candidate."""
    def key(t):
        return re.sub(r"\s+", " ", (t or "").strip().lower())
    out = []
    for name in ts_tiles:
        want = key(tile_map.get(name, name))
        exact = [w for w in widgets if key(w.get("title")) == want]
        tabs = [w for w in widgets if _GRAIN.search(w.get("title") or "")
                and key(_GRAIN.sub("", w.get("title") or "")) == key(_GRAIN.sub("", want))]
        out.append((name, exact or tabs))
    return out


_TS_GRAIN = {"day": "daily", "week": "weekly", "month": "monthly", "quarter": "quarterly", "year": "yearly"}


def _as_date(v):
    """A cell as a date when it is one (epoch seconds/ms or ISO text), else None."""
    import datetime as _dt
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 3e8 < abs(v) < 5e12:
        return _dt.datetime.fromtimestamp(v / 1000 if v > 1e11 else v, _dt.timezone.utc).date()
    m = _ISO.match(str(v)) if isinstance(v, str) else None
    return _dt.date(*map(int, m.groups())) if m else None


def tile_grain(columns: list, rows: list = None):
    """The date grain of a ThoughtSpot tile: from a column name ("Day(Order Date)" -> "daily"), else, when the
    column was renamed, from its dates (all Jan 1 -> yearly, quarter starts -> quarterly, 1st -> monthly,
    one weekday -> weekly, else daily). None when the tile has no date column."""
    for c in columns or []:
        m = re.match(r"\s*(day|week|month|quarter|year)\s*\(", str(c), re.I)
        if m:
            return _TS_GRAIN[m.group(1).lower()]
    for i in range(len((rows or [[]])[0])):
        days = [_as_date(r[i]) for r in rows]
        if len(days) < 2 or any(d is None for d in days):
            continue
        if all(d.month == 1 and d.day == 1 for d in days):
            return "yearly"
        if all(d.day == 1 and d.month in (1, 4, 7, 10) for d in days):
            return "quarterly"
        if all(d.day == 1 for d in days):
            return "monthly"
        return "weekly" if len({d.weekday() for d in days}) == 1 else "daily"
    return None


def best_candidate(results: list, grain: str = None):
    """[(widget, compare result)] -> the one that fits best: a match, else the tab at the tile's own grain
    (a coarser tab has fewer rows, so 'fewest unmatched' alone would pick it), else fewest unmatched."""
    def cost(w, r):
        g = _GRAIN.search((w or {}).get("title") or "") if isinstance(w, dict) else None
        same = bool(grain and g and g.group(1).lower() == grain)
        return (not r["match"], not same, len(r["pairs"]) + len(r["only_sisense"]) + len(r["only_thoughtspot"]))
    return min(results, key=lambda wr: cost(*wr))


# ---------------------------------------------------------------- change detection


def fingerprint(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


def widget_fingerprint(widgets: list) -> str:
    keep = [{"oid": w.get("oid"), "title": w.get("title"), "type": w.get("type"),
             "panels": (w.get("metadata") or {}).get("panels")} for w in widgets]
    return fingerprint(sorted(keep, key=lambda w: str(w["oid"])))


def changes(prev: dict | None, now: dict) -> list:
    if not prev:
        return ["first run: baseline recorded"]
    labels = {"dashboard_updated": "Sisense dashboard edited", "widgets": "Sisense widgets changed",
              "dashboard_filters": "Sisense dashboard filters changed",
              "liveboard": "Liveboard TML changed"}
    return [f"{labels[k]} (was {prev.get(k)}, now {now[k]})" for k in labels if prev.get(k) != now.get(k)]


# ---------------------------------------------------------------- report


def render_html(report: dict) -> str:
    """One self-contained page: a summary row per pair, then changes, filters and tiles."""
    import html as h
    css = ("body{font:14px -apple-system,Segoe UI,Arial,sans-serif;margin:32px;color:#1d2433}"
           "table{border-collapse:collapse;margin:8px 0 24px;width:100%}"
           "td,th{border-bottom:1px solid #e3e6ec;padding:6px 8px;text-align:left;vertical-align:top}"
           "th{background:#f5f6f8}.s{font-weight:600;border-radius:4px;padding:1px 6px}"
           ".MATCH,.OK{background:#e3f4ea;color:#1b6b3a}.KNOWN,.EXCEPTION,.RESOLVED{background:#fff4d6;color:#7a5b00}"
           ".DIFF,.EXCEEDED,.ERROR,.MISMATCH,.UNMAPPED{background:#fde4e4;color:#9b1c1c}"
           ".INFO{background:#eef0f4;color:#4a5263}small{color:#6b7385}")
    def badge(s):
        return f'<span class="s {h.escape(s)}">{h.escape(s)}</span>'
    out = [f"<!doctype html><meta charset=utf-8><title>Sisense eval</title><style>{css}</style>",
           f"<h1>Sisense vs ThoughtSpot eval</h1><small>Run {h.escape(report['run_at'])}</small>",
           "<table><tr><th>Pair</th><th>Result</th><th>Tiles</th><th>Filters</th><th>Changes</th></tr>"]
    for p in report["pairs"]:
        c = Counter(t["status"] for t in p["tiles"])
        fc = Counter(f["status"] for f in p["filters"])
        out.append(f"<tr><td><a href='#{h.escape(p['name'])}'>{h.escape(p['name'])}</a></td><td>{badge('OK' if p['ok'] else 'DIFF')}</td>"
                   f"<td>{', '.join(f'{v} {k}' for k, v in sorted(c.items()))}</td>"
                   f"<td>{', '.join(f'{v} {k}' for k, v in sorted(fc.items())) or '-'}</td>"
                   f"<td>{h.escape('; '.join(p['changes']))}</td></tr>")
    out.append("</table>")
    for p in report["pairs"]:
        out.append(f"<h2 id='{h.escape(p['name'])}'>{h.escape(p['name'])}</h2>"
                   f"<small>{h.escape(p.get('dashboard_title') or '')} &middot; Liveboard {h.escape(p['liveboard'])}</small>")
        if p["filters"]:
            out.append("<h3>Filters</h3><table><tr><th></th><th>Sisense</th><th>Liveboard chip</th><th>Detail</th></tr>")
            for f in p["filters"]:
                out.append(f"<tr><td>{badge(f['status'])}</td><td>{h.escape(str(f['sisense']))}<br><small>{h.escape(f['sisense_restriction'])}</small></td>"
                           f"<td>{h.escape(str(f['chip']))}<br><small>{h.escape(f['chip_restriction'])}</small></td><td>{h.escape(f['detail'])}</td></tr>")
            out.append("</table>")
        out.append("<h3>Tiles</h3><table><tr><th></th><th>Tile</th><th>Rows S / TS</th><th>Detail</th></tr>")
        for t in p["tiles"]:
            r = t.get("result") or {}
            det = []
            if t.get("reason"):
                det.append(h.escape(t["reason"]))
            for pr in (r.get("pairs") or [])[:3]:
                det.append(f"{h.escape(' / '.join(pr['labels']) or '(total)')}: Sisense {pr['sisense']} vs ThoughtSpot {pr['thoughtspot']}")
            if r.get("projected"):
                det.append(h.escape(r["projected"]))
            for side in ("only_sisense", "only_thoughtspot"):
                if r.get(side):
                    det.append(f"{len(r[side])} rows only in {side.split('_')[1]}, e.g. {h.escape(str(r[side][0]))}")
            if r.get("capped"):
                det.append(f"{r['capped']} hit its row cap; checked as contained in the other side")
            if r.get("week_shift_days"):
                det.append(f"week labels moved {r['week_shift_days']} days to line up")
            out.append(f"<tr><td>{badge(t['status'])}</td><td>{h.escape(t['tile'])}<br><small>{h.escape(t.get('widget') or '')}</small></td>"
                       f"<td>{r.get('sisense_rows', '-')} / {r.get('thoughtspot_rows', '-')}</td><td>{'<br>'.join(det)}</td></tr>")
        out.append("</table>")
    return "".join(out)
