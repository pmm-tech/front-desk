# -*- coding: utf-8 -*-
# Copyright (c) 2026, Core Initiative and contributors
# For license information, please see license.txt
"""Add a composite index for cashflow folio lookups.

``Inn Folio Transaction`` had only its primary key and ``parent`` index. The
cashflow engine and daily revenue recap both filter by ``is_void = 0`` and an
``audit_date`` range/bound, so a ``(is_void, audit_date)`` index keeps those
queries from scanning the full folio transaction table.
"""

from __future__ import unicode_literals

import frappe

DOCTYPE = "Inn Folio Transaction"
INDEX_COLUMNS = ["is_void", "audit_date"]


def execute():
	index_name = frappe.db.get_index_name(INDEX_COLUMNS)
	existing = frappe.db.sql(
		f"SHOW INDEX FROM `tab{DOCTYPE}` WHERE Key_name = %(index_name)s",
		{"index_name": index_name},
		as_dict=True,
	)
	if existing:
		return
	frappe.db.add_index(DOCTYPE, INDEX_COLUMNS)
