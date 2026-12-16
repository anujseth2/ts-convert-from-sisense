# ts-convert-from-sisense

Converts a Sisense dashboard into ThoughtSpot. It connects to Sisense and ThoughtSpot, fetches
the dashboard, its widgets and data model (or reads a saved bundle JSON), and writes Table and
Model TML, one Answer per widget and a tabbed Liveboard, then lints and imports them into
ThoughtSpot and compares the numbers with Sisense.

**Version 1.5.1.** New since 1.2.0:

- **1.5.1** Fix: a widget filter on a column that also has a dashboard filter now stays in
  the tile's search, and the tile is excluded from that Liveboard filter. Before, the filter
  went inside the measure, so a grouped tile listed the other groups at 0. Widgets that
  ignore dashboard filters are excluded from them the same way. Re-run `build-liveboard`
  on converted dashboards to pick this up.
- **1.5.0** Optional, on-demand dashboard eval: `ts sisense eval` checks whole Liveboards
  against their live Sisense dashboards (changes since the last run, filter chips, every
  tile, known differences) and writes an HTML report. It runs only when you start it.
- **1.4.0** The skill connects to Sisense and ThoughtSpot at the start of every run and
  fetches dashboards straight from Sisense (`ts sisense connect`, `status`, `dashboards`,
  `fetch`). No hand-captured bundle is needed.
- **1.3.0** Tables Sisense imported through SQL are read from that SQL, so renamed copies
  point at the real table and joined tables are flagged with their SQL for a view.
  `ts sisense fit-warehouse` sets every column to the warehouse's real name and type, and
  `--db-column-case upper` handles upper-case Snowflake columns.

