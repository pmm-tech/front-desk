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
| `manual_inflow_lines` | object[] | see row shape below |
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

### `reconciliation`

| Field | Type | Null? | Notes |
|---|---|---|---|
| `opening_balance` | number | yes | first period opening bank & cash; `null` when a Closed/anchored first entry has a missing balance; `0.0` only when no period entry exists at all |
| `total_cash_available` | number | yes | `opening_balance + inflows.total_cash_in`; `null` when opening is missing |
| `total_outflows` | number | no | mirrors `outflows.total_outflows` |
| `expected_sisa_saldo` | number | yes | `total_cash_available - total_outflows`; `null` when opening is missing |
| `expected_sisa_saldo_pct` | number | yes | expected closing as % of available cash; `null` when unavailable |
| `actual_closing_balance` | number | yes | last period closing bank & cash; `null` when last month is Draft/missing or a Closed entry's closing balance is missing |
| `selisih_unrecorded` | number | yes | `actual_closing_balance - expected_sisa_saldo`; `null` when either side is unavailable |
| `reconciliation_tolerance` | number | no | settings tolerance in IDR |
| `reconciliation_status` | string | no | `reconciled` (`abs(selisih) <= tolerance`), `variance`, or `provisional` |
| `is_provisional` | boolean | no | true unless every month is Closed and both anchors are present/known and boundary aligned |
| `has_opening_anchor` | boolean | no | true when first month has an entry with a known opening balance |
| `has_closing_anchor` | boolean | no | true when last month is Closed with a known closing balance |
| `provisional_reasons` | string[] | no | mirrors `period.provisional_reasons` |
| `banner_reason` | string | no | mirrors `period.banner_reason` |

**Missing bank balances:** Frappe stores the Currency fields
`opening_bank_cash` and `actual_closing_bank_cash` as `NOT NULL` with a `0`
default. A `0` (or raw `null` in pure unit inputs) on a Closed anchor is treated
as *missing*, never as a real Rp 0 anchor. Such a period is provisional and
surfaces a clear reason in `period.provisional_reasons`,
`period.banner_reason`, and the mirror fields on `reconciliation` (for example
`"Closing bank & cash balance is missing for Closed period 2029-05 (CF-...)."`).
A missing opening balance makes `total_cash_available`, `expected_sisa_saldo`
and the percentage `null`; a missing closing balance makes
`actual_closing_balance` and `selisih_unrecorded` `null`.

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
`totals` sums the channel rows over the fields in
`api.cashflow_dashboard.CHANNEL_TOTAL_FIELDS`; the `city_ledger_unpaid` variant
additionally adds `city_ledger_and_unpaid = city_ledger_billed + open_folio_unpaid`.

## Company scoping

GL queries filter by both `GL Entry.company` and `Account.company`. Folio
documents (`Inn Folio` / `Inn Folio Transaction`) have no `company` column in
this app, so folio queries scope rows by the owning company of `debit_account`
/ `credit_account` when present; legacy rows with neither account set cannot be
attributed from the schema and remain visible. `Inn Folio Transaction` has a
migration-added composite index on `(is_void, audit_date)` for the cashflow and
daily-revenue queries.

## Provisional / variance display guidance (Phase 3)

* Show an amber "Provisional" banner whenever `period.is_provisional` is true
  and display `period.banner_reason` (or the bulleted
  `period.provisional_reasons`) beneath it. This includes missing opening /
  closing balances on Closed periods, not just Draft or absent months.
* Show the reconciliation badge from `reconciliation.reconciliation_status`:
  green `reconciled`, red `variance` (show `selisih_unrecorded` and tolerance),
  amber `provisional` (show "—" for null balances / `selisih`).
* Render `null` monetary values as "—", never as "Rp 0".
* Use `period.preset` to label the range (Closed YTD / Current YTD provisional /
  Custom) and `currency` for all money formatting.
