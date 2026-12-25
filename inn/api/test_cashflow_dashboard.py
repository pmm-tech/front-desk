# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Tests for the role-gated Executive Cashflow JSON API (Task 5)."""

from io import BytesIO
import unittest

import frappe
from pypdf import PdfReader

from inn.api.cashflow_dashboard import export_pdf, get_drilldown, get_summary
from inn.inn_hotels.cashflow.test_engine import (
	_add_folio_transaction,
	_cleanup_stale_test_data,
	_delete_test_company,
	_ensure_bucket,
	_ensure_fiscal_year,
	_ensure_mode_of_payment,
	_make_folio,
	_period_entry,
)
from inn.inn_hotels.cashflow.svg_renderer import build_donut_model, build_export_view
from inn.inn_hotels.doctype.inn_cashflow_bucket.test_inn_cashflow_bucket import (
	_ensure_company,
	_ensure_test_user,
	_restore_settings,
	_snapshot_settings,
)

API_COMPANY = "_Test ZCF API Hotel"
API_ABBR = "ZCFA"
EMPTY_COMPANY = "_Test ZCF API Empty Hotel"
EMPTY_ABBR = "ZCFM"
CHANNEL = "_Test ZCF API Channel"
CHANNEL_CASH = "_Test ZCF API Cash Only"
MODE_CASH = "_Test ZCF API CASH"
MODE_CITY_LEDGER = "_Test ZCF API City Ledger"
MODE_VOUCHER = "_Test ZCF API Voucher"


