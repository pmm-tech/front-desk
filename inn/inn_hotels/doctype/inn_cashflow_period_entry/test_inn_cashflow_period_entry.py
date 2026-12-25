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
	_ensure_test_user,
)
from inn.inn_hotels.doctype.inn_cashflow_period_entry.inn_cashflow_period_entry import (
	get_period_defaults,
)


def _ensure_fiscal_year(year_name, start_date, end_date):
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


def _ensure_liability_account(company, account_name):
	abbr = frappe.db.get_value("Company", company, "abbr")
	full_name = f"{account_name} - {abbr}"
	if frappe.db.exists("Account", full_name):
		return full_name

	parent = frappe.db.get_value(
		"Account",
		{"company": company, "is_group": 1, "root_type": "Liability"},
		"name",
	)
	if not parent:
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
		parent = root.name

	acc = frappe.get_doc(
		{
			"doctype": "Account",
			"account_name": account_name,
			"parent_account": parent,
			"company": company,
			"is_group": 0,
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
		cls.fy_2025 = _ensure_fiscal_year("_Test CF 2025", "2025-01-01", "2025-12-31")
		cls.fy_2026 = _ensure_fiscal_year("_Test CF 2026", "2026-01-01", "2026-12-31")
		cls.pb1_account = _ensure_liability_account(cls.company, "_Test CF PB1 Payable")
		cls.sc_account = _ensure_liability_account(cls.company, "_Test CF SC Payable")

		cls.hm_user = _ensure_test_user("cf_pe_hm@example.com", "Hotel Manager")
		cls.am_user = _ensure_test_user("cf_pe_am@example.com", "Accounts Manager")
		cls.res_user = _ensure_test_user("cf_pe_res@example.com", "Hotel Reservation User")

		# Create a manual bucket for testing manual outflow lines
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

		frappe.db.commit()

	def setUp(self):
		frappe.set_user("Administrator")
		self._created_entries = []
		self._created_gle_names = []
		self._orig_pb1 = frappe.db.get_single_value("Inn Cashflow Settings", "pb1_reference_account")
		self._orig_sc = frappe.db.get_single_value(
			"Inn Cashflow Settings", "service_charge_reference_account"
		)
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
		settings = frappe.get_single("Inn Cashflow Settings")
		settings.pb1_reference_account = self._orig_pb1
		settings.service_charge_reference_account = self._orig_sc
		settings.save(ignore_permissions=True)
		frappe.db.commit()

	def _insert_gle(self, account, posting_date, credit=0.0, debit=0.0, is_cancelled=0):
		name = f"_TCF_GLE_{len(self._created_gle_names) + 1}_{frappe.generate_hash(length=6)}"
		frappe.db.sql(
			"""
			INSERT INTO `tabGL Entry`
				(name, creation, modified, modified_by, owner, docstatus, idx,
				 posting_date, account, company, credit, debit,
				 credit_in_account_currency, debit_in_account_currency, is_cancelled)
			VALUES
				(%(name)s, NOW(), NOW(), 'Administrator', 'Administrator', 1, 0,
				 %(posting_date)s, %(account)s, %(company)s, %(credit)s, %(debit)s,
				 %(credit)s, %(debit)s, %(is_cancelled)s)
			""",
			{
				"name": name,
				"posting_date": posting_date,
				"account": account,
				"company": self.company,
				"credit": flt(credit),
				"debit": flt(debit),
				"is_cancelled": is_cancelled,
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
	# Period date derivation & validation
	# ------------------------------------------------------------------
	def test_derives_period_start_and_end(self):
		oct_entry = self._make_entry(self.fy_2026, 10)
		self.assertEqual(oct_entry.period_start, date(2026, 10, 1))
		self.assertEqual(oct_entry.period_end, date(2026, 10, 31))

		feb_entry = self._make_entry(self.fy_2026, 2)
		self.assertEqual(feb_entry.period_start, date(2026, 2, 1))
		self.assertEqual(feb_entry.period_end, date(2026, 2, 28))

	def test_rejects_invalid_month(self):
		for bad_month in (0, 13, -2):
			with self.assertRaises(frappe.ValidationError):
				self._make_entry(self.fy_2026, bad_month)

	# ------------------------------------------------------------------
	# Uniqueness per (company, fiscal_year, month)
	# ------------------------------------------------------------------
	def test_enforces_uniqueness_per_company_fy_month(self):
		self._make_entry(self.fy_2026, 9)
		with self.assertRaises(frappe.ValidationError):
			self._make_entry(self.fy_2026, 9)

		# Also reject updating an existing entry to collide with another period
		other = self._make_entry(self.fy_2026, 5)
		other.month = 9
		with self.assertRaises(frappe.ValidationError):
			other.save()

	# ------------------------------------------------------------------
	# Manual lines validation
	# ------------------------------------------------------------------
	def test_manual_lines_require_positive_amount(self):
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

		# Creating Nov without opening_bank_cash auto-fills Rp 500M from Closed Oct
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
	def test_populates_accrued_pb1_and_service_charge_references_from_gl(self):
		# November 2026 GL entries: credits minus reversal debits; cancelled & out-of-range ignored
		self._insert_gle(self.pb1_account, "2026-11-05", credit=30_000_000, debit=0)
		self._insert_gle(self.pb1_account, "2026-11-18", credit=25_000_000, debit=5_000_000)
		self._insert_gle(self.pb1_account, "2026-11-20", credit=99_000_000, debit=0, is_cancelled=1)
		self._insert_gle(self.pb1_account, "2026-10-31", credit=40_000_000, debit=0)  # prior month

		self._insert_gle(self.sc_account, "2026-11-10", credit=42_000_000, debit=2_000_000)
		self._insert_gle(self.sc_account, "2026-12-01", credit=15_000_000, debit=0)  # next month
		frappe.db.commit()

		nov = self._make_entry(self.fy_2026, 11, status="Draft")
		self.assertEqual(flt(nov.accrued_pb1_reference), 50_000_000.0)
		self.assertEqual(flt(nov.accrued_service_charge_reference), 40_000_000.0)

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
