# -*- coding: utf-8 -*-
# Copyright (c) 2020, Core Initiative and contributors
# For license information, please see license.txt

from __future__ import unicode_literals
import frappe
import math
from frappe.model.document import Document
from frappe.utils import flt
from inn.inn_hotels.doctype.inn_channel.inn_channel import check_channel_commission, PROFIT_SHARING_ENABLED
from inn.inn_hotels.doctype.inn_tax.inn_tax import calculate_inn_tax_and_charges, calculate_inn_tax_and_charges_exclude_commision


def _get_exclude_tax_settings():
	"""Return (channel_exclude_tax_set, maximum_payment_exclude, inn_tax_exclude_option)."""
	channel_exclude_tax = set(
		frappe.get_all(
			"Inn Channel Tax Exclude",
			filters={
				"parenttype": "Inn Hotels Setting",
				"parent": "Inn Hotels Setting",
				"parentfield": "inn_channel_exclude_tax",
			},
			pluck="channel",
		)
		or []
	)
	maximum_payment_exclude = flt(
		frappe.db.get_single_value("Inn Hotels Setting", "maximum_payment_exclude")
	)
	inn_tax_exclude = frappe.db.get_single_value("Inn Hotels Setting", "inn_tax_exclude_option")
	return channel_exclude_tax, maximum_payment_exclude, inn_tax_exclude


def _strip_tax_to_nett(gross_amount, inn_tax_id, commission=0.0):
	"""Return whole-rupiah floored nett from a gross amount, tax template, and commission."""
	gross = flt(gross_amount)
	comm = flt(commission)
	if gross <= 0 or gross - comm <= 0:
		return 0.0
	if not inn_tax_id:
		return float(math.floor(round(gross - comm, 6)))
	_, _, totals = calculate_inn_tax_and_charges_exclude_commision(gross, inn_tax_id, comm)
	if not totals:
		return float(math.floor(round(gross - comm, 6)))
	return float(math.floor(round(totals[0], 6)))


def compute_effective_rate_breakdown(room_rate_id, actual_room_rate, channel=None, apply_exclude_tax=True):
	"""Canonical server-side room & breakfast tax/nett breakdown.

	Returns:
		(actual_room_rate_tax, nett_actual_room_rate,
		 actual_breakfast_rate_tax, nett_actual_breakfast_rate,
		 is_exclude_tax)
	"""
	actual_rate = flt(actual_room_rate)
	room_rate_doc = frappe.get_doc('Inn Room Rate', room_rate_id)

	is_exclude_tax = False
	effective_room_tax = room_rate_doc.room_rate_tax
	effective_breakfast_tax = room_rate_doc.breakfast_tax

	if apply_exclude_tax:
		channel_exclude_tax, maximum_payment_exclude, inn_tax_exclude = _get_exclude_tax_settings()
		if inn_tax_exclude:
			channel_matches = bool(channel and channel in channel_exclude_tax)
			price_matches = (
				maximum_payment_exclude > 0
				and actual_rate > 0
				and actual_rate <= maximum_payment_exclude
			)
			if channel_matches or price_matches:
				is_exclude_tax = True
				effective_room_tax = inn_tax_exclude
				effective_breakfast_tax = inn_tax_exclude

	room_cashback = 0.0
	breakfast_cashback = 0.0
	is_commission = False
	if channel and frappe.db.exists("Inn Channel", channel):
		pseudo_reservation = frappe._dict(
			channel=channel,
			room_rate=room_rate_id,
			actual_room_rate=actual_rate,
			init_actual_room_rate=actual_rate,
		)
		channel_doc = check_channel_commission(
			pseudo_reservation,
			room_rate=room_rate_doc,
			reservation_price=actual_rate,
		)
		if channel_doc.profit_sharing == PROFIT_SHARING_ENABLED:
			# check_channel_commission resolves both Percentage and Flat cashback
			# amounts; unknown sharing types raise there.
			is_commission = True
			room_cashback = flt(channel_doc.room_cashback)
			breakfast_cashback = flt(channel_doc.breakfast_cashback)

	# Master parity for ordinary (non-excluded, non-commission) stays.
	# Historically, master's reservation helper and posting path used the
	# iterative whole-rupiah floor below (including re-adding breakfast tax),
	# so keep normal stays posting to the exact same rupiah amounts.
	if not is_exclude_tax and not is_commission:
		return (
			effective_room_tax,
			flt(get_actual_room_rate_before_from_actual_rate(room_rate_id, actual_rate)),
			effective_breakfast_tax,
			flt(room_rate_doc.breakfast_rate),
			False,
		)

	final_breakfast_gross = flt(room_rate_doc.final_breakfast_rate_amount)
	room_gross = actual_rate - final_breakfast_gross

	nett_room = _strip_tax_to_nett(room_gross, effective_room_tax, room_cashback)
	nett_breakfast = _strip_tax_to_nett(final_breakfast_gross, effective_breakfast_tax, breakfast_cashback)

	return (
		effective_room_tax,
		nett_room,
		effective_breakfast_tax,
		nett_breakfast,
		is_exclude_tax,
	)


