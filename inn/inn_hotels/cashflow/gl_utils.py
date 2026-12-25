# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Shared GL Entry filtering helpers for cashflow engine queries."""

import frappe

#: Voucher type used by ERPNext when a Period Closing Voucher posts closing
#: entries. These entries zero out Profit & Loss accounts for the next period
#: and must never be treated as operating cashflow movement.
PERIOD_CLOSING_VOUCHER_TYPE = "Period Closing Voucher"


def gl_closing_exclusion_sql(alias="gle", has_is_closing=None):
	"""Return SQL predicates excluding Period Closing Voucher / closing entries.

	``voucher_type`` exists on every ERPNext GL Entry table. Newer ERPNext
	versions may also carry an ``is_closing`` column; it is added to the
	predicate only when the live schema actually has that column. The returned
	fragment is intended to be appended to an existing ``WHERE`` clause and
	always begins with ``AND``.
	"""
	prefix = f"{alias}." if alias else ""
	if has_is_closing is None:
		has_is_closing = frappe.db.has_column("GL Entry", "is_closing")
	clauses = [
		f"AND IFNULL({prefix}voucher_type, '') != '{PERIOD_CLOSING_VOUCHER_TYPE}'"
	]
	if has_is_closing:
		clauses.append(f"AND IFNULL({prefix}is_closing, 0) = 0")
	return "\n\t\t  ".join(clauses)
