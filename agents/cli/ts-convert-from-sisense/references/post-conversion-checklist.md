# Post-conversion checklist

The converter handles the mechanical part of a Sisense dashboard: tables, joins, model
columns, widget measures and filters, and the Liveboard. What it cannot know is how the
source data behaves and what each number is meant to say. This checklist is the work that
follows a conversion, in the order to do it. Every item came from migrating real
production dashboards, and each says how to spot it and what to do.

Run [validate-against-sisense.md](validate-against-sisense.md) after the checklist. A
dashboard is done when its numbers match Sisense, not when it imports.

## 1. Read the build output first

- `mapping.json` lists every table, join and measure with a status. Fix every
  **NEEDS REVIEW** row or record why it stays. The build summary's `needs_review` counts
  are the same rows.
- The Liveboard build reports each widget. A widget marked NEEDS REVIEW is either partly
  converted (the note says which field or filter) or held back on purpose. A widget that
  reads a different Sisense data model is not converted at all: convert that model's
  bundle and add the tile on its model.
- A relative-date filter Sisense applies inside one widget (not on the dashboard) is
  flagged "widget filter not applied". Add it by hand (section 6).

## 2. Check that the source tables are complete

The converter points each table at the warehouse table Sisense read. Before anything
else, confirm the warehouse copy holds what Sisense sees.

- Count rows per tenant and per month in ThoughtSpot and in Sisense (JAQL, see the
  validation guide). A gap concentrated in some years, tenants or recent days means the
  warehouse table is incomplete or behind, not that the conversion is wrong.
- If a warehouse table is incomplete and a complete copy exists elsewhere (for example an
  application-database replica), build that model on the complete copy and keep the
  warehouse tables only for lookups they hold correctly. Record the choice in the model
  description.
- A replica loaded once is a snapshot: everything after its load date is missing. Check the
  newest timestamp in each source table and ask the data owner for ongoing sync.

## 3. Check row grain and duplicates

- **Duplicate rows per entity.** Some dimension tables hold more than one row per
  candidate, job or user (stale copies with the same id). Counts that use `unique count`
  are unaffected; sums and row counts are not. Find them by comparing `count` with
  `unique count` of the entity id. Dedupe with a model formula that keeps the latest row,
  for example
  `if ( isnull ( group_max ( [T::Updated Date] , [T::Entity Id] ) ) or [T::Updated Date] = group_max ( [T::Updated Date] , [T::Entity Id] ) ) then 'yes' else 'no'`,
  and filter the count tiles on it. Do not put that filter on the whole model: it breaks
  list (`listagg`) formulas.
- **Fan-out through a join.** A join to a table with several rows per key (roles, mappings)
  multiplies the fact rows. Sisense `count` is a distinct count, and the converter writes
  `unique count`, which absorbs the fan-out. A converted `sum` does not: check any sum
  measure whose query includes such a join.

## 4. Find the business rules Sisense applies in its data model

A Sisense cube often filters rows in its own SQL, and the dashboard silently inherits it.
The real SQL of each cube table is in the admin datamodel export
(`/api/v2/datamodels/{oid}/schema` -> `datasets[].schema.tables[].configOptions.importQuery`).
The converter already reads it: a plain single-table select becomes that table, and every
other query is flagged NEEDS REVIEW with its SQL in `import_queries/`. Build a warehouse view
for each flagged table, translating the SQL from the Sisense source's dialect (MySQL
`GROUP_CONCAT`, `SUBSTRING_INDEX`, `UNIX_TIMESTAMP` and `WITH RECURSIVE` splits all need
rewriting). Read the SQL of every table the dashboard uses and carry each rule into the model:

- **Row filters** such as `WHERE IsTemplate = false`, `Status != '00'` or
  `Enabled = '01'`. Add them as model filters or as filters on the tiles that need them.
  A filter only some dashboards need belongs on the tiles, not the model.
- **Role or membership rules** such as recruiters limited to users holding the Recruiter
  role. Model these as joins (fact -> user-role bridge -> role) plus a model filter on the
  role name, declared MANY_TO_ONE so unique counts absorb the fan-out.
- **Placeholder rows** (an "unknown" recruiter per company, system or bot accounts).
  Sisense usually drops them through one of the rules above. Find the rule rather than
  excluding names one by one.
- **One value per entity from a GROUP BY.** A MySQL `GROUP BY` that selects a
  non-aggregated column returns one arbitrary row per group, in practice the first one.
  Reproduce it with a SQL view using `MIN_BY(column, id)` and say so in the column
  description.

## 5. Formulas and measures