class InnRoomRate(Document):
	pass

def calculate_total_amount(doc, method):
	final_room_rate_only_amount = doc.final_total_rate_amount - doc.final_breakfast_rate_amount
	_, room_rate_before, _, _, bf_rate_before, _ = calculate_rate_breakdown_from_final_rate(
		doc.room_rate_tax, doc.breakfast_tax, final_room_rate_only_amount, doc.final_breakfast_rate_amount)

	doc.total_rate = float(room_rate_before[-1]) + float(bf_rate_before[-1])
	doc.rate_after_tax = doc.final_total_rate_amount
	doc.room_rate = float(room_rate_before[-1])
	doc.breakfast_rate = float(bf_rate_before[-1])

def get_room_rate_after_tax(room_rate_id):
	doc = frappe.get_doc('Inn Room Rate', room_rate_id)
	_, _, room_rate_after_tax = calculate_inn_tax_and_charges(float(doc.room_rate), doc.room_rate_tax)
	return room_rate_after_tax[-1]


def get_breakfast_rate_after_tax(room_rate_id):
	doc = frappe.get_doc('Inn Room Rate', room_rate_id)
	if not doc.breakfast_tax:
		return float(doc.breakfast_rate or 0)
	_, _, breakfast_rate_after_tax = calculate_inn_tax_and_charges(float(doc.breakfast_rate), doc.breakfast_tax)
	# calculate_inn_tax_and_charges returns a scalar when no breakdown rows exist.
	if not isinstance(breakfast_rate_after_tax, (list, tuple)):
		return float(doc.breakfast_rate or 0)
	return breakfast_rate_after_tax[-1]

@frappe.whitelist()
def get_actual_room_rate_before_from_actual_rate(room_rate_id, actual_rate):
	breakfast_rate = get_breakfast_rate_after_tax(room_rate_id)
	actual_room_rate = float(actual_rate) - float(breakfast_rate)
	room_rate_tax_breakdown_list = frappe.get_all('Inn Tax Breakdown',
													filters={'parent': frappe.db.get_value('Inn Room Rate',
																						   {'name': room_rate_id},
																						   ['room_rate_tax'])},
												  	order_by="idx desc",
												  	fields=['*'])
	if len(room_rate_tax_breakdown_list) > 0:
		tb_id = [""] * len(room_rate_tax_breakdown_list)
		tb_rate_before = [0] * len(room_rate_tax_breakdown_list)
		tb_rate_after = [0] * len(room_rate_tax_breakdown_list)
		tb_rate_after[0] = float(actual_room_rate)
		for index, item in enumerate(room_rate_tax_breakdown_list):
			tb_id[index] = item.breakdown_type
			if item.breakdown_type == 'On Net Total':
				denominator = (100 + float(item.breakdown_rate))/100
				if index == 0:
					tb_rate_before[index] = math.floor(float(actual_room_rate)/denominator)
					tb_rate_after[index] = actual_room_rate
				else:
					tb_rate_before[index] = math.floor(float(tb_rate_before[index-1])/denominator)
					tb_rate_after[index] = tb_rate_after[index-1]
			elif item.breakdown_type == 'On Previous Row Total':
				denominator = (100 + float(item.breakdown_rate)) / 100
				if index < len(room_rate_tax_breakdown_list):
					if index == 0:
						tb_rate_after[len(room_rate_tax_breakdown_list) - int(item.breakdown_row_id)-1] = math.floor(float(actual_room_rate)/denominator)
						tb_rate_before[index] = float(actual_room_rate)/denominator
					else:
						tb_rate_after[len(room_rate_tax_breakdown_list) - int(item.breakdown_row_id)-1] = math.floor(float(tb_rate_after[index-1])/denominator)
						tb_rate_before[index] = float(tb_rate_after[index-1])/denominator
		return tb_rate_before[-1]
	else:
		return actual_room_rate

