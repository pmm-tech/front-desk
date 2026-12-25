# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def expand_account_tree(accounts):
	"""Return all Account names at or under *accounts* using ERPNext nested-set (lft, rgt)."""
	if not accounts:
		return set()

	roots = frappe.get_all(
		"Account",
		filters={"name": ["in", sorted(accounts)]},
		fields=["name", "company", "lft", "rgt", "is_group"],
	)
	expanded = set()
	for acc in roots:
		expanded.add(acc.name)
		if cint(acc.is_group) and acc.lft is not None and acc.rgt is not None:
			descendants = frappe.db.sql(
				"""
				SELECT name
				FROM `tabAccount`
				WHERE company = %(company)s
				  AND lft >= %(lft)s
				  AND rgt <= %(rgt)s
				""",
				{"company": acc.company, "lft": acc.lft, "rgt": acc.rgt},
				pluck="name",
			)
			expanded.update(descendants)
	return expanded


def get_effective_bucket_accounts(mapped_accounts, excluded_accounts=None):
	"""Return the effective set of accounts covered by a bucket: tree(mapped) - tree(excluded)."""
	mapped_tree = expand_account_tree(mapped_accounts)
	if not mapped_tree:
		return set()
	excluded_tree = expand_account_tree(excluded_accounts) if excluded_accounts else set()
	return mapped_tree - excluded_tree


class InnCashflowBucket(Document):
	def validate(self):
		self.validate_color_hex()
		mapped_accounts, excluded_accounts = self.validate_account_tables()
		self.validate_account_companies(mapped_accounts | excluded_accounts)
		effective_accounts = get_effective_bucket_accounts(mapped_accounts, excluded_accounts)
		self.validate_required_accounts(mapped_accounts, effective_accounts)
		self.validate_no_duplicate_active_accounts(effective_accounts)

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

	def validate_required_accounts(self, mapped_accounts, effective_accounts):
		if self.source_type == "GL":
			if not mapped_accounts:
				frappe.throw(
					_("At least one Mapped GL Account is required when Source Type is {0}.").format(
						frappe.bold("GL")
					)
				)
			if not effective_accounts:
				frappe.throw(
					_(
						"All Mapped GL Accounts in this GL bucket are excluded by Excluded GL Accounts."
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

	def validate_no_duplicate_active_accounts(self, self_effective_accounts):
		if not cint(self.is_active) or not self_effective_accounts:
			return

		current_name = "" if self.is_new() else (self.name or "")
		other_rows = frappe.db.sql(
			"""
			SELECT b.name AS bucket, ba.parentfield, ba.account
			FROM `tabInn Cashflow Bucket` b
			INNER JOIN `tabInn Cashflow Bucket Account` ba
				ON ba.parent = b.name AND ba.parenttype = 'Inn Cashflow Bucket'
			WHERE b.is_active = 1
			  AND b.name != %(current_name)s
			ORDER BY b.name, ba.idx
			""",
			{"current_name": current_name},
			as_dict=True,
		)
		if not other_rows:
			return

		other_buckets = {}
		for row in other_rows:
			entry = other_buckets.setdefault(row.bucket, {"accounts": set(), "excluded_accounts": set()})
			if row.parentfield == "accounts":
				entry["accounts"].add(row.account)
			elif row.parentfield == "excluded_accounts":
				entry["excluded_accounts"].add(row.account)

		conflicts = []
		for bucket_name in sorted(other_buckets):
			entry = other_buckets[bucket_name]
			if not entry["accounts"]:
				continue
			other_effective = get_effective_bucket_accounts(
				entry["accounts"], entry["excluded_accounts"]
			)
			overlap = sorted(self_effective_accounts & other_effective)
			for acc in overlap:
				conflicts.append((acc, bucket_name))

		if conflicts:
			conflict_text = ", ".join(
				f"{frappe.bold(acc)} (already in {frappe.bold(bucket)})"
				for acc, bucket in conflicts
			)
			frappe.throw(
				_("Account(s) cannot be mapped to multiple active Inn Cashflow Buckets: {0}.").format(
					conflict_text
				)
			)
