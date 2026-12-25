#!/usr/bin/env python3
# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Strictly read-only historical dry-run validation for DailyInn Executive Cashflow.

Task 10 (Phase 4) — simulates the 5 default buckets over historical Oct–Nov 2026
data for a company (Jakarta/Bandung) WITHOUT seeding, creating buckets, editing
settings, or writing anything at all. Every SQL statement sent to the database
is a plain SELECT and passes a SELECT-only guard; before/after row fingerprints
(row count + CRC32 checksum) for cashflow config tables and in-range GL/folio
rows prove nothing changed.

WHY THIS EXISTS
---------------
The default bucket seeder (``inn.inn_hotels.cashflow.setup.seed_default_buckets``)
must NOT run on production before sign-off, and the production database is not
reachable from the development bench. This script is therefore self-contained
and portable: it can be piped straight into a bench container's Python over SSH
from a MacBook worker, or run in ``bench execute`` mode when the branch is
available on a staging bench.

EXACT RUN INSTRUCTIONS (MacBook worker, zero production deploy)
---------------------------------------------------------------
0. Get the latest branch in a checkout on the MacBook and note ``<ssh-host>``,
   the production bench container name, ``<site>`` and ``<bench-root>``
   (normally ``/home/frappe/frappe-bench``). NEVER run the seeder on production.

1. Jakarta (repeat with the Bandung site/company for Bandung). This pipes the
   script into the bench container's Python over stdin, so nothing is copied
   or installed and no code is deployed::

       ssh <ssh-host> 'docker exec -i <bench-container> \\
         /home/frappe/frappe-bench/env/bin/python -u - \\
         --site-config /home/frappe/frappe-bench/sites/<site>/site_config.json \\
         --company "Daily Inn Jakarta" \\
         --from 2026-10-01 --to 2026-11-30' \\
         < inn/inn_hotels/cashflow/dry_run_reconciliation.py \\
         | tee dry-run-jakarta-oct-nov-2026.txt

   Bandung: use the Bandung site config (or same site if both companies share
   one site) and ``--company "Daily Inn Bandung"``.

   Not using Docker? The same command works on a bare bench host with::

       ssh <ssh-host> '/home/frappe/frappe-bench/env/bin/python -u - \\
         --site-config /home/frappe/frappe-bench/sites/<site>/site_config.json \\
         --company "Daily Inn Jakarta" --from 2026-10-01 --to 2026-11-30' \\
         < inn/inn_hotels/cashflow/dry_run_reconciliation.py \\
         | tee dry-run-jakarta-oct-nov-2026.txt

   If the MacBook cannot reach the host shell directly, open a read-only SSH
   tunnel / use the existing MacBook worker SSH config; the script itself only
   talks to MariaDB on the bench host using credentials read from
   ``site_config.json`` (never printed). The recommended DB account for the run
   is a SELECT-only MariaDB user; the script also refuses any non-SELECT SQL.

2. Alternative from a machine with direct read-only DB access (e.g. SSH tunnel
   from the MacBook to MariaDB; requires ``pip install pymysql``). Set the
   credentials in the environment (never on the command line / in git)::

       export CASHFLOW_DB_HOST=127.0.0.1 CASHFLOW_DB_PORT=3307
       export CASHFLOW_DB_USER=cashflow_readonly CASHFLOW_DB_NAME=<db-name>
       read -rs CASHFLOW_DB_PASSWORD; export CASHFLOW_DB_PASSWORD
       python3 inn/inn_hotels/cashflow/dry_run_reconciliation.py \\
         --company "Daily Inn Jakarta" --from 2026-10-01 --to 2026-11-30 \\
         | tee dry-run-jakarta-oct-nov-2026.txt

3. If (and only if) the branch is already deployed on a NON-production/staging
   bench, you can also run it inside Frappe (this also enables ``--engine``
   comparison against ``build_cashflow_summary``)::

       bench --site <site> execute \\
         inn.inn_hotels.cashflow.dry_run_reconciliation.run \\
         --kwargs '{"company": "Daily Inn Jakarta", "from_date": "2026-10-01", "to_date": "2026-11-30"}'

   CAUTION: do not deploy this branch to production merely to run the script;
   use step 1/2. Do not run ``seed_default_buckets`` on production before the
   dry-run is reviewed and signed off.

Output: a Markdown report with per-bucket totals (GL + Manual), GL account
detail, excluded accounts, unmapped GL guard result, inflow decomposition,
open-folio unpaid, period/bank-anchor reconciliation, accrued PB1/SC reference
totals, and the read-only proof. Save the text file and paste its summary into
``tasks/dailyinn-cashflow-dryrun-evidence.md`` (the template is already in the
repo).

