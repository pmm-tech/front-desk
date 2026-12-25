# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Bank-Anchored Executive Cashflow Summary & Reconciliation Engine."""

import calendar
from datetime import date

import frappe
from frappe import _
from frappe.utils import flt, getdate, today

from inn.inn_hotels.cashflow.inflows import calculate_inflows
from inn.inn_hotels.cashflow.outflows import calculate_outflows
from inn.inn_hotels.doctype.inn_cashflow_period_entry.inn_cashflow_period_entry import (
	get_accrued_references,
)

SCHEMA_VERSION = "1.0"
DEFAULT_RECONCILIATION_TOLERANCE = 100000.0


def safe_percentage(numerator, denominator):
	"""Return ``round(100 * numerator / denominator, 2)``, or ``0.0`` when denominator <= 0."""
	denom = flt(denominator)
	if denom <= 0:
		return 0.0
	return round(100.0 * flt(numerator) / denom, 2)


def iter_year_months(from_date, to_date):
	"""Yield ``(year, month)`` tuples for every calendar month intersecting ``[from_date, to_date]``."""
	start = getdate(from_date)
	end = getdate(to_date)
	y, m = start.year, start.month
	while (y, m) <= (end.year, end.month):
		yield y, m
		if m == 12:
			y += 1
			m = 1
		else:
			m += 1


def resolve_company(company=None):
	"""Resolve target company from explicit arg -> Settings -> Global Defaults -> first Company."""
	if company:
		if not frappe.db.exists("Company", company):
			frappe.throw(_("Company {0} does not exist.").format(frappe.bold(company)))
		return company

	resolved = (
		frappe.db.get_single_value("Inn Cashflow Settings", "default_company")
		or frappe.db.get_single_value("Global Defaults", "default_company")
		or frappe.db.get_value("Company", {}, "name")
	)
	if not resolved:
		frappe.throw(_("No Company is configured for Executive Cashflow."))
	return resolved


def resolve_default_date_range(company):
	"""Resolve default Closed-YTD range for *company*, falling back to current YTD (provisional)."""
	latest_closed = frappe.get_all(
		"Inn Cashflow Period Entry",
		filters={"company": company, "status": "Closed"},
		fields=["name", "fiscal_year", "period_start", "period_end"],
		order_by="period_end desc",
		limit=1,
	)
	if latest_closed:
		entry = latest_closed[0]
		fy_start = frappe.db.get_value("Fiscal Year", entry.fiscal_year, "year_start_date")
		from_date = getdate(fy_start) if fy_start else date(getdate(entry.period_end).year, 1, 1)
		to_date = getdate(entry.period_end)
		return from_date, to_date, "closed_ytd"

	today_date = getdate(today())
	fy = frappe.db.sql(
		"""
		SELECT year_start_date
		FROM `tabFiscal Year`
		WHERE disabled = 0
		  AND year_start_date <= %(today)s
		  AND year_end_date >= %(today)s
		ORDER BY year_start_date DESC
		LIMIT 1
		""",
		{"today": today_date},
		as_dict=True,
	)
	from_date = getdate(fy[0].year_start_date) if fy else date(today_date.year, 1, 1)
	return from_date, today_date, "current_ytd_provisional"


def _get_period_entries_in_range(from_date, to_date, company):
	return frappe.db.sql(
		"""
		SELECT name, company, fiscal_year, month, status,
		       period_start, period_end,
		       opening_bank_cash, actual_closing_bank_cash,
		       accrued_pb1_reference, accrued_service_charge_reference
		FROM `tabInn Cashflow Period Entry`
		WHERE company = %(company)s
		  AND period_start <= %(to_date)s
		  AND period_end >= %(from_date)s
		ORDER BY period_start ASC
		""",
		{"company": company, "from_date": getdate(from_date), "to_date": getdate(to_date)},
		as_dict=True,
	)


def _match_entry_for_month(entries, year, month):
	last_day = calendar.monthrange(year, month)[1]
	m_start = date(year, month, 1)
	m_end = date(year, month, last_day)
	for entry in entries:
		if getdate(entry.period_start) <= m_end and getdate(entry.period_end) >= m_start:
			return entry
	return None


