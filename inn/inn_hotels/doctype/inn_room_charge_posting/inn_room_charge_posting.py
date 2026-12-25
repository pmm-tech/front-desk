# -*- coding: utf-8 -*-
# Copyright (c) 2020, Core Initiative and contributors
# For license information, please see license.txt

from __future__ import unicode_literals

import json
import math

import frappe
from frappe.model.document import Document
from frappe.utils import cint, flt, getdate

from inn.inn_hotels.doctype.inn_audit_log.inn_audit_log import get_last_audit_date
from inn.inn_hotels.doctype.inn_channel.inn_channel import (
	PROFIT_SHARING_ENABLED,
	check_channel_commission,
)
from inn.inn_hotels.doctype.inn_folio_transaction.inn_folio_transaction import get_idx
from inn.inn_hotels.doctype.inn_folio_transaction_type.inn_folio_transaction_type import (
	get_accounts_from_id,
)
from inn.inn_hotels.doctype.inn_room_rate.inn_room_rate import (
	compute_effective_rate_breakdown,
)
from inn.inn_hotels.doctype.inn_tax.inn_tax import calculate_inn_tax_and_charges

# Maximum rounding residual (IDR) the posting plug may absorb. Any larger
# discrepancy signals a broken or stale breakdown (e.g., Bandung RSV-22984)
# and must abort rather than silently shifting revenue into PB1 or posting
# a negative Room Charge.
ROUNDING_PLUG_MAX_DIFFERENCE = 10


class RoomChargePostingGuardError(frappe.ValidationError):
	"""Per-reservation room-charge guard failure (batch skips only this item)."""

	def __init__(self, message, error_title=None):
		super().__init__(message)
		self.error_title = error_title or 'Room Charge Posting Guard'


class InnRoomChargePosting(Document):
	pass


@frappe.whitelist()
def is_there_open_room_charge_posting():
	if frappe.get_all('Inn Room Charge Posting', {'status': 'Open'}):
		return 1
	else:
		return 2


@frappe.whitelist()
def is_there_closed_room_charge_posting_at():
	date = get_last_audit_date().strftime('%Y-%m-%d')

	if frappe.db.exists('Inn Room Charge Posting', {'audit_date': date, 'status': 'Closed'}):
		return 1
	else:
		return 2


@frappe.whitelist()
def populate_tobe_posted():
	tobe_posted_list = []
	folio_list = frappe.get_all('Inn Folio', filters={'status': 'Open', 'type': 'Guest'}, fields=['*'])
	for item in folio_list:
		reservation = frappe.get_doc('Inn Reservation', item.reservation_id)
		if reservation.status == 'In House' or reservation.status == 'Finish':
			room_charge_remark = (
				'Room Charge: Room Rate (Nett): '
				+ reservation.actual_room_id
				+ ' - '
				+ get_last_audit_date().strftime('%d-%m-%Y')
			)
			if not frappe.db.exists(
				'Inn Folio Transaction',
				{
					'parent': item.name,
					'transaction_type': 'Room Charge',
					'remark': room_charge_remark,
					'is_void': 0,
				},
			):
				tobe_posted = frappe.new_doc('Inn Room Charge To Be Posted')
				tobe_posted.reservation_id = item.reservation_id
				tobe_posted.folio_id = item.name
				tobe_posted.room_id = reservation.actual_room_id
				tobe_posted.customer_id = reservation.customer_id
				tobe_posted.room_rate_id = reservation.room_rate
				tobe_posted.actual_room_rate = reservation.actual_room_rate
				tobe_posted_list.append(tobe_posted)
	return tobe_posted_list


def _load_posting_settings():
	return frappe._dict(
		profit_sharing_account=frappe.db.get_single_value(
			'Inn Hotels Setting', 'profit_sharing_account'
		),
		profit_sharing_transaction_type=frappe.db.get_single_value(
			'Inn Hotels Setting', 'profit_sharing_transaction_type'
		),
	)


def _get_rounding_tax_account(inn_tax_id):
	"""Return the breakdown account that absorbs sub-10-IDR rounding residuals."""
	if not inn_tax_id:
		return None
	tax_doc = frappe.get_doc('Inn Tax', inn_tax_id)
	breakdowns = tax_doc.inn_tax_breakdown or []
	for row in reversed(breakdowns):
		if flt(row.breakdown_rate) != 0.0:
			return row.breakdown_account
	return breakdowns[-1].breakdown_account if breakdowns else None