The bucket plan simulation only reads the COA and applies the same rules as
``inn.inn_hotels.cashflow.setup`` (no writes). If active buckets already exist
for the company on the queried site, the script uses those existing buckets
(and reports that source) so its numbers can be compared 1:1 with the engine;
otherwise it simulates the default 5-bucket seeder plan without writing them.
"""

from __future__ import annotations

import argparse
import calendar
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

ZERO_EPSILON = 0.005
UNASSIGNED_CHANNEL = "Unassigned"
PERIOD_CLOSING_VOUCHER_TYPE = "Period Closing Voucher"
DEFAULT_RECONCILIATION_TOLERANCE = 100000.0
DEFAULT_HOTEL_SUBTITLE = "Executive Cashflow"
CLASSIFICATION_CITY_LEDGER = "City Ledger"
CLASSIFICATION_VOUCHER = "Voucher"
CLASSIFICATION_OTHER_NON_CASH = "Other Non-Cash"
SCRIPT_VERSION = "1.0"

# ---------------------------------------------------------------------------
# Default 5-bucket plan — keep in sync with inn/inn_hotels/cashflow/setup.py
# (test_setup asserts the classifier and constants match the seeder).
# ---------------------------------------------------------------------------
DEFAULT_BUCKETS = (
	{
		"bucket_name": "Salary & Payroll",
		"source_type": "GL",
		"display_order": 1,
		"color_hex": "#4F46E5",
		"description": (
			"Department payroll, THR, BPJS/Jamsostek and employee benefit accounts "
			"from 6xxx mapped from GL."
		),
	},
	{
		"bucket_name": "Utilities & Building",
		"source_type": "GL",
		"display_order": 2,
		"color_hex": "#0EA5E9",
		"description": (
			"Building/office utilities and maintenance (72xx) plus Engineering "
			"Energy Cost (6830) mapped from GL."
		),
	},
	{
		"bucket_name": "Operational & F&B Cost",
		"source_type": "GL",
		"display_order": 3,
		"color_hex": "#F59E0B",
		"description": (
			"Food & beverage and room cost (51xx-52xx), operational supplies (71xx) "
			"and other cash operating expenses. Explicitly excludes 7605 Depreciation "
			"and 6920.001 Voucher Payment."
		),
	},
	{
		"bucket_name": "Cicilan / Loan",
		"source_type": "Manual",
		"display_order": 4,
		"color_hex": "#EF4444",
		"description": (
			"Monthly bank loan / financing installments entered from the bank "
			"statement as manual Outflow lines."
		),
	},
	{
		"bucket_name": "PB1 & Service Charge Remittance",
		"source_type": "Manual",
		"display_order": 5,
		"color_hex": "#8B5CF6",
		"description": (
			"Monthly cash remittance of PB1 and Service Charge. Accrued reference "
			"hints are read from 2141.000 (PB1) and 2110.004 (Service Charge)."
		),
	},
)

DEFAULT_NON_CASH_MODE_MAP = {
	"City Ledger": CLASSIFICATION_CITY_LEDGER,
	"Voucher": CLASSIFICATION_VOUCHER,
}
PROPOSED_REFERENCE_NUMBERS = {
	"pb1_reference_account": ("2141.000", "2141", ("pb1", "pajakrestoran", "pajakdaerah", "reconstructiontax")),
	"service_charge_reference_account": ("2110.004", "2110", ("servicecharge",)),
}

# Classification rules copied from setup.py (kept in sync by test_setup.py).
SALARY_GROUP_NUMBERS = frozenset(
	{"6010", "6110", "6210", "6310", "6410", "6510", "6610", "6710", "6810", "6910"}
)
SALARY_NUMBER_RANGES = ((6100, 6109), (6200, 6208))
SALARY_NAME_KEYWORDS = (
	"salary",
	"salaries",
	"wage",
	"wages",
	"payroll",
	"thr",
	"bonus",
	"bpjs",
	"jamsostek",
	"daily worker",
	"casual worker",
	"employee benefit",
	"employee insurance",
	"employee medical",
)
UTILITY_NAME_KEYWORDS = (
	"electricity",
	"electric",
	"water and sewage",
	"water & sewage",
	"utilities",
	"utility",
	"building maintenance",
	"engineering energy",
)
EXCLUDED_NUMBER_PREFIXES = ("7605", "6920001")
EXCLUDED_NAME_KEYWORDS = ("depreciation", "voucher payment")
NUMBER_PREFIX_RE = re.compile(r"^\s*(\d{4}(?:\.\d+)?)")

# ---------------------------------------------------------------------------
# Revenue line map — mirrors inn/helper/revenue_lines.py
# ---------------------------------------------------------------------------
LINE_ROOM = "room"
LINE_BREAKFAST = "breakfast"
LINE_RESTAURANT = "restaurant"
LINE_ROOM_SERVICE = "room_service"
LINE_BANQUET = "banquet"
LINE_LAUNDRY = "laundry"
LINE_OTHER = "other"
LINE_COMMISSION = "commission"
LINE_REFUND = "refund"
REVENUE_LINES = (
	LINE_ROOM,
	LINE_BREAKFAST,
	LINE_RESTAURANT,
	LINE_ROOM_SERVICE,
	LINE_BANQUET,
	LINE_LAUNDRY,
	LINE_OTHER,
)
SPLIT_LINES = {
	LINE_ROOM: ("room_revenue_nett", "room_revenue_tax_service", "room_revenue_gross"),
	LINE_BREAKFAST: ("breakfast_nett", "breakfast_tax_service", "breakfast_gross"),
}
TRANSACTION_TYPE_LINES = {
	"Room Charge": LINE_ROOM,
	"Room Charge Tax/Service": LINE_ROOM,
	"Breakfast Charge": LINE_BREAKFAST,
	"Breakfast Charge Tax/Service": LINE_BREAKFAST,
	"Restaurant Food": LINE_RESTAURANT,
	"Restaurant Beverages": LINE_RESTAURANT,
	"Restaurant Other": LINE_RESTAURANT,
	"FBS -- Service 10 %": LINE_RESTAURANT,
	"FBS -- Tax 11 %": LINE_RESTAURANT,
	"Round Off": LINE_RESTAURANT,
	"Room Service Food": LINE_ROOM_SERVICE,
	"Room Service Beverage": LINE_ROOM_SERVICE,
	"Banquet": LINE_BANQUET,
	"Banquet Revenue": LINE_BANQUET,
	"Laundry": LINE_LAUNDRY,
	"Additional Charge": LINE_OTHER,
	"Early Checkin": LINE_OTHER,
	"Late Checkout": LINE_OTHER,
	"Cancellation Fee": LINE_OTHER,
	"Package": LINE_OTHER,
	"Package Tax": LINE_OTHER,
	"Credit Card Administration Fee": LINE_OTHER,
	"Commision": LINE_COMMISSION,
	"Refund": LINE_REFUND,
}
INN_HOTELS_SETTING_FIELDS = (
	"room_revenue_transaction_type",
	"breakfast_revenue_transaction_type",
	"profit_sharing_transaction_type",
	"customer_payment_transaction_type",
	"customer_room_payment_transaction_type",
	"room_revenue_account",
	"breakfast_revenue_account",
	"profit_sharing_account",
	"guest_account_receiveable",
)
SETTING_FIELD_LINES = {
	"room_revenue_transaction_type": LINE_ROOM,
	"breakfast_revenue_transaction_type": LINE_BREAKFAST,
	"profit_sharing_transaction_type": LINE_COMMISSION,
}
TAX_SERVICE_TYPES = {"Room Charge Tax/Service", "Breakfast Charge Tax/Service"}

SELECT_RE = re.compile(r"^\s*(?:--[^\n]*\n\s*)*SELECT\b", re.IGNORECASE)
SNAPSHOT_SPECS = (
	("GL Entry", "posting_date", True),
	("Inn Folio Transaction", "audit_date", True),
	("Inn Folio", None, False),
	("Account", None, False),
	("Inn Cashflow Bucket", None, False),
	("Inn Cashflow Bucket Account", None, False),
	("Inn Cashflow Period Entry", None, False),
	("Inn Cashflow Manual Line", None, False),
	("Inn Cashflow Non Cash Mode", None, False),
)


# ---------------------------------------------------------------------------
# Small numeric helpers
# ---------------------------------------------------------------------------
def flt(value):
	try:
		if value is None:
			return 0.0
		return float(value)
	except (TypeError, ValueError):
		return 0.0


def cint(value):
	try:
		return int(value or 0)
	except (TypeError, ValueError):
		return 0


def safe_percentage(numerator, denominator):
	denom = flt(denominator)
	if denom <= 0:
		return 0.0
	return round(100.0 * flt(numerator) / denom, 2)


def parse_date(value):
	if isinstance(value, datetime):
		return value.date()
	if isinstance(value, date):
		return value
	return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()


def date_str(value):
	if value is None:
		return ""
	if isinstance(value, (datetime, date)):
		return value.strftime("%Y-%m-%d")
	return str(value)[:10]


def format_idr(value, with_currency=True):
	if value is None:
		return "—"
	amount = flt(value)
	prefix = "Rp " if with_currency else ""
	return f"{prefix}{amount:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def format_plain_idr(value):
	if value is None:
		return "—"
	amount = flt(value)
	return f"{amount:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


# ---------------------------------------------------------------------------
# Classification / default bucket plan (mirrors setup.py)
# ---------------------------------------------------------------------------
def _normalize_account_identity(account):
	raw = str(account.get("account_number") or "").strip()
	if not raw:
		for key in ("name", "account_name"):
			match = NUMBER_PREFIX_RE.match(str(account.get(key) or ""))
			if match:
				raw = match.group(1)
				break
	text = raw.replace(" ", "")
	match = re.match(r"^(\d{4})(?:\.(\d+))?", text)
	if not match:
		return "", "", ""
	first_four = match.group(1)
	normalized = f"{first_four}.{match.group(2)}" if match.group(2) else first_four
	digits = re.sub(r"\D", "", text)
	return normalized, digits, first_four


def _account_name_lower(account):
	return " ".join(
		str(account.get(key) or "") for key in ("account_name", "name")
	).lower()


def _compact_name(value):
	return re.sub(r"\s+", "", value or "").lower()


def _is_excluded_account(digits, name_lower):
	if digits.startswith(EXCLUDED_NUMBER_PREFIXES):
		return True
	return any(keyword in name_lower for keyword in EXCLUDED_NAME_KEYWORDS)


def _is_salary_account(first_four, name_lower):
	if first_four in SALARY_GROUP_NUMBERS:
		return True
	if first_four.isdigit():
		number = int(first_four)
		for low, high in SALARY_NUMBER_RANGES:
			if low <= number <= high:
				return True
	return any(keyword in name_lower for keyword in SALARY_NAME_KEYWORDS)


def _is_utilities_account(first_four, name_lower):
	if first_four == "6830":
		return True
	if len(first_four) == 4 and first_four.startswith("72"):
		return True
	return any(keyword in name_lower for keyword in UTILITY_NAME_KEYWORDS)


def classify_account(account):
	"""Classify an Expense leaf account into salary/utilities/operational/excluded."""
	_number, digits, first_four = _normalize_account_identity(account)
	name_lower = _account_name_lower(account)
	if _is_excluded_account(digits, name_lower):
		return "excluded"
	if _is_salary_account(first_four, name_lower):
		return "salary"
	if _is_utilities_account(first_four, name_lower):
		return "utilities"
	return "operational"


def is_fallback_operational_account(account):
	"""True for Operational accounts outside the 51xx-52xx and 71xx ranges."""
	number, _digits, first_four = _normalize_account_identity(account)
	if not first_four.isdigit():
		return True
	value = int(first_four)
	return not (5100 <= value <= 5299 or 7100 <= value <= 7199)


# ---------------------------------------------------------------------------
# Read-only SQL adapters with a SELECT-only guard
# ---------------------------------------------------------------------------
class ReadOnlyAdapter:
	"""Common SELECT-only guard, table introspection and row fingerprints."""

	label = "unknown"

	def __init__(self):
		self.select_statements = 0
		self.non_select_statements = 0
		self.rejected_statements = 0
		self._table_cache = {}
		self._column_cache = {}

	def _execute_select(self, sql, params):
		raise NotImplementedError

	def select(self, sql, params=None):
		if not SELECT_RE.match(sql):
			self.rejected_statements += 1
			raise RuntimeError(
				"Read-only guard rejected non-SELECT statement: "
				+ " ".join(sql.strip().split())[:120]
			)
		self.select_statements += 1
		return self._execute_select(sql, params or {})

	def table_exists(self, table_name):
		if table_name in self._table_cache:
			return self._table_cache[table_name]
		rows = self.select(
			"""
			SELECT COUNT(*) AS c
			FROM information_schema.tables
			WHERE table_schema = DATABASE()
			  AND table_name = %(table_name)s
			""",
			{"table_name": table_name},
		)
		exists = bool(rows and cint(rows[0].get("c")) > 0)
		self._table_cache[table_name] = exists
		return exists

	def has_column(self, table_name, column_name):
		key = (table_name, column_name)
		if key in self._column_cache:
			return self._column_cache[key]
		rows = self.select(
			"""
			SELECT COUNT(*) AS c
			FROM information_schema.columns
			WHERE table_schema = DATABASE()
			  AND table_name = %(table_name)s
			  AND column_name = %(column_name)s
			""",
			{"table_name": table_name, "column_name": column_name},
		)
		exists = bool(rows and cint(rows[0].get("c")) > 0)
		self._column_cache[key] = exists
		return exists

	def fetch_singles(self, doctype, fieldnames):
		if not self.table_exists("tabSingles"):
			return {}
		params = {"doctype": doctype}
		parts = []
		for idx, fieldname in enumerate(fieldnames):
			key = f"f{idx}"
			parts.append(f"%({key})s")
			params[key] = fieldname
		rows = self.select(
			f"SELECT field, value FROM `tabSingles` WHERE doctype = %(doctype)s "
			f"AND field IN ({', '.join(parts)})",
			params,
		)
		return {row.get("field"): row.get("value") for row in rows}

	def snapshot_tables(self, from_date, to_date):
		result = {}
		for table_name, date_column, ranged in SNAPSHOT_SPECS:
			key = table_name if not ranged else f"{table_name} (in range)"
			if not self.table_exists(f"tab{table_name}"):
				result[key] = {"exists": False, "row_count": 0, "checksum": 0}
				continue
			params = {}
			where = ""
			if ranged and date_column:
				where = f" WHERE `{date_column}` BETWEEN %(from_date)s AND %(to_date)s"
				params = {"from_date": from_date, "to_date": to_date}
			rows = self.select(
				f"""
				SELECT COUNT(*) AS row_count,
				       COALESCE(SUM(CRC32(CONCAT_WS('#', name, IFNULL(creation, ''),
				           IFNULL(modified, ''), IFNULL(owner, '')))), 0) AS checksum
				FROM `tab{table_name}`{where}
				""",
				params,
			)
			row = rows[0] if rows else {}
			result[key] = {
				"exists": True,
				"row_count": cint(row.get("row_count")),
				"checksum": int(row.get("checksum") or 0),
			}
		if self.table_exists("tabSingles"):
			rows = self.select(
				"""
				SELECT COUNT(*) AS row_count,
				       COALESCE(SUM(CRC32(CONCAT_WS('#', doctype, field, IFNULL(value, '')))), 0) AS checksum
				FROM `tabSingles`
				WHERE doctype IN ('Inn Cashflow Settings', 'Inn Hotels Setting')
				"""
			)
			row = rows[0] if rows else {}
			result["Singles (cashflow + inn settings)"] = {
				"exists": True,
				"row_count": cint(row.get("row_count")),
				"checksum": int(row.get("checksum") or 0),
			}
		return result


class FrappeAdapter(ReadOnlyAdapter):
	label = "frappe.db (bench context)"

	def __init__(self):
		super().__init__()
		import frappe  # noqa: F401

		if not getattr(frappe.local, "site", None) or not getattr(frappe.local, "db", None):
			raise RuntimeError(
				"Frappe context is not initialized. Run via `bench --site <site> execute ...`."
			)
		self.frappe = frappe

	def _execute_select(self, sql, params):
		rows = self.frappe.db.sql(sql, params or {}, as_dict=True)
		return [dict(row) for row in rows]


class PyMySQLAdapter(ReadOnlyAdapter):
	label = "PyMySQL (standalone, SELECT-only)"

	def __init__(self, host, port, user, password, database):
		super().__init__()
		try:
			import pymysql
		except ImportError as exc:  # pragma: no cover - environment-specific
			raise RuntimeError(
				"PyMySQL is required for standalone mode. On a bench host use the "
				"bench environment Python; elsewhere run `pip install pymysql`."
			) from exc
		self.database = database
		self.connection = pymysql.connect(
			host=host,
			port=int(port or 3306),
			user=user,
			password=password or "",
			database=database,
			charset="utf8mb4",
			cursorclass=pymysql.cursors.DictCursor,
			autocommit=False,
		)

	def _execute_select(self, sql, params):
		with self.connection.cursor() as cursor:
			cursor.execute(sql, params or {})
			return [dict(row) for row in cursor.fetchall()]

	def close(self):
		try:
			self.connection.close()
		except Exception:
			pass


# ---------------------------------------------------------------------------
# COA / bucket configuration
# ---------------------------------------------------------------------------
def _load_company(adapter, company):
	if not adapter.table_exists("tabCompany"):
		raise RuntimeError("Company table not found; check the site config/database.")
	rows = adapter.select(
		"SELECT name, abbr, default_currency FROM `tabCompany` WHERE name = %(company)s",
		{"company": company},
	)
	if not rows:
		raise RuntimeError(f"Company {company!r} was not found in this database.")
	return rows[0]


def _load_coa_accounts(adapter, company):
	columns = ["name", "account_name", "account_number", "root_type", "is_group", "disabled", "lft", "rgt", "parent_account", "company"]
	if not adapter.has_column("tabAccount", "account_number"):
		columns[2] = "'' AS account_number"
	select_cols = []
	for column in columns:
		if " AS " in column:
			select_cols.append(column)
		else:
			select_cols.append(f"`{column}`")
	rows = adapter.select(
		f"SELECT {', '.join(select_cols)} FROM `tabAccount` WHERE company = %(company)s",
		{"company": company},
	)
	for row in rows:
		row["is_group"] = cint(row.get("is_group"))
		row["disabled"] = cint(row.get("disabled"))
	return rows


def _find_reference_account(adapter, company, accounts, fieldname):
	exact_number, prefix, keywords = PROPOSED_REFERENCE_NUMBERS[fieldname]
	best = None
	best_score = -1
	for account in accounts:
		number, digits, first_four = _normalize_account_identity(account)
		name_lower = _account_name_lower(account)
		compact = _compact_name(name_lower)
		score = 0
		if number == exact_number:
			score = 100
		elif first_four == prefix and any(k in compact for k in keywords):
			score = 85
		elif first_four == prefix or digits.startswith(prefix):
			score = 60
		elif any(k in compact for k in keywords):
			score = 40
		if not score:
			continue
		if account.get("is_group"):
			score -= 15
		if account.get("disabled"):
			score -= 5
		if score > best_score:
			best = account
			best_score = score
	return best


def _use_fallback_reference(adapter, company, accounts, fieldname):
	account = _find_reference_account(adapter, company, accounts, fieldname)
	if not account:
		return None
	return {
		"name": account["name"],
		"account_name": account.get("account_name") or account["name"],
		"account_number": account.get("account_number") or "",
		"source": f"proposed reference {PROPOSED_REFERENCE_NUMBERS[fieldname][0]} (not yet in settings)",
	}


def load_cashflow_settings(adapter, company, accounts):
	singles = adapter.fetch_singles(
		"Inn Cashflow Settings",
		[
			"default_company",
			"hotel_title",
			"hotel_subtitle",
			"reconciliation_tolerance",
			"pb1_reference_account",
			"service_charge_reference_account",
		],
	)
	mode_rows = []
	if adapter.table_exists("tabInn Cashflow Non Cash Mode"):
		mode_rows = adapter.select(
			"""
			SELECT mode_of_payment, classification
			FROM `tabInn Cashflow Non Cash Mode`
			WHERE parent = 'Inn Cashflow Settings' AND parenttype = 'Inn Cashflow Settings'
			ORDER BY idx ASC
			"""
		)
	non_cash_modes = {}
	for row in mode_rows:
		mode = (row.get("mode_of_payment") or "").strip()
		if mode:
			non_cash_modes[mode] = (
				row.get("classification") or CLASSIFICATION_OTHER_NON_CASH
			).strip()
	mode_source = "existing Inn Cashflow Settings"
	if not non_cash_modes:
		non_cash_modes = dict(DEFAULT_NON_CASH_MODE_MAP)
		mode_source = "proposed defaults (City Ledger + Voucher) — settings not yet seeded"

	settings_seeded = bool(singles) or bool(mode_rows)
	tolerance_raw = singles.get("reconciliation_tolerance")
	tolerance = (
		flt(tolerance_raw)
		if tolerance_raw not in (None, "")
		else DEFAULT_RECONCILIATION_TOLERANCE
	)

	accounts_by_name = {row["name"]: row for row in accounts}
	references = {}
	warnings = []
	for fieldname in ("pb1_reference_account", "service_charge_reference_account"):
		value = (singles.get(fieldname) or "").strip()
		account = accounts_by_name.get(value) if value else None
		if value and account:
			references[fieldname] = {
				"name": account["name"],
				"account_name": account.get("account_name") or account["name"],
				"account_number": account.get("account_number") or "",
				"source": "existing Inn Cashflow Settings",
			}
		else:
			if value and not account:
				warnings.append(
					f"Inn Cashflow Settings {fieldname}={value!r} was not found in company {company}; "
					"using the proposed reference account for the dry-run."
				)
			fallback = _use_fallback_reference(adapter, company, accounts, fieldname)
			if fallback:
				references[fieldname] = fallback
			else:
				references[fieldname] = None
				warnings.append(
					f"No reference account found for {fieldname} "
					f"(expected {PROPOSED_REFERENCE_NUMBERS[fieldname][0]})."
				)

	return {
		"seeded_in_db": settings_seeded,
		"default_company": singles.get("default_company") or "",
		"hotel_title": singles.get("hotel_title") or "",
		"hotel_subtitle": singles.get("hotel_subtitle") or "",
		"reconciliation_tolerance": tolerance,
		"non_cash_modes": non_cash_modes,
		"non_cash_mode_source": mode_source,
		"references": references,
		"warnings": warnings,
	}


def _expand_account_tree(root_names, accounts_by_name):
	expanded = set()
	for name in root_names:
		account = accounts_by_name.get(name)
		if not account:
			continue
		expanded.add(name)
		if account.get("is_group") and account.get("lft") is not None and account.get("rgt") is not None:
			lft = account["lft"]
			rgt = account["rgt"]
			company = account.get("company")
			for candidate in accounts_by_name.values():
				if (
					candidate.get("company") == company
					and candidate.get("lft") is not None
					and candidate.get("rgt") is not None
					and candidate["lft"] >= lft
					and candidate["rgt"] <= rgt
				):
					expanded.add(candidate["name"])
	return expanded


def _leaf_set(account_names, accounts_by_name, company):
	return {
		name
		for name in account_names
		if name in accounts_by_name
		and accounts_by_name[name].get("company") == company
		and not accounts_by_name[name].get("is_group")
	}


def _simulated_bucket_plan(accounts_by_name, company):
	expense_leaves = [
		row
		for row in accounts_by_name.values()
		if row.get("company") == company
		and row.get("root_type") == "Expense"
		and not row.get("is_group")
	]
	categories = {"salary": [], "utilities": [], "operational": [], "excluded": []}
	for row in expense_leaves:
		categories[classify_account(row)].append(row)
	for rows in categories.values():
		rows.sort(
			key=lambda row: (
				_normalize_account_identity(row)[0] or "~",
				(row.get("account_name") or row.get("name") or "").lower(),
			)
		)

	category_by_bucket = {
		"Salary & Payroll": "salary",
		"Utilities & Building": "utilities",
		"Operational & F&B Cost": "operational",
	}
	buckets = []
	warnings = []
	for spec in DEFAULT_BUCKETS:
		bucket = {
			"name": spec["bucket_name"],
			"bucket_name": spec["bucket_name"],
			"source_type": spec["source_type"],
			"display_order": spec["display_order"],
			"color_hex": spec["color_hex"],
			"is_active": 1,
			"company": company,
			"description": spec["description"],
			"mapped_accounts": set(),
			"excluded_accounts": set(),
			"warnings": [],
		}
		category = category_by_bucket.get(spec["bucket_name"])
		if category:
			bucket["mapped_accounts"] = {row["name"] for row in categories[category]}
			if category == "operational":
				bucket["excluded_accounts"] = {row["name"] for row in categories["excluded"]}
			if not bucket["mapped_accounts"]:
				bucket["source_type"] = "Manual"
				bucket["warnings"].append(
					f"No existing GL Expense accounts matched {spec['bucket_name']}; "
					"created as Manual so the bucket is still available."
				)
		buckets.append(bucket)
		warnings.extend(bucket["warnings"])
	fallback_operational = [
		row
		for row in categories["operational"]
		if is_fallback_operational_account(row)
	]
	return {
		"source": (
			"simulated default 5-bucket seeder plan (READ-ONLY; no buckets were created)"
		),
		"buckets": buckets,
		"warnings": warnings,
		"fallback_operational_accounts": fallback_operational,
		"expense_leaf_count": len(expense_leaves),
	}


def load_bucket_config(adapter, company, accounts_by_name):
	accounts = list(accounts_by_name.values())
	existing_buckets = []
	if adapter.table_exists("tabInn Cashflow Bucket"):
		existing_buckets = adapter.select(
			"""
			SELECT name, bucket_name, display_order, color_hex, source_type, is_active, company
			FROM `tabInn Cashflow Bucket`
			WHERE is_active = 1
			  AND (IFNULL(company, '') = '' OR company = %(company)s)
			ORDER BY display_order ASC, bucket_name ASC
			""",
			{"company": company},
		)
	if existing_buckets:
		bucket_names = [row["name"] for row in existing_buckets]
		params = {"buckets": tuple(bucket_names)}
		placeholders = ", ".join(f"%(b{i})s" for i in range(len(bucket_names)))
		params = {f"b{i}": name for i, name in enumerate(bucket_names)}
		child_rows = []
		if adapter.table_exists("tabInn Cashflow Bucket Account"):
			child_rows = adapter.select(
				f"""
				SELECT parent, parentfield, account
				FROM `tabInn Cashflow Bucket Account`
				WHERE parenttype = 'Inn Cashflow Bucket'
				  AND parent IN ({placeholders})
				ORDER BY idx ASC
				""",
				params,
			)
		mapped_by_bucket = {name: set() for name in bucket_names}
		excluded_by_bucket = {name: set() for name in bucket_names}
		for row in child_rows:
			if row.get("parentfield") == "accounts":
				mapped_by_bucket.setdefault(row["parent"], set()).add(row["account"])
			elif row.get("parentfield") == "excluded_accounts":
				excluded_by_bucket.setdefault(row["parent"], set()).add(row["account"])
		buckets = []
		for row in existing_buckets:
			buckets.append(
				{
					"name": row["name"],
					"bucket_name": row.get("bucket_name") or row["name"],
					"source_type": row.get("source_type") or "GL",
					"display_order": cint(row.get("display_order")),
					"color_hex": row.get("color_hex") or "#2B4C7E",
					"is_active": 1,
					"company": row.get("company") or "",
					"description": "",
					"mapped_accounts": mapped_by_bucket.get(row["name"], set()),
					"excluded_accounts": excluded_by_bucket.get(row["name"], set()),
					"warnings": [],
				}
			)
		return {
			"source": f"existing active Inn Cashflow Bucket records ({len(buckets)})",
			"buckets": buckets,
			"warnings": [],
			"fallback_operational_accounts": [],
			"expense_leaf_count": sum(
				1
				for row in accounts
				if row.get("root_type") == "Expense" and not row.get("is_group")
			),
		}

	plan = _simulated_bucket_plan(accounts_by_name, company)
	plan["existing_bucket_records_found"] = False
	if adapter.table_exists("tabInn Cashflow Bucket"):
		count_rows = adapter.select(
			"SELECT COUNT(*) AS c FROM `tabInn Cashflow Bucket` WHERE is_active = 1 "
			"AND (IFNULL(company, '') = '' OR company = %(company)s)",
			{"company": company},
		)
		plan["existing_bucket_records_found"] = bool(cint(count_rows[0].get("c"))) if count_rows else False
	return plan


# ---------------------------------------------------------------------------
# Inflow engine replication
# ---------------------------------------------------------------------------
def _settings_line_map(settings_context):
	line_map = dict(TRANSACTION_TYPE_LINES)
	for field, line in SETTING_FIELD_LINES.items():
		configured = settings_context.get(field)
		if configured:
			line_map[configured] = line
	return line_map


def _tax_service_types(settings_context):
	types = set(TAX_SERVICE_TYPES)
	for field in ("room_revenue_transaction_type", "breakfast_revenue_transaction_type"):
		configured = settings_context.get(field)
		if configured:
			types.add(f"{configured} Tax/Service")
	return types


def _new_money_bucket():
	return {
		LINE_ROOM: 0.0,
		LINE_BREAKFAST: 0.0,
		LINE_RESTAURANT: 0.0,
		LINE_ROOM_SERVICE: 0.0,
		LINE_BANQUET: 0.0,
		LINE_LAUNDRY: 0.0,
		LINE_OTHER: 0.0,
		"room_revenue_nett": 0.0,
		"room_revenue_tax_service": 0.0,
		"room_revenue_gross": 0.0,
		"breakfast_nett": 0.0,
		"breakfast_tax_service": 0.0,
		"breakfast_gross": 0.0,
		"commission": 0.0,
		"refund": 0.0,
		"total_collected": 0.0,
		"modes": {},
	}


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

	unattributed_credit = total_folio_credits - mode_total
	if abs(unattributed_credit) > 0.005:
		cash_by_mode["Unspecified"] = flt(cash_by_mode.get("Unspecified")) + unattributed_credit

	non_cash_credits = city_ledger_billed + voucher_non_cash + other_non_cash
	front_desk_cash_collected = total_folio_credits - non_cash_credits - refunds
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
		"open_folio_unpaid": flt(open_folio_unpaid),
		"revenue_minus_cash": gross_revenue - front_desk_cash_collected,
		"cash_by_mode": cash_by_mode,
		"non_cash_by_mode": non_cash_by_mode,
	}


def decompose_inflows(money_buckets, non_cash_mode_map, manual_inflow_lines=None, open_folio_unpaid=0.0):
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


def _fetch_inn_hotels_setting(adapter):
	context = {field: None for field in INN_HOTELS_SETTING_FIELDS}
	values = adapter.fetch_singles("Inn Hotels Setting", list(INN_HOTELS_SETTING_FIELDS))
	for field in INN_HOTELS_SETTING_FIELDS:
		context[field] = values.get(field)
	return context


def _get_money_buckets(adapter, from_date, to_date, line_map, tax_service_types, company):
	rows = adapter.select(
		"""
		SELECT trx.audit_date, trx.transaction_type, trx.flag, trx.mode_of_payment,
		       COALESCE(res.channel, folio.channel, %(unassigned)s) AS channel,
		       SUM(trx.amount) AS amount
		FROM `tabInn Folio Transaction` trx
		INNER JOIN `tabInn Folio` folio ON folio.name = trx.parent
		LEFT JOIN `tabInn Reservation` res ON res.name = folio.reservation_id
		WHERE trx.audit_date BETWEEN %(from_date)s AND %(to_date)s
		  AND trx.is_void = 0
		  AND (
			EXISTS (
				SELECT 1 FROM `tabAccount` acc
				WHERE acc.name = trx.debit_account AND acc.company = %(company)s
			)
			OR EXISTS (
				SELECT 1 FROM `tabAccount` acc
				WHERE acc.name = trx.credit_account AND acc.company = %(company)s
			)
			OR (
				IFNULL(trx.debit_account, '') = ''
				AND IFNULL(trx.credit_account, '') = ''
			)
		  )
		GROUP BY trx.audit_date, trx.transaction_type, trx.flag, trx.mode_of_payment, channel
		""",
		{
			"unassigned": UNASSIGNED_CHANNEL,
			"from_date": from_date,
			"to_date": to_date,
			"company": company,
		},
	)
	buckets = {}
	charge_types = set()
	for row in rows:
		flag = (row.get("flag") or "").strip().lower()
		if flag != "credit":
			charge_types.add(row.get("transaction_type"))
		business_date = parse_date(row.get("audit_date"))
		channel = row.get("channel") or UNASSIGNED_CHANNEL
		bucket = buckets.setdefault(business_date, {}).setdefault(channel, _new_money_bucket())
		amount = flt(row.get("amount"))
		if flag == "credit":
			bucket["total_collected"] += amount
			if row.get("mode_of_payment"):
				mode = row["mode_of_payment"]
				bucket["modes"][mode] = bucket["modes"].get(mode, 0.0) + amount
			continue
		line = line_map.get(row.get("transaction_type"), LINE_OTHER)
		if line == LINE_COMMISSION:
			bucket["commission"] += amount
		elif line == LINE_REFUND:
			bucket["refund"] += amount
		elif line in SPLIT_LINES:
			nett_field, tax_field, gross_field = SPLIT_LINES[line]
			if row.get("transaction_type") in tax_service_types:
				bucket[tax_field] += amount
			else:
				bucket[nett_field] += amount
			bucket[gross_field] += amount
		else:
			bucket[line] = bucket.get(line, 0.0) + amount
	unmapped = sorted({t for t in charge_types if t and t not in line_map})
	return buckets, unmapped


def _get_open_folio_unpaid_by_channel(adapter, to_date, company):
	rows = adapter.select(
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
						WHERE acc.name = trx.debit_account AND acc.company = %(company)s
					)
					OR EXISTS (
						SELECT 1 FROM `tabAccount` acc
						WHERE acc.name = trx.credit_account AND acc.company = %(company)s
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
		{"to_date": to_date, "unassigned": UNASSIGNED_CHANNEL, "company": company},
	)
	return {(row.get("channel") or UNASSIGNED_CHANNEL): flt(row.get("unpaid")) for row in rows}


def _get_manual_inflow_lines(adapter, from_date, to_date, company):
	if not (
		adapter.table_exists("tabInn Cashflow Period Entry")
		and adapter.table_exists("tabInn Cashflow Manual Line")
	):
		return []
	return adapter.select(
		"""
		SELECT pe.name AS period_entry, pe.period_start, pe.period_end,
		       ml.category_label, ml.amount, ml.notes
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
	)


