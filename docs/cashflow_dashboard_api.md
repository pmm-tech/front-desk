# Daily Inn Executive Cashflow JSON API Contract (Phase 3)

This document is the Phase 3 contract for the whitelisted cashflow endpoints in
`inn.api.cashflow_dashboard` and for the payloads produced by the engine in
`inn.inn_hotels.cashflow`. It also documents the provisional / variance flags
that drive the dashboard banner and reconciliation badges.

## Endpoints

Both endpoints are whitelisted Frappe methods and require a cashflow role
(`Inn Cashflow Settings.ALLOWED_CASHFLOW_ROLES`, enforced by
`ensure_cashflow_permission`). Company-level User Permission restrictions are
enforced by `resolve_company`; users without Company User Permissions retain
role-based access to any company.

```text
GET/POST /api/method/inn.api.cashflow_dashboard.get_summary
  from_date?  YYYY-MM-DD   optional
  to_date?    YYYY-MM-DD   optional
  company?    string       optional (defaults to Settings -> Global Defaults)

GET/POST /api/method/inn.api.cashflow_dashboard.get_drilldown
  from_date   YYYY-MM-DD   required
  to_date     YYYY-MM-DD   required
  section     string       required: outflow_bucket | gross_revenue | city_ledger_unpaid
  bucket      string       required for outflow_bucket
  company?    string       optional
```

`outflows` and `bucket` are accepted aliases for the canonical
`outflow_bucket` section; the response always echoes the canonical section name.

### Date range rules

Period entries, manual lines and bank anchors are stored per calendar month.
Custom ranges (including every `get_drilldown` range) must therefore cover whole
calendar months: `from_date` must be the 1st of a month and `to_date` must be
the last day of a month, and both dates must be supplied together. One-sided
or mid-month ranges raise `frappe.ValidationError` instead of mixing month-level
manual lines with day-level GL/folio data. `get_summary()` with neither date
uses:

* `closed_ytd`: first day of the latest Closed period's fiscal year through that
  period's end;
* `current_ytd_provisional`: fiscal-year start through today when no Closed
  entry exists.

**Partial-month default range and manual lines:** manual lines are never
prorated. Both inflow and outflow manual-line queries include a manual line only
when its owning period entry is fully contained in the requested range
(`period_start >= from_date AND period_end <= to_date`). Custom and drilldown
ranges are month-aligned, so all fully covered months' manual lines are
included. The only partial-month range the API can produce is the default
`current_ytd_provisional` fallback when today is not the last day of the month:
GL and folio data run through today's exact date, while manual lines belonging
to the partial current month are excluded (enough earlier full months'
manual lines are included). If today is month-end, the current month's period
entry is fully contained and its manual lines are included. The engine's
`require_full_months=False` flag is used only for these default summary ranges;
direct engine calls default to rejecting non-month-aligned ranges.

## Common value conventions

* `schema_version`: string, currently `"1.0"`.
* Dates: ISO `YYYY-MM-DD` strings. Months: `YYYY-MM` strings.
* Monetary fields: JSON numbers in the company's `currency` (IDR), unformatted
  decimals. Use `currency` for display formatting. `0.0` is a real zero; an
  unknown value is `null` rather than `0`.
* Percentages: JSON numbers on a 0-100 scale, rounded to 2 decimals. When the
  denominator is unavailable or `<= 0`, `safe_percentage` returns `0.0` for
  bucket shares; `expected_sisa_saldo_pct` is `null` when no opening anchor is
  available.
* Flags: JSON booleans (`true`/`false`).
* Lists (months, reasons, lines) are arrays; order is deterministic
  (chronological months, bucket `display_order`, account name/amount ordering).

## `period` object (shared by summary and both drilldowns)

Every response now carries the same key set built by
`summary.build_period_payload` / `summary.get_period_payload`:

