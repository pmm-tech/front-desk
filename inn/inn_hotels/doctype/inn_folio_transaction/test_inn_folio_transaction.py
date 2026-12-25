# -*- coding: utf-8 -*-
# Copyright (c) 2020, Core Initiative and Contributors
# See license.txt
from __future__ import unicode_literals

import frappe
import unittest

from inn.inn_hotels.cashflow.indexes import (
	FOLIO_AUDIT_DATE_INDEX_COLUMNS,
	FOLIO_TRANSACTION_DOCTYPE,
	ensure_folio_audit_date_index,
	folio_audit_date_index_exists,
	get_folio_audit_date_index_name,
)
from inn.inn_hotels.doctype.inn_folio_transaction.inn_folio_transaction import (
	on_doctype_update,
)


class TestInnFolioTransaction(unittest.TestCase):
	def _drop_index(self):
		index_name = get_folio_audit_date_index_name()
		if folio_audit_date_index_exists():
			frappe.db.sql(
				f"ALTER TABLE `tab{FOLIO_TRANSACTION_DOCTYPE}` "
				f"DROP INDEX `{index_name}`"
			)
		self.assertFalse(folio_audit_date_index_exists())

	def tearDown(self):
		# Always leave the bench with the index present for other test modules.
		ensure_folio_audit_date_index()

	def test_on_doctype_update_creates_index_on_fresh_install_path(self):
		self._drop_index()
		on_doctype_update()
		self.assertTrue(folio_audit_date_index_exists())
		# The hook is also idempotent when DocType sync runs again.
		on_doctype_update()
		self.assertTrue(folio_audit_date_index_exists())

	def test_upgrade_patch_creates_index_and_is_idempotent(self):
		from inn.patches.v1_2.add_folio_transaction_audit_date_index import execute

		self._drop_index()
		execute()
		self.assertTrue(folio_audit_date_index_exists())
		execute()
		self.assertTrue(folio_audit_date_index_exists())
		self.assertEqual(
			frappe.db.get_index_name(FOLIO_AUDIT_DATE_INDEX_COLUMNS),
			get_folio_audit_date_index_name(),
		)