def calculate_inflows_dry(adapter, from_date, to_date, company, non_cash_modes):
	context = _fetch_inn_hotels_setting(adapter)
	line_map = _settings_line_map(context)
	tax_service_types = _tax_service_types(context)
	money_buckets, unmapped_trx_types = _get_money_buckets(
		adapter, from_date, to_date, line_map, tax_service_types, company
	)
	unpaid_by_channel = _get_open_folio_unpaid_by_channel(adapter, to_date, company)
	open_folio_unpaid = sum(unpaid_by_channel.values())
	manual_inflow_lines = _get_manual_inflow_lines(adapter, from_date, to_date, company)
	result = decompose_inflows(
		money_buckets=money_buckets,
		non_cash_mode_map=non_cash_modes,
		manual_inflow_lines=manual_inflow_lines,
		open_folio_unpaid=open_folio_unpaid,
	)
	result["unmapped_transaction_types"] = unmapped_trx_types
	result["open_folio_unpaid_by_channel"] = unpaid_by_channel

	merged_by_channel = _merge_money_buckets(money_buckets)
	all_channels = sorted(set(merged_by_channel.keys()) | set(unpaid_by_channel.keys()))
	channel_rows = []
	for channel in all_channels:
		ch_money = merged_by_channel.get(channel) or {}
		decomposed = decompose_channel_inflows(
			ch_money,
			non_cash_modes,
			open_folio_unpaid=unpaid_by_channel.get(channel, 0.0),
		)
		decomposed["channel"] = channel
		channel_rows.append(decomposed)
	channel_rows.sort(
		key=lambda r: (
			-(r["city_ledger_billed"] + r["open_folio_unpaid"]),
			-r["gross_revenue"],
			r["channel"],
		)
	)
	result["by_channel"] = channel_rows
	return result