| Field | Type | Null? | Notes |
|---|---|---|---|
| `from_date` | string | no | ISO date |
| `to_date` | string | no | ISO date |
| `preset` | string | no | `closed_ytd`, `current_ytd_provisional`, or `custom` |
| `is_provisional` | boolean | no | true when any month is not Closed, an anchor is missing, or the range is not period-boundary aligned |
| `closed_months` | string[] | no | `YYYY-MM` months with a Closed period entry |
| `open_or_missing_months` | string[] | no | months without a Closed entry (Draft or absent) |
| `provisional_reasons` | string[] | no | human-readable banner reasons; empty when not provisional |
| `banner_reason` | string | no | same reasons joined with spaces; empty string when not provisional |

## `get_summary` payload

```json
{
  "schema_version": "1.0",
  "company": "Company Name",
  "hotel_title": "Hotel Name",
  "hotel_subtitle": "Executive Cashflow Summary",
  "currency": "IDR",
  "period": { ... },
  "inflows": { ... },
  "outflows": { ... },
  "reconciliation": { ... },
  "accrued_references": { "pb1_accrued": 0.0, "service_charge_accrued": 0.0 }
}
```

### `inflows`

| Field | Type | Notes |
|---|---|---|
| `gross_revenue` | number | folio charge revenue (room nett + tax/service + outlets) |
| `commission` | number | OTA/commission debits |
| `total_folio_credits` | number | all folio credit (payment) rows |
| `city_ledger_billed` | number | non-cash credits classified `City Ledger` |
| `voucher_non_cash` | number | non-cash credits classified `Voucher` |
| `other_non_cash` | number | non-cash credits classified `Other Non-Cash` |
| `non_cash_credits` | number | sum of the three non-cash buckets |
| `refunds` | number | refund debits |
| `front_desk_cash_collected` | number | `total_folio_credits - non_cash_credits - refunds` |
| `open_folio_unpaid` | number | point-in-time positive folio balance as of `to_date` |
| `revenue_minus_cash` | number | `gross_revenue - front_desk_cash_collected` |
| `cash_by_mode` | object | `{mode_of_payment: amount}` cash-classified credits |
| `non_cash_by_mode` | object | `{mode_of_payment: amount}` configured non-cash credits |
| `late_ota_and_manual_inflows` | number | manual Inflow lines from period entries |
| `total_cash_in` | number | `front_desk_cash_collected + late_ota_and_manual_inflows` |
| `manual_inflow_lines` | object[] | lines from period entries fully contained in the range; see row shape below |
| `unmapped_transaction_types` | string[] | folio charge types without a revenue mapping |

`manual_inflow_lines[]` rows:

| Field | Type | Notes |
|---|---|---|
| `period_entry` | string | `Inn Cashflow Period Entry` name |
| `period_start` | string/null | ISO date |
| `period_end` | string/null | ISO date |
| `category_label` | string | |
| `amount` | number | positive IDR |
| `notes` | string | |
| `source` | string | always `"Manual"` |

### `outflows`

| Field | Type | Notes |
|---|---|---|
| `total_outflows` | number | sum of bucket `total_amount` |
| `total_outflows_pct` | number | `total_outflows / total_cash_available * 100` (0.0 when unavailable) |
| `buckets` | object[] | active buckets in display order, plus inactive buckets that still have manual lines |
| `unmapped_gl_expenses` | object[] | Expense GL accounts with movement not mapped/excluded by any active bucket |
| `unmapped_gl_total` | number | sum of unmapped rows |

`buckets[]` rows:

| Field | Type | Notes |
|---|---|---|
| `bucket_name` | string | |
| `display_order` | integer | |
| `color_hex` | string | hex colour |
| `source_type` | string | `GL`, `Hybrid`, or `Manual` |
| `is_active` | integer | `1` active; `0` orphan bucket preserved for manual lines |
| `gl_amount` | number | net operating GL movement (`debit - credit`) for mapped leaf accounts |
| `manual_amount` | number | sum of manual outflow lines for the bucket |
| `total_amount` | number | `gl_amount + manual_amount` |
| `pct_of_available` | number | share of `reconciliation.total_cash_available` |
| `gl_accounts` | object[] | `{account, account_name, amount, source: "GL"}` |
| `manual_lines` | object[] | `{period_entry, period_start, period_end, category_label, amount, notes, source: "Manual"}` |