@frappe.whitelist()
def get_base_room_rate(room_rate_id):
	doc = frappe.get_doc('Inn Room Rate', room_rate_id)
	return doc.rate_after_tax
 
@frappe.whitelist()
def get_actual_room_rate_breakdown_check_commission(room_rate_id, actual_rate, reservation_id=None, channel=None):
	effective_channel = channel
	if not effective_channel and reservation_id and frappe.db.exists("Inn Reservation", reservation_id):
		effective_channel = frappe.db.get_value("Inn Reservation", reservation_id, "channel")

	room_rate_tax, room_rate, breakfast_tax, breakfast_rate, _ = compute_effective_rate_breakdown(
		room_rate_id=room_rate_id,
		actual_room_rate=flt(actual_rate),
		channel=effective_channel,
		apply_exclude_tax=True,
	)
	return room_rate_tax, room_rate, breakfast_tax, breakfast_rate

@frappe.whitelist()
def get_actual_room_rate_breakdown(room_rate_id, actual_rate):
	room_rate_doc = frappe.get_doc('Inn Room Rate', room_rate_id)

	room_rate_tax = room_rate_doc.room_rate_tax
	room_rate = get_actual_room_rate_before_from_actual_rate(room_rate_id, actual_rate)
	breakfast_tax = room_rate_doc.breakfast_tax
	breakfast_rate = room_rate_doc.breakfast_rate

	return room_rate_tax, room_rate, breakfast_tax, breakfast_rate

@frappe.whitelist()
def calculate_rate_breakdown_from_final_rate(room_rate_tax_name, breakfast_tax_name, final_room_rate_amount, final_breakfast_rate_amount):
	# Calculate for room rate
	room_rate_tax_breakdown_list = frappe.get_all('Inn Tax Breakdown',
												  filters={'parent': room_rate_tax_name},
												  order_by="idx desc",
												  fields=['*'])

	if len(room_rate_tax_breakdown_list) > 0 :
		room_tax_id = [""] * len(room_rate_tax_breakdown_list)
		room_rate_before = [0] * len(room_rate_tax_breakdown_list)
		room_rate_after = [0] * len(room_rate_tax_breakdown_list)
		for index, item in enumerate(room_rate_tax_breakdown_list):
			room_tax_id[index] = item.breakdown_type
			if item.breakdown_type == 'On Net Total':
				denominator = (100 + float(item.breakdown_rate)) / 100
				if index == 0:
					room_rate_before[index] = math.floor(float(final_room_rate_amount)/denominator)
					room_rate_after[index] = int(final_room_rate_amount)
				else:
					room_rate_before[index] = math.floor(float(room_rate_before[index-1])/denominator)
					room_rate_after[index] = room_rate_before[index-1]
	else:
		frappe.msgprint("Tax Breakdown in " + room_rate_tax_name + " are not defined. Please define it first.")

	# Calculate for breakfast rate
	breakfast_rate_tax_breakdown_list = frappe.get_all('Inn Tax Breakdown',
													   filters={'parent': breakfast_tax_name},
													   order_by="idx desc",
													   fields=['*'])
	if len(breakfast_rate_tax_breakdown_list) > 0:
		bf_tax_id = [""] * len(breakfast_rate_tax_breakdown_list)
		bf_rate_before = [0] * len(breakfast_rate_tax_breakdown_list)
		bf_rate_after = [0] * len(breakfast_rate_tax_breakdown_list)
		for index, item in enumerate(breakfast_rate_tax_breakdown_list):
			bf_tax_id[index] = item.breakdown_type
			if item.breakdown_type == 'On Net Total':
				denominator = (100 + float(item.breakdown_rate)) / 100
				if index == 0:
					bf_rate_before[index] = math.floor(float(final_breakfast_rate_amount)/denominator)
					bf_rate_after[index] = int(final_breakfast_rate_amount)
				else:
					bf_rate_before[index] = math.floor(float(bf_rate_before[index-1])/denominator)
					bf_rate_after[index] = bf_rate_before[index-1]
	else:
		frappe.msgprint("Tax Breakdown in " + breakfast_tax_name + " are not defined. Please define it first.")

	return room_tax_id, room_rate_before, room_rate_after, bf_tax_id, bf_rate_before, bf_rate_after

