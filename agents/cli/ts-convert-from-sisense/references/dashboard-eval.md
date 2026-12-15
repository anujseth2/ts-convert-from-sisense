# Dashboard eval: whole Liveboards against live Sisense (optional, on demand)

`ts sisense eval` checks a converted Liveboard against the live Sisense dashboard it came
from, every tile at once. It is an added feature: nothing in the conversion runs it, and it
changes nothing in Sisense or ThoughtSpot. Run it when you want to know the boards still
match, for example before a status update, after a Model change, or after the customer edits
a Sisense dashboard.

It complements `ts sisense compare` (Step 6). `compare` answers questions you write by hand
against the Model. `eval` reads the Liveboard itself, so it also catches a filter chip that
is missing or set differently, which a Model-level check cannot see.

## What one run checks

For each dashboard and Liveboard pair in the config, in this order:

1. **Changes since the last run.** The Sisense dashboard's last-updated stamp, a fingerprint
   of its widgets and of its dashboard filters, and a fingerprint of the Liveboard TML. The
   first run records the baseline. A customer editing a Sisense dashboard after conversion is
   the most common reason boards drift apart, and this tells you before the numbers do.
2. **Filters.** Every Sisense dashboard filter that restricts something must have a
   Liveboard chip with the same restriction, and every chip that restricts something must
   have a matching Sisense filter. Sisense names a column `[table.column]`; the eval finds the
   Model column that reads that database column from the Model and Table TML, so no mapping is
   written by hand. A Sisense column no Model column reads (a date role copy, for example) is
   reported UNMAPPED; map it in `filter_map`.
3. **Numbers.** Each widget's own query (its panels, its widget filters and the dashboard
   filters) runs in Sisense, the Liveboard's served data is fetched, and every tile is
   compared row for row. Tiles are matched to widgets by title. A tile built from one tab of a
   Sisense tab set ("Orders Over Time (Daily)", "(Weekly)" ...) is compared with each tab and
   the one that fits is kept. A tile that differs is fetched once more on both sides, since
   live data moves while a run is in progress.
4. **Known differences.** A tile listed in `known_differences` with a reason passes as KNOWN
   while the difference stays in the stated direction and within the stated size. A listed
   tile that now matches is reported RESOLVED, so the list does not go stale.

### Comparison rules

These are Sisense behaviors, verified on a production deployment:

- Column order differs between the tools, so rows are compared without regard to order.
- Dates compare as days. ThoughtSpot serves epoch seconds, Sisense ISO text.
- Sisense pads some labels with leading spaces to force a sort order (`'  <15'`); padding is
  ignored.
- Sisense's `N\A` and a null are the same; an empty string is kept distinct.
- Sisense lists a group whose value is 0 (a blank gender with no patients, say); ThoughtSpot
  leaves it out. A zero-valued row with no counterpart is ignored.
- Decimals (averages, ratios) compare within `float_tolerance`; whole numbers exactly.
- A Sisense widget filter and a dashboard filter on the same column both apply, and both are
  sent. Dashboard filters a widget is set to ignore are left out.
- Sisense labels a week by a different weekday than ThoughtSpot (seen: Thursday against
  Monday). When every date on each side falls on one weekday, the Sisense dates are moved
  onto ThoughtSpot's, and the report says by how many days.
- Sisense returns at most a fixed number of rows for a table widget (5,000 by default;
  `sisense_row_cap`). A side that returned exactly its cap is checked as contained in the
  other. The same applies to ThoughtSpot's `thoughtspot_record_size` (100,000).
- Sisense caches query results by the SQL it generates, and serves a cached answer even
  when the data has moved on (seen: a day-old count on a live model). A tile that differs is
  fetched once more with a constant measure added, which changes the SQL but not the
  numbers, so that second look always reaches the database. A Sisense query that hits its
  60-second limit is retried once.
- Relative date windows ("expiring in the next 30 days", "last 60 days") are worked out from
  each server's own today. When the two servers sit in different time zones, there are hours
  when their dates differ (seen: an evening run in US Eastern, after midnight UTC), and tiles
  at the window edges are off by one day. Run the eval when both servers are on the same
  date; the report shows the run time in UTC.
- Sisense applies a dashboard filter through a measure's own join route, and it tests each
  filter separately per row of the grouping entity (a provider counts when any of its rows
  passes each filter, even different rows). ThoughtSpot needs one row to pass every filter.
  This gives small, stable differences on distinct counts; list them as known differences
  once you have confirmed the cause.

### Statuses

| Status | Meaning | Fails the run |
|---|---|---|
| MATCH | Every row identical | no |
| KNOWN | Listed difference, within its direction and size | no |
| RESOLVED | Listed difference, but the tile now matches; take it off the list | no |
| INFO | Tile with no Sisense widget (a drill table you added, say) | no |
| DIFF | Differs and is not listed | yes |
| EXCEEDED | Listed, but outside the direction or size, or with rows only one side has | yes |
| ERROR | The Sisense query failed | yes |
| Filter MISMATCH / UNMAPPED | A filter with no counterpart, or a different restriction | yes |
| Filter EXCEPTION | A listed, deliberate filter divergence | no |

## The config

```json
{
  "pairs": [
    {
      "name": "Orders",
      "sisense_dashboard": "<dashboard oid or URL>",
      "liveboard": "<liveboard guid>",
      "model": "<model guid>",
      "ignore_sisense_filters": ["[customer.segment]"],
      "filter_map": {"[Order_Date.date_day (Calendar)]": "Order Date"},
      "filter_exceptions": [
        {"chip": "Region Name", "reason": "The test region is excluded in ThoughtSpot", "align": true}
      ],
      "tile_map": {"Orders by Rep": "Orders by Sales Rep"},
      "known_differences": [
        {"tile": "Total Reps", "reason": "Sisense tests each filter per rep separately",
         "higher": "sisense", "max_abs": 5, "evidence": "probe_reps.py"}
      ]
    }
  ],
  "sisense_row_cap": 5000,
  "float_tolerance": 0.0001,
  "thoughtspot_record_size": 100000
}
```

| Key | Meaning |
|---|---|
| `model` | Optional; read from the Liveboard's Answers when left out |
| `ignore_sisense_filters` | Dashboard filters left out entirely, in the filter check and the Sisense queries. Use for a selection saved in the Sisense dashboard that is not part of its definition, such as one customer picked in a tenant filter |
| `filter_map` | Sisense dim to chip name, where the Model lookup cannot find it |
| `filter_exceptions` | A deliberate divergence, by `chip` or `dim`, with a `reason`. `align: true` also runs Sisense with the chip's restriction, so the numbers are compared on equal terms |
| `tile_map` | Tile name to Sisense widget title, where they differ |
| `known_differences` | `tile`, `reason`, `higher` (`sisense`, `thoughtspot` or `either`), `max_abs` and/or `max_rel` (a fraction), `allow_unmatched_rows` (rows only one side has), and `evidence` (where the cause is shown) |
| `float_tolerance` | Relative tolerance for decimals (averages, ratios); whole numbers always compare exactly. Default 0.0001 |
| `state_file` | Where the last run's fingerprints are kept (default `<config>.state.json`) |

Record a known difference only after you have shown its cause, ideally with a script that
reproduces both numbers from the source tables. A difference listed without a cause hides
the next real problem.

## Run it

```bash
ts sisense eval --config eval.json --profile <name>
ts sisense eval --config eval.json --profile <name> --only Orders -o reports/orders
```

It prints one line per pair and writes a JSON and an HTML report (default
`<config>_report.json` / `.html`). The exit code is 1 when anything fails, so it can gate a
release. It runs only when you start it.