`unmapped_gl_expenses[]` rows: `{account: string, account_name: string, amount: number}`.
The guard includes disabled leaf Expense accounts with operating GL movement so
historical ranges stay auditable. Period Closing Voucher entries (`voucher_type
= 'Period Closing Voucher'`, plus `is_closing = 1` when the schema has that
column), cancelled entries and opening entries are excluded from both outflow
totals and the unmapped guard.

Bucket `manual_lines[]` rows and `manual_amount` use the same full-containment
rule as manual inflows: an entry's manual lines appear only when the entry's
`period_start`/`period_end` lie inside the range.

### `reconciliation`

| Field | Type | Null? | Notes |
|---|---|---|---|
| `opening_balance` | number | yes | see the exact first-month rules below |
| `total_cash_available` | number | yes | `opening_balance + inflows.total_cash_in`; `null` when `opening_balance` is `null` (first-month entry has a missing opening) |
| `total_outflows` | number | no | mirrors `outflows.total_outflows` |
| `expected_sisa_saldo` | number | yes | `total_cash_available - total_outflows`; `null` when `total_cash_available` is `null` |
| `expected_sisa_saldo_pct` | number | yes | `safe_percentage(expected_sisa_saldo, total_cash_available)`; `null` when `total_cash_available` is `null` (otherwise `0.0` when the denominator is `<= 0`) |
| `actual_closing_balance` | number | yes | last-month closing bank & cash only when the last-month entry exists, is `Closed`, and has a known (non-zero, non-null) closing; otherwise `null` |
| `selisih_unrecorded` | number | yes | `actual_closing_balance - expected_sisa_saldo`; `null` when either side is unavailable. Can be non-null while `reconciliation_status == "provisional"` (for example, a missing/Draft middle month with valid first opening and last Closed closing). |
| `reconciliation_tolerance` | number | no | settings tolerance in IDR |
| `reconciliation_status` | string | no | `reconciled` (`abs(selisih) <= tolerance`), `variance`, or `provisional` |
| `is_provisional` | boolean | no | true unless every month is Closed and both anchors are present/known and boundary aligned |
| `has_opening_anchor` | boolean | no | true when the first month has an entry whose opening balance is known/non-zero; the entry may be Draft, in which case `opening_balance` is still returned and the period is provisional from the Draft month itself |
| `has_closing_anchor` | boolean | no | true only when the last month is `Closed` with a known/non-zero closing balance (a Draft closing or missing closing is not an anchor) |
| `provisional_reasons` | string[] | no | mirrors `period.provisional_reasons` |
| `banner_reason` | string | no | mirrors `period.banner_reason` |

**Exact `opening_balance` rules (first month of the range):**

1. **No period entry exists for the first month** (`first_entry is None`):
   `opening_balance` is the legacy fallback `0.0`, `has_opening_anchor` is
   false, and the period is provisional (`open_or_missing_months` includes that
   month with `"No period entry exists for ..."`). `total_cash_available`,
   `expected_sisa_saldo`, and the percentage are still calculated from `0.0 +
   inflows.total_cash_in`; this applies even if later months have entries.
2. **First-month entry exists and its opening is known/non-zero**
   (`abs(opening) > 0.005`): `opening_balance` is `flt(opening_bank_cash)` and
   `has_opening_anchor` is true. This does not depend on `status`: a Draft
   first-month entry still contributes its entered opening, while the period
   remains provisional because that month is not Closed.
3. **First-month entry exists but its opening is missing** (`null` or `0`, i.e.
   `abs(value) <= 0.005`): `opening_balance` is `null`, `has_opening_anchor` is
   false, `total_cash_available`, `expected_sisa_saldo`, and
   `expected_sisa_saldo_pct` are `null`, and the period is provisional with an
   opening-missing reason regardless of whether the entry is Draft or Closed.

**Missing bank balances:** Frappe stores the Currency fields
`opening_bank_cash` and `actual_closing_bank_cash` as `NOT NULL` with a `0`
default. A `0` (or raw `null` in pure unit inputs) is treated as *missing*, not
as a real Rp 0 anchor, for both the first-month opening and a Closed last-month
closing. Such a period is provisional and surfaces a clear reason in
`period.provisional_reasons`, `period.banner_reason`, and the mirror fields on
`reconciliation` (for example `"Opening bank & cash balance is missing for
period 2029-04 (CF-...)."` or `"Closing bank & cash balance is missing for
Closed period 2029-05 (CF-...)."`). A missing opening on an existing first-month
entry makes `total_cash_available`, `expected_sisa_saldo`, and the percentage
`null`; a missing closing makes `actual_closing_balance` `null` and therefore
`selisih_unrecorded` `null` as well.

