# -*- coding: utf-8 -*-
# Copyright (c) 2026, Core Initiative and contributors
# For license information, please see license.txt

from __future__ import unicode_literals

import frappe
from frappe.tests.utils import FrappeTestCase

from inn.patches.v1_2 import add_room_charge_posting_unique_key as patch


class TestAddRoomChargePostingUniqueKey(FrappeTestCase):
	def test_pre_migration_duplicate_query_is_read_only_and_runs_on_old_schema(self):
		query = patch.PRE_MIGRATION_ACTIVE_DUPLICATE_QUERY
		lower = query.lower()
		self.assertTrue(query.lstrip().upper().startswith("SELECT"))
		self.assertIn("having count(*) > 1", lower)
		self.assertNotIn("for update", lower)
		self.assertNotIn("lock in share mode", lower)
		# Must work before the patch runs, without referencing new columns.
		self.assertNotIn("active_key", lower)
		self.assertNotIn("is_active", lower)
		rows = frappe.db.sql(query, as_dict=True)
		self.assertIsInstance(rows, list)

	def test_execute_is_idempotent_and_schema_is_installed(self):
		self.assertTrue(patch._column_exists("audit_date"))
		self.assertTrue(patch._column_exists("charge_type"))
		self.assertTrue(patch._column_exists("is_active"))
		self.assertTrue(patch._column_exists(patch.ACTIVE_KEY_COLUMN))
		self.assertTrue(patch._index_exists(patch.ACTIVE_KEY_INDEX))
		summary = patch.execute()
		self.assertTrue(summary.get("skipped"))
		self.assertTrue(patch._index_exists(patch.ACTIVE_KEY_INDEX))
