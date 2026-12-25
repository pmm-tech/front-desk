# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Two-Truths Inflow & City-Ledger decomposition engine.

Reuses the audited folio query and revenue classification primitives from
``front_desk_daily_revenue_recap`` and ``inn.helper.revenue_lines``, then
separates configured non-cash/receivable payment modes (e.g. ``City Ledger``,
``Voucher``) and ``Refund`` debits from ``front_desk_cash_collected`` while
combining manual off-system inflows (e.g. Late OTA bank settlements) from
``Inn Cashflow Period Entry``.
"""

import frappe
from frappe import _
from frappe.utils import flt, getdate

from inn.helper.revenue_lines import (
	LINE_BANQUET,
	LINE_LAUNDRY,
	LINE_OTHER,
	LINE_RESTAURANT,
	LINE_ROOM_SERVICE,
	get_line_map,
	get_settings_context,
	get_tax_service_types,
)
from inn.inn_hotels.cashflow.periods import validate_month_aligned_range
from inn.inn_hotels.report.front_desk_daily_revenue_recap.front_desk_daily_revenue_recap import (
	GROUP_BY_DATE,
	GROUP_BY_DATE_CHANNEL,
	UNASSIGNED_CHANNEL,
	get_money_buckets,
)

CLASSIFICATION_CITY_LEDGER = "City Ledger"
CLASSIFICATION_VOUCHER = "Voucher"
CLASSIFICATION_OTHER_NON_CASH = "Other Non-Cash"


def _resolve_company(company):
	"""Resolve and validate the company that scopes every folio query."""
	if company:
		return company
	resolved = (
		frappe.db.get_single_value("Inn Cashflow Settings", "default_company")
		or frappe.db.get_single_value("Global Defaults", "default_company")
		or frappe.db.get_value("Company", {}, "name")
	)
	if not resolved:
		frappe.throw(_("A Company is required to calculate Executive Cashflow inflows."))
	return resolved


def get_non_cash_mode_map():
	"""Return ``{mode_of_payment: classification}`` from ``Inn Cashflow Settings``."""
	rows = frappe.get_all(
		"Inn Cashflow Non Cash Mode",
		filters={"parent": "Inn Cashflow Settings", "parenttype": "Inn Cashflow Settings"},
		fields=["mode_of_payment", "classification"],
		order_by="idx asc",
	)
	mode_map = {}
	for row in rows:
		mode = (row.mode_of_payment or "").strip()
		if mode:
			mode_map[mode] = (row.classification or CLASSIFICATION_OTHER_NON_CASH).strip()
	return mode_map


def _bucket_gross_revenue(money_bucket):
	return (
		flt(money_bucket.get("room_revenue_gross"))
		+ flt(money_bucket.get("breakfast_gross"))
		+ flt(money_bucket.get(LINE_RESTAURANT))
		+ flt(money_bucket.get(LINE_ROOM_SERVICE))
		+ flt(money_bucket.get(LINE_BANQUET))
		+ flt(money_bucket.get(LINE_LAUNDRY))
		+ flt(money_bucket.get(LINE_OTHER))
	)


def _merge_money_buckets(buckets_by_date):
	"""Flatten ``{date: {channel: money_bucket}}`` into ``{channel: merged_money_bucket}``."""
	merged = {}
	for channels in (buckets_by_date or {}).values():
		for channel, mb in (channels or {}).items():
			acc = merged.setdefault(
				channel,
				{
					"gross_revenue": 0.0,
					"total_folio_credits": 0.0,
					"refunds": 0.0,
					"commission": 0.0,
					"modes": {},
				},
			)
			acc["gross_revenue"] += _bucket_gross_revenue(mb)
			acc["total_folio_credits"] += flt(mb.get("total_collected"))
			acc["refunds"] += flt(mb.get("refund"))
			acc["commission"] += flt(mb.get("commission"))
			for mode, amt in (mb.get("modes") or {}).items():
				acc["modes"][mode] = flt(acc["modes"].get(mode)) + flt(amt)
	return merged


def decompose_channel_inflows(channel_money, non_cash_mode_map, open_folio_unpaid=0.0):
	"""Pure arithmetic decomposition of one channel's (or site-wide) folio activity.

	Parameters
	----------
	channel_money : dict
	    Aggregated folio dict with ``gross_revenue``, ``total_folio_credits``,
	    ``refunds``, ``commission``, and ``modes`` (``{mode_of_payment: amount}``).
	non_cash_mode_map : dict
	    ``{mode_of_payment: classification}`` configured in ``Inn Cashflow Settings``.
	open_folio_unpaid : float
	    Point-in-time positive folio receivable balance at ``to_date``.
	"""
	normalized_non_cash = {
		(k or "").strip(): (v or CLASSIFICATION_OTHER_NON_CASH).strip()
		for k, v in (non_cash_mode_map or {}).items()
		if (k or "").strip()
	}

	gross_revenue = flt(channel_money.get("gross_revenue"))
	total_folio_credits = flt(channel_money.get("total_folio_credits"))
	refunds = flt(channel_money.get("refunds"))
	commission = flt(channel_money.get("commission"))
	modes = channel_money.get("modes") or {}

	city_ledger_billed = 0.0
	voucher_non_cash = 0.0
	other_non_cash = 0.0
	cash_by_mode = {}
	non_cash_by_mode = {}

	mode_total = 0.0
	for raw_mode, raw_amt in modes.items():
		amt = flt(raw_amt)
		mode_total += amt
		mode_key = (raw_mode or "").strip()
		if mode_key in normalized_non_cash:
			non_cash_by_mode[raw_mode] = flt(non_cash_by_mode.get(raw_mode)) + amt
			classification = normalized_non_cash[mode_key]
			if classification == CLASSIFICATION_CITY_LEDGER:
				city_ledger_billed += amt
			elif classification == CLASSIFICATION_VOUCHER:
				voucher_non_cash += amt
			else:
				other_non_cash += amt
		else:
			cash_by_mode[raw_mode] = flt(cash_by_mode.get(raw_mode)) + amt

	# Credit rows without mode_of_payment remain cash unless explicitly configured non-cash
	unattributed_credit = total_folio_credits - mode_total
	if abs(unattributed_credit) > 0.005:
		cash_by_mode["Unspecified"] = flt(cash_by_mode.get("Unspecified")) + unattributed_credit

	non_cash_credits = city_ledger_billed + voucher_non_cash + other_non_cash
	front_desk_cash_collected = total_folio_credits - non_cash_credits - refunds
	open_unpaid = flt(open_folio_unpaid)

	return {
		"gross_revenue": gross_revenue,
		"commission": commission,
		"total_folio_credits": total_folio_credits,
		"city_ledger_billed": city_ledger_billed,
		"voucher_non_cash": voucher_non_cash,
		"other_non_cash": other_non_cash,
		"non_cash_credits": non_cash_credits,
		"refunds": refunds,
		"front_desk_cash_collected": front_desk_cash_collected,
		"open_folio_unpaid": open_unpaid,
		"revenue_minus_cash": gross_revenue - front_desk_cash_collected,
		"cash_by_mode": cash_by_mode,
		"non_cash_by_mode": non_cash_by_mode,
	}


def decompose_inflows(
	money_buckets,
	non_cash_mode_map,
	manual_inflow_lines=None,
	open_folio_unpaid=0.0,
):
	"""Pure arithmetic entry point combining folio money buckets and manual inflows."""
	merged_by_channel = _merge_money_buckets(money_buckets)
	site_money = {
		"gross_revenue": 0.0,
		"total_folio_credits": 0.0,
		"refunds": 0.0,
		"commission": 0.0,
		"modes": {},
	}
	for ch_data in merged_by_channel.values():
		site_money["gross_revenue"] += ch_data["gross_revenue"]
		site_money["total_folio_credits"] += ch_data["total_folio_credits"]
		site_money["refunds"] += ch_data["refunds"]
		site_money["commission"] += ch_data["commission"]
		for mode, amt in ch_data["modes"].items():
			site_money["modes"][mode] = flt(site_money["modes"].get(mode)) + flt(amt)

	result = decompose_channel_inflows(site_money, non_cash_mode_map, open_folio_unpaid=open_folio_unpaid)

	cleaned_manual_lines = []
	late_ota_and_manual_inflows = 0.0
	for line in manual_inflow_lines or []:
		amt = flt(line.get("amount"))
		late_ota_and_manual_inflows += amt
		cleaned_manual_lines.append(
			{
				"period_entry": line.get("period_entry"),
				"period_start": str(line.get("period_start")) if line.get("period_start") else None,
				"period_end": str(line.get("period_end")) if line.get("period_end") else None,
				"category_label": line.get("category_label") or "",
				"amount": amt,
				"notes": line.get("notes") or "",
				"source": "Manual",
			}
		)

	result["late_ota_and_manual_inflows"] = late_ota_and_manual_inflows
	result["total_cash_in"] = result["front_desk_cash_collected"] + late_ota_and_manual_inflows
	result["manual_inflow_lines"] = cleaned_manual_lines
	return result


def get_open_folio_unpaid_by_channel(to_date, company=None):
	"""Return ``{channel: positive_folio_balance_sum}`` as at ``to_date`` for *company*.

	Folio transactions have no ``company`` field, so company scoping uses the
	owning company of the transaction's debit/credit account when present.
	Legacy rows with neither account set remain visible (their company cannot be
	determined from the schema).
	"""
	to_date = getdate(to_date)
	company = _resolve_company(company)
	rows = frappe.db.sql(
		"""
		SELECT channel, COALESCE(SUM(balance), 0) AS unpaid
		FROM (
			SELECT COALESCE(res.channel, folio.channel, %(unassigned)s) AS channel,
			       open_trx.balance
			FROM (
				SELECT trx.parent,
				       SUM(CASE WHEN trx.flag = 'Debit' THEN trx.amount ELSE 0 END)
				       - SUM(CASE WHEN trx.flag = 'Credit' THEN trx.amount ELSE 0 END) AS balance
				FROM `tabInn Folio Transaction` trx
				WHERE trx.is_void = 0
				  AND trx.audit_date <= %(to_date)s
				  AND (
					EXISTS (
						SELECT 1 FROM `tabAccount` acc
						WHERE acc.name = trx.debit_account
						  AND acc.company = %(company)s
					)
					OR EXISTS (
						SELECT 1 FROM `tabAccount` acc
						WHERE acc.name = trx.credit_account
						  AND acc.company = %(company)s
					)
					OR (
						IFNULL(trx.debit_account, '') = ''
						AND IFNULL(trx.credit_account, '') = ''
					)
				  )
				GROUP BY trx.parent
				HAVING balance > 0
			) open_trx
			INNER JOIN `tabInn Folio` folio ON folio.name = open_trx.parent
			LEFT JOIN `tabInn Reservation` res ON res.name = folio.reservation_id
		) open_folios
		GROUP BY channel
		""",
		{
			"to_date": to_date,
			"unassigned": UNASSIGNED_CHANNEL,
			"company": company,
		},
		as_dict=True,
	)
	return {(r.channel or UNASSIGNED_CHANNEL): flt(r.unpaid) for r in rows}


def get_manual_inflow_lines(from_date, to_date, company):
	"""Fetch ``Inflow`` manual lines from period entries fully inside the range."""
	if not company:
		return []
	from_date = getdate(from_date)
	to_date = getdate(to_date)
	return frappe.db.sql(
		"""
		SELECT pe.name AS period_entry,
		       pe.period_start,
		       pe.period_end,
		       ml.category_label,
		       ml.amount,
		       ml.notes
		FROM `tabInn Cashflow Manual Line` ml
		INNER JOIN `tabInn Cashflow Period Entry` pe
			ON pe.name = ml.parent AND ml.parenttype = 'Inn Cashflow Period Entry'
		WHERE pe.company = %(company)s
		  AND pe.period_start >= %(from_date)s
		  AND pe.period_end <= %(to_date)s
		  AND ml.direction = 'Inflow'
		ORDER BY pe.period_start ASC, ml.idx ASC
		""",
		{"company": company, "from_date": from_date, "to_date": to_date},
		as_dict=True,
	)


def calculate_inflows(from_date, to_date, company=None, require_full_months=True):
	"""Compute complete Two-Truths inflows for ``(from_date, to_date, company)``."""
	from_date, to_date = validate_month_aligned_range(
		from_date, to_date, require_aligned=require_full_months
	)
	company = _resolve_company(company)

	context = get_settings_context()
	line_map = get_line_map(context)
	tax_service_types = get_tax_service_types(context)

	money_buckets, unmapped_trx_types = get_money_buckets(
		from_date,
		to_date,
		line_map,
		tax_service_types,
		GROUP_BY_DATE,
		company=company,
	)
	non_cash_mode_map = get_non_cash_mode_map()
	unpaid_by_channel = get_open_folio_unpaid_by_channel(to_date, company=company)
	open_folio_unpaid = sum(unpaid_by_channel.values())
	manual_inflow_lines = get_manual_inflow_lines(from_date, to_date, company)

	result = decompose_inflows(
		money_buckets=money_buckets,
		non_cash_mode_map=non_cash_mode_map,
		manual_inflow_lines=manual_inflow_lines,
		open_folio_unpaid=open_folio_unpaid,
	)
	result["unmapped_transaction_types"] = unmapped_trx_types
	return result


def get_unpaid_and_city_ledger_by_channel(
	from_date, to_date, company=None, require_full_months=True
):
	"""Return per-channel revenue, cash collected, City Ledger billed, and open folio unpaid breakdown."""
	from_date, to_date = validate_month_aligned_range(
		from_date, to_date, require_aligned=require_full_months
	)
	company = _resolve_company(company)

	context = get_settings_context()
	line_map = get_line_map(context)
	tax_service_types = get_tax_service_types(context)

	money_buckets, _ = get_money_buckets(
		from_date,
		to_date,
		line_map,
		tax_service_types,
		GROUP_BY_DATE_CHANNEL,
		company=company,
	)
	non_cash_mode_map = get_non_cash_mode_map()
	merged_by_channel = _merge_money_buckets(money_buckets)
	unpaid_by_channel = get_open_folio_unpaid_by_channel(to_date, company=company)

	all_channels = sorted(set(merged_by_channel.keys()) | set(unpaid_by_channel.keys()))
	rows = []
	for channel in all_channels:
		ch_money = merged_by_channel.get(channel) or {}
		decomposed = decompose_channel_inflows(
			ch_money,
			non_cash_mode_map,
			open_folio_unpaid=unpaid_by_channel.get(channel, 0.0),
		)
		decomposed["channel"] = channel
		rows.append(decomposed)

	rows.sort(
		key=lambda r: (
			-(r["city_ledger_billed"] + r["open_folio_unpaid"]),
			-r["gross_revenue"],
			r["channel"],
		)
	)
	return rows
