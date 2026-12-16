---
name: ts-convert-from-sisense
description: Convert or import a Sisense dashboard into ThoughtSpot — connects to Sisense and ThoughtSpot, fetches the dashboard, widgets and data model (or reads a saved bundle JSON), generates Table + Model TML and Answers/tabbed Liveboard, translates JAQL (aggregations + the deterministic formula subset), fits tables to the warehouse, imports, and compares the numbers with Sisense. Direction is always Sisense → ThoughtSpot. Not for ThoughtSpot → Sisense.
metadata:
  category: Conversion
  platform: Sisense
  coverage: "references/coverage-matrix.md"
  summary: "Fetch a Sisense dashboard (or read a saved bundle) and convert it into ThoughtSpot Table + Model TMLs and Answers/tabbed Liveboard, translating JAQL aggregations and the deterministic formula subset"
---

# Sisense Dashboard → ThoughtSpot

Converts a Sisense dashboard into ThoughtSpot objects through the `ts sisense` CLI: connect
to both systems → fetch the dashboard, widgets and data model from Sisense → build Table +
Model TML → fit the tables to the warehouse → build Answers and one tabbed Liveboard →
validate and import → compare the numbers with Sisense. Anything it cannot faithfully
translate is flagged for a human in the migration report (`mapping.json`), never silently
downgraded.

**Connect first, every run.** Before anything else, check both connections (Step 0) and walk
the user through any that is missing. Never ask for a password, token or secret in the chat:
the user stores credentials in the OS keychain with a command they run in their own terminal.
A saved bundle JSON (`{dashboard, widgets, datamodel}`) still works when Sisense cannot be
reached; then skip the fetch.

Ask one question at a time for **dependent** decisions (where the next depends on the answer);
**batch independent** questions into a single prompt to keep the migration fast.

## References

| File | Purpose |
|---|---|
| [../../shared/mappings/sisense/sisense-formula-translation.md](../../shared/mappings/sisense/sisense-formula-translation.md) | JAQL → ThoughtSpot formula and function mapping |
| [../../shared/schemas/thoughtspot-model-tml.md](../../shared/schemas/thoughtspot-model-tml.md) | Model TML structure + critical invariants |
| [../../shared/schemas/thoughtspot-table-tml.md](../../shared/schemas/thoughtspot-table-tml.md) | Table TML structure |
| [../../shared/schemas/thoughtspot-answer-tml.md](../../shared/schemas/thoughtspot-answer-tml.md) | Answer/visualization TML structure |
| [../../shared/schemas/thoughtspot-liveboard-tml.md](../../shared/schemas/thoughtspot-liveboard-tml.md) | Liveboard TML structure |
| [../../shared/schemas/thoughtspot-chart-types.md](../../shared/schemas/thoughtspot-chart-types.md) | Verified `answer.chart.type` enum |
| [../../shared/worked-examples/sisense/numeric-range-filter-to-chip.md](../../shared/worked-examples/sisense/numeric-range-filter-to-chip.md) | Dashboard numeric-range filter → Liveboard filter chip preset |
| [../../shared/worked-examples/sisense/date-bucket-granularity.md](../../shared/worked-examples/sisense/date-bucket-granularity.md) | Sisense date `level` → ThoughtSpot date bucket |
| [../ts-profile-thoughtspot/SKILL.md](../ts-profile-thoughtspot/SKILL.md) | ThoughtSpot auth setup |
| [references/coverage-matrix.md](references/coverage-matrix.md) | Mapped/unmapped JAQL + widget construct matrix |
| [references/open-items.md](references/open-items.md) | Known quirks / unverified items |
| [references/post-conversion-checklist.md](references/post-conversion-checklist.md) | **Step 5.** The work after conversion: source completeness, duplicates, cube business rules, formulas, dates, filters, Sisense artifacts, deploy; what stays manual |
| [references/validate-against-sisense.md](references/validate-against-sisense.md) | **Step 6.** Compare the numbers with Sisense through JAQL (`ts sisense compare`) |
| [references/dashboard-eval.md](references/dashboard-eval.md) | **Optional, on demand.** Check whole Liveboards against their live Sisense dashboards (`ts sisense eval`): changes, filter chips, every tile, known differences |

