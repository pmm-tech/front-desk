# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Shared date-range rules for the Executive Cashflow engine."""

import calendar
from datetime import date

import frappe
from frappe import _
from frappe.utils import getdate


def validate_month_aligned_range(from_date, to_date, require_aligned=True):
	"""Validate a custom reporting range and return ``(start_date, end_date)``.

	Period entries, manual lines and bank anchors are stored per calendar
	month. Accepting a mid-month slice would either include a full manual line
	for a partial range or silently drop GL/folio days, so custom ranges must
	start on the 1st and end on the last day of a calendar month. Both dates
	are required together (no one-sided custom range).
	"""
	if not from_date or not to_date:
		frappe.throw(_("Both From Date and To Date are required for a custom date range."))

	start_date = getdate(from_date)
	end_date = getdate(to_date)
	if start_date > end_date:
		frappe.throw(
			_("From Date ({0}) cannot be after To Date ({1}).").format(start_date, end_date)
		)

	expected_start = date(start_date.year, start_date.month, 1)
	expected_end = date(
		end_date.year, end_date.month, calendar.monthrange(end_date.year, end_date.month)[1]
	)
	if require_aligned and (start_date != expected_start or end_date != expected_end):
		frappe.throw(
			_(
				"Custom date ranges must cover whole calendar months because manual "
				"lines and period entries are monthly. Got {0} to {1}."
			).format(start_date, end_date)
		)
	return start_date, end_date