def _append_bundle_detail(ftb_doc, trx_doc):
	ftbd_doc = frappe.new_doc('Inn Folio Transaction Bundle Detail')
	ftbd_doc.transaction_type = trx_doc.transaction_type
	ftbd_doc.transaction_id = trx_doc.name
	ftb_doc.append('transaction_detail', ftbd_doc)


def _apply_rounding_plug(
	reservation,
	room_charge_folio_trx,
	breakfast_charge_folio_trx,
	fdc_folio_trx_tax_name,
	accumulated_amount,
	effective_room_tax,
):
	"""Reconcile small integer rounding residuals (<= 10 IDR) and reject large drift.

	Raises RoomChargePostingGuardError so the caller can skip only this reservation/night,
	log the details, and continue posting the rest of the batch.
	"""
	expected_gross = int(reservation.actual_room_rate)
	difference = math.ceil(accumulated_amount) - expected_gross
	if difference == 0:
		return

	guard_title = 'Room Charge Rounding Plug Guard: {0}'.format(reservation.name)
	if abs(difference) > ROUNDING_PLUG_MAX_DIFFERENCE:
		msg = (
			'Room Charge posting skipped for reservation {0}: rounding difference of {1} IDR '
			'exceeds maximum allowed {2} IDR (accumulated={3}, actual_room_rate={4}, '
			'room_charge={5}, tax={6}).'
		).format(
			reservation.name,
			difference,
			ROUNDING_PLUG_MAX_DIFFERENCE,
			accumulated_amount,
			reservation.actual_room_rate,
			room_charge_folio_trx.amount,
			effective_room_tax,
		)
		frappe.logger('inn').error(msg)
		raise RoomChargePostingGuardError(msg, guard_title)

	if difference > 0:
		adjusted_room_charge_amount = room_charge_folio_trx.amount - float(difference)
		if adjusted_room_charge_amount <= 0:
			msg = (
				'Room Charge posting skipped for reservation {0}: rounding adjustment of -{1} IDR '
				'would produce non-positive Room Charge ({2}).'
			).format(reservation.name, difference, adjusted_room_charge_amount)
			frappe.logger('inn').error(msg)
			raise RoomChargePostingGuardError(msg, guard_title)
		room_charge_folio_trx.amount = adjusted_room_charge_amount
		room_charge_folio_trx.save()
	elif difference < 0:
		if not fdc_folio_trx_tax_name:
			msg = (
				'Room Charge posting skipped for reservation {0}: cannot apply rounding plug '
				'of +{1} IDR because no Room Charge Tax/Service transaction was found.'
			).format(reservation.name, abs(difference))
			frappe.logger('inn').error(msg)
			raise RoomChargePostingGuardError(msg, guard_title)
		fdc_folio_trx_tax = frappe.get_doc('Inn Folio Transaction', fdc_folio_trx_tax_name)
		fdc_folio_trx_tax.amount = fdc_folio_trx_tax.amount + float(abs(difference))
		fdc_folio_trx_tax.save()


