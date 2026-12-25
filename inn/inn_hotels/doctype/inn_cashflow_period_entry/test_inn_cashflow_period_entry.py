# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Tests for Inn Cashflow Period Entry DocType."""

from datetime import date
import unittest

import frappe
from frappe.utils import flt

from inn.inn_hotels.doctype.inn_cashflow_bucket.test_inn_cashflow_bucket import (
	ALLOWED_ROLES,
	_ensure_company_and_accounts,
	_ensure_second_company_and_account,
	_ensure_test_user,
	_restore_settings,
	_snapshot_settings,
)
from inn.inn_hotels.doctype.inn_cashflow_period_entry.inn_cashflow_period_entry import (
	derive_period_dates,
	get_accrued_gl_amount,
	get_period_defaults,
)


def _ensure_fiscal_year(year_name, start_date, end_date):
	existing = frappe.db.get_value(
		"Fiscal Year",
		{"year_start_date": start_date, "year_end_date": end_date},
		"name",
	)
	if existing:
		return existing
	if not frappe.db.exists("Fiscal Year", year_name):
		doc = frappe.get_doc(
			{
				"doctype": "Fiscal Year",
				"year": year_name,
				"year_start_date": start_date,
				"year_end_date": end_date,
			}
		)
		doc.insert(ignore_permissions=True)
	return year_name


def _ensure_liability_account(company, account_name, parent_account=None, is_group=0):
	abbr = frappe.db.get_value("Company", company, "abbr")
	full_name = f"{account_name} - {abbr}"
	if frappe.db.exists("Account", full_name):
		return full_name

	if not parent_account:
		parent_account = frappe.db.get_value(
			"Account",
			{"company": company, "is_group": 1, "root_type": "Liability"},
			"name",
		)
		if not parent_account:
			root = frappe.get_doc(
				{
					"doctype": "Account",
					"account_name": "_Test CF Liabilities",
					"company": company,
					"is_group": 1,
					"root_type": "Liability",
					"report_type": "Balance Sheet",
				}
			)
			root.insert(ignore_permissions=True)
			parent_account = root.name

	acc = frappe.get_doc(
		{
			"doctype": "Account",
			"account_name": account_name,
			"parent_account": parent_account,
			"company": company,
			"is_group": is_group,
			"root_type": "Liability",
			"report_type": "Balance Sheet",
		}
	)
	acc.insert(ignore_permissions=True)
	return acc.name


