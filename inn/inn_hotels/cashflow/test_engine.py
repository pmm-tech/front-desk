# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Tests for the Executive Cashflow calculation engine (Tasks 3 & 4).

Pure arithmetic tests exercise the Two-Truths decomposition and bank-anchor
reconciliation without a database. DB-backed tests cover GL bucket aggregation,
the unmapped active expense guard, manual lines from ``Inn Cashflow Period
Entry``, open-folio unpaid detection, and default Closed-YTD range resolution
using dedicated fixture companies, fiscal years, and dates (2027-2029) that do
not overlap other test data on the bench.
"""

import calendar
from datetime import date
import unittest

import frappe
from frappe.utils import getdate, today

from inn.helper.revenue_lines import (
	LINE_BANQUET,
	LINE_BREAKFAST,
	LINE_LAUNDRY,
	LINE_OTHER,
	LINE_RESTAURANT,
	LINE_ROOM_SERVICE,
)
from inn.inn_hotels.cashflow.inflows import (
	_merge_money_buckets,
	calculate_inflows,
	decompose_channel_inflows,
	decompose_inflows,
	get_manual_inflow_lines,
	get_unpaid_and_city_ledger_by_channel,
)
from inn.inn_hotels.cashflow.gl_utils import gl_closing_exclusion_sql
from inn.inn_hotels.cashflow.outflows import calculate_outflows
from inn.inn_hotels.cashflow.summary import (
	build_cashflow_summary,
	compute_bank_reconciliation,
	iter_year_months,
	resolve_company,
	resolve_default_date_range,
	safe_percentage,
)
from inn.inn_hotels.doctype.inn_cashflow_bucket.test_inn_cashflow_bucket import (
	_ensure_company,
	_ensure_test_user,
	_restore_settings,
	_snapshot_settings,
)
from inn.inn_hotels.report.front_desk_daily_revenue_recap.front_desk_daily_revenue_recap import (
	UNASSIGNED_CHANNEL,
	new_money_bucket,
)

COMPANY = "_Test ZCF Engine Hotel"
COMPANY_ABBR = "ZCFE"
NO_ENTRY_COMPANY = "_Test ZCF NoEntry Hotel"
NO_ENTRY_ABBR = "ZCFN"


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------
def _ensure_account(
	company,
	account_name,
	root_type="Expense",
	parent_account=None,
	is_group=0,
	disabled=0,
):
	abbr = frappe.db.get_value("Company", company, "abbr")
	full_name = f"{account_name} - {abbr}"
	if frappe.db.exists("Account", full_name):
		return full_name

	report_type = "Profit and Loss" if root_type in ("Expense", "Income") else "Balance Sheet"
	if not parent_account:
		roots = frappe.get_all(
			"Account",
			filters={"company": company, "is_group": 1, "root_type": root_type},
			fields=["name", "parent_account"],
		)
		parent_account = next((r.name for r in roots if not r.parent_account), None)
		if not parent_account:
			root = frappe.get_doc(
				{
					"doctype": "Account",
					"account_name": f"_Test ZCF {root_type} Root",
					"company": company,
					"is_group": 1,
					"root_type": root_type,
					"report_type": report_type,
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
			"root_type": root_type,
			"report_type": report_type,
			"disabled": disabled,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def _ensure_fiscal_year(year_name, start_date, end_date):
	existing = frappe.db.get_value(
		"Fiscal Year",
		{"year_start_date": start_date, "year_end_date": end_date},
		"name",
	)
	if existing:
		return existing
	if not frappe.db.exists("Fiscal Year", year_name):
		frappe.get_doc(
			{
				"doctype": "Fiscal Year",
				"year": year_name,
				"year_start_date": start_date,
				"year_end_date": end_date,
			}
		).insert(ignore_permissions=True)
	return year_name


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


def _ensure_bucket(
	company,
	bucket_name,
	source_type="GL",
	accounts=None,
	excluded=None,
	display_order=10,
	color_hex="#2B4C7E",
	is_active=1,
):
	if frappe.db.exists("Inn Cashflow Bucket", bucket_name):
		frappe.delete_doc(
			"Inn Cashflow Bucket", bucket_name, force=1, ignore_permissions=True
		)
	doc = frappe.get_doc(
		{
			"doctype": "Inn Cashflow Bucket",
			"bucket_name": bucket_name,
			"source_type": source_type,
			"is_active": is_active,
			"display_order": display_order,
			"color_hex": color_hex,
			"company": company,
			"accounts": [{"account": a} for a in (accounts or [])],
			"excluded_accounts": [{"account": a} for a in (excluded or [])],
		}
	)
	doc.insert(ignore_permissions=True)
	return doc


def _insert_gle(
	company,
	account,
	posting_date,
	debit=0.0,
	credit=0.0,
	is_cancelled=0,
	is_opening="No",
	voucher_type=None,
):
	name = f"_TZCF_GLE_{frappe.generate_hash(length=12)}"
	frappe.db.sql(
		"""
		INSERT INTO `tabGL Entry`
			(name, creation, modified, modified_by, owner, docstatus, idx,
			 posting_date, account, company, credit, debit,
			 credit_in_account_currency, debit_in_account_currency,
			 is_cancelled, is_opening, voucher_type)
		VALUES
			(%(name)s, NOW(), NOW(), 'Administrator', 'Administrator', 1, 0,
			 %(posting_date)s, %(account)s, %(company)s, %(credit)s, %(debit)s,
			 %(credit)s, %(debit)s, %(is_cancelled)s, %(is_opening)s, %(voucher_type)s)
		""",
		{
			"name": name,
			"posting_date": getdate(posting_date),
			"account": account,
			"company": company,
			"credit": credit,
			"debit": debit,
			"is_cancelled": is_cancelled,
			"is_opening": is_opening,
			"voucher_type": voucher_type,
		},
	)
	return name


def _delete_gles(names):
	if names:
		frappe.db.sql("DELETE FROM `tabGL Entry` WHERE name IN %(names)s", {"names": tuple(names)})


def _cleanup_stale_test_data(company, fiscal_year=None, channel=None):
	"""Remove leftovers from a previously interrupted test run for our fixtures only."""
	for name in frappe.get_all(
		"Inn Cashflow Period Entry", filters={"company": company}, pluck="name"
	):
		frappe.delete_doc(
			"Inn Cashflow Period Entry", name, force=1, ignore_permissions=True
		)
	for name in frappe.get_all("Inn Cashflow Bucket", filters={"company": company}, pluck="name"):
		frappe.delete_doc(
			"Inn Cashflow Bucket", name, force=1, ignore_permissions=True
		)
	frappe.db.sql(
		"DELETE FROM `tabGL Entry` WHERE company = %(company)s",
		{"company": company},
	)
	if channel:
		for name in frappe.get_all("Inn Folio", filters={"channel": channel}, pluck="name"):
			frappe.delete_doc("Inn Folio", name, force=1, ignore_permissions=True)
	frappe.db.commit()


def _delete_test_company(company):
	"""Remove our dedicated test company so it cannot affect other tests' company selection."""
	frappe.set_user("Administrator")
	if frappe.db.exists("Company", company):
		frappe.delete_doc("Company", company, force=1, ignore_permissions=True)
		frappe.db.commit()