# ---------------------------------------------------------------------------
# Outflow engine replication
# ---------------------------------------------------------------------------
def _gl_closing_clause(adapter, alias="gle"):
	clauses = [f"AND IFNULL({alias}.voucher_type, '') != '{PERIOD_CLOSING_VOUCHER_TYPE}'"]
	if adapter.has_column("tabGL Entry", "is_closing"):
		clauses.append(f"AND IFNULL({alias}.is_closing, 0) = 0")
	return "\n\t\t  ".join(clauses)


def _get_gl_totals(adapter, from_date, to_date, company):
	closing = _gl_closing_clause(adapter)
	rows = adapter.select(
		f"""
		SELECT gle.account, acc.account_name, acc.root_type, IFNULL(acc.disabled, 0) AS disabled,
		       COALESCE(SUM(gle.debit - gle.credit), 0) AS amount
		FROM `tabGL Entry` gle
		INNER JOIN `tabAccount` acc ON acc.name = gle.account
		WHERE gle.is_cancelled = 0
		  AND IFNULL(gle.is_opening, 'No') = 'No'
		  {closing}
		  AND gle.company = %(company)s
		  AND acc.company = %(company)s
		  AND acc.is_group = 0
		  AND gle.posting_date BETWEEN %(from_date)s AND %(to_date)s
		GROUP BY gle.account, acc.account_name, acc.root_type, acc.disabled
		HAVING ABS(COALESCE(SUM(gle.debit - gle.credit), 0)) > %(eps)s
		""",
		{
			"company": company,
			"from_date": from_date,
			"to_date": to_date,
			"eps": ZERO_EPSILON,
		},
	)
	return {
		row["account"]: {
			"account": row["account"],
			"account_name": row.get("account_name") or row["account"],
			"root_type": row.get("root_type"),
			"disabled": cint(row.get("disabled")),
			"amount": flt(row.get("amount")),
		}
		for row in rows
	}


def _get_manual_outflow_lines(adapter, from_date, to_date, company):
	if not (
		adapter.table_exists("tabInn Cashflow Period Entry")
		and adapter.table_exists("tabInn Cashflow Manual Line")
	):
		return []
	return adapter.select(
		"""
		SELECT pe.name AS period_entry, pe.period_start, pe.period_end,
		       ml.bucket, ml.category_label, ml.amount, ml.notes
		FROM `tabInn Cashflow Manual Line` ml
		INNER JOIN `tabInn Cashflow Period Entry` pe
			ON pe.name = ml.parent AND ml.parenttype = 'Inn Cashflow Period Entry'
		WHERE pe.company = %(company)s
		  AND pe.period_start >= %(from_date)s
		  AND pe.period_end <= %(to_date)s
		  AND ml.direction = 'Outflow'
		ORDER BY pe.period_start ASC, ml.idx ASC
		""",
		{"company": company, "from_date": from_date, "to_date": to_date},
	)


