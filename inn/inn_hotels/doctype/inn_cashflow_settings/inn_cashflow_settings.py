# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt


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
