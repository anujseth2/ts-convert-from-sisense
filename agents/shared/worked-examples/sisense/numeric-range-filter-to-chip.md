<!-- currency: sisense — 2026-12 (Sisense L2024.x JAQL; chip form cluster-verified 2026-12-03) -->
# Worked example — Sisense dashboard filter → Liveboard filter chip

A Sisense dashboard filter bar carries interactive filters that apply across every widget.
ThoughtSpot's equivalent is a **Liveboard filter chip** (a filter on a column that scopes all
vizzes). `ts sisense build-liveboard` extracts these from `dashboard.filters[]` and injects them
into the emitted liveboard. A preset is written as the chip's own `oper` + `values`.

> **Not `generic_filter`.** A chip carrying a `generic_filter {oper, values}` block imports
> without an error, but ThoughtSpot drops the block: the chip opens unfiltered. The
> `oper`/`values` form below is stored and filters (live-verified 2026-12-03 on `in`,
> `not in`, `>=` and `between`). The exclude operator is `not in` with a space.

## The mapping (from `answers.py._chip_from_filter`)

| Sisense filter | Chip `oper` | Meaning |
|---|---|---|
| `members` | `in` | any of the values |
| `exclude.members` | `not in` | none of the values |
| `equals` | `=` | exact match |
| `from` **and** `to` | `between` | between, inclusive |
| `fromNotEqual` **and** `toNotEqual` | `between` | ThoughtSpot has no exclusive between; both bounds are kept, inclusive |
| a mixed two-sided range (`from` + `toNotEqual`) | `between` | both bounds kept, inclusive |
| `from` only | `>=` | inclusive lower bound |
| `fromNotEqual` only | `>` | exclusive lower bound |
| `to` only | `<=` | inclusive upper bound |
| `toNotEqual` only | `<` | exclusive upper bound |
| `last: {count, offset}` (relative date) | `date_filter` | see SKILL.md Step 3: last 1 → `THIS_PERIOD`, last N → `LAST_N_PERIOD` N−1 + `include_current_period: true` |

Values are written as strings; ThoughtSpot compares them with the column's type.

## Example

Sisense dashboard filter on `[Orders.Revenue]`, between 1000 and 5000:
```json
{ "jaql": { "dim": "[Orders.Revenue]", "filter": { "from": 1000, "to": 5000 } } }
```

Emitted Liveboard filter chip:
```yaml
- column: [Revenue]
  is_mandatory: false
  is_single_value: false
  display_name: ""
  oper: between
  values: ["1000", "5000"]
```

An exclude filter `{ "exclude": { "members": ["TEST", "DEMO"] } }` on `[Company_D.ParentCompanyCode]`:
```yaml
- column: [ParentCompanyCode]
  oper: not in
  values: [TEST, DEMO]
```

## Gotchas (from the code)

- **Column must be exposed on the model.** When `build-liveboard` knows the model columns, a
  filter whose column is not on the model is dropped (a measure-range filter on a formula not
  materialised as a column disappears). It retries on the date-hierarchy base name
  (`Date (Calendar)` → `Date`) before dropping.
- **Unrecognised presets still produce a bare chip.** An `all` / unmapped relative-date / unknown
  preset yields a column-only interactive chip so nothing is silently dropped.
- **A per-attribute top-N is NOT a chip.** `top`/`bottom` filters are per-widget (baked into the
  widget answer as `top N`), so the liveboard-chip extractor skips them.
