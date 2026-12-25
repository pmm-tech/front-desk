# -*- coding: utf-8 -*-
# Copyright (c) 2020, Core Initiative and Contributors
# See license.txt
from __future__ import unicode_literals

import datetime
import json
import math
import threading
import traceback
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import add_days, getdate

from inn.inn_hotels.doctype.inn_move_room.inn_move_room import create_move_room_by_reservation
from inn.inn_hotels.doctype.inn_room_charge_posting import inn_room_charge_posting as rcp_mod
from inn.inn_hotels.doctype.inn_room_charge_posting.inn_room_charge_posting import (
	ROUNDING_PLUG_MAX_DIFFERENCE,
	_apply_rounding_plug,
	post_individual_room_charges,
	post_room_charges,
)
from inn.inn_hotels.doctype.inn_room_rate.inn_room_rate import (
	calculate_total_amount,
	compute_effective_rate_breakdown,
	get_actual_room_rate_breakdown,
)
from inn.inn_hotels.doctype.inn_tax.inn_tax import calculate_inn_tax_and_charges


class TestInnRoomChargePosting(unittest.TestCase):
	"""End-to-end tests for front-desk#163 Causes 1, 2, 3, RSV-22984, and poster deduplication."""

	TAX_21 = "_T163P-Tax21"
	TAX_10 = "_T163P-Tax10"
	TAX_ZERO_LAST = "_T163P-TaxZeroLast"
	CH_OTA = "_T163P-Traveloka"
	CH_WALKIN = "_T163P-WalkIn"
	CH_COMM = "_T163P-Commission"
	CH_FLAT = "_T163P-FlatCommission"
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
		self._created_users = []
		self._created_roles = []
		self._created_custom_perms = []
		self._clean()
		self._seed()

	def tearDown(self):
		frappe.set_user("Administrator")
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
		for user_id in list(self._created_users):
			frappe.db.sql("delete from `tabHas Role` where parent = %s", user_id)
			frappe.db.sql("delete from `tabUser Permission` where user = %s", user_id)
			frappe.db.sql("delete from `tabUser` where name = %s", user_id)
		self._created_users = []
		for perm_id in list(self._created_custom_perms):
			frappe.db.sql("delete from `tabCustom DocPerm` where name = %s", perm_id)
		self._created_custom_perms = []
		for role_id in list(self._created_roles):
			frappe.db.sql("delete from `tabHas Role` where role = %s", role_id)
			frappe.db.sql("delete from `tabRole` where name = %s", role_id)
		self._created_roles = []
		frappe.db.sql(
			"delete from `tabCustom DocPerm` where parent = 'Inn Room Charge Posting' and role = %s",
			"_T163P-PostingWriter",
		)
		frappe.db.sql("delete from `tabHas Role` where role = %s", "_T163P-PostingWriter")
		frappe.db.sql("delete from `tabRole` where name = %s", "_T163P-PostingWriter")
		frappe.clear_cache(doctype="Inn Room Charge Posting")

		frappe.db.sql("delete from `tabInn Folio` where customer_id = %s", self.CUSTOMER)
		frappe.db.sql("delete from `tabInn Reservation` where customer_id = %s", self.CUSTOMER)
		frappe.db.sql("delete from `tabInn Room Charge Posted` where customer_id = %s", self.CUSTOMER)
		frappe.db.sql("delete from `tabInn Room Charge To Be Posted` where customer_id = %s", self.CUSTOMER)
		frappe.db.sql(
			"delete from `tabError Log` where method like 'Room Charge %Guard: %' "
			"or method like 'Room Charge Posting Skipped: %'"
		)

		for name in (self.RATE_RO, self.RATE_BF, self.RATE_BF_DIFFTAX, self.RATE_UPGRADE):
			frappe.db.sql("delete from `tabInn Room Rate` where name = %s", name)
		for name in (self.TAX_21, self.TAX_10, self.TAX_ZERO_LAST):
			frappe.db.sql("delete from `tabInn Tax Breakdown` where parent = %s", name)
			frappe.db.sql("delete from `tabInn Tax` where name = %s", name)
		for name in (self.CH_OTA, self.CH_WALKIN, self.CH_COMM, self.CH_FLAT):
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

	def _make_user(self, email, roles):
		if frappe.db.exists("User", email):
			frappe.db.sql("delete from `tabHas Role` where parent = %s", email)
			frappe.db.sql("delete from `tabUser Permission` where user = %s", email)
			frappe.db.sql("delete from `tabUser` where name = %s", email)
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"enabled": 1,
				"user_type": "System User",
				"roles": [{"role": role} for role in roles],
			}
		)
		user.flags.ignore_permissions = True
		user.insert(ignore_permissions=True)
		frappe.db.commit()
		self._created_users.append(user.name)
		return user.name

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
		self.assertEqual(rcp1.already_posted[0].nett_actual_room_rate, 371899.0)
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

	def _fake_compute_by_actual(self, bad_actual, bad_return):
		real_compute = rcp_mod.compute_effective_rate_breakdown

		def fake_compute(room_rate_id, actual_room_rate, channel=None, apply_exclude_tax=True):
			if float(actual_room_rate) == float(bad_actual):
				return bad_return
			return real_compute(
				room_rate_id=room_rate_id,
				actual_room_rate=actual_room_rate,
				channel=channel,
				apply_exclude_tax=apply_exclude_tax,
			)

		return fake_compute

	def test_rounding_plug_guard_trip_skips_only_affected_and_posts_rest(self):
		"""A >10 IDR plug-guard trip skips only its reservation/night, logs it, and posts the batch."""
		bad_rsv, bad_folio = self._make_stay(
			self.CH_OTA, self.RATE_RO, 335884.5, room_id=self.ROOM_1
		)
		good_rsv, good_folio = self._make_stay(
			self.CH_OTA, self.RATE_RO, 450000, room_id=self.ROOM_2
		)
		bad_rsv.reload()
		good_rsv.reload()
		rcp = self._make_rcp([(bad_rsv, bad_folio), (good_rsv, good_folio)])
		bundles_before = frappe.db.count("Inn Folio Transaction Bundle")

		with patch.object(
			rcp_mod,
			"compute_effective_rate_breakdown",
			side_effect=self._fake_compute_by_actual(
				335884.5, (self.TAX_21, 27759049.0, self.TAX_21, 0.0, False)
			),
		):
			result = post_room_charges(
				rcp.name,
				json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str),
			)

		self.assertIn("<b>Skipped</b>", result)
		self.assertIn(bad_rsv.name, result)
		self.assertIn(
			"exceeds maximum allowed {0} IDR".format(ROUNDING_PLUG_MAX_DIFFERENCE), result
		)

		# Good reservation posted normally; bad reservation left with zero side effects.
		good_trxs = self._folio_trxs(good_folio.name)
		self.assertEqual(len(good_trxs), 3)
		self.assertEqual(sum(t.amount for t in good_trxs), 450000.0)
		good_rc = [t for t in good_trxs if t.transaction_type == "Room Charge"][0]
		self.assertEqual(good_rc.amount, 371899.0)
		self.assertEqual(len(self._folio_trxs(bad_folio.name)), 0)
		self.assertEqual(frappe.db.count("Inn Folio Transaction Bundle"), bundles_before + 1)

		rcp.reload()
		self.assertEqual(len(rcp.already_posted), 1)
		self.assertEqual(rcp.already_posted[0].reservation_id, good_rsv.name)
		self.assertEqual(len(rcp.tobe_posted), 1)
		self.assertEqual(rcp.tobe_posted[0].reservation_id, bad_rsv.name)

		errors = frappe.get_all(
			"Error Log",
			filters={"method": "Room Charge Rounding Plug Guard: {0}".format(bad_rsv.name)},
			fields=["name", "error", "reference_doctype", "reference_name"],
		)
		self.assertEqual(len(errors), 1)
		self.assertEqual(errors[0].reference_doctype, "Inn Reservation")
		self.assertEqual(errors[0].reference_name, bad_rsv.name)
		self.assertIn(bad_rsv.name, errors[0].error)
		self.assertIn(self.ROOM_1, errors[0].error)
		self.assertIn("exceeds maximum allowed", errors[0].error)
		self.assertIn(str(rcp.audit_date), errors[0].error)

	def test_rounding_plug_guard_pb1_shortfall_skips_only_affected_individual(self):
		"""Negative shortfall guard skips only the bad item in post_individual and posts the rest."""
		bad_rsv, bad_folio = self._make_stay(
			self.CH_OTA, self.RATE_RO, 311006, room_id=self.ROOM_1
		)
		good_rsv, good_folio = self._make_stay(
			self.CH_OTA, self.RATE_RO, 450000, room_id=self.ROOM_2
		)
		bad_rsv.reload()
		good_rsv.reload()
		rcp = self._make_rcp([(bad_rsv, bad_folio), (good_rsv, good_folio)])
		rows_by_reservation = {row.reservation_id: row.name for row in rcp.tobe_posted}
		item_names = [
			rows_by_reservation[bad_rsv.name],
			rows_by_reservation[good_rsv.name],
		]

		with patch.object(
			rcp_mod,
			"compute_effective_rate_breakdown",
			side_effect=self._fake_compute_by_actual(
				311006, (self.TAX_21, 123968.0, self.TAX_21, 0.0, False)
			),
		):
			result = post_individual_room_charges(rcp.name, json.dumps(item_names))

		self.assertIn("<b>Skipped</b>", result)
		self.assertIn(bad_rsv.name, result)
		self.assertIn(
			"exceeds maximum allowed {0} IDR".format(ROUNDING_PLUG_MAX_DIFFERENCE), result
		)
		self.assertEqual(len(self._folio_trxs(bad_folio.name)), 0)
		good_trxs = self._folio_trxs(good_folio.name)
		self.assertEqual(sum(t.amount for t in good_trxs), 450000.0)

		rcp.reload()
		self.assertEqual(len(rcp.already_posted), 1)
		self.assertEqual(rcp.already_posted[0].reservation_id, good_rsv.name)
		self.assertEqual(len(rcp.tobe_posted), 1)
		self.assertEqual(rcp.tobe_posted[0].reservation_id, bad_rsv.name)

		errors = frappe.get_all(
			"Error Log",
			filters={"method": "Room Charge Rounding Plug Guard: {0}".format(bad_rsv.name)},
			fields=["name", "error", "reference_name"],
		)
		self.assertEqual(len(errors), 1)
		self.assertEqual(errors[0].reference_name, bad_rsv.name)
		self.assertIn("123968", errors[0].error)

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

	def test_non_positive_nett_room_rate_skipped_cleanly_and_posts_rest(self):
		"""Non-positive nett room rate skips only that reservation, logs Error Log, posts rest."""
		bad_rsv, bad_folio = self._make_stay(
			self.CH_OTA, self.RATE_BF, 50000, room_id=self.ROOM_1
		)
		good_rsv, good_folio = self._make_stay(
			self.CH_OTA, self.RATE_RO, 450000, room_id=self.ROOM_2
		)
		bad_rsv.reload()
		good_rsv.reload()
		rcp = self._make_rcp([(bad_rsv, bad_folio), (good_rsv, good_folio)])
		result = post_room_charges(
			rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		)

		self.assertIn("<b>Skipped</b>", result)
		self.assertIn(bad_rsv.name, result)
		self.assertIn("non-positive", result)
		self.assertEqual(len(self._folio_trxs(bad_folio.name)), 0)
		good_trxs = self._folio_trxs(good_folio.name)
		self.assertEqual(sum(t.amount for t in good_trxs), 450000.0)

		rcp.reload()
		self.assertEqual(len(rcp.already_posted), 1)
		self.assertEqual(rcp.already_posted[0].reservation_id, good_rsv.name)
		self.assertEqual(len(rcp.tobe_posted), 1)
		self.assertEqual(rcp.tobe_posted[0].reservation_id, bad_rsv.name)

		errors = frappe.get_all(
			"Error Log",
			filters={"method": "Room Charge Posting Guard: {0}".format(bad_rsv.name)},
			fields=["name", "error", "reference_name"],
		)
		self.assertEqual(len(errors), 1)
		self.assertEqual(errors[0].reference_name, bad_rsv.name)
		self.assertIn("non-positive", errors[0].error)

	def test_batch_payload_replay_is_idempotent(self):
		"""Replaying the same batch payload posts nothing twice (same reservation/room/audit date/type)."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 450000)
		rcp1 = self._make_rcp([(rsv, folio)])
		payload = json.dumps([row.as_dict() for row in rcp1.tobe_posted], default=str)

		post_room_charges(rcp1.name, payload)
		trxs_after_first = self._folio_trxs(folio.name)
		bundles_after_first = frappe.db.count("Inn Folio Transaction Bundle")
		self.assertEqual(len(trxs_after_first), 3)
		self.assertEqual(sum(t.amount for t in trxs_after_first), 450000.0)

		# 1) Replay same payload against the same posting doc.
		result = post_room_charges(rcp1.name, payload)
		self.assertIn("<b>Skipped</b>", result)
		self.assertIn("already posted", result)
		self.assertEqual(len(self._folio_trxs(folio.name)), len(trxs_after_first))
		self.assertEqual(frappe.db.count("Inn Folio Transaction Bundle"), bundles_after_first)
		rcp1.reload()
		self.assertEqual(len(rcp1.already_posted), 1)
		self.assertEqual(len(rcp1.tobe_posted), 0)

		# 2) Replay through a fresh posting doc on the same audit date.
		rcp2 = self._make_rcp([(rsv, folio)])
		result2 = post_room_charges(
			rcp2.name,
			json.dumps([row.as_dict() for row in rcp2.tobe_posted], default=str),
		)
		self.assertIn("<b>Skipped</b>", result2)
		self.assertIn("already posted", result2)
		self.assertEqual(len(self._folio_trxs(folio.name)), len(trxs_after_first))
		self.assertEqual(frappe.db.count("Inn Folio Transaction Bundle"), bundles_after_first)
		rcp2.reload()
		self.assertEqual(len(rcp2.already_posted), 0)
		self.assertEqual(len(rcp2.tobe_posted), 1)

	def test_individual_replay_is_idempotent(self):
		"""Replaying post_individual with already-posted names/keys posts nothing twice."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 450000)
		rcp1 = self._make_rcp([(rsv, folio)])
		item_name = rcp1.tobe_posted[0].name

		post_individual_room_charges(rcp1.name, json.dumps([item_name]))
		trxs_after_first = self._folio_trxs(folio.name)
		bundles_after_first = frappe.db.count("Inn Folio Transaction Bundle")

		# Replay same name (to-be-posted row already removed).
		result = post_individual_room_charges(rcp1.name, json.dumps([item_name]))
		self.assertIn("<b>Skipped</b>", result)
		self.assertEqual(len(self._folio_trxs(folio.name)), len(trxs_after_first))
		self.assertEqual(frappe.db.count("Inn Folio Transaction Bundle"), bundles_after_first)

		# Replay via a new row/posting doc with the same key (row still exists but key matches).
		rcp2 = self._make_rcp([(rsv, folio)])
		result2 = post_individual_room_charges(
			rcp2.name, json.dumps([rcp2.tobe_posted[0].name])
		)
		self.assertIn("<b>Skipped</b>", result2)
		self.assertIn("already posted", result2)
		self.assertEqual(len(self._folio_trxs(folio.name)), len(trxs_after_first))
		self.assertEqual(frappe.db.count("Inn Folio Transaction Bundle"), bundles_after_first)
		rcp2.reload()
		self.assertEqual(len(rcp2.already_posted), 0)
		self.assertEqual(len(rcp2.tobe_posted), 1)

	def test_closed_posting_reposts_pending_row_after_correction(self):
		"""Skipped night can be corrected and re-posted from a Closed posting (never lost)."""
		bad_rsv, bad_folio = self._make_stay(
			self.CH_OTA, self.RATE_BF, 50000, room_id=self.ROOM_1
		)
		good_rsv, good_folio = self._make_stay(
			self.CH_OTA, self.RATE_RO, 450000, room_id=self.ROOM_2
		)
		bad_rsv.reload()
		good_rsv.reload()
		rcp = self._make_rcp([(bad_rsv, bad_folio), (good_rsv, good_folio)])

		result = post_room_charges(
			rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		)
		self.assertIn("<b>Skipped</b>", result)
		rcp.reload()
		self.assertEqual(len(rcp.tobe_posted), 1)
		self.assertEqual(rcp.tobe_posted[0].reservation_id, bad_rsv.name)
		self.assertEqual(len(self._folio_trxs(bad_folio.name)), 0)

		# Close the posting for night audit even though one row is still pending.
		rcp.status = "Closed"
		rcp.flags.ignore_links = True
		rcp.save(ignore_permissions=True)
		rcp.reload()
		self.assertEqual(rcp.status, "Closed")
		self.assertEqual(len(rcp.tobe_posted), 1)

		# Retrying before correction from the Closed posting skips again and keeps the row.
		still_bad = post_room_charges(
			rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		)
		self.assertIn("<b>Skipped</b>", still_bad)
		self.assertEqual(len(self._folio_trxs(bad_folio.name)), 0)
		rcp.reload()
		self.assertEqual(rcp.status, "Closed")
		self.assertEqual(len(rcp.tobe_posted), 1)

		# Correct the reservation/rate configuration and re-post from the Closed posting.
		bad_rsv.reload()
		bad_rsv.room_rate = self.RATE_RO
		bad_rsv.init_actual_room_rate = 450000
		bad_rsv.actual_room_rate = 450000
		bad_rsv.flags.ignore_links = True
		bad_rsv.save(ignore_permissions=True)
		bad_rsv.reload()
		self.assertEqual(bad_rsv.nett_actual_room_rate, 371899.0)

		retry_payload = json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		result2 = post_room_charges(rcp.name, retry_payload)
		self.assertNotIn("<b>Skipped</b>", result2)

		bad_trxs = self._folio_trxs(bad_folio.name)
		self.assertEqual(len(bad_trxs), 3)
		self.assertEqual(sum(t.amount for t in bad_trxs), 450000.0)
		good_trxs = self._folio_trxs(good_folio.name)
		self.assertEqual(sum(t.amount for t in good_trxs), 450000.0)

		rcp.reload()
		self.assertEqual(rcp.status, "Closed")
		self.assertEqual(len(rcp.tobe_posted), 0)
		self.assertEqual(len(rcp.already_posted), 2)
		self.assertEqual(
			{row.reservation_id for row in rcp.already_posted},
			{bad_rsv.name, good_rsv.name},
		)
		self.assertEqual(rcp.already_posted_total, 900000.0)

	def test_void_then_repost_allowed_and_void_snapshot_ignored(self):
		"""Voided folio transactions make their snapshots inactive, allowing corrected re-post."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 450000)
		rcp = self._make_rcp([(rsv, folio)])
		post_room_charges(rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str))

		old_trxs = self._folio_trxs(folio.name)
		self.assertEqual(len(old_trxs), 3)
		old_rc = [t for t in old_trxs if t.transaction_type == "Room Charge"][0]
		rcp.reload()
		old_snapshot = rcp.already_posted[0]
		self.assertEqual(old_snapshot.folio_transaction_id, old_rc.name)

		# Mark all transactions from the bundle void but leave the snapshot row in place.
		for trx in old_trxs:
			frappe.db.set_value("Inn Folio Transaction", trx.name, "is_void", 1)
		self.assertTrue(frappe.db.exists("Inn Room Charge Posted", old_snapshot.name))

		# Re-add a pending row on the same posting document and re-post (corrected retry).
		rsv.reload()
		rcp.reload()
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
		rcp.save(ignore_permissions=True)
		result = post_room_charges(
			rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		)
		self.assertNotIn("<b>Skipped</b>", result)

		active_trxs = self._folio_trxs(folio.name)
		self.assertEqual(len(active_trxs), 3)
		self.assertEqual(sum(t.amount for t in active_trxs), 450000.0)
		new_rc = [t for t in active_trxs if t.transaction_type == "Room Charge"][0]
		self.assertNotEqual(new_rc.name, old_rc.name)
		self.assertEqual(frappe.db.get_value("Inn Folio Transaction", old_rc.name, "is_void"), 1)

		rcp.reload()
		self.assertEqual(len(rcp.tobe_posted), 0)
		self.assertEqual(len(rcp.already_posted), 1)
		self.assertEqual(rcp.already_posted[0].folio_transaction_id, new_rc.name)
		self.assertEqual(rcp.already_posted_total, 450000.0)

	def test_deleted_transaction_orphan_snapshot_does_not_block_repost(self):
		"""An orphaned snapshot row (deleted folio transaction) must not block a fresh posting."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 450000)
		rcp1 = self._make_rcp([(rsv, folio)])
		post_room_charges(rcp1.name, json.dumps([row.as_dict() for row in rcp1.tobe_posted], default=str))

		old_trxs = self._folio_trxs(folio.name)
		self.assertEqual(len(old_trxs), 3)
		old_rc = [t for t in old_trxs if t.transaction_type == "Room Charge"][0]
		rcp1.reload()
		old_snapshot = rcp1.already_posted[0]
		self.assertEqual(old_snapshot.folio_transaction_id, old_rc.name)

		# Delete the old folio transaction bundle, leaving the snapshot row orphaned.
		old_ftb_id = old_trxs[0].ftb_id
		frappe.db.sql("delete from `tabInn Folio Transaction` where parent = %s", folio.name)
		frappe.db.sql("delete from `tabInn Folio Transaction Bundle Detail` where parent = %s", old_ftb_id)
		frappe.db.sql("delete from `tabInn Folio Transaction Bundle` where name = %s", old_ftb_id)
		self.assertEqual(self._folio_trxs(folio.name), [])
		self.assertTrue(frappe.db.exists("Inn Room Charge Posted", old_snapshot.name))

		# Fresh posting for the same reservation/room/audit date must be accepted.
		rcp2 = self._make_rcp([(rsv, folio)])
		result = post_room_charges(
			rcp2.name, json.dumps([row.as_dict() for row in rcp2.tobe_posted], default=str)
		)
		self.assertNotIn("<b>Skipped</b>", result)

		active_trxs = self._folio_trxs(folio.name)
		self.assertEqual(len(active_trxs), 3)
		self.assertEqual(sum(t.amount for t in active_trxs), 450000.0)
		new_rc = [t for t in active_trxs if t.transaction_type == "Room Charge"][0]
		self.assertNotEqual(new_rc.name, old_rc.name)
		rcp2.reload()
		self.assertEqual(len(rcp2.tobe_posted), 0)
		self.assertEqual(len(rcp2.already_posted), 1)
		self.assertEqual(rcp2.already_posted[0].folio_transaction_id, new_rc.name)
		self.assertEqual(rcp2.already_posted_total, 450000.0)

	def test_posting_endpoints_require_write_permission_for_read_only_roles(self):
		"""Read-only roles are denied explicitly, before taking any row lock."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 450000)
		rcp = self._make_rcp([(rsv, folio)])
		batch_payload = json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		individual_payload = json.dumps([rcp.tobe_posted[0].name])
		queries = []
		original_sql = frappe.db.sql

		def recording_sql(query, *args, **kwargs):
			queries.append(str(query))
			return original_sql(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", side_effect=recording_sql):
			for index, role in enumerate(("Accounts Manager", "Hotel Reservation User")):
				user = self._make_user(
					"_t163p-readonly-{0}@example.com".format(index), [role]
				)
				try:
					frappe.set_user(user)
					self.assertFalse(
						frappe.has_permission("Inn Room Charge Posting", "write", doc=rcp.name)
					)
					with self.assertRaises(frappe.PermissionError):
						post_room_charges(rcp.name, batch_payload)
					with self.assertRaises(frappe.PermissionError):
						post_individual_room_charges(rcp.name, individual_payload)
				finally:
					frappe.set_user("Administrator")

				self.assertEqual(self._folio_trxs(folio.name), [])
				self.assertEqual(frappe.db.count("Inn Folio Transaction Bundle"), 0)
				rcp.reload()
				self.assertEqual(len(rcp.tobe_posted), 1)
				self.assertEqual(len(rcp.already_posted), 0)

		lock_queries = [
			q
			for q in queries
			if "for update" in q.lower() or "lock in share mode" in q.lower()
		]
		posting_lock_queries = [
			q
			for q in lock_queries
			if any(
				table in q.lower()
				for table in (
					"tabinn room charge posting",
					"tabinn room charge posted",
					"tabinn room charge to be posted",
					"tabinn folio",
				)
			)
		]
		self.assertEqual(
			posting_lock_queries,
			[],
			msg="read-only role must be denied before the posting row lock: {0}".format(
				posting_lock_queries
			),
		)

	def test_posting_endpoints_allow_stock_frontdesk_posting_roles(self):
		"""The stock front-office role combination with write on the posting can post."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 450000)
		rcp = self._make_rcp([(rsv, folio)])
		payload = json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		user = self._make_user(
			"_t163p-stock-frontdesk@example.com", ["Hotel Manager", "Hotel Reservation User"]
		)
		try:
			frappe.set_user(user)
			self.assertTrue(
				frappe.has_permission("Inn Room Charge Posting", "write", doc=rcp.name)
			)
			result = post_room_charges(rcp.name, payload)
		finally:
			frappe.set_user("Administrator")

		self.assertNotIn("<b>Skipped</b>", result)
		trxs = self._folio_trxs(folio.name)
		self.assertEqual(len(trxs), 3)
		self.assertEqual(sum(t.amount for t in trxs), 450000.0)
		rcp.reload()
		self.assertEqual(len(rcp.tobe_posted), 0)
		self.assertEqual(len(rcp.already_posted), 1)

	def test_posting_endpoints_allow_write_only_posting_role_post_and_retry(self):
		"""A user with write (but not create) on the posting can post and retry."""
		user = self._make_write_only_posting_user("_t163p-write-only@example.com")
		rsv1, folio1 = self._make_stay(
			self.CH_OTA, self.RATE_RO, 450000, room_id=self.ROOM_1
		)
		rsv2, folio2 = self._make_stay(
			self.CH_OTA, self.RATE_RO, 450000, room_id=self.ROOM_2
		)
		rcp = self._make_rcp([(rsv1, folio1), (rsv2, folio2)])
		rows = {row.reservation_id: row.name for row in rcp.tobe_posted}
		try:
			frappe.set_user(user)
			self.assertTrue(
				frappe.has_permission("Inn Room Charge Posting", "write", doc=rcp.name)
			)
			self.assertFalse(
				frappe.has_permission("Inn Room Charge Posting", "create", doc=rcp.name)
			)
			post_result = post_individual_room_charges(
				rcp.name, json.dumps([rows[rsv1.name]])
			)
		finally:
			frappe.set_user("Administrator")
		self.assertNotIn("<b>Skipped</b>", post_result)
		rcp.reload()
		self.assertEqual(len(rcp.already_posted), 1)
		self.assertEqual(len(rcp.tobe_posted), 1)
		self.assertEqual(len(self._folio_trxs(folio1.name)), 3)

		# Retry the remaining pending row on a Closed posting with the same write-only user.
		rcp.status = "Closed"
		rcp.flags.ignore_links = True
		rcp.save(ignore_permissions=True)
		frappe.db.commit()
		rcp.reload()
		pending_payload = json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		try:
			frappe.set_user(user)
			retry_result = post_room_charges(rcp.name, pending_payload)
		finally:
			frappe.set_user("Administrator")
		self.assertNotIn("<b>Skipped</b>", retry_result)
		rcp.reload()
		self.assertEqual(rcp.status, "Closed")
		self.assertEqual(len(rcp.already_posted), 2)
		self.assertEqual(len(rcp.tobe_posted), 0)
		self.assertEqual(rcp.already_posted_total, 900000.0)
		trxs = self._folio_trxs(folio2.name)
		self.assertEqual(len(trxs), 3)
		self.assertEqual(sum(t.amount for t in trxs), 450000.0)

	def test_posting_batch_takes_single_posting_lock_first_and_no_other_locks(self):
		"""Permission is checked first, then exactly one explicit lock: the posting row."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 450000)
		rcp = self._make_rcp([(rsv, folio)])
		payload = json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		queries = []
		original_sql = frappe.db.sql

		def recording_sql(query, *args, **kwargs):
			queries.append(str(query))
			return original_sql(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", side_effect=recording_sql):
			post_room_charges(rcp.name, payload)

		lock_queries = [
			q
			for q in queries
			if "for update" in q.lower() or "lock in share mode" in q.lower()
		]
		# Permission loads the posting doc without a lock first; the first lock
		# taken by the batch is still the single posting-row lock.
		self.assertTrue(queries)
		self.assertIn("tabinn room charge posting", queries[0].lower())
		self.assertNotIn("for update", queries[0].lower())
		self.assertTrue(lock_queries)
		self.assertIn("tabinn room charge posting", lock_queries[0].lower())
		self.assertIn("for update", lock_queries[0].lower())
		self.assertTrue(
			any("tabinn room charge posting" in q.lower() for q in lock_queries)
		)
		# No full-scan/join locking read across snapshots or folios (the old
		# idempotency FOR UPDATE), and never a locking read on Inn Folio itself.
		# Remaining locks are Frappe's own single-record save/delete/naming locks.
		for query in lock_queries:
			lower = query.lower()
			self.assertNotIn(" join ", lower, msg="full-scan locking read: {0}".format(query))
			self.assertNotIn("`tabinn folio`", lower, msg="folio locking read: {0}".format(query))
			if "tabinn room charge posting" in lower:
				continue
			self.assertTrue(
				"where `name`=" in lower
				or "where `parent`=" in lower
				or "from `tabseries`" in lower,
				msg="unexpected locking read: {0}".format(query),
			)

	def test_concurrent_open_posting_and_closed_retry_no_deadlock_or_double_post(self):
		"""Concurrent Open posting + Closed retry finish cleanly with no deadlock/duplicates."""
		open_done, open_done_folio = self._make_stay(
			self.CH_OTA, self.RATE_RO, 450000, room_id=self.ROOM_1
		)
		open_pending, open_pending_folio = self._make_stay(
			self.CH_OTA, self.RATE_RO, 450000, room_id=self.ROOM_2
		)
		closed_done, closed_done_folio = self._make_stay(
			self.CH_OTA, self.RATE_RO, 450000, room_id=self.ROOM_1
		)
		closed_pending, closed_pending_folio = self._make_stay(
			self.CH_OTA, self.RATE_RO, 450000, room_id=self.ROOM_2
		)
		open_rcp = self._make_rcp(
			[(open_done, open_done_folio), (open_pending, open_pending_folio)]
		)
		open_first = [row.name for row in open_rcp.tobe_posted if row.reservation_id == open_done.name][0]
		self.assertNotIn(
			"<b>Skipped</b>", post_individual_room_charges(open_rcp.name, json.dumps([open_first]))
		)
		open_rcp.reload()
		self.assertEqual(open_rcp.status, "Open")
		self.assertEqual(len(open_rcp.already_posted), 1)
		self.assertEqual(len(open_rcp.tobe_posted), 1)

		closed_rcp = self._make_rcp(
			[(closed_done, closed_done_folio), (closed_pending, closed_pending_folio)]
		)
		closed_first = [row.name for row in closed_rcp.tobe_posted if row.reservation_id == closed_done.name][0]
		self.assertNotIn(
			"<b>Skipped</b>", post_individual_room_charges(closed_rcp.name, json.dumps([closed_first]))
		)
		closed_rcp.reload()
		self.assertEqual(len(closed_rcp.already_posted), 1)
		self.assertEqual(len(closed_rcp.tobe_posted), 1)
		closed_rcp.status = "Closed"
		closed_rcp.flags.ignore_links = True
		closed_rcp.save(ignore_permissions=True)
		frappe.db.commit()

		open_rcp.reload()
		closed_rcp.reload()
		open_payload = json.dumps([row.as_dict() for row in open_rcp.tobe_posted], default=str)
		closed_payload = json.dumps([row.as_dict() for row in closed_rcp.tobe_posted], default=str)
		error_logs_before = frappe.db.count("Error Log")
		frappe.db.commit()

		results, errors = self._run_concurrent_posting(
			[(open_rcp.name, open_payload), (closed_rcp.name, closed_payload)]
		)
		self.assertEqual(errors, [], msg="concurrent posting raised: {0}".format(errors))
		self.assertEqual(len(results), 2)
		for rcp_name, result in results:
			self.assertNotIn(
				"<b>Skipped</b>", result, msg="posting skipped for {0}: {1}".format(rcp_name, result)
			)
			self.assertNotIn("Deadlock", result)
			self.assertNotIn("SAVEPOINT", result)
		frappe.db.commit()
		self.assertEqual(frappe.db.count("Error Log"), error_logs_before)

		for rcp_name, pending_folio, pending_rsv in (
			(open_rcp.name, open_pending_folio, open_pending),
			(closed_rcp.name, closed_pending_folio, closed_pending),
		):
			rcp_doc = frappe.get_doc("Inn Room Charge Posting", rcp_name)
			self.assertEqual(len(rcp_doc.already_posted), 2)
			self.assertEqual(len(rcp_doc.tobe_posted), 0)
			self.assertEqual(rcp_doc.already_posted_total, 900000.0)
			trxs = self._folio_trxs(pending_folio.name)
			self.assertEqual(len(trxs), 3)
			self.assertEqual([t.transaction_type for t in trxs].count("Room Charge"), 1)
			self.assertEqual(sum(t.amount for t in trxs), 450000.0)
			snapshots = frappe.get_all(
				"Inn Room Charge Posted",
				filters={
					"reservation_id": pending_rsv.name,
					"parenttype": "Inn Room Charge Posting",
				},
				pluck="name",
			)
			self.assertEqual(len(snapshots), 1)

	def test_concurrent_same_posting_submits_post_once(self):
		"""Two simultaneous submits on the same posting serialize on its row lock."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 450000)
		rcp = self._make_rcp([(rsv, folio)])
		payload = json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		error_logs_before = frappe.db.count("Error Log")
		frappe.db.commit()
		results, errors = self._run_concurrent_posting(
			[(rcp.name, payload), (rcp.name, payload)]
		)
		self.assertEqual(errors, [], msg="concurrent same-posting submit raised: {0}".format(errors))
		self.assertEqual(len(results), 2)
		frappe.db.commit()
		self.assertEqual(frappe.db.count("Error Log"), error_logs_before)
		trxs = self._folio_trxs(folio.name)
		self.assertEqual(len(trxs), 3)
		self.assertEqual([t.transaction_type for t in trxs].count("Room Charge"), 1)
		self.assertEqual(sum(t.amount for t in trxs), 450000.0)
		rcp.reload()
		self.assertEqual(len(rcp.already_posted), 1)
		self.assertEqual(len(rcp.tobe_posted), 0)
		self.assertEqual(rcp.already_posted_total, 450000.0)

	def test_concurrent_cross_posting_same_key_posts_exactly_once(self):
		"""Two different postings with the same active key: exactly one posts."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 450000)
		open_rcp = self._make_rcp([(rsv, folio)])
		closed_rcp = self._make_rcp([(rsv, folio)])
		closed_rcp.status = "Closed"
		closed_rcp.flags.ignore_links = True
		closed_rcp.save(ignore_permissions=True)
		frappe.db.commit()
		open_rcp.reload()
		closed_rcp.reload()

		open_payload = json.dumps([row.as_dict() for row in open_rcp.tobe_posted], default=str)
		closed_payload = json.dumps(
			[row.as_dict() for row in closed_rcp.tobe_posted], default=str
		)
		error_logs_before = frappe.db.count("Error Log")
		frappe.db.commit()

		# Reproduce the reviewer's race deterministically: both requests pass the
		# non-locking idempotency check before either one can insert a snapshot.
		original_check = rcp_mod._is_room_charge_already_posted
		barrier = threading.Barrier(2)

		def synchronized_check(*args, **kwargs):
			result = original_check(*args, **kwargs)
			barrier.wait(timeout=30)
			return result

		try:
			rcp_mod._is_room_charge_already_posted = synchronized_check
			results, errors = self._run_concurrent_posting(
				[(open_rcp.name, open_payload), (closed_rcp.name, closed_payload)]
			)
		finally:
			rcp_mod._is_room_charge_already_posted = original_check

		self.assertEqual(errors, [], msg="concurrent posting raised: {0}".format(errors))
		self.assertEqual(len(results), 2)
		frappe.db.commit()
		self.assertEqual(frappe.db.count("Error Log"), error_logs_before)
		for _, result in results:
			self.assertNotIn("Deadlock", result)
			self.assertNotIn("SAVEPOINT", result)
		skipped = [name for name, result in results if "<b>Skipped</b>" in result]
		posted = [name for name, result in results if "<b>Skipped</b>" not in result]
		self.assertEqual(len(posted), 1, msg="posting results: {0}".format(results))
		self.assertEqual(len(skipped), 1, msg="posting results: {0}".format(results))
		skipped_result = dict(results)[skipped[0]]
		self.assertIn("already posted", skipped_result.lower())

		trxs = self._folio_trxs(folio.name)
		self.assertEqual(len(trxs), 3)
		self.assertEqual([t.transaction_type for t in trxs].count("Room Charge"), 1)
		self.assertEqual(sum(t.amount for t in trxs), 450000.0)
		self.assertEqual(len({t.ftb_id for t in trxs}), 1)

		winner = frappe.get_doc("Inn Room Charge Posting", posted[0])
		loser = frappe.get_doc("Inn Room Charge Posting", skipped[0])
		self.assertEqual(len(winner.already_posted), 1)
		self.assertEqual(len(winner.tobe_posted), 0)
		self.assertEqual(winner.already_posted_total, 450000.0)
		self.assertEqual(len(loser.already_posted), 0)
		self.assertEqual(len(loser.tobe_posted), 1)
		self.assertEqual(loser.already_posted_total, 0.0)

		snapshots = frappe.get_all(
			"Inn Room Charge Posted",
			filters={"reservation_id": rsv.name, "parenttype": "Inn Room Charge Posting"},
			fields=["name", "parent", "audit_date", "charge_type", "is_active"],
		)
		self.assertEqual(len(snapshots), 1)
		self.assertEqual(snapshots[0].parent, posted[0])
		self.assertEqual(snapshots[0].audit_date, getdate(open_rcp.audit_date))
		self.assertEqual(snapshots[0].charge_type, "Room Charge")
		self.assertEqual(snapshots[0].is_active, 1)
		self.assertIsNotNone(
			frappe.db.get_value("Inn Room Charge Posted", snapshots[0].name, "active_key")
		)

	def test_snapshot_unique_index_blocks_duplicate_active_key_and_allows_inactive(self):
		"""The generated column UNIQUE index is enforced by MariaDB, not only Python."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 450000)
		rcp = self._make_rcp([(rsv, folio)])
		post_room_charges(
			rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		)
		rcp.reload()
		snapshot = rcp.already_posted[0]
		inserted_names = []
		insert_sql = """insert into `tabInn Room Charge Posted`
			(name, creation, modified, modified_by, owner, docstatus, idx,
			 reservation_id, folio_id, room_id, folio_transaction_id,
			 audit_date, charge_type, is_active, parent, parentfield, parenttype)
			values (%s, now(6), now(6), 'Administrator', 'Administrator', 0, 2,
			 %s, %s, %s, %s, %s, %s, %s, %s, 'already_posted', 'Inn Room Charge Posting')"""

		def insert_snapshot(
			name,
			reservation_id,
			room_id,
			folio_transaction_id,
			audit_date,
			charge_type,
			is_active,
		):
			frappe.db.sql(
				insert_sql,
				(
					name,
					reservation_id,
					folio.name,
					room_id,
					folio_transaction_id,
					audit_date,
					charge_type,
					is_active,
					rcp.name,
				),
			)

		try:
			duplicate_name = frappe.generate_hash(length=10)
			with self.assertRaises(Exception) as duplicate_error:
				insert_snapshot(
					duplicate_name,
					rsv.name,
					rsv.actual_room_id,
					snapshot.folio_transaction_id,
					rcp.audit_date,
					"Room Charge",
					1,
				)
			self.assertIn("uniq_active_room_charge_key", str(duplicate_error.exception))
			self.assertFalse(frappe.db.exists("Inn Room Charge Posted", duplicate_name))

			# Multiple inactive rows with the same values are allowed (active_key IS NULL).
			inactive_1 = frappe.generate_hash(length=10)
			inactive_2 = frappe.generate_hash(length=10)
			for name in (inactive_1, inactive_2):
				insert_snapshot(
					name,
					rsv.name,
					rsv.actual_room_id,
					snapshot.folio_transaction_id,
					rcp.audit_date,
					"Room Charge",
					0,
				)
				inserted_names.append(name)
				self.assertIsNone(
					frappe.db.get_value("Inn Room Charge Posted", name, "active_key")
				)

			# Historical rows with blank snapshot key fields also have active_key NULL.
			historical_name = frappe.generate_hash(length=10)
			insert_snapshot(
				historical_name, None, None, None, None, None, 1
			)
			inserted_names.append(historical_name)
			self.assertIsNone(
				frappe.db.get_value("Inn Room Charge Posted", historical_name, "active_key")
			)
		finally:
			for name in inserted_names:
				if frappe.db.exists("Inn Room Charge Posted", name):
					frappe.db.sql(
						"delete from `tabInn Room Charge Posted` where name = %s", (name,)
					)
			frappe.db.commit()

	def test_batch_skips_duplicate_night_and_continues_remaining_nights(self):
		"""A duplicate-key night is skipped in its savepoint; later nights still post."""
		rsv1, folio1 = self._make_stay(
			self.CH_OTA, self.RATE_RO, 450000, room_id=self.ROOM_1
		)
		rsv2, folio2 = self._make_stay(
			self.CH_OTA, self.RATE_RO, 450000, room_id=self.ROOM_2
		)
		first_rcp = self._make_rcp([(rsv1, folio1)])
		post_room_charges(
			first_rcp.name,
			json.dumps([row.as_dict() for row in first_rcp.tobe_posted], default=str),
		)
		first_rcp.reload()
		self.assertEqual(len(first_rcp.already_posted), 1)

		rcp = self._make_rcp([(rsv1, folio1), (rsv2, folio2)])
		payload = json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		error_logs_before = frappe.db.count("Error Log")
		# Force both nights past the non-locking idempotency check: night 1 then
		# hits the DB UNIQUE index (already posted by first_rcp), while night 2
		# must still be posted by the same batch.
		with patch.object(rcp_mod, "_is_room_charge_already_posted", return_value=False):
			result = post_room_charges(rcp.name, payload)
		self.assertEqual(result.count("<b>Skipped</b>"), 1)
		self.assertIn("already posted", result.lower())
		self.assertEqual(frappe.db.count("Error Log"), error_logs_before)

		rcp.reload()
		self.assertEqual(len(rcp.already_posted), 1)
		self.assertEqual(rcp.already_posted[0].reservation_id, rsv2.name)
		self.assertEqual([row.reservation_id for row in rcp.tobe_posted], [rsv1.name])
		self.assertEqual(rcp.already_posted_total, 450000.0)

		for folio in (folio1, folio2):
			trxs = self._folio_trxs(folio.name)
			self.assertEqual(len(trxs), 3)
			self.assertEqual([t.transaction_type for t in trxs].count("Room Charge"), 1)
			self.assertEqual(sum(t.amount for t in trxs), 450000.0)
		for rsv in (rsv1, rsv2):
			snapshots = frappe.get_all(
				"Inn Room Charge Posted",
				filters={
					"reservation_id": rsv.name,
					"parenttype": "Inn Room Charge Posting",
				},
				pluck="name",
			)
			self.assertEqual(len(snapshots), 1)

	def test_legacy_blank_folio_transaction_snapshot_preserved_and_blocks_duplicate(self):
		"""A legacy snapshot with blank folio_transaction_id is kept and blocks duplicates."""
		rsv, folio = self._make_stay(self.CH_OTA, self.RATE_RO, 450000)
		rcp = self._make_rcp([(rsv, folio)])
		post_room_charges(rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str))
		rcp.reload()
		legacy_snapshot = rcp.already_posted[0]
		frappe.db.set_value("Inn Room Charge Posted", legacy_snapshot.name, "folio_transaction_id", None)

		# Posting a different row on the same posting must prune only stale rows,
		# preserving the blank-link legacy snapshot and its total.
		rsv2, folio2 = self._make_stay(self.CH_OTA, self.RATE_RO, 450000, room_id=self.ROOM_2)
		rsv2.reload()
		rcp.reload()
		rcp.append(
			"tobe_posted",
			{
				"reservation_id": rsv2.name,
				"folio_id": folio2.name,
				"room_id": rsv2.actual_room_id,
				"customer_id": rsv2.customer_id,
				"room_rate_id": rsv2.room_rate,
				"actual_room_rate": rsv2.actual_room_rate,
			},
		)
		rcp.save(ignore_permissions=True)
		result = post_room_charges(
			rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		)
		self.assertNotIn("<b>Skipped</b>", result)

		rcp.reload()
		self.assertEqual(len(rcp.already_posted), 2)
		preserved = [
			row for row in rcp.already_posted if row.reservation_id == rsv.name
		][0]
		self.assertFalse(preserved.folio_transaction_id)
		self.assertEqual(rcp.already_posted_total, 900000.0)
		self.assertEqual(sum(t.amount for t in self._folio_trxs(folio2.name)), 450000.0)

		# Same key as the blank-link legacy snapshot must still be treated as posted.
		rsv.reload()
		rcp.reload()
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
		rcp.save(ignore_permissions=True)
		duplicate = post_room_charges(
			rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		)
		self.assertIn("<b>Skipped</b>", duplicate)
		self.assertIn("already posted", duplicate)
		self.assertEqual(len(self._folio_trxs(folio.name)), 3)
		rcp.reload()
		self.assertEqual(len(rcp.already_posted), 2)
		self.assertEqual(len(rcp.tobe_posted), 1)
		self.assertEqual(rcp.already_posted_total, 900000.0)

		# A fresh posting on the same audit date also sees the legacy blank-link snapshot.
		rcp_fresh = self._make_rcp([(rsv, folio)])
		fresh_result = post_room_charges(
			rcp_fresh.name,
			json.dumps([row.as_dict() for row in rcp_fresh.tobe_posted], default=str),
		)
		self.assertIn("<b>Skipped</b>", fresh_result)
		self.assertIn("already posted", fresh_result)
		self.assertEqual(len(self._folio_trxs(folio.name)), 3)

	def _make_write_only_posting_user(self, email):
		"""Create a user that can write (but not create) the posting; child delete is
		required to consume pending rows and matches the stock front-office profile."""
		role_name = "_T163P-PostingWriter"
		if not frappe.db.exists("Role", role_name):
			role = frappe.get_doc({"doctype": "Role", "role_name": role_name, "desk_access": 1})
			role.flags.ignore_permissions = True
			role.insert(ignore_permissions=True)
			self._created_roles.append(role.name)
		existing = frappe.get_all(
			"Custom DocPerm",
			filters={"parent": "Inn Room Charge Posting", "role": role_name, "permlevel": 0},
			pluck="name",
		)
		if not existing:
			perm = frappe.get_doc(
				{
					"doctype": "Custom DocPerm",
					"parent": "Inn Room Charge Posting",
					"role": role_name,
					"permlevel": 0,
					"write": 1,
					"read": 0,
					"create": 0,
					"delete": 1,
				}
			)
			perm.flags.ignore_permissions = True
			perm.insert(ignore_permissions=True)
			self._created_custom_perms.append(perm.name)
		frappe.db.commit()
		frappe.clear_cache(doctype="Inn Room Charge Posting")
		return self._make_user(email, ["Hotel Reservation User", role_name])

	def _run_concurrent_posting(self, jobs):
		"""Run post_room_charges jobs in parallel threads with separate DB connections."""
		site = frappe.local.site
		sites_path = frappe.local.sites_path
		barrier = threading.Barrier(len(jobs))
		results = []
		errors = []
		result_lock = threading.Lock()

		def worker(rcp_name, payload):
			frappe.init(site=site, sites_path=sites_path)
			try:
				frappe.connect(set_admin_as_user=False)
				frappe.set_user("Administrator")
				barrier.wait(timeout=30)
				result = post_room_charges(rcp_name, payload)
				frappe.db.commit()
				with result_lock:
					results.append((rcp_name, result))
			except Exception:
				with result_lock:
					errors.append((rcp_name, traceback.format_exc()))
				try:
					frappe.db.rollback()
				except Exception:
					pass
			finally:
				try:
					frappe.destroy()
				except Exception:
					pass

		threads = [
			threading.Thread(target=worker, args=job, daemon=True) for job in jobs
		]
		for thread in threads:
			thread.start()
		for thread in threads:
			thread.join(timeout=120)
		self.assertFalse(
			[thread for thread in threads if thread.is_alive()],
			msg="concurrent posting threads did not finish",
		)
		return results, errors

	def _expected_master_posting_rows(self, gross, breakdown, tax_accounts, tax_breakdowns):
		"""Reference oracle for what untouched master v1.2.6 posting rows should be."""
		room_tax, nett_room, bf_tax, nett_bf = breakdown
		rows = []
		room_amount = float(int(nett_room))
		rows.append(["Room Charge", room_amount, None])
		accumulated = room_amount
		room_tax_row_indexes = []
		room_tb_id, room_tb_amount, _ = calculate_inn_tax_and_charges(nett_room, room_tax)
		for index, row_name in enumerate(room_tb_id or []):
			if not room_tb_amount[index]:
				continue
			rows.append(
				["Room Charge Tax/Service", room_tb_amount[index], tax_accounts.get(row_name)]
			)
			room_tax_row_indexes.append(len(rows) - 1)
			accumulated += room_tb_amount[index]

		bf_amount = float(int(nett_bf))
		if bf_amount > 0:
			rows.append(["Breakfast Charge", bf_amount, None])
			accumulated += bf_amount
			bf_tb_id, bf_tb_amount, _ = calculate_inn_tax_and_charges(nett_bf, bf_tax)
			for index, row_name in enumerate(bf_tb_id or []):
				if not bf_tb_amount[index]:
					continue
				rows.append(
					["Breakfast Charge Tax/Service", bf_tb_amount[index], tax_accounts.get(row_name)]
				)
				accumulated += bf_tb_amount[index]

		difference = math.ceil(accumulated) - int(gross)
		if difference > 0:
			rows[0][1] -= float(difference)
		elif difference < 0:
			room_tax_rows = tax_breakdowns.get(room_tax) or []
			rounding_account = None
			if room_tax_rows:
				if room_tax_rows[-1].breakdown_rate != 0.0 or len(room_tax_rows) < 2:
					rounding_account = room_tax_rows[-1].breakdown_account
				else:
					rounding_account = room_tax_rows[-2].breakdown_account
			target = None
			for row_index in room_tax_row_indexes:
				if rows[row_index][2] == rounding_account:
					target = row_index
					break
			self.assertIsNotNone(target)
			rows[target][1] += float(abs(difference))
		return [(row[0], row[1]) for row in rows]

	def test_normal_breakdown_matches_master_over_gross_grid(self):
		"""Ordinary non-excluded stays compute the same breakdown as untouched master helper."""
		# Test settings exclude tax at/below maximum_payment_exclude=200,000;
		# ordinary non-excluded OTA stays are grosses above that threshold.
		grids = (
			(self.RATE_RO, list(range(201000, 600001, 1000)) + [605000, 1000000]),
			(self.RATE_BF, list(range(201000, 600001, 1000)) + [605000, 1000000]),
		)
		mismatches = []
		for room_rate_id, gross_values in grids:
			for gross in gross_values:
				master = get_actual_room_rate_breakdown(room_rate_id, gross)
				new = compute_effective_rate_breakdown(
					room_rate_id, gross, channel=None, apply_exclude_tax=True
				)
				if new[4] or new[:4] != master:
					mismatches.append((room_rate_id, gross, master, new))
		self.assertEqual(mismatches, [])

	def test_normal_real_poster_matches_master_expected_rows(self):
		"""Run the real batch poster over a gross grid and assert actual folio rows."""
		tax_accounts = {}
		tax_breakdowns = {}
		for tax_id in (self.TAX_21, self.TAX_10):
			rows = frappe.get_all(
				"Inn Tax Breakdown",
				filters={"parent": tax_id},
				fields=["name", "breakdown_account", "breakdown_rate"],
				order_by="idx asc",
			)
			tax_breakdowns[tax_id] = rows
			for row in rows:
				tax_accounts[row.name] = row.breakdown_account

		cases = [
			(self.RATE_RO, 201000),
			(self.RATE_RO, 250000),
			(self.RATE_RO, 333333),
			(self.RATE_RO, 450000),
			(self.RATE_RO, 500001),
			(self.RATE_RO, 605000),
			(self.RATE_RO, 1000000),
			(self.RATE_BF, 201000),
			(self.RATE_BF, 333333),
			(self.RATE_BF, 450000),
			(self.RATE_BF, 605000),
			(self.RATE_BF, 1000000),
		]
		stays = []
		for index, (room_rate_id, gross) in enumerate(cases):
			room_id = self.ROOM_1 if index % 2 == 0 else self.ROOM_2
			rsv, folio = self._make_stay(self.CH_OTA, room_rate_id, gross, room_id=room_id)
			stays.append((rsv, folio, room_rate_id, gross))

		rcp = self._make_rcp([(rsv, folio) for rsv, folio, _, _ in stays])
		result = post_room_charges(
			rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str)
		)
		self.assertNotIn("<b>Skipped</b>", result)

		pinned = {
			(450000, self.RATE_RO): [
				("Room Charge", 371899.0),
				("Room Charge Tax/Service", 37189.0),
				("Room Charge Tax/Service", 40912.0),
			],
			(605000, self.RATE_RO): [
				("Room Charge", 499999.0),
				("Room Charge Tax/Service", 49999.0),
				("Room Charge Tax/Service", 55002.0),
			],
			(450000, self.RATE_BF): [
				("Room Charge", 305786.0),
				("Room Charge Tax/Service", 30578.0),
				("Room Charge Tax/Service", 33638.0),
				("Breakfast Charge", 66115.0),
				("Breakfast Charge Tax/Service", 6611.0),
				("Breakfast Charge Tax/Service", 7272.0),
			],
		}

		rcp.reload()
		self.assertEqual(len(rcp.tobe_posted), 0)
		self.assertEqual(len(rcp.already_posted), len(stays))
		for rsv, folio, room_rate_id, gross in stays:
			actual_rows = [
				(t.transaction_type, t.amount) for t in self._folio_trxs(folio.name)
			]
			self.assertEqual(sum(amount for _, amount in actual_rows), float(gross))
			master_breakdown = get_actual_room_rate_breakdown(room_rate_id, gross)
			expected_rows = self._expected_master_posting_rows(
				gross, master_breakdown, tax_accounts, tax_breakdowns
			)
			self.assertEqual(
				actual_rows,
				expected_rows,
				msg="Real poster mismatch for rate={0} gross={1}".format(room_rate_id, gross),
			)
			if (gross, room_rate_id) in pinned:
				self.assertEqual(
					actual_rows,
					pinned[(gross, room_rate_id)],
					msg="Pinned master mismatch for rate={0} gross={1}".format(
						room_rate_id, gross
					),
				)

	def test_flat_commission_channel_saves_and_posts(self):
		"""Flat commission channels no longer fail on active Inn Reservation save/posting."""
		rsv, folio = self._make_stay(self.CH_FLAT, self.RATE_RO, 450000)
		self.assertEqual(rsv.actual_room_rate_tax, self.TAX_21)
		self.assertEqual(rsv.nett_actual_room_rate, 351239.0)

		rcp = self._make_rcp([(rsv, folio)])
		post_room_charges(rcp.name, json.dumps([row.as_dict() for row in rcp.tobe_posted], default=str))

		trxs = self._folio_trxs(folio.name)
		self.assertEqual(sum(t.amount for t in trxs), 450000.0)
		comm_rows = [t for t in trxs if t.transaction_type == self.TRX_COMM]
		self.assertEqual(len(comm_rows), 1)
		self.assertEqual(comm_rows[0].amount, 25000.0)
		room_rc = [t for t in trxs if t.transaction_type == "Room Charge"][0]
		self.assertEqual(room_rc.amount, 351239.0)
