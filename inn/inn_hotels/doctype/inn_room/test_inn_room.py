# -*- coding: utf-8 -*-
# Copyright (c) 2020, Core Initiative and Contributors
# See license.txt
"""Tests for inn_room.py housekeeping helpers and room-status audit trail.

These tests run against a real Frappe bench (they use frappe.db directly) and
follow the same pattern as the rest of the repo (raw SQL setup, unittest).

Verifies:
- _set_room_status writes the correct Version row shape for every housekeeping
  transition (VD->VC, VC->VR, OD->OC, VR->VD, VC->VD, OC->OD).
- Plain Housekeeping role is refused VC->VR with a clear failure message.
- DND / Double Lock door status causes a clean attempt to fail.
- Role detection is set-based, not order-dependent.
"""
from __future__ import unicode_literals

import json
import unittest

import frappe
from frappe.utils import now

from inn.inn_hotels.doctype.inn_room.inn_room import (
	_set_room_status,
	update_room_status,
	update_single_room_status,
)

# ---------------------------------------------------------------------------
# Helper: a context manager that temporarily sets frappe.session.user roles.
# ---------------------------------------------------------------------------
class _RolesForTest(object):
	"""Context manager to temporarily replace frappe.session.user and roles.

	Usage:
	    with _RolesForTest("Housekeeping", "Housekeeping Assistant"):
	        ...
	"""
	def __init__(self, *roles):
		self.roles = list(roles)
		self._orig_user = None
		self._orig_roles = None

	def __enter__(self):
		self._orig_user = frappe.session.user
		self._orig_roles = list(frappe.get_roles(frappe.session.user))
		frappe.set_user("Administrator")
		# Monkey-patch get_roles to return only the requested set.
		self._orig_get_roles = frappe.get_roles
		frappe.get_roles = lambda user=None: self.roles
		return self

	def __exit__(self, *args):
		frappe.get_roles = self._orig_get_roles
		frappe.set_user(self._orig_user)