def _make_folio(channel):
	doc = frappe.new_doc("Inn Folio")
	doc.flags.ignore_links = True
	doc.type = "Guest"
	doc.customer_id = "TEST-CUST"
	doc.channel = channel
	doc.insert(ignore_permissions=True)
	return doc


def _add_folio_transaction(
	folio,
	transaction_type,
	flag,
	amount,
	audit_date,
	mode_of_payment=None,
	is_void=0,
	debit_account=None,
	credit_account=None,
):
	folio.flags.ignore_links = True
	folio.append(
		"folio_transaction",
		{
			"transaction_type": transaction_type,
			"flag": flag,
			"amount": amount,
			"audit_date": audit_date,
			"mode_of_payment": mode_of_payment,
			"is_void": is_void,
			"debit_account": debit_account,
			"credit_account": credit_account,
		},
	)
	folio.save(ignore_permissions=True)
	return folio


def _money_bucket(
	*,
	room_gross=0.0,
	breakfast_gross=0.0,
	restaurant=0.0,
	room_service=0.0,
	banquet=0.0,
	laundry=0.0,
	other=0.0,
	credits=0.0,
	refunds=0.0,
	commission=0.0,
	modes=None,
):
	mb = new_money_bucket()
	mb["room_revenue_gross"] = room_gross
	mb["breakfast_gross"] = breakfast_gross
	mb[LINE_RESTAURANT] = restaurant
	mb[LINE_ROOM_SERVICE] = room_service
	mb[LINE_BANQUET] = banquet
	mb[LINE_LAUNDRY] = laundry
	mb[LINE_OTHER] = other
	mb["total_collected"] = credits
	mb["refund"] = refunds
	mb["commission"] = commission
	mb["modes"] = dict(modes or {})
	return mb


def _aggregate(mb):
	"""Run a report money bucket through the same merge path as calculate_inflows."""
	merged = _merge_money_buckets({date(2026, 1, 1): {UNASSIGNED_CHANNEL: mb}})
	return merged[UNASSIGNED_CHANNEL]


def _period_entry(
	company,
	fiscal_year,
	month,
	*,
	status="Closed",
	opening_bank_cash=None,
	actual_closing_bank_cash=0.0,
	manual_lines=None,
):
	doc = frappe.get_doc(
		{
			"doctype": "Inn Cashflow Period Entry",
			"company": company,
			"fiscal_year": fiscal_year,
			"month": month,
			"status": status,
			"opening_bank_cash": opening_bank_cash,
			"actual_closing_bank_cash": actual_closing_bank_cash,
			"manual_lines": manual_lines or [],
		}
	)
	doc.insert(ignore_permissions=True)
	return doc


def _recon_entry(year, month, status, opening, closing, fiscal_year="FY2026"):
	last_day = calendar.monthrange(year, month)[1]
	return frappe._dict(
		{
			"name": f"CF-{year}-{month:02d}",
			"fiscal_year": fiscal_year,
			"month": month,
			"status": status,
			"period_start": date(year, month, 1),
			"period_end": date(year, month, last_day),
			"opening_bank_cash": opening,
			"actual_closing_bank_cash": closing,
		}
	)


