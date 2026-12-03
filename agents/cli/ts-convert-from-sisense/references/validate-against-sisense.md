# Validate the numbers against Sisense

A converted dashboard is done when its numbers match Sisense. Check before handing it over,
using Sisense's own query API (JAQL) so the comparison does not depend on anyone reading
two screens side by side.

## What you need

- A Sisense API token for a user who can see the data: `SISENSE_URL` (for example
  `https://acme.sisense.com`) and `SISENSE_TOKEN`. A viewer works, but Sisense data
  security applies: a user restricted to some tenants only sees those rows, so compare the
  same tenants in ThoughtSpot.
- A ThoughtSpot profile (`ts profiles add`). Set `TS_ORG` to the org id to check a
  non-default org.
- The converted Model's GUID or name.

## Pick the checks

For each converted dashboard, check at least:

1. **One headline total**, unfiltered and for one tenant.
2. **Each measure by its main dimension** (status, recruiter, category), for one recent
   full month.
3. **The same over time** (by month for a year, or by day for a month). Gaps by period
   show source-table problems (see the checklist, section 2).
4. **One detail list**, compared row by row on its id column for a small slice.
5. **Every measure that has its own filter** (measured values, tiles that ignore dashboard
   filters) with a dashboard-style filter applied, since those are where conversions go
   wrong.

Use a tenant and a period someone can see in both systems. Sisense dashboard defaults
(for example "this month") are not applied to JAQL: put the same filter in both queries.

## Write the checks

A checks file is a JSON list. Each check asks one question in both systems, with the same
dimensions first and the same measures after them, in the same order:

```json
[
  {
    "name": "Applications by status, Oct 2026, Acme",
    "dimensions": 1,
    "sisense": {
      "datasource": "JobPostingAssignment",
      "metadata": [
        {"dim": "[JobAssignmentStatus_D.Status]"},
        {"dim": "[JobPostingAssignment_F.JobPostingAssignmentId]", "agg": "count"},
        {"dim": "[JobPostingAssignment_F.ApplicationDate (Calendar)]", "level": "months",
         "filter": {"members": ["2026-10-01T00:00:00"]}, "panel": "scope"},
        {"dim": "[Company_D.Name]", "filter": {"members": ["Acme"]}, "panel": "scope"}
      ]
    },
    "thoughtspot": {
      "source": "<model guid>",
      "query": "[Status] unique count [JobPostingAssignmentId] [ApplicationDate] = 'october 2026' [Company_D Name] = 'acme'"
    },
    "tolerance": 0
  }
]
```

- `dimensions` is how many leading columns identify a row. Rows are matched on them
  case-insensitively, with dates reduced to `YYYY-MM-DD` on both sides.
- In JAQL, filters go in `metadata` with `"panel": "scope"` and do not return a column.
- Sisense `count` is a distinct count: compare it with `unique count` in ThoughtSpot.
- `tolerance` is absolute; add `"relative": true` to make it a fraction of the Sisense
  value (for example `0.005` for half a percent). Keep it 0 for counts.
- Copy a widget's own JAQL from the dashboard export when you can: it is exactly what
  Sisense runs.

## Run

```bash
export SISENSE_URL=https://acme.sisense.com
export SISENSE_TOKEN=...
ts sisense compare --checks checks.json --profile <name> -o compare_report.json
```

Each check prints `OK` or `DIFF` with the rows matched, values that differ and rows found on
only one side. The report file has every difference. The command exits 1 if any check
differs, so it can run in CI after each import.

## Read the differences

- **Rows only in Sisense, or lower ThoughtSpot totals concentrated in recent days:** the
  warehouse or replica is behind Sisense. Check the newest timestamp of each source table.
- **Rows only in Sisense concentrated in some tenants or years:** the source table is
  incomplete for them.
- **ThoughtSpot slightly higher on counts of an entity:** duplicate rows in a dimension
  table (checklist section 3).
- **Every value off by a constant factor:** a sum over a fanned-out join, or a count that
  should be distinct.
- **A whole category missing:** a business rule in the cube SQL that the model lacks
  (checklist section 4), or a placeholder value one side drops.
- **Values right unfiltered but wrong with a filter:** a measure with its own filter, or a
  Liveboard filter replacing a tile's filter (checklist sections 5 and 7).

Record each remaining difference and its cause on the tile description and in the
handover. A difference you can explain is a finding; one you cannot is a bug.
