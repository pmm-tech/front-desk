# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt

ALLOWED_CASHFLOW_ROLES = frozenset({"System Manager", "Hotel Manager", "Accounts Manager"})
DEFAULT_SEARCH_PAGE_LEN = 20
MAX_SEARCH_PAGE_LEN = 100


def _normalize_search_pagination(start, page_len):
	safe_start = max(0, cint(start))
	raw_len = cint(page_len)
	safe_len = DEFAULT_SEARCH_PAGE_LEN if raw_len <= 0 else min(raw_len, MAX_SEARCH_PAGE_LEN)
	return safe_start, safe_len


def ensure_cashflow_permission():
	"""Raise PermissionError unless current user is Administrator or holds an allowed Cashflow role."""
	if frappe.session.user == "Administrator":
		return
	user_roles = set(frappe.get_roles(frappe.session.user))
	if not (user_roles & ALLOWED_CASHFLOW_ROLES):
		frappe.throw(
			_("You do not have permission to access Executive Cashflow data."),
			frappe.PermissionError,
		)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def search_cashflow_accounts(doctype, txt, searchfield, start, page_len, filters):
	"""Role-gated Account link search so Hotel Manager users without Accounting roles can configure Cashflow."""
	ensure_cashflow_permission()
	filters = filters or {}
	raw_company = filters.get("company") if isinstance(filters, dict) else None
	if raw_company is not None and not isinstance(raw_company, str):
		frappe.throw(_("Company filter must be a string."))
	company = raw_company.strip() if isinstance(raw_company, str) else ""

	safe_start, safe_len = _normalize_search_pagination(start, page_len)
	conditions = ["disabled = 0"]
	params = {
		"txt": f"%{txt or ''}%",
		"start": safe_start,
		"page_len": safe_len,
	}
	if company:
		conditions.append("company = %(company)s")
		params["company"] = company
	conditions.append(
		"(name LIKE %(txt)s OR account_name LIKE %(txt)s OR IFNULL(account_number, '') LIKE %(txt)s)"
	)

	return frappe.db.sql(
		f"""
		SELECT name, account_name, company
		FROM `tabAccount`
		WHERE {' AND '.join(conditions)}
		ORDER BY IFNULL(account_number, name) ASC, name ASC
		LIMIT %(page_len)s OFFSET %(start)s
		""",
		params,
	)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def search_cashflow_modes_of_payment(doctype, txt, searchfield, start, page_len, filters):
	"""Role-gated Mode of Payment link search for Executive Cashflow settings."""
	ensure_cashflow_permission()
	safe_start, safe_len = _normalize_search_pagination(start, page_len)
	params = {
		"txt": f"%{txt or ''}%",
		"start": safe_start,
		"page_len": safe_len,
	}
	return frappe.db.sql(
		"""
		SELECT name, type
		FROM `tabMode of Payment`
		WHERE enabled = 1
		  AND name LIKE %(txt)s
		ORDER BY name ASC
		LIMIT %(page_len)s OFFSET %(start)s
		""",
		params,
	)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def search_cashflow_fiscal_years(doctype, txt, searchfield, start, page_len, filters):
	"""Role-gated Fiscal Year link search for Executive Cashflow Period Entries."""
	ensure_cashflow_permission()
	safe_start, safe_len = _normalize_search_pagination(start, page_len)
	params = {
		"txt": f"%{txt or ''}%",
		"start": safe_start,
		"page_len": safe_len,
	}
	return frappe.db.sql(
		"""
		SELECT name, year_start_date, year_end_date
		FROM `tabFiscal Year`
		WHERE disabled = 0
		  AND name LIKE %(txt)s
		ORDER BY year_start_date DESC, name DESC
		LIMIT %(page_len)s OFFSET %(start)s
		""",
		params,
	)


class InnCashflowSettings(Document):
	def validate(self):
		self.validate_reconciliation_tolerance()
		self.validate_non_cash_modes()
		self.validate_reference_accounts()

	def validate_reconciliation_tolerance(self):
		if self.reconciliation_tolerance is not None and flt(self.reconciliation_tolerance) < 0:
			frappe.throw(_("Reconciliation Tolerance cannot be negative."))

	def validate_non_cash_modes(self):
		seen = set()
		for row in self.get("non_cash_modes") or []:
			mode = (row.mode_of_payment or "").strip()
			if not mode:
				continue
			if mode in seen:
				frappe.throw(
					_("Duplicate Mode of Payment {0} in Non-Cash / Receivable Modes (row {1}).").format(
						frappe.bold(mode), row.idx
					)
				)
			seen.add(mode)

	def validate_reference_accounts(self):
		if not self.default_company:
			return
		for fieldname, label in (
			("pb1_reference_account", _("PB1 Reference Account")),
			("service_charge_reference_account", _("Service Charge Reference Account")),
		):
			account = self.get(fieldname)
			if not account:
				continue
			account_company = frappe.db.get_value("Account", account, "company")
			if account_company and account_company != self.default_company:
				frappe.throw(
					_("{0} ({1}) belongs to company {2}, not Default Company {3}.").format(
						label,
						frappe.bold(account),
						frappe.bold(account_company),
						frappe.bold(self.default_company),
					)
				)
