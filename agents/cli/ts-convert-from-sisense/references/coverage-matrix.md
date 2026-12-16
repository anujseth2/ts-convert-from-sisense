<!-- coverage-matrix last-reviewed: 2026-11-26 -->
# Coverage matrix — Sisense → ThoughtSpot

Every Sisense construct and its conversion status. Cite in the migration report. Within
Mapped: **Mapped** (deterministic) · **Approximated** (mapped with a caveat). Source of
truth for the formula rows is `tools/ts-cli/ts_cli/sisense/functions.py`
(`FUNCTION_MAP` / `UNSUPPORTED`).

## Mapped Constructs

### JAQL aggregations (simple measures, no formula)

The CLI has no code path that emits a plain JAQL `agg` as a column aggregation (BL-308; the
uncalled `AGG_MAP` was deleted with BL-447). These rows are the reading to apply by hand.

| Construct | Status | Notes |
|---|---|---|
| `sum` / `avg` / `min` / `max` | Mapped | → `SUM` / `AVERAGE` / `MIN` / `MAX` aggregation |
| `count` (Sisense = **unique/distinct**) | Mapped | → a `unique count ( [T::col] )` formula — Sisense `count` counts distinct values, not rows. Never the `COUNT_DISTINCT` column aggregation (I5): on a text or date column ThoughtSpot stores it as an attribute |
| `countduplicates` / `dupCount` (Sisense = **total**) | Mapped | → `COUNT` — exact total incl. duplicates (NOT approximate) |
| `stdev` / `var` | Mapped | → `STD_DEVIATION` / `VARIANCE` |

### JAQL formula functions (calculated columns / measures)

| Construct | Status | Notes |
|---|---|---|
| `sum` / `avg`(`average`) / `min` / `max` | Mapped | direct aggregation functions |
| `count` / `dupCount` | Mapped | `count`→`unique count` (distinct); `dupCount`→`count` (total) |
| `abs` / `round` / `ceiling` / `floor` / `power` / `sqrt` / `exp` / `mod` / `sign` | Mapped | `ceiling`→`ceil`, `power`→`pow` |
| `log` / `ln` / `log10` | Mapped | Sisense `Log` is the **natural** log → `ln`; `log10`→`log10` |
| `ddiff(d1, d2)` | Mapped | → `diff_days(d1, d2)` (day grain) |
| `stdev` / `var` / `median` | Mapped | → `stddev` / `variance` / `median` (sample variants) |
| `if(cond, a, b)` | Mapped | → ThoughtSpot `if (cond) then a else b` (nested for chained `if`) |
| `isnull` / `ifnull` | Mapped | `isnull` (not `is_null`) |
| `round(x, n)` (2-arg) | Mapped | → `round(x, 10^-n)` for a literal `n` (`2` → `0.01`, `0` → `1`, `-2` → `100`): TS's 2nd arg is a rounding **increment**, not a decimal-place count (BL-331, live-probed 2026-10-06). A non-literal `n` or a 3rd argument → NEEDS REVIEW |
| A string literal holding a quote (`O'Brien`) | Mapped | `"O'Brien"` — ThoughtSpot's double-quoted literal; a backslash is doubled; both quote kinds → `concat` of the two forms. **Fixed ts-cli 0.165.0 (BL-365):** the literal was copied as `'O''Brien'`, which ThoughtSpot reads as two quotes — a silent wrong answer (live 2026-10-07, probe record §7). `formula_text.ts_string_literal`; a Sisense literal is read SQL-standard (`''` is one quote) |
| `a * b / c` | Mapped | → `( a * b ) / c`. **Fixed ts-cli 0.165.0 (BL-365):** ThoughtSpot reads `a * b / c` as `a * ( b / c )`, and a division of two integers is fixed-point at scale 6 in Snowflake (`[n] * 4 / 3` = 3.999999). Every product under a division is bracketed (`formula_text.ts_finalize_formula`) |
| Context placeholders (`[key]` → `{dim, agg}` / nested `formula`) | Mapped | resolved to `[Column]` or `agg([Column])`; nested calcs recurse |

### Data model