## Prerequisites

- `ts` CLI installed (see the repo README).
- A Sisense user whose API token can see the dashboards. Reading a data model's schema may
  need a data designer or admin; `ts sisense fetch` says so if Sisense refuses.
- The source tables already exist in a warehouse and a ThoughtSpot connection exposes them.
  This skill creates ThoughtSpot *logical* objects (Table, Model, Answers, Liveboard) over
  existing physical tables; it does not load data.

## Workflow

### Step 0 — Connect to ThoughtSpot and Sisense
Check both, then set up whichever is missing. Ask for the Sisense URL and a name for the
connection in one question; never ask for the token itself.

**ThoughtSpot:** `ts profiles list`. If there is no working profile, run
`/ts-profile-thoughtspot` and come back.

**Sisense:**
```bash
ts sisense status                      # ok + dashboards visible, or how to connect
ts sisense connect --name "<name>" --url https://<company>.sisense.com
```
`connect` saves the profile (name and URL only) and prints `store_token_command`. Show the
user that command and ask them to run it in their own terminal with `VALUE` replaced by their
Sisense API token (Sisense: avatar menu > REST API, or ask a Sisense admin for one). Then run
`ts sisense status` again; it prints how many dashboards the token sees. Use
`--sisense-profile <name>` on later commands when there is more than one Sisense profile.

### Step 0b — Pick and fetch the dashboard
```bash
ts sisense dashboards [--search <text>]          # oid, title, data model
ts sisense fetch --dashboard <oid or dashboard URL> --out <name>.bundle.json
```
Let the user pick from the list (or paste a dashboard URL). `fetch` writes the bundle the
next steps read and reports widgets that read a different data model: those need that
model's dashboard converted too. Then parse it:
```bash
ts sisense parse --input <bundle.json> --output /tmp/sisense_inv.json
```
Emits tables, columns, relations plus a best-effort parse of widgets and dashboard filters.
Read the `warnings` (the parser flags what it could not confidently read rather than guessing).

### Step 1 — Build the model

> **MANDATORY (I7) — before classifying any JAQL formula as untranslatable, open
> [`../../shared/mappings/sisense/sisense-formula-translation.md`](../../shared/mappings/sisense/sisense-formula-translation.md)
> and check its "Aggregations — plain JAQL `agg`" table, its `FUNCTION_MAP` function table, and the
> Approximated table. Do not decide from syntax alone.**
> See `../../shared/schemas/ts-model-conversion-invariants.md` (I7).

```bash
ts sisense build-model --input <bundle.json> --connection "<TS connection>" \
  --database <DATABASE> --schema <SCHEMA> --model-name "<Model name>" --out out/ \
  [--join-type LEFT_OUTER] [--lower-db-table] [--db-column-case as-is|upper|lower] \
  [--overrides overrides.json]
```
Emits Table TMLs + Model TML + `mapping.json`. Every join runs from the fact (MANY) side to
the dimension (ONE) side — the side carrying more distinct join keys is the fact, then fewer
shared keys, more measures, more relations, and table name — and carries the relation's
cardinality (default MANY_TO_ONE). The same bundle always yields the same join graph. Plain JAQL aggregations map via the aggregation map
(`sum`→SUM, `avg`→AVERAGE, …); calculated-column formulas translate through the deterministic
JAQL subset. Window / time-intelligence / population-stats / R are flagged NEEDS REVIEW —
never faked. `--lower-db-table` lowercases `db_table` for Databricks (folds unquoted names).
`--db-column-case upper` upper-cases `db_column_name` for warehouses that store column names
in upper case (Snowflake loads usually do; table names keep their case).