Release notes for every version are on the
[releases page](https://github.com/anujseth2/ts-convert-from-sisense/releases), and the full
changelog is at the end of `agents/cli/ts-convert-from-sisense/SKILL.md`.

The conversion handles JAQL aggregations and the deterministic formula subset. On top of
that, it includes:

- **Indicators become KPI tiles.** Each one has a y axis, which ThoughtSpot requires.
- **Measured values like `(count([id]), [Status])` become `group_aggregate` over a
  conditional aggregate.** The value's own filter replaces any filter on that column, the
  same way it works in Sisense.
- **Widget filters go into the Answer search.** When the column also has a dashboard filter,
  the tile is excluded from that Liveboard filter (`excluded_visualizations`), because in
  Sisense the widget's own filter wins.
- **`metadata.ignore` is honored.** The tile is excluded from the Liveboard filters it
  ignores, or from every one for `ignore.all`.
- **Pivots with no Columns panel become flat tables,** and so do pivots with a member list
  on the Columns dimension. These are GRID_TABLE tiles in `TABLE_MODE`, with one conditional
  measure per member.
- **Hidden (disabled) widget items are dropped.**
- **Real table names and table roles.** A table Sisense imported through a query (a
  generated `tq_...` id) is read from its SQL: a plain select from one table maps to that
  table, and other SQL is flagged with the query written out so a view can be built from it.
  A table used in several roles
  (Recruiter_D as JobOwner and RecruitingManager) becomes one aliased model table per role.
- **Every copy of a shared column name is kept.** The most-connected table keeps "Name";
  the others become "Company_D Name", "Candidate_D Name" and so on, and each widget reads
  its own table's column.
- **A number is summed only when a widget sums it.** Otherwise it is a per-row value, so
  rates and prices are never added up.
- **Relative-date filters keep the current period,** as Sisense does ("last 6 months"
  includes this month), and percentages keep their percent format.
- **After the conversion,** `agents/cli/ts-convert-from-sisense/references/post-conversion-checklist.md`
  lists the work the converter cannot do for you, and `validate-against-sisense.md` with
  `ts sisense compare` checks the numbers against Sisense before handover.

Anything that can't be converted exactly is marked NEEDS REVIEW in `mapping.json` and in
the build output, with the reason. It is never silently downgraded.

## Derived from thoughtspot/thoughtspot-agent-skills

This repo is a standalone copy of the `ts-convert-from-sisense` skill from
[thoughtspot/thoughtspot-agent-skills](https://github.com/thoughtspot/thoughtspot-agent-skills),
along with the parts of that repo's `ts` CLI (`tools/ts-cli`) the skill needs to run. The
`.source-ref` file records the commit it was built from. The license is the original
repository's `LICENSE`.

Only these `ts` command groups are included: `sisense`, `tml`, `auth` and `profiles`.

## Layout

```
agents/cli/ts-convert-from-sisense/   the skill (SKILL.md + references)
agents/cli/ts-profile-thoughtspot/    ThoughtSpot profile and credential setup the skill links to
agents/shared/                        reference docs the skill reads (formula mapping, TML schemas)
ts_cli/                               the trimmed `ts` CLI
tests/                                the skill's unit tests
examples/retail_orders.bundle.json    a synthetic sample bundle
```

Some links in the shared schema docs point to sibling docs that aren't copied here. Those
docs are background reading that the skill doesn't need.

## Install

You need Python 3.10 or later.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
```

That puts `ts` on your PATH. To use the skill from Claude Code, link the skill folders and
the shared docs into place. The skill's links are relative (`../../shared/...`), so it
resolves them from `~/.claude/skills`:

```bash
ln -s "$PWD/agents/cli/ts-convert-from-sisense" ~/.claude/skills/ts-convert-from-sisense
ln -s "$PWD/agents/cli/ts-profile-thoughtspot" ~/.claude/skills/ts-profile-thoughtspot
ln -s "$PWD/agents/shared" ~/.claude/shared
```

Then set up a ThoughtSpot profile with `/ts-profile-thoughtspot` or `ts profiles add`, and a
Sisense connection:

```bash
ts sisense connect --name "My Sisense" --url https://acme.sisense.com
```

It prints a command that stores your Sisense API token in the OS keychain; run it in your own
terminal, then `ts sisense status`. Credentials stay in the OS keychain and are never written
to a file. The skill checks both connections at the start of every run.

## Updating

If you already have a copy, pull the latest and reinstall, since new versions can add
commands:

```bash
git pull
. .venv/bin/activate && pip install -e ".[dev]"
```

The skill folders are symlinks, so Claude Code picks up the new skill on its next run.

## Run

Fetch a dashboard from Sisense:

```bash
ts sisense dashboards --search pipeline
ts sisense fetch --dashboard <oid or dashboard URL> -o out/dashboard.bundle.json
```

Then convert it. Here it is on the sample bundle:

```bash
mkdir -p out
ts sisense parse -i examples/retail_orders.bundle.json -o out/inventory.json
ts sisense build-model -i examples/retail_orders.bundle.json \
    -c "My Connection" --database DEMO --schema PUBLIC -o out
ts sisense fit-warehouse --dir out --profile <name>
ts sisense build-liveboard -i examples/retail_orders.bundle.json \
    --model-name "Retail Orders" -o out
ts tml lint --dir out
```

`fit-warehouse` reads every table's real column names and types from the ThoughtSpot
connection and rewrites the Table TML to match. Tables and columns the warehouse lacks are
listed in `out/warehouse_fit.json`, never dropped. A table `build-model` flagged as needing a
view has its SQL in `out/import_queries/`; create that view in the warehouse before importing.

On Databricks, add `--lower-db-table` to both build commands: Databricks stores table names
in lower case. Without a ThoughtSpot profile, `--db-column-case upper` on `build-model`
covers warehouses that store column names in upper case (Snowflake usually does).

To import into ThoughtSpot (this needs a profile, and the tables must exist in the
connection):

```bash
ts tml import --dir out/ --pattern '*.tml' --order tableau --policy ALL_OR_NONE --profile <name>
ts tml verify-render <liveboard-guid> --profile <name>
```

Then check the numbers against Sisense (see `references/validate-against-sisense.md`):

```bash
ts sisense compare --checks checks.json --profile <name>
```

Optionally, check whole Liveboards against their live Sisense dashboards whenever you want
to (see `references/dashboard-eval.md`). It never runs on its own:

```bash
ts sisense eval --config eval.json --profile <name>
```

`agents/cli/ts-convert-from-sisense/SKILL.md` has the full procedure: review gates,
overrides, and binding the Liveboard to an existing Model.

## Tests

```bash
pytest
```