class TestInnCashflowPeriodEntry(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.company, cls.expense_accounts = _ensure_company_and_accounts()
		cls.company2, cls.company2_expense = _ensure_second_company_and_account()

		cls.fy_2025 = _ensure_fiscal_year("_Test CF 2025", "2025-01-01", "2025-12-31")
		cls.fy_2026 = _ensure_fiscal_year("_Test CF 2026", "2026-01-01", "2026-12-31")
		cls.fy_non_calendar = _ensure_fiscal_year("_Test CF FY 32-33", "2032-04-01", "2033-03-31")

		cls.pb1_account = _ensure_liability_account(cls.company, "_Test CF PB1 Payable")
		cls.sc_account = _ensure_liability_account(cls.company, "_Test CF SC Payable")
		cls.tax_group_account = _ensure_liability_account(
			cls.company, "_Test CF Tax Group", is_group=1
		)
		cls.tax_child_a = _ensure_liability_account(
			cls.company, "_Test CF Tax Child A", parent_account=cls.tax_group_account, is_group=0
		)
		cls.tax_child_b = _ensure_liability_account(
			cls.company, "_Test CF Tax Child B", parent_account=cls.tax_group_account, is_group=0
		)

		cls.hm_user = _ensure_test_user("cf_pe_hm@example.com", "Hotel Manager")
		cls.am_user = _ensure_test_user("cf_pe_am@example.com", "Accounts Manager")
		cls.res_user = _ensure_test_user("cf_pe_res@example.com", "Hotel Reservation User")

		# Manual buckets for company 1 and company 2
		cls.bucket_name = "_Test CF Period Entry Bucket"
		if not frappe.db.exists("Inn Cashflow Bucket", cls.bucket_name):
			frappe.get_doc(
				{
					"doctype": "Inn Cashflow Bucket",
					"bucket_name": cls.bucket_name,
					"source_type": "Manual",
					"is_active": 1,
					"display_order": 40,
					"color_hex": "#8B5CF6",
					"company": cls.company,
				}
			).insert(ignore_permissions=True)

		cls.bucket_company2 = "_Test CF Period Entry Bucket Co2"
		if not frappe.db.exists("Inn Cashflow Bucket", cls.bucket_company2):
			frappe.get_doc(
				{
					"doctype": "Inn Cashflow Bucket",
					"bucket_name": cls.bucket_company2,
					"source_type": "Manual",
					"is_active": 1,
					"display_order": 45,
					"color_hex": "#10B981",
					"company": cls.company2,
				}
			).insert(ignore_permissions=True)

		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		self._created_entries = []
		self._created_gle_names = []
		self._settings_snapshot = _snapshot_settings()
		settings = frappe.get_single("Inn Cashflow Settings")
		settings.default_company = self.company
		settings.pb1_reference_account = self.pb1_account
		settings.service_charge_reference_account = self.sc_account
		settings.save(ignore_permissions=True)
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in self._created_entries:
			if frappe.db.exists("Inn Cashflow Period Entry", name):
				frappe.delete_doc("Inn Cashflow Period Entry", name, force=1, ignore_permissions=True)
		if self._created_gle_names:
			frappe.db.sql(
				"DELETE FROM `tabGL Entry` WHERE name IN %(names)s",
				{"names": tuple(self._created_gle_names)},
			)
		_restore_settings(self._settings_snapshot)
		frappe.db.commit()

	def _insert_gle(
		self,
		account,
		posting_date,
		credit=0.0,
		debit=0.0,
		is_cancelled=0,
		is_opening="No",
		voucher_type=None,
	):
		name = f"_TCF_GLE_{len(self._created_gle_names) + 1}_{frappe.generate_hash(length=6)}"
		frappe.db.sql(
			"""
			INSERT INTO `tabGL Entry`
				(name, creation, modified, modified_by, owner, docstatus, idx,
				 posting_date, account, company, credit, debit,
				 credit_in_account_currency, debit_in_account_currency, is_cancelled, is_opening, voucher_type)
			VALUES
				(%(name)s, NOW(), NOW(), 'Administrator', 'Administrator', 1, 0,
				 %(posting_date)s, %(account)s, %(company)s, %(credit)s, %(debit)s,
				 %(credit)s, %(debit)s, %(is_cancelled)s, %(is_opening)s, %(voucher_type)s)
			""",
			{
				"name": name,
				"posting_date": posting_date,
				"account": account,
				"company": self.company,
				"credit": flt(credit),
				"debit": flt(debit),
				"is_cancelled": is_cancelled,
				"is_opening": is_opening,
				"voucher_type": voucher_type,
			},
		)
		self._created_gle_names.append(name)
		return name

	def _make_entry(self, fiscal_year, month, **kwargs):
		payload = {
			"doctype": "Inn Cashflow Period Entry",
			"company": kwargs.pop("company", self.company),
			"fiscal_year": fiscal_year,
			"month": month,
			"status": kwargs.pop("status", "Draft"),
		}
		payload.update(kwargs)
		doc = frappe.get_doc(payload)
		doc.insert()
		self._created_entries.append(doc.name)
		return doc

	# ------------------------------------------------------------------
	# Period date derivation & month parsing
	# ------------------------------------------------------------------
	def test_derives_period_start_and_end(self):
		oct_entry = self._make_entry(self.fy_2026, 10)
		self.assertEqual(oct_entry.period_start, date(2026, 10, 1))
		self.assertEqual(oct_entry.period_end, date(2026, 10, 31))

		feb_entry = self._make_entry(self.fy_2026, 2)
		self.assertEqual(feb_entry.period_start, date(2026, 2, 1))
		self.assertEqual(feb_entry.period_end, date(2026, 2, 28))

	def test_derive_period_dates_accepts_padded_string_and_whole_float(self):
		for valid_month in ("09", " 09 ", 9.0, "9.0"):
			start, end = derive_period_dates(self.fy_2026, valid_month)
			self.assertEqual(start, date(2026, 9, 1))
			self.assertEqual(end, date(2026, 9, 30))

		for bad_month in (0, 13, -2, True, False, 9.5, "9.5", "abc", "", None):
			with self.assertRaises(frappe.ValidationError, msg=f"Should reject {bad_month!r}"):
				derive_period_dates(self.fy_2026, bad_month)

	def test_derive_period_dates_non_calendar_fiscal_year(self):
		# FY Apr 2032 - Mar 2033
		self.assertEqual(
			derive_period_dates(self.fy_non_calendar, 4),
			(date(2032, 4, 1), date(2032, 4, 30)),
		)
		self.assertEqual(
			derive_period_dates(self.fy_non_calendar, 12),
			(date(2032, 12, 1), date(2032, 12, 31)),
		)
		self.assertEqual(
			derive_period_dates(self.fy_non_calendar, 2),
			(date(2033, 2, 1), date(2033, 2, 28)),
		)

	# ------------------------------------------------------------------
	# Uniqueness & immutability of period key (company, fiscal_year, month)
	# ------------------------------------------------------------------
	def test_enforces_uniqueness_and_immutability_of_period_key(self):
		self._make_entry(self.fy_2026, 9)
		with self.assertRaises(frappe.ValidationError):
			self._make_entry(self.fy_2026, 9)

		# Editing month, fiscal_year, or company on an existing entry is rejected
		may = self._make_entry(self.fy_2026, 5)
		original_name = may.name

		may.month = 6
		with self.assertRaises(frappe.ValidationError):
			may.save()

		may.reload()
		may.fiscal_year = self.fy_2025
		with self.assertRaises(frappe.ValidationError):
			may.save()

		may.reload()
		may.company = self.company2
		with self.assertRaises(frappe.ValidationError):
			may.save()

		may.reload()
		self.assertEqual(may.name, original_name)
		self.assertEqual(may.month, 5)

	# ------------------------------------------------------------------
	# Manual lines validation
	# ------------------------------------------------------------------
	def test_manual_lines_validations(self):
		# Zero and negative amounts rejected
		for bad_amount in (0, -50000):
			with self.assertRaises(frappe.ValidationError):
				self._make_entry(
					self.fy_2026,
					8,
					manual_lines=[
						{
							"direction": "Outflow",
							"bucket": self.bucket_name,
							"category_label": "Cicilan Bank",
							"amount": bad_amount,
						}
					],
				)

		# Outflow without bucket rejected
		with self.assertRaises(frappe.ValidationError):
			self._make_entry(
				self.fy_2026,
				8,
				manual_lines=[
					{
						"direction": "Outflow",
						"category_label": "Unbucketed Outflow",
						"amount": 1_000_000,
					}
				],
			)

		# Invalid direction rejected
		with self.assertRaises(frappe.ValidationError):
			self._make_entry(
				self.fy_2026,
				8,
				manual_lines=[
					{
						"direction": "Transfer",
						"bucket": self.bucket_name,
						"category_label": "Invalid Dir",
						"amount": 1_000_000,
					}
				],
			)

		# Cross-company bucket rejected
		with self.assertRaises(frappe.ValidationError):
			self._make_entry(
				self.fy_2026,
				8,
				manual_lines=[
					{
						"direction": "Outflow",
						"bucket": self.bucket_company2,
						"category_label": "Wrong Company Bucket",
						"amount": 1_000_000,
					}
				],
			)

		# Valid Outflow (with bucket) + valid Inflow (without bucket) accepted
		valid = self._make_entry(
			self.fy_2026,
			8,
			manual_lines=[
				{
					"direction": "Outflow",
					"bucket": self.bucket_name,
					"category_label": "Cicilan Bank",
					"amount": 25_000_000,
					"notes": "BCA loan installment",
				},
				{
					"direction": "Inflow",
					"category_label": "Late OTA Settlement - Traveloka",
					"amount": 40_000_000,
				},
			],
		)
		self.assertEqual(len(valid.manual_lines), 2)

	# ------------------------------------------------------------------
	# Auto-carry opening_bank_cash from immediately preceding Closed period
	# ------------------------------------------------------------------
	def test_auto_carry_opening_balance_from_previous_closed_period(self):
		self._make_entry(
			self.fy_2026,
			10,
			status="Closed",
			opening_bank_cash=350_000_000,
			actual_closing_bank_cash=500_000_000,
		)

		nov = self._make_entry(self.fy_2026, 11, status="Draft")
		self.assertEqual(flt(nov.opening_bank_cash), 500_000_000.0)

	def test_auto_carry_works_across_fiscal_year_boundary(self):
		self._make_entry(
			self.fy_2025,
			12,
			status="Closed",
			opening_bank_cash=400_000_000,
			actual_closing_bank_cash=612_500_000,
		)
		jan = self._make_entry(self.fy_2026, 1, status="Draft")
		self.assertEqual(flt(jan.opening_bank_cash), 612_500_000.0)

	def test_does_not_carry_from_draft_previous_period(self):
		self._make_entry(
			self.fy_2026,
			6,
			status="Draft",
			opening_bank_cash=100_000_000,
			actual_closing_bank_cash=250_000_000,
		)
		jul = self._make_entry(self.fy_2026, 7, status="Draft")
		self.assertEqual(flt(jul.opening_bank_cash), 0.0)

	def test_explicit_opening_balance_override_is_preserved(self):
		self._make_entry(
			self.fy_2026,
			3,
			status="Closed",
			opening_bank_cash=100_000_000,
			actual_closing_bank_cash=200_000_000,
		)
		apr = self._make_entry(self.fy_2026, 4, status="Draft", opening_bank_cash=205_000_000)
		self.assertEqual(flt(apr.opening_bank_cash), 205_000_000.0)

	# ------------------------------------------------------------------
	# Accrued PB1 & Service Charge reference from GL Entry
	# ------------------------------------------------------------------
	def test_populates_accrued_references_excludes_opening_and_overwrites_tampered_values(self):
		self._insert_gle(self.pb1_account, "2026-11-05", credit=30_000_000, debit=0)
		self._insert_gle(self.pb1_account, "2026-11-18", credit=25_000_000, debit=5_000_000)
		self._insert_gle(self.pb1_account, "2026-11-20", credit=99_000_000, debit=0, is_cancelled=1)
		self._insert_gle(self.pb1_account, "2026-11-01", credit=88_000_000, debit=0, is_opening="Yes")
		self._insert_gle(self.pb1_account, "2026-10-31", credit=40_000_000, debit=0)

		self._insert_gle(self.sc_account, "2026-11-10", credit=42_000_000, debit=2_000_000)
		self._insert_gle(self.sc_account, "2026-11-01", credit=77_000_000, debit=0, is_opening="Yes")
		self._insert_gle(self.sc_account, "2026-12-01", credit=15_000_000, debit=0)
		frappe.db.commit()

		# Tampered read-only payload values on insert are overwritten to GL truth
		nov = self._make_entry(
			self.fy_2026,
			11,
			status="Draft",
			accrued_pb1_reference=999_999_999,
			accrued_service_charge_reference=888_888_888,
		)
		self.assertEqual(flt(nov.accrued_pb1_reference), 50_000_000.0)
		self.assertEqual(flt(nov.accrued_service_charge_reference), 40_000_000.0)

		# Tampered values on subsequent save are also overwritten
		nov.accrued_pb1_reference = 123
		nov.accrued_service_charge_reference = 456
		nov.save()
		self.assertEqual(flt(nov.accrued_pb1_reference), 50_000_000.0)
		self.assertEqual(flt(nov.accrued_service_charge_reference), 40_000_000.0)

	def test_group_account_accrued_gl_amount_sums_children_and_excludes_opening(self):
		self._insert_gle(self.tax_child_a, "2026-01-10", credit=12_000_000, debit=2_000_000)
		self._insert_gle(self.tax_child_b, "2026-01-20", credit=8_000_000, debit=0)
		self._insert_gle(self.tax_child_a, "2026-01-01", credit=50_000_000, debit=0, is_opening="Yes")
		self._insert_gle(self.tax_child_b, "2026-01-15", credit=30_000_000, debit=0, is_cancelled=1)
		frappe.db.commit()

		total = get_accrued_gl_amount(
			self.company, self.tax_group_account, date(2026, 1, 1), date(2026, 1, 31)
		)
		self.assertEqual(flt(total), 18_000_000.0)

	def test_accrued_gl_amount_excludes_period_closing_voucher_entries(self):
		self._insert_gle(self.pb1_account, "2026-11-05", credit=30_000_000, debit=0)
		self._insert_gle(
			self.pb1_account,
			"2026-11-30",
			credit=40_000_000,
			debit=0,
			voucher_type="Period Closing Voucher",
		)
		self._insert_gle(self.sc_account, "2026-11-12", credit=14_000_000, debit=0)
		self._insert_gle(
			self.sc_account,
			"2026-11-30",
			credit=25_000_000,
			debit=0,
			voucher_type="Period Closing Voucher",
		)
		self._insert_gle(self.tax_child_a, "2026-11-10", credit=12_000_000, debit=0)
		self._insert_gle(
			self.tax_child_a,
			"2026-11-30",
			credit=99_000_000,
			debit=0,
			voucher_type="Period Closing Voucher",
		)
		frappe.db.commit()

		self.assertEqual(
			flt(
				get_accrued_gl_amount(
					self.company, self.pb1_account, date(2026, 11, 1), date(2026, 11, 30)
				)
			),
			30_000_000.0,
		)
		self.assertEqual(
			flt(
				get_accrued_gl_amount(
					self.company, self.sc_account, date(2026, 11, 1), date(2026, 11, 30)
				)
			),
			14_000_000.0,
		)
		self.assertEqual(
			flt(
				get_accrued_gl_amount(
					self.company, self.tax_group_account, date(2026, 11, 1), date(2026, 11, 30)
				)
			),
			12_000_000.0,
		)

	def test_get_period_defaults_returns_opening_and_accrued_refs(self):
		oct_doc = self._make_entry(
			self.fy_2026,
			10,
			status="Closed",
			opening_bank_cash=200_000_000,
			actual_closing_bank_cash=450_000_000,
		)
		self._insert_gle(self.pb1_account, "2026-11-12", credit=11_000_000, debit=1_000_000)
		self._insert_gle(self.sc_account, "2026-11-14", credit=14_000_000, debit=0)
		frappe.db.commit()

		nov_defaults = get_period_defaults(self.company, self.fy_2026, "11")
		self.assertEqual(nov_defaults["period_start"], "2026-11-01")
		self.assertEqual(nov_defaults["period_end"], "2026-11-30")
		self.assertEqual(flt(nov_defaults["opening_bank_cash"]), 450_000_000.0)
		self.assertEqual(nov_defaults["previous_period_entry"], oct_doc.name)
		self.assertEqual(flt(nov_defaults["accrued_pb1_reference"]), 10_000_000.0)
		self.assertEqual(flt(nov_defaults["accrued_service_charge_reference"]), 14_000_000.0)

		# Period with no prior Closed entry returns opening_bank_cash = None
		jul_defaults = get_period_defaults(self.company, self.fy_2026, "07")
		self.assertIsNone(jul_defaults["opening_bank_cash"])
		self.assertIsNone(jul_defaults["previous_period_entry"])

	def test_get_period_defaults_does_not_auto_carry_missing_zero_closing_balance(self):
		oct_doc = self._make_entry(
			self.fy_2026,
			10,
			status="Closed",
			opening_bank_cash=200_000_000,
			actual_closing_bank_cash=0,
		)
		nov_defaults = get_period_defaults(self.company, self.fy_2026, "11")
		self.assertEqual(nov_defaults["previous_period_entry"], oct_doc.name)
		self.assertIsNone(nov_defaults["opening_bank_cash"])

	# ------------------------------------------------------------------
	# Strict permissions & whitelisted helper guard
	# ------------------------------------------------------------------
	def test_permissions_strictly_scoped_and_whitelisted_helper_guarded(self):
		meta = frappe.get_meta("Inn Cashflow Period Entry")
		perm_roles = {p.role for p in meta.permissions}
		self.assertEqual(perm_roles, ALLOWED_ROLES)

		for allowed_user in (self.hm_user, self.am_user):
			frappe.set_user(allowed_user)
			self.assertTrue(frappe.has_permission("Inn Cashflow Period Entry", "read", user=allowed_user))
			self.assertTrue(frappe.has_permission("Inn Cashflow Period Entry", "write", user=allowed_user))
			self.assertTrue(frappe.has_permission("Inn Cashflow Period Entry", "create", user=allowed_user))
			res = get_period_defaults(self.company, self.fy_2026, 11)
			self.assertEqual(res["period_start"], "2026-11-01")
			self.assertEqual(res["period_end"], "2026-11-30")

		frappe.set_user(self.res_user)
		for ptype in ("read", "write", "create", "delete"):
			self.assertFalse(
				frappe.has_permission("Inn Cashflow Period Entry", ptype, user=self.res_user),
				f"Hotel Reservation User must NOT have {ptype} on Inn Cashflow Period Entry",
			)
		with self.assertRaises(frappe.PermissionError):
			get_period_defaults(self.company, self.fy_2026, 11)