### `accrued_references`

| Field | Type | Notes |
|---|---|---|
| `pb1_accrued` | number | net credit (credit - debit) on PB1 reference account(s) for operating GL entries |
| `service_charge_accrued` | number | same for Service Charge reference account(s) |

Period Closing Voucher, cancelled and opening GL entries are excluded here too.

## Drilldown payloads

### Outflow bucket (`section = "outflow_bucket"`)

```json
{
  "schema_version": "1.0",
  "section": "outflow_bucket",
  "company": "Company Name",
  "period": { ... shared period object ... },
  "bucket": { ... same bucket row as get_summary.outflows.buckets[] ... },
  "total_outflows": 0.0,
  "total_cash_available": 0.0
}
```

`total_cash_available` is `null` when the opening anchor is missing.

### Inflow channel drilldowns (`gross_revenue` or `city_ledger_unpaid`)

```json
{
  "schema_version": "1.0",
  "section": "gross_revenue",
  "company": "Company Name",
  "period": { ... shared period object ... },
  "channels": [ ... ],
  "totals": { ... }
}
```

Each channel row contains the decomposition fields from `inflows` plus
`channel`, `cash_by_mode`, and `non_cash_by_mode`:
`gross_revenue`, `commission`, `total_folio_credits`, `city_ledger_billed`,
`voucher_non_cash`, `other_non_cash`, `non_cash_credits`, `refunds`,
`front_desk_cash_collected`, `open_folio_unpaid`, `revenue_minus_cash`,
`cash_by_mode`, `non_cash_by_mode`, `channel`.

* `gross_revenue` returns every channel row from
  `get_unpaid_and_city_ledger_by_channel` (no row filter); `totals` sums all
  returned rows over `api.cashflow_dashboard.CHANNEL_TOTAL_FIELDS`.
* `city_ledger_unpaid` filters rows to those where
  `abs(city_ledger_billed) > 0.005 OR abs(open_folio_unpaid) > 0.005` (i.e.
  non-zero City Ledger billed or open folio unpaid, with a Rp 0.005 epsilon).
  Channels with both fields zero/absent are excluded. `totals` sums only the
  filtered rows over `CHANNEL_TOTAL_FIELDS` and additionally includes
  `city_ledger_and_unpaid = totals.city_ledger_billed +
  totals.open_folio_unpaid`.

## Company scoping

GL queries filter by both `GL Entry.company` and `Account.company`. Folio
documents (`Inn Folio` / `Inn Folio Transaction`) have no `company` column in
this app, so folio queries scope rows by the owning company of `debit_account`
/ `credit_account` when present; legacy rows with neither account set cannot be
attributed from the schema and remain visible. `Inn Folio Transaction` has a
composite index on `(is_void, audit_date)` for the cashflow and daily-revenue
queries, created on fresh installs from its `on_doctype_update` hook and on
existing sites by the `inn.patches.v1_2.add_folio_transaction_audit_date_index`
upgrade patch.

## Provisional / variance display guidance (Phase 3)

* Show an amber "Provisional" banner whenever `period.is_provisional` is true
  and display `period.banner_reason` (or the bulleted
  `period.provisional_reasons`) beneath it. This includes missing opening /
  closing balances on Closed periods, not just Draft or absent months.
* Show the reconciliation badge from `reconciliation.reconciliation_status`:
  green `reconciled`, red `variance` (show `selisih_unrecorded` and tolerance),
  amber `provisional` (show "—" only for null balances / `selisih`; a
  provisional period can still have a non-null `selisih_unrecorded` when both
  anchors are known, e.g. a Draft/missing middle month).
* Render `null` monetary values as "—", never as "Rp 0".
* Use `period.preset` to label the range (Closed YTD / Current YTD provisional /
  Custom) and `currency` for all money formatting.
