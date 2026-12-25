# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt

import calendar
from datetime import date
import math
import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, flt, getdate

from inn.inn_hotels.cashflow.gl_utils import gl_closing_exclusion_sql
from inn.inn_hotels.doctype.inn_cashflow_settings.inn_cashflow_settings import (
	ALLOWED_CASHFLOW_ROLES,
	ensure_cashflow_permission,
)

VALID_DIRECTIONS = frozenset({"Inflow", "Outflow"})
_INT_STR_RE = re.compile(r"^[+-]?\d+$")


def _parse_month(month):
	"""Parse month into an integer 1..12; accepts int, zero-padded strings ('09'), and whole floats (9.0)."""
	if isinstance(month, bool) or month is None:
		frappe.throw(_("Month must be an integer between 1 and 12 (got {0}).").format(month))

	if isinstance(month, int):
		month_int = month
	elif isinstance(month, float):
		if not math.isfinite(month) or not month.is_integer():
			frappe.throw(_("Month must be an integer between 1 and 12 (got {0}).").format(month))
		month_int = int(month)
	else:
		raw = str(month).strip()
		if not raw:
			frappe.throw(_("Month must be an integer between 1 and 12 (got {0}).").format(month))
		try:
			if _INT_STR_RE.match(raw):
				month_int = int(raw, 10)
			else:
				fval = float(raw)
				if not math.isfinite(fval) or not fval.is_integer():
					raise ValueError
				month_int = int(fval)
		except ValueError:
			frappe.throw(_("Month must be an integer between 1 and 12 (got {0}).").format(month))

	if month_int < 1 or month_int > 12:
		frappe.throw(_("Month must be an integer between 1 and 12 (got {0}).").format(month))
	return month_int


def derive_period_dates(fiscal_year, month):
	"""Return (period_start, period_end) as date objects for (fiscal_year, month 1..12)."""
	month_int = _parse_month(month)

	if not fiscal_year:
		frappe.throw(_("Fiscal Year is required to derive period dates."))

	fy = frappe.db.get_value(
		"Fiscal Year", fiscal_year, ["year_start_date", "year_end_date"], as_dict=True
	)
	if not fy:
		frappe.throw(_("Fiscal Year {0} does not exist.").format(frappe.bold(fiscal_year)))

	fy_start = getdate(fy.year_start_date)
	fy_end = getdate(fy.year_end_date)

	partial_match = None
	for year in range(fy_start.year, fy_end.year + 1):
		last_day = calendar.monthrange(year, month_int)[1]
		m_start = date(year, month_int, 1)
		m_end = date(year, month_int, last_day)
		if m_start >= fy_start and m_end <= fy_end:
			return m_start, m_end
		if m_start <= fy_end and m_end >= fy_start and partial_match is None:
			partial_match = (max(m_start, fy_start), min(m_end, fy_end))

	if partial_match:
		return partial_match

	frappe.throw(
		_("Month {0} does not fall within Fiscal Year {1} ({2} to {3}).").format(
			month_int, frappe.bold(fiscal_year), fy_start, fy_end
		)
	)


def get_previous_closed_period(company, period_start, exclude_name=None):
	"""Return the immediately preceding Closed period entry for *company*, if any."""
	if not company or not period_start:
		return None

	prev_end = add_days(getdate(period_start), -1)
	filters = {
		"company": company,
		"status": "Closed",
		"period_end": prev_end,
	}
	if exclude_name:
		filters["name"] = ["!=", exclude_name]

	rows = frappe.get_all(
		"Inn Cashflow Period Entry",
		filters=filters,
		fields=["name", "actual_closing_bank_cash"],
		limit=1,
	)
	return rows[0] if rows else None


def get_accrued_gl_amount(company, account, period_start, period_end):
	"""Return net accrued credit from operating (non-opening, non-closing) GL Entries."""
	if not company or not account or not period_start or not period_end:
		return 0.0

	acc_info = frappe.db.get_value(
		"Account", account, ["lft", "rgt", "is_group", "company"], as_dict=True
	)
	if not acc_info:
		return 0.0

	params = {
		"company": company,
		"period_start": getdate(period_start),
		"period_end": getdate(period_end),
	}
	if cint(acc_info.is_group):
		params["lft"] = acc_info.lft
		params["rgt"] = acc_info.rgt
		params["acc_company"] = acc_info.company
		row = frappe.db.sql(
			f"""
			SELECT COALESCE(SUM(gle.credit - gle.debit), 0) AS net_credit
			FROM `tabGL Entry` gle
			INNER JOIN `tabAccount` acc ON acc.name = gle.account
			WHERE gle.is_cancelled = 0
			  AND IFNULL(gle.is_opening, 'No') = 'No'
			  {gl_closing_exclusion_sql("gle")}
			  AND gle.company = %(company)s
			  AND acc.company = %(acc_company)s
			  AND acc.lft >= %(lft)s
			  AND acc.rgt <= %(rgt)s
			  AND gle.posting_date BETWEEN %(period_start)s AND %(period_end)s
			""",
			params,
			as_dict=True,
		)
	else:
		params["account"] = account
		row = frappe.db.sql(
			f"""
			SELECT COALESCE(SUM(gle.credit - gle.debit), 0) AS net_credit
			FROM `tabGL Entry` gle
			WHERE gle.is_cancelled = 0
			  AND IFNULL(gle.is_opening, 'No') = 'No'
			  {gl_closing_exclusion_sql("gle")}
			  AND gle.company = %(company)s
			  AND gle.account = %(account)s
			  AND gle.posting_date BETWEEN %(period_start)s AND %(period_end)s
			""",
			params,
			as_dict=True,
		)

	return flt(row[0].net_credit) if row else 0.0


