# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Tests for Inn Cashflow Bucket and Inn Cashflow Settings DocTypes."""

import unittest

import frappe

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


def _ensure_company_and_accounts():
	company = (
		frappe.db.get_single_value("Global Defaults", "default_company")
		or frappe.db.get_value("Company", {}, "name")
	)
	if not company:
		if not frappe.db.exists("Warehouse Type", "Transit"):
			frappe.get_doc({"doctype": "Warehouse Type", "name": "Transit"}).insert(
				ignore_permissions=True
			)
		doc = frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": "_Test Cashflow Hotel",
				"abbr": "TCH",
				"default_currency": "IDR",
				"country": "Indonesia",
			}
		)
		doc.insert(ignore_permissions=True)
		company = doc.name

	abbr = frappe.db.get_value("Company", company, "abbr")
	accounts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "root_type": "Expense"},
		pluck="name",
		limit=4,
	)
	if len(accounts) < 3:
		parent_expense = frappe.db.get_value(
			"Account",
			{"company": company, "is_group": 1, "root_type": "Expense"},
			"name",
		)
		if not parent_expense:
			root = frappe.get_doc(
				{
					"doctype": "Account",
					"account_name": "_Test CF Expenses",
					"company": company,
					"is_group": 1,
					"root_type": "Expense",
					"report_type": "Profit and Loss",
				}
			)
			root.insert(ignore_permissions=True)
			parent_expense = root.name

		for idx in range(1, 4):
			acc_name = f"_Test CF Expense {idx} - {abbr}"
			if not frappe.db.exists("Account", acc_name):
				frappe.get_doc(
					{
						"doctype": "Account",
						"account_name": f"_Test CF Expense {idx}",
						"parent_account": parent_expense,
						"company": company,
						"is_group": 0,
						"root_type": "Expense",
						"report_type": "Profit and Loss",
					}
				).insert(ignore_permissions=True)
		accounts = [f"_Test CF Expense {idx} - {abbr}" for idx in range(1, 4)]

	return company, accounts[:3]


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


class TestInnCashflowBucket(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.company, cls.accounts = _ensure_company_and_accounts()
		cls.mode_city_ledger = _ensure_mode_of_payment("_Test CF City Ledger")
		cls.mode_voucher = _ensure_mode_of_payment("_Test CF Voucher")
		cls.hm_user = _ensure_test_user("cf_test_hm@example.com", "Hotel Manager")
		cls.am_user = _ensure_test_user("cf_test_am@example.com", "Accounts Manager")
		cls.res_user = _ensure_test_user("cf_test_res@example.com", "Hotel Reservation User")
		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		self._created_buckets = []

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in self._created_buckets:
			if frappe.db.exists("Inn Cashflow Bucket", name):
				frappe.delete_doc("Inn Cashflow Bucket", name, force=1, ignore_permissions=True)
		frappe.db.commit()

	def _make_bucket(self, bucket_name, source_type="GL", is_active=1, accounts=None, excluded=None, **kwargs):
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

	# ------------------------------------------------------------------
	# Strict role permissions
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