def _post_single_room_charge(
	item,
	parent_id,
	room_charge_posting_doc,
	posting_settings,
	audit_date_str,
	audit_date=None,
	charge_type='Room Charge',
):
	"""Post a single room charge bundle (room, tax, commission, breakfast) and record its snapshot."""
	reservation_id = item['reservation_id']
	folio_id = item['folio_id']
	room_id = item['room_id']
	customer_id = item['customer_id']
	room_rate_id = item['room_rate_id']

	accumulated_amount = 0.0
	fdc_folio_trx_tax_name = ''
	room_charge_debit_account, room_charge_credit_account = get_accounts_from_id('Room Charge')
	reservation = frappe.get_doc('Inn Reservation', reservation_id)

	# Recompute effective breakdown canonically from (room_rate, actual_room_rate, channel)
	# so pre-deploy In House rows and any stale fields always post the true effective split.
	(
		effective_room_tax,
		effective_nett_room,
		effective_breakfast_tax,
		effective_nett_breakfast,
		is_exclude_tax,
	) = compute_effective_rate_breakdown(
		room_rate_id=reservation.room_rate,
		actual_room_rate=reservation.actual_room_rate,
		channel=reservation.channel,
		apply_exclude_tax=True,
	)

	# Check if channel is commission
	channel = check_channel_commission(reservation)
	is_channel_commision = channel.profit_sharing == PROFIT_SHARING_ENABLED

	room_charge_amount = float(int(effective_nett_room))
	if room_charge_amount <= 0:
		msg = (
			'Room Charge posting skipped for reservation {0}: computed nett room rate is '
			'non-positive ({1}) for actual_room_rate={2} and room_rate={3}.'
		).format(
			reservation.name,
			effective_nett_room,
			reservation.actual_room_rate,
			reservation.room_rate,
		)
		frappe.logger('inn').error(msg)
		raise RoomChargePostingGuardError(
			msg, 'Room Charge Posting Guard: {0}'.format(reservation.name)
		)

	# Create Inn Folio Transaction Bundle only after pre-side-effect validation passes
	ftb_doc = frappe.new_doc('Inn Folio Transaction Bundle')
	ftb_doc.transaction_type = 'Room Charge'
	ftb_doc.insert()

	# Posting Room Charge
	room_charge_folio_trx = frappe.new_doc('Inn Folio Transaction')
	room_charge_folio_trx.flag = 'Debit'
	room_charge_folio_trx.is_void = 0
	room_charge_folio_trx.idx = get_idx(folio_id)
	room_charge_folio_trx.transaction_type = 'Room Charge'
	room_charge_folio_trx.amount = room_charge_amount
	accumulated_amount += room_charge_amount
	room_charge_folio_trx.debit_account = room_charge_debit_account
	room_charge_folio_trx.credit_account = room_charge_credit_account
	room_charge_folio_trx.remark = 'Room Charge: Room Rate (Nett): ' + room_id + ' - ' + audit_date_str
	room_charge_folio_trx.actual_room_rate = reservation.actual_room_rate
	room_charge_folio_trx.parent = folio_id
	room_charge_folio_trx.parenttype = 'Inn Folio'
	room_charge_folio_trx.parentfield = 'folio_transaction'
	room_charge_folio_trx.ftb_id = ftb_doc.name
	room_charge_folio_trx.insert()

	_append_bundle_detail(ftb_doc, room_charge_folio_trx)

	fdc_room_rate_tax_account = _get_rounding_tax_account(effective_room_tax)

	if is_channel_commision and float(int(channel.room_cashback)) > 0:
		room_commision_doc = frappe.new_doc('Inn Folio Transaction')
		room_commision_doc.flag = 'Debit'
		room_commision_doc.is_void = 0
		room_commision_doc.idx = get_idx(folio_id)
		room_commision_doc.transaction_type = posting_settings.profit_sharing_transaction_type
		room_commision_doc.amount = float(int(channel.room_cashback))
		accumulated_amount += float(int(channel.room_cashback))
		room_commision_doc.credit_account = posting_settings.profit_sharing_account
		room_commision_doc.debit_account = room_charge_debit_account
		room_commision_doc.remark = 'Commission ' + channel.name + ' : ' + room_id + ' - ' + audit_date_str
		room_commision_doc.parent = folio_id
		room_commision_doc.parenttype = 'Inn Folio'
		room_commision_doc.parentfield = 'folio_transaction'
		room_commision_doc.ftb_id = ftb_doc.name
		room_commision_doc.insert()

		_append_bundle_detail(ftb_doc, room_commision_doc)

	# Posting Room Charge Tax/Service
	room_tb_id, room_tb_amount, _ = calculate_inn_tax_and_charges(
		effective_nett_room, effective_room_tax
	)
	for index, room_tax_item_name in enumerate(room_tb_id or []):
		if not room_tb_amount[index]:
			continue
		room_tax_doc = frappe.new_doc('Inn Folio Transaction')
		room_tax_doc.flag = 'Debit'
		room_tax_doc.is_void = 0
		room_tax_doc.idx = get_idx(folio_id)
		room_tax_doc.transaction_type = 'Room Charge Tax/Service'
		room_tax_doc.amount = room_tb_amount[index]
		accumulated_amount += room_tb_amount[index]
		room_tax_doc.credit_account = frappe.get_doc(
			'Inn Tax Breakdown', room_tax_item_name
		).breakdown_account
		room_tax_doc.debit_account = room_charge_debit_account
		room_tax_doc.remark = (
			'Room Charge Tax Room Rate ' + room_tax_item_name + ' : ' + room_id + ' - ' + audit_date_str
		)
		room_tax_doc.parent = folio_id
		room_tax_doc.parenttype = 'Inn Folio'
		room_tax_doc.parentfield = 'folio_transaction'
		room_tax_doc.ftb_id = ftb_doc.name
		room_tax_doc.insert()

		if room_tax_doc.credit_account == fdc_room_rate_tax_account:
			fdc_folio_trx_tax_name = room_tax_doc.name

		_append_bundle_detail(ftb_doc, room_tax_doc)

	# Corner case: if breakfast charge is 0 then don't post any breakfast related transaction
	breakfast_charge_folio_trx = None
	breakfast_price = float(int(effective_nett_breakfast))
	if breakfast_price > 0:
		breakfast_charge_debit_account, breakfast_charge_credit_account = get_accounts_from_id(
			'Breakfast Charge'
		)
		breakfast_charge_folio_trx = frappe.new_doc('Inn Folio Transaction')
		breakfast_charge_folio_trx.flag = 'Debit'
		breakfast_charge_folio_trx.is_void = 0
		breakfast_charge_folio_trx.idx = get_idx(folio_id)
		breakfast_charge_folio_trx.transaction_type = 'Breakfast Charge'
		breakfast_charge_folio_trx.amount = breakfast_price
		accumulated_amount += breakfast_price
		breakfast_charge_folio_trx.debit_account = breakfast_charge_debit_account
		breakfast_charge_folio_trx.credit_account = breakfast_charge_credit_account
		breakfast_charge_folio_trx.remark = (
			'Room Charge: Breakfast (Nett): ' + room_id + ' - ' + audit_date_str
		)
		breakfast_charge_folio_trx.parent = folio_id
		breakfast_charge_folio_trx.parenttype = 'Inn Folio'
		breakfast_charge_folio_trx.parentfield = 'folio_transaction'
		breakfast_charge_folio_trx.ftb_id = ftb_doc.name
		breakfast_charge_folio_trx.insert()

		_append_bundle_detail(ftb_doc, breakfast_charge_folio_trx)

		if is_channel_commision and float(int(channel.breakfast_cashback)) > 0:
			breakfast_commission = frappe.new_doc('Inn Folio Transaction')
			breakfast_commission.flag = 'Debit'
			breakfast_commission.is_void = 0
			breakfast_commission.idx = get_idx(folio_id)
			breakfast_commission.transaction_type = posting_settings.profit_sharing_transaction_type
			breakfast_commission.amount = float(int(channel.breakfast_cashback))
			accumulated_amount += float(int(channel.breakfast_cashback))
			breakfast_commission.credit_account = posting_settings.profit_sharing_account
			breakfast_commission.debit_account = breakfast_charge_debit_account
			breakfast_commission.remark = (
				'Commission ' + channel.name + ' : ' + room_id + ' - ' + audit_date_str
			)
			breakfast_commission.parent = folio_id
			breakfast_commission.parenttype = 'Inn Folio'
			breakfast_commission.parentfield = 'folio_transaction'
			breakfast_commission.ftb_id = ftb_doc.name
			breakfast_commission.insert()

			_append_bundle_detail(ftb_doc, breakfast_commission)

		# Posting Breakfast Tax/Service
		breakfast_tb_id, breakfast_tb_amount, _ = calculate_inn_tax_and_charges(
			effective_nett_breakfast, effective_breakfast_tax
		)
		for index, breakfast_tax_item_name in enumerate(breakfast_tb_id or []):
			if not breakfast_tb_amount[index]:
				continue
			breakfast_tax_doc = frappe.new_doc('Inn Folio Transaction')
			breakfast_tax_doc.flag = 'Debit'
			breakfast_tax_doc.is_void = 0
			breakfast_tax_doc.idx = get_idx(folio_id)
			breakfast_tax_doc.transaction_type = 'Breakfast Charge Tax/Service'
			breakfast_tax_doc.amount = breakfast_tb_amount[index]
			accumulated_amount += breakfast_tb_amount[index]
			breakfast_tax_doc.credit_account = frappe.get_doc(
				'Inn Tax Breakdown', breakfast_tax_item_name
			).breakdown_account
			breakfast_tax_doc.debit_account = breakfast_charge_debit_account
			breakfast_tax_doc.remark = (
				'Breakfast Charge Tax Room Rate '
				+ breakfast_tax_item_name
				+ ' : '
				+ room_id
				+ ' - '
				+ audit_date_str
			)
			breakfast_tax_doc.parent = folio_id
			breakfast_tax_doc.parenttype = 'Inn Folio'
			breakfast_tax_doc.parentfield = 'folio_transaction'
			breakfast_tax_doc.ftb_id = ftb_doc.name
			breakfast_tax_doc.insert()

			_append_bundle_detail(ftb_doc, breakfast_tax_doc)

	_apply_rounding_plug(
		reservation=reservation,
		room_charge_folio_trx=room_charge_folio_trx,
		breakfast_charge_folio_trx=breakfast_charge_folio_trx,
		fdc_folio_trx_tax_name=fdc_folio_trx_tax_name,
		accumulated_amount=accumulated_amount,
		effective_room_tax=effective_room_tax,
	)

	# Resave Bundle to save Detail
	ftb_doc.save()

	posted = frappe.new_doc('Inn Room Charge Posted')
	posted.reservation_id = reservation_id
	posted.folio_id = folio_id
	posted.room_id = room_id
	posted.customer_id = customer_id
	posted.room_rate_id = reservation.room_rate
	posted.actual_room_rate = reservation.actual_room_rate
	posted.folio_transaction_id = room_charge_folio_trx.name
	posted.actual_room_rate_tax = effective_room_tax
	posted.nett_actual_room_rate = room_charge_folio_trx.amount
	posted.nett_actual_breakfast_rate = (
		breakfast_charge_folio_trx.amount if breakfast_charge_folio_trx is not None else 0.0
	)
	posted.is_exclude_tax = 1 if is_exclude_tax else 0
	posted.audit_date = getdate(audit_date) if audit_date else None
	posted.charge_type = charge_type
	posted.is_active = 1
	posted.parent = parent_id
	posted.parentfield = 'already_posted'
	posted.parenttype = 'Inn Room Charge Posting'
	room_charge_posting_doc.append('already_posted', posted)
	_insert_snapshot_now(posted)

	tobe_name = item.get('name')
	if tobe_name:
		room_charge_posting_doc.tobe_posted = [
			row for row in (room_charge_posting_doc.tobe_posted or []) if row.name != tobe_name
		]
		if frappe.db.exists('Inn Room Charge To Be Posted', tobe_name):
			frappe.delete_doc('Inn Room Charge To Be Posted', tobe_name)

	return '<li>' + room_charge_folio_trx.remark + '</li>'


