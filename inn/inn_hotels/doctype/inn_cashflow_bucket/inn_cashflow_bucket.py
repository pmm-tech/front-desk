# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


class InnCashflowBucket(Document):
	def validate(self):
		self.validate_color_hex()
		mapped_accounts, excluded_accounts = self.validate_account_tables()
		self.validate_required_accounts(mapped_accounts)
		self.validate_account_companies(mapped_accounts | excluded_accounts)
		self.validate_no_duplicate_active_accounts(mapped_accounts)

	def validate_color_hex(self):
		if not self.color_hex:
			return
		self.color_hex = self.color_hex.strip()
		if not HEX_COLOR_RE.match(self.color_hex):
			frappe.throw(
				_("Color (Hex) must be a valid 6-digit hex color code (e.g. #2B4C7E), got {0}.").format(
					frappe.bold(self.color_hex)
				)
			)

	def validate_account_tables(self):
		mapped = self._collect_unique_accounts("accounts", _("Mapped GL Accounts"))
		excluded = self._collect_unique_accounts("excluded_accounts", _("Excluded GL Accounts"))

		overlap = sorted(mapped & excluded)
		if overlap:
			frappe.throw(
				_("Account(s) cannot be both mapped and excluded in the same bucket: {0}.").format(
					", ".join(frappe.bold(acc) for acc in overlap)
				)
			)
		return mapped, excluded

	def _collect_unique_accounts(self, fieldname, label):
		seen = set()
		for row in self.get(fieldname) or []:
			account = (row.account or "").strip()
			if not account:
				continue
			if account in seen:
				frappe.throw(
					_("Duplicate Account {0} in {1} (row {2}).").format(
						frappe.bold(account), label, row.idx
					)
				)
			seen.add(account)
		return seen

	def validate_required_accounts(self, mapped_accounts):
		if self.source_type == "GL" and not mapped_accounts:
			frappe.throw(
				_("At least one Mapped GL Account is required when Source Type is {0}.").format(
					frappe.bold("GL")
				)
			)

	def validate_account_companies(self, all_accounts):
		if not self.company or not all_accounts:
			return
		rows = frappe.get_all(
			"Account",
			filters={"name": ["in", sorted(all_accounts)]},
			fields=["name", "company"],
		)
		wrong = [r for r in rows if r.company and r.company != self.company]
		if wrong:
			details = ", ".join(f"{r.name} ({r.company})" for r in wrong)
			frappe.throw(
				_("Mapped/excluded accounts must belong to company {0}: {1}.").format(
					frappe.bold(self.company), details
				)
			)

	def validate_no_duplicate_active_accounts(self, mapped_accounts):
		if not cint(self.is_active) or not mapped_accounts:
			return

		conflicts = frappe.db.sql(
			"""
			SELECT ba.account, b.name AS bucket
			FROM `tabInn Cashflow Bucket Account` ba
			INNER JOIN `tabInn Cashflow Bucket` b ON b.name = ba.parent
			WHERE ba.parenttype = 'Inn Cashflow Bucket'
			  AND ba.parentfield = 'accounts'
			  AND b.is_active = 1
			  AND b.name != %(current_name)s
			  AND ba.account IN %(accounts)s
			ORDER BY ba.account, b.name
			""",
			{
				"current_name": "" if self.is_new() else (self.name or ""),
				"accounts": tuple(sorted(mapped_accounts)),
			},
			as_dict=True,
		)
		if conflicts:
			conflict_text = ", ".join(
				f"{frappe.bold(row.account)} (already in {frappe.bold(row.bucket)})"
				for row in conflicts
			)
			frappe.throw(
				_("Account(s) cannot be mapped to multiple active Inn Cashflow Buckets: {0}.").format(
					conflict_text
				)
			)