def calculate_outflows_dry(adapter, from_date, to_date, company, accounts_by_name, bucket_config):
	active_buckets = bucket_config["buckets"]
	manual_rows = _get_manual_outflow_lines(adapter, from_date, to_date, company)
	manual_by_bucket = {}
	for row in manual_rows:
		bname = row.get("bucket") or "Unassigned Manual Outflows"
		manual_by_bucket.setdefault(bname, []).append(
			{
				"period_entry": row.get("period_entry"),
				"period_start": str(row.get("period_start")) if row.get("period_start") else None,
				"period_end": str(row.get("period_end")) if row.get("period_end") else None,
				"category_label": row.get("category_label") or "",
				"amount": flt(row.get("amount")),
				"notes": row.get("notes") or "",
				"source": "Manual",
			}
		)

	bucket_leaf_map = {}
	all_mapped_leaves = set()
	all_excluded_leaves = set()
	for bucket in active_buckets:
		excluded_tree = _expand_account_tree(bucket["excluded_accounts"], accounts_by_name)
		all_excluded_leaves |= _leaf_set(excluded_tree, accounts_by_name, company)
		if bucket["source_type"] in ("GL", "Hybrid"):
			mapped_tree = _expand_account_tree(bucket["mapped_accounts"], accounts_by_name)
			effective = mapped_tree - excluded_tree
			leaves = _leaf_set(effective, accounts_by_name, company)
		else:
			leaves = set()
		bucket_leaf_map[bucket["name"]] = leaves
		all_mapped_leaves |= leaves

	all_gl_in_range = _get_gl_totals(adapter, from_date, to_date, company)
	buckets_output = []
	active_names = set()
	for bucket in active_buckets:
		active_names.add(bucket["name"])
		leaves = bucket_leaf_map[bucket["name"]]
		gl_items = []
		gl_total = 0.0
		for account_name in sorted(leaves):
			gl_row = all_gl_in_range.get(account_name)
			if not gl_row:
				continue
			amt = flt(gl_row["amount"])
			gl_total += amt
			gl_items.append(
				{
					"account": account_name,
					"account_name": gl_row["account_name"],
					"amount": amt,
					"source": "GL",
				}
			)
		gl_items.sort(key=lambda item: (-abs(item["amount"]), item["account"]))
		m_lines = manual_by_bucket.get(bucket["name"], [])
		manual_total = sum(flt(line["amount"]) for line in m_lines)
		buckets_output.append(
			{
				"bucket_name": bucket["bucket_name"],
				"bucket_doc_name": bucket["name"],
				"display_order": cint(bucket.get("display_order")),
				"color_hex": bucket.get("color_hex") or "#2B4C7E",
				"source_type": bucket.get("source_type") or "GL",
				"is_active": 1,
				"gl_amount": gl_total,
				"manual_amount": manual_total,
				"total_amount": gl_total + manual_total,
				"pct_of_available": 0.0,
				"gl_accounts": gl_items,
				"manual_lines": m_lines,
				"warnings": list(bucket.get("warnings") or []),
			}
		)

	for orphan_bucket, m_lines in sorted(manual_by_bucket.items()):
		if orphan_bucket in active_names:
			continue
		manual_total = sum(flt(line["amount"]) for line in m_lines)
		meta_row = None
		if adapter.table_exists("tabInn Cashflow Bucket"):
			meta_rows = adapter.select(
				"""
				SELECT display_order, color_hex, source_type
				FROM `tabInn Cashflow Bucket` WHERE name = %(name)s
				""",
				{"name": orphan_bucket},
			)
			meta_row = meta_rows[0] if meta_rows else None
		buckets_output.append(
			{
				"bucket_name": orphan_bucket,
				"bucket_doc_name": orphan_bucket,
				"display_order": cint(meta_row.get("display_order")) if meta_row else 999,
				"color_hex": (
					meta_row.get("color_hex")
					if meta_row and meta_row.get("color_hex")
					else "#64748B"
				),
				"source_type": meta_row.get("source_type") if meta_row else "Manual",
				"is_active": 0,
				"gl_amount": 0.0,
				"manual_amount": manual_total,
				"total_amount": manual_total,
				"pct_of_available": 0.0,
				"gl_accounts": [],
				"manual_lines": m_lines,
				"warnings": [],
			}
		)

	covered_accounts = all_mapped_leaves | all_excluded_leaves
	unmapped_gl_expenses = []
	for account_name, row in all_gl_in_range.items():
		if row.get("root_type") != "Expense":
			continue
		if account_name in covered_accounts:
			continue
		unmapped_gl_expenses.append(
			{
				"account": account_name,
				"account_name": row["account_name"],
				"amount": flt(row["amount"]),
			}
		)
	unmapped_gl_expenses.sort(key=lambda item: (-abs(item["amount"]), item["account"]))

	# Excluded GL movements (for review; they are intentionally not in any bucket).
	excluded_movements = []
	for account_name in sorted(all_excluded_leaves):
		gl_row = all_gl_in_range.get(account_name)
		if not gl_row:
			continue
		excluded_movements.append(
			{
				"account": account_name,
				"account_name": gl_row["account_name"],
				"account_number": (accounts_by_name.get(account_name) or {}).get("account_number") or "",
				"amount": flt(gl_row["amount"]),
				"root_type": gl_row.get("root_type"),
			}
		)
	excluded_movements.sort(key=lambda item: (-abs(item["amount"]), item["account"]))

	total_outflows = sum(flt(bucket["total_amount"]) for bucket in buckets_output)
	unmapped_gl_total = sum(flt(item["amount"]) for item in unmapped_gl_expenses)
	return {
		"total_outflows": total_outflows,
		"buckets": buckets_output,
		"unmapped_gl_expenses": unmapped_gl_expenses,
		"unmapped_gl_total": unmapped_gl_total,
		"excluded_movements": excluded_movements,
		"excluded_movements_total": sum(flt(item["amount"]) for item in excluded_movements),
		"all_gl_expense_movement_total": sum(
			flt(row["amount"]) for row in all_gl_in_range.values() if row.get("root_type") == "Expense"
		),
		"bucket_config_source": bucket_config["source"],
		"fallback_operational_accounts": bucket_config.get("fallback_operational_accounts") or [],
		"bucket_warnings": list(bucket_config.get("warnings") or []),
		"all_gl_in_range": all_gl_in_range,
		"managed_leaves": all_mapped_leaves | all_excluded_leaves,
	}


# ---------------------------------------------------------------------------
# Period state, bank-anchor reconciliation, accrued references
# ---------------------------------------------------------------------------
def iter_year_months(from_date, to_date):
	start = from_date
	end = to_date
	y, m = start.year, start.month
	while (y, m) <= (end.year, end.month):
		yield y, m
		if m == 12:
			y += 1
			m = 1
		else:
			m += 1


def _is_missing_balance(value):
	return value is None or abs(flt(value)) <= ZERO_EPSILON


def _entry_label(entry):
	start = parse_date(entry.get("period_start"))
	return f"{start.year:04d}-{start.month:02d}"


def _match_entry_for_month(entries, year, month):
	last_day = calendar.monthrange(year, month)[1]
	m_start = date(year, month, 1)
	m_end = date(year, month, last_day)
	for entry in entries:
		if parse_date(entry["period_start"]) <= m_end and parse_date(entry["period_end"]) >= m_start:
			return entry
	return None


def evaluate_period_state(from_date, to_date, period_entries):
	months = list(iter_year_months(from_date, to_date))
	closed_months = []
	open_or_missing_months = []
	provisional_reasons = []
	for year, month in months:
		label = f"{year:04d}-{month:02d}"
		entry = _match_entry_for_month(period_entries, year, month)
		if entry and entry.get("status") == "Closed":
			closed_months.append(label)
		else:
			open_or_missing_months.append(label)
			if entry:
				provisional_reasons.append(
					f"Period {label} is {entry.get('status') or 'Draft'}, not Closed."
				)
			else:
				provisional_reasons.append(f"No period entry exists for {label}.")

	first_y, first_m = months[0]
	last_y, last_m = months[-1]
	first_entry = _match_entry_for_month(period_entries, first_y, first_m)
	last_entry = _match_entry_for_month(period_entries, last_y, last_m)
	opening_missing = bool(
		first_entry is not None and _is_missing_balance(first_entry.get("opening_bank_cash"))
	)
	closing_missing = bool(
		last_entry is not None
		and last_entry.get("status") == "Closed"
		and _is_missing_balance(last_entry.get("actual_closing_bank_cash"))
	)
	has_opening_anchor = bool(first_entry is not None and not opening_missing)
	has_closing_anchor = bool(
		last_entry is not None
		and last_entry.get("status") == "Closed"
		and not closing_missing
	)
	if opening_missing:
		provisional_reasons.append(
			"Opening bank & cash balance is missing for period "
			f"{_entry_label(first_entry)} ({first_entry.get('name')})."
		)
	if closing_missing:
		provisional_reasons.append(
			"Closing bank & cash balance is missing for Closed period "
			f"{_entry_label(last_entry)} ({last_entry.get('name')})."
		)
	boundary_aligned = bool(
		first_entry is not None
		and last_entry is not None
		and parse_date(first_entry["period_start"]) == from_date
		and parse_date(last_entry["period_end"]) == to_date
	)
	if first_entry is not None and last_entry is not None and not boundary_aligned:
		provisional_reasons.append(
			f"Date range {from_date} to {to_date} does not align with period "
			f"boundaries ({date_str(first_entry['period_start'])} to "
			f"{date_str(last_entry['period_end'])})."
		)
	is_provisional = bool(
		open_or_missing_months
		or not has_opening_anchor
		or not has_closing_anchor
		or not boundary_aligned
	)
	return {
		"first_entry": first_entry,
		"last_entry": last_entry,
		"closed_months": closed_months,
		"open_or_missing_months": open_or_missing_months,
		"provisional_reasons": provisional_reasons,
		"has_opening_anchor": has_opening_anchor,
		"has_closing_anchor": has_closing_anchor,
		"opening_missing": opening_missing,
		"closing_missing": closing_missing,
		"boundary_aligned": boundary_aligned,
		"is_provisional": is_provisional,
	}


def compute_bank_reconciliation(
	from_date, to_date, period_entries, total_cash_in, total_outflows, reconciliation_tolerance
):
	state = evaluate_period_state(from_date, to_date, period_entries)
	first_entry = state["first_entry"]
	last_entry = state["last_entry"]
	has_opening_anchor = state["has_opening_anchor"]
	has_closing_anchor = state["has_closing_anchor"]
	is_provisional = state["is_provisional"]

	if first_entry is None:
		opening_balance = 0.0
	elif has_opening_anchor:
		opening_balance = flt(first_entry.get("opening_bank_cash"))
	else:
		opening_balance = None
	actual_closing_balance = (
		flt(last_entry.get("actual_closing_bank_cash"))
		if has_closing_anchor and last_entry is not None
		else None
	)
	if opening_balance is None:
		total_cash_available = None
		expected_sisa_saldo = None
		expected_sisa_saldo_pct = None
	else:
		total_cash_available = opening_balance + flt(total_cash_in)
		expected_sisa_saldo = total_cash_available - flt(total_outflows)
		expected_sisa_saldo_pct = safe_percentage(expected_sisa_saldo, total_cash_available)
	tolerance = flt(reconciliation_tolerance)
	if is_provisional:
		selisih_unrecorded = (
			actual_closing_balance - expected_sisa_saldo
			if actual_closing_balance is not None and expected_sisa_saldo is not None
			else None
		)
		reconciliation_status = "provisional"
	else:
		selisih_unrecorded = actual_closing_balance - expected_sisa_saldo
		reconciliation_status = (
			"reconciled" if abs(selisih_unrecorded) <= tolerance else "variance"
		)
	return {
		"opening_balance": opening_balance,
		"total_cash_available": total_cash_available,
		"total_outflows": flt(total_outflows),
		"expected_sisa_saldo": expected_sisa_saldo,
		"expected_sisa_saldo_pct": expected_sisa_saldo_pct,
		"actual_closing_balance": actual_closing_balance,
		"selisih_unrecorded": selisih_unrecorded,
		"reconciliation_tolerance": tolerance,
		"reconciliation_status": reconciliation_status,
		"is_provisional": is_provisional,
		"has_opening_anchor": has_opening_anchor,
		"has_closing_anchor": has_closing_anchor,
		"closed_months": state["closed_months"],
		"open_or_missing_months": state["open_or_missing_months"],
		"provisional_reasons": state["provisional_reasons"],
		"banner_reason": (
			" ".join(state["provisional_reasons"]) if state["is_provisional"] else ""
		),
	}


