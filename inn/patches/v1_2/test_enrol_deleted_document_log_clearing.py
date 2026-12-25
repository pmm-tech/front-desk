# -*- coding: utf-8 -*-
# Copyright (c) 2026, Core Initiative and contributors
# For license information, please see license.txt
"""Tests for enrolling Deleted Document in Log Settings (180-day retention)
and requirements.txt packaging compatibility.
"""
from __future__ import unicode_literals

import os
import unittest

import frappe
from frappe.core.doctype.log_settings.log_settings import _supports_log_clearing

from inn import hooks
from inn.patches.v1_2 import enrol_deleted_document_log_clearing as patch_mod


class TestEnrolDeletedDocumentLogClearing(unittest.TestCase):
	def setUp(self):
		self._orig_rows = [
			{"ref_doctype": row.ref_doctype, "days": row.days}
			for row in frappe.get_doc("Log Settings").logs_to_clear
		]
		self._test_deleted_name = "_T_OLD_DELETED_DOC_LOG_CLEARING"
		frappe.db.sql(
			"DELETE FROM `tabDeleted Document` WHERE name = %s",
			(self._test_deleted_name,),
		)
		frappe.db.commit()

	def tearDown(self):
		frappe.db.sql(
			"DELETE FROM `tabDeleted Document` WHERE name = %s",
			(self._test_deleted_name,),
		)
		# Restore Log Settings rows directly so validate() doesn't re-add
		# Deleted Document if it was absent before the test started.
		frappe.db.sql("DELETE FROM `tabLogs To Clear` WHERE parent = 'Log Settings'")
		for idx, row in enumerate(self._orig_rows, start=1):
			frappe.get_doc(
				{
					"doctype": "Logs To Clear",
					"parent": "Log Settings",
					"parenttype": "Log Settings",
					"parentfield": "logs_to_clear",
					"idx": idx,
					"ref_doctype": row["ref_doctype"],
					"days": row["days"],
				}
			).db_insert()
		frappe.db.commit()

	def _remove_deleted_document_row(self):
		frappe.db.sql(
			"DELETE FROM `tabLogs To Clear` WHERE parent = 'Log Settings' AND ref_doctype = 'Deleted Document'"
		)
		frappe.db.commit()

	def test_hooks_declares_deleted_document_180_days(self):
		self.assertEqual(
			hooks.default_log_clearing_doctypes.get("Deleted Document"),
			180,
		)
		hook_map = frappe.get_hooks("default_log_clearing_doctypes", {})
		self.assertIn("Deleted Document", hook_map)
		self.assertEqual(hook_map["Deleted Document"][-1], 180)
		self.assertTrue(_supports_log_clearing("Deleted Document"))

	def test_patch_enrols_deleted_document_with_180_days(self):
		self._remove_deleted_document_row()

		changed = patch_mod.execute()
		self.assertTrue(changed)

		doc = frappe.get_doc("Log Settings")
		matches = [r for r in doc.logs_to_clear if r.ref_doctype == "Deleted Document"]
		self.assertEqual(len(matches), 1)
		self.assertEqual(matches[0].days, 180)

	def test_patch_is_idempotent_and_preserves_custom_retention(self):
		self._remove_deleted_document_row()
		doc = frappe.get_doc("Log Settings")
		doc.register_doctype("Deleted Document", days=90)
		doc.save(ignore_permissions=True)

		changed = patch_mod.execute()
		self.assertFalse(changed)

		doc = frappe.get_doc("Log Settings")
		matches = [r for r in doc.logs_to_clear if r.ref_doctype == "Deleted Document"]
		self.assertEqual(len(matches), 1)
		self.assertEqual(matches[0].days, 90)

	def test_patch_does_not_purge_existing_deleted_documents(self):
		"""Patch only enrols the setting; cleanup is left to the daily scheduled job."""
		self._remove_deleted_document_row()
		frappe.db.sql(
			"""INSERT INTO `tabDeleted Document`
			   (name, creation, modified, modified_by, owner, docstatus, idx,
			    deleted_doctype, deleted_name, data, restored)
			   VALUES (%s, '2020-01-01 00:00:00', '2020-01-01 00:00:00',
			           'Administrator', 'Administrator', 0, 0,
			           'Note', 'OLD-NOTE', '{}', 0)""",
			(self._test_deleted_name,),
		)
		frappe.db.commit()

		patch_mod.execute()

		self.assertTrue(frappe.db.exists("Deleted Document", self._test_deleted_name))


class TestPackagingRequirements(unittest.TestCase):
	"""Issue #162: requirements.txt must not force uv to resolve bare `frappe`."""

	def _repo_root(self):
		return os.path.abspath(os.path.join(os.path.dirname(hooks.__file__), os.pardir))

	def test_requirements_txt_has_no_active_frappe_requirement(self):
		req_path = os.path.join(self._repo_root(), "requirements.txt")
		with open(req_path) as handle:
			active_lines = [
				line.strip()
				for line in handle
				if line.strip() and not line.strip().startswith("#")
			]
		for line in active_lines:
			self.assertFalse(
				line.lower().startswith("frappe"),
				"requirements.txt must not declare frappe as a pip dependency: {0}".format(line),
			)

	def test_setup_py_ignores_comments_and_blank_lines(self):
		setup_path = os.path.join(self._repo_root(), "setup.py")
		with open(setup_path) as handle:
			source = handle.read()
		self.assertIn("startswith('#')", source)