class TestInnRoom(unittest.TestCase):
	"""The legacy placeholder — kept per task instructions to extend, not replace."""

	def setUp(self):
		"""Delete test rooms and Version rows from previous runs."""
		self._clean()

	def tearDown(self):
		self._clean()

	def _clean(self):
		for room in (self._room_name("VD"), self._room_name("VC"),
		             self._room_name("VR"), self._room_name("OD"),
		             self._room_name("OC"), self._room_name("OO")):
			frappe.db.sql("delete from `tabVersion` where docname = %s", room)
			frappe.db.sql("delete from `tabInn Room` where name = %s", room)
		frappe.db.commit()

	def _room_name(self, suffix):
		return "_T-" + suffix

	def _add_room(self, name, room_status="Vacant Dirty", door_status="No Status"):
		frappe.db.sql(
			"""insert ignore into `tabInn Room`
			   (name, creation, modified, modified_by, owner, docstatus, idx,
			    room_status, door_status)
			   values (%s, now(), now(), 'Administrator', 'Administrator', 0, 0,
			           %s, %s)""",
			(name, room_status, door_status),
		)
		frappe.db.commit()

	def _version_count(self, room):
		return frappe.db.count("Version", {"ref_doctype": "Inn Room", "docname": room})

	def _last_version_data(self, room):
		"""Return the most recent Version row's data dict for *room*."""
		names = frappe.db.get_all(
			"Version",
			filters={"ref_doctype": "Inn Room", "docname": room},
			order_by="creation desc",
			limit=1,
			pluck="name",
		)
		if not names:
			return None
		v = frappe.get_doc("Version", names[0])
		return json.loads(v.data)

	# ------------------------------------------------------------------
	# _set_room_status unit-level tests (direct call, no role check)
	# ------------------------------------------------------------------
	def test_set_room_status_vd_to_vc_writes_version(self):
		room = self._room_name("VD")
		self._add_room(room, "Vacant Dirty")
		self.assertEqual(self._version_count(room), 0)

		_set_room_status(room, "Vacant Clean", "test_vd_to_vc")

		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Clean")
		self.assertEqual(self._version_count(room), 1)
		data = self._last_version_data(room)
		self.assertEqual(data["changed"], [["room_status", "Vacant Dirty", "Vacant Clean"]])
		self.assertEqual(data["added"], [])
		self.assertEqual(data["removed"], [])
		self.assertEqual(data["row_changed"], [])
		self.assertIsNone(data.get("data_import"))
		self.assertEqual(data.get("updater_reference", {}).get("label"), "test_vd_to_vc")

	def test_set_room_status_vc_to_vr_writes_version(self):
		room = self._room_name("VC")
		self._add_room(room, "Vacant Clean")
		self.assertEqual(self._version_count(room), 0)

		_set_room_status(room, "Vacant Ready", "test_vc_to_vr")

		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Ready")
		self.assertEqual(self._version_count(room), 1)
		data = self._last_version_data(room)
		self.assertEqual(data["changed"], [["room_status", "Vacant Clean", "Vacant Ready"]])

	def test_set_room_status_od_to_oc_writes_version(self):
		room = self._room_name("OD")
		self._add_room(room, "Occupied Dirty")
		self.assertEqual(self._version_count(room), 0)

		_set_room_status(room, "Occupied Clean", "test_od_to_oc")

		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Occupied Clean")
		self.assertEqual(self._version_count(room), 1)
		data = self._last_version_data(room)
		self.assertEqual(data["changed"], [["room_status", "Occupied Dirty", "Occupied Clean"]])

	def test_set_room_status_vr_to_vd_writes_version(self):
		room = self._room_name("VR")
		self._add_room(room, "Vacant Ready")
		self.assertEqual(self._version_count(room), 0)

		_set_room_status(room, "Vacant Dirty", "test_vr_to_vd")

		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Dirty")
		self.assertEqual(self._version_count(room), 1)
		data = self._last_version_data(room)
		self.assertEqual(data["changed"], [["room_status", "Vacant Ready", "Vacant Dirty"]])

	def test_set_room_status_vc_to_vd_writes_version(self):
		room = self._room_name("VC")
		self._add_room(room, "Vacant Clean")
		self.assertEqual(self._version_count(room), 0)

		_set_room_status(room, "Vacant Dirty", "test_vc_to_vd")

		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Dirty")
		self.assertEqual(self._version_count(room), 1)
		data = self._last_version_data(room)
		self.assertEqual(data["changed"], [["room_status", "Vacant Clean", "Vacant Dirty"]])

	def test_set_room_status_oc_to_od_writes_version(self):
		room = self._room_name("OC")
		self._add_room(room, "Occupied Clean")
		self.assertEqual(self._version_count(room), 0)

		_set_room_status(room, "Occupied Dirty", "test_oc_to_od")

		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Occupied Dirty")
		self.assertEqual(self._version_count(room), 1)
		data = self._last_version_data(room)
		self.assertEqual(data["changed"], [["room_status", "Occupied Clean", "Occupied Dirty"]])

	def test_set_room_status_noop_writes_nothing(self):
		room = self._room_name("VD")
		self._add_room(room, "Vacant Dirty")
		self.assertEqual(self._version_count(room), 0)

		_set_room_status(room, "Vacant Dirty", "test_noop")

		# No change, no version
		self.assertEqual(self._version_count(room), 0)

	# ------------------------------------------------------------------
	# update_single_room_status role-based tests
	# ------------------------------------------------------------------
	def test_single_vc_to_vr_with_supervisor_role(self):
		"""Housekeeping + Supervisor -> VC->VR IS allowed."""
		room = self._room_name("VC")
		self._add_room(room, "Vacant Clean")
		self.assertEqual(self._version_count(room), 0)

		with _RolesForTest("Housekeeping", "Housekeeping Supervisor"):
			result = update_single_room_status(room, "clean")

		self.assertIn("Status updated successfully", result)
		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Ready")
		self.assertEqual(self._version_count(room), 1)

	def test_single_vc_to_vr_with_assistant_role(self):
		"""Housekeeping + Assistant -> VC->VR IS allowed."""
		room = self._room_name("VC")
		self._add_room(room, "Vacant Clean")
		self.assertEqual(self._version_count(room), 0)

		with _RolesForTest("Housekeeping", "Housekeeping Assistant"):
			result = update_single_room_status(room, "clean")

		self.assertIn("Status updated successfully", result)
		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Ready")
		self.assertEqual(self._version_count(room), 1)

	def test_single_vc_to_vr_plain_housekeeping_refused(self):
		"""ONLY Housekeeping role -> VC->VR must fail with a message."""
		room = self._room_name("VC")
		self._add_room(room, "Vacant Clean")
		self.assertEqual(self._version_count(room), 0)

		with _RolesForTest("Housekeeping"):
			result = update_single_room_status(room, "clean")

		self.assertIn("only a Housekeeping Supervisor, Housekeeping Assistant, or Administrator", result)
		# Status must NOT have changed
		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Clean")
		# No Version row
		self.assertEqual(self._version_count(room), 0)

	def test_single_vc_to_vr_administrator_allowed(self):
		"""Administrator role -> VC->VR IS allowed."""
		room = self._room_name("VC")
		self._add_room(room, "Vacant Clean")
		self.assertEqual(self._version_count(room), 0)

		with _RolesForTest("Administrator"):
			result = update_single_room_status(room, "clean")

		self.assertIn("Status updated successfully", result)
		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Ready")
		self.assertEqual(self._version_count(room), 1)

	def test_single_vd_to_vc_any_housekeeping_role(self):
		"""VD->VC is allowed for plain Housekeeping role."""
		room = self._room_name("VD")
		self._add_room(room, "Vacant Dirty")
		self.assertEqual(self._version_count(room), 0)

		with _RolesForTest("Housekeeping"):
			result = update_single_room_status(room, "clean")

		self.assertIn("Status updated successfully", result)
		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Clean")
		self.assertEqual(self._version_count(room), 1)

	# ------------------------------------------------------------------
	# Door status tests
	# ------------------------------------------------------------------
	def test_single_clean_dnd_refused(self):
		"""Do Not Disturb door -> clean must fail with explanation."""
		room = self._room_name("VD")
		self._add_room(room, "Vacant Dirty", door_status="Do Not Disturb")
		self.assertEqual(self._version_count(room), 0)

		with _RolesForTest("Housekeeping", "Housekeeping Supervisor"):
			result = update_single_room_status(room, "clean")

		self.assertIn("cannot clean room", result.lower())
		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Dirty")
		self.assertEqual(self._version_count(room), 0)

	def test_single_clean_double_lock_refused(self):
		"""Double Lock door -> clean must fail with explanation."""
		room = self._room_name("VD")
		self._add_room(room, "Vacant Dirty", door_status="Double Lock")
		self.assertEqual(self._version_count(room), 0)

		with _RolesForTest("Housekeeping", "Housekeeping Supervisor"):
			result = update_single_room_status(room, "clean")

		self.assertIn("cannot clean room", result.lower())
		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Dirty")
		self.assertEqual(self._version_count(room), 0)

	# ------------------------------------------------------------------
	# Bulk update_room_status tests
	# ------------------------------------------------------------------
	def test_bulk_vd_to_vc_writes_version(self):
		room = self._room_name("VD")
		self._add_room(room, "Vacant Dirty")
		self.assertEqual(self._version_count(room), 0)

		with _RolesForTest("Housekeeping"):
			result = update_room_status(json.dumps([room]), "clean")

		self.assertIn("All Room status updated successfully", result)
		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Clean")
		self.assertEqual(self._version_count(room), 1)

	def test_bulk_dnd_rooms_appear_in_failed_list(self):
		"""Rooms with DND door must appear in the failed list, not silently skipped."""
		room = self._room_name("VD")
		self._add_room(room, "Vacant Dirty", door_status="Do Not Disturb")
		self.assertEqual(self._version_count(room), 0)

		with _RolesForTest("Housekeeping"):
			result = update_room_status(json.dumps([room]), "clean")

		self.assertIn("Some Rooms status updated", result)
		self.assertIn(room, result)
		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Dirty")
		self.assertEqual(self._version_count(room), 0)

	def test_bulk_vc_to_vr_plain_housekeeping_appears_in_failed(self):
		"""Plain Housekeeping role in bulk -> VC->VR must land in failed list."""
		room = self._room_name("VC")
		self._add_room(room, "Vacant Clean")
		self.assertEqual(self._version_count(room), 0)

		with _RolesForTest("Housekeeping"):
			result = update_room_status(json.dumps([room]), "clean")

		self.assertIn("Some Rooms status updated", result)
		self.assertIn(room, result)
		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Clean")
		self.assertEqual(self._version_count(room), 0)

	# ------------------------------------------------------------------
	# Role-order independence (the D1 bug)
	# ------------------------------------------------------------------
	def test_role_order_does_not_affect_vc_to_vr(self):
		"""The last role in the list must not decide: set membership is used."""
		room = self._room_name("VC")
		self._add_room(room, "Vacant Clean")
		self.assertEqual(self._version_count(room), 0)

		# "Housekeeping" comes AFTER "Housekeeping Supervisor" — the old loop
		# would reset all flags and refuse. Set-based code allows it.
		with _RolesForTest("Housekeeping Supervisor", "Housekeeping"):
			result = update_single_room_status(room, "clean")

		self.assertIn("Status updated successfully", result)
		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Ready")
		self.assertEqual(self._version_count(room), 1)

	def test_role_order_does_not_affect_vc_to_vr_bulk(self):
		"""Same role-order test but for the bulk function."""
		room = self._room_name("VC")
		self._add_room(room, "Vacant Clean")
		self.assertEqual(self._version_count(room), 0)

		with _RolesForTest("Housekeeping", "Housekeeping Supervisor"):
			result = update_room_status(json.dumps([room]), "clean")

		self.assertIn("All Room status updated successfully", result)
		self.assertEqual(frappe.db.get_value("Inn Room", room, "room_status"), "Vacant Ready")
		self.assertEqual(self._version_count(room), 1)
