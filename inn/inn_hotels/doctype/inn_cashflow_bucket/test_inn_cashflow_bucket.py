# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Tests for Inn Cashflow Bucket, Inn Cashflow Settings, and role-gated link search."""

import unittest

import frappe
from frappe.desk.search import search_link

from inn.inn_hotels.doctype.inn_cashflow_settings.inn_cashflow_settings import (
	search_cashflow_accounts,
	search_cashflow_fiscal_years,
	search_cashflow_modes_of_payment,
)

ALLOWED_ROLES = {"System Manager", "Hotel Manager", "Accounts Manager"}


def _ensure_role(role_name):
	if not frappe.db.exists("Role", role_name):
		frappe.get_doc({"doctype": "Role", "role_name": role_name}).insert(ignore_permissions=True)


def _ensure_test_user(email, role_name):
	_ensure_role(role_name)
	if not frappe.db.exists("User", email):
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": role_name,
				"enabled": 1,
				"send_welcome_email": 0,
				"roles": [{"role": role_name}],
			}
		)
		user.insert(ignore_permissions=True)
	else:
		user = frappe.get_doc("User", email)
		user.roles = []
		user.append("roles", {"role": role_name})
		user.enabled = 1
		user.save(ignore_permissions=True)
	return email


def _ensure_company(company_name, abbr):
	if frappe.db.exists("Company", company_name):
		return company_name
	if not frappe.db.exists("Warehouse Type", "Transit"):
		frappe.get_doc({"doctype": "Warehouse Type", "name": "Transit"}).insert(
			ignore_permissions=True
		)
	doc = frappe.get_doc(
		{
			"doctype": "Company",
			"company_name": company_name,
			"abbr": abbr,
			"default_currency": "IDR",
			"country": "Indonesia",
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def _ensure_expense_account(company, account_name, parent_account=None, is_group=0):
	abbr = frappe.db.get_value("Company", company, "abbr")
	full_name = f"{account_name} - {abbr}"
	if frappe.db.exists("Account", full_name):
		return full_name

	if not parent_account:
		parent_account = frappe.db.get_value(
			"Account",
			{"company": company, "is_group": 1, "root_type": "Expense"},
			"name",
		)
		if not parent_account:
			root = frappe.get_doc(
				{
					"doctype": "Account",
					"account_name": "_Test CF Expenses Root",
					"company": company,
					"is_group": 1,
					"root_type": "Expense",
					"report_type": "Profit and Loss",
				}
			)
			root.insert(ignore_permissions=True)
			parent_account = root.name

	doc = frappe.get_doc(
		{
			"doctype": "Account",
			"account_name": account_name,
			"parent_account": parent_account,
			"company": company,
			"is_group": is_group,
			"root_type": "Expense",
			"report_type": "Profit and Loss",
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def _ensure_company_and_accounts():
	company = (
		frappe.db.get_single_value("Global Defaults", "default_company")
		or frappe.db.get_value("Company", {"name": ["!=", "_Test Cashflow Hotel 2"]}, "name")
	)
	if not company:
		company = _ensure_company("_Test Cashflow Hotel", "TCH")

	accounts = [
		_ensure_expense_account(company, f"_Test CF Expense {idx}")
		for idx in range(1, 4)
	]
	return company, accounts


def _ensure_second_company_and_account():
	company2 = _ensure_company("_Test Cashflow Hotel 2", "TCH2")
	exp2 = _ensure_expense_account(company2, "_Test CF Hotel2 Expense")
	return company2, exp2


def _ensure_mode_of_payment(name):
	if not frappe.db.exists("Mode of Payment", name):
		frappe.get_doc(
			{
				"doctype": "Mode of Payment",
				"mode_of_payment": name,
				"type": "General",
			}
		).insert(ignore_permissions=True)
	return name


def _snapshot_settings():
	settings = frappe.get_single("Inn Cashflow Settings")
	return {
		"hotel_title": settings.hotel_title,
		"hotel_subtitle": settings.hotel_subtitle,
		"default_company": settings.default_company,
		"reconciliation_tolerance": settings.reconciliation_tolerance,
		"pb1_reference_account": settings.pb1_reference_account,
		"service_charge_reference_account": settings.service_charge_reference_account,
		"non_cash_modes": [
			{"mode_of_payment": r.mode_of_payment, "classification": r.classification}
			for r in (settings.get("non_cash_modes") or [])
		],
	}


def _restore_settings(snapshot):
	settings = frappe.get_single("Inn Cashflow Settings")
	settings.hotel_title = snapshot["hotel_title"]
	settings.hotel_subtitle = snapshot["hotel_subtitle"]
	settings.default_company = snapshot["default_company"]
	settings.reconciliation_tolerance = snapshot["reconciliation_tolerance"]
	settings.pb1_reference_account = snapshot["pb1_reference_account"]
	settings.service_charge_reference_account = snapshot["service_charge_reference_account"]
	settings.non_cash_modes = []
	for row in snapshot["non_cash_modes"]:
		settings.append("non_cash_modes", row)
	settings.save(ignore_permissions=True)


class TestInnCashflowBucket(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.company, cls.accounts = _ensure_company_and_accounts()
		cls.company2, cls.company2_account = _ensure_second_company_and_account()

		# Create nested expense tree for group/child overlap tests
		cls.parent_group = _ensure_expense_account(cls.company, "_Test CF Parent Group", is_group=1)
		cls.child_leaf_1 = _ensure_expense_account(
			cls.company, "_Test CF Child Leaf 1", parent_account=cls.parent_group, is_group=0
		)
		cls.child_leaf_2 = _ensure_expense_account(
			cls.company, "_Test CF Child Leaf 2", parent_account=cls.parent_group, is_group=0
		)
		cls.sub_group = _ensure_expense_account(
			cls.company, "_Test CF Sub Group", parent_account=cls.parent_group, is_group=1
		)
		cls.sub_leaf = _ensure_expense_account(
			cls.company, "_Test CF Sub Leaf", parent_account=cls.sub_group, is_group=0
		)

		cls.mode_city_ledger = _ensure_mode_of_payment("_Test CF City Ledger")
		cls.mode_voucher = _ensure_mode_of_payment("_Test CF Voucher")
		existing_fy = frappe.db.get_value("Fiscal Year", {"disabled": 0}, "name")
		if existing_fy:
			cls.search_fy = existing_fy
		else:
			cls.search_fy = "_Test CF Search FY"
			frappe.get_doc(
				{
					"doctype": "Fiscal Year",
					"year": cls.search_fy,
					"year_start_date": "2031-01-01",
					"year_end_date": "2031-12-31",
				}
			).insert(ignore_permissions=True)

		cls.hm_user = _ensure_test_user("cf_test_hm@example.com", "Hotel Manager")
		cls.am_user = _ensure_test_user("cf_test_am@example.com", "Accounts Manager")
		cls.res_user = _ensure_test_user("cf_test_res@example.com", "Hotel Reservation User")
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		self._created_buckets = []
		self._settings_snapshot = _snapshot_settings()

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in self._created_buckets:
			if frappe.db.exists("Inn Cashflow Bucket", name):
				frappe.delete_doc("Inn Cashflow Bucket", name, force=1, ignore_permissions=True)
		_restore_settings(self._settings_snapshot)
		frappe.db.commit()

	def _make_bucket(
		self, bucket_name, source_type="GL", is_active=1, accounts=None, excluded=None, **kwargs
	):
		doc = frappe.get_doc(
			{
				"doctype": "Inn Cashflow Bucket",
				"bucket_name": bucket_name,
				"source_type": source_type,
				"is_active": is_active,
				"display_order": kwargs.get("display_order", 10),
				"color_hex": kwargs.get("color_hex", "#2B4C7E"),
				"company": kwargs.get("company", self.company),
				"accounts": [{"account": a} for a in (accounts or [])],
				"excluded_accounts": [{"account": a} for a in (excluded or [])],
			}
		)
		doc.insert()
		self._created_buckets.append(doc.name)
		return doc

	# ------------------------------------------------------------------
	# Inn Cashflow Bucket validations
	# ------------------------------------------------------------------
	def test_gl_bucket_requires_at_least_one_account(self):
		with self.assertRaises(frappe.ValidationError):
			self._make_bucket("_Test CF Empty GL Bucket", source_type="GL", accounts=[])

	def test_manual_and_hybrid_buckets_allow_empty_accounts(self):
		manual = self._make_bucket("_Test CF Manual Bucket", source_type="Manual", accounts=[])
		hybrid = self._make_bucket("_Test CF Hybrid Bucket", source_type="Hybrid", accounts=[])
		self.assertEqual(manual.source_type, "Manual")
		self.assertEqual(hybrid.source_type, "Hybrid")

	def test_reject_duplicate_account_across_two_active_buckets(self):
		self._make_bucket("_Test CF Bucket A", source_type="GL", accounts=[self.accounts[0]])
		with self.assertRaises(frappe.ValidationError):
			self._make_bucket("_Test CF Bucket B", source_type="GL", accounts=[self.accounts[0]])

	def test_reject_group_and_child_overlap_across_active_buckets(self):
		self._make_bucket("_Test CF Group Bucket", source_type="GL", accounts=[self.parent_group])

		# Child leaf under the mapped parent group is rejected
		with self.assertRaises(frappe.ValidationError):
			self._make_bucket("_Test CF Child Overlap", source_type="GL", accounts=[self.child_leaf_1])

		# Nested sub-group and its leaf under the mapped parent group are rejected
		with self.assertRaises(frappe.ValidationError):
			self._make_bucket("_Test CF SubGroup Overlap", source_type="GL", accounts=[self.sub_group])
		with self.assertRaises(frappe.ValidationError):
			self._make_bucket("_Test CF SubLeaf Overlap", source_type="GL", accounts=[self.sub_leaf])

	def test_allow_child_in_other_bucket_when_excluded_from_parent_group_bucket(self):
		self._make_bucket(
			"_Test CF Group Minus Child1",
			source_type="GL",
			accounts=[self.parent_group],
			excluded=[self.child_leaf_1],
		)
		# Excluded child can now be claimed by another active bucket without double-counting
		other = self._make_bucket(
			"_Test CF Dedicated Child1",
			source_type="GL",
			accounts=[self.child_leaf_1],
		)
		self.assertEqual(other.is_active, 1)

		# Non-excluded sibling leaf is still blocked
		with self.assertRaises(frappe.ValidationError):
			self._make_bucket("_Test CF Sibling Conflict", source_type="GL", accounts=[self.child_leaf_2])

	def test_reject_gl_bucket_when_exclusions_cover_all_mapped_accounts(self):
		with self.assertRaises(frappe.ValidationError):
			self._make_bucket(
				"_Test CF Fully Excluded",
				source_type="GL",
				accounts=[self.sub_leaf],
				excluded=[self.sub_group],
			)

	def test_inactive_bucket_can_share_account_but_reactivating_is_rejected(self):
		self._make_bucket("_Test CF Active Bucket", source_type="GL", is_active=1, accounts=[self.accounts[0]])
		inactive = self._make_bucket(
			"_Test CF Inactive Bucket", source_type="GL", is_active=0, accounts=[self.accounts[0]]
		)
		self.assertEqual(inactive.is_active, 0)

		inactive.is_active = 1
		with self.assertRaises(frappe.ValidationError):
			inactive.save()

	def test_updating_same_active_bucket_does_not_self_conflict(self):
		bucket = self._make_bucket("_Test CF Self Update", source_type="GL", accounts=[self.accounts[0]])
		bucket.display_order = 20
		bucket.append("accounts", {"account": self.accounts[1]})
		bucket.save()
		self.assertEqual(len(bucket.accounts), 2)

	def test_reject_account_in_both_mapped_and_excluded(self):
		with self.assertRaises(frappe.ValidationError):
			self._make_bucket(
				"_Test CF Overlap",
				source_type="GL",
				accounts=[self.accounts[0]],
				excluded=[self.accounts[0]],
			)

	def test_reject_duplicate_account_within_same_bucket(self):
		with self.assertRaises(frappe.ValidationError):
			self._make_bucket(
				"_Test CF Self Dup",
				source_type="GL",
				accounts=[self.accounts[0], self.accounts[0]],
			)

	def test_reject_cross_company_accounts_on_bucket(self):
		with self.assertRaises(frappe.ValidationError):
			self._make_bucket(
				"_Test CF Cross Co Mapped",
				source_type="GL",
				company=self.company,
				accounts=[self.company2_account],
			)

		with self.assertRaises(frappe.ValidationError):
			self._make_bucket(
				"_Test CF Cross Co Excluded",
				source_type="GL",
				company=self.company,
				accounts=[self.accounts[0]],
				excluded=[self.company2_account],
			)

	def test_valid_and_invalid_color_hex(self):
		bucket = self._make_bucket(
			"_Test CF Color OK",
			source_type="GL",
			accounts=[self.accounts[2]],
			color_hex="#1A2B3C",
		)
		self.assertEqual(bucket.color_hex, "#1A2B3C")

		with self.assertRaises(frappe.ValidationError):
			self._make_bucket(
				"_Test CF Color Bad",
				source_type="Manual",
				color_hex="not-a-hex",
			)

	# ------------------------------------------------------------------
	# Inn Cashflow Settings validations
	# ------------------------------------------------------------------
	def test_settings_save_and_validations(self):
		settings = frappe.get_single("Inn Cashflow Settings")
		settings.hotel_title = "Daily Inn Test"
		settings.hotel_subtitle = "Executive Cashflow"
		settings.default_company = self.company
		settings.reconciliation_tolerance = 100000
		settings.pb1_reference_account = None
		settings.service_charge_reference_account = None
		settings.non_cash_modes = []
		settings.append(
			"non_cash_modes",
			{"mode_of_payment": self.mode_city_ledger, "classification": "City Ledger"},
		)
		settings.append(
			"non_cash_modes",
			{"mode_of_payment": self.mode_voucher, "classification": "Voucher"},
		)
		settings.save()

		reloaded = frappe.get_single("Inn Cashflow Settings")
		self.assertEqual(reloaded.hotel_title, "Daily Inn Test")
		self.assertEqual(len(reloaded.non_cash_modes), 2)

		# Duplicate non-cash mode rejected
		reloaded.append(
			"non_cash_modes",
			{"mode_of_payment": self.mode_city_ledger, "classification": "City Ledger"},
		)
		with self.assertRaises(frappe.ValidationError):
			reloaded.save()

		# Negative tolerance rejected
		reloaded.reload()
		reloaded.reconciliation_tolerance = -1
		with self.assertRaises(frappe.ValidationError):
			reloaded.save()

		# Cross-company reference account rejected
		reloaded.reload()
		reloaded.pb1_reference_account = self.company2_account
		with self.assertRaises(frappe.ValidationError):
			reloaded.save()

		reloaded.reload()
		reloaded.service_charge_reference_account = self.company2_account
		with self.assertRaises(frappe.ValidationError):
			reloaded.save()

	# ------------------------------------------------------------------
	# Strict role permissions & safe Desk link-search queries
	# ------------------------------------------------------------------
	def test_doctype_permissions_are_strictly_scoped(self):
		for doctype in ("Inn Cashflow Settings", "Inn Cashflow Bucket"):
			meta = frappe.get_meta(doctype)
			perm_roles = {p.role for p in meta.permissions}
			self.assertEqual(perm_roles, ALLOWED_ROLES, f"Unexpected roles on {doctype}: {perm_roles}")

	def test_runtime_permissions_for_allowed_and_denied_roles(self):
		for doctype in ("Inn Cashflow Settings", "Inn Cashflow Bucket"):
			for allowed_user in (self.hm_user, self.am_user):
				frappe.set_user(allowed_user)
				self.assertTrue(
					frappe.has_permission(doctype, "read", user=allowed_user),
					f"{allowed_user} should have read on {doctype}",
				)
				self.assertTrue(
					frappe.has_permission(doctype, "write", user=allowed_user),
					f"{allowed_user} should have write on {doctype}",
				)
				self.assertTrue(
					frappe.has_permission(doctype, "create", user=allowed_user),
					f"{allowed_user} should have create on {doctype}",
				)

			frappe.set_user(self.res_user)
			for ptype in ("read", "write", "create", "delete"):
				self.assertFalse(
					frappe.has_permission(doctype, ptype, user=self.res_user),
					f"{self.res_user} must NOT have {ptype} on {doctype}",
				)

	def test_safe_link_search_queries_allow_hotel_manager_and_block_reservation_user(self):
		acc_query = "inn.inn_hotels.doctype.inn_cashflow_settings.inn_cashflow_settings.search_cashflow_accounts"
		mop_query = "inn.inn_hotels.doctype.inn_cashflow_settings.inn_cashflow_settings.search_cashflow_modes_of_payment"
		fy_query = "inn.inn_hotels.doctype.inn_cashflow_settings.inn_cashflow_settings.search_cashflow_fiscal_years"

		# Hotel Manager-only user (without Accounts role) can search links via custom queries
		for allowed_user in (self.hm_user, self.am_user):
			frappe.set_user(allowed_user)
			acc_res = search_link(
				"Account", "_Test CF Expense", query=acc_query, filters={"company": self.company}
			)
			self.assertTrue(any(r["value"] == self.accounts[0] for r in acc_res))

			mop_res = search_link("Mode of Payment", "_Test CF City", query=mop_query)
			self.assertTrue(any(r["value"] == self.mode_city_ledger for r in mop_res))

			fy_res = search_link("Fiscal Year", self.search_fy, query=fy_query)
			self.assertTrue(any(r["value"] == self.search_fy for r in fy_res))

		# Hotel Reservation User is blocked with PermissionError
		frappe.set_user(self.res_user)
		with self.assertRaises(frappe.PermissionError):
			search_cashflow_accounts("Account", "", "name", 0, 10, {"company": self.company})
		with self.assertRaises(frappe.PermissionError):
			search_cashflow_modes_of_payment("Mode of Payment", "", "name", 0, 10, {})
		with self.assertRaises(frappe.PermissionError):
			search_cashflow_fiscal_years("Fiscal Year", "", "name", 0, 10, {})

	def test_link_search_clamps_pagination_and_requires_str_company(self):
		frappe.set_user(self.am_user)
		# Negative start and negative/oversized page_len are safely clamped without error
		rows = search_cashflow_accounts("Account", "", "name", -10, 9999, {"company": self.company})
		self.assertLessEqual(len(rows), 100)
		self.assertGreater(len(rows), 0)

		rows_zero_len = search_cashflow_modes_of_payment("Mode of Payment", "", "name", -5, -1, {})
		self.assertLessEqual(len(rows_zero_len), 100)

		rows_fy = search_cashflow_fiscal_years("Fiscal Year", "", "name", -1, 500, {})
		self.assertLessEqual(len(rows_fy), 100)

		# Non-str company filter is rejected
		for bad_company in (["in", [self.company]], 123, {"name": self.company}):
			with self.assertRaises(frappe.ValidationError):
				search_cashflow_accounts("Account", "", "name", 0, 10, {"company": bad_company})
