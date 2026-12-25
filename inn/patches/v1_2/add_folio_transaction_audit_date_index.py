# -*- coding: utf-8 -*-
# Copyright (c) 2026, Core Initiative and contributors
# For license information, please see license.txt
"""Add a composite index for cashflow folio lookups on existing sites.

``Inn Folio Transaction`` had only its primary key and ``parent`` index. The
cashflow engine and daily revenue recap both filter by ``is_void = 0`` and an
``audit_date`` range/bound, so a ``(is_void, audit_date)`` index keeps those
queries from scanning the full folio transaction table.

Fresh installs get the same index from
``InnFolioTransaction.on_doctype_update`` because Frappe marks patches complete
at install time and does not execute this patch there.
"""

from __future__ import unicode_literals

from inn.inn_hotels.cashflow.indexes import (
	ensure_folio_audit_date_index,
)


def execute():
	ensure_folio_audit_date_index()