| Construct | Status | Notes |
|---|---|---|
| `datasets[].schema.tables[]` → Tables | Mapped | one Table TML per **physical** table; `db_column_name` on every column. A table Sisense imported through a query (generated `tq_...` id) is read from its `importQuery`: a plain single-table select maps to that table (renamed copies become aliases, renamed columns keep their source `db_column_name`); other SQL is NEEDS REVIEW with the SQL in `import_queries/` |
| One physical table in several roles (`id` Recruiter_D as JobOwner, RecruitingManager, ...) | Mapped | one aliased `model_tables` entry per role (`name:` physical, `alias:` role); joins select the role with `with:` and name physical tables in `on:` (I19) |
| Sisense column type codes → data types | Mapped | int/bool/string/datetime/double/date/… (`_SISENSE_TYPE_CODES`) |
| `relations[]` → joins | Mapped | oid-resolved endpoints; each join runs fact (MANY) → dimension (ONE), the fact being the table with more distinct join keys (then fewer shared keys, more measures, more relations, name) — deterministic, so two facts sharing dimensions never trips I17 (BL-398); ON clause references columns by display **name** (matches the model `column_id`) |
| Composite-key relations (multi-column) | Mapped | ALL column pairs conjoined in the ON clause (`[F::a]=[D::a] AND [F::b]=[D::b]`) — no dropped pair / fan-out |
| Join cardinality | Approximated | Sisense v2 exports none → defaults `MANY_TO_ONE` and **flags the join NEEDS REVIEW** (a many-to-many bridge would fan out). An explicit `many_to_many` is **left out** and flagged NEEDS REVIEW: a Model join cannot be `MANY_TO_MANY` (14528, lint I20) |
| Custom-SQL table (`type: custom`) | Mapped | `sql_expression` carried onto the table |
| Duplicate column names | Mapped | every copy kept: the most-connected table keeps the plain name, others become `Table Name` (compared case-insensitively). Widget and filter refs are pointed at their own table's copy; a calc column's ref to a shared name is pinned to `[Table::Column]` |
| Calc column colliding with a physical column name | Mapped | formula renamed `<name> (Calc)` so the base column + its reference survive; flagged |
| Numeric column classification | Mapped | Sisense columns have no role, so a number is a MEASURE only when a widget sums/averages/min/maxes it (with that aggregation); otherwise a per-row ATTRIBUTE (a rate or price is never summed). Counts stay the widget's own `unique count`/`count` formula. With no widgets in the bundle, the old name heuristic applies and an ambiguous numeric is flagged NEEDS REVIEW |

### Widgets & dashboard

