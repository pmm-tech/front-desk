# -*- coding: utf-8 -*-
# Copyright (c) 2020, Core Initiative and contributors
# For license information, please see license.txt

from __future__ import unicode_literals

import json
import frappe
from frappe.exceptions import DoesNotExistError
from frappe.model.document import Document
from datetime import date, timedelta
from dateutil.parser import parse

class InnRoom(Document):
	pass

@frappe.whitelist()
def get_max_floor():
	return frappe.db.get_single_value("Inn Hotels Setting", "number_of_floor")

@frappe.whitelist()
def copy_amenities_template(amenities_type_id):
	amenities_list = frappe.get_all('Inn Amenities', filters={'parent': amenities_type_id}, fields=['*'])
	return amenities_list


def calculate_total_amenities_cost(doc, method):
	amenities_list = doc.get('amenities')
	total_cost = 0.0
	for item in amenities_list:
		item_price = frappe.db.get_value('Item Price',
										 {'item_code': item.item, 'item_name': item.item, 'buying': 1},
										 ['price_list_rate'])
		total_cost += float(item_price) * float(item.qty)

	doc.total_amenities_cost = total_cost


@frappe.whitelist()
def get_room_status(room_id):
	return frappe.db.get_value('Inn Room', {'name': room_id}, "room_status")


@frappe.whitelist()
def get_all_inn_room():
	return frappe.db.get_all('Inn Room',
							 fields=['name', 'room_type', 'bed_type', 'allow_smoke', 'view', 'room_status'],
							 order_by='name asc')

def _set_room_status(room, new_status, source):
	"""Write room_status via direct DB set_value AND insert a Version row so
	the change appears on the Inn Room form timeline.

	Keeps `frappe.db.set_value` (does NOT use doc.save()) to avoid the
	`calculate_total_amenities_cost` validate hook (which crashes when an
	amenity has no buying Item Price) and TimestampMismatchError on bulk
	saves.
	"""
	old = frappe.db.get_value("Inn Room", room, "room_status")
	if old == new_status:
		return

	frappe.db.set_value("Inn Room", room, "room_status", new_status)

	# Insert a Version row with the same JSON shape that Frappe 15's
	# Version.set_diff writes (see frappe/core/doctype/version/version.py).
	# Keys: changed, added, removed, row_changed, data_import, updater_reference.
	version_data = frappe.as_json({
		"changed": [["room_status", old, new_status]],
		"added": [],
		"removed": [],
		"row_changed": [],
		"data_import": None,
		"updater_reference": {"doctype": "Inn Room", "docname": room, "label": source},
	})
	frappe.get_doc({
		"doctype": "Version",
		"ref_doctype": "Inn Room",
		"docname": room,
		"data": version_data,
	}).insert(ignore_permissions=True)


@frappe.whitelist()
def update_room_status(rooms, mode):
	is_failed = []

	roles = set(frappe.get_roles(frappe.session.user))
	is_housekeeping_assistant = "Housekeeping Assistant" in roles
	is_housekeeping_supervisor = "Housekeeping Supervisor" in roles
	is_administrator = "Administrator" in roles

	if mode == 'clean':
		for room in  json.loads(rooms):
			door_status = frappe.db.get_value('Inn Room', room, 'door_status')
			room_status = frappe.db.get_value('Inn Room', room, 'room_status')

			if door_status == 'No Status' or door_status == 'Sleeping Out':
				if room_status == 'Vacant Dirty':
					_set_room_status(room, 'Vacant Clean', 'update_room_status')
				elif room_status == 'Occupied Dirty':
					_set_room_status(room, 'Occupied Clean', 'update_room_status')
				elif room_status == 'Vacant Clean' and (is_housekeeping_supervisor or is_housekeeping_assistant or is_administrator):
					_set_room_status(room, 'Vacant Ready', 'update_room_status')
				elif room_status == 'Occupied Clean':
					is_failed.append(room)
				else:
					is_failed.append(room)
			else:
				# Door is DND or Double Lock — cannot clean
				is_failed.append(room)

		if len(is_failed) > 0:
			return 'Some Rooms status updated. Some room status cannot be updated: ' + str(is_failed)
		else:
			return ' All Room status updated successfully.'
	elif mode == 'dirty':
		for room in json.loads(rooms):
			room_status = frappe.db.get_value('Inn Room', room, 'room_status')

			if room_status == 'Vacant Clean' or room_status == 'Vacant Ready':
				_set_room_status(room, 'Vacant Dirty', 'update_room_status')
			elif room_status == 'Occupied Clean':
				_set_room_status(room, 'Occupied Dirty', 'update_room_status')
			else:
				is_failed.append(room)

		if len(is_failed) > 0:
			return 'Some Rooms status updated. Some room status cannot be updated: ' + str(is_failed)
		else:
			return ' All Room status updated successfully.'

