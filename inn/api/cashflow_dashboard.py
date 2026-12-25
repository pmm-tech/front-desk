# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Role-gated JSON API for the Daily Inn Executive Cashflow Dashboard.

Two whitelisted endpoints power both the Frappe Page (Phase 3) and a future
multi-property consolidator:

* ``get_summary`` returns the normalized ``schema_version: "1.0"`` payload.
* ``get_drilldown`` exposes the underlying GL accounts + manual lines for an
  outflow bucket, or the per-channel breakdown behind ``gross_revenue`` and
  ``city_ledger_unpaid``.
"""

import frappe
from frappe import _
from frappe.utils import getdate

from inn.inn_hotels.cashflow.inflows import get_unpaid_and_city_ledger_by_channel
from inn.inn_hotels.cashflow.summary import (
	SCHEMA_VERSION,
	build_cashflow_summary,
	resolve_company,
)
from inn.inn_hotels.doctype.inn_cashflow_settings.inn_cashflow_settings import (
	ensure_cashflow_permission,
)

OUTFLOW_BUCKET_SECTIONS = frozenset({"outflow_bucket", "outflows", "bucket"})
CHANNEL_SECTIONS = frozenset({"gross_revenue", "city_ledger_unpaid"})
SUPPORTED_SECTIONS = OUTFLOW_BUCKET_SECTIONS | CHANNEL_SECTIONS

CHANNEL_TOTAL_FIELDS = (
	"gross_revenue",
	"commission",
	"total_folio_credits",
	"city_ledger_billed",
	"voucher_non_cash",
	"other_non_cash",
	"non_cash_credits",
	"refunds",
	"front_desk_cash_collected",
	"open_folio_unpaid",
	"revenue_minus_cash",
)


def _validate_company_arg(company):
	if company is not None and not isinstance(company, str):
		frappe.throw(_("Company must be a string."))


def _validate_date_range(from_date, to_date):
	if not from_date or not to_date:
		frappe.throw(_("From Date and To Date are required."))
	start_date = getdate(from_date)
	end_date = getdate(to_date)
	if start_date > end_date:
		frappe.throw(
			_("From Date ({0}) cannot be after To Date ({1}).").format(start_date, end_date)
		)
	return start_date, end_date


@frappe.whitelist()
def get_summary(from_date=None, to_date=None, company=None):
	"""Return the normalized Executive Cashflow summary payload."""
	ensure_cashflow_permission()
	_validate_company_arg(company)
	return build_cashflow_summary(from_date=from_date, to_date=to_date, company=company)


@frappe.whitelist()
def get_drilldown(from_date, to_date, section, bucket=None, company=None):
	"""Return the backing rows for one outflow bucket or one inflow channel view."""
	ensure_cashflow_permission()
	_validate_company_arg(company)
	start_date, end_date = _validate_date_range(from_date, to_date)

	section_key = (section or "").strip().lower()
	if section_key not in SUPPORTED_SECTIONS:
		frappe.throw(
			_("Unsupported drilldown section {0}. Expected one of: {1}.").format(
				frappe.bold(section or ""), ", ".join(sorted(SUPPORTED_SECTIONS))
			)
		)

	resolved_company = resolve_company(company)
	period = {"from_date": str(start_date), "to_date": str(end_date)}

	if section_key in OUTFLOW_BUCKET_SECTIONS:
		return _outflow_bucket_drilldown(
			start_date, end_date, section_key, bucket, resolved_company, period
		)
	return _channel_drilldown(section_key, start_date, end_date, resolved_company, period)


def _outflow_bucket_drilldown(start_date, end_date, section_key, bucket, company, period):
	if not bucket:
		frappe.throw(_("Bucket is required for an outflow bucket drilldown."))
	if not isinstance(bucket, str):
		frappe.throw(_("Bucket must be a string."))
	bucket_name = bucket.strip()
	if not bucket_name:
		frappe.throw(_("Bucket is required for an outflow bucket drilldown."))

	summary = build_cashflow_summary(str(start_date), str(end_date), company)
	matched = next(
		(
			b
			for b in summary["outflows"]["buckets"]
			if b["bucket_name"] == bucket_name
		),
		None,
	)
	if not matched:
		frappe.throw(
			_("Outflow bucket {0} was not found for company {1}.").format(
				frappe.bold(bucket_name), frappe.bold(company)
			)
		)

	return {
		"schema_version": SCHEMA_VERSION,
		"section": section_key,
		"company": company,
		"period": {
			**period,
			"preset": summary["period"]["preset"],
			"is_provisional": summary["period"]["is_provisional"],
		},
		"bucket": matched,
		"total_outflows": summary["outflows"]["total_outflows"],
		"total_cash_available": summary["reconciliation"]["total_cash_available"],
	}


def _channel_drilldown(section_key, start_date, end_date, company, period):
	rows = get_unpaid_and_city_ledger_by_channel(start_date, end_date, company=company)

	if section_key == "city_ledger_unpaid":
		rows = [
			row
			for row in rows
			if abs(row["city_ledger_billed"]) > 0.005 or abs(row["open_folio_unpaid"]) > 0.005
		]

	totals = {
		field: sum(row.get(field, 0.0) for row in rows) for field in CHANNEL_TOTAL_FIELDS
	}
	if section_key == "city_ledger_unpaid":
		totals["city_ledger_and_unpaid"] = (
			totals["city_ledger_billed"] + totals["open_folio_unpaid"]
		)

	return {
		"schema_version": SCHEMA_VERSION,
		"section": section_key,
		"company": company,
		"period": period,
		"channels": rows,
		"totals": totals,
	}