def _parse_tobe_posted_list(tobe_posted_list):
	if isinstance(tobe_posted_list, str):
		return json.loads(tobe_posted_list)
	return list(tobe_posted_list)


def _resolve_audit_date(room_charge_posting_doc):
	audit_date = room_charge_posting_doc.audit_date or get_last_audit_date()
	return audit_date


def _snapshot_active_key(reservation_id, room_id, audit_date, charge_type='Room Charge'):
	"""Python mirror of the generated active_key column expression."""
	reservation_id = str(reservation_id or '')
	room_id = str(room_id or '')
	charge_type = str(charge_type or '')
	if (
		not reservation_id.strip()
		or not room_id.strip()
		or not audit_date
		or not charge_type.strip()
	):
		return None
	return '|'.join([reservation_id, room_id, getdate(audit_date).isoformat(), charge_type])


def _mark_snapshots_inactive(names):
	if not names:
		return
	frappe.db.sql(
		"""update `tabInn Room Charge Posted`
		   set is_active = 0
		   where name in %s""",
		(list(names),),
	)


def _deactivate_stale_snapshots_for_key(
	reservation_id, room_id, audit_date, charge_type='Room Charge'
):
	"""Release the active key when only a stale (voided/orphaned) snapshot holds it.

	Active snapshots keep the key so the UNIQUE index can reject a racing
	duplicate; stale snapshots are marked inactive (active_key becomes NULL) so
	a corrected re-post is allowed. Callers still rely on the UNIQUE index for
	the cross-posting race.
	"""
	active_key = _snapshot_active_key(reservation_id, room_id, audit_date, charge_type)
	if not active_key:
		return []
	rows = frappe.db.sql(
		"""select name, folio_transaction_id, reservation_id, room_id, charge_type
		   from `tabInn Room Charge Posted`
		   where active_key = %s""",
		(active_key,),
		as_dict=True,
	)
	stale = [
		row.name
		for row in rows
		if not _is_snapshot_active(row, charge_type=row.charge_type or charge_type)
	]
	if stale:
		_mark_snapshots_inactive(stale)
	return stale