class TestCashflowDashboardApi(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		for channel in (CHANNEL, CHANNEL_CASH):
			_cleanup_stale_test_data(API_COMPANY, channel=channel)
		_cleanup_stale_test_data(EMPTY_COMPANY)
		_delete_test_company(API_COMPANY)
		_delete_test_company(EMPTY_COMPANY)
		cls.company = _ensure_company(API_COMPANY, API_ABBR)
		cls.empty_company = _ensure_company(EMPTY_COMPANY, EMPTY_ABBR)
		cls.fy = _ensure_fiscal_year("_Test ZCF 2029", "2029-01-01", "2029-12-31")

		cls.base_settings_snapshot = _snapshot_settings()
		for mode in (MODE_CASH, MODE_CITY_LEDGER, MODE_VOUCHER):
			_ensure_mode_of_payment(mode)

		cls.bucket = _ensure_bucket(
			cls.company,
			"ZCFE API Cicilan",
			source_type="Manual",
			display_order=10,
			color_hex="#8B5CF6",
		)

		cls.jan = _period_entry(
			cls.company,
			cls.fy,
			1,
			status="Closed",
			opening_bank_cash=100_000_000,
			actual_closing_bank_cash=500_000_000,
			manual_lines=[
				{
					"direction": "Inflow",
					"category_label": "Late OTA Bank Settlement",
					"amount": 600_000_000,
				},
				{
					"direction": "Outflow",
					"bucket": cls.bucket.name,
					"category_label": "Cicilan",
					"amount": 200_000_000,
				},
			],
		)
		cls.feb = _period_entry(
			cls.company,
			cls.fy,
			2,
			status="Closed",
			actual_closing_bank_cash=400_000_000,
			manual_lines=[
				{
					"direction": "Outflow",
					"bucket": cls.bucket.name,
					"category_label": "Cicilan",
					"amount": 100_000_000,
				},
			],
		)
		cls.mar = _period_entry(
			cls.company,
			cls.fy,
			3,
			status="Closed",
			actual_closing_bank_cash=400_000_000,
			manual_lines=[
				{
					"direction": "Inflow",
					"category_label": "Late OTA Bank Settlement",
					"amount": 50_000_000,
				},
				{
					"direction": "Outflow",
					"bucket": cls.bucket.name,
					"category_label": "Cicilan",
					"amount": 50_000_000,
				},
			],
		)
		cls.apr = _period_entry(cls.company, cls.fy, 4, status="Draft")

		cls.folio_a = _make_folio(CHANNEL)
		_add_folio_transaction(
			cls.folio_a, "Room Charge", "Debit", 1_000_000, "2029-05-10"
		)
		_add_folio_transaction(cls.folio_a, "Refund", "Debit", 50_000, "2029-05-10")
		_add_folio_transaction(
			cls.folio_a,
			"Payment",
			"Credit",
			600_000,
			"2029-05-10",
			mode_of_payment=MODE_CITY_LEDGER,
		)
		_add_folio_transaction(
			cls.folio_a,
			"Payment",
			"Credit",
			100_000,
			"2029-05-10",
			mode_of_payment=MODE_VOUCHER,
		)
		_add_folio_transaction(
			cls.folio_a,
			"Payment",
			"Credit",
			300_000,
			"2029-05-10",
			mode_of_payment=MODE_CASH,
		)
		cls.folio_b = _make_folio(CHANNEL)
		_add_folio_transaction(
			cls.folio_b, "Room Charge", "Debit", 250_000, "2029-05-11"
		)
		cls.folio_c = _make_folio(CHANNEL_CASH)
		_add_folio_transaction(
			cls.folio_c, "Room Charge", "Debit", 100_000, "2029-05-12"
		)
		_add_folio_transaction(
			cls.folio_c,
			"Payment",
			"Credit",
			100_000,
			"2029-05-12",
			mode_of_payment=MODE_CASH,
		)

		cls.am_user = _ensure_test_user("cf_p2_am@example.com", "Accounts Manager")
		cls.hm_user = _ensure_test_user("cf_p2_hm@example.com", "Hotel Manager")
		cls.res_user = _ensure_test_user(
			"cf_p2_res@example.com", "Hotel Reservation User"
		)
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		_restore_settings(cls.base_settings_snapshot)
		for folio in (cls.folio_a, cls.folio_b, cls.folio_c):
			if frappe.db.exists("Inn Folio", folio.name):
				frappe.delete_doc("Inn Folio", folio.name, force=1, ignore_permissions=True)
		for entry in (cls.jan, cls.feb, cls.mar, cls.apr):
			if frappe.db.exists("Inn Cashflow Period Entry", entry.name):
				frappe.delete_doc(
					"Inn Cashflow Period Entry",
					entry.name,
					force=1,
					ignore_permissions=True,
				)
		if frappe.db.exists("Inn Cashflow Bucket", cls.bucket.name):
			frappe.delete_doc(
				"Inn Cashflow Bucket", cls.bucket.name, force=1, ignore_permissions=True
			)
		for mode in (MODE_CASH, MODE_CITY_LEDGER, MODE_VOUCHER):
			if frappe.db.exists("Mode of Payment", mode):
				frappe.delete_doc(
					"Mode of Payment", mode, force=1, ignore_permissions=True
				)
		for channel in (CHANNEL, CHANNEL_CASH):
			_cleanup_stale_test_data(cls.company, fiscal_year=cls.fy, channel=channel)
		_delete_test_company(cls.company)
		_delete_test_company(cls.empty_company)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		self._settings_snapshot = _snapshot_settings()
		settings = frappe.get_single("Inn Cashflow Settings")
		settings.default_company = self.company
		settings.pb1_reference_account = None
		settings.service_charge_reference_account = None
		settings.reconciliation_tolerance = 100_000
		settings.non_cash_modes = []
		settings.append(
			"non_cash_modes",
			{"mode_of_payment": MODE_CITY_LEDGER, "classification": "City Ledger"},
		)
		settings.append(
			"non_cash_modes",
			{"mode_of_payment": MODE_VOUCHER, "classification": "Voucher"},
		)
		settings.save(ignore_permissions=True)
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		_restore_settings(self._settings_snapshot)
		frappe.db.commit()

	def _run_export_pdf(self, **kwargs):
		saved_response = getattr(frappe.local, "response", None)
		frappe.local.response = frappe._dict()
		try:
			export_pdf(**kwargs)
			response = frappe.local.response
			return response.type, response.filename, response.filecontent
		finally:
			frappe.local.response = saved_response

	def test_default_closed_ytd_summary_arithmetic_and_schema(self):
		payload = get_summary()
		self.assertEqual(payload["schema_version"], "1.0")
		self.assertEqual(payload["company"], self.company)
		self.assertEqual(payload["currency"], "IDR")
		self.assertTrue(payload["hotel_title"])
		self.assertTrue(payload["hotel_subtitle"])
		self.assertEqual(
			payload["period"],
			{
				"from_date": "2029-01-01",
				"to_date": "2029-03-31",
				"preset": "closed_ytd",
				"is_provisional": False,
				"closed_months": ["2029-01", "2029-02", "2029-03"],
				"open_or_missing_months": [],
				"provisional_reasons": [],
				"banner_reason": "",
			},
		)
		inflows = payload["inflows"]
		for key in (
			"gross_revenue",
			"total_folio_credits",
			"city_ledger_billed",
			"voucher_non_cash",
			"refunds",
			"front_desk_cash_collected",
			"open_folio_unpaid",
			"late_ota_and_manual_inflows",
			"total_cash_in",
		):
			self.assertIn(key, inflows)
		self.assertEqual(inflows["late_ota_and_manual_inflows"], 650_000_000)
		self.assertEqual(inflows["total_cash_in"], 650_000_000)

		recon = payload["reconciliation"]
		self.assertEqual(recon["opening_balance"], 100_000_000)
		self.assertEqual(recon["total_cash_available"], 750_000_000)
		self.assertEqual(recon["total_outflows"], 350_000_000)
		self.assertEqual(recon["expected_sisa_saldo"], 400_000_000)
		self.assertEqual(recon["expected_sisa_saldo_pct"], 53.33)
		self.assertEqual(recon["actual_closing_balance"], 400_000_000)
		self.assertEqual(recon["selisih_unrecorded"], 0.0)
		self.assertEqual(recon["reconciliation_tolerance"], 100_000)
		self.assertEqual(recon["reconciliation_status"], "reconciled")
		self.assertFalse(recon["is_provisional"])
		self.assertTrue(recon["has_opening_anchor"])
		self.assertTrue(recon["has_closing_anchor"])

		self.assertEqual(len(payload["outflows"]["buckets"]), 1)
		bucket = payload["outflows"]["buckets"][0]
		self.assertEqual(bucket["bucket_name"], self.bucket.name)
		self.assertEqual(bucket["total_amount"], 350_000_000)
		self.assertEqual(bucket["pct_of_available"], 46.67)
		self.assertEqual(bucket["color_hex"], "#8B5CF6")
		self.assertEqual(payload["outflows"]["total_outflows"], 350_000_000)
		self.assertEqual(
			payload["accrued_references"],
			{"pb1_accrued": 0.0, "service_charge_accrued": 0.0},
		)

	def test_single_month_summary_ties_out(self):
		payload = get_summary(
			from_date="2029-02-01", to_date="2029-02-28", company=self.company
		)
		self.assertEqual(payload["period"]["preset"], "custom")
		self.assertEqual(payload["period"]["from_date"], "2029-02-01")
		recon = payload["reconciliation"]
		self.assertEqual(recon["opening_balance"], 500_000_000)
		self.assertEqual(recon["total_cash_available"], 500_000_000)
		self.assertEqual(recon["total_outflows"], 100_000_000)
		self.assertEqual(recon["expected_sisa_saldo"], 400_000_000)
		self.assertEqual(recon["expected_sisa_saldo_pct"], 80.0)
		self.assertEqual(recon["actual_closing_balance"], 400_000_000)
		self.assertEqual(recon["selisih_unrecorded"], 0.0)
		self.assertEqual(recon["reconciliation_status"], "reconciled")
		self.assertEqual(
			payload["outflows"]["buckets"][0]["pct_of_available"], 20.0
		)

	def test_default_range_falls_back_to_provisional_without_closed_months(self):
		payload = get_summary(company=self.empty_company)
		self.assertEqual(payload["company"], self.empty_company)
		self.assertEqual(payload["period"]["preset"], "current_ytd_provisional")
		self.assertTrue(payload["period"]["is_provisional"])
		self.assertEqual(payload["period"]["closed_months"], [])
		self.assertTrue(payload["period"]["open_or_missing_months"])
		self.assertEqual(
			payload["reconciliation"]["reconciliation_status"], "provisional"
		)
		self.assertIsNone(payload["reconciliation"]["actual_closing_balance"])
		self.assertIsNone(payload["reconciliation"]["selisih_unrecorded"])

	def test_draft_period_makes_summary_provisional(self):
		payload = get_summary(
			from_date="2029-01-01", to_date="2029-04-30", company=self.company
		)
		self.assertTrue(payload["period"]["is_provisional"])
		self.assertEqual(payload["period"]["open_or_missing_months"], ["2029-04"])
		recon = payload["reconciliation"]
		self.assertTrue(recon["is_provisional"])
		self.assertEqual(recon["reconciliation_status"], "provisional")
		self.assertIsNone(recon["actual_closing_balance"])
		self.assertIsNone(recon["selisih_unrecorded"])

	def test_drilldown_outflow_bucket_returns_gl_and_manual_attribution(self):
		detail = get_drilldown(
			from_date="2029-01-01",
			to_date="2029-03-31",
			section="outflow_bucket",
			bucket=self.bucket.name,
			company=self.company,
		)
		self.assertEqual(detail["schema_version"], "1.0")
		self.assertEqual(detail["section"], "outflow_bucket")
		self.assertEqual(detail["company"], self.company)
		self.assertEqual(detail["period"]["preset"], "custom")
		self.assertEqual(detail["total_outflows"], 350_000_000)
		self.assertEqual(detail["total_cash_available"], 750_000_000)
		bucket = detail["bucket"]
		self.assertEqual(bucket["bucket_name"], self.bucket.name)
		self.assertEqual(bucket["gl_amount"], 0.0)
		self.assertEqual(bucket["manual_amount"], 350_000_000)
		self.assertEqual(bucket["total_amount"], 350_000_000)
		self.assertEqual(bucket["gl_accounts"], [])
		self.assertEqual(len(bucket["manual_lines"]), 3)
		self.assertEqual(
			[line["amount"] for line in bucket["manual_lines"]],
			[200_000_000, 100_000_000, 50_000_000],
		)
		for line in bucket["manual_lines"]:
			self.assertEqual(line["source"], "Manual")
			self.assertEqual(line["category_label"], "Cicilan")
			self.assertIn(
				line["period_entry"], {self.jan.name, self.feb.name, self.mar.name}
			)

		alias = get_drilldown(
			from_date="2029-01-01",
			to_date="2029-03-31",
			section="outflows",
			bucket=self.bucket.name,
			company=self.company,
		)
		self.assertEqual(alias["section"], "outflow_bucket")
		self.assertEqual(alias["bucket"]["total_amount"], 350_000_000)
		self.assertEqual(alias["period"], detail["period"])
		self.assertEqual(
			set(detail["period"]),
			{
				"from_date",
				"to_date",
				"preset",
				"is_provisional",
				"closed_months",
				"open_or_missing_months",
				"provisional_reasons",
				"banner_reason",
			},
		)

	def test_drilldown_gross_revenue_per_channel_breakdown(self):
		detail = get_drilldown(
			from_date="2029-05-01",
			to_date="2029-05-31",
			section="gross_revenue",
			company=self.company,
		)
		self.assertEqual(detail["section"], "gross_revenue")
		self.assertEqual(
			detail["period"],
			{
				"from_date": "2029-05-01",
				"to_date": "2029-05-31",
				"preset": "custom",
				"is_provisional": True,
				"closed_months": [],
				"open_or_missing_months": ["2029-05"],
				"provisional_reasons": ["No period entry exists for 2029-05."],
				"banner_reason": "No period entry exists for 2029-05.",
			},
		)
		channels = {row["channel"]: row for row in detail["channels"]}
		self.assertEqual(set(channels), {CHANNEL, CHANNEL_CASH})
		api_channel = channels[CHANNEL]
		self.assertEqual(api_channel["gross_revenue"], 1_250_000)
		self.assertEqual(api_channel["total_folio_credits"], 1_000_000)
		self.assertEqual(api_channel["front_desk_cash_collected"], 250_000)
		self.assertEqual(api_channel["city_ledger_billed"], 600_000)
		self.assertEqual(api_channel["voucher_non_cash"], 100_000)
		self.assertEqual(api_channel["refunds"], 50_000)
		self.assertEqual(api_channel["open_folio_unpaid"], 300_000)
		self.assertEqual(api_channel["cash_by_mode"][MODE_CASH], 300_000)

		cash_only = channels[CHANNEL_CASH]
		self.assertEqual(cash_only["gross_revenue"], 100_000)
		self.assertEqual(cash_only["front_desk_cash_collected"], 100_000)
		self.assertEqual(cash_only["city_ledger_billed"], 0.0)
		self.assertEqual(cash_only["open_folio_unpaid"], 0.0)

		totals = detail["totals"]
		self.assertEqual(totals["gross_revenue"], 1_350_000)
		self.assertEqual(totals["total_folio_credits"], 1_100_000)
		self.assertEqual(totals["front_desk_cash_collected"], 350_000)
		self.assertEqual(totals["city_ledger_billed"], 600_000)
		self.assertEqual(totals["voucher_non_cash"], 100_000)
		self.assertEqual(totals["non_cash_credits"], 700_000)
		self.assertEqual(totals["refunds"], 50_000)
		self.assertEqual(totals["open_folio_unpaid"], 300_000)

	def test_drilldown_city_ledger_unpaid_keeps_only_relevant_channels(self):
		detail = get_drilldown(
			from_date="2029-05-01",
			to_date="2029-05-31",
			section="city_ledger_unpaid",
			company=self.company,
		)
		self.assertEqual(detail["section"], "city_ledger_unpaid")
		self.assertEqual(len(detail["channels"]), 1)
		row = detail["channels"][0]
		self.assertEqual(row["channel"], CHANNEL)
		self.assertEqual(row["city_ledger_billed"], 600_000)
		self.assertEqual(row["open_folio_unpaid"], 300_000)
		totals = detail["totals"]
		self.assertEqual(totals["city_ledger_billed"], 600_000)
		self.assertEqual(totals["open_folio_unpaid"], 300_000)
		self.assertEqual(totals["city_ledger_and_unpaid"], 900_000)
		self.assertEqual(totals["gross_revenue"], 1_250_000)
		self.assertEqual(totals["front_desk_cash_collected"], 250_000)

	def test_export_pdf_returns_single_page_pdf_and_self_contained_template(self):
		response_type, filename, pdf_bytes = self._run_export_pdf(
			from_date="2029-01-01", to_date="2029-03-31", company=self.company
		)
		self.assertEqual(response_type, "pdf")
		self.assertTrue(filename.endswith(".pdf"))
		self.assertNotIn(" ", filename)
		self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
		self.assertGreater(len(pdf_bytes), 1500)

		reader = PdfReader(BytesIO(pdf_bytes))
		self.assertEqual(len(reader.pages), 1)
		mediabox = reader.pages[0].mediabox
		self.assertAlmostEqual(float(mediabox.width), 595.28, delta=2.0)
		self.assertAlmostEqual(float(mediabox.height), 841.89, delta=2.0)
		text = reader.pages[0].extract_text() or ""
		self.assertIn("SISA SALDO", text)
		self.assertIn("Ringkasan", text)

		payload = get_summary(
			from_date="2029-01-01", to_date="2029-03-31", company=self.company
		)
		html = frappe.render_template(
			"templates/cashflow/executive_cashflow_pdf.html",
			build_export_view(payload),
		)
		self.assertIn("<svg", html)
		self.assertIn("Alur Dana", html)
		self.assertNotIn("<script", html)
		self.assertNotIn("<link", html)
		self.assertNotIn("http", html.replace("http://www.w3.org/2000/svg", ""))
		self.assertNotIn("url(", html)

	def test_export_template_escapes_hostile_labels(self):
		payload = get_summary(
			from_date="2029-01-01", to_date="2029-03-31", company=self.company
		)
		hostile_img = "<img src=x onerror=alert(1)>"
		hostile_subtitle = "<b>Subtitle</b>"
		hostile_company = "<script>alert(company)</script>"
		hostile_currency = "<i>IDR</i>"
		hostile_detail = "<u>Provisional</u>"
		hostile_account = "<i>Evil</i>"
		hostile_bucket = "<svg onload=alert(2)>"

		payload["hotel_title"] = hostile_img
		payload["hotel_subtitle"] = hostile_subtitle
		payload["company"] = hostile_company
		payload["currency"] = hostile_currency
		payload["period"]["is_provisional"] = True
		payload["period"]["banner_reason"] = hostile_detail
		payload["outflows"]["unmapped_gl_expenses"] = [
			{"account": "6999", "account_name": hostile_account, "amount": 123456}
		]
		payload["outflows"]["unmapped_gl_total"] = 123456
		payload["outflows"]["buckets"] = [
			{
				"bucket_name": hostile_bucket,
				"color_hex": "#4F46E5",
				"total_amount": 1000000,
				"pct_of_available": 10,
			}
		]
		payload["outflows"]["total_outflows"] = 1000000

		view = build_export_view(payload)
		html = frappe.render_template(
			"templates/cashflow/executive_cashflow_pdf.html", view
		)
		for hostile in (
			hostile_img,
			hostile_subtitle,
			hostile_company,
			hostile_currency,
			hostile_detail,
			hostile_account,
			hostile_bucket,
		):
			self.assertNotIn(hostile, html)
		self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)
		self.assertIn("&lt;b&gt;Subtitle&lt;/b&gt;", html)
		self.assertIn("&lt;script&gt;alert(company)&lt;/script&gt;", html)
		self.assertIn("&lt;i&gt;IDR&lt;/i&gt;", html)
		self.assertIn("&lt;u&gt;Provisional&lt;/u&gt;", html)
		self.assertIn("&lt;i&gt;Evil&lt;/i&gt;", html)
		self.assertIn("&lt;svg onload=alert(2)&gt;", html)

	def test_export_pdf_role_guard_and_argument_validation(self):
		frappe.set_user(self.res_user)
		try:
			with self.assertRaises(frappe.PermissionError):
				export_pdf(
					from_date="2029-01-01", to_date="2029-01-31", company=self.company
				)
		finally:
			frappe.set_user("Administrator")

		with self.assertRaises(frappe.ValidationError):
			export_pdf(company=123)
		with self.assertRaises(frappe.ValidationError):
			export_pdf(
				from_date="2029-01-01", to_date="2029-01-31", company="_No Such Cashflow Company"
			)
		with self.assertRaises(frappe.ValidationError):
			export_pdf(from_date="2029-01-01", to_date=None, company=self.company)
		with self.assertRaises(frappe.ValidationError):
			export_pdf(
				from_date="2029-01-15", to_date="2029-01-20", company=self.company
			)

		frappe.set_user(self.am_user)
		try:
			response_type, filename, pdf_bytes = self._run_export_pdf(
				from_date="2029-01-01", to_date="2029-01-31", company=self.company
			)
			self.assertEqual(response_type, "pdf")
			self.assertTrue(filename.endswith(".pdf"))
			self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
		finally:
			frappe.set_user("Administrator")

		frappe.set_user(self.hm_user)
		try:
			response_type, _, pdf_bytes = self._run_export_pdf(
				from_date="2029-02-01", to_date="2029-02-28", company=self.company
			)
			self.assertEqual(response_type, "pdf")
			self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
		finally:
			frappe.set_user("Administrator")

	def test_role_guard_allows_managers_and_blocks_reservation_users(self):
		frappe.set_user(self.am_user)
		summary = get_summary(
			from_date="2029-01-01", to_date="2029-01-31", company=self.company
		)
		self.assertIn("reconciliation", summary)

		frappe.set_user(self.hm_user)
		detail = get_drilldown(
			"2029-01-01", "2029-01-31", "outflow_bucket", bucket=self.bucket.name
		)
		self.assertEqual(detail["bucket"]["total_amount"], 200_000_000)

		frappe.set_user(self.res_user)
		with self.assertRaises(frappe.PermissionError):
			get_summary(company=self.company)
		with self.assertRaises(frappe.PermissionError):
			get_drilldown(
				"2029-01-01", "2029-01-31", "gross_revenue", company=self.company
			)
		frappe.set_user("Administrator")

	def test_company_user_permission_restricts_company_queries(self):
		perm = frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": self.am_user,
				"allow": "Company",
				"for_value": self.empty_company,
			}
		)
		perm.insert(ignore_permissions=True)
		frappe.db.commit()
		try:
			frappe.set_user(self.am_user)
			payload = get_summary(company=self.empty_company)
			self.assertEqual(payload["company"], self.empty_company)
			with self.assertRaises(frappe.PermissionError):
				get_summary(
					from_date="2029-01-01",
					to_date="2029-01-31",
					company=self.company,
				)
			with self.assertRaises(frappe.PermissionError):
				get_drilldown(
					"2029-01-01",
					"2029-01-31",
					"gross_revenue",
					company=self.company,
				)
		finally:
			frappe.set_user("Administrator")
			if frappe.db.exists("User Permission", perm.name):
				frappe.delete_doc(
					"User Permission", perm.name, force=1, ignore_permissions=True
				)
			frappe.db.commit()

	def test_missing_closing_balance_is_provisional_with_banner_reason(self):
		may = _period_entry(
			self.company,
			self.fy,
			5,
			status="Closed",
			opening_bank_cash=400_000_000,
			actual_closing_bank_cash=None,
		)
		try:
			payload = get_summary(
				from_date="2029-05-01",
				to_date="2029-05-31",
				company=self.company,
			)
			recon = payload["reconciliation"]
			self.assertTrue(payload["period"]["is_provisional"])
			self.assertTrue(recon["is_provisional"])
			self.assertFalse(recon["has_closing_anchor"])
			self.assertIsNone(recon["actual_closing_balance"])
			self.assertIsNone(recon["selisih_unrecorded"])
			self.assertEqual(recon["reconciliation_status"], "provisional")
			self.assertEqual(recon["opening_balance"], 400_000_000)
			self.assertIn(
				"Closing bank & cash balance is missing",
				payload["period"]["banner_reason"],
			)
		finally:
			if frappe.db.exists("Inn Cashflow Period Entry", may.name):
				frappe.delete_doc(
					"Inn Cashflow Period Entry",
					may.name,
					force=1,
					ignore_permissions=True,
				)

	def test_donut_model_missing_opening_uses_outflow_breakdown(self):
		payload = {
			"reconciliation": {
				"has_opening_anchor": False,
				"opening_balance": None,
				"total_cash_available": None,
				"expected_sisa_saldo": None,
			},
			"outflows": {
				"buckets": [
					{
						"bucket_name": "Salary & Payroll",
						"total_amount": 400,
						"color_hex": "#4F46E5",
					},
					{
						"bucket_name": "Utilities & Building",
						"total_amount": 600,
						"color_hex": "#0EA5E9",
					},
				]
			},
		}
		model = build_donut_model(payload)
		self.assertTrue(model["missing_opening"])
		self.assertFalse(model["is_deficit"])
		self.assertEqual(model["title"], "Pembagian Total Pengeluaran")
		self.assertEqual(model["chip_text"], "—")
		self.assertEqual(model["label"], "TOTAL PENGELUARAN")
		self.assertEqual(model["total"], 1000)
		self.assertEqual(len(model["slices"]), 2)
		self.assertEqual([item["label"] for item in model["legend"]], [
			"Salary & Payroll",
			"Utilities & Building",
		])
		self.assertAlmostEqual(model["slices"][0]["pct"], 40.0)
		self.assertAlmostEqual(model["legend"][1]["pct"], 60.0)

	def test_missing_opening_balance_is_provisional_and_not_zero(self):
		jun = _period_entry(
			self.company,
			self.fy,
			6,
			status="Closed",
			opening_bank_cash=None,
			actual_closing_bank_cash=500_000_000,
		)
		try:
			payload = get_summary(
				from_date="2029-06-01",
				to_date="2029-06-30",
				company=self.company,
			)
			recon = payload["reconciliation"]
			self.assertTrue(payload["period"]["is_provisional"])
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
				payload["period"]["banner_reason"],
			)
			view = build_export_view(payload)
			self.assertEqual(view["donut_title"], "Pembagian Total Pengeluaran")
			self.assertEqual(view["donut_chip_text"], "—")
			self.assertIn('aria-label="Pembagian Total Pengeluaran"', view["donut_svg"])
			self.assertIn("TOTAL PENGELUARAN", view["donut_svg"])
			self.assertNotIn("TOTAL DANA", view["donut_svg"])
			self.assertTrue(
				all(item["label"] != "Sisa Saldo" for item in view["donut_legend"])
			)
			html = frappe.render_template(
				"templates/cashflow/executive_cashflow_pdf.html", view
			)
			self.assertIn("Pembagian Total Pengeluaran", html)
			self.assertIn("—", html)
		finally:
			if frappe.db.exists("Inn Cashflow Period Entry", jun.name):
				frappe.delete_doc(
					"Inn Cashflow Period Entry",
					jun.name,
					force=1,
					ignore_permissions=True,
				)

	def test_validation_errors_for_bad_arguments(self):
		with self.assertRaises(frappe.ValidationError):
			get_summary(company=123)
		with self.assertRaises(frappe.ValidationError):
			get_summary(company="_No Such Cashflow Company")

		with self.assertRaises(frappe.ValidationError):
			get_drilldown("2029-01-01", "2029-01-31", "unknown_section", company=self.company)
		with self.assertRaises(frappe.ValidationError):
			get_drilldown(
				"2029-01-01", "2029-01-31", "outflow_bucket", company=self.company
			)
		with self.assertRaises(frappe.ValidationError):
			get_drilldown(
				"2029-01-01",
				"2029-01-31",
				"outflow_bucket",
				bucket="No Such Bucket",
				company=self.company,
			)
		with self.assertRaises(frappe.ValidationError):
			get_drilldown(
				"2029-03-31", "2029-01-01", "gross_revenue", company=self.company
			)
		with self.assertRaises(frappe.ValidationError):
			get_drilldown(
				None, "2029-01-31", "gross_revenue", company=self.company
			)
		with self.assertRaises(frappe.ValidationError):
			get_drilldown(
				"2029-01-01", "2029-01-31", "outflow_bucket", bucket=123, company=self.company
			)
		with self.assertRaises(frappe.ValidationError):
			get_summary(
				from_date="2029-01-01", company=self.company
			)
		with self.assertRaises(frappe.ValidationError):
			get_summary(
				from_date="2029-01-15",
				to_date="2029-01-20",
				company=self.company,
			)
		with self.assertRaises(frappe.ValidationError):
			get_drilldown(
				"2029-01-15",
				"2029-01-20",
				"gross_revenue",
				company=self.company,
			)
