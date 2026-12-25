# -*- coding: utf-8 -*-
# Copyright (c) 2026, Core Initiative and contributors
# For license information, please see license.txt
"""Enrol Deleted Document in Frappe Log Settings with 180-day retention.

Frappe's DeletedDocument controller already implements clear_old_logs(days=180),
but Deleted Document is not included in Frappe's default_log_clearing_doctypes
hook. Alongside declaring it in inn/hooks.py, this patch ensures existing sites
receive the Log Settings row immediately on `bench migrate` without performing
any one-off purge (actual cleanup happens on the daily run_log_clean_up job).
"""

from __future__ import unicode_literals

import frappe

DELETED_DOCUMENT_DOCTYPE = "Deleted Document"
DELETED_DOCUMENT_RETENTION_DAYS = 180


def execute():
	if not frappe.db.exists("DocType", "Log Settings"):
		return False
	if not frappe.db.exists("DocType", DELETED_DOCUMENT_DOCTYPE):
		return False

	doc = frappe.get_doc("Log Settings")
	if any(row.ref_doctype == DELETED_DOCUMENT_DOCTYPE for row in doc.logs_to_clear):
		return False

	doc.register_doctype(DELETED_DOCUMENT_DOCTYPE, days=DELETED_DOCUMENT_RETENTION_DAYS)
	doc.save(ignore_permissions=True)
	return True