def _insert_snapshot_now(posted):
	"""Persist the snapshot inside the current per-night savepoint.

	The generated active_key UNIQUE index is checked here, so a cross-posting
	race raises a duplicate-key error while only this night's side effects are
	in the savepoint. The batch handler turns that into an "already posted"
	skip and continues with the rest of the batch.
	"""
	try:
		posted.db_insert()
	except Exception:
		# Document.db_insert() wraps a MariaDB unique violation in
		# UniqueValidationError after msgprinting a field-level message; the
		# duplicate is an expected race outcome here, so drop that noise.
		try:
			message_log = frappe.get_message_log()
			if message_log and 'unique' in str(message_log[-1]).lower():
				frappe.clear_last_message()
		except Exception:
			pass
		raise


def _is_duplicate_active_snapshot_error(exc):
	"""Return True when exc is the unique active_key duplicate-key error."""
	seen = set()
	stack = [exc]
	texts = []
	while stack:
		current = stack.pop()
		if id(current) in seen:
			continue
		seen.add(id(current))
		texts.append(str(current))
		for attr in ('__cause__', '__context__'):
			cause = getattr(current, attr, None)
			if isinstance(cause, BaseException):
				stack.append(cause)
		for arg in getattr(current, 'args', ()):
			if isinstance(arg, BaseException):
				stack.append(arg)
	text = '\n'.join(texts)
	return 'uniq_active_room_charge_key' in text or (
		'active_key' in text and ('Duplicate entry' in text or '1062' in text)
	)