A table Sisense imported through SQL (`configOptions.importQuery` in the bundle's datamodel)
is read from that SQL. A plain select from one table (`SELECT * FROM dwh.Company_D`, or a
column list) points the Table TML at that table, so a renamed copy (`JobCompany_D`) becomes an
alias of `Company_D`, and a renamed column keeps its source name as `db_column_name`. Any
other SQL (joins, WHERE, GROUP BY, UNION, CTEs, functions) builds a result no warehouse table
holds: the table is flagged NEEDS REVIEW in `mapping.json` and its SQL is written to
`out/import_queries/<table>.sql`. Create a warehouse view with that name from the SQL
(translated from the Sisense source's dialect) before importing.
Read `mapping.json`.

### Step 2 — Fit to the warehouse, validate & import the model
Sisense reports column names and types from its own source, not the warehouse ThoughtSpot
reads: a Sisense boolean is often a VARCHAR or NUMBER column there, and names may differ in
case. Fit the Table TML to the real columns first (reads the connection, creates nothing):
```bash
ts sisense fit-warehouse --dir out/ --profile <name> [--auth-type KEY_PAIR]
```
Each column takes the warehouse's name and data type, a measure on a non-numeric column becomes
an attribute, and a table name that differs only in case takes the warehouse spelling. Tables
and columns the warehouse lacks are listed (and in `out/warehouse_fit.json`), never dropped:
a missing table is usually one flagged for a view in Step 1; a missing column on a real table
is a gap between Sisense's source and the warehouse to settle with the data owner. `--auth-type`
is the connection's authentication type; by default each is tried until one answers.

Lint locally first (structural invariants the server accepts silently), then import:
```bash
ts tml lint --dir out/ --pattern '*.tml'
ts tml import --dir out/ --pattern '*.table.tml' --pattern '*.model.tml' --order tableau \
  --policy ALL_OR_NONE --profile <name>
```
`--order tableau` imports tables before the model. `--pattern` keeps `mapping.json` out:
`--dir` alone reads every `.json` file in `out/` as a document, and under `ALL_OR_NONE` one
document that is not TML would put the whole import at risk. If the engine rejects a formula, drop it
(and any column that depends on it) and re-import — what lands is guaranteed to work, and the
report records what was pruned.

### Step 3 — Build the liveboard
```bash
ts sisense build-liveboard --input <bundle.json> --model-name "<Model name>" --out out/ \
  [--model-fqn <model-guid>] [--report-name "<Liveboard name>"] \
  [--connection "<TS connection>"] [--database <DATABASE>] [--schema <SCHEMA>] \
  [--join-type LEFT_OUTER] [--lower-db-table] [--overrides overrides.json]
```
Widgets become Answers on the tabbed Liveboard: the Sisense widget type picks the chart
(`chart/column`→COLUMN, `indicator`→KPI with a y axis, `tablewidget`→GRID_TABLE, …); JAQL
panels map to roles (Categories→x, Break-by→color, Values→y); a date `level` becomes a
matching date bucket (`months`→MONTHLY) so it sorts chronologically; a per-attribute top-N is
baked into the widget answer; hidden (`disabled`) panel items are left out. The dashboard
filter bar becomes cross-viz Liveboard filter chips, written as the chip's own `oper` +
`values` (member→`in`, exclude→`not in`, numeric range→`>=`/`>`/`<=`/`<`/`=`/`between` — a
`generic_filter` block imports but ThoughtSpot drops it; see the worked example; a relative date becomes a
`date_filter`: last 1 → `THIS_PERIOD`, last N → `LAST_N_PERIOD` N−1 with
`include_current_period: true`, because Sisense counts the current period and ThoughtSpot's
`LAST_N_PERIOD` does not). A widget measure Sisense shows as a percentage gets a `PERCENTAGE`
format with the same decimals. A widget that reads a different Sisense data model than the
bundle's is not converted and is flagged NEEDS REVIEW: convert that model too.

Widget measures become **Answer formulas** (rules in the mapping doc, "Widget measures →
Answer formulas"):
- a **measured value** `(count([id]), [Status])` → `group_aggregate ( unique_count_if (
  [Status] = 'HIRED' , [id] ) , … , query_filters ( ) - { [Status] } )`: its own filter
  replaces any filter on that column, as in Sisense;
- a **widget filter** always goes into the tile's search. When its column also has a dashboard
  filter, the tile is listed in that Liveboard filter's `excluded_visualizations`, because in
  Sisense the widget's own filter wins on its column;
- **`metadata.ignore`** (dashboard filters the widget does not take) excludes the tile from those
  Liveboard filters, and `ignore.all` from every one (`excluded_visualizations`). Folding a
  filter into the measure instead would not restrict the rows: a grouped tile would list the
  other groups at 0;
- a **pivot** with no Columns panel, or whose Columns dimension has a member list, is emitted as
  a flat GRID_TABLE (one conditional measure per member): PIVOT_TABLE refuses a large unfiltered
  result. A pivot whose column values are unknown is kept and noted — flatten it by hand if its
  rows are high-cardinality.

### When a Sisense table becomes a hand-written SQL view
The CLI does not emit SQL views. When you rebuild a Sisense custom table or cube as a
ThoughtSpot SQL view that `UNION`s timestamp columns from several sources, cast every
timestamp branch to one type — on Snowflake `::TIMESTAMP_NTZ`: a union mixing NTZ with TZ/LTZ
columns fails there (open-item #7).

Each Answer is emitted via the shared emitter's `build_answer` using the Sisense-resolved
chart type directly, so the widget-type mapping wins and the Approximated / NEEDS REVIEW
signal survives into the report (a widget that can't be mapped is flagged, never silently
downgraded). Lint, then import the emitted TML:
```bash
ts tml lint --dir out/ --pattern '*.tml'                 # now includes the liveboard
ts tml import --dir out/ --pattern '*.tml' --order tableau --policy ALL_OR_NONE --profile <name>
ts tml verify-render <liveboard-guid> --profile <name>    # post-import gate; exit 1 = broken board
```

> **Why lint again here.** Step 2's lint runs before the liveboard is emitted, so it
> cannot see the tile — the same ordering gap found in the Qlik skill (audit finding
> 17.3). This converter routes through the shared `build_answer`, which already sets
> `axis_configs`, so nothing is expected to fire; the gate is here so a future change to
> the shared emitter cannot ship blank boards unnoticed.

### Step 4 — Migration report
`mapping.json` accounts for every table, measure, and widget with a status (Migrated /
Approximated / NEEDS REVIEW / Skipped), plus `warnings`. Hand it to the user as the
deliverable, calling out every NEEDS REVIEW row (window/time-intelligence formulas, unknown
widgets, unresolved fields) for manual rebuild.

### Step 5 — Post-conversion checklist
Work through [references/post-conversion-checklist.md](references/post-conversion-checklist.md)
with the user. It covers what the converter cannot know: whether the source tables are
complete, duplicate rows, business rules buried in the cube SQL, formula and date pitfalls,
filter behavior, Sisense numbers that are artifacts, and deployment across orgs. Its last
section states what stays manual.

### Step 6 — Validate against Sisense
A dashboard is not done until its numbers match Sisense. Follow
[references/validate-against-sisense.md](references/validate-against-sisense.md): write a
checks file (headline total, each measure by its main dimension, a month over time, a detail
slice, every self-filtered measure) and run `ts sisense compare`. Explain or fix every
difference before handing over.

### Tell the user about the dashboard eval (optional, on demand)
Once a Liveboard is imported, tell the user, in one or two sentences, that an optional eval
exists and that it only runs when they ask for it: `ts sisense eval` checks whole Liveboards
against their live Sisense dashboards, reports what changed in Sisense since the last run,
whether every Sisense dashboard filter has a matching chip, and every tile against its
widget, with known differences allowed once their cause is shown. Offer to write the config
([references/dashboard-eval.md](references/dashboard-eval.md)) and run it. Do not run it
without the user's go-ahead, and do not run it as part of the conversion.

---

## Changelog

| Version | Date | Summary |
|---|---|---|
| 1.5.1 | 2026-12-16 | **Widget filters restrict the rows again.** A widget filter on a column that also had a dashboard filter was moved inside the measure, and `metadata.ignore` wrapped every measure in `group_aggregate`. A measure condition does not restrict the rows, so a grouped tile listed the other groups at 0. Every widget filter now stays in the tile's search, and the tile is listed in the matching Liveboard filters' `excluded_visualizations` (every one for `ignore.all`). `group_aggregate` is kept for measured values, and a measured value inside a nested formula takes the widget's grouping. A filter value holding a quote (no search form) becomes a measure condition on a single-value widget and is flagged NEEDS REVIEW on a grouped one. Re-run `build-liveboard` on Liveboards converted with 1.1.0 to 1.5.0 |
| 1.5.0 | 2026-12-06 | **Optional dashboard eval.** New `ts sisense eval` checks whole Liveboards against their live Sisense dashboards, on demand only: changes since the last run (dashboard edits, widgets, filters, Liveboard TML), whether every restricting Sisense dashboard filter has a matching Liveboard chip and the reverse (columns found through the Model and Table TML), and every tile against its widget's own query, with listed known differences allowed within a direction and size. Handles column order, epoch vs ISO dates, label padding, `N\A`, Sisense week labels, row caps and tab sets. Writes a JSON and an HTML report and exits 1 on failure. The skill now tells the user the eval exists after import and runs it only when asked. Run against 11 production dashboards of a real deployment: it reproduced the earlier hand comparisons, caught Sisense dashboards edited after conversion (a new dashboard filter on three of them), and failed as expected when a known difference was removed. |
| 1.4.0 | 2026-12-04 | **Connects to Sisense and ThoughtSpot.** The skill starts by checking both connections and walking the user through any that is missing (credentials go to the OS keychain, never the chat). New `ts sisense connect`, `status`, `dashboards` and `fetch` pull the dashboard, widgets and data model straight from Sisense, so no hand-captured bundle is needed; `compare` reads the Sisense profile. Verified against a production Sisense server. |
| 1.3.0 | 2026-12-04 | **Import queries and column case (found by running every production dashboard of a real deployment).** A table imported through SQL was pointed at its cube name, so a renamed copy (`JobCompany_D`, really `Company_D`) pointed at a table that does not exist, and a table built by a join pointed at a table without its columns. The import SQL is now read: a plain single-table select maps to that table, anything else is flagged with its SQL written to `import_queries/`. New `ts sisense fit-warehouse` reads the real column names and types from the connection, so a Sisense boolean stored as VARCHAR in the warehouse no longer fails the import; `--db-column-case` covers the case without a cluster. |
| 1.2.0 | 2026-12-03 | **Post-conversion work is part of the skill.** New Step 5 checklist and Step 6 validation against Sisense, with a `ts sisense compare` command that runs the same question as JAQL and as a ThoughtSpot search and diffs every value. Dashboard filter presets are kept: chips were written as `generic_filter`, which ThoughtSpot drops on import, so member/exclude/range chips opened unfiltered; they now use the chip's own `oper` + `values`. Relative-date dashboard filters become date chips that include the current period, as Sisense does (ThoughtSpot's `LAST_N_PERIOD` excludes it; verified on a cluster). Widget measures Sisense shows as percentages get a `PERCENTAGE` format. A widget on a different Sisense data model is flagged instead of converted against the wrong tables |
| 1.1.1 | 2026-12-02 | **Real cube fixes (first customer run).** A table imported through a query was named by its generated `tq_...` id, so import failed; the table's name is now the physical table. One physical table playing several roles merged into one table with ambiguous joins; each role is now an aliased model table. A column name several tables share kept only one copy, so a widget could read another table's column; every copy is kept (`Table Name`, compared case-insensitively) and widget/filter refs point at their own table. Numeric columns were SUM measures by default, so rates were added up; a number is now a measure only when a widget aggregates it. Verified by import and data read-back on a cluster (Databricks: use `--lower-db-table`) |
| 1.1.0 | 2026-11-26 | **Widget measures reach ThoughtSpot (ts-cli 0.225.0).** A widget's formula measures were reported as unmapped and the tile dropped, so a Sisense indicator never converted; they are now Answer formulas. A measured value `(agg, [Dim])` was copied verbatim as a tuple ThoughtSpot cannot parse and marked Migrated; it is now `group_aggregate` over a conditional aggregate that drops query filters on `[Dim]`. Widget filters reach the search, or fold into the measures when the column also has a Liveboard filter; `metadata.ignore` maps to `group_aggregate` filter sets; indicators are KPI tiles with a y axis; pivots without a Columns panel, or with a member list on it, are flat `TABLE_MODE` grids; hidden panel items are dropped. Verified by import and data read-back on a cluster (open-item #6). New guidance for SQL views that union timestamps (open-item #7) |
| 1.0.8 | 2026-11-08 | **The aggregation table no longer maps `count` to `COUNT_DISTINCT` (BL-447).** Sisense `count` is a distinct count; the mapping doc and coverage matrix now give the `unique count` formula, as invariant I5 requires. The uncalled `AGG_MAP` / `translate_agg` behind that row was deleted; no Model output changes |
| 1.0.7 | 2026-11-08 | **Lint and import read TML only (BL-545).** Steps 2 and 3 read `--dir out/` with no filter, which also reads `mapping.json` as a document, so the `ALL_OR_NONE` import sent it to ThoughtSpot beside the Tables and Model. Both steps now add `--pattern`: Step 2 imports `*.table.tml` and `*.model.tml`, Step 3 imports every `*.tml` (Tables, Model, Liveboard and its Answers) |
| 1.0.6 | 2026-11-04 | **Calculated-column formulas are surfaced again, and declare an aggregation.** A migrated calc column's formula was emitted with no `columns[]` entry binding it (the name-collision pass dropped the formula's own column with the physical one it replaces), so it never appeared in the Model; its column is now kept, and a MEASURE one carries `aggregation:` (BL-509). |
| 1.0.5 | 2026-10-22 | **An explicit many-to-many relation is no longer emitted as a join (BL-397).** ThoughtSpot rejects a `MANY_TO_MANY` Model join at import (error 14528), so it is left out and flagged NEEDS REVIEW, pointing at a warehouse bridge table. Sisense v2 bundles rarely carry cardinality; the default case is unchanged. |
| 1.0.4 | 2026-10-21 | **Join direction is deterministic and fact → dimension (ts-cli v0.179.0, BL-398).** The source side of each join was picked by a sort over a set, so on tied connection counts the join graph varied run to run and two facts sharing dimensions could fail `ts tml lint` I17. Tables are now ranked once (distinct join keys, shared keys, measures, connections, name). Coverage matrix updated |
| 1.0.3 | 2026-10-07 | **Quote-bearing literals and `a * b / c` are exact (ts-cli v0.165.0, BL-365).** A literal with a quote is emitted double-quoted (read SQL-standard: `''` is one quote), a backslash doubled, and every product under a division bracketed |
| 1.0.2 | 2026-10-06 | **2-arg `round` no longer imports as a wrong number (ts-cli v0.156.0, BL-331).** It was emitted verbatim and marked Approximated, but Approximated still imports: `round(x, 0)` was NULL on every row and `round(x, 2)` rounded to the nearest 2. A literal decimal count now converts to ThoughtSpot's increment (`2` → `0.01`) and is Migrated; a non-literal one is NEEDS REVIEW. Coverage matrix updated |
| 1.0.1 | 2026-09-22 | **I7 untranslatable gate added.** Step 1 flagged JAQL formulas NEEDS REVIEW with no instruction to open [sisense-formula-translation.md](../../shared/mappings/sisense/sisense-formula-translation.md) first. Now gated by `check_i7_gate.py`, which requires the literal `MANDATORY (I7)` marker in a blockquote citing this skill's own dialect mapping and the invariants doc (2026-09-22 audit finding 9.3). |
| 1.0.0 | 2026-07-17 | Initial release — `ts sisense` parse / build-model / build-liveboard |