def _get_period_entries(adapter, from_date, to_date, company):
	if not adapter.table_exists("tabInn Cashflow Period Entry"):
		return []
	return adapter.select(
		"""
		SELECT name, company, fiscal_year, month, status, period_start, period_end,
		       opening_bank_cash, actual_closing_bank_cash,
		       accrued_pb1_reference, accrued_service_charge_reference
		FROM `tabInn Cashflow Period Entry`
		WHERE company = %(company)s
		  AND period_start <= %(to_date)s
		  AND period_end >= %(from_date)s
		ORDER BY period_start ASC
		""",
		{"company": company, "from_date": from_date, "to_date": to_date},
	)


def _get_accrued_gl_amount(adapter, company, account, period_start, period_end):
	if not company or not account:
		return 0.0
	rows = adapter.select(
		"SELECT name, lft, rgt, is_group, company FROM `tabAccount` WHERE name = %(account)s",
		{"account": account},
	)
	if not rows:
		return 0.0
	acc_info = rows[0]
	closing = _gl_closing_clause(adapter)
	params = {
		"company": company,
		"period_start": period_start,
		"period_end": period_end,
	}
	if cint(acc_info.get("is_group")):
		params.update(
			{
				"lft": acc_info.get("lft"),
				"rgt": acc_info.get("rgt"),
				"acc_company": acc_info.get("company"),
			}
		)
		sql = f"""
			SELECT COALESCE(SUM(gle.credit - gle.debit), 0) AS net_credit
			FROM `tabGL Entry` gle
			INNER JOIN `tabAccount` acc ON acc.name = gle.account
			WHERE gle.is_cancelled = 0
			  AND IFNULL(gle.is_opening, 'No') = 'No'
			  {closing}
			  AND gle.company = %(company)s
			  AND acc.company = %(acc_company)s
			  AND acc.lft >= %(lft)s
			  AND acc.rgt <= %(rgt)s
			  AND gle.posting_date BETWEEN %(period_start)s AND %(period_end)s
		"""
	else:
		params["account"] = account
		sql = f"""
			SELECT COALESCE(SUM(gle.credit - gle.debit), 0) AS net_credit
			FROM `tabGL Entry` gle
			WHERE gle.is_cancelled = 0
			  AND IFNULL(gle.is_opening, 'No') = 'No'
			  {closing}
			  AND gle.company = %(company)s
			  AND gle.account = %(account)s
			  AND gle.posting_date BETWEEN %(period_start)s AND %(period_end)s
		"""
	rows = adapter.select(sql, params)
	return flt(rows[0].get("net_credit")) if rows else 0.0


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def validate_month_aligned_range(from_date, to_date):
	start_date = parse_date(from_date)
	end_date = parse_date(to_date)
	if start_date > end_date:
		raise ValueError(f"from date {start_date} cannot be after to date {end_date}")
	expected_start = date(start_date.year, start_date.month, 1)
	expected_end = date(
		end_date.year, end_date.month, calendar.monthrange(end_date.year, end_date.month)[1]
	)
	if start_date != expected_start or end_date != expected_end:
		raise ValueError(
			"Dry-run ranges must cover whole calendar months because period entries, "
			f"manual lines and bank anchors are monthly. Got {start_date} to {end_date}."
		)
	return start_date, end_date


def compute_dry_run(adapter, company, from_date, to_date, include_account_detail=True):
	from_date, to_date = validate_month_aligned_range(from_date, to_date)
	snapshot_before = adapter.snapshot_tables(from_date, to_date)
	company_row = _load_company(adapter, company)
	abbr = company_row.get("abbr") or ""
	accounts = _load_coa_accounts(adapter, company)
	accounts_by_name = {row["name"]: row for row in accounts}
	settings = load_cashflow_settings(adapter, company, accounts)
	bucket_config = load_bucket_config(adapter, company, accounts_by_name)

	inflows = calculate_inflows_dry(
		adapter, from_date, to_date, company, settings["non_cash_modes"]
	)
	outflows = calculate_outflows_dry(
		adapter, from_date, to_date, company, accounts_by_name, bucket_config
	)
	period_entries = _get_period_entries(adapter, from_date, to_date, company)
	reconciliation = compute_bank_reconciliation(
		from_date=from_date,
		to_date=to_date,
		period_entries=period_entries,
		total_cash_in=inflows["total_cash_in"],
		total_outflows=outflows["total_outflows"],
		reconciliation_tolerance=settings["reconciliation_tolerance"],
	)
	total_cash_available = reconciliation["total_cash_available"]
	for bucket in outflows["buckets"]:
		bucket["pct_of_available"] = safe_percentage(
			bucket["total_amount"], total_cash_available
		)
	outflows["total_outflows_pct"] = safe_percentage(
		outflows["total_outflows"], total_cash_available
	)
	snapshot_after = adapter.snapshot_tables(from_date, to_date)
	accrued = {"pb1_accrued": 0.0, "service_charge_accrued": 0.0}
	for fieldname, key in (
		("pb1_reference_account", "pb1_accrued"),
		("service_charge_reference_account", "service_charge_accrued"),
	):
		ref = settings["references"].get(fieldname)
		if ref:
			accrued[key] = _get_accrued_gl_amount(
				adapter, company, ref["name"], from_date, to_date
			)

	effective_existing_buckets = []
	if adapter.table_exists("tabInn Cashflow Bucket"):
		effective_existing_buckets = adapter.select(
			"SELECT name, bucket_name, company, is_active FROM `tabInn Cashflow Bucket` "
			"WHERE IFNULL(company, '') = '' OR company = %(company)s",
			{"company": company},
		)
	# Capture the proof after the final lookup so the reported SELECT count
	# covers every script-issued statement in the dry-run.
	read_only_proof = {
		"adapter": adapter.label,
		"select_statements": adapter.select_statements,
		"non_select_statements": adapter.non_select_statements,
		"rejected_statements": adapter.rejected_statements,
		"all_statements_select": True,
		"snapshot_before": snapshot_before,
		"snapshot_after": snapshot_after,
		"fingerprints_unchanged": snapshot_before == snapshot_after,
	}
	if not read_only_proof["fingerprints_unchanged"]:
		raise RuntimeError(
			"Read-only proof FAILED: table row fingerprints changed during the dry-run. "
			"This should never happen because only SELECT statements are allowed; "
			"stop and investigate before trusting any numbers."
		)
	return {
		"script_version": SCRIPT_VERSION,
		"generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
		"company": company,
		"company_abbr": abbr,
		"currency": company_row.get("default_currency") or "IDR",
		"from_date": date_str(from_date),
		"to_date": date_str(to_date),
		"tables": {
			"cashflow_bucket": adapter.table_exists("tabInn Cashflow Bucket"),
			"cashflow_bucket_account": adapter.table_exists("tabInn Cashflow Bucket Account"),
			"cashflow_period_entry": adapter.table_exists("tabInn Cashflow Period Entry"),
			"cashflow_manual_line": adapter.table_exists("tabInn Cashflow Manual Line"),
			"cashflow_non_cash_mode": adapter.table_exists("tabInn Cashflow Non Cash Mode"),
		},
		"existing_buckets": effective_existing_buckets,
		"settings": settings,
		"bucket_config_source": bucket_config["source"],
		"inflows": inflows,
		"outflows": outflows,
		"period_entries": period_entries,
		"reconciliation": reconciliation,
		"accrued_references": accrued,
		"read_only_proof": read_only_proof,
		"include_account_detail": bool(include_account_detail),
		"metadata": {
			"period_state": evaluate_period_state(from_date, to_date, period_entries),
			"expense_leaf_count": bucket_config.get("expense_leaf_count", 0),
			"fallback_operational_accounts": [
				{
					"account": row["name"],
					"account_name": row.get("account_name") or row["name"],
					"account_number": row.get("account_number") or "",
				}
				for row in (bucket_config.get("fallback_operational_accounts") or [])
			],
		},
	}


# ---------------------------------------------------------------------------
# Engine comparison (bench execute mode)
# ---------------------------------------------------------------------------
def compare_with_engine(result, company, from_date, to_date):
	try:
		from inn.inn_hotels.cashflow.summary import build_cashflow_summary
	except Exception as exc:  # pragma: no cover - deployment dependent
		return {
			"available": False,
			"error": f"Could not import build_cashflow_summary: {exc}",
			"checks": [],
			"all_match": False,
		}
	try:
		engine = build_cashflow_summary(str(from_date), str(to_date), company)
	except Exception as exc:
		return {
			"available": False,
			"error": f"build_cashflow_summary failed: {exc}",
			"checks": [],
			"all_match": False,
		}
	checks = []

	def add(label, dry_value, engine_value):
		if isinstance(dry_value, (int, float)) or isinstance(engine_value, (int, float)):
			match = (
				dry_value is not None
				and engine_value is not None
				and abs(flt(dry_value) - flt(engine_value)) <= 0.01
			)
		elif dry_value is None or engine_value is None:
			match = dry_value is None and engine_value is None
		else:
			match = dry_value == engine_value
			if isinstance(dry_value, float) or isinstance(engine_value, float):
				match = abs(flt(dry_value) - flt(engine_value)) <= 0.01
		checks.append({"check": label, "dry_run": dry_value, "engine": engine_value, "match": match})

	for key in (
		"gross_revenue",
		"commission",
		"total_folio_credits",
		"city_ledger_billed",
		"voucher_non_cash",
		"other_non_cash",
		"non_cash_credits",
		"refunds",
		"front_desk_cash_collected",
		"late_ota_and_manual_inflows",
		"total_cash_in",
		"open_folio_unpaid",
		"revenue_minus_cash",
	):
		add(f"inflows.{key}", result["inflows"][key], engine["inflows"][key])
	add(
		"outflows.total_outflows",
		result["outflows"]["total_outflows"],
		engine["outflows"]["total_outflows"],
	)
	add(
		"outflows.unmapped_gl_total",
		result["outflows"]["unmapped_gl_total"],
		engine["outflows"]["unmapped_gl_total"],
	)
	add(
		"outflows.unmapped_gl_count",
		len(result["outflows"]["unmapped_gl_expenses"]),
		len(engine["outflows"]["unmapped_gl_expenses"]),
	)
	engine_buckets = {b["bucket_name"]: b for b in engine["outflows"]["buckets"]}
	dry_buckets = {b["bucket_name"]: b for b in result["outflows"]["buckets"]}
	for name in sorted(set(engine_buckets) | set(dry_buckets)):
		add(
			f"outflows.bucket[{name}].total",
			(dry_buckets.get(name) or {}).get("total_amount"),
			(engine_buckets.get(name) or {}).get("total_amount"),
		)
		add(
			f"outflows.bucket[{name}].gl",
			(dry_buckets.get(name) or {}).get("gl_amount"),
			(engine_buckets.get(name) or {}).get("gl_amount"),
		)
		add(
			f"outflows.bucket[{name}].manual",
			(dry_buckets.get(name) or {}).get("manual_amount"),
			(engine_buckets.get(name) or {}).get("manual_amount"),
		)
	for key in (
		"opening_balance",
		"total_cash_available",
		"total_outflows",
		"expected_sisa_saldo",
		"actual_closing_balance",
		"selisih_unrecorded",
		"reconciliation_status",
		"is_provisional",
	):
		add(
			f"reconciliation.{key}",
			result["reconciliation"][key],
			engine["reconciliation"][key],
		)
	add(
		"accrued.pb1_accrued",
		result["accrued_references"]["pb1_accrued"],
		engine["accrued_references"]["pb1_accrued"],
	)
	add(
		"accrued.service_charge_accrued",
		result["accrued_references"]["service_charge_accrued"],
		engine["accrued_references"]["service_charge_accrued"],
	)
	return {
		"available": True,
		"error": None,
		"checks": checks,
		"all_match": all(check["match"] for check in checks),
	}