def _is_snapshot_active(row, charge_type='Room Charge'):
	"""Return True when the snapshot is live or is an unlinked legacy snapshot.

	A snapshot whose folio transaction was voided (``is_void = 1``), deleted
	(orphaned snapshot), cancelled with its folio (``status = Cancel``), or
	replaced by another charge type is stale. A legacy snapshot with a blank
	``folio_transaction_id`` cannot be verified, so treat it conservatively as
	active: never prune historical rows or allow a duplicate posting for its key.
	"""
	is_active = (
		row.get('is_active', 1) if isinstance(row, dict) else getattr(row, 'is_active', 1)
	)
	if is_active is not None and not cint(is_active):
		return False
	trx_id = row.get('folio_transaction_id') if isinstance(row, dict) else getattr(row, 'folio_transaction_id', None)
	trx_id = str(trx_id).strip() if trx_id else ''
	if not trx_id:
		# Legacy snapshot with no stored link; preserve it and block duplicates.
		return True
	trx = frappe.db.get_value(
		'Inn Folio Transaction',
		trx_id,
		['name', 'transaction_type', 'is_void', 'parent'],
		as_dict=True,
	)
	if not trx or trx.is_void:
		return False
	if (trx.transaction_type or '') != charge_type:
		return False
	folio_status = frappe.db.get_value('Inn Folio', trx.parent, 'status')
	if folio_status == 'Cancel':
		return False
	return True


def _is_room_charge_already_posted(
	room_charge_posting_doc, reservation_id, room_id, audit_date, charge_type='Room Charge'
):
	"""Idempotency key: (reservation, room, audit date, charge type), active only.

	Voided or orphaned snapshots are ignored so a corrected re-post is allowed.
	"""
	if not reservation_id or not room_id:
		return False

	for row in room_charge_posting_doc.already_posted or []:
		if (
			row.reservation_id == reservation_id
			and row.room_id == room_id
			and _is_snapshot_active(row, charge_type)
		):
			return True

	if not audit_date:
		return False

	existing = frappe.db.sql(
		"""select p.name
		   from `tabInn Room Charge Posted` p
		   inner join `tabInn Room Charge Posting` rcp on rcp.name = p.parent
		   left join `tabInn Folio Transaction` ft on ft.name = p.folio_transaction_id
		   left join `tabInn Folio` f on f.name = ft.parent
		   where p.parenttype = 'Inn Room Charge Posting'
		     and rcp.audit_date = %s
		     and p.reservation_id = %s
		     and p.room_id = %s
		     and coalesce(p.is_active, 1) = 1
		     and (
		       trim(coalesce(p.folio_transaction_id, '')) = ''
		       or (
		         ft.name is not null
		         and ft.transaction_type = %s
		         and coalesce(ft.is_void, 0) = 0
		         and coalesce(f.status, 'Open') != 'Cancel'
		       )
		     )
		   limit 1""",
		(audit_date, reservation_id, room_id, charge_type),
		as_dict=True,
	)
	return bool(existing)


def _format_skipped(reservation_id, room_id, reason):
	label = frappe.utils.escape_html(str(reservation_id or '(unknown)'))
	room = frappe.utils.escape_html(str(room_id or ''))
	reason_html = frappe.utils.escape_html(str(reason or ''))
	room_part = ' (room {0})'.format(room) if room else ''
	return '<li><b>Skipped</b> {0}{1}: {2}</li>'.format(label, room_part, reason_html)