- **Measured values** `(agg([x]), [Dim])` become
  `group_aggregate ( agg_if ( cond , [x] ) , query_groups ( ) , query_filters ( ) - { [Dim] } )`
  because the value's own filter replaces any filter on that column. The converter does
  this; check the numbers with a filter on `[Dim]` applied.
- **Tiles that ignore dashboard filters, or have their own filter on a filtered column,**
  are excluded from those Liveboard filters (`excluded_visualizations` on the filter). The
  converter does this from `metadata.ignore` and the widget filters. Check that a grouped
  tile shows only its own groups.
- **Model formulas** reference columns as `[Table::Column]`, never by Model display name.
  Answer formulas use display names.
- **Integer division.** `count / count` returns an integer (often 0). Write
  `100.0 * a / b` or `to_double ( a ) / b`. A formula's type is fixed when first imported:
  if it came in as an integer, give the fixed formula a new id.
- **Running totals.** `cumulative_sum ( measure , [Date] )` accumulates only when the
  query has no `group_max`-based filter and the date in the formula is the same column and
  grain as the axis. For a monthly running total, add a model column
  `start_of_month ( [T::Date] )`, put it on the axis and accumulate over it.
- **Nested group aggregates** (`sum ( group_max ( ... ) )`) are rejected. A row-level
  `sum ( if ( ... group_max ( ... ) ... ) then x else 0 )` works.
- **String functions** missing in ThoughtSpot (`trim`, `ltrim`) go through
  `sql_string_op ( "ltrim({0})" , [col] )`.

## 6. Dates

- **Relative dates.** Sisense "last N months" includes the current month. ThoughtSpot's
  `LAST_N_PERIOD` does not. The converter writes dashboard filters correctly
  (last 1 -> `THIS_PERIOD`; last N -> `LAST_N_PERIOD` N-1 with
  `include_current_period: true`). Inside a widget, add an Answer formula and filter on it:
  `if ( ( year ( today ( ) ) * 12 + month_number ( today ( ) ) ) - ( year ( [Date] ) * 12 + month_number ( [Date] ) ) < 6 ) then 'yes' else 'no'`.
- **Date columns in lists** are bucketed by day (`[Date].daily`), as Sisense shows them.
  A plain date column in a search defaults to monthly.
- **Union views over timestamps.** Cast every branch to one type (`::TIMESTAMP_NTZ` on
  Snowflake); mixed timestamp types fail the UNION.

## 7. Filters and the Liveboard

- **A Liveboard filter on a column replaces a tile's own filter on that column.** A tile
  that must keep its own condition (Published Jobs under a Job Status filter) needs a
  conditional measure instead. The converter folds widget filters into measures when the
  dashboard filters the same column.
- **Filter values are case-insensitive** in ThoughtSpot. "ACME" also matches
  "Acme". If both exist as different entities, filter on an id or code.
- **A Liveboard over two models** needs model-qualified filter columns
  (`"Model Name::Column"`), or the import fails with "Multiple columns with name".
- **High-cardinality pivots** fail unfiltered ("too many results"). The converter flattens
  pivots without a Columns panel into tables; for others, add a default filter or flatten
  them into one conditional measure per column value.
- **KPI tiles** need height 3 or more to show the value.

## 8. Sisense behaviors to flag, not copy

Some Sisense numbers are artifacts of how the cube is built. Match them only when the
business relies on them; otherwise build the correct number and note the difference on
the tile and in the handover.

- A table linked to the rest of the cube only through a shared date dimension: filters on
  other tables reach it through exact datetime matches, so filtered numbers are not
  meaningful.
- A date dimension built from only some date columns: a date filter drops rows whose date
  is not in it.
- Widget columns whose filters match no rows and always show 0.

## 9. Deploy

- Every converted object carries an `obj_id`. Move content between orgs or clusters with
  TML export and import (`--policy ALL_OR_NONE`, synchronous import): objects match by
  `obj_id`, so re-importing updates instead of duplicating.
- Before importing a table into an org that may already hold it, search for it by name.
  Importing a table whose database, schema and table match an existing one updates that
  object.
- On Databricks, build with `--lower-db-table`. On Snowflake, check how column names are
  stored and build with `--db-column-case upper` when they are upper case.
- Sisense column types come from its own source, not the warehouse. A Sisense boolean is often
  a number or text column in the warehouse ("DataType BOOL does not match CDW DataType" on
  import). `ts sisense fit-warehouse` sets every column to the warehouse's name and type; run
  it after each build.

## What stays manual

The converter does not decide which source tables to trust, find business rules buried in
cube SQL, dedupe source rows, or judge whether a Sisense number is an artifact. Sections
2, 3, 4 and 8 are that work, and section 6's widget-level relative dates are written by
hand. Everything else in this list is either automated or a check that the automation did
the right thing.