# ---------------------------------------------------------------------------
# Report formatting
# ---------------------------------------------------------------------------
def _fmt(value):
	return format_plain_idr(value)


def format_report(result):
	inflows = result["inflows"]
	outflows = result["outflows"]
	recon = result["reconciliation"]
	settings = result["settings"]
	lines = []
	add = lines.append
	add("# DailyInn Executive Cashflow — Read-Only Historical Dry-Run")
	add("")
	add(f"- Script version: `{result['script_version']}`")
	add(f"- Generated: `{result['generated_at_utc']}`")
	add(f"- Company: **{result['company']}** (abbr `{result['company_abbr']}`, {result['currency']})")
	add(f"- Date range: **{result['from_date']} → {result['to_date']}** (whole calendar months)")
	add(
		"- Bucket configuration used: "
		f"{result['bucket_config_source']}"
	)
	add(
		"- Cashflow settings: "
		+ (
			"existing `Inn Cashflow Settings` records found"
			if settings["seeded_in_db"]
			else "not seeded yet — dry-run uses proposed defaults (no writes)"
		)
	)
	add(
		"- Non-cash modes: "
		+ ", ".join(f"`{mode}` ({cls})" for mode, cls in sorted(settings["non_cash_modes"].items()))
		+ f" — source: {settings['non_cash_mode_source']}"
	)
	add(
		"- Existing bucket records for company: "
		+ (
			", ".join(
				f"`{row.get('name')}` ({'active' if cint(row.get('is_active')) else 'inactive'})"
				for row in result["existing_buckets"]
			)
			or "none"
		)
	)
	add("")

	add("## 1. Read-only proof (SELECT-only guard + before/after fingerprints)")
	add("")
	proof = result["read_only_proof"]
	add(f"- Adapter: `{proof['adapter']}`")
	add(
		f"- SQL statements executed: **{proof['select_statements']} SELECT**, "
		f"{proof['non_select_statements']} non-SELECT, "
		f"{proof['rejected_statements']} rejected by guard"
	)
	add(
		"- Non-SELECT connection/session statements (`SET NAMES`, `SET AUTOCOMMIT`, "
		"framework `START TRANSACTION`/`commit`) are driver/framework setup, not "
		"script writes; every script-issued SQL statement is a SELECT."
	)
	add(
		"- Fingerprints changed: **"
		+ ("NO — unchanged (read-only confirmed)" if proof["fingerprints_unchanged"] else "YES — FAILED")
		+ "**"
	)
	add("")
	add("| Table fingerprint | Rows before | Checksum before | Rows after | Checksum after | Unchanged |")
	add("|---|---:|---:|---:|---:|:---:|")
	for key in sorted(proof["snapshot_before"]):
		before = proof["snapshot_before"][key]
		after = proof["snapshot_after"].get(key, {})
		add(
			f"| {key} | {before.get('row_count', 0)} | {before.get('checksum', 0)} | "
			f"{after.get('row_count', 0)} | {after.get('checksum', 0)} | "
			f"{'YES' if before == after else 'NO'} |"
		)
	add("")

	add("## 2. Inflow two-truths decomposition")
	add("")
	add("| KPI | Amount (IDR) |")
	add("|---|---:|")
	add(f"| Gross revenue | {_fmt(inflows['gross_revenue'])} |")
	add(f"| Commission | {_fmt(inflows['commission'])} |")
	add(f"| Total folio credits (collected) | {_fmt(inflows['total_folio_credits'])} |")
	add(f"| — City Ledger billed (non-cash) | {_fmt(inflows['city_ledger_billed'])} |")
	add(f"| — Voucher (non-cash) | {_fmt(inflows['voucher_non_cash'])} |")
	add(f"| — Other non-cash | {_fmt(inflows['other_non_cash'])} |")
	add(f"| Refunds | {_fmt(inflows['refunds'])} |")
	add(f"| **Front desk cash collected** | **{_fmt(inflows['front_desk_cash_collected'])}** |")
	add(f"| Late OTA & manual inflows | {_fmt(inflows['late_ota_and_manual_inflows'])} |")
	add(f"| **Total cash in** | **{_fmt(inflows['total_cash_in'])}** |")
	add(f"| Memo: Revenue − cash collected | {_fmt(inflows['revenue_minus_cash'])} |")
	add(f"| Memo: Open folio unpaid (at {result['to_date']}) | {_fmt(inflows['open_folio_unpaid'])} |")
	add("")
	cash_tie_residual = (
		inflows["total_folio_credits"]
		- inflows["non_cash_credits"]
		- inflows["refunds"]
		- inflows["front_desk_cash_collected"]
	)
	add(
		f"- Tie-out check: Folio credits − non-cash − refunds − front-desk cash = "
		f"**{_fmt(cash_tie_residual)}** "
		f"({'PASS' if abs(cash_tie_residual) <= 0.01 else 'FAIL'})"
	)
	add("")
	add("Cash modes:")
	for mode, amount in sorted(inflows["cash_by_mode"].items()):
		add(f"- {mode}: {_fmt(amount)}")
	add("")
	add("Non-cash modes:")
	for mode, amount in sorted(inflows["non_cash_by_mode"].items()):
		add(f"- {mode}: {_fmt(amount)}")
	if not inflows["non_cash_by_mode"]:
		add("- (none)")
	add("")
	if inflows["unmapped_transaction_types"]:
		add(
			"- Unmapped transaction types (counted as Other): "
			+ ", ".join(f"`{t}`" for t in inflows["unmapped_transaction_types"])
		)
	else:
		add("- Unmapped transaction types: none")
	add("")
	add("### By channel")
	add("")
	add(
		"| Channel | Gross revenue | Folio credits | City Ledger billed | Voucher | Other non-cash | "
		"Front desk cash | Open folio unpaid |"
	)
	add("|---|---:|---:|---:|---:|---:|---:|---:|")
	for row in inflows["by_channel"]:
		add(
			f"| {row['channel']} | {_fmt(row['gross_revenue'])} | {_fmt(row['total_folio_credits'])} | "
			f"{_fmt(row['city_ledger_billed'])} | {_fmt(row['voucher_non_cash'])} | "
			f"{_fmt(row['other_non_cash'])} | {_fmt(row['front_desk_cash_collected'])} | "
			f"{_fmt(row['open_folio_unpaid'])} |"
		)
	if not inflows["by_channel"]:
		add("| (no folio activity) | | | | | | | |")
	add("")
	add("### Manual inflow lines")
	add("")
	if inflows["manual_inflow_lines"]:
		add("| Period | Label | Amount | Notes |")
		add("|---|---|---:|---|")
		for line in inflows["manual_inflow_lines"]:
			add(
				f"| {line.get('period_start')} → {line.get('period_end')} | "
				f"{line.get('category_label')} | {_fmt(line.get('amount'))} | {line.get('notes')} |"
			)
	else:
		add("- None recorded in the range (period entries/manual lines may not exist yet).")
	add("")

	add("## 3. Outflow bucket configuration & unmapped GL guard")
	add("")
	add("| # | Bucket | Source | GL amount | Manual amount | Total | % of available | GL accounts |")
	add("|---:|---|---|---:|---:|---:|---:|---:|")
	for bucket in outflows["buckets"]:
		add(
			f"| {bucket['display_order']} | {bucket['bucket_name']} | {bucket['source_type']} | "
			f"{_fmt(bucket['gl_amount'])} | {_fmt(bucket['manual_amount'])} | "
			f"**{_fmt(bucket['total_amount'])}** | {bucket['pct_of_available']:.2f}% | "
			f"{len(bucket['gl_accounts'])} |"
		)
	add(
		f"| | **TOTAL OUTFLOWS** | | | | **{_fmt(outflows['total_outflows'])}** | "
		f"{outflows['total_outflows_pct']:.2f}% | |"
	)
	add("")
	if outflows["fallback_operational_accounts"]:
		add(
			"Accounts classified into **Operational & F&B Cost** by the fallback rule "
			"(outside 51xx–52xx and 71xx; review these mappings):"
		)
		add("")
		add("| Account number | Account name |")
		add("|---|---|")
		for row in outflows["fallback_operational_accounts"]:
			add(
				f"| {row.get('account_number') or '—'} | {row.get('account_name')} |"
			)
		add("")
	if outflows["excluded_movements"]:
		add("Excluded GL accounts with movement in range (NOT in any bucket):")
		add("")
		add("| Account | Account number | Amount |")
		add("|---|---|---:|")
		for row in outflows["excluded_movements"]:
			add(
				f"| {row['account_name']} | {row.get('account_number') or '—'} | "
				f"{_fmt(row['amount'])} |"
			)
		add(
			f"- Total excluded movement: **{_fmt(outflows['excluded_movements_total'])}**"
		)
		add(
			f"- All Expense GL movement in range: **{_fmt(outflows['all_gl_expense_movement_total'])}** "
			f"(bucket totals + excluded = "
			f"{_fmt(outflows['total_outflows'] + outflows['excluded_movements_total'])}; "
			"differences are non-mapped non-Expense accounts or round-off)"
		)
		add("")
	add("### Unmapped GL expense guard")
	add("")
	if outflows["unmapped_gl_expenses"]:
		add("| Account | Amount |")
		add("|---|---:|")
		for row in outflows["unmapped_gl_expenses"]:
			add(f"| {row['account_name']} | {_fmt(row['amount'])} |")
		add(
			f"- Unmapped GL expenses: **{len(outflows['unmapped_gl_expenses'])} account(s)**, "
			f"total **{_fmt(outflows['unmapped_gl_total'])}**"
		)
		add("- **ACTION REQUIRED:** map these accounts or explain them before launch.")
	else:
		add(
			"- Unmapped GL expenses: **0 accounts**, total **Rp 0.00** — every Expense leaf "
			"with movement in the range is mapped to a bucket or explicitly excluded."
		)
	add("")
	if result.get("include_account_detail", True):
		add("### GL account detail per bucket")
		for bucket in outflows["buckets"]:
			if not bucket["gl_accounts"]:
				continue
			add("")
			add(
				f"#### {bucket['bucket_name']} — GL {_fmt(bucket['gl_amount'])} "
				f"({len(bucket['gl_accounts'])} accounts with movement)"
			)
			add("")
			add("| Account | Amount |")
			add("|---|---:|")
			for row in bucket["gl_accounts"]:
				add(f"| {row['account_name']} | {_fmt(row['amount'])} |")
		add("")
	if outflows["bucket_warnings"]:
		add("Bucket simulation warnings:")
		for warning in outflows["bucket_warnings"]:
			add(f"- {warning}")
		add("")
	manual_outflow_lines = [
		line
		for bucket in outflows["buckets"]
		for line in bucket["manual_lines"]
	]
	if manual_outflow_lines:
		add("### Manual outflow lines")
		add("| Period | Bucket | Label | Amount | Notes |")
		add("|---|---|---|---:|---|")
		for bucket in outflows["buckets"]:
			for line in bucket["manual_lines"]:
				add(
					f"| {line.get('period_start')} → {line.get('period_end')} | "
					f"{bucket['bucket_name']} | {line.get('category_label')} | "
					f"{_fmt(line.get('amount'))} | {line.get('notes')} |"
				)
		add("")

	add("## 4. Period entries & bank-anchor reconciliation")
	add("")
	if result["period_entries"]:
		add("| Period entry | Month | Status | Start | End | Opening | Actual closing | Accrued PB1 | Accrued SC |")
		add("|---|---|---|---|---|---:|---:|---:|---:|")
		for entry in result["period_entries"]:
			add(
				f"| {entry.get('name')} | {entry.get('month')} | {entry.get('status')} | "
				f"{date_str(entry.get('period_start'))} | {date_str(entry.get('period_end'))} | "
				f"{_fmt(entry.get('opening_bank_cash'))} | "
				f"{_fmt(entry.get('actual_closing_bank_cash'))} | "
				f"{_fmt(entry.get('accrued_pb1_reference'))} | "
				f"{_fmt(entry.get('accrued_service_charge_reference'))} |"
			)
	else:
		add("- No `Inn Cashflow Period Entry` rows for this company/range (or table not installed).")
	add("")
	add("| Reconciliation item | Amount (IDR) |")
	add("|---|---:|")
	add(f"| Opening bank & cash | {_fmt(recon['opening_balance'])} |")
	add(f"| Total cash in | {_fmt(inflows['total_cash_in'])} |")
	add(f"| Total cash available | {_fmt(recon['total_cash_available'])} |")
	add(f"| Total outflows | {_fmt(recon['total_outflows'])} |")
	add(f"| Expected SISA SALDO | {_fmt(recon['expected_sisa_saldo'])} |")
	add(f"| Actual closing bank & cash | {_fmt(recon['actual_closing_balance'])} |")
	add(f"| Selisih / unrecorded | {_fmt(recon['selisih_unrecorded'])} |")
	add(f"| Tolerance | {_fmt(recon['reconciliation_tolerance'])} |")
	add(f"| Status | **{recon['reconciliation_status']}** |")
	add("")
	if recon["is_provisional"]:
		add("Provisional reasons:")
		for reason in recon["provisional_reasons"]:
			add(f"- {reason}")
		add("")
	else:
		add(f"- Reconciliation status: **{recon['reconciliation_status']}**")
		add(
			f"- Selisih vs actual closing: **{_fmt(recon['selisih_unrecorded'])}** "
			f"(tolerance {_fmt(recon['reconciliation_tolerance'])})"
		)
		add("")
	refs = settings["references"]
	add("Accrued PB1 / Service Charge reference hints (credit − debit GL, excluding closing/opening):")
	for fieldname, label, key in (
		("pb1_reference_account", "PB1 reference", "pb1_accrued"),
		("service_charge_reference_account", "Service Charge reference", "service_charge_accrued"),
	):
		ref = refs.get(fieldname)
		if ref:
			add(
				f"- {label}: `{ref['name']}` (number `{ref.get('account_number') or '—'}`, "
				f"source: {ref['source']}) → accrued **{_fmt(result['accrued_references'][key])}**"
			)
		else:
			add(f"- {label}: not configured/found")
	add("")
	if settings["warnings"]:
		add("Settings warnings:")
		for warning in settings["warnings"]:
			add(f"- {warning}")
		add("")
	add("## 5. Engine comparison")
	if "engine_comparison" in result:
		comparison = result["engine_comparison"]
		if not comparison["available"]:
			add(f"- Not available: {comparison['error']}")
		else:
			add(
				f"- Comparison result: **{'PASS' if comparison['all_match'] else 'DIFFERENCES FOUND'}**"
			)
			add("")
			add("| Check | Dry-run | Engine | Match |")
			add("|---|---:|---:|:---:|")
			for check in comparison["checks"]:
				dry_value = check["dry_run"]
				engine_value = check["engine"]
				if isinstance(dry_value, (int, float)):
					dry_value = _fmt(dry_value)
				if isinstance(engine_value, (int, float)):
					engine_value = _fmt(engine_value)
				add(
					f"| {check['check']} | {dry_value} | {engine_value} | "
					f"{'YES' if check['match'] else 'NO'} |"
				)
	else:
		add(
			"- Standalone mode: engine comparison is skipped (run via `bench execute` "
			"with `engine_compare=true` on a bench that has this branch to compare)."
		)
	add("")
	add("## 6. Sign-off summary (paste into tasks/dailyinn-cashflow-dryrun-evidence.md)")
	add("")
	add(f"- Read-only proof: **{'PASS' if proof['fingerprints_unchanged'] else 'FAIL'}**")
	add(f"- Unmapped GL expenses: **{len(outflows['unmapped_gl_expenses'])}** (total {_fmt(outflows['unmapped_gl_total'])})")
	add(f"- Outflows total: **{_fmt(outflows['total_outflows'])}** across {len(outflows['buckets'])} bucket(s)")
	add(f"- Total cash in: **{_fmt(inflows['total_cash_in'])}**")
	add(f"- Reconciliation: **{recon['reconciliation_status']}**")
	add("- Financial-statement / bank-statement comparison: **PENDING human comparison** (fill in evidence doc)")
	return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------