def _log_posting_skipped(context, parent_id, audit_date, exc):
	context = context or {}
	reservation_id = context.get('reservation_id') or context.get('name') or ''
	room_id = context.get('room_id') or ''
	folio_id = context.get('folio_id') or ''
	title = getattr(exc, 'error_title', None) or (
		'Room Charge Posting Skipped: {0}'.format(reservation_id or 'unknown')
	)
	detail = (
		'Room Charge posting skipped for reservation {reservation_id} (room {room_id}, folio {folio_id}, '
		'posting {parent_id}, audit date {audit_date}). Reason: {reason}. '
		'Only this reservation/night was skipped; the rest of the batch continues to post. '
		'The row remains in Inn Room Charge To Be Posted for correction and retry.'
	).format(
		reservation_id=reservation_id or '(unknown)',
		room_id=room_id or '(unknown)',
		folio_id=folio_id or '(unknown)',
		parent_id=parent_id,
		audit_date=audit_date or '(unknown)',
		reason=str(exc).rstrip('.'),
	)
	if not isinstance(exc, RoomChargePostingGuardError):
		detail += '\n\n' + frappe.get_traceback()
	frappe.logger('inn').error(detail)
	log_kwargs = {}
	if reservation_id and frappe.db.exists('Inn Reservation', reservation_id):
		log_kwargs = {
			'reference_doctype': 'Inn Reservation',
			'reference_name': reservation_id,
		}
	frappe.log_error(title=title, message=detail, **log_kwargs)


def _require_posting_permission(room_charge_posting_doc):
	"""Require write permission on the specific posting being posted/retried.

	Posting modifies an existing Inn Room Charge Posting and its children (the
	same write permission that previously guarded the final save), so gate on
	document-scoped write permission rather than create permission. This keeps
	roles that could post before (including write-only posting roles) working
	while read-only viewers are denied before any transaction or save.
	"""
	if not frappe.has_permission(
		'Inn Room Charge Posting', 'write', doc=room_charge_posting_doc
	):
		frappe.throw(
			frappe._('You do not have permission to post Room Charges.'),
			frappe.PermissionError,
		)


def _lock_posting_row(parent_id):
	"""Acquire a SELECT ... FOR UPDATE row lock on the posting before reading it."""
	locked = frappe.db.sql(
		"""select name from `tabInn Room Charge Posting`
		   where name = %s
		   for update""",
		(parent_id,),
		as_dict=True,
	)
	if not locked:
		frappe.throw(
			frappe._('Inn Room Charge Posting {0} not found.').format(parent_id),
			frappe.DoesNotExistError,
		)