def compute_bank_reconciliation(
	from_date,
	to_date,
	period_entries,
	total_cash_in,
	total_outflows,
	reconciliation_tolerance=DEFAULT_RECONCILIATION_TOLERANCE,
):
	"""Pure bank-anchor reconciliation across single-month or multi-month YTD ranges."""
	from_date = getdate(from_date)
	to_date = getdate(to_date)
	months = list(iter_year_months(from_date, to_date))

	closed_months = []
	open_or_missing_months = []
	for y, m in months:
		label = f"{y:04d}-{m:02d}"
		entry = _match_entry_for_month(period_entries, y, m)
		if entry and entry.status == "Closed":
			closed_months.append(label)
		else:
			open_or_missing_months.append(label)

	first_y, first_m = months[0]
	last_y, last_m = months[-1]
	first_entry = _match_entry_for_month(period_entries, first_y, first_m)
	last_entry = _match_entry_for_month(period_entries, last_y, last_m)

	has_opening_anchor = first_entry is not None
	opening_balance = flt(first_entry.opening_bank_cash) if first_entry else 0.0

	has_closing_anchor = bool(last_entry and last_entry.status == "Closed")
	actual_closing_balance = (
		flt(last_entry.actual_closing_bank_cash) if has_closing_anchor else None
	)

	# Provisional if any calendar month in range lacks a Closed entry, or if the
	# requested date slice does not align with the closed anchor period boundaries.
	boundary_aligned = bool(
		first_entry
		and last_entry
		and getdate(first_entry.period_start) == from_date
		and getdate(last_entry.period_end) == to_date
	)
	is_provisional = bool(open_or_missing_months) or not has_closing_anchor or not boundary_aligned

	total_cash_available = opening_balance + flt(total_cash_in)
	expected_sisa_saldo = total_cash_available - flt(total_outflows)
	tolerance = flt(reconciliation_tolerance)

	if is_provisional:
		selisih_unrecorded = (
			actual_closing_balance - expected_sisa_saldo
			if actual_closing_balance is not None
			else None
		)
		reconciliation_status = "provisional"
	else:
		selisih_unrecorded = actual_closing_balance - expected_sisa_saldo
		reconciliation_status = (
			"reconciled" if abs(selisih_unrecorded) <= tolerance else "variance"
		)

	return {
		"opening_balance": opening_balance,
		"total_cash_available": total_cash_available,
		"total_outflows": flt(total_outflows),
		"expected_sisa_saldo": expected_sisa_saldo,
		"expected_sisa_saldo_pct": safe_percentage(expected_sisa_saldo, total_cash_available),
		"actual_closing_balance": actual_closing_balance,
		"selisih_unrecorded": selisih_unrecorded,
		"reconciliation_tolerance": tolerance,
		"reconciliation_status": reconciliation_status,
		"is_provisional": is_provisional,
		"has_opening_anchor": has_opening_anchor,
		"has_closing_anchor": has_closing_anchor,
		"closed_months": closed_months,
		"open_or_missing_months": open_or_missing_months,
	}


def build_cashflow_summary(from_date=None, to_date=None, company=None):
	"""Assemble the complete consolidation-ready Executive Cashflow summary payload."""
	resolved_company = resolve_company(company)

	if not from_date and not to_date:
		start_date, end_date, preset = resolve_default_date_range(resolved_company)
	else:
		start_date = getdate(from_date or to_date)
		end_date = getdate(to_date or from_date)
		if start_date > end_date:
			frappe.throw(_("From Date ({0}) cannot be after To Date ({1}).").format(start_date, end_date))
		preset = "custom"

	settings = frappe.get_single("Inn Cashflow Settings")
	tolerance = (
		flt(settings.reconciliation_tolerance)
		if settings.reconciliation_tolerance is not None
		else DEFAULT_RECONCILIATION_TOLERANCE
	)
	currency = frappe.get_cached_value("Company", resolved_company, "default_currency") or "IDR"
	hotel_title = (settings.hotel_title or "").strip() or resolved_company
	hotel_subtitle = (settings.hotel_subtitle or "").strip() or "Executive Cashflow Summary"

	period_entries = _get_period_entries_in_range(start_date, end_date, resolved_company)
	inflows = calculate_inflows(start_date, end_date, company=resolved_company)
	outflows = calculate_outflows(start_date, end_date, company=resolved_company)
	recon = compute_bank_reconciliation(
		from_date=start_date,
		to_date=end_date,
		period_entries=period_entries,
		total_cash_in=inflows["total_cash_in"],
		total_outflows=outflows["total_outflows"],
		reconciliation_tolerance=tolerance,
	)

	total_cash_available = recon["total_cash_available"]
	for bucket in outflows["buckets"]:
		bucket["pct_of_available"] = safe_percentage(bucket["total_amount"], total_cash_available)
	outflows["total_outflows_pct"] = safe_percentage(outflows["total_outflows"], total_cash_available)

	accrued_refs = get_accrued_references(resolved_company, start_date, end_date)

	return {
		"schema_version": SCHEMA_VERSION,
		"company": resolved_company,
		"hotel_title": hotel_title,
		"hotel_subtitle": hotel_subtitle,
		"currency": currency,
		"period": {
			"from_date": str(start_date),
			"to_date": str(end_date),
			"preset": preset,
			"is_provisional": recon["is_provisional"],
			"closed_months": recon["closed_months"],
			"open_or_missing_months": recon["open_or_missing_months"],
		},
		"inflows": inflows,
		"outflows": outflows,
		"reconciliation": {
			"opening_balance": recon["opening_balance"],
			"total_cash_available": recon["total_cash_available"],
			"total_outflows": recon["total_outflows"],
			"expected_sisa_saldo": recon["expected_sisa_saldo"],
			"expected_sisa_saldo_pct": recon["expected_sisa_saldo_pct"],
			"actual_closing_balance": recon["actual_closing_balance"],
			"selisih_unrecorded": recon["selisih_unrecorded"],
			"reconciliation_tolerance": recon["reconciliation_tolerance"],
			"reconciliation_status": recon["reconciliation_status"],
			"is_provisional": recon["is_provisional"],
			"has_opening_anchor": recon["has_opening_anchor"],
			"has_closing_anchor": recon["has_closing_anchor"],
		},
		"accrued_references": {
			"pb1_accrued": accrued_refs["accrued_pb1_reference"],
			"service_charge_accrued": accrued_refs["accrued_service_charge_reference"],
		},
	}