def get_accrued_references(company, period_start, period_end):
	"""Read configured PB1 and Service Charge reference accounts and compute accrued GL totals."""
	pb1_account = frappe.db.get_single_value("Inn Cashflow Settings", "pb1_reference_account")
	sc_account = frappe.db.get_single_value("Inn Cashflow Settings", "service_charge_reference_account")
	return {
		"accrued_pb1_reference": get_accrued_gl_amount(company, pb1_account, period_start, period_end),
		"accrued_service_charge_reference": get_accrued_gl_amount(
			company, sc_account, period_start, period_end
		),
	}


@frappe.whitelist()
def get_period_defaults(company, fiscal_year, month, exclude_name=None):
	"""Return derived period dates, auto-carried opening balance, and GL accrued references."""
	ensure_cashflow_permission()

	period_start, period_end = derive_period_dates(fiscal_year, month)
	prev = get_previous_closed_period(company, period_start, exclude_name=exclude_name)
	refs = get_accrued_references(company, period_start, period_end)

	return {
		"period_start": str(period_start),
		"period_end": str(period_end),
		"opening_bank_cash": (
			flt(prev.actual_closing_bank_cash)
			if prev and abs(flt(prev.actual_closing_bank_cash)) > 0.005
			else None
		),
		"previous_period_entry": prev.name if prev else None,
		"accrued_pb1_reference": refs["accrued_pb1_reference"],
		"accrued_service_charge_reference": refs["accrued_service_charge_reference"],
	}


class InnCashflowPeriodEntry(Document):
	def autoname(self):
		abbr = frappe.get_cached_value("Company", self.company, "abbr") or self.company
		month_int = _parse_month(self.month)
		self.name = f"CF-{abbr}-{self.fiscal_year}-{month_int:02d}"

	def before_validate(self):
		self.set_period_dates()
		self.prefill_opening_balance_if_new()
		self.populate_accrued_references()

	def validate(self):
		self.validate_immutable_period_key()
		self.validate_period_uniqueness()
		self.validate_manual_lines()

	def set_period_dates(self):
		month_int = _parse_month(self.month)
		period_start, period_end = derive_period_dates(self.fiscal_year, month_int)
		self.month = month_int
		self.period_start = period_start
		self.period_end = period_end

	def prefill_opening_balance_if_new(self):
		if not self.is_new():
			return
		if self.opening_bank_cash is not None:
			return
		prev = get_previous_closed_period(self.company, self.period_start, exclude_name=self.name)
		if prev and abs(flt(prev.actual_closing_bank_cash)) > 0.005:
			self.opening_bank_cash = flt(prev.actual_closing_bank_cash)

	def populate_accrued_references(self):
		refs = get_accrued_references(self.company, self.period_start, self.period_end)
		self.accrued_pb1_reference = refs["accrued_pb1_reference"]
		self.accrued_service_charge_reference = refs["accrued_service_charge_reference"]

	def validate_immutable_period_key(self):
		if self.is_new() or self.flags.in_insert or not self.name:
			return
		prev = frappe.db.get_value(
			"Inn Cashflow Period Entry",
			self.name,
			["company", "fiscal_year", "month"],
			as_dict=True,
		)
		if not prev:
			return
		if (
			prev.company != self.company
			or prev.fiscal_year != self.fiscal_year
			or cint(prev.month) != cint(self.month)
		):
			frappe.throw(
				_(
					"Company, Fiscal Year, and Month cannot be modified after creation. "
					"Create a new Inn Cashflow Period Entry for the target period instead."
				)
			)

	def validate_period_uniqueness(self):
		filters = {
			"company": self.company,
			"fiscal_year": self.fiscal_year,
			"month": cint(self.month),
		}
		if not self.is_new() and self.name:
			filters["name"] = ["!=", self.name]
		existing = frappe.db.exists("Inn Cashflow Period Entry", filters)
		if existing:
			frappe.throw(
				_(
					"An Inn Cashflow Period Entry already exists for Company {0}, Fiscal Year {1}, Month {2} ({3})."
				).format(
					frappe.bold(self.company),
					frappe.bold(self.fiscal_year),
					cint(self.month),
					frappe.bold(existing),
				)
			)

	def validate_manual_lines(self):
		for row in self.get("manual_lines") or []:
			if row.direction not in VALID_DIRECTIONS:
				frappe.throw(
					_("Row {0}: Direction must be either Inflow or Outflow.").format(row.idx)
				)
			if row.direction == "Outflow" and not row.bucket:
				frappe.throw(
					_("Row {0} ({1}): Bucket is required for Outflow manual lines.").format(
						row.idx, frappe.bold(row.category_label or "")
					)
				)
			if flt(row.amount) <= 0:
				frappe.throw(
					_("Row {0} ({1}): Amount must be greater than zero.").format(
						row.idx, frappe.bold(row.category_label or "")
					)
				)
			if row.bucket:
				bucket_company = frappe.db.get_value("Inn Cashflow Bucket", row.bucket, "company")
				if bucket_company and bucket_company != self.company:
					frappe.throw(
						_("Row {0}: Bucket {1} belongs to company {2}, not {3}.").format(
							row.idx,
							frappe.bold(row.bucket),
							frappe.bold(bucket_company),
							frappe.bold(self.company),
						)
					)
