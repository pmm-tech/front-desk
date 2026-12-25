# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Hybrid Outflow aggregation & Unmapped GL Expense guard."""

import frappe
from frappe.utils import cint, flt, getdate

from inn.inn_hotels.cashflow.gl_utils import gl_closing_exclusion_sql
from inn.inn_hotels.cashflow.periods import validate_month_aligned_range
from inn.inn_hotels.doctype.inn_cashflow_bucket.inn_cashflow_bucket import (
	expand_account_tree,
	get_effective_bucket_accounts,
)

ZERO_EPSILON = 0.005


def _get_leaf_accounts_for_company(account_names, company):
	"""Filter *account_names* to leaf accounts (``is_group = 0``) belonging to *company*."""
	if not account_names or not company:
		return set()
	return set(
		frappe.get_all(
			"Account",
			filters={
				"name": ["in", sorted(account_names)],
				"company": company,
				"is_group": 0,
			},
			pluck="name",
		)
	)


def _get_active_buckets(company):
	"""Return active ``Inn Cashflow Bucket`` configs scoped to *company* (or global blank company)."""
	buckets = frappe.db.sql(
		"""
		SELECT name, bucket_name, display_order, color_hex, source_type, is_active, company
		FROM `tabInn Cashflow Bucket`
		WHERE is_active = 1
		  AND (IFNULL(company, '') = '' OR company = %(company)s)
		ORDER BY display_order ASC, bucket_name ASC
		""",
		{"company": company},
		as_dict=True,
	)
	if not buckets:
		return []

	bucket_names = [b.name for b in buckets]
	account_rows = frappe.db.sql(
		"""
		SELECT parent, parentfield, account
		FROM `tabInn Cashflow Bucket Account`
		WHERE parenttype = 'Inn Cashflow Bucket'
		  AND parent IN %(buckets)s
		ORDER BY idx ASC
		""",
		{"buckets": tuple(bucket_names)},
		as_dict=True,
	)

	mapped_by_bucket = {name: set() for name in bucket_names}
	excluded_by_bucket = {name: set() for name in bucket_names}
	for row in account_rows:
		if row.parentfield == "accounts":
			mapped_by_bucket[row.parent].add(row.account)
		elif row.parentfield == "excluded_accounts":
			excluded_by_bucket[row.parent].add(row.account)

	for b in buckets:
		b["mapped_accounts"] = mapped_by_bucket[b.name]
		b["excluded_accounts"] = excluded_by_bucket[b.name]
	return buckets


def _get_gl_expense_totals_by_account(from_date, to_date, company, accounts=None):
	"""Return ``{account: {account_name, amount}}`` for operating GL movements.

	Excludes cancelled, opening and Period Closing Voucher GL entries. Net
	expense amount is ``SUM(debit - credit)``.
	"""
	if not company:
		return {}
	if accounts is not None and not accounts:
		return {}

	params = {
		"company": company,
		"from_date": getdate(from_date),
		"to_date": getdate(to_date),
	}
	account_clause = ""
	if accounts is not None:
		account_clause = "AND gle.account IN %(accounts)s"
		params["accounts"] = tuple(sorted(accounts))

	rows = frappe.db.sql(
		f"""
		SELECT gle.account,
		       acc.account_name,
		       acc.root_type,
		       IFNULL(acc.disabled, 0) AS disabled,
		       COALESCE(SUM(gle.debit - gle.credit), 0) AS amount
		FROM `tabGL Entry` gle
		INNER JOIN `tabAccount` acc ON acc.name = gle.account
		WHERE gle.is_cancelled = 0
		  AND IFNULL(gle.is_opening, 'No') = 'No'
		  {gl_closing_exclusion_sql("gle")}
		  AND gle.company = %(company)s
		  AND acc.company = %(company)s
		  AND acc.is_group = 0
		  AND gle.posting_date BETWEEN %(from_date)s AND %(to_date)s
		  {account_clause}
		GROUP BY gle.account, acc.account_name, acc.root_type, acc.disabled
		HAVING ABS(COALESCE(SUM(gle.debit - gle.credit), 0)) > %(eps)s
		""",
		{**params, "eps": ZERO_EPSILON},
		as_dict=True,
	)
	return {
		r.account: {
			"account": r.account,
			"account_name": r.account_name,
			"root_type": r.root_type,
			"disabled": cint(r.disabled),
			"amount": flt(r.amount),
		}
		for r in rows
	}


def _get_manual_outflow_lines(from_date, to_date, company):
	"""Fetch ``Outflow`` manual lines from period entries fully inside the range.

	Manual lines are stored at month level, so an entry only belongs to a
	range when its whole period is included.
	"""
	if not company:
		return []
	return frappe.db.sql(
		"""
		SELECT pe.name AS period_entry,
		       pe.period_start,
		       pe.period_end,
		       ml.bucket,
		       ml.category_label,
		       ml.amount,
		       ml.notes
		FROM `tabInn Cashflow Manual Line` ml
		INNER JOIN `tabInn Cashflow Period Entry` pe
			ON pe.name = ml.parent AND ml.parenttype = 'Inn Cashflow Period Entry'
		WHERE pe.company = %(company)s
		  AND pe.period_start >= %(from_date)s
		  AND pe.period_end <= %(to_date)s
		  AND ml.direction = 'Outflow'
		ORDER BY pe.period_start ASC, ml.idx ASC
		""",
		{
			"company": company,
			"from_date": getdate(from_date),
			"to_date": getdate(to_date),
		},
		as_dict=True,
	)