| Sisense widget | Status | ThoughtSpot target |
|---|---|---|
| `chart/column` / `chart/bar` | Mapped | `COLUMN` / `BAR` (`STACKED_*` on a stacked subtype) |
| `chart/line` / `chart/area` / `chart/pie` | Mapped | `LINE` / `AREA` / `PIE` |
| `chart/scatter` | Mapped | `SCATTER` |
| `chart/bubble` | Approximated | `SCATTER` (bubble size dropped) |
| `chart/polar` / `sunburst` / `treemap` / `chart/boxplot` | Approximated | nearest chart (`COLUMN` / `GRID_TABLE` / `TREEMAP`) |
| `indicator` | Mapped | `KPI` with `axis_configs: [{y: [<value>]}]` (a KPI without a y axis fails import with "Index: 0"); its value formula becomes an Answer formula and the untitled tile is named after it |
| `pivot` / `pivot2` with no Columns panel | Mapped | `GRID_TABLE` (a flat table already; PIVOT_TABLE refuses large unfiltered results — "too many results" — so a job- or person-level pivot did not render) |
| `pivot` / `pivot2` whose Columns dimension has a member list | Mapped | `GRID_TABLE` with one conditional measure per member and value |
| `pivot` / `pivot2` whose Columns values are not in the bundle | Approximated | `PIVOT_TABLE` kept and noted: flatten by hand if its rows are high-cardinality |
| `tablewidget` | Mapped | `GRID_TABLE`, `display_mode: TABLE_MODE` (a GRID_TABLE in CHART_MODE imports but its Liveboard tile returns "No data source found for the query", live 2026-11-26) |
| JAQL panels → roles | Mapped | Categories/x-axis→Category, Break-by→Series(color), Values/y-axis→Values, Rows/Columns→pivot axes |
| Date `level` → date bucket | Mapped | `hours/days/weeks/months/quarters/years` → `HOURLY…YEARLY` (worked example) |
| Per-attribute top/bottom N | Mapped | baked into the widget answer as `top N` |
| Widget measure formula (`count([k])`, `(sum([a]),[b])/…`) | Mapped | an Answer formula named after the widget item (was dropped as an unmapped field) |
| Measured value `(agg, [Dim])` | Mapped | `group_aggregate ( <agg>_if ( <Dim filter> , x ) , G , query_filters ( ) - { [Dim] } )` — the value's filter replaces filters on that column, as in Sisense (was copied verbatim as a tuple ThoughtSpot cannot parse) |
| Widget filter (Filters panel or a filtered item) | Mapped | search tokens; when the column also has a dashboard filter, the tile is excluded from that Liveboard filter (`excluded_visualizations`), because the widget's own filter wins in Sisense |
| Widget `metadata.ignore` (ids / dimensions / all) | Mapped | the tile is excluded from the ignored Liveboard filters (`excluded_visualizations`); `all` excludes it from every one |
| Disabled (hidden) panel item | Dropped | not part of the widget's query; converting it added hidden measures and changed a table's grain |
| Dashboard filter bar → Liveboard chips | Mapped | chip `oper` + `values`: member→`in`, exclude→`not in`, ranges→`>=`/`>`/`<=`/`<`/`=`/`between` (a `generic_filter` block is dropped by ThoughtSpot on import; cluster-verified 2026-12-03) |
| Dashboard relative-date filter (`last: {count, offset}`) | Mapped | `date_filter`: last 1 → `THIS_PERIOD`; last N (offset 0) → `LAST_N_PERIOD` N−1 + `include_current_period: true` (Sisense includes the current period, ThoughtSpot's `LAST_N_PERIOD` does not; cluster-verified 2026-12-03); offset 1 → `LAST_N_PERIOD` N. Other offsets and `next` → bare chip |
| Widget value shown as a percentage (`format.mask.percent`) | Mapped | answer column `format: PERCENTAGE` with the same decimals |
| Widget on a different Sisense data model than the bundle's | Flagged | NEEDS REVIEW, not converted (its fields would resolve against the wrong tables); convert that model's bundle and add the tile on it |
| Numeric-range dashboard filter → chip preset | Mapped | single-sided from/to→`GE`/`LE`, fromNotEqual/toNotEqual→`GT`/`LT`; two-sided keeps BOTH bounds→`BW_INC`/`BW` (incl. mixed inclusive/exclusive — never collapses to one bound); equals→`EQ` (worked example) |
| Dashboard → tabbed Liveboard | Mapped | one Liveboard; widgets become Answers |

## Unmapped Constructs (Limitations)

Flagged (needs a human; never faked) or Dropped (no ThoughtSpot equivalent). Formula rows are
the `UNSUPPORTED` set in `functions.py` — presence makes the whole formula NEEDS REVIEW with
the original Sisense expression preserved.

| Construct | Status | Notes |
|---|---|---|
| Window / ranking (`rank`, `ordering`, `rsum`, `rpsum`, `rpavg`, `prev`, `next`, `all`, `now`) | Flagged | no safe deterministic port |
| Time-intelligence period-to-date (`ytdsum`, `ytdavg`, `mtdsum`, `qtdsum`, `wtdsum`, …) | Flagged | rebuild manually (reference-date / cumulative pattern) |
| Time-intelligence prior-period (`pastday`, `pastweek`, `pastmonth`, `pastquarter`, `pastyear`) | Flagged | genuine manual rebuild |
| Growth / diff (`growth`, `growthrate`, `diffpastyear`, `ydiff`, `qdiff`, `mdiff`, …) | Flagged | `ddiff` is the one exception → `diff_days` |
| Population / advanced statistics (`stdevp`, `varp`, `mode`, `largest`, `smallest`, `percentile`, `quartile`, `correl`, `covar`, `slope`) | Flagged | no confident TML 1:1 (sample `stdev`/`var`/`median` DO map) |
| R integration (`rdouble`, `rint`) | Flagged | no equivalent |
| Unknown function / unresolvable `[key]` placeholder | Flagged | NEEDS REVIEW, original expression kept |
| `case(...)` | Flagged | multi-branch conditional has no safe 1:1 — NEEDS REVIEW, rebuild as nested `if` manually (never emitted as invalid syntax) |
| `if(...)` with ≠ 3 args | Flagged | ThoughtSpot `if/then/else` needs exactly `(cond, then, else)` |
| `round(x, n)` 2-arg, non-literal `n` | Flagged | NEEDS REVIEW — a field-driven digit count has no ThoughtSpot increment form (BL-331). Until 2026-10-06 every 2-arg `round` was emitted verbatim as Approximated, which imported cleanly and returned nearest-`n` (`round(x, 0)` = NULL) |
| Two-sided range with mixed inclusive/exclusive bounds | Partial | both bounds retained via `BW_INC`/`BW`; exact boundary inclusivity is approximate (verify live — open-item #5) |
| Measure-range dashboard filter (filter on a formula/measure not exposed as a column) | Dropped | dropped when the column is not on the model |
| Cyclic date parts (day-of-week, month-of-year as a `level`) | Dropped | no clean date-bucket equivalent |
| `richtexteditor` / text widget | Dropped | not a data visual — no Answer emitted |
| Measured value or widget filter with a member list on a date column, a relative-date or ranking filter | Flagged | NEEDS REVIEW: no condition form (the measure is left out of the tile, the note names the filter) |
| Live Sisense REST fetch | Mapped | `ts sisense fetch` (dashboard, widgets, data model); a saved bundle still works |