# ---------------------------------------------------------------------------
# Task 3: pure Two-Truths inflow decomposition
# ---------------------------------------------------------------------------
class TestInflowDecomposition(unittest.TestCase):
	SETTINGS_MAP = {"City Ledger": "City Ledger", "Voucher": "Voucher"}

	def test_jakarta_fixture_excludes_city_ledger_and_voucher_from_cash(self):
		credits = {
			"City Ledger": 4_350_000_000,
			"Voucher": 53_700_000,
			"CASH": 305_000_000,
			"BCA Online Transfer": 2_770_000_000,
			"BCA QRIS": 1_160_000_000,
			"BCA EDC": 336_000_000,
			"MANDIRI TRANSFER": 361_000_000,
			"Mandiri EDC": 74_000_000,
			"MANDIRI QRIS": 29_000_000,
		}
		total_credits = sum(credits.values())
		self.assertEqual(total_credits, 9_438_700_000)
		refunds = 50_000_000
		gross = 6_000_000_000
		mb = _money_bucket(
			room_gross=gross,
			credits=total_credits,
			refunds=refunds,
			commission=0,
			modes=credits,
		)
		result = decompose_inflows(
			{date(2026, 11, 1): {UNASSIGNED_CHANNEL: mb}},
			self.SETTINGS_MAP,
			manual_inflow_lines=[
				{
					"period_entry": "CF-HDI-FY2026-11",
					"period_start": date(2026, 11, 1),
					"period_end": date(2026, 11, 30),
					"category_label": "Late OTA Bank Settlement",
					"amount": 200_000_000,
					"notes": "BCA wire",
				},
				{
					"period_entry": "CF-HDI-FY2026-11",
					"period_start": date(2026, 11, 1),
					"period_end": date(2026, 11, 30),
					"category_label": "Owner Top Up",
					"amount": 50_000_000,
					"notes": "",
				},
			],
			open_folio_unpaid=120_000_000,
		)
		self.assertEqual(result["gross_revenue"], gross)
		self.assertEqual(result["total_folio_credits"], total_credits)
		self.assertEqual(result["city_ledger_billed"], 4_350_000_000)
		self.assertEqual(result["voucher_non_cash"], 53_700_000)
		self.assertEqual(result["other_non_cash"], 0.0)
		self.assertEqual(result["non_cash_credits"], 4_403_700_000)
		self.assertEqual(result["refunds"], refunds)
		self.assertEqual(result["front_desk_cash_collected"], 4_985_000_000)
		self.assertEqual(result["open_folio_unpaid"], 120_000_000)
		self.assertEqual(result["late_ota_and_manual_inflows"], 250_000_000)
		self.assertEqual(result["total_cash_in"], 5_235_000_000)
		self.assertEqual(result["revenue_minus_cash"], gross - 4_985_000_000)
		self.assertNotIn("City Ledger", result["cash_by_mode"])
		self.assertEqual(result["non_cash_by_mode"]["City Ledger"], 4_350_000_000)
		self.assertEqual(result["non_cash_by_mode"]["Voucher"], 53_700_000)
		self.assertEqual(len(result["manual_inflow_lines"]), 2)
		self.assertEqual(result["manual_inflow_lines"][0]["source"], "Manual")

	def test_bandung_fixture_handles_site_specific_mop_labels(self):
		credits = {
			"City Ledger": 4_770_000_000,
			"BCA QRIS": 535_000_000,
			"Cash": 286_000_000,
			"BCA TRANSFER": 221_000_000,
			"BCA EDC": 143_000_000,
			"Voucher": 1_700_000,
		}
		total_credits = sum(credits.values())
		self.assertEqual(total_credits, 5_956_700_000)
		mb = _money_bucket(room_gross=3_200_000_000, credits=total_credits, modes=credits)
		result = decompose_channel_inflows(_aggregate(mb), self.SETTINGS_MAP)
		self.assertEqual(result["city_ledger_billed"], 4_770_000_000)
		self.assertEqual(result["voucher_non_cash"], 1_700_000)
		self.assertEqual(result["non_cash_credits"], 4_771_700_000)
		self.assertEqual(result["refunds"], 0.0)
		self.assertEqual(result["front_desk_cash_collected"], 1_185_000_000)
		self.assertIn("Cash", result["cash_by_mode"])
		self.assertIn("BCA TRANSFER", result["cash_by_mode"])

	def test_mode_matching_is_case_sensitive_to_site_configuration(self):
		# Jakarta configures "CASH"; a Bandung "Cash" label must only be non-cash
		# when Bandung's own settings list "Cash" — never by hardcoded lowercasing.
		mb = _money_bucket(
			credits=1_000_000,
			modes={"Cash": 600_000, "CASH": 400_000},
		)
		jakarta = decompose_channel_inflows(
			_aggregate(mb), {"CASH": "Other Non-Cash"}
		)
		self.assertEqual(jakarta["other_non_cash"], 400_000)
		self.assertEqual(jakarta["city_ledger_billed"], 0)
		self.assertEqual(jakarta["front_desk_cash_collected"], 600_000)
		self.assertIn("Cash", jakarta["cash_by_mode"])

		bandung = decompose_channel_inflows(_aggregate(mb), {"Cash": "Other Non-Cash"})
		self.assertEqual(bandung["other_non_cash"], 600_000)
		self.assertEqual(bandung["front_desk_cash_collected"], 400_000)
		self.assertIn("CASH", bandung["cash_by_mode"])

	def test_unattributed_credits_remain_cash_and_zero_denominator_is_safe(self):
		mb = _money_bucket(credits=900_000, refunds=100_000, modes={"CASH": 800_000})
		result = decompose_channel_inflows(_aggregate(mb), self.SETTINGS_MAP)
		self.assertEqual(result["cash_by_mode"]["Unspecified"], 100_000)
		self.assertEqual(result["front_desk_cash_collected"], 800_000)

		empty = decompose_channel_inflows({}, self.SETTINGS_MAP)
		self.assertEqual(empty["gross_revenue"], 0.0)
		self.assertEqual(empty["front_desk_cash_collected"], 0.0)

	def test_zero_credits_and_negative_cash_after_refund_is_exact(self):
		mb = _money_bucket(credits=500_000, refunds=700_000, modes={"CASH": 500_000})
		result = decompose_channel_inflows(_aggregate(mb), self.SETTINGS_MAP)
		self.assertEqual(result["front_desk_cash_collected"], -200_000)

	def test_merge_money_buckets_sums_dates_and_channels(self):
		d1 = {
			"TA": _money_bucket(
				room_gross=100_000,
				restaurant=20_000,
				credits=110_000,
				refunds=5_000,
				commission=2_000,
				modes={"City Ledger": 60_000, "CASH": 50_000},
			),
			"Booking": _money_bucket(
				room_gross=200_000,
				credits=200_000,
				modes={"BCA QRIS": 200_000},
			),
		}
		d2 = {
			"TA": _money_bucket(
				room_gross=300_000,
				breakfast_gross=40_000,
				credits=340_000,
				modes={"City Ledger": 40_000, "CASH": 300_000},
			)
		}
		merged = _merge_money_buckets({date(2026, 11, 1): d1, date(2026, 11, 2): d2})
		self.assertEqual(set(merged), {"TA", "Booking"})
		self.assertEqual(merged["TA"]["gross_revenue"], 460_000)
		self.assertEqual(merged["TA"]["total_folio_credits"], 450_000)
		self.assertEqual(merged["TA"]["refunds"], 5_000)
		self.assertEqual(merged["TA"]["commission"], 2_000)
		self.assertEqual(merged["TA"]["modes"], {"City Ledger": 100_000, "CASH": 350_000})
		self.assertEqual(merged["Booking"]["gross_revenue"], 200_000)

	def test_non_cash_modes_without_city_ledger_or_voucher_classification(self):
		result = decompose_channel_inflows(
			_aggregate(_money_bucket(credits=100_000, modes={"Comp": 40_000, "CASH": 60_000})),
			{"Comp": "Other Non-Cash"},
		)
		self.assertEqual(result["other_non_cash"], 40_000)
		self.assertEqual(result["city_ledger_billed"], 0.0)
		self.assertEqual(result["voucher_non_cash"], 0.0)
		self.assertEqual(result["front_desk_cash_collected"], 60_000)