def _run_posting_batch(parent_id, raw_items, individual=False):
	"""Post pending rows for an Open or Closed posting.

	Closed postings deliberately retain pending rows so night audit can continue
	when a guard skips a broken reservation/night; the UI offers a "Post Pending
	Rows" action on Closed documents to retry after correction.
	"""
	# Check document-scoped write permission before taking any lock, so read-only
	# viewers are denied without acquiring the posting row lock (and without
	# writing anything). Then take the single explicit posting-row lock; snapshot,
	# folio, transaction and total reads remain non-locking.
	room_charge_posting_doc = frappe.get_doc('Inn Room Charge Posting', parent_id)
	_require_posting_permission(room_charge_posting_doc)
	_lock_posting_row(parent_id)
	posting_settings = _load_posting_settings()
	# Drop stale voided/orphaned snapshots from this document before posting so
	# they neither block a corrected re-post nor distort already_posted_total.
	active_already_posted = []
	stale_already_posted_names = []
	for row in room_charge_posting_doc.already_posted or []:
		if _is_snapshot_active(row):
			active_already_posted.append(row)
		elif row.name:
			stale_already_posted_names.append(row.name)
	room_charge_posting_doc.already_posted = active_already_posted
	if stale_already_posted_names:
		_mark_snapshots_inactive(stale_already_posted_names)
	posting_changed = bool(stale_already_posted_names)
	audit_date = _resolve_audit_date(room_charge_posting_doc)
	if not audit_date:
		audit_date = get_last_audit_date()
	audit_date_str = audit_date.strftime('%d-%m-%Y') if audit_date else ''
	return_value = ''

	for raw_item in raw_items:
		if individual:
			item_name = raw_item
		else:
			item_name = raw_item.get('name') if isinstance(raw_item, dict) else None

		if individual and not item_name:
			return_value += _format_skipped(
				'', '', 'missing Inn Room Charge To Be Posted name; nothing posted.'
			)
			continue
		if individual and not frappe.db.exists('Inn Room Charge To Be Posted', item_name):
			return_value += _format_skipped(
				item_name, '', 'already posted or no longer pending; replay skipped (nothing posted).'
			)
			continue

		context = {'name': item_name} if individual else dict(raw_item or {})
		saved_posted = list(room_charge_posting_doc.already_posted or [])
		saved_tobe = list(room_charge_posting_doc.tobe_posted or [])
		savepoint = 'rcp_' + frappe.generate_hash(length=12)
		frappe.db.savepoint(savepoint)
		try:
			item_doc = None
			if item_name and frappe.db.exists('Inn Room Charge To Be Posted', item_name):
				item_doc = frappe.get_doc('Inn Room Charge To Be Posted', item_name)
				if item_doc.parent != parent_id:
					raise frappe.ValidationError(
						'Inn Room Charge To Be Posted row {0} belongs to posting {1}, not {2}.'.format(
							item_name, item_doc.parent, parent_id
						)
					)
				context = item_doc.as_dict()
			elif individual:
				raise frappe.ValidationError(
					'Inn Room Charge To Be Posted row {0} not found.'.format(item_name)
				)

			if _is_room_charge_already_posted(
				room_charge_posting_doc,
				context.get('reservation_id'),
				context.get('room_id'),
				audit_date,
			):
				frappe.db.release_savepoint(savepoint)
				return_value += _format_skipped(
					context.get('reservation_id') or item_name,
					context.get('room_id') or '',
					'already posted for audit date {0}; replay skipped (no duplicate postings).'.format(
						audit_date
					),
				)
				continue

			if item_doc is None:
				raise frappe.ValidationError(
					'Inn Room Charge To Be Posted row {0} is missing or not part of posting {1}; '
					'nothing was posted.'.format(item_name or '(no name)', parent_id)
				)

			_deactivate_stale_snapshots_for_key(
				context.get('reservation_id'),
				context.get('room_id'),
				audit_date,
				charge_type='Room Charge',
			)

			return_value += _post_single_room_charge(
				item=context,
				parent_id=parent_id,
				room_charge_posting_doc=room_charge_posting_doc,
				posting_settings=posting_settings,
				audit_date_str=audit_date_str,
				audit_date=audit_date,
				charge_type='Room Charge',
			)
			posting_changed = True
			frappe.db.release_savepoint(savepoint)
		except Exception as exc:
			frappe.db.rollback(save_point=savepoint)
			room_charge_posting_doc.already_posted = saved_posted
			room_charge_posting_doc.tobe_posted = saved_tobe
			if _is_duplicate_active_snapshot_error(exc):
				return_value += _format_skipped(
					context.get('reservation_id') or item_name or '',
					context.get('room_id') or '',
					'already posted for audit date {0}; replay skipped '
					'(no duplicate postings).'.format(audit_date),
				)
				continue
			_log_posting_skipped(context, parent_id, audit_date, exc)
			return_value += _format_skipped(
				context.get('reservation_id') or item_name or '',
				context.get('room_id') or '',
				str(exc),
			)
			continue

	if posting_changed:
		room_charge_posting_doc.save()
		calculate_already_posted_total(room_charge_posting_doc.name)

	return return_value


@frappe.whitelist()
def post_individual_room_charges(parent_id, tobe_posted_list):
	return _run_posting_batch(
		parent_id, _parse_tobe_posted_list(tobe_posted_list), individual=True
	)


@frappe.whitelist()
def post_room_charges(parent_id, tobe_posted_list):
	return _run_posting_batch(
		parent_id, _parse_tobe_posted_list(tobe_posted_list), individual=False
	)


def calculate_already_posted_total(room_charge_posting_id):
	total = 0.0
	doc = frappe.get_doc('Inn Room Charge Posting', room_charge_posting_id)
	posted = doc.get('already_posted')
	if len(posted) > 0:
		for item in posted:
			total += item.actual_room_rate

	frappe.db.set_value('Inn Room Charge Posting', doc.name, 'already_posted_total', total)


def recalculate_nett_charge(reservation_doc):
	room_tax_name, new_room_charge, breakfast_tax_name, new_breakfast_charge = (
		recalculate_tax_by_exclude_tax(reservation_doc)
	)
	reservation_doc.actual_room_rate_tax = room_tax_name
	reservation_doc.nett_actual_room_rate = new_room_charge
	reservation_doc.actual_breakfast_rate_tax = breakfast_tax_name
	reservation_doc.nett_actual_breakfast_rate = new_breakfast_charge
	return reservation_doc


def recalculate_tax_by_exclude_tax(reservation_doc):
	"""Delegate to the single canonical server-side breakdown helper."""
	room_tax, nett_room, bf_tax, nett_bf, _ = compute_effective_rate_breakdown(
		room_rate_id=reservation_doc.room_rate,
		actual_room_rate=reservation_doc.actual_room_rate,
		channel=reservation_doc.channel,
		apply_exclude_tax=True,
	)
	return room_tax, nett_room, bf_tax, nett_bf
