# -*- coding: utf-8 -*-
# Copyright (c) 2020, Core Initiative and Contributors
# See license.txt
from __future__ import unicode_literals

import datetime
import unittest

import frappe
from frappe.utils import add_days

from inn.inn_hotels.doctype.inn_reservation.inn_reservation import check_in_reservation
from inn.inn_hotels.doctype.inn_room_rate.inn_room_rate import (
	calculate_total_amount,
	compute_effective_rate_breakdown,
	get_actual_room_rate_breakdown,
	get_actual_room_rate_breakdown_check_commission,
)


class TestInnReservationRateBreakdown(unittest.TestCase):
	"""Verify Option A server-side breakdown & InnReservation.validate() (front-desk#163)."""

	TAX_21 = "_T163R-Tax21"
	TAX_10 = "_T163R-Tax10"
	CH_OTA = "_T163R-Traveloka"
	CH_WALKIN = "_T163R-WalkIn"
	CH_COMM = "_T163R-Commission"
	CH_FLAT = "_T163R-FlatCommission"
	RATE_RO = "_T163R-RateRO"
	RATE_BF = "_T163R-RateBF"
	RATE_BF_DIFFTAX = "_T163R-RateBFDiffTax"
	ROOM_TYPE = "_T163R-Deluxe"
	BED_TYPE = "_T163R-King"
	ROOM_1 = "_T163R-R101"
	CUSTOMER = "_T163R-CUST"
	RSV_PREFIX = "_T163R-RSV-"

	def setUp(self):
		self._saved_settings = self._snapshot_exclude_settings()
		self._created_rsvs = []
		self._clean()
		self._seed()

	def tearDown(self):
		self._clean()
		self._restore_exclude_settings(self._saved_settings)

	def _snapshot_exclude_settings(self):
		channels = frappe.get_all(
			"Inn Channel Tax Exclude",
			filters={
				"parenttype": "Inn Hotels Setting",
				"parent": "Inn Hotels Setting",
				"parentfield": "inn_channel_exclude_tax",
			},
			pluck="channel",
		)
		max_excl = frappe.db.get_single_value("Inn Hotels Setting", "maximum_payment_exclude")
		tax_opt = frappe.db.get_single_value("Inn Hotels Setting", "inn_tax_exclude_option")
		return {"channels": list(channels), "max_excl": max_excl, "tax_opt": tax_opt}

	def _restore_exclude_settings(self, snap):
		frappe.db.sql(
			"""delete from `tabInn Channel Tax Exclude`
			   where parenttype = 'Inn Hotels Setting' and parent = 'Inn Hotels Setting'
			     and parentfield = 'inn_channel_exclude_tax'"""
		)
		for idx, ch in enumerate(snap["channels"], start=1):
			frappe.db.sql(
				"""insert into `tabInn Channel Tax Exclude`
				   (name, creation, modified, modified_by, owner, docstatus, idx,
				    parent, parentfield, parenttype, channel)
				   values (%s, now(), now(), 'Administrator', 'Administrator', 0, %s,
				           'Inn Hotels Setting', 'inn_channel_exclude_tax', 'Inn Hotels Setting', %s)""",
				(frappe.generate_hash(length=10), idx, ch),
			)
		frappe.db.set_single_value("Inn Hotels Setting", "maximum_payment_exclude", snap["max_excl"])
		frappe.db.set_single_value("Inn Hotels Setting", "inn_tax_exclude_option", snap["tax_opt"])
		frappe.db.commit()

	def _set_exclude_settings(self, channels, max_excl, tax_opt):
		frappe.db.sql(
			"""delete from `tabInn Channel Tax Exclude`
			   where parenttype = 'Inn Hotels Setting' and parent = 'Inn Hotels Setting'
			     and parentfield = 'inn_channel_exclude_tax'"""
		)
		for idx, ch in enumerate(channels, start=1):
			frappe.db.sql(
				"""insert into `tabInn Channel Tax Exclude`
				   (name, creation, modified, modified_by, owner, docstatus, idx,
				    parent, parentfield, parenttype, channel)
				   values (%s, now(), now(), 'Administrator', 'Administrator', 0, %s,
				           'Inn Hotels Setting', 'inn_channel_exclude_tax', 'Inn Hotels Setting', %s)""",
				("_T163R-EXCL-{0}".format(idx), idx, ch),
			)
		frappe.db.set_single_value("Inn Hotels Setting", "maximum_payment_exclude", max_excl)
		frappe.db.set_single_value("Inn Hotels Setting", "inn_tax_exclude_option", tax_opt)
		frappe.db.commit()

	def _clean(self):
		for rsv_name in list(self._created_rsvs):
			frappe.db.sql("delete from `tabInn Reservation` where name = %s", rsv_name)
		frappe.db.sql("delete from `tabInn Reservation` where customer_id = %s", self.CUSTOMER)
		for name in (self.RATE_RO, self.RATE_BF, self.RATE_BF_DIFFTAX):
			frappe.db.sql("delete from `tabInn Room Rate` where name = %s", name)
		for name in (self.TAX_21, self.TAX_10):
			frappe.db.sql("delete from `tabInn Tax Breakdown` where parent = %s", name)
			frappe.db.sql("delete from `tabInn Tax` where name = %s", name)
		for name in (self.CH_OTA, self.CH_WALKIN, self.CH_COMM, self.CH_FLAT):
			frappe.db.sql("delete from `tabInn Channel` where name = %s", name)
		frappe.db.sql("delete from `tabInn Room` where name = %s", self.ROOM_1)
		frappe.db.sql("delete from `tabInn Room Type` where name = %s", self.ROOM_TYPE)
		frappe.db.sql("delete from `tabInn Bed Type` where name = %s", self.BED_TYPE)
		frappe.db.sql("delete from `tabInn Customer` where name = %s", self.CUSTOMER)
		frappe.db.commit()

	def _seed_tax(self, name, rows):
		frappe.db.sql(
			"""insert into `tabInn Tax`
			   (name, creation, modified, modified_by, owner, docstatus, idx, inn_tax_title)
			   values (%s, now(), now(), 'Administrator', 'Administrator', 0, 0, %s)""",
			(name, name),
		)
		for idx, (rate, acct) in enumerate(rows, start=1):
			frappe.db.sql(
				"""insert into `tabInn Tax Breakdown`
				   (name, creation, modified, modified_by, owner, docstatus, idx,
				    parent, parentfield, parenttype, breakdown_type, breakdown_rate, breakdown_account)
				   values (%s, now(), now(), 'Administrator', 'Administrator', 0, %s,
				           %s, 'inn_tax_breakdown', 'Inn Tax', 'On Net Total', %s, %s)""",
				("{0}-B{1}".format(name, idx), idx, name, rate, acct),
			)

	def _seed_rate(self, name, final_total, final_bf, room_tax, bf_tax):
		frappe.db.sql(
			"""insert into `tabInn Room Rate`
			   (name, creation, modified, modified_by, owner, docstatus, idx,
			    rate_name, room_type, final_total_rate_amount, final_breakfast_rate_amount,
			    room_rate_tax, breakfast_tax, rate_after_tax, from_date, to_date)
			   values (%s, now(), now(), 'Administrator', 'Administrator', 0, 0,
			           %s, %s, %s, %s, %s, %s, %s, '2020-01-01', '2099-12-31')""",
			(name, name, self.ROOM_TYPE, final_total, final_bf, room_tax, bf_tax, final_total),
		)
		# Run the production validate hook so room_rate/breakfast_rate/total_rate
		# match production-shaped rate records.
		rate_doc = frappe.get_doc("Inn Room Rate", name)
		calculate_total_amount(rate_doc, None)
		frappe.db.set_value(
			"Inn Room Rate",
			name,
			{
				"room_rate": rate_doc.room_rate,
				"breakfast_rate": rate_doc.breakfast_rate,
				"total_rate": rate_doc.total_rate,
				"rate_after_tax": rate_doc.rate_after_tax,
			},
		)

	def _seed(self):
		for table, name in (
			("tabInn Room Type", self.ROOM_TYPE),
			("tabInn Bed Type", self.BED_TYPE),
			("tabInn Customer", self.CUSTOMER),
		):
			frappe.db.sql(
				"""insert into `{0}`
				   (name, creation, modified, modified_by, owner, docstatus, idx)
				   values (%s, now(), now(), 'Administrator', 'Administrator', 0, 0)""".format(table),
				name,
			)
		frappe.db.sql(
			"""insert into `tabInn Room`
			   (name, creation, modified, modified_by, owner, docstatus, idx,
			    number, room_type, bed_type, floor, room_status)
			   values (%s, now(), now(), 'Administrator', 'Administrator', 0, 0,
			           %s, %s, %s, '1', 'Vacant Ready')""",
			(self.ROOM_1, self.ROOM_1, self.ROOM_TYPE, self.BED_TYPE),
		)
		for ch_name, ps, amount, sharing_type in (
			(self.CH_OTA, 0, 0, "Percentage"),
			(self.CH_WALKIN, 0, 0, "Percentage"),
			(self.CH_COMM, 1, 15, "Percentage"),
			(self.CH_FLAT, 1, 25000, "Flat"),
		):
			frappe.db.sql(
				"""insert into `tabInn Channel`
				   (name, creation, modified, modified_by, owner, docstatus, idx,
				    channel_name, profit_sharing, sharing_type, profit_sharing_amount)
				   values (%s, now(), now(), 'Administrator', 'Administrator', 0, 0,
				           %s, %s, %s, %s)""",
				(ch_name, ch_name, ps, sharing_type, amount),
			)

		self._seed_tax(self.TAX_21, [(10.0, "SC-ACCT"), (10.0, "PB1-ACCT")])
		self._seed_tax(self.TAX_10, [(10.0, "SC-ACCT")])

		self._seed_rate(self.RATE_RO, 450000, 0, self.TAX_21, self.TAX_21)
		self._seed_rate(self.RATE_BF, 450000, 80000, self.TAX_21, self.TAX_21)
		self._seed_rate(self.RATE_BF_DIFFTAX, 450000, 80000, self.TAX_21, self.TAX_10)

		self._set_exclude_settings([self.CH_WALKIN], 200000, self.TAX_10)
		frappe.db.commit()

	def _make_reservation(self, channel, room_rate, actual_rate, status="Reserved", **extra):
		today = datetime.date.today()
		doc = frappe.new_doc("Inn Reservation")
		doc.flags.ignore_links = True
		doc.naming_series = "RSV-"
		doc.status = status
		doc.customer_id = self.CUSTOMER
		doc.type = "INDIVIDUAL"
		doc.channel = channel
		doc.expected_arrival = today
		doc.expected_departure = add_days(today, 2)
		doc.arrival = datetime.datetime.combine(today, datetime.time(14, 0, 0))
		doc.departure = datetime.datetime.combine(add_days(today, 2), datetime.time(12, 0, 0))
		doc.room_type = self.ROOM_TYPE
		doc.bed_type = self.BED_TYPE
		doc.room_id = self.ROOM_1
		doc.actual_room_id = self.ROOM_1
		doc.room_rate = room_rate
		doc.init_actual_room_rate = actual_rate or 450000
		doc.actual_room_rate = actual_rate
		for k, v in extra.items():
			setattr(doc, k, v)
		doc.insert(ignore_permissions=True)
		self._created_rsvs.append(doc.name)
		return doc

	# ------------------------------------------------------------------ tests
	def test_normal_21_percent_reservation_validate(self):
		rsv = self._make_reservation(self.CH_OTA, self.RATE_RO, 450000)
		self.assertEqual(rsv.actual_room_rate_tax, self.TAX_21)
		self.assertEqual(rsv.nett_actual_room_rate, 371899.0)
		self.assertEqual(rsv.actual_breakfast_rate_tax, self.TAX_21)
		self.assertEqual(rsv.nett_actual_breakfast_rate, 0.0)

	def test_walk_in_channel_applies_exclude_tax_on_save_option_a(self):
		"""Cause 1a: Walk In saves Service Only (10%) and 409,090 nett (Bandung F-30316 case)."""
		rsv = self._make_reservation(self.CH_WALKIN, self.RATE_RO, 450000)
		self.assertEqual(rsv.actual_room_rate_tax, self.TAX_10)
		self.assertEqual(rsv.nett_actual_room_rate, 409090.0)
		self.assertEqual(rsv.actual_breakfast_rate_tax, self.TAX_10)
		self.assertEqual(rsv.nett_actual_breakfast_rate, 0.0)

	def test_maximum_payment_exclude_threshold_on_save_option_a(self):
		"""Cause 1b: actual_room_rate <= maximum_payment_exclude switches to exclude tax."""
		rsv_at_cap = self._make_reservation(self.CH_OTA, self.RATE_RO, 200000)
		self.assertEqual(rsv_at_cap.actual_room_rate_tax, self.TAX_10)
		self.assertEqual(rsv_at_cap.nett_actual_room_rate, 181818.0)

		rsv_above_cap = self._make_reservation(self.CH_OTA, self.RATE_RO, 200001)
		self.assertEqual(rsv_above_cap.actual_room_rate_tax, self.TAX_21)
		self.assertEqual(rsv_above_cap.nett_actual_room_rate, 165290.0)

	def test_in_house_channel_and_rate_edits_recalculate_server_side(self):
		"""Cause 3: switching channel or rate while In House updates tax & nett via validate()."""
		rsv = self._make_reservation(self.CH_OTA, self.RATE_RO, 450000, status="In House")
		self.assertEqual(rsv.actual_room_rate_tax, self.TAX_21)
		self.assertEqual(rsv.nett_actual_room_rate, 371899.0)

		# Switch channel to Walk In without touching nett fields manually
		rsv.channel = self.CH_WALKIN
		rsv.flags.ignore_links = True
		rsv.save(ignore_permissions=True)
		self.assertEqual(rsv.actual_room_rate_tax, self.TAX_10)
		self.assertEqual(rsv.nett_actual_room_rate, 409090.0)

		# Switch back to OTA and change room_rate to include breakfast
		rsv.channel = self.CH_OTA
		rsv.room_rate = self.RATE_BF
		rsv.flags.ignore_links = True
		rsv.save(ignore_permissions=True)
		self.assertEqual(rsv.actual_room_rate_tax, self.TAX_21)
		self.assertEqual(rsv.nett_actual_room_rate, 305786.0)
		self.assertEqual(rsv.nett_actual_breakfast_rate, 66115.0)

	def test_whitelisted_breakdown_respects_unsaved_channel_override(self):
		"""JS form passes channel=frm.doc.channel so preview reflects unsaved channel edits."""
		rsv = self._make_reservation(self.CH_OTA, self.RATE_RO, 450000, status="In House")
		room_tax, nett_room, bf_tax, nett_bf = get_actual_room_rate_breakdown_check_commission(
			room_rate_id=self.RATE_RO,
			actual_rate=450000,
			reservation_id=rsv.name,
			channel=self.CH_WALKIN,
		)
		self.assertEqual(room_tax, self.TAX_10)
		self.assertEqual(nett_room, 409090.0)
		self.assertEqual(bf_tax, self.TAX_10)
		self.assertEqual(nett_bf, 0.0)

	def test_commission_channel_uses_breakfast_tax_and_floors_nett(self):
		"""Fixes inn_room_rate.py:93 (breakfast_tax vs room_rate_tax) and sub-rupiah drift."""
		# Gross 450,000 = 370,000 room (21%) + 80,000 bf (10%), commission 15%
		# Room after 15% cashback: 370,000 * 0.85 = 314,500 -> / 1.21 = 259,917.355 -> floor 259,917
		# BF after 15% cashback: 80,000 * 0.85 = 68,000 -> / 1.10 = 61,818.181 -> floor 61,818
		# (Under the old bug using room_rate_tax 21%, BF was 68,000 / 1.21 = 56,198.347)
		room_tax, nett_room, bf_tax, nett_bf, is_excl = compute_effective_rate_breakdown(
			room_rate_id=self.RATE_BF_DIFFTAX,
			actual_room_rate=450000,
			channel=self.CH_COMM,
			apply_exclude_tax=True,
		)
		self.assertFalse(is_excl)
		self.assertEqual(room_tax, self.TAX_21)
		self.assertEqual(bf_tax, self.TAX_10)
		self.assertEqual(nett_room, 259917.0)
		self.assertEqual(nett_bf, 61818.0)
		# Whole rupiah: no fractional truncation drift
		self.assertEqual(nett_room, float(int(nett_room)))
		self.assertEqual(nett_bf, float(int(nett_bf)))

	def test_flat_commission_channel_saves_and_computes_breakdown(self):
		"""Regression: Flat commission channels must save (no NotImplementedError) and compute nett."""
		rsv = self._make_reservation(self.CH_FLAT, self.RATE_RO, 450000)
		self.assertEqual(rsv.actual_room_rate_tax, self.TAX_21)
		# Flat 25,000 cashback: (450,000 - 25,000) / 1.21 = 351,239.669 -> floor 351,239
		self.assertEqual(rsv.nett_actual_room_rate, 351239.0)
		self.assertEqual(rsv.nett_actual_breakfast_rate, 0.0)

		# Re-saving an In House flat-commission reservation also succeeds.
		rsv.status = "In House"
		rsv.flags.ignore_links = True
		rsv.save(ignore_permissions=True)
		self.assertEqual(rsv.nett_actual_room_rate, 351239.0)

	def test_rsv_22984_stale_nett_healed_on_save_and_checkin(self):
		"""Cause 3 / RSV-22984: 100x stale nett (27,759,049 vs gross 335,884.5) is overwritten on save."""
		rsv = self._make_reservation(
			self.CH_OTA,
			self.RATE_RO,
			335884.5,
			status="Reserved",
			nett_actual_room_rate=27759049.0,
		)
		self.assertEqual(rsv.actual_room_rate_tax, self.TAX_21)
		self.assertEqual(rsv.nett_actual_room_rate, 277590.0)

		# Even if corrupted in DB before check-in, check_in_reservation() saves through validate()
		frappe.db.set_value("Inn Reservation", rsv.name, "nett_actual_room_rate", 27759049.0)
		status = check_in_reservation(rsv.name)
		self.assertEqual(status, "In House")
		rsv.reload()
		self.assertEqual(rsv.nett_actual_room_rate, 277590.0)

	def test_closed_statuses_are_not_mutated_by_validate(self):
		"""Guard: Finish, Cancel, and No Show reservations must never be altered by validate()."""
		for closed_status in ("Finish", "Cancel", "No Show"):
			rsv = self._make_reservation(
				self.CH_WALKIN,
				self.RATE_RO,
				450000,
				status=closed_status,
				actual_room_rate_tax=self.TAX_21,
				nett_actual_room_rate=371899.0,
			)
			self.assertEqual(rsv.actual_room_rate_tax, self.TAX_21)
			self.assertEqual(rsv.nett_actual_room_rate, 371899.0)

			rsv.guest_name = "Updated Guest Note"
			rsv.flags.ignore_links = True
			rsv.save(ignore_permissions=True)
			self.assertEqual(rsv.actual_room_rate_tax, self.TAX_21)
			self.assertEqual(rsv.nett_actual_room_rate, 371899.0)