# ---------------------------------------------------------------------------
# Task 4: pure bank-anchor reconciliation & percentage helpers
# ---------------------------------------------------------------------------
class TestReconciliationMath(unittest.TestCase):
	def test_percentages_guard_against_zero_denominator(self):
		self.assertEqual(safe_percentage(50, 0), 0.0)
		self.assertEqual(safe_percentage(50, -10), 0.0)
		self.assertEqual(safe_percentage(25, 200), 12.5)
		self.assertEqual(safe_percentage(-25, 200), -12.5)
		self.assertEqual(safe_percentage(1_150_000_000, 3_000_000_000), 38.33)

	def test_iter_year_months_crosses_years(self):
		self.assertEqual(
			list(iter_year_months("2025-11-15", "2026-02-01")),
			[(2025, 11), (2025, 12), (2026, 1), (2026, 2)],
		)
		self.assertEqual(list(iter_year_months("2026-03-01", "2026-03-31")), [(2026, 3)])

	def test_closed_ytd_rollup_reconciles_within_tolerance(self):
		entries = [
			_recon_entry(2026, m, "Closed", 1_000_000_000 if m == 1 else 0, 1_500_000_000)
			for m in range(1, 12)
		]
		recon = compute_bank_reconciliation(
			from_date="2026-01-01",
			to_date="2026-11-30",
			period_entries=entries,
			total_cash_in=5_000_000_000,
			total_outflows=4_500_000_000,
			reconciliation_tolerance=100_000,
		)
		self.assertEqual(recon["opening_balance"], 1_000_000_000)
		self.assertEqual(recon["total_cash_available"], 6_000_000_000)
		self.assertEqual(recon["total_outflows"], 4_500_000_000)
		self.assertEqual(recon["expected_sisa_saldo"], 1_500_000_000)
		self.assertEqual(recon["expected_sisa_saldo_pct"], 25.0)
		self.assertEqual(recon["actual_closing_balance"], 1_500_000_000)
		self.assertEqual(recon["selisih_unrecorded"], 0.0)
		self.assertEqual(recon["reconciliation_status"], "reconciled")
		self.assertFalse(recon["is_provisional"])
		self.assertEqual(len(recon["closed_months"]), 11)
		self.assertEqual(recon["open_or_missing_months"], [])

	def test_tolerance_boundary_reconciles_and_larger_drift_is_variance(self):
		entries = [
			_recon_entry(2026, m, "Closed", 100_000_000, 400_000_000)
			for m in range(1, 4)
		]
		recon = compute_bank_reconciliation(
			"2026-01-01",
			"2026-03-31",
			entries,
			total_cash_in=650_000_000,
			total_outflows=350_000_000,
			reconciliation_tolerance=100_000,
		)
		self.assertEqual(recon["expected_sisa_saldo"], 400_000_000)
		self.assertEqual(recon["selisih_unrecorded"], 0.0)
		self.assertEqual(recon["reconciliation_status"], "reconciled")

		entries_at_tolerance = [
			_recon_entry(2026, 1, "Closed", 100_000_000, 400_100_000)
		]
		recon_tol = compute_bank_reconciliation(
			"2026-01-01",
			"2026-01-31",
			entries_at_tolerance,
			total_cash_in=650_000_000,
			total_outflows=350_000_000,
			reconciliation_tolerance=100_000,
		)
		self.assertEqual(recon_tol["selisih_unrecorded"], 100_000)
		self.assertEqual(recon_tol["reconciliation_status"], "reconciled")

		entries_variance = [
			_recon_entry(2026, 1, "Closed", 100_000_000, 400_100_001)
		]
		recon_var = compute_bank_reconciliation(
			"2026-01-01",
			"2026-01-31",
			entries_variance,
			total_cash_in=650_000_000,
			total_outflows=350_000_000,
			reconciliation_tolerance=100_000,
		)
		self.assertEqual(recon_var["selisih_unrecorded"], 100_001)
		self.assertEqual(recon_var["reconciliation_status"], "variance")

	def test_draft_or_missing_month_marks_provisional(self):
		entries = [
			_recon_entry(2026, 1, "Closed", 100_000_000, 500_000_000),
			_recon_entry(2026, 2, "Draft", 500_000_000, 0),
		]
		recon = compute_bank_reconciliation(
			"2026-01-01",
			"2026-02-28",
			entries,
			total_cash_in=600_000_000,
			total_outflows=200_000_000,
		)
		self.assertTrue(recon["is_provisional"])
		self.assertEqual(recon["reconciliation_status"], "provisional")
		self.assertIsNone(recon["actual_closing_balance"])
		self.assertIsNone(recon["selisih_unrecorded"])
		self.assertEqual(recon["closed_months"], ["2026-01"])
		self.assertEqual(recon["open_or_missing_months"], ["2026-02"])

		missing = compute_bank_reconciliation(
			"2026-01-01",
			"2026-03-31",
			[entries[0], _recon_entry(2026, 3, "Closed", 0, 500_000_000)],
			total_cash_in=600_000_000,
			total_outflows=200_000_000,
		)
		self.assertTrue(missing["is_provisional"])
		self.assertEqual(missing["open_or_missing_months"], ["2026-02"])

	def test_no_entries_and_mid_month_boundary_are_provisional(self):
		no_entries = compute_bank_reconciliation(
			"2026-01-01",
			"2026-03-31",
			[],
			total_cash_in=50_000_000,
			total_outflows=20_000_000,
		)
		self.assertEqual(no_entries["opening_balance"], 0.0)
		self.assertEqual(no_entries["total_cash_available"], 50_000_000)
		self.assertEqual(no_entries["expected_sisa_saldo"], 30_000_000)
		self.assertIsNone(no_entries["actual_closing_balance"])
		self.assertIsNone(no_entries["selisih_unrecorded"])
		self.assertEqual(no_entries["reconciliation_status"], "provisional")
		self.assertTrue(no_entries["is_provisional"])

		entries = [
			_recon_entry(2026, m, "Closed", 100_000_000, 500_000_000)
			for m in range(1, 4)
		]
		partial = compute_bank_reconciliation(
			"2026-01-01",
			"2026-03-15",
			entries,
			total_cash_in=600_000_000,
			total_outflows=200_000_000,
		)
		self.assertTrue(partial["is_provisional"])
		self.assertEqual(partial["reconciliation_status"], "provisional")


