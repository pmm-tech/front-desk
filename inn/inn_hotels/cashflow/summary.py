# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Bank-Anchored Executive Cashflow Summary & Reconciliation Engine.

The canonical Phase 3 JSON contract (fields, types, units, provisional and
variance flags) lives in ``docs/cashflow_dashboard_api.md``.
"""

import calendar
from datetime import date

import frappe
from frappe import _
from frappe.permissions import get_user_permissions
from frappe.utils import flt, getdate, today

from inn.inn_hotels.cashflow.inflows import calculate_inflows
from inn.inn_hotels.cashflow.outflows import calculate_outflows
from inn.inn_hotels.cashflow.periods import validate_month_aligned_range
from inn.inn_hotels.doctype.inn_cashflow_period_entry.inn_cashflow_period_entry import (
	get_accrued_references,
)

SCHEMA_VERSION = "1.0"
DEFAULT_RECONCILIATION_TOLERANCE = 100000.0
ZERO_EPSILON = 0.005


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
		_assert_company_user_permission(company)
		return company

	resolved = (
		frappe.db.get_single_value("Inn Cashflow Settings", "default_company")
		or frappe.db.get_single_value("Global Defaults", "default_company")
		or frappe.db.get_value("Company", {}, "name")
	)
	if not resolved:
		frappe.throw(_("No Company is configured for Executive Cashflow."))
	_assert_company_user_permission(resolved)
	return resolved


def _assert_company_user_permission(company):
	"""Enforce Frappe Company User Permissions when the user has restricted companies.

	Role access (``ensure_cashflow_permission``) gates the endpoint; users with
	Company-level User Permission restrictions must additionally only query a
	company they are permitted to see. Users with no Company User Permission
	restrictions retain role-based access to any company.
	"""
	user = frappe.session.user
	if not user or user == "Administrator":
		return
	permitted = get_user_permissions(user=user).get("Company")
	if permitted is None:
		return
	allowed = {row.get("doc") or row.get("name") for row in permitted}
	if company not in allowed:
		frappe.throw(
			_("You do not have permission to access Company {0}.").format(frappe.bold(company)),
			frappe.PermissionError,
		)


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


def _is_missing_bank_balance(value):
	"""Return True when a stored bank & cash anchor has no value.

	The Currency columns are NOT NULL with a 0 default in Frappe, so a balance
	that was never entered arrives as 0 (or None in pure/raw fixtures). Both
	mean "missing" for reconciliation purposes.
	"""
	return value is None or abs(flt(value)) <= ZERO_EPSILON


def _entry_label(entry):
	start = getdate(entry.get("period_start"))
	return f"{start.year:04d}-{start.month:02d}"


def _match_entry_for_month(entries, year, month):
	last_day = calendar.monthrange(year, month)[1]
	m_start = date(year, month, 1)
	m_end = date(year, month, last_day)
	for entry in entries:
		if getdate(entry.period_start) <= m_end and getdate(entry.period_end) >= m_start:
			return entry
	return None


def _evaluate_period_state(from_date, to_date, period_entries):
	"""Evaluate Closed/Draft months, anchors and provisional reasons for a range."""
	from_date = getdate(from_date)
	to_date = getdate(to_date)
	months = list(iter_year_months(from_date, to_date))

	closed_months = []
	open_or_missing_months = []
	provisional_reasons = []
	for y, m in months:
		label = f"{y:04d}-{m:02d}"
		entry = _match_entry_for_month(period_entries, y, m)
		if entry and entry.status == "Closed":
			closed_months.append(label)
		else:
			open_or_missing_months.append(label)
			if entry:
				provisional_reasons.append(
					f"Period {label} is {entry.status or 'Draft'}, not Closed."
				)
			else:
				provisional_reasons.append(f"No period entry exists for {label}.")

	first_y, first_m = months[0]
	last_y, last_m = months[-1]
	first_entry = _match_entry_for_month(period_entries, first_y, first_m)
	last_entry = _match_entry_for_month(period_entries, last_y, last_m)

	opening_missing = bool(
		first_entry is not None and _is_missing_bank_balance(first_entry.get("opening_bank_cash"))
	)
	closing_missing = bool(
		last_entry is not None
		and last_entry.status == "Closed"
		and _is_missing_bank_balance(last_entry.get("actual_closing_bank_cash"))
	)
	has_opening_anchor = bool(first_entry is not None and not opening_missing)
	has_closing_anchor = bool(
		last_entry is not None and last_entry.status == "Closed" and not closing_missing
	)

	if opening_missing:
		provisional_reasons.append(
			"Opening bank & cash balance is missing for period "
			f"{_entry_label(first_entry)} ({first_entry.name})."
		)
	if closing_missing:
		provisional_reasons.append(
			"Closing bank & cash balance is missing for Closed period "
			f"{_entry_label(last_entry)} ({last_entry.name})."
		)

	boundary_aligned = bool(
		first_entry is not None
		and last_entry is not None
		and getdate(first_entry.period_start) == from_date
		and getdate(last_entry.period_end) == to_date
	)
	if first_entry is not None and last_entry is not None and not boundary_aligned:
		provisional_reasons.append(
			f"Date range {from_date} to {to_date} does not align with period "
			f"boundaries ({getdate(first_entry.period_start)} to "
			f"{getdate(last_entry.period_end)})."
		)

	is_provisional = bool(
		open_or_missing_months
		or not has_opening_anchor
		or not has_closing_anchor
		or not boundary_aligned
	)
	return {
		"first_entry": first_entry,
		"last_entry": last_entry,
		"closed_months": closed_months,
		"open_or_missing_months": open_or_missing_months,
		"provisional_reasons": provisional_reasons,
		"has_opening_anchor": has_opening_anchor,
		"has_closing_anchor": has_closing_anchor,
		"opening_missing": opening_missing,
		"closing_missing": closing_missing,
		"boundary_aligned": boundary_aligned,
		"is_provisional": is_provisional,
	}


def build_period_payload(from_date, to_date, period_entries, preset="custom"):
	"""Return the canonical ``period`` contract shared by summary and drilldowns."""
	state = _evaluate_period_state(from_date, to_date, period_entries)
	reasons = state["provisional_reasons"]
	return {
		"from_date": str(getdate(from_date)),
		"to_date": str(getdate(to_date)),
		"preset": preset,
		"is_provisional": state["is_provisional"],
		"closed_months": state["closed_months"],
		"open_or_missing_months": state["open_or_missing_months"],
		"provisional_reasons": reasons,
		"banner_reason": " ".join(reasons) if state["is_provisional"] else "",
	}


def get_period_payload(from_date, to_date, company, preset="custom"):
	"""Load period entries for *company* and return the canonical ``period`` payload."""
	entries = _get_period_entries_in_range(from_date, to_date, company)
	return build_period_payload(from_date, to_date, entries, preset=preset)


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
	state = _evaluate_period_state(from_date, to_date, period_entries)
	first_entry = state["first_entry"]
	last_entry = state["last_entry"]
	has_opening_anchor = state["has_opening_anchor"]
	has_closing_anchor = state["has_closing_anchor"]
	is_provisional = state["is_provisional"]

	if first_entry is None:
		# No period entry at all: preserve the historical zero-opening fallback
		# while still marking the result provisional through the missing months.
		opening_balance = 0.0
	elif has_opening_anchor:
		opening_balance = flt(first_entry.opening_bank_cash)
	else:
		opening_balance = None

	actual_closing_balance = (
		flt(last_entry.actual_closing_bank_cash)
		if has_closing_anchor and last_entry is not None
		else None
	)

	if opening_balance is None:
		total_cash_available = None
		expected_sisa_saldo = None
		expected_sisa_saldo_pct = None
	else:
		total_cash_available = opening_balance + flt(total_cash_in)
		expected_sisa_saldo = total_cash_available - flt(total_outflows)
		expected_sisa_saldo_pct = safe_percentage(expected_sisa_saldo, total_cash_available)
	tolerance = flt(reconciliation_tolerance)

	if is_provisional:
		selisih_unrecorded = (
			actual_closing_balance - expected_sisa_saldo
			if actual_closing_balance is not None and expected_sisa_saldo is not None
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
		"expected_sisa_saldo_pct": expected_sisa_saldo_pct,
		"actual_closing_balance": actual_closing_balance,
		"selisih_unrecorded": selisih_unrecorded,
		"reconciliation_tolerance": tolerance,
		"reconciliation_status": reconciliation_status,
		"is_provisional": is_provisional,
		"has_opening_anchor": has_opening_anchor,
		"has_closing_anchor": has_closing_anchor,
		"closed_months": state["closed_months"],
		"open_or_missing_months": state["open_or_missing_months"],
		"provisional_reasons": state["provisional_reasons"],
		"banner_reason": (
			" ".join(state["provisional_reasons"]) if state["is_provisional"] else ""
		),
	}


def build_cashflow_summary(from_date=None, to_date=None, company=None):
	"""Assemble the complete consolidation-ready Executive Cashflow summary payload."""
	resolved_company = resolve_company(company)

	if not from_date and not to_date:
		start_date, end_date, preset = resolve_default_date_range(resolved_company)
	else:
		start_date, end_date = validate_month_aligned_range(from_date, to_date)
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
	require_full_months = preset == "custom"
	inflows = calculate_inflows(
		start_date,
		end_date,
		company=resolved_company,
		require_full_months=require_full_months,
	)
	outflows = calculate_outflows(
		start_date,
		end_date,
		company=resolved_company,
		require_full_months=require_full_months,
	)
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
	period_payload = build_period_payload(
		start_date, end_date, period_entries, preset=preset
	)

	return {
		"schema_version": SCHEMA_VERSION,
		"company": resolved_company,
		"hotel_title": hotel_title,
		"hotel_subtitle": hotel_subtitle,
		"currency": currency,
		"period": period_payload,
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
			"provisional_reasons": recon["provisional_reasons"],
			"banner_reason": recon["banner_reason"],
		},
		"accrued_references": {
			"pb1_accrued": accrued_refs["accrued_pb1_reference"],
			"service_charge_accrued": accrued_refs["accrued_service_charge_reference"],
		},
	}
