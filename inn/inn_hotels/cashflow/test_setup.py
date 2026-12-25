# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Tests for the per-site default Cashflow seeder (Task 10).

Pure tests run the classifier against the embedded DailyInn standard Chart of
Accounts (``inn/inn_hotels/doctype/inn_hotels_setting/setting_data.py``) and
Bandung/Jakarta account-name variants. DB tests verify creation, idempotency,
no-overwrite guarantees, settings defaults, and zero unmapped Expense accounts
on a standard-shaped fixture COA.
"""

import unittest
from unittest.mock import patch

import frappe

from inn.inn_hotels.cashflow import dry_run_reconciliation as dry_run
from inn.inn_hotels.cashflow.setup import (
	DEFAULT_BUCKETS,
	DEFAULT_NON_CASH_MODES,
	_assert_seeder_allowed,
	_assert_single_company,
	classify_expense_account,
	find_reference_accounts,
	plan_default_buckets,
	preview_default_buckets,
	seed_default_buckets,
)
from inn.inn_hotels.doctype.inn_cashflow_bucket.test_inn_cashflow_bucket import (
	_ensure_company,
	_restore_settings,
	_snapshot_settings,
)
from inn.inn_hotels.doctype.inn_hotels_setting.setting_data import get_account

COMPANY = "_Test ZCF Setup Hotel"
COMPANY_ABBR = "ZCFS"

DEFAULT_BUCKET_NAMES = [spec["bucket_name"] for spec in DEFAULT_BUCKETS]


def _embedded_expense_leaves():
	rows = []
	for row in get_account():
		if row.get("root_type") != "Expense" or str(row.get("is_group")) != "0":
			continue
		rows.append(
			{
				**row,
				"name": f"{row['account_number']} - {row['account_name']} - HDI",
				"company": COMPANY,
			}
		)
	return rows


def _fixture_account(number, name, company=COMPANY, **extra):
	full_name = f"{name} - {COMPANY_ABBR}"
	row = {
		"name": full_name,
		"account_name": name,
		"account_number": number,
		"company": company,
		"root_type": "Expense",
		"is_group": 0,
	}
	row.update(extra)
	return row


class TestDefaultClassification(unittest.TestCase):
	def test_embedded_dailyinn_coa_every_expense_leaf_is_classified(self):
		leaves = _embedded_expense_leaves()
		self.assertGreater(len(leaves), 100)
		by_number = {row["account_number"]: row for row in leaves}
		self.assertIn("7605.000", by_number)
		self.assertIn("6920.001", by_number)
		self.assertIn("6830.001", by_number)
		self.assertIn("7201.000", by_number)
		self.assertIn("6101.000", by_number)
		self.assertIn("6204.000", by_number)
		self.assertIn("5110.000", by_number)
		self.assertIn("7101.000", by_number)

		categories = {row["account_number"]: classify_expense_account(row) for row in leaves}
		self.assertEqual(categories["7605.000"], "excluded")
		self.assertEqual(categories["6920.001"], "excluded")
		self.assertEqual(categories["6101.000"], "salary")
		self.assertEqual(categories["6010.001"], "salary")
		self.assertEqual(categories["6204.000"], "salary")
		self.assertEqual(categories["6810.001"], "salary")
		self.assertEqual(categories["7201.000"], "utilities")
		self.assertEqual(categories["7212.000"], "utilities")
		self.assertEqual(categories["6830.001"], "utilities")
		self.assertEqual(categories["5110.000"], "operational")
		self.assertEqual(categories["5210.001"], "operational")
		self.assertEqual(categories["7101.000"], "operational")
		self.assertEqual(categories["7601.000"], "operational")
		self.assertEqual(categories["6920.002"], "operational")
		self.assertEqual(categories["6820.014"], "operational")
		for number, category in categories.items():
			self.assertIn(category, {"salary", "utilities", "operational", "excluded"}, number)

		# No 7605 Depreciation or 6920.001 Voucher Payment is ever mapped.
		self.assertEqual(
			{num for num, cat in categories.items() if cat == "excluded"},
			{"7605.000", "6920.001"},
		)

		plans = plan_default_buckets(COMPANY, leaves)
		self.assertEqual([p["bucket_name"] for p in plans], DEFAULT_BUCKET_NAMES)
		operational = next(p for p in plans if p["bucket_name"] == "Operational & F&B Cost")
		self.assertEqual(
			[r["account_number"] for r in operational["excluded_accounts"]],
			["6920.001", "7605.000"],
		)
		all_mapped = [
			row["account"]
			for p in plans
			for row in (p["accounts"] + p["excluded_accounts"])
		]
		self.assertEqual(len(all_mapped), len(set(all_mapped)))
		self.assertEqual(
			len(all_mapped),
			len(leaves),
			"Every embedded Expense leaf must be mapped or explicitly excluded.",
		)
		for plan in plans[:3]:
			for row in plan["accounts"]:
				number = row["account_number"]
				self.assertTrue(number.startswith(("5", "6", "7")), number)

	def test_name_and_abbr_variants_and_manual_buckets(self):
		cases = [
			(_fixture_account("6830.002", "Engineering Water - HDB"), "utilities"),
			(_fixture_account("7201.000", "Electricity - HDB"), "utilities"),
			(_fixture_account("6102.000", "Room Department Salary - HDI"), "salary"),
			(_fixture_account("", "FO Salaries & Wages - HDI"), "salary"),
			(_fixture_account("", "BPJS Kesehatan - HDB"), "salary"),
			(_fixture_account("", "Electricity and Water - HDB"), "utilities"),
			(_fixture_account("", "Depreciation - HDI"), "excluded"),
			(_fixture_account("", "Voucher Payment - HDB"), "excluded"),
			(_fixture_account("", "Marketing and Promotion - HDI"), "operational"),
			(_fixture_account("8100.000", "Other Operating Expense - HDI"), "operational"),
		]
		for account, expected in cases:
			self.assertEqual(
				classify_expense_account(account),
				expected,
				account.get("account_name"),
			)

		plans = plan_default_buckets(
			COMPANY,
			[
				_fixture_account("", "Depreciation - HDI"),
				_fixture_account("", "Voucher Payment - HDI"),
			],
		)
		self.assertEqual(len(plans), 5)
		self.assertEqual(
			[(p["bucket_name"], p["source_type"]) for p in plans],
			[
				("Salary & Payroll", "Manual"),
				("Utilities & Building", "Manual"),
				("Operational & F&B Cost", "Manual"),
				("Cicilan / Loan", "Manual"),
				("PB1 & Service Charge Remittance", "Manual"),
			],
		)
		self.assertTrue(plans[0]["warnings"])
		self.assertTrue(plans[1]["warnings"])


class TestDryRunScriptSync(unittest.TestCase):
	def test_classifier_and_default_plan_match_seeder_exactly(self):
		leaves = _embedded_expense_leaves()
		self.assertGreater(len(leaves), 100)
		for row in leaves:
			self.assertEqual(
				dry_run.classify_account(row),
				classify_expense_account(row),
				row.get("account_number"),
			)
		self.assertEqual(
			[b["bucket_name"] for b in dry_run.DEFAULT_BUCKETS],
			DEFAULT_BUCKET_NAMES,
		)
		for seeder_spec, dry_spec in zip(DEFAULT_BUCKETS, dry_run.DEFAULT_BUCKETS):
			for key in (
				"bucket_name",
				"source_type",
				"display_order",
				"color_hex",
				"description",
			):
				self.assertEqual(seeder_spec[key], dry_spec[key], (seeder_spec["bucket_name"], key))
		self.assertEqual(
			dry_run.DEFAULT_NON_CASH_MODE_MAP,
			{
				row["mode_of_payment"]: row["classification"]
				for row in DEFAULT_NON_CASH_MODES
			},
		)

	def test_select_only_guard_rejects_writes(self):
		class DummyAdapter(dry_run.ReadOnlyAdapter):
			label = "dummy"

			def _execute_select(self, sql, params):
				return [{"ok": 1}]

		adapter = DummyAdapter()
		self.assertEqual(adapter.select("SELECT 1 AS ok"), [{"ok": 1}])
		self.assertEqual(adapter.select("  -- harmless\n SELECT 2"), [{"ok": 1}])
		for statement in (
			"DELETE FROM `tabAccount` WHERE name = 'x'",
			"UPDATE `tabAccount` SET disabled = 1",
			"INSERT INTO `tabAccount` (name) VALUES ('x')",
			"CREATE TABLE x (id INT)",
			"SET SESSION TRANSACTION READ ONLY",
		):
			with self.assertRaises(RuntimeError, msg=statement):
				adapter.select(statement)
		self.assertEqual(adapter.rejected_statements, 5)
		self.assertEqual(adapter.non_select_statements, 0)
		self.assertEqual(adapter.select_statements, 2)


class TestDefaultSeederDB(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		# Temporarily move colliding buckets out of the way so the fixture company
		# can own the default names. They are renamed back in tearDownClass.
		cls._renamed_backup = []
		for idx, name in enumerate(DEFAULT_BUCKET_NAMES):
			if frappe.db.exists("Inn Cashflow Bucket", name):
				backup_name = f"__zcf_setup_backup_{idx}"
				frappe.rename_doc(
					"Inn Cashflow Bucket",
					name,
					backup_name,
					force=True,
				)
				cls._renamed_backup.append((backup_name, name))

		cls._settings_snapshot = _snapshot_settings()
		if frappe.db.exists("Company", COMPANY):
			frappe.delete_doc("Company", COMPANY, force=1, ignore_permissions=True)
		cls.company = _ensure_company(COMPANY, COMPANY_ABBR)
		cls.abbr = COMPANY_ABBR

		cls.expense_root = frappe.get_all(
			"Account",
			filters={"company": cls.company, "is_group": 1, "root_type": "Expense"},
			order_by="lft asc",
			pluck="name",
			limit=1,
		)
		cls.expense_root = cls.expense_root[0] if cls.expense_root else None
		cls.liability_root = frappe.get_all(
			"Account",
			filters={"company": cls.company, "is_group": 1, "root_type": "Liability"},
			order_by="lft asc",
			pluck="name",
			limit=1,
		)
		cls.liability_root = cls.liability_root[0] if cls.liability_root else None
		assert cls.expense_root and cls.liability_root, "Company default COA missing root groups"

		cls.accounts = {}
		cls._make_account("salary_fnb", "6101.000", "F&B Department Salary")
		cls._make_account("salary_fo", "6010.001", "FO Salaries & Wages")
		cls._make_account("salary_thr", "6204.000", "THR Cost, Benefits, Commission")
		cls._make_account("util_electric", "7201.000", "Electricity")
		cls._make_account("util_maint", "7212.000", "Building and Office Maintenance")
		cls._make_account("util_eng", "6830.001", "Engineering Electricity")
		cls._make_account("ops_food", "5110.000", "Food Cost")
		cls._make_account("ops_supplies", "5210.001", "Cost of Guest Supplies")
		cls._make_account("ops_opex", "7101.000", "Operating Supplies")
		cls._make_account("ops_bank", "7601.000", "Administration Bank")
		cls._make_account("ops_legal", "6920.002", "Legal")
		cls._make_account("ops_eng", "6820.014", "Engineering Building")
		cls._make_account("excl_depr", "7605.000", "Depreciation")
		cls._make_account("excl_voucher", "6920.001", "Voucher Payment")

		cls.ref_pb1 = cls._make_account(
			"ref_pb1", "2141.000", "Reconstruction Tax - PB 1", root_type="Liability"
		)
		cls.ref_sc = cls._make_account(
			"ref_sc", "2110.004", "A/P Service Charge", root_type="Liability"
		)

		cls._ensure_mode("City Ledger")
		cls._ensure_mode("Voucher")
		frappe.db.commit()

	@classmethod
	def _make_account(cls, key, number, name, root_type="Expense"):
		full_name = f"{name} - {cls.abbr}"
		if frappe.db.exists("Account", full_name):
			cls.accounts[key] = full_name
			return full_name
		doc = frappe.get_doc(
			{
				"doctype": "Account",
				"account_name": name,
				"company": cls.company,
				"parent_account": (
					cls.liability_root if root_type == "Liability" else cls.expense_root
				),
				"account_number": number,
				"is_group": 0,
				"root_type": root_type,
				"report_type": (
					"Balance Sheet" if root_type == "Liability" else "Profit and Loss"
				),
			}
		)
		doc.insert(ignore_permissions=True)
		cls.accounts[key] = doc.name
		return doc.name

	@classmethod
	def _ensure_mode(cls, mode):
		if frappe.db.exists("Mode of Payment", mode):
			return
		frappe.get_doc(
			{
				"doctype": "Mode of Payment",
				"mode_of_payment": mode,
				"enabled": 1,
				"type": "General",
			}
		).insert(ignore_permissions=True)

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for name in frappe.get_all(
			"Inn Cashflow Bucket", filters={"company": COMPANY}, pluck="name"
		):
			frappe.delete_doc("Inn Cashflow Bucket", name, force=1, ignore_permissions=True)
		_restore_settings(cls._settings_snapshot)
		frappe.db.commit()
		if frappe.db.exists("Company", COMPANY):
			frappe.delete_doc("Company", COMPANY, force=1, ignore_permissions=True)
			frappe.db.commit()
		for backup_name, original_name in cls._renamed_backup:
			if frappe.db.exists("Inn Cashflow Bucket", backup_name):
				frappe.rename_doc(
					"Inn Cashflow Bucket",
					backup_name,
					original_name,
					force=True,
				)
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		self._test_settings_snapshot = _snapshot_settings()
		for name in frappe.get_all(
			"Inn Cashflow Bucket", filters={"company": COMPANY}, pluck="name"
		):
			frappe.delete_doc("Inn Cashflow Bucket", name, force=1, ignore_permissions=True)
		settings = frappe.get_single("Inn Cashflow Settings")
		settings.default_company = None
		settings.hotel_title = None
		settings.hotel_subtitle = None
		settings.reconciliation_tolerance = 100000
		settings.pb1_reference_account = None
		settings.service_charge_reference_account = None
		settings.non_cash_modes = []
		settings.save(ignore_permissions=True)

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in frappe.get_all(
			"Inn Cashflow Bucket", filters={"company": COMPANY}, pluck="name"
		):
			frappe.delete_doc("Inn Cashflow Bucket", name, force=1, ignore_permissions=True)
		_restore_settings(self._test_settings_snapshot)
		frappe.db.commit()

	def _bucket(self, name):
		return frappe.get_doc("Inn Cashflow Bucket", name)

	def test_preview_is_read_only_and_lists_mapping_plan(self):
		preview = preview_default_buckets(company=COMPANY)
		self.assertEqual(preview["company"], COMPANY)
		self.assertTrue(all(not v for v in preview["existing_buckets"].values()))
		self.assertEqual(
			[item["bucket_name"] for item in preview["buckets"]],
			DEFAULT_BUCKET_NAMES,
		)
		self.assertFalse(
			frappe.db.exists("Inn Cashflow Bucket", DEFAULT_BUCKET_NAMES[0])
		)
		## preview must not modify settings or buckets
		settings = frappe.get_single("Inn Cashflow Settings")
		self.assertFalse(settings.hotel_title)
		self.assertEqual(settings.get("non_cash_modes") or [], [])

	def test_seeder_guard_config_matrix_and_blocked_sites(self):
		with self.assertRaises(frappe.ValidationError):
			_assert_seeder_allowed(
				site="ihram.dailyinn.id",
				conf={"developer_mode": 1, "allow_cashflow_seeder": 1},
				in_test=False,
			)
		with self.assertRaises(frappe.ValidationError):
			_assert_seeder_allowed(
				site="IHRAM-BDG.DAILYINN.ID:8000",
				conf={"developer_mode": 1, "allow_cashflow_seeder": 1},
				in_test=True,
			)
		for conf in (
			{},
			{"developer_mode": 1},
			{"allow_cashflow_seeder": 1},
			{"developer_mode": 0, "allow_cashflow_seeder": 1},
			{"developer_mode": 1, "allow_cashflow_seeder": "0"},
			{"developer_mode": 1, "allow_cashflow_seeder": False},
		):
			with self.assertRaises(frappe.ValidationError, msg=str(conf)):
				_assert_seeder_allowed(
					site="front-desk.localhost", conf=conf, in_test=False
				)
		_assert_seeder_allowed(
			site="front-desk.localhost",
			conf={"developer_mode": 1, "allow_cashflow_seeder": 1},
			in_test=False,
		)
		# Test runner bypasses only dev-mode/opt-in, never the production blocklist.
		with self.assertRaises(frappe.ValidationError):
			_assert_seeder_allowed(
				site="ihram.dailyinn.id",
				conf={"developer_mode": 1, "allow_cashflow_seeder": 1},
				in_test=True,
			)

	def test_seeder_aborts_without_explicit_dev_site_opt_in(self):
		with patch.dict(frappe.local.flags, {"in_test": False}):
			for site in ("ihram.dailyinn.id", "ihram-bdg.dailyinn.id"):
				with patch.object(frappe.local, "site", site):
					with self.assertRaises(frappe.ValidationError):
						seed_default_buckets(company=COMPANY, commit=False)
					with self.assertRaises(frappe.ValidationError):
						preview_default_buckets(company=COMPANY)
			with patch.object(frappe.local, "site", "front-desk.localhost"):
				for conf in (
					{"developer_mode": 0, "allow_cashflow_seeder": 1},
					{"developer_mode": 1, "allow_cashflow_seeder": 0},
					{"developer_mode": 1, "allow_cashflow_seeder": None},
				):
					with patch.dict(frappe.conf, conf, clear=False):
						with self.assertRaises(frappe.ValidationError, msg=str(conf)):
							seed_default_buckets(company=COMPANY, commit=False)
		self.assertFalse(
			frappe.db.exists("Inn Cashflow Bucket", DEFAULT_BUCKET_NAMES[0])
		)
		settings = frappe.get_single("Inn Cashflow Settings")
		self.assertFalse(settings.default_company)

	def test_single_company_guard_rejects_different_company(self):
		_assert_single_company("Company A", "")
		_assert_single_company("Company A", "Company A")
		with self.assertRaises(frappe.ValidationError):
			_assert_single_company("Company A", "Company B")

	def test_seed_creates_five_buckets_and_default_settings(self):
		report = seed_default_buckets(company=COMPANY, commit=False)
		self.assertEqual(
			[b["bucket_name"] for b in report["created_buckets"]],
			DEFAULT_BUCKET_NAMES,
		)
		self.assertEqual(report["skipped_buckets"], [])
		self.assertEqual(report["unmapped_expense_accounts"], [])
		self.assertTrue(report["settings_updated"])
		self.assertIn("default_company", report["settings_fields_set"])
		self.assertIn("hotel_title", report["settings_fields_set"])
		self.assertIn("hotel_subtitle", report["settings_fields_set"])
		self.assertEqual(report["added_non_cash_modes"], ["City Ledger", "Voucher"])
		self.assertEqual(
			report["set_reference_accounts"],
			{
				"pb1_reference_account": self.ref_pb1,
				"service_charge_reference_account": self.ref_sc,
			},
		)

		settings = frappe.get_single("Inn Cashflow Settings")
		self.assertEqual(settings.default_company, COMPANY)
		self.assertEqual(settings.hotel_title, COMPANY)
		self.assertEqual(settings.hotel_subtitle, "Executive Cashflow")
		self.assertEqual(settings.reconciliation_tolerance, 100000)
		self.assertEqual(
			[
				(row.mode_of_payment, row.classification)
				for row in settings.non_cash_modes
			],
			[("City Ledger", "City Ledger"), ("Voucher", "Voucher")],
		)
		self.assertEqual(settings.pb1_reference_account, self.ref_pb1)
		self.assertEqual(settings.service_charge_reference_account, self.ref_sc)

		buckets = {
			name: self._bucket(name)
			for name in DEFAULT_BUCKET_NAMES
		}
		for spec in DEFAULT_BUCKETS:
			doc = buckets[spec["bucket_name"]]
			self.assertEqual(doc.company, COMPANY)
			self.assertEqual(doc.display_order, spec["display_order"])
			self.assertEqual(doc.color_hex, spec["color_hex"])
			self.assertEqual(doc.source_type, spec["source_type"])
			self.assertEqual(doc.is_active, 1)

		salary = {r.account for r in buckets["Salary & Payroll"].accounts}
		expected_salary = {
			self.accounts["salary_fnb"],
			self.accounts["salary_fo"],
			self.accounts["salary_thr"],
		}
		self.assertTrue(expected_salary.issubset(salary), salary)
		utilities = {r.account for r in buckets["Utilities & Building"].accounts}
		expected_utilities = {
			self.accounts["util_electric"],
			self.accounts["util_maint"],
			self.accounts["util_eng"],
		}
		self.assertTrue(expected_utilities.issubset(utilities), utilities)
		operational = buckets["Operational & F&B Cost"]
		ops_accounts = {r.account for r in operational.accounts}
		expected_operational = {
			self.accounts["ops_food"],
			self.accounts["ops_supplies"],
			self.accounts["ops_opex"],
			self.accounts["ops_bank"],
			self.accounts["ops_legal"],
			self.accounts["ops_eng"],
		}
		self.assertTrue(expected_operational.issubset(ops_accounts), ops_accounts)
		excluded = {r.account for r in operational.excluded_accounts}
		self.assertTrue(
			{self.accounts["excl_depr"], self.accounts["excl_voucher"]}.issubset(excluded),
			excluded,
		)
		## buckets remain a disjoint partition of every Expense leaf
		self.assertFalse(salary & utilities)
		self.assertFalse(salary & ops_accounts)
		self.assertFalse(utilities & ops_accounts)
		self.assertFalse((salary | utilities | ops_accounts) & excluded)
		for name in ("Cicilan / Loan", "PB1 & Service Charge Remittance"):
			doc = buckets[name]
			self.assertEqual(doc.source_type, "Manual")
			self.assertEqual(len(doc.accounts), 0)
			self.assertEqual(len(doc.excluded_accounts), 0)

		## Child rows persist the fetched account_name/company for drilldown display.
		for row in salary_rows(buckets["Salary & Payroll"]):
			self.assertTrue(row.account_name)
			self.assertEqual(row.company, COMPANY)

	def test_seed_second_run_is_idempotent_and_preserves_user_edits(self):
		first = seed_default_buckets(company=COMPANY, commit=False)
		self.assertEqual(len(first["created_buckets"]), 5)
		self.assertTrue(first["settings_updated"])

		# Simulate a user editing the salary bucket and its mapping.
		salary = self._bucket("Salary & Payroll")
		removed = next(
			row.account for row in salary.accounts if row.account == self.accounts["salary_thr"]
		)
		salary.accounts = [row for row in salary.accounts if row.account != removed]
		salary.color_hex = "#123456"
		salary.display_order = 77
		salary.description = "User-edited payroll bucket"
		salary.save(ignore_permissions=True)
		edited_snapshot = salary.as_dict()

		second = seed_default_buckets(company=COMPANY, commit=False)
		self.assertEqual(second["created_buckets"], [])
		self.assertEqual(
			[b["bucket_name"] for b in second["skipped_buckets"]],
			DEFAULT_BUCKET_NAMES,
		)
		self.assertFalse(second["settings_updated"])
		self.assertEqual(second["added_non_cash_modes"], [])
		self.assertEqual(second["created_modes"], [])
		self.assertEqual(second["set_reference_accounts"], {})

		salary.reload()
		self.assertEqual(salary.color_hex, "#123456")
		self.assertEqual(salary.display_order, 77)
		self.assertEqual(salary.description, "User-edited payroll bucket")
		self.assertEqual(
			{r.account for r in salary.accounts},
			{r["account"] for r in edited_snapshot["accounts"]},
		)
		self.assertNotIn(removed, {r.account for r in salary.accounts})
		self.assertEqual(
			frappe.db.count(
				"Inn Cashflow Bucket", filters={"bucket_name": ["in", DEFAULT_BUCKET_NAMES]}
			),
			5,
		)
		settings = frappe.get_single("Inn Cashflow Settings")
		self.assertEqual(len(settings.non_cash_modes), 2)

		third = seed_default_buckets(company=COMPANY, commit=False)
		self.assertEqual(third["created_buckets"], [])
		self.assertFalse(third["settings_updated"])

	def test_seed_never_overwrites_existing_settings_fields_or_edited_modes(self):
		settings = frappe.get_single("Inn Cashflow Settings")
		settings.hotel_title = "Custom Hotel Title"
		settings.hotel_subtitle = "Custom Subtitle"
		settings.reconciliation_tolerance = 250000
		settings.pb1_reference_account = self.ref_pb1
		settings.append(
			"non_cash_modes",
			{"mode_of_payment": "Voucher", "classification": "Other Non-Cash"},
		)
		settings.save(ignore_permissions=True)

		report = seed_default_buckets(company=COMPANY, commit=False)
		settings.reload()
		self.assertEqual(settings.hotel_title, "Custom Hotel Title")
		self.assertEqual(settings.hotel_subtitle, "Custom Subtitle")
		self.assertEqual(settings.reconciliation_tolerance, 250000)
		self.assertEqual(settings.pb1_reference_account, self.ref_pb1)
		self.assertEqual(settings.service_charge_reference_account, self.ref_sc)
		self.assertEqual(
			[
				(row.mode_of_payment, row.classification)
				for row in settings.non_cash_modes
			],
			[("Voucher", "Other Non-Cash"), ("City Ledger", "City Ledger")],
		)
		self.assertEqual(report["skipped_non_cash_modes"], ["Voucher"])
		self.assertEqual(report["added_non_cash_modes"], ["City Ledger"])
		self.assertEqual(
			report["skipped_reference_accounts"],
			{"pb1_reference_account": self.ref_pb1},
		)
		self.assertEqual(
			report["set_reference_accounts"],
			{"service_charge_reference_account": self.ref_sc},
		)
		self.assertTrue(
			any("classification" in w for w in report["warnings"]),
			report["warnings"],
		)
		self.assertEqual(len(report["created_buckets"]), 5)
		self.assertEqual(report["unmapped_expense_accounts"], [])

	def test_reference_account_lookup_is_scoped_to_company(self):
		found = find_reference_accounts(COMPANY)
		self.assertEqual(found["pb1_reference_account"]["name"], self.ref_pb1)
		self.assertEqual(
			found["service_charge_reference_account"]["name"], self.ref_sc
		)
		# A company without accounts must not borrow another company's accounts.
		other = "_Test ZCF Setup Empty Co"
		if frappe.db.exists("Company", other):
			frappe.delete_doc("Company", other, force=1, ignore_permissions=True)
		_ensure_company(other, "ZCFE2")
		try:
			found_other = find_reference_accounts(other)
			self.assertIsNone(found_other["pb1_reference_account"])
			self.assertIsNone(found_other["service_charge_reference_account"])
		finally:
			frappe.delete_doc("Company", other, force=1, ignore_permissions=True)

	def test_missing_modes_are_created_only_when_absent(self):
		## City Ledger / Voucher normally exist; verify seeder handles existing
		## modes without touching them and reports skip instead of duplicate.
		before = frappe.db.count("Mode of Payment", filters={"name": ["in", ["City Ledger", "Voucher"]]})
		self.assertEqual(before, 2)
		report = seed_default_buckets(company=COMPANY, commit=False)
		self.assertEqual(report["created_modes"], [])
		self.assertEqual(report["added_non_cash_modes"], ["City Ledger", "Voucher"])
		after = frappe.db.count("Mode of Payment", filters={"name": ["in", ["City Ledger", "Voucher"]]})
		self.assertEqual(after, 2)

	def test_dry_run_simulated_plan_matches_seeded_buckets(self):
		seed_default_buckets(company=COMPANY, commit=False)
		accounts = frappe.get_all(
			"Account",
			filters={"company": COMPANY},
			fields=[
				"name",
				"account_name",
				"account_number",
				"root_type",
				"is_group",
				"disabled",
				"lft",
				"rgt",
				"company",
			],
		)
		accounts_by_name = {row["name"]: dict(row) for row in accounts}
		plan = dry_run._simulated_bucket_plan(accounts_by_name, COMPANY)
		planned = {bucket["bucket_name"]: bucket for bucket in plan["buckets"]}
		for name in DEFAULT_BUCKET_NAMES:
			doc = self._bucket(name)
			self.assertEqual(
				{row.account for row in doc.accounts},
				planned[name]["mapped_accounts"],
				name,
			)
			self.assertEqual(
				{row.account for row in doc.excluded_accounts},
				planned[name]["excluded_accounts"],
				name,
			)
			self.assertEqual(doc.source_type, planned[name]["source_type"], name)
		self.assertEqual(
			plan["expense_leaf_count"],
			frappe.db.count(
				"Account",
				filters={"company": COMPANY, "is_group": 0, "root_type": "Expense"},
			),
		)

	def test_dry_run_on_new_company_is_provisional_and_matches_engine(self):
		seed_default_buckets(company=COMPANY, commit=False)
		result = dry_run.compute_dry_run(
			dry_run.FrappeAdapter(),
			COMPANY,
			"2026-10-01",
			"2026-10-31",
			include_account_detail=False,
		)
		self.assertTrue(result["read_only_proof"]["fingerprints_unchanged"])
		self.assertTrue(result["read_only_proof"]["all_statements_select"])
		self.assertEqual(result["read_only_proof"]["rejected_statements"], 0)
		self.assertTrue(result["reconciliation"]["is_provisional"])
		self.assertEqual(result["outflows"]["unmapped_gl_expenses"], [])
		self.assertEqual(result["inflows"]["total_cash_in"], 0.0)
		self.assertEqual(result["outflows"]["total_outflows"], 0.0)
		cmp = dry_run.compare_with_engine(
			result, COMPANY, "2026-10-01", "2026-10-31"
		)
		self.assertTrue(
			cmp["all_match"],
			[check for check in cmp["checks"] if not check["match"]],
		)

	def test_standard_fixture_coa_leaves_zero_unmapped_expenses(self):
		report = seed_default_buckets(company=COMPANY, commit=False)
		self.assertEqual(report["unmapped_expense_accounts"], [])
		from inn.inn_hotels.cashflow.outflows import calculate_outflows

		result = calculate_outflows(
			"2030-01-01", "2030-01-31", COMPANY, require_full_months=False
		)
		self.assertEqual(result["unmapped_gl_expenses"], [])
		self.assertEqual(result["total_outflows"], 0)
		self.assertEqual(
			{b["bucket_name"] for b in result["buckets"]},
			set(DEFAULT_BUCKET_NAMES),
		)


def salary_rows(doc):
	return list(doc.accounts)