# ---------------------------------------------------------------------------
# Task 4: DB-backed outflow aggregation & unmapped guard
# ---------------------------------------------------------------------------
class TestOutflowEngine(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		_cleanup_stale_test_data(COMPANY)
		_delete_test_company(COMPANY)
		cls.company = _ensure_company(COMPANY, COMPANY_ABBR)
		cls.fy = _ensure_fiscal_year("_Test ZCF 2027", "2027-01-01", "2027-12-31")

		cls.acc_a = _ensure_account(cls.company, "ZCFE Expense A")
		cls.group_g = _ensure_account(cls.company, "ZCFE Group G", is_group=1)
		cls.acc_b1 = _ensure_account(
			cls.company, "ZCFE Child B1", parent_account=cls.group_g
		)
		cls.acc_b2 = _ensure_account(
			cls.company, "ZCFE Child B2", parent_account=cls.group_g
		)
		cls.acc_c = _ensure_account(cls.company, "ZCFE Excluded C")
		cls.acc_h = _ensure_account(cls.company, "ZCFE Expense H")
		cls.acc_u = _ensure_account(cls.company, "ZCFE Unmapped U")
		cls.acc_o = _ensure_account(cls.company, "ZCFE Out Of Range O")
		cls.acc_d = _ensure_account(cls.company, "ZCFE Disabled D", disabled=1)
		cls.acc_asset = _ensure_account(
			cls.company, "ZCFE Bank Asset", root_type="Asset"
		)

		cls.bucket_salary = _ensure_bucket(
			cls.company,
			"ZCFE Salary Bucket",
			source_type="GL",
			accounts=[cls.acc_a],
			excluded=[cls.acc_c],
			display_order=10,
			color_hex="#112233",
		)
		cls.bucket_group = _ensure_bucket(
			cls.company,
			"ZCFE Group Minus B2",
			source_type="GL",
			accounts=[cls.group_g],
			excluded=[cls.acc_b2],
			display_order=20,
			color_hex="#445566",
		)
		cls.bucket_hybrid = _ensure_bucket(
			cls.company,
			"ZCFE Hybrid Bucket",
			source_type="Hybrid",
			accounts=[cls.acc_h],
			display_order=30,
			color_hex="#778899",
		)
		cls.bucket_manual = _ensure_bucket(
			cls.company,
			"ZCFE Manual Bucket",
			source_type="Manual",
			display_order=40,
			color_hex="#AABBCC",
		)
		cls.bucket_inactive = _ensure_bucket(
			cls.company,
			"ZCFE Inactive Bucket",
			source_type="Manual",
			display_order=90,
			color_hex="#ABCDEF",
			is_active=0,
		)

		cls.gle_names = []
		for args in (
			(cls.acc_a, "2027-10-05", 100_000_000, 0, 0, "No"),
			(cls.acc_a, "2027-10-20", 0, 10_000_000, 0, "No"),
			(cls.acc_a, "2027-10-21", 999_000_000, 0, 1, "No"),
			(cls.acc_a, "2027-10-01", 888_000_000, 0, 0, "Yes"),
			(cls.acc_c, "2027-10-06", 20_000_000, 0, 0, "No"),
			(cls.acc_b1, "2027-10-07", 40_000_000, 0, 0, "No"),
			(cls.acc_b2, "2027-10-08", 30_000_000, 0, 0, "No"),
			(cls.acc_h, "2027-10-09", 25_000_000, 0, 0, "No"),
			(cls.acc_u, "2027-10-10", 15_000_000, 0, 0, "No"),
			(cls.acc_d, "2027-10-11", 20_000_000, 0, 0, "No"),
			(cls.acc_asset, "2027-10-12", 40_000_000, 0, 0, "No"),
			(cls.acc_o, "2027-09-15", 77_000_000, 0, 0, "No"),
		):
			cls.gle_names.append(
				_insert_gle(
					cls.company,
					account=args[0],
					posting_date=args[1],
					debit=args[2],
					credit=args[3],
					is_cancelled=args[4],
					is_opening=args[5],
				)
			)

		cls.period_entry = _period_entry(
			cls.company,
			cls.fy,
			10,
			status="Closed",
			opening_bank_cash=1_000_000_000,
			actual_closing_bank_cash=0,
			manual_lines=[
				{
					"direction": "Outflow",
					"bucket": cls.bucket_hybrid.name,
					"category_label": "Hybrid Manual",
					"amount": 12_000_000,
				},
				{
					"direction": "Outflow",
					"bucket": cls.bucket_manual.name,
					"category_label": "Cicilan",
					"amount": 30_000_000,
				},
				{
					"direction": "Outflow",
					"bucket": cls.bucket_inactive.name,
					"category_label": "Old Inactive Bucket",
					"amount": 7_000_000,
				},
				{
					"direction": "Inflow",
					"bucket": None,
					"category_label": "Late OTA",
					"amount": 5_000_000,
				},
			],
		)
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		if frappe.db.exists("Inn Cashflow Period Entry", cls.period_entry.name):
			frappe.delete_doc(
				"Inn Cashflow Period Entry",
				cls.period_entry.name,
				force=1,
				ignore_permissions=True,
			)
		_delete_gles(cls.gle_names)
		_cleanup_stale_test_data(cls.company, fiscal_year=cls.fy)
		_delete_test_company(cls.company)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")

	def test_outflow_buckets_merge_gl_and_manual_with_attribution(self):
		result = calculate_outflows("2027-10-01", "2027-10-31", self.company)
		buckets = {b["bucket_name"]: b for b in result["buckets"]}
		self.assertEqual(
			[b["bucket_name"] for b in result["buckets"]],
			[
				"ZCFE Salary Bucket",
				"ZCFE Group Minus B2",
				"ZCFE Hybrid Bucket",
				"ZCFE Manual Bucket",
				"ZCFE Inactive Bucket",
			],
		)

		salary = buckets["ZCFE Salary Bucket"]
		self.assertEqual(salary["gl_amount"], 90_000_000)
		self.assertEqual(salary["manual_amount"], 0.0)
		self.assertEqual(salary["total_amount"], 90_000_000)
		self.assertEqual(salary["color_hex"], "#112233")
		self.assertEqual(
			salary["gl_accounts"],
			[
				{
					"account": self.acc_a,
					"account_name": "ZCFE Expense A",
					"amount": 90_000_000,
					"source": "GL",
				}
			],
		)
		self.assertEqual(salary["manual_lines"], [])

		group_bucket = buckets["ZCFE Group Minus B2"]
		self.assertEqual(group_bucket["gl_amount"], 40_000_000)
		self.assertEqual(
			[b["account"] for b in group_bucket["gl_accounts"]], [self.acc_b1]
		)

		hybrid = buckets["ZCFE Hybrid Bucket"]
		self.assertEqual(hybrid["gl_amount"], 25_000_000)
		self.assertEqual(hybrid["manual_amount"], 12_000_000)
		self.assertEqual(hybrid["total_amount"], 37_000_000)
		self.assertEqual(hybrid["gl_accounts"][0]["source"], "GL")
		self.assertEqual(len(hybrid["manual_lines"]), 1)
		self.assertEqual(hybrid["manual_lines"][0]["source"], "Manual")
		self.assertEqual(hybrid["manual_lines"][0]["category_label"], "Hybrid Manual")
		self.assertEqual(hybrid["manual_lines"][0]["period_entry"], self.period_entry.name)

		manual = buckets["ZCFE Manual Bucket"]
		self.assertEqual(manual["gl_amount"], 0.0)
		self.assertEqual(manual["manual_amount"], 30_000_000)
		self.assertEqual(manual["total_amount"], 30_000_000)

		inactive = buckets["ZCFE Inactive Bucket"]
		self.assertEqual(inactive["is_active"], 0)
		self.assertEqual(inactive["manual_amount"], 7_000_000)
		self.assertEqual(inactive["total_amount"], 7_000_000)
		self.assertEqual(inactive["color_hex"], "#ABCDEF")

		self.assertEqual(result["total_outflows"], 204_000_000)
		self.assertEqual(
			result["unmapped_gl_expenses"],
			[
				{
					"account": self.acc_d,
					"account_name": "ZCFE Disabled D",
					"amount": 20_000_000,
				},
				{
					"account": self.acc_u,
					"account_name": "ZCFE Unmapped U",
					"amount": 15_000_000,
				},
			],
		)
		self.assertEqual(result["unmapped_gl_total"], 35_000_000)

	def test_outflows_outside_range_are_zero_but_buckets_remain_listed(self):
		result = calculate_outflows("2027-11-01", "2027-11-30", self.company)
		self.assertEqual(result["total_outflows"], 0.0)
		self.assertEqual(result["unmapped_gl_total"], 0.0)
		# Inactive buckets are preserved only when they still have manual lines
		# in range; otherwise only the four active buckets are listed.
		self.assertEqual(len(result["buckets"]), 4)
		self.assertNotIn(
			"ZCFE Inactive Bucket", [b["bucket_name"] for b in result["buckets"]]
		)
		for bucket in result["buckets"]:
			self.assertEqual(bucket["gl_amount"], 0.0)
			self.assertEqual(bucket["manual_amount"], 0.0)

	def test_inflow_manual_lines_are_not_counted_as_outflows(self):
		result = calculate_outflows("2027-10-01", "2027-10-31", self.company)
		all_manual = [
			line
			for bucket in result["buckets"]
			for line in bucket["manual_lines"]
		]
		self.assertEqual(len(all_manual), 3)
		self.assertNotIn("Late OTA", [line["category_label"] for line in all_manual])
		self.assertEqual(sum(line["amount"] for line in all_manual), 49_000_000)

	def test_period_closing_voucher_entries_are_excluded_from_outflows_and_unmapped(self):
		extra_gles = []
		try:
			extra_gles.append(
				_insert_gle(
					self.company,
					self.acc_a,
					"2027-11-10",
					debit=100_000_000,
				)
			)
			extra_gles.append(
				_insert_gle(
					self.company,
					self.acc_a,
					"2027-11-30",
					credit=100_000_000,
					voucher_type="Period Closing Voucher",
				)
			)
			extra_gles.append(
				_insert_gle(
					self.company,
					self.acc_u,
					"2027-11-11",
					debit=50_000_000,
				)
			)
			extra_gles.append(
				_insert_gle(
					self.company,
					self.acc_u,
					"2027-11-30",
					credit=50_000_000,
					voucher_type="Period Closing Voucher",
				)
			)
			extra_gles.append(
				_insert_gle(
					self.company,
					self.acc_d,
					"2027-11-12",
					debit=20_000_000,
				)
			)
			extra_gles.append(
				_insert_gle(
					self.company,
					self.acc_d,
					"2027-11-30",
					credit=20_000_000,
					voucher_type="Period Closing Voucher",
				)
			)
			result = calculate_outflows("2027-11-01", "2027-11-30", self.company)
			buckets = {b["bucket_name"]: b for b in result["buckets"]}
			self.assertEqual(buckets["ZCFE Salary Bucket"]["gl_amount"], 100_000_000)
			self.assertEqual(
				[x["account"] for x in buckets["ZCFE Salary Bucket"]["gl_accounts"]],
				[self.acc_a],
			)
			self.assertEqual(
				result["unmapped_gl_expenses"],
				[
					{
						"account": self.acc_u,
						"account_name": "ZCFE Unmapped U",
						"amount": 50_000_000,
					},
					{
						"account": self.acc_d,
						"account_name": "ZCFE Disabled D",
						"amount": 20_000_000,
					},
				],
			)
			self.assertEqual(result["unmapped_gl_total"], 70_000_000)
		finally:
			_delete_gles(extra_gles)

	def test_closing_exclusion_sql_adds_is_closing_only_when_column_exists(self):
		without_flag = gl_closing_exclusion_sql("gle", has_is_closing=False)
		with_flag = gl_closing_exclusion_sql("gle", has_is_closing=True)
		self.assertIn("voucher_type", without_flag)
		self.assertNotIn("is_closing", without_flag)
		self.assertIn("is_closing", with_flag)

	def test_custom_mid_month_range_is_rejected_for_outflows(self):
		with self.assertRaises(frappe.ValidationError):
			calculate_outflows("2027-10-15", "2027-10-20", self.company)

	def test_missing_closing_balance_is_provisional_with_banner_reason(self):
		# Fixture October is Closed with actual_closing_bank_cash = 0 (missing
		# representation in Frappe Currency columns).
		summary = build_cashflow_summary("2027-10-01", "2027-10-31", self.company)
		recon = summary["reconciliation"]
		self.assertTrue(summary["period"]["is_provisional"])
		self.assertTrue(recon["is_provisional"])
		self.assertFalse(recon["has_closing_anchor"])
		self.assertIsNone(recon["actual_closing_balance"])
		self.assertIsNone(recon["selisih_unrecorded"])
		self.assertEqual(recon["reconciliation_status"], "provisional")
		self.assertEqual(recon["opening_balance"], 1_000_000_000)
		self.assertIn(
			"Closing bank & cash balance is missing",
			summary["period"]["banner_reason"],
		)
		self.assertEqual(
			summary["period"]["provisional_reasons"],
			recon["provisional_reasons"],
		)

	def test_missing_opening_balance_is_provisional_and_not_zero(self):
		nov = _period_entry(
			self.company,
			self.fy,
			11,
			status="Closed",
			opening_bank_cash=None,
			actual_closing_bank_cash=100_000_000,
		)
		try:
			summary = build_cashflow_summary("2027-11-01", "2027-11-30", self.company)
			recon = summary["reconciliation"]
			self.assertTrue(summary["period"]["is_provisional"])
			self.assertTrue(recon["is_provisional"])
			self.assertFalse(recon["has_opening_anchor"])
			self.assertIsNone(recon["opening_balance"])
			self.assertIsNone(recon["total_cash_available"])
			self.assertIsNone(recon["expected_sisa_saldo"])
			self.assertIsNone(recon["expected_sisa_saldo_pct"])
			self.assertIsNone(recon["selisih_unrecorded"])
			self.assertEqual(recon["reconciliation_status"], "provisional")
			self.assertIn(
				"Opening bank & cash balance is missing",
				summary["period"]["banner_reason"],
			)
		finally:
			if frappe.db.exists("Inn Cashflow Period Entry", nov.name):
				frappe.delete_doc(
					"Inn Cashflow Period Entry",
					nov.name,
					force=1,
					ignore_permissions=True,
				)

	def test_custom_range_and_one_sided_range_validation(self):
		with self.assertRaises(frappe.ValidationError):
			build_cashflow_summary("2027-10-15", "2027-10-20", self.company)
		with self.assertRaises(frappe.ValidationError):
			build_cashflow_summary(from_date="2027-10-01", company=self.company)
		with self.assertRaises(frappe.ValidationError):
			build_cashflow_summary(to_date="2027-10-31", company=self.company)


# ---------------------------------------------------------------------------
# Task 3: DB-backed inflow integration, manual lines & open-folio unpaid
# ---------------------------------------------------------------------------
class TestInflowEngine(unittest.TestCase):
	CHANNEL = "_Test ZCF Channel"
	MODE_CASH = "_Test ZCF CASH"
	MODE_CITY_LEDGER = "_Test ZCF City Ledger"
	MODE_VOUCHER = "_Test ZCF Voucher"
	MODE_QRIS = "_Test ZCF BCA QRIS"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		_cleanup_stale_test_data(COMPANY, channel=cls.CHANNEL)
		_delete_test_company(COMPANY)
		cls.company = _ensure_company(COMPANY, COMPANY_ABBR)
		cls.fy = _ensure_fiscal_year("_Test ZCF 2028", "2028-01-01", "2028-12-31")
		for mode in (
			cls.MODE_CASH,
			cls.MODE_CITY_LEDGER,
			cls.MODE_VOUCHER,
			cls.MODE_QRIS,
		):
			_ensure_mode_of_payment(mode)

		cls.settings_snapshot = _snapshot_settings()
		settings = frappe.get_single("Inn Cashflow Settings")
		settings.default_company = cls.company
		settings.pb1_reference_account = None
		settings.service_charge_reference_account = None
		settings.non_cash_modes = []
		settings.append(
			"non_cash_modes",
			{"mode_of_payment": cls.MODE_CITY_LEDGER, "classification": "City Ledger"},
		)
		settings.append(
			"non_cash_modes",
			{"mode_of_payment": cls.MODE_VOUCHER, "classification": "Voucher"},
		)
		settings.save(ignore_permissions=True)

		cls.bucket = _ensure_bucket(
			cls.company,
			"ZCFE Inflow Test Bucket",
			source_type="Manual",
			display_order=50,
		)

		cls.folio1 = _make_folio(cls.CHANNEL)
		_add_folio_transaction(
			cls.folio1, "Room Charge", "Debit", 1_000_000, "2028-03-10"
		)
		_add_folio_transaction(
			cls.folio1, "Restaurant Food", "Debit", 200_000, "2028-03-10"
		)
		_add_folio_transaction(cls.folio1, "Refund", "Debit", 50_000, "2028-03-10")
		_add_folio_transaction(
			cls.folio1,
			"Payment",
			"Credit",
			600_000,
			"2028-03-10",
			mode_of_payment=cls.MODE_CITY_LEDGER,
		)
		_add_folio_transaction(
			cls.folio1,
			"Payment",
			"Credit",
			100_000,
			"2028-03-10",
			mode_of_payment=cls.MODE_VOUCHER,
		)
		_add_folio_transaction(
			cls.folio1,
			"Payment",
			"Credit",
			550_000,
			"2028-03-10",
			mode_of_payment=cls.MODE_CASH,
		)

		cls.folio2 = _make_folio(cls.CHANNEL)
		_add_folio_transaction(
			cls.folio2, "Room Charge", "Debit", 300_000, "2028-03-12"
		)

		cls.period_entry = _period_entry(
			cls.company,
			cls.fy,
			3,
			status="Closed",
			opening_bank_cash=10_000_000,
			actual_closing_bank_cash=10_075_000,
			manual_lines=[
				{
					"direction": "Inflow",
					"category_label": "Late OTA Bank Settlement",
					"amount": 75_000,
					"notes": "BCA wire",
				},
				{
					"direction": "Outflow",
					"bucket": cls.bucket.name,
					"category_label": "Cicilan",
					"amount": 30_000,
				},
			],
		)
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for folio in (cls.folio1, cls.folio2):
			if frappe.db.exists("Inn Folio", folio.name):
				frappe.delete_doc("Inn Folio", folio.name, force=1, ignore_permissions=True)
		if frappe.db.exists("Inn Cashflow Period Entry", cls.period_entry.name):
			frappe.delete_doc(
				"Inn Cashflow Period Entry",
				cls.period_entry.name,
				force=1,
				ignore_permissions=True,
			)
		_restore_settings(cls.settings_snapshot)
		for mode in (
			cls.MODE_CASH,
			cls.MODE_CITY_LEDGER,
			cls.MODE_VOUCHER,
			cls.MODE_QRIS,
		):
			if frappe.db.exists("Mode of Payment", mode):
				frappe.delete_doc(
					"Mode of Payment", mode, force=1, ignore_permissions=True
				)
		_cleanup_stale_test_data(cls.company, fiscal_year=cls.fy, channel=cls.CHANNEL)
		_delete_test_company(cls.company)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")

	def test_calculate_inflows_two_truths_and_manual_inflows(self):
		result = calculate_inflows("2028-03-01", "2028-03-31", self.company)
		self.assertEqual(result["gross_revenue"], 1_500_000)
		self.assertEqual(result["total_folio_credits"], 1_250_000)
		self.assertEqual(result["city_ledger_billed"], 600_000)
		self.assertEqual(result["voucher_non_cash"], 100_000)
		self.assertEqual(result["other_non_cash"], 0.0)
		self.assertEqual(result["non_cash_credits"], 700_000)
		self.assertEqual(result["refunds"], 50_000)
		self.assertEqual(result["front_desk_cash_collected"], 500_000)
		self.assertEqual(result["open_folio_unpaid"], 300_000)
		self.assertEqual(result["late_ota_and_manual_inflows"], 75_000)
		self.assertEqual(result["total_cash_in"], 575_000)
		self.assertEqual(len(result["manual_inflow_lines"]), 1)
		self.assertEqual(
			result["manual_inflow_lines"][0]["category_label"],
			"Late OTA Bank Settlement",
		)
		self.assertEqual(result["unmapped_transaction_types"], [])

	def test_get_manual_inflow_lines_is_company_and_date_scoped(self):
		lines = get_manual_inflow_lines("2028-03-01", "2028-03-31", self.company)
		self.assertEqual(len(lines), 1)
		self.assertEqual(lines[0]["amount"], 75_000)

		other_company = get_manual_inflow_lines(
			"2028-03-01", "2028-03-31", "_Test Cashflow Hotel 2"
		)
		self.assertEqual(other_company, [])

		outside = get_manual_inflow_lines("2028-04-01", "2028-04-30", self.company)
		self.assertEqual(outside, [])

	def test_mid_month_inflow_ranges_are_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			calculate_inflows("2028-03-10", "2028-03-20", self.company)
		with self.assertRaises(frappe.ValidationError):
			get_unpaid_and_city_ledger_by_channel("2028-03-10", "2028-03-20", company=self.company)

	def test_folio_queries_scope_by_company_via_transaction_accounts(self):
		other_company = "_Test ZCF Scope Other"
		other_abbr = "ZCFO"
		scope_channel = "_Test ZCF Scope Channel"
		_cleanup_stale_test_data(other_company, channel=scope_channel)
		_delete_test_company(other_company)
		folio = None
		try:
			other_company = _ensure_company(other_company, other_abbr)
			other_account = _ensure_account(
				other_company, "ZCFO Room Revenue", root_type="Income"
			)
			folio = _make_folio(scope_channel)
			_add_folio_transaction(
				folio,
				"Room Charge",
				"Debit",
				500_000,
				"2028-04-05",
				debit_account=other_account,
			)
			frappe.db.commit()

			own = calculate_inflows("2028-04-01", "2028-04-30", self.company)
			self.assertEqual(own["gross_revenue"], 0.0)
			# The existing accountless March fixture (300k) remains visible,
			# but the other company's 500k April charge is excluded.
			self.assertEqual(own["open_folio_unpaid"], 300_000)
			other = calculate_inflows("2028-04-01", "2028-04-30", other_company)
			self.assertEqual(other["gross_revenue"], 500_000.0)
			self.assertEqual(other["open_folio_unpaid"], 800_000)
		finally:
			if folio and frappe.db.exists("Inn Folio", folio.name):
				frappe.delete_doc(
					"Inn Folio", folio.name, force=1, ignore_permissions=True
				)
			_cleanup_stale_test_data(other_company, channel=scope_channel)
			_delete_test_company(other_company)

	def test_channel_breakdown_for_gross_revenue_and_city_ledger_unpaid(self):
		rows = get_unpaid_and_city_ledger_by_channel(
			"2028-03-01", "2028-03-31", company=self.company
		)
		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertEqual(row["channel"], self.CHANNEL)
		self.assertEqual(row["gross_revenue"], 1_500_000)
		self.assertEqual(row["total_folio_credits"], 1_250_000)
		self.assertEqual(row["front_desk_cash_collected"], 500_000)
		self.assertEqual(row["city_ledger_billed"], 600_000)
		self.assertEqual(row["voucher_non_cash"], 100_000)
		self.assertEqual(row["refunds"], 50_000)
		self.assertEqual(row["open_folio_unpaid"], 300_000)
		self.assertEqual(row["cash_by_mode"][self.MODE_CASH], 550_000)
		self.assertEqual(row["non_cash_by_mode"][self.MODE_CITY_LEDGER], 600_000)


# ---------------------------------------------------------------------------
# Default range / company resolution
# ---------------------------------------------------------------------------
class TestDefaultRangeResolution(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		_cleanup_stale_test_data(COMPANY)
		_cleanup_stale_test_data(NO_ENTRY_COMPANY)
		_delete_test_company(COMPANY)
		_delete_test_company(NO_ENTRY_COMPANY)
		cls.company = _ensure_company(COMPANY, COMPANY_ABBR)
		cls.empty_company = _ensure_company(NO_ENTRY_COMPANY, NO_ENTRY_ABBR)
		cls.fy = _ensure_fiscal_year("_Test ZCF 2029", "2029-01-01", "2029-12-31")
		cls.entries = [
			_period_entry(
				cls.company,
				cls.fy,
				1,
				status="Closed",
				opening_bank_cash=100_000_000,
				actual_closing_bank_cash=200_000_000,
			),
			_period_entry(cls.company, cls.fy, 2, status="Closed", actual_closing_bank_cash=300_000_000),
			_period_entry(cls.company, cls.fy, 3, status="Draft"),
		]
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		for entry in cls.entries:
			if frappe.db.exists("Inn Cashflow Period Entry", entry.name):
				frappe.delete_doc(
					"Inn Cashflow Period Entry",
					entry.name,
					force=1,
					ignore_permissions=True,
				)
		_cleanup_stale_test_data(cls.company, fiscal_year=cls.fy)
		_delete_test_company(cls.company)
		_delete_test_company(cls.empty_company)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		self._settings_snapshot = _snapshot_settings()

	def tearDown(self):
		frappe.set_user("Administrator")
		_restore_settings(self._settings_snapshot)
		frappe.db.commit()

	def test_default_range_uses_latest_closed_ytd_entry(self):
		from_date, to_date, preset = resolve_default_date_range(self.company)
		self.assertEqual(from_date, date(2029, 1, 1))
		self.assertEqual(to_date, date(2029, 2, 28))
		self.assertEqual(preset, "closed_ytd")

	def test_default_range_falls_back_to_current_ytd_provisional(self):
		from_date, to_date, preset = resolve_default_date_range(self.empty_company)
		self.assertEqual(preset, "current_ytd_provisional")
		self.assertEqual(to_date, getdate(today()))
		self.assertLessEqual(from_date, to_date)
		self.assertEqual(from_date.month, 1)
		self.assertEqual(from_date.day, 1)

	def test_resolve_company_explicit_default_and_invalid(self):
		self.assertEqual(resolve_company(self.company), self.company)
		with self.assertRaises(frappe.ValidationError):
			resolve_company("_No Such Cashflow Company")

		settings = frappe.get_single("Inn Cashflow Settings")
		settings.default_company = self.company
		settings.pb1_reference_account = None
		settings.service_charge_reference_account = None
		settings.save(ignore_permissions=True)
		self.assertEqual(resolve_company(), self.company)

		settings.reload()
		settings.default_company = None
		settings.save(ignore_permissions=True)
		resolved = resolve_company()
		self.assertTrue(frappe.db.exists("Company", resolved))
