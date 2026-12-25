# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Database index helpers used by the cashflow engine."""

import frappe

FOLIO_TRANSACTION_DOCTYPE = "Inn Folio Transaction"
FOLIO_AUDIT_DATE_INDEX_COLUMNS = ["is_void", "audit_date"]


def get_folio_audit_date_index_name():
	return frappe.db.get_index_name(FOLIO_AUDIT_DATE_INDEX_COLUMNS)


def folio_audit_date_index_exists():
	index_name = get_folio_audit_date_index_name()
	return bool(
		frappe.db.sql(
			f"SHOW INDEX FROM `tab{FOLIO_TRANSACTION_DOCTYPE}` WHERE Key_name = %(index_name)s",
			{"index_name": index_name},
			as_dict=True,
		)
	)


def ensure_folio_audit_date_index():
	"""Create the cashflow folio index if it does not exist (idempotent).

	``patch`` entries do not run on a fresh install because Frappe marks them
	complete during app installation. This helper is therefore called from both
	``Inn Folio Transaction.on_doctype_update`` (fresh installs and DocType
	syncs) and the v1_2 upgrade patch (existing sites).
	"""
	if folio_audit_date_index_exists():
		return False
	frappe.db.add_index(
		FOLIO_TRANSACTION_DOCTYPE, list(FOLIO_AUDIT_DATE_INDEX_COLUMNS)
	)
	return True