def calculate_outflows(from_date, to_date, company, require_full_months=True):
	"""Aggregate hybrid GL + Manual outflows by active bucket and detect unmapped Expense GLs."""
	from_date, to_date = validate_month_aligned_range(
		from_date, to_date, require_aligned=require_full_months
	)

	active_buckets = _get_active_buckets(company)
	manual_rows = _get_manual_outflow_lines(from_date, to_date, company)

	# Group manual outflows by bucket name
	manual_by_bucket = {}
	for row in manual_rows:
		bname = row.bucket or "Unassigned Manual Outflows"
		manual_by_bucket.setdefault(bname, []).append(
			{
				"period_entry": row.period_entry,
				"period_start": str(row.period_start) if row.period_start else None,
				"period_end": str(row.period_end) if row.period_end else None,
				"category_label": row.category_label or "",
				"amount": flt(row.amount),
				"notes": row.notes or "",
				"source": "Manual",
			}
		)

	# Resolve effective leaf accounts for each active bucket & global exclusion set
	bucket_leaf_map = {}
	all_mapped_leaves = set()
	all_excluded_leaves = set()

	for b in active_buckets:
		excluded_tree = expand_account_tree(b["excluded_accounts"])
		all_excluded_leaves |= _get_leaf_accounts_for_company(excluded_tree, company)

		if b.source_type in ("GL", "Hybrid"):
			effective_tree = get_effective_bucket_accounts(
				b["mapped_accounts"], b["excluded_accounts"]
			)
			leaves = _get_leaf_accounts_for_company(effective_tree, company)
		else:
			leaves = set()

		bucket_leaf_map[b.name] = leaves
		all_mapped_leaves |= leaves

	# Single GL scan for all active Expense accounts in the period + any non-Expense mapped accounts
	all_gl_in_range = _get_gl_expense_totals_by_account(from_date, to_date, company, accounts=None)

	buckets_output = []
	active_names = set()

	for b in active_buckets:
		active_names.add(b.name)
		leaves = bucket_leaf_map[b.name]

		gl_items = []
		gl_total = 0.0
		for acc in sorted(leaves):
			gl_row = all_gl_in_range.get(acc)
			if not gl_row:
				continue
			amt = flt(gl_row["amount"])
			gl_total += amt
			gl_items.append(
				{
					"account": acc,
					"account_name": gl_row["account_name"],
					"amount": amt,
					"source": "GL",
				}
			)
		gl_items.sort(key=lambda r: (-abs(r["amount"]), r["account"]))

		m_lines = manual_by_bucket.get(b.name, [])
		manual_total = sum(flt(line["amount"]) for line in m_lines)

		buckets_output.append(
			{
				"bucket_name": b.bucket_name,
				"display_order": cint(b.display_order),
				"color_hex": b.color_hex or "#2B4C7E",
				"source_type": b.source_type,
				"is_active": 1,
				"gl_amount": gl_total,
				"manual_amount": manual_total,
				"total_amount": gl_total + manual_total,
				"pct_of_available": 0.0,
				"gl_accounts": gl_items,
				"manual_lines": m_lines,
			}
		)

	# Preserve any manual outflow lines whose bucket was later deactivated so totals never drop cash
	for orphan_bucket, m_lines in sorted(manual_by_bucket.items()):
		if orphan_bucket in active_names:
			continue
		manual_total = sum(flt(line["amount"]) for line in m_lines)
		meta_row = frappe.db.get_value(
			"Inn Cashflow Bucket",
			orphan_bucket,
			["display_order", "color_hex", "source_type"],
			as_dict=True,
		)
		buckets_output.append(
			{
				"bucket_name": orphan_bucket,
				"display_order": cint(meta_row.display_order) if meta_row else 999,
				"color_hex": (meta_row.color_hex if meta_row and meta_row.color_hex else "#64748B"),
				"source_type": meta_row.source_type if meta_row else "Manual",
				"is_active": 0,
				"gl_amount": 0.0,
				"manual_amount": manual_total,
				"total_amount": manual_total,
				"pct_of_available": 0.0,
				"gl_accounts": [],
				"manual_lines": m_lines,
			}
		)

	# Unmapped Active GL Expenses Guard: any leaf Expense account with non-zero movement
	# not assigned to any active bucket and not explicitly excluded. Disabled accounts
	# are intentionally included: historical GL movement must stay auditable.
	covered_accounts = all_mapped_leaves | all_excluded_leaves
	unmapped_gl_expenses = []
	for acc, row in all_gl_in_range.items():
		if row.get("root_type") != "Expense":
			continue
		if acc in covered_accounts:
			continue
		unmapped_gl_expenses.append(
			{
				"account": acc,
				"account_name": row["account_name"],
				"amount": flt(row["amount"]),
			}
		)
	unmapped_gl_expenses.sort(key=lambda r: (-abs(r["amount"]), r["account"]))

	total_outflows = sum(flt(b["total_amount"]) for b in buckets_output)
	unmapped_gl_total = sum(flt(x["amount"]) for x in unmapped_gl_expenses)

	return {
		"total_outflows": total_outflows,
		"buckets": buckets_output,
		"unmapped_gl_expenses": unmapped_gl_expenses,
		"unmapped_gl_total": unmapped_gl_total,
	}
