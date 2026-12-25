# -*- coding: utf-8 -*-
# Copyright (c) 2020, Core Initiative and Contributors
# See license.txt
from __future__ import unicode_literals

import datetime
import json
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import add_days

from inn.inn_hotels.doctype.inn_move_room.inn_move_room import create_move_room_by_reservation
from inn.inn_hotels.doctype.inn_room_charge_posting import inn_room_charge_posting as rcp_mod
from inn.inn_hotels.doctype.inn_room_charge_posting.inn_room_charge_posting import (
	ROUNDING_PLUG_MAX_DIFFERENCE,
	_apply_rounding_plug,
	post_individual_room_charges,
	post_room_charges,
)


class TestInnRoomChargePosting(unittest.TestCase):
	"""End-to-end tests for front-desk#163 Causes 1, 2, 3, RSV-22984, and poster deduplication."""

	TAX_21 = "_T163P-Tax21"
	TAX_10 = "_T163P-Tax10"
	TAX_ZERO_LAST = "_T163P-TaxZeroLast"
	CH_OTA = "_T163P-Traveloka"
	CH_WALKIN = "_T163P-WalkIn"
	CH_COMM = "_T163P-Commission"
	RATE_RO = "_T163P-RateRO"
	RATE_BF = "_T163P-RateBF"
	RATE_BF_DIFFTAX = "_T163P-RateBFDiffTax"
	RATE_UPGRADE = "_T163P-RateUpgrade"
	ROOM_TYPE = "_T163P-Deluxe"
	BED_TYPE = "_T163P-King"
	ROOM_1 = "_T163P-R101"
	ROOM_2 = "_T163P-R202"
	CUSTOMER = "_T163P-CUST"
	ACCT_DEBIT = "_T163P-AR-Guest"
	ACCT_ROOM = "_T163P-Rev-Room"
	ACCT_BF = "_T163P-Rev-BF"
	ACCT_SC = "_T163P-Tax-SC"
	ACCT_PB1 = "_T163P-Tax-PB1"
	ACCT_COMM = "_T163P-Comm"
	TRX_COMM = "_T163P-Commission-Trx"

	def setUp(self):
		self._saved_settings = self._snapshot_settings()
		self._saved_trx_types = self._snapshot_trx_types()
		self._created_rsvs = []
		self._created_folios = []
		self._created_rcps = []
		self._created_audit_logs = []
		self._clean()
		self._seed()

	def tearDown(self):
		self._clean()
		self._restore_trx_types(self._saved_trx_types)
		self._restore_settings(self._saved_settings)

	# ------------------------------------------------------- settings helpers
	def _snapshot_settings(self):
		channels = frappe.get_all(
			"Inn Channel Tax Exclude",
			filters={
				"parenttype": "Inn Hotels Setting",
				"parent": "Inn Hotels Setting",
				"parentfield": "inn_channel_exclude_tax",
			},
			pluck="channel",
		)
		return {
			"channels": list(channels),
			"max_excl": frappe.db.get_single_value("Inn Hotels Setting", "maximum_payment_exclude"),
			"tax_opt": frappe.db.get_single_value("Inn Hotels Setting", "inn_tax_exclude_option"),
			"ps_acct": frappe.db.get_single_value("Inn Hotels Setting", "profit_sharing_account"),
			"ps_trx": frappe.db.get_single_value(
				"Inn Hotels Setting", "profit_sharing_transaction_type"
			),
		}

	def _restore_settings(self, snap):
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
		frappe.db.set_single_value("Inn Hotels Setting", "profit_sharing_account", snap["ps_acct"])
		frappe.db.set_single_value(
			"Inn Hotels Setting", "profit_sharing_transaction_type", snap["ps_trx"]
		)
		frappe.db.commit()

	def _set_settings(self, channels, max_excl, tax_opt):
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
				("_T163P-EXCL-{0}".format(idx), idx, ch),
			)
		frappe.db.set_single_value("Inn Hotels Setting", "maximum_payment_exclude", max_excl)
		frappe.db.set_single_value("Inn Hotels Setting", "inn_tax_exclude_option", tax_opt)
		frappe.db.set_single_value("Inn Hotels Setting", "profit_sharing_account", self.ACCT_COMM)
		frappe.db.set_single_value(
			"Inn Hotels Setting", "profit_sharing_transaction_type", self.TRX_COMM
		)
		frappe.db.commit()

	def _snapshot_trx_types(self):
		saved = {}
		for name in (
			"Room Charge",
			"Room Charge Tax/Service",
			"Breakfast Charge",
			"Breakfast Charge Tax/Service",
			self.TRX_COMM,
		):
			row = frappe.db.get_value(
				"Inn Folio Transaction Type", name, ["debit_account", "credit_account"], as_dict=True
			)
			saved[name] = row
		return saved

	def _restore_trx_types(self, saved):
		for name, row in saved.items():
			if row is None:
				frappe.db.sql("delete from `tabInn Folio Transaction Type` where name = %s", name)
			else:
				frappe.db.set_value(
					"Inn Folio Transaction Type",
					name,
					{"debit_account": row.debit_account, "credit_account": row.credit_account},
				)
		frappe.db.commit()

	# --------------------------------------------------------- fixture setup
	def _clean(self):
		for folio_id in list(self._created_folios):
			ftb_ids = frappe.get_all(
				"Inn Folio Transaction", filters={"parent": folio_id}, pluck="ftb_id"
			)
			for ftb_id in set(f for f in ftb_ids if f):
				frappe.db.sql("delete from `tabInn Folio Transaction Bundle Detail` where parent = %s", ftb_id)
				frappe.db.sql("delete from `tabInn Folio Transaction Bundle` where name = %s", ftb_id)
			frappe.db.sql("delete from `tabInn Folio Transaction` where parent = %s", folio_id)
			frappe.db.sql("delete from `tabInn Folio` where name = %s", folio_id)
		for rcp_id in list(self._created_rcps):
			frappe.db.sql("delete from `tabInn Room Charge To Be Posted` where parent = %s", rcp_id)
			frappe.db.sql("delete from `tabInn Room Charge Posted` where parent = %s", rcp_id)
			frappe.db.sql("delete from `tabInn Room Charge Posting` where name = %s", rcp_id)
		for rsv_id in list(self._created_rsvs):
			frappe.db.sql("delete from `tabInn Move Room` where reservation_id = %s", rsv_id)
			frappe.db.sql("delete from `tabInn Room Booking` where reference_name = %s", rsv_id)
			frappe.db.sql("delete from `tabInn Reservation` where name = %s", rsv_id)
		for log_id in list(self._created_audit_logs):
			frappe.db.sql("delete from `tabInn Audit Log` where name = %s", log_id)

		frappe.db.sql("delete from `tabInn Folio` where customer_id = %s", self.CUSTOMER)
		frappe.db.sql("delete from `tabInn Reservation` where customer_id = %s", self.CUSTOMER)
		frappe.db.sql("delete from `tabInn Room Charge Posted` where customer_id = %s", self.CUSTOMER)
		frappe.db.sql("delete from `tabInn Room Charge To Be Posted` where customer_id = %s", self.CUSTOMER)
		frappe.db.sql(
			"delete from `tabError Log` where method like 'Room Charge Rounding Plug Guard: %'"
		)

		for name in (self.RATE_RO, self.RATE_BF, self.RATE_BF_DIFFTAX, self.RATE_UPGRADE):
			frappe.db.sql("delete from `tabInn Room Rate` where name = %s", name)
		for name in (self.TAX_21, self.TAX_10, self.TAX_ZERO_LAST):
			frappe.db.sql("delete from `tabInn Tax Breakdown` where parent = %s", name)
			frappe.db.sql("delete from `tabInn Tax` where name = %s", name)
		for name in (self.CH_OTA, self.CH_WALKIN, self.CH_COMM):
			frappe.db.sql("delete from `tabInn Channel` where name = %s", name)
		for room in (self.ROOM_1, self.ROOM_2):
			frappe.db.sql("delete from `tabInn Room` where name = %s", room)
		frappe.db.sql("delete from `tabInn Room Type` where name = %s", self.ROOM_TYPE)
		frappe.db.sql("delete from `tabInn Bed Type` where name = %s", self.BED_TYPE)
		frappe.db.sql("delete from `tabInn Customer` where name = %s", self.CUSTOMER)
		frappe.db.sql("delete from `tabCustomer` where name = %s", self.CUSTOMER)
		for acct in (
			self.ACCT_DEBIT,
			self.ACCT_ROOM,
			self.ACCT_BF,
			self.ACCT_SC,
			self.ACCT_PB1,
			self.ACCT_COMM,
		):
			frappe.db.sql("delete from `tabAccount` where name = %s", acct)
		frappe.db.commit()

	def _upsert_trx_type(self, name, debit_acct, credit_acct):
		if frappe.db.exists("Inn Folio Transaction Type", name):
			frappe.db.set_value(
				"Inn Folio Transaction Type",
				name,
				{"debit_account": debit_acct, "credit_account": credit_acct},
			)
		else:
			frappe.db.sql(
				"""insert into `tabInn Folio Transaction Type`
				   (name, creation, modified, modified_by, owner, docstatus, idx,
				    trx_name, type, debit_account, credit_account)
				   values (%s, now(), now(), 'Administrator', 'Administrator', 0, 0,
				           %s, 'Debit', %s, %s)""",
				(name, name, debit_acct, credit_acct),
			)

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

	def _seed(self):
		for table, name in (
			("tabInn Room Type", self.ROOM_TYPE),
			("tabInn Bed Type", self.BED_TYPE),
			("tabInn Customer", self.CUSTOMER),
			("tabCustomer", self.CUSTOMER),
		):
			frappe.db.sql(
				"""insert into `{0}`
				   (name, creation, modified, modified_by, owner, docstatus, idx)
				   values (%s, now(), now(), 'Administrator', 'Administrator', 0, 0)""".format(table),
				name,
			)
		for acct in (
			self.ACCT_DEBIT,
			self.ACCT_ROOM,
			self.ACCT_BF,
			self.ACCT_SC,
			self.ACCT_PB1,
			self.ACCT_COMM,
		):
			frappe.db.sql(
				"""insert into `tabAccount`
				   (name, creation, modified, modified_by, owner, docstatus, idx, account_name)
				   values (%s, now(), now(), 'Administrator', 'Administrator', 0, 0, %s)""",
				(acct, acct),
			)
		for room in (self.ROOM_1, self.ROOM_2):
			frappe.db.sql(
				"""insert into `tabInn Room`
				   (name, creation, modified, modified_by, owner, docstatus, idx,
				    number, room_type, bed_type, floor, room_status)
				   values (%s, now(), now(), 'Administrator', 'Administrator', 0, 0,
				           %s, %s, %s, '1', 'Occupied Clean')""",
				(room, room, self.ROOM_TYPE, self.BED_TYPE),
			)
		for ch_name, ps, amount in (
			(self.CH_OTA, 0, 0),
			(self.CH_WALKIN, 0, 0),
			(self.CH_COMM, 1, 15),
		):
			frappe.db.sql(
				"""insert into `tabInn Channel`
				   (name, creation, modified, modified_by, owner, docstatus, idx,
				    channel_name, profit_sharing, sharing_type, profit_sharing_amount)
				   values (%s, now(), now(), 'Administrator', 'Administrator', 0, 0,
				           %s, %s, 'Percentage', %s)""",
				(ch_name, ch_name, ps, amount),
			)

		self._upsert_trx_type("Room Charge", self.ACCT_DEBIT, self.ACCT_ROOM)
		self._upsert_trx_type("Room Charge Tax/Service", self.ACCT_DEBIT, self.ACCT_SC)
		self._upsert_trx_type("Breakfast Charge", self.ACCT_DEBIT, self.ACCT_BF)
		self._upsert_trx_type("Breakfast Charge Tax/Service", self.ACCT_DEBIT, self.ACCT_SC)
		self._upsert_trx_type(self.TRX_COMM, self.ACCT_DEBIT, self.ACCT_COMM)

		self._seed_tax(self.TAX_21, [(10.0, self.ACCT_SC), (10.0, self.ACCT_PB1)])
		self._seed_tax(self.TAX_10, [(10.0, self.ACCT_SC)])
		self._seed_tax(self.TAX_ZERO_LAST, [(10.0, self.ACCT_SC), (0.0, self.ACCT_PB1)])

		self._seed_rate(self.RATE_RO, 450000, 0, self.TAX_21, self.TAX_21)
		self._seed_rate(self.RATE_BF, 450000, 80000, self.TAX_21, self.TAX_21)
		self._seed_rate(self.RATE_BF_DIFFTAX, 450000, 80000, self.TAX_21, self.TAX_10)
		self._seed_rate(self.RATE_UPGRADE, 605000, 0, self.TAX_21, self.TAX_21)

		self._set_settings([self.CH_WALKIN], 200000, self.TAX_10)
		self._set_audit_date(datetime.date.today())
		frappe.db.commit()

	def _set_audit_date(self, audit_date):
		log_doc = frappe.new_doc("Inn Audit Log")
		log_doc.audit_date = audit_date
		log_doc.insert(ignore_permissions=True)
		self._created_audit_logs.append(log_doc.name)
		frappe.db.commit()
		return log_doc

	def _make_stay(self, channel, room_rate, actual_rate, room_id=None, arrival_offset=-1, departure_offset=3):
		today = datetime.date.today()
		room_id = room_id or self.ROOM_1
		start = add_days(today, arrival_offset)
		end = add_days(today, departure_offset)

		rsv = frappe.new_doc("Inn Reservation")
		rsv.flags.ignore_links = True
		rsv.naming_series = "RSV-"
		rsv.status = "In House"
		rsv.customer_id = self.CUSTOMER
		rsv.type = "INDIVIDUAL"
		rsv.channel = channel
		rsv.expected_arrival = start
		rsv.expected_departure = end
		rsv.arrival = datetime.datetime.combine(start, datetime.time(14, 0, 0))
		rsv.departure = datetime.datetime.combine(end, datetime.time(12, 0, 0))
		rsv.room_type = self.ROOM_TYPE
		rsv.bed_type = self.BED_TYPE
		rsv.room_id = room_id
		rsv.actual_room_id = room_id
		rsv.room_rate = room_rate
		rsv.init_actual_room_rate = actual_rate
		rsv.actual_room_rate = actual_rate
		rsv.insert(ignore_permissions=True)
		self._created_rsvs.append(rsv.name)

		folio = frappe.new_doc("Inn Folio")
		folio.flags.ignore_links = True
		folio.type = "Guest"
		folio.status = "Open"
		folio.reservation_id = rsv.name
		folio.customer_id = self.CUSTOMER
		folio.open = start
		folio.close = end
		folio.insert(ignore_permissions=True)
		self._created_folios.append(folio.name)

		frappe.db.sql(
			"""insert into `tabInn Room Booking`
			   (name, creation, modified, modified_by, owner, docstatus, idx,
			    start, end, room_id, room_availability, reference_type, reference_name, status)
			   values (%s, now(), now(), 'Administrator', 'Administrator', 0, 0,
			           %s, %s, %s, 'Room Sold', 'Inn Reservation', %s, 'Stayed')""",
			(frappe.generate_hash(length=10), start, end, room_id, rsv.name),
		)
		frappe.db.commit()
		return rsv, folio

	def _make_rcp(self, stays, audit_date=None):
		rcp = frappe.new_doc("Inn Room Charge Posting")
		rcp.flags.ignore_links = True
		rcp.status = "Open"
		rcp.audit_date = audit_date or datetime.date.today()
		for rsv, folio in stays:
			rsv.reload()
			rcp.append(
				"tobe_posted",
				{
					"reservation_id": rsv.name,
					"folio_id": folio.name,
					"room_id": rsv.actual_room_id,
					"customer_id": rsv.customer_id,
					"room_rate_id": rsv.room_rate,
					"actual_room_rate": rsv.actual_room_rate,
				},
			)
		rcp.insert(ignore_permissions=True)
		self._created_rcps.append(rcp.name)
		frappe.db.commit()
		return rcp

	def _folio_trxs(self, folio_name):
		return frappe.get_all(
			"Inn Folio Transaction",
			filters={"parent": folio_name, "is_void": 0},
			fields=["name", "transaction_type", "amount", "credit_account", "actual_room_rate", "ftb_id"],
			order_by="creation asc, idx asc",
		)

	# ------------------------------------------------------------------ tests
	def test_normal_21_percent_post_all_and_individual_match_and_snapshot(self):
		"""Normal 21% stay (with breakfast): both posters produce 0 drift, complete bundles, and snapshots."""
		rsv_a, folio_a = self._make_stay(self.CH_OTA, self.RATE_BF, 450000, room_id=self.ROOM_1)
		rsv_b, folio_b = self._make_stay(self.CH_OTA, self.RATE_BF, 450000, room_id=self.ROOM_2)

		rcp_all = self._make_rcp([(rsv_a, folio_a)])
		post_room_charges(rcp_all.name, json.dumps([row.as_dict() for row in rcp_all.tobe_posted], default=str))

		rcp_ind = self._make_rcp([(rsv_b, folio_b)])
		post_individual_room_charges(rcp_ind.name, json.dumps([rcp_ind.tobe_posted[0].name]))

		for rsv, folio, rcp in ((rsv_a, folio_a, rcp_all), (rsv_b, folio_b, rcp_ind)):
			trxs = self._folio_trxs(folio.name)
			rc_rows = [t for t in trxs if t.transaction_type == "Room Charge"]
			bf_rows = [t for t in trxs if t.transaction_type == "Breakfast Charge"]
			room_tax_rows = [t for t in trxs if t.transaction_type == "Room Charge Tax/Service"]
			bf_tax_rows = [t for t in trxs if t.transaction_type == "Breakfast Charge Tax/Service"]

			self.assertEqual(len(rc_rows), 1)
			self.assertEqual(len(bf_rows), 1)
			self.assertEqual(len(room_tax_rows), 2)
			self.assertEqual(len(bf_tax_rows), 2)
			# Zero drift between Inn Reservation and posted Room Charge / Breakfast Charge
			self.assertEqual(rc_rows[0].amount, rsv.nett_actual_room_rate)
			self.assertEqual(bf_rows[0].amount, rsv.nett_actual_breakfast_rate)
			self.assertEqual(sum(t.amount for t in trxs), 450000.0)

			# Regression for post_room_charges:475-495: bundle detail includes ALL tax rows
			bundle = frappe.get_doc("Inn Folio Transaction Bundle", rc_rows[0].ftb_id)
			bundle_ids = {d.transaction_id for d in bundle.transaction_detail}
			self.assertEqual(bundle_ids, {t.name for t in trxs})

			# Verify 4 snapshot fields on Inn Room Charge Posted
			rcp.reload()
			self.assertEqual(len(rcp.tobe_posted), 0)
			self.assertEqual(len(rcp.already_posted), 1)
			snap = rcp.already_posted[0]
			self.assertEqual(snap.actual_room_rate_tax, self.TAX_21)
			self.assertEqual(snap.nett_actual_room_rate, rc_rows[0].amount)
			self.assertEqual(snap.nett_actual_breakfast_rate, bf_rows[0].amount)
			self.assertEqual(snap.is_exclude_tax, 0)

	def test_cause1_walk_in_exclude_tax_zero_drift_and_snapshot(self):
		"""Cause 1a (Bandung F-30316 / RSV-30253): Walk In 450,000 posts 409,090 + 1 SC row 40,910."""
		rsv, folio = self._make_stay(self.CH_WALKIN, self.RATE_RO, 450000)
		self.assertEqual(rsv.actual_room_rate_tax, self.TAX_10)
		self.assertEqual(rsv.nett_actual_room_rate, 409090.0)

		rcp = self._make_rcp([(rsv, folio)])
		post_room_charges(rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str))

		trxs = self._folio_trxs(folio.name)
		rc_rows = [t for t in trxs if t.transaction_type == "Room Charge"]
		tax_rows = [t for t in trxs if t.transaction_type == "Room Charge Tax/Service"]

		self.assertEqual(len(rc_rows), 1)
		self.assertEqual(rc_rows[0].amount, 409090.0)
		self.assertEqual(rc_rows[0].amount, rsv.nett_actual_room_rate)
		self.assertEqual(len(tax_rows), 1)
		self.assertEqual(tax_rows[0].amount, 40910.0)
		self.assertEqual(tax_rows[0].credit_account, self.ACCT_SC)

		rcp.reload()
		snap = rcp.already_posted[0]
		self.assertEqual(snap.actual_room_rate_tax, self.TAX_10)
		self.assertEqual(snap.nett_actual_room_rate, 409090.0)
		self.assertEqual(snap.nett_actual_breakfast_rate, 0.0)
		self.assertEqual(snap.is_exclude_tax, 1)

	def test_cause1_max_price_exclude_and_predeploy_inhouse_recompute(self):
		"""Cause 1b + pre-deploy In House row: poster recomputes even if DB still holds legacy 21%."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 200000)
		# Simulate pre-deploy In House row whose DB columns still hold legacy 21% values
		frappe.db.set_value(
			"Inn Reservation",
			rsv.name,
			{"actual_room_rate_tax": self.TAX_21, "nett_actual_room_rate": 165289.0},
		)

		rcp = self._make_rcp([(rsv, folio)])
		post_individual_room_charges(rcp.name, json.dumps([rcp.tobe_posted[0].name]))

		trxs = self._folio_trxs(folio.name)
		rc_rows = [t for t in trxs if t.transaction_type == "Room Charge"]
		tax_rows = [t for t in trxs if t.transaction_type == "Room Charge Tax/Service"]

		self.assertEqual(rc_rows[0].amount, 181818.0)
		self.assertEqual(len(tax_rows), 1)
		self.assertEqual(tax_rows[0].amount, 18182.0)

		rcp.reload()
		snap = rcp.already_posted[0]
		self.assertEqual(snap.actual_room_rate_tax, self.TAX_10)
		self.assertEqual(snap.nett_actual_room_rate, 181818.0)
		self.assertEqual(snap.is_exclude_tax, 1)

	def test_cause2_mid_stay_room_move_rate_change_preserves_night1_snapshot(self):
		"""Cause 2a: Mid-stay Inn Move Room rate change updates reservation; Night 1 snapshot stays frozen."""
		day1 = add_days(datetime.date.today(), -1)
		day2 = datetime.date.today()
		self._set_audit_date(day1)

		rsv, folio = self._make_stay(self.CH_WALKIN, self.RATE_RO, 450000, room_id=self.ROOM_1)
		rcp1 = self._make_rcp([(rsv, folio)], audit_date=day1)
		post_room_charges(rcp1.name, json.dumps([row.as_dict() for row in rcp1.tobe_posted], default=str))

		# Mid-stay move with rate change to 605,000 on Walk-In (still excluded -> 10% -> 550,000 nett)
		self._set_audit_date(day2)
		create_move_room_by_reservation(
			reservation_id=rsv.name,
			mv_room_type=self.ROOM_TYPE,
			mv_bed_type=self.BED_TYPE,
			mv_room_id=self.ROOM_2,
			mv_reason="Guest upgrade",
			mv_change_rate=1,
			mv_room_rate=self.RATE_UPGRADE,
			mv_actual_room_rate=605000,
		)

		rsv.reload()
		self.assertEqual(rsv.actual_room_rate, 605000.0)
		self.assertEqual(rsv.actual_room_rate_tax, self.TAX_10)
		self.assertEqual(rsv.nett_actual_room_rate, 550000.0)

		rcp2 = self._make_rcp([(rsv, folio)], audit_date=day2)
		post_room_charges(rcp2.name, json.dumps([row.as_dict() for row in rcp2.tobe_posted], default=str))

		# Night 1 snapshot is untouched (450,000 / 409,090 / 10%); Night 2 is 605,000 / 550,000 / 10%
		rcp1.reload()
		rcp2.reload()
		snap1 = rcp1.already_posted[0]
		snap2 = rcp2.already_posted[0]
		self.assertEqual(snap1.actual_room_rate, 450000.0)
		self.assertEqual(snap1.nett_actual_room_rate, 409090.0)
		self.assertEqual(snap1.actual_room_rate_tax, self.TAX_10)
		self.assertEqual(snap1.is_exclude_tax, 1)

		self.assertEqual(snap2.actual_room_rate, 605000.0)
		self.assertEqual(snap2.nett_actual_room_rate, 550000.0)
		self.assertEqual(snap2.actual_room_rate_tax, self.TAX_10)
		self.assertEqual(snap2.is_exclude_tax, 1)

	def test_cause2_inhouse_edit_preserves_prior_night_snapshot(self):
		"""Cause 2b: In-House channel & rate edit changes Night 2 without altering Night 1 snapshot."""
		day1 = add_days(datetime.date.today(), -1)
		day2 = datetime.date.today()
		self._set_audit_date(day1)

		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 450000)
		rcp1 = self._make_rcp([(rsv, folio)], audit_date=day1)
		post_room_charges(rcp1.name, json.dumps([row.as_dict() for row in rcp1.tobe_posted], default=str))

		# Edit In-House reservation: switch to Walk In + lower rate 330,000
		rsv.channel = self.CH_WALKIN
		rsv.actual_room_rate = 330000
		rsv.flags.ignore_links = True
		rsv.save(ignore_permissions=True)
		self.assertEqual(rsv.actual_room_rate_tax, self.TAX_10)
		self.assertEqual(rsv.nett_actual_room_rate, 300000.0)

		self._set_audit_date(day2)
		rcp2 = self._make_rcp([(rsv, folio)], audit_date=day2)
		post_room_charges(rcp2.name, json.dumps([row.as_dict() for row in rcp2.tobe_posted], default=str))

		rcp1.reload()
		rcp2.reload()
		self.assertEqual(rcp1.already_posted[0].actual_room_rate_tax, self.TAX_21)
		self.assertEqual(rcp1.already_posted[0].nett_actual_room_rate, 371900.0)
		self.assertEqual(rcp1.already_posted[0].is_exclude_tax, 0)

		self.assertEqual(rcp2.already_posted[0].actual_room_rate_tax, self.TAX_10)
		self.assertEqual(rcp2.already_posted[0].nett_actual_room_rate, 300000.0)
		self.assertEqual(rcp2.already_posted[0].is_exclude_tax, 1)

	def test_cause3_commission_channel_distinct_taxes_zero_drift(self):
		"""Cause 3 + inn_room_rate.py:93: commission channel posts exact floored nett & distinct BF tax."""
		rsv, folio = self._make_stay(self.CH_COMM, self.RATE_BF_DIFFTAX, 450000)
		self.assertEqual(rsv.nett_actual_room_rate, 259917.0)
		self.assertEqual(rsv.nett_actual_breakfast_rate, 61818.0)

		rcp = self._make_rcp([(rsv, folio)])
		post_room_charges(rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str))

		trxs = self._folio_trxs(folio.name)
		rc_rows = [t for t in trxs if t.transaction_type == "Room Charge"]
		bf_rows = [t for t in trxs if t.transaction_type == "Breakfast Charge"]
		bf_tax_rows = [t for t in trxs if t.transaction_type == "Breakfast Charge Tax/Service"]
		comm_rows = [t for t in trxs if t.transaction_type == self.TRX_COMM]

		self.assertEqual(rc_rows[0].amount, 259917.0)
		self.assertEqual(bf_rows[0].amount, 61818.0)
		# Breakfast uses TAX_10 (1 row), NOT TAX_21 (2 rows)
		self.assertEqual(len(bf_tax_rows), 1)
		self.assertEqual(len(comm_rows), 2)
		self.assertEqual(sum(t.amount for t in trxs), 450000.0)

		rcp.reload()
		snap = rcp.already_posted[0]
		self.assertEqual(snap.nett_actual_room_rate, 259917.0)
		self.assertEqual(snap.nett_actual_breakfast_rate, 61818.0)
		self.assertEqual(snap.is_exclude_tax, 0)

	def test_rsv_22984_stale_db_nett_recomputed_safely_at_posting(self):
		"""RSV-22984 (Bandung May 2026): 100x stale nett in DB is recomputed cleanly at posting."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 335884.5)
		# Inject exact RSV-22984 corruption directly into DB bypassing validate()
		frappe.db.set_value("Inn Reservation", rsv.name, "nett_actual_room_rate", 27759049.0)

		rcp = self._make_rcp([(rsv, folio)])
		post_room_charges(rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str))

		trxs = self._folio_trxs(folio.name)
		rc_rows = [t for t in trxs if t.transaction_type == "Room Charge"]
		tax_rows = [t for t in trxs if t.transaction_type == "Room Charge Tax/Service"]

		self.assertEqual(rc_rows[0].amount, 277590.0)
		self.assertGreater(rc_rows[0].amount, 0)
		self.assertEqual(sum(t.amount for t in tax_rows), 58294.0)  # 27,759 SC + 30,535 PB1
		self.assertEqual(sum(t.amount for t in trxs), 335884.0)

	def test_rounding_plug_guard_blocks_rsv_22984_positive_excess(self):
		"""Mandatory > 10 IDR guard blocks RSV-22984 pattern (+33.25M excess -> negative Room Charge)."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 335884.5)
		rcp = self._make_rcp([(rsv, folio)])

		with patch.object(
			rcp_mod,
			"compute_effective_rate_breakdown",
			return_value=(self.TAX_21, 27759049.0, self.TAX_21, 0.0, False),
		):
			with self.assertRaises(frappe.ValidationError) as ctx:
				post_room_charges(
					rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
				)
			frappe.db.rollback()

		self.assertIn("exceeds maximum allowed {0} IDR".format(ROUNDING_PLUG_MAX_DIFFERENCE), str(ctx.exception))
		# Nothing committed to folio after rollback
		self.assertEqual(len(self._folio_trxs(folio.name)), 0)

	def test_rounding_plug_guard_blocks_pb1_dump_negative_shortfall(self):
		"""Mandatory > 10 IDR guard blocks Bandung Jan-2025 Tiket.com pattern (dumping shortfall into PB1)."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 311006)
		rcp = self._make_rcp([(rsv, folio)])

		# Stale low nett 123,968 against gross 311,006 -> accumulated ~150,001 -> difference ~-161,005
		with patch.object(
			rcp_mod,
			"compute_effective_rate_breakdown",
			return_value=(self.TAX_21, 123968.0, self.TAX_21, 0.0, False),
		):
			with self.assertRaises(frappe.ValidationError) as ctx:
				post_individual_room_charges(rcp.name, json.dumps([rcp.tobe_posted[0].name]))
			frappe.db.rollback()

		self.assertIn("exceeds maximum allowed {0} IDR".format(ROUNDING_PLUG_MAX_DIFFERENCE), str(ctx.exception))
		self.assertEqual(len(self._folio_trxs(folio.name)), 0)

	def test_rounding_plug_guard_boundary_10_allowed_11_rejected(self):
		"""Boundary check: abs(difference) == 10 is allowed; abs(difference) == 11 raises ValidationError."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 450000)

		trx = frappe.new_doc("Inn Folio Transaction")
		trx.flag = "Debit"
		trx.is_void = 0
		trx.idx = 1
		trx.transaction_type = "Room Charge"
		trx.amount = 371900.0
		trx.debit_account = self.ACCT_DEBIT
		trx.credit_account = self.ACCT_ROOM
		trx.remark = "Boundary test"
		trx.parent = folio.name
		trx.parenttype = "Inn Folio"
		trx.parentfield = "folio_transaction"
		trx.insert(ignore_permissions=True)

		# +10 IDR excess is permitted and decrements Room Charge by 10
		_apply_rounding_plug(rsv, trx, None, "", 450010.0, self.TAX_21)
		trx.reload()
		self.assertEqual(trx.amount, 371890.0)

		# +11 IDR excess is rejected
		with self.assertRaises(frappe.ValidationError):
			_apply_rounding_plug(rsv, trx, None, "", 450011.0, self.TAX_21)

		# -11 IDR shortfall is rejected
		with self.assertRaises(frappe.ValidationError):
			_apply_rounding_plug(rsv, trx, None, "", 449989.0, self.TAX_21)

	def test_exclude_tax_zero_rate_last_row_does_not_crash_post_room_charges(self):
		"""Regression for post_room_charges:443 (missing .inn_tax_breakdown on [-2])."""
		self._set_settings([self.CH_WALKIN], 200000, self.TAX_ZERO_LAST)
		self.assertEqual(rcp_mod._get_rounding_tax_account(self.TAX_ZERO_LAST), self.ACCT_SC)
		self.assertEqual(rcp_mod._get_rounding_tax_account(self.TAX_21), self.ACCT_PB1)
		self.assertEqual(rcp_mod._get_rounding_tax_account(self.TAX_10), self.ACCT_SC)
		self.assertIsNone(rcp_mod._get_rounding_tax_account(None))

		rsv, folio = self._make_stay(self.CH_WALKIN, self.RATE_RO, 450000)
		rcp = self._make_rcp([(rsv, folio)])
		post_room_charges(rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str))

		trxs = self._folio_trxs(folio.name)
		rc_rows = [t for t in trxs if t.transaction_type == "Room Charge"]
		tax_rows = [t for t in trxs if t.transaction_type == "Room Charge Tax/Service"]
		self.assertEqual(rc_rows[0].amount, 409090.0)
		self.assertEqual(len(tax_rows), 1)
		self.assertEqual(tax_rows[0].amount, 40910.0)
		self.assertEqual(tax_rows[0].credit_account, self.ACCT_SC)

		rcp.reload()
		self.assertEqual(rcp.already_posted[0].actual_room_rate_tax, self.TAX_ZERO_LAST)
		self.assertEqual(rcp.already_posted[0].is_exclude_tax, 1)

	def test_non_positive_nett_room_rate_rejected_cleanly(self):
		"""If actual_room_rate <= breakfast rate, posting aborts with ValidationError instead of ValueError."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_BF, 50000)
		rcp = self._make_rcp([(rsv, folio)])
		with self.assertRaises(frappe.ValidationError):
			post_room_charges(rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str))
		frappe.db.rollback()
		self.assertEqual(len(self._folio_trxs(folio.name)), 0)