@frappe.whitelist()
def update_single_room_status(room, mode):
	if mode not in ["clean", "dirty", "out"]:
		raise ValueError("inappropriate value of mode")

	is_failed = False

	roles = set(frappe.get_roles(frappe.session.user))
	is_housekeeping_assistant = "Housekeeping Assistant" in roles
	is_housekeeping_supervisor = "Housekeeping Supervisor" in roles
	is_administrator = "Administrator" in roles

	if mode == 'clean':
		door_status = frappe.db.get_value('Inn Room', room, 'door_status')
		room_status = frappe.db.get_value('Inn Room', room, 'room_status')
		if door_status == 'No Status' or door_status == 'Sleeping Out':
			if room_status == 'Vacant Dirty':
				_set_room_status(room, 'Vacant Clean', 'update_single_room_status')
			elif room_status == 'Occupied Dirty':
				_set_room_status(room, 'Occupied Clean', 'update_single_room_status')
			elif room_status == 'Vacant Clean':
				if is_housekeeping_supervisor or is_housekeeping_assistant or is_administrator:
					_set_room_status(room, 'Vacant Ready', 'update_single_room_status')
				else:
					return 'Room ' + room + ' is Vacant Clean; only a Housekeeping Supervisor, Housekeeping Assistant, or Administrator can set it to Vacant Ready.'
			else:
				is_failed = True
		else:
			return 'Room ' + room + ' is ' + str(door_status) + '; cannot clean room.'

		if is_failed:
			return 'Room Status cannot be updated. Please try again.'
		else:
			return 'Room ' + room + ' Status updated successfully'

	elif mode == 'dirty':
		room_status = frappe.db.get_value('Inn Room', room, 'room_status')

		if room_status == 'Vacant Clean' or room_status == 'Vacant Ready':
			_set_room_status(room, 'Vacant Dirty', 'update_single_room_status')
		elif room_status == 'Occupied Clean':
			_set_room_status(room, 'Occupied Dirty', 'update_single_room_status')
		else:
			is_failed = True

		if is_failed:
			return 'Room Status cannot be updated. Please try again.'
		else:
			return 'Room ' + room + ' Status updated successfully'
		
	elif mode == "out":
		try:
			last_out = frappe.get_last_doc(doctype="Inn Room Booking", filters={"room_id": room}, order_by="creation desc")
		except DoesNotExistError as e:
			last_out = None

		if last_out == None  or last_out.status in ["Finished", "Canceled"]:
			# if there is none found or the last is already finished or canceled, then make a new one
			room_booking = frappe.new_doc("Inn Room Booking")
			room_booking.start = date.today()
			room_booking.end = date.today() + timedelta(days=1)
			room_booking.room_availability = "Out of Order"
			room_booking.note = "Set out of order by mobile from user: " + frappe.session.user
			room_booking.room_id = room
			room_booking.insert()
			return "Room " + room + " Status updated successfully"
		elif last_out.room_availability == "Stayed":
			# if room is stayed, then room will be set to finish and room set to out of order
			# frontdesk will give guest another room, not from mobile
			last_out.status = "Finished"
			last_out.save()

			room_booking = frappe.new_doc("Inn Room Booking")
			room_booking.start = date.today()
			room_booking.end = date.today() + timedelta(days=1)
			room_booking.room_availability = "Out of Order"
			room_booking.note = "Set out of order by mobile from user: " + frappe.session.user
			room_booking.room_id = room
			room_booking.insert()

		last_out.status = "Finished"
		last_out.save()

		return "Room " + room + " Status updated successfully"