def run(company=None, from_date=None, to_date=None, engine_compare=True, include_account_detail=True):
	"""Bench execute entry point (uses frappe.db; still SELECT-only)."""
	if not company or not from_date or not to_date:
		raise ValueError("company, from_date and to_date are required")
	start_date, end_date = validate_month_aligned_range(from_date, to_date)
	adapter = FrappeAdapter()
	result = compute_dry_run(
		adapter, company, start_date, end_date, include_account_detail=include_account_detail
	)
	if engine_compare:
		result["engine_comparison"] = compare_with_engine(
			result, company, start_date, end_date
		)
	return format_report(result)


def _load_site_config(path, cli_overrides):
	config = {}
	if path:
		config_path = Path(path).expanduser().resolve()
		if not config_path.exists():
			raise RuntimeError(f"site config not found: {config_path}")
		common_path = config_path.parent.parent / "common_site_config.json"
		if common_path.exists():
			config.update(json.loads(common_path.read_text()))
		config.update(json.loads(config_path.read_text()))
	db_host = cli_overrides.get("db_host") or os.environ.get("CASHFLOW_DB_HOST") or config.get("db_host") or "localhost"
	db_port = cli_overrides.get("db_port") or os.environ.get("CASHFLOW_DB_PORT") or config.get("db_port") or 3306
	db_name_from_sources = (
		cli_overrides.get("db_name")
		or os.environ.get("CASHFLOW_DB_NAME")
		or config.get("db_name")
	)
	# Frappe connects as the site DB user (db_name) unless db_user is set explicitly.
	db_user = (
		cli_overrides.get("db_user")
		or os.environ.get("CASHFLOW_DB_USER")
		or config.get("db_user")
		or db_name_from_sources
		or "root"
	)
	db_password = (
		cli_overrides.get("db_password")
		if cli_overrides.get("db_password") is not None
		else os.environ.get("CASHFLOW_DB_PASSWORD")
	)
	if db_password is None:
		db_password = config.get("db_password") or ""
	db_name = db_name_from_sources
	if not db_name:
		raise RuntimeError(
			"Database name is required. Pass --site-config or set CASHFLOW_DB_NAME."
		)
	return {
		"db_host": db_host,
		"db_port": int(db_port),
		"db_user": db_user,
		"db_password": db_password,
		"db_name": db_name,
	}


def main(argv=None):
	parser = argparse.ArgumentParser(
		description="Strictly read-only DailyInn Executive Cashflow historical dry-run validation"
	)
	parser.add_argument("--site-config", help="Path to Frappe site_config.json (on the bench host)")
	parser.add_argument("--company", required=True, help="Company name, e.g. 'Daily Inn Jakarta'")
	parser.add_argument("--from", dest="from_date", required=True, help="Start date YYYY-MM-DD (month start)")
	parser.add_argument("--to", dest="to_date", required=True, help="End date YYYY-MM-DD (month end)")
	parser.add_argument("--db-host")
	parser.add_argument("--db-port", type=int)
	parser.add_argument("--db-user")
	parser.add_argument("--db-name")
	parser.add_argument("--no-account-detail", action="store_true", help="Omit per-account GL detail tables")
	parser.add_argument("--json", dest="json_path", help="Also write the structured result JSON to this path")
	args = parser.parse_args(argv)

	try:
		start_date, end_date = validate_month_aligned_range(args.from_date, args.to_date)
		db_config = _load_site_config(
			args.site_config,
			{
				"db_host": args.db_host,
				"db_port": args.db_port,
				"db_user": args.db_user,
				"db_name": args.db_name,
				"db_password": None,
			},
		)
		adapter = PyMySQLAdapter(
			host=db_config["db_host"],
			port=db_config["db_port"],
			user=db_config["db_user"],
			password=db_config["db_password"],
			database=db_config["db_name"],
		)
	except Exception as exc:
		print(f"ERROR: {exc}", file=sys.stderr)
		return 2
	try:
		result = compute_dry_run(
			adapter,
			args.company,
			start_date,
			end_date,
			include_account_detail=not args.no_account_detail,
		)
	finally:
		adapter.close()
	print(format_report(result))
	if args.json_path:
		serializable = dict(result)
		serializable.pop("outflows", None)
		outflows_copy = dict(result["outflows"])
		outflows_copy.pop("all_gl_in_range", None)
		outflows_copy.pop("managed_leaves", None)
		outflows_copy["buckets"] = [
			{**bucket, "gl_accounts": bucket["gl_accounts"]}
			for bucket in result["outflows"]["buckets"]
		]
		serializable["outflows"] = outflows_copy
		Path(args.json_path).write_text(json.dumps(serializable, default=str, indent=2))
		print(f"\nJSON result written to {args.json_path}")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
