# -*- coding: utf-8 -*-
# Copyright (c) 2020, Core Initiative and Contributors
# See license.txt
"""Tests for Inn Shift payment/refund lower-bound window enforcement.

Verifies that neither get_consolidated_payments nor get_consolidated_refunds
can ever execute an unbounded full-history query, including:
- New unsaved shift path (Desk JS passes shift_id=None / "null")
- First shift on a site (no prior Closed Inn Shift)
- Closed shift missing time_out
- Direct calls passing last_shift_time=None
- Normal shift following a closed shift (guest + master/desk folios)
"""
from __future__ import unicode_literals

from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import get_datetime, today

from inn.inn_hotels.doctype.inn_shift import inn_shift

TEST_PREFIX = "_T_SHIFT_"
PAYMENT_TYPES = ["Deposit", "DP Kamar", "Room Payment", "Down Payment", "Payment"]


class TestInnShiftWindowBounding(unittest.TestCase):
	def setUp(self):
		self._clean()

	def tearDown(self):
		self._clean()

	def _clean(self):
		like = TEST_PREFIX + "%"
		frappe.db.sql("DELETE FROM `tabInn Folio Transaction` WHERE name LIKE %s", (like,))
		frappe.db.sql("DELETE FROM `tabInn Folio` WHERE name LIKE %s", (like,))
		frappe.db.sql("DELETE FROM `tabInn Reservation` WHERE name LIKE %s", (like,))
		frappe.db.sql("DELETE FROM `tabInn Shift` WHERE name LIKE %s", (like,))
		frappe.db.commit()

	def _insert_shift(self, name, status="Closed", time_in=None, time_out=None, creation=None):
		creation = creation or time_in or datetime.now()
		frappe.db.sql(
			"""INSERT INTO `tabInn Shift`
			   (name, creation, modified, modified_by, owner, docstatus, idx,
			    status, time_in, time_out)
			   VALUES (%s, %s, %s, 'Administrator', 'Administrator', 0, 0,
			           %s, %s, %s)""",
			(name, creation, creation, status, time_in, time_out),
		)

	def _insert_reservation(self, name, status="In House"):
		frappe.db.sql(
			"""INSERT INTO `tabInn Reservation`
			   (name, creation, modified, modified_by, owner, docstatus, idx, status)
			   VALUES (%s, NOW(), NOW(), 'Administrator', 'Administrator', 0, 0, %s)""",
			(name, status),
		)

	def _insert_folio(self, name, folio_type="Guest", status="Open", reservation_id=None, customer_id="Test Guest"):
		frappe.db.sql(
			"""INSERT INTO `tabInn Folio`
			   (name, creation, modified, modified_by, owner, docstatus, idx,
			    type, status, reservation_id, customer_id)
			   VALUES (%s, NOW(), NOW(), 'Administrator', 'Administrator', 0, 0,
			           %s, %s, %s, %s)""",
			(name, folio_type, status, reservation_id, customer_id),
		)

	def _insert_trx(
		self,
		name,
		parent_folio,
		transaction_type,
		amount,
		creation,
		mode_of_payment="Cash",
		is_void=0,
	):
		frappe.db.sql(
			"""INSERT INTO `tabInn Folio Transaction`
			   (name, creation, modified, modified_by, owner, docstatus, idx,
			    parent, parentfield, parenttype, transaction_type, amount,
			    mode_of_payment, is_void)
			   VALUES (%s, %s, %s, 'Administrator', 'Administrator', 0, 0,
			           %s, 'folio_transaction', 'Inn Folio', %s, %s, %s, %s)""",
			(name, creation, creation, parent_folio, transaction_type, amount, mode_of_payment, is_void),
		)

	def _seed_transactions(self, old_ts, new_ts):
		rsv = TEST_PREFIX + "RSV1"
		guest_folio = TEST_PREFIX + "FG1"
		master_folio = TEST_PREFIX + "FM1"
		self._insert_reservation(rsv, status="In House")
		self._insert_folio(guest_folio, folio_type="Guest", status="Open", reservation_id=rsv)
		self._insert_folio(master_folio, folio_type="Master", status="Open", reservation_id=None)

		# Payments: 2 old (before window), 2 new (inside window)
		self._insert_trx(TEST_PREFIX + "PAY_OLD_G", guest_folio, "Payment", 100000, old_ts)
		self._insert_trx(TEST_PREFIX + "PAY_OLD_M", master_folio, "Deposit", 200000, old_ts)
		self._insert_trx(TEST_PREFIX + "PAY_NEW_G", guest_folio, "Payment", 300000, new_ts)
		self._insert_trx(TEST_PREFIX + "PAY_NEW_M", master_folio, "Room Payment", 400000, new_ts)

		# Refunds: 2 old, 2 new
		self._insert_trx(TEST_PREFIX + "REF_OLD_G", guest_folio, "Refund", 50000, old_ts)
		self._insert_trx(TEST_PREFIX + "REF_OLD_M", master_folio, "Refund", 60000, old_ts)
		self._insert_trx(TEST_PREFIX + "REF_NEW_G", guest_folio, "Refund", 70000, new_ts)
		self._insert_trx(TEST_PREFIX + "REF_NEW_M", master_folio, "Refund", 80000, new_ts)
		frappe.db.commit()

	def _test_names(self, rows):
		return {r.name for r in rows if r.name.startswith(TEST_PREFIX)}

	# ------------------------------------------------------------------
	# get_shift_context / resolve_shift_window_start
	# ------------------------------------------------------------------
	def test_new_shift_null_id_uses_last_closed_shift_time_out(self):
		"""Desk JS passes shift_id=None on new shifts; must still bind to last closed shift."""
		closed_out = datetime(2026, 12, 24, 14, 0, 0)
		fake_last = frappe._dict(name=TEST_PREFIX + "CLOSED", time_out=closed_out)

		with patch.object(inn_shift, "get_last_closed_shift", return_value=fake_last):
			ctx = inn_shift.get_shift_context(None)

		self.assertFalse(ctx["is_first_shift"])
		self.assertEqual(ctx["last_shift_time"], closed_out)

	def test_first_shift_with_null_id_falls_back_to_day_start(self):
		"""When no closed shift exists and shift_id is None/'null', fall back to start of today."""
		expected_day_start = get_datetime(today())

		with patch.object(inn_shift, "get_last_closed_shift", return_value=None):
			for raw_id in (None, "", "null", "None"):
				ctx = inn_shift.get_shift_context(raw_id)
				self.assertTrue(ctx["is_first_shift"])
				self.assertEqual(ctx["last_shift_time"], expected_day_start)

	def test_first_shift_with_saved_shift_falls_back_to_shift_time_in(self):
		"""When no closed shift exists, a saved open shift falls back to its own time_in."""
		shift_name = TEST_PREFIX + "OPEN1"
		shift_open = datetime(2026, 12, 25, 8, 30, 0)
		self._insert_shift(shift_name, status="Open", time_in=shift_open)
		frappe.db.commit()

		with patch.object(inn_shift, "get_last_closed_shift", return_value=None):
			ctx = inn_shift.get_shift_context(shift_name)

		self.assertTrue(ctx["is_first_shift"])
		self.assertEqual(get_datetime(ctx["last_shift_time"]), shift_open)

	def test_closed_shift_without_time_out_falls_back_to_bounded_start(self):
		"""A Closed shift missing time_out must never yield an unbounded None window."""
		shift_name = TEST_PREFIX + "OPEN2"
		shift_open = datetime(2026, 12, 25, 9, 15, 0)
		self._insert_shift(shift_name, status="Open", time_in=shift_open)
		frappe.db.commit()
		broken_closed = frappe._dict(name=TEST_PREFIX + "BROKEN", time_out=None)

		with patch.object(inn_shift, "get_last_closed_shift", return_value=broken_closed):
			ctx = inn_shift.get_shift_context(shift_name)

		self.assertTrue(ctx["is_first_shift"])
		self.assertEqual(get_datetime(ctx["last_shift_time"]), shift_open)

	# ------------------------------------------------------------------
	# SQL query bounding (guest + master/desk folios, payments + refunds)
	# ------------------------------------------------------------------
	def test_consolidated_queries_never_unbounded_when_last_shift_time_is_none(self):
		"""Direct calls with last_shift_time=None must still apply the lower bound."""
		day_start = get_datetime(today())
		old_ts = day_start - timedelta(days=5)
		new_ts = day_start + timedelta(hours=1)
		self._seed_transactions(old_ts, new_ts)

		payments = inn_shift.get_consolidated_payments(None, None, PAYMENT_TYPES)
		refunds = inn_shift.get_consolidated_refunds(None, None)

		self.assertEqual(
			self._test_names(payments),
			{TEST_PREFIX + "PAY_NEW_G", TEST_PREFIX + "PAY_NEW_M"},
		)
		self.assertEqual(
			self._test_names(refunds),
			{TEST_PREFIX + "REF_NEW_G", TEST_PREFIX + "REF_NEW_M"},
		)

	def test_consolidated_queries_respect_shift_time_in_fallback(self):
		"""When last_shift_time is None and shift_id exists, bind to shift's time_in."""
		shift_name = TEST_PREFIX + "OPEN3"
		shift_open = get_datetime(today()) + timedelta(hours=6)
		self._insert_shift(shift_name, status="Open", time_in=shift_open)
		self._seed_transactions(
			old_ts=shift_open - timedelta(minutes=30),
			new_ts=shift_open + timedelta(minutes=5),
		)

		payments = inn_shift.get_consolidated_payments(shift_name, None, PAYMENT_TYPES)
		refunds = inn_shift.get_consolidated_refunds(shift_name, None)

		self.assertEqual(
			self._test_names(payments),
			{TEST_PREFIX + "PAY_NEW_G", TEST_PREFIX + "PAY_NEW_M"},
		)
		self.assertEqual(
			self._test_names(refunds),
			{TEST_PREFIX + "REF_NEW_G", TEST_PREFIX + "REF_NEW_M"},
		)

	def test_populate_endpoints_bound_new_shift_against_last_closed_shift(self):
		"""End-to-end populate_cr_payment/refund(None) excludes pre-handover history."""
		handover = get_datetime(today()) + timedelta(hours=2)
		old_ts = handover - timedelta(days=30)
		new_ts = handover + timedelta(minutes=10)
		self._seed_transactions(old_ts, new_ts)

		fake_last = frappe._dict(name=TEST_PREFIX + "PREV", time_out=handover)
		with patch.object(inn_shift, "get_last_closed_shift", return_value=fake_last):
			pay_txns, _pay_details = inn_shift.populate_cr_payment(None)
			ref_txns, _ref_details = inn_shift.populate_cr_refund(None)

		pay_ids = {t.transaction_id for t in pay_txns if (t.transaction_id or "").startswith(TEST_PREFIX)}
		ref_ids = {t.transaction_id for t in ref_txns if (t.transaction_id or "").startswith(TEST_PREFIX)}

		self.assertEqual(pay_ids, {TEST_PREFIX + "PAY_NEW_G", TEST_PREFIX + "PAY_NEW_M"})
		self.assertEqual(ref_ids, {TEST_PREFIX + "REF_NEW_G", TEST_PREFIX + "REF_NEW_M"})

	def test_shift_without_time_in_falls_back_to_creation_and_missing_shift_to_day_start(self):
		"""If an Inn Shift lacks time_in, use its creation; if shift_id does not exist, use day start."""
		shift_name = TEST_PREFIX + "NO_TIME_IN"
		created_at = datetime(2026, 12, 25, 7, 45, 0)
		self._insert_shift(shift_name, status="Open", time_in=None, creation=created_at)
		frappe.db.commit()

		self.assertEqual(
			get_datetime(inn_shift.resolve_shift_window_start(shift_name, None)),
			created_at,
		)
		self.assertEqual(
			inn_shift.resolve_shift_window_start(TEST_PREFIX + "DOES_NOT_EXIST", None),
			get_datetime(today()),
		)

	def test_get_last_closed_shift_does_not_hydrate_full_doc(self):
		"""Reading the last closed shift must use a lightweight query, never frappe.get_doc."""
		shift_name = TEST_PREFIX + "LIGHT_CLOSED"
		t_in = datetime(2026, 12, 24, 8, 0, 0)
		t_out = datetime(2026, 12, 24, 16, 0, 0)
		self._insert_shift(shift_name, status="Closed", time_in=t_in, time_out=t_out, creation=t_in)
		frappe.db.commit()

		with patch.object(frappe, "get_doc", side_effect=AssertionError("frappe.get_doc must not be called")):
			last_shift = inn_shift.get_last_closed_shift()

		self.assertIsNotNone(last_shift)
		self.assertTrue(last_shift.get("time_out"))

	def test_old_reopened_shift_uses_prior_closed_shift_not_newer_closed_shift(self):
		"""Reopening an older shift while a newer shift is Closed must bind to the shift before it."""
		base = get_datetime(today()) - timedelta(days=3)
		s1_in, s1_out = base + timedelta(hours=8), base + timedelta(hours=16)
		s2_in = base + timedelta(days=1, hours=8)
		s3_in, s3_out = base + timedelta(days=2, hours=8), base + timedelta(days=2, hours=16)

		s1 = TEST_PREFIX + "REOPEN_S1"
		s2 = TEST_PREFIX + "REOPEN_S2"
		s3 = TEST_PREFIX + "REOPEN_S3"
		self._insert_shift(s1, status="Closed", time_in=s1_in, time_out=s1_out, creation=s1_in)
		self._insert_shift(s2, status="Open", time_in=s2_in, time_out=None, creation=s2_in)
		self._insert_shift(s3, status="Closed", time_in=s3_in, time_out=s3_out, creation=s3_in)

		# Seed old (before S1 closed) and S2's own transactions (day -2 10:00, BEFORE S3 closed)
		self._seed_transactions(
			old_ts=s1_out - timedelta(hours=2),
			new_ts=s2_in + timedelta(hours=2),
		)

		ctx = inn_shift.get_shift_context(s2)
		self.assertFalse(ctx["is_first_shift"])
		self.assertEqual(get_datetime(ctx["last_shift_time"]), s1_out)

		payments = inn_shift.get_consolidated_payments(s2, ctx["last_shift_time"], PAYMENT_TYPES)
		refunds = inn_shift.get_consolidated_refunds(s2, ctx["last_shift_time"])
		self.assertEqual(
			self._test_names(payments),
			{TEST_PREFIX + "PAY_NEW_G", TEST_PREFIX + "PAY_NEW_M"},
		)
		self.assertEqual(
			self._test_names(refunds),
			{TEST_PREFIX + "REF_NEW_G", TEST_PREFIX + "REF_NEW_M"},
		)

	def test_oldest_reopened_shift_falls_back_to_own_time_in_when_newer_shift_closed(self):
		"""If the earliest shift is reopened while a newer shift is Closed, fall back to its own time_in."""
		# Place S1 earlier than any existing shift in the site DB.
		s1_in = datetime(2010, 1, 1, 8, 0, 0)
		s2_in = datetime(2010, 1, 2, 8, 0, 0)
		s2_out = datetime(2010, 1, 2, 16, 0, 0)
		s1 = TEST_PREFIX + "EARLIEST_S1"
		s2 = TEST_PREFIX + "EARLIEST_S2"
		self._insert_shift(s1, status="Open", time_in=s1_in, time_out=None, creation=s1_in)
		self._insert_shift(s2, status="Closed", time_in=s2_in, time_out=s2_out, creation=s2_in)
		frappe.db.commit()

		ctx = inn_shift.get_shift_context(s1)
		self.assertTrue(ctx["is_first_shift"])
		self.assertEqual(get_datetime(ctx["last_shift_time"]), s1_in)

	def test_midnight_spanning_shift_preserves_pre_and_post_midnight_transactions(self):
		"""A night shift crossing midnight retains both yesterday's late and today's early transactions."""
		midnight = get_datetime(today())
		prev_closed_out = midnight - timedelta(hours=1)        # yesterday 23:00
		shift_open = midnight - timedelta(minutes=55)          # yesterday 23:05
		before_shift_ts = midnight - timedelta(hours=4)        # yesterday 20:00 (excluded)
		pre_midnight_ts = midnight - timedelta(minutes=30)     # yesterday 23:30 (included)
		post_midnight_ts = midnight + timedelta(hours=1, minutes=15)  # today 01:15 (included)

		s_prev = TEST_PREFIX + "MID_PREV"
		s_night = TEST_PREFIX + "MID_NIGHT"
		self._insert_shift(
			s_prev,
			status="Closed",
			time_in=prev_closed_out - timedelta(hours=8),
			time_out=prev_closed_out,
			creation=prev_closed_out - timedelta(hours=8),
		)
		self._insert_shift(s_night, status="Open", time_in=shift_open, time_out=None, creation=shift_open)

		rsv = TEST_PREFIX + "RSV_MID"
		gf = TEST_PREFIX + "FG_MID"
		self._insert_reservation(rsv, status="In House")
		self._insert_folio(gf, folio_type="Guest", status="Open", reservation_id=rsv)
		self._insert_trx(TEST_PREFIX + "PAY_BEFORE", gf, "Payment", 10000, before_shift_ts)
		self._insert_trx(TEST_PREFIX + "PAY_PRE_MID", gf, "Payment", 20000, pre_midnight_ts)
		self._insert_trx(TEST_PREFIX + "PAY_POST_MID", gf, "Payment", 30000, post_midnight_ts)
		self._insert_trx(TEST_PREFIX + "REF_BEFORE", gf, "Refund", 5000, before_shift_ts)
		self._insert_trx(TEST_PREFIX + "REF_PRE_MID", gf, "Refund", 6000, pre_midnight_ts)
		self._insert_trx(TEST_PREFIX + "REF_POST_MID", gf, "Refund", 7000, post_midnight_ts)
		frappe.db.commit()

		# Case 1: with prior closed shift
		ctx = inn_shift.get_shift_context(s_night)
		self.assertEqual(get_datetime(ctx["last_shift_time"]), prev_closed_out)
		payments = inn_shift.get_consolidated_payments(s_night, ctx["last_shift_time"], PAYMENT_TYPES)
		refunds = inn_shift.get_consolidated_refunds(s_night, ctx["last_shift_time"])
		self.assertEqual(
			self._test_names(payments),
			{TEST_PREFIX + "PAY_PRE_MID", TEST_PREFIX + "PAY_POST_MID"},
		)
		self.assertEqual(
			self._test_names(refunds),
			{TEST_PREFIX + "REF_PRE_MID", TEST_PREFIX + "REF_POST_MID"},
		)

		# Case 2: without any prior closed shift -> uses shift_open (NOT today's midnight!)
		with patch.object(inn_shift, "get_last_closed_shift", return_value=None):
			ctx_first = inn_shift.get_shift_context(s_night)
		self.assertEqual(get_datetime(ctx_first["last_shift_time"]), shift_open)
		payments_first = inn_shift.get_consolidated_payments(s_night, ctx_first["last_shift_time"], PAYMENT_TYPES)
		self.assertEqual(
			self._test_names(payments_first),
			{TEST_PREFIX + "PAY_PRE_MID", TEST_PREFIX + "PAY_POST_MID"},
		)

	def test_multiday_long_open_shift_preserves_all_days_since_opening(self):
		"""A shift left open across multiple days retains transactions across all open days."""
		now_anchor = get_datetime(today()) + timedelta(hours=10)
		shift_open = now_anchor - timedelta(days=3)
		before_open_ts = shift_open - timedelta(hours=6)
		day1_ts = shift_open + timedelta(hours=2)
		day2_ts = shift_open + timedelta(days=1, hours=5)
		day3_ts = shift_open + timedelta(days=2, hours=14)

		s_long = TEST_PREFIX + "LONG_OPEN"
		self._insert_shift(s_long, status="Open", time_in=shift_open, time_out=None, creation=shift_open)

		rsv = TEST_PREFIX + "RSV_LONG"
		gf = TEST_PREFIX + "FG_LONG"
		self._insert_reservation(rsv, status="In House")
		self._insert_folio(gf, folio_type="Guest", status="Open", reservation_id=rsv)
		self._insert_trx(TEST_PREFIX + "PAY_D0", gf, "Payment", 10000, before_open_ts)
		self._insert_trx(TEST_PREFIX + "PAY_D1", gf, "Payment", 20000, day1_ts)
		self._insert_trx(TEST_PREFIX + "PAY_D2", gf, "Payment", 30000, day2_ts)
		self._insert_trx(TEST_PREFIX + "PAY_D3", gf, "Payment", 40000, day3_ts)
		frappe.db.commit()

		with patch.object(inn_shift, "get_last_closed_shift", return_value=None):
			ctx = inn_shift.get_shift_context(s_long)
		self.assertEqual(get_datetime(ctx["last_shift_time"]), shift_open)

		payments = inn_shift.get_consolidated_payments(s_long, ctx["last_shift_time"], PAYMENT_TYPES)
		self.assertEqual(
			self._test_names(payments),
			{TEST_PREFIX + "PAY_D1", TEST_PREFIX + "PAY_D2", TEST_PREFIX + "PAY_D3"},
		)
