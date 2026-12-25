# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Per-site default configuration for the DailyInn Executive Cashflow dashboard.

Run manually from an explicit dev/bench shell (never automatically during
``bench migrate``)::

	# preview first (read-only)
	bench --site <site> execute \
		inn.inn_hotels.cashflow.setup.preview_default_buckets --kwargs '{"company": "<Company>"}'

	# create missing settings + 5 default buckets (idempotent)
	bench --site <site> execute \
		inn.inn_hotels.cashflow.setup.seed_default_buckets --kwargs '{"company": "<Company>"}'

	# re-running is safe: existing buckets/fields/rows are skipped, never overwritten
	bench --site <site> execute \
		inn.inn_hotels.cashflow.setup.seed_default_buckets --kwargs '{"company": "<Company>"}'

Production safety guard
-----------------------
Both ``preview_default_buckets`` and ``seed_default_buckets`` fail closed
before any reads/writes unless all of these are true:

* ``frappe.local.site`` is NOT one of the production sites
  ``ihram.dailyinn.id`` / ``ihram-bdg.dailyinn.id`` (always refused, even
  when a test runner sets ``frappe.flags.in_test``);
* ``developer_mode`` is enabled in ``site_config.json``; and
* ``allow_cashflow_seeder=1`` is explicitly set in ``site_config.json`` for
  the dev/bench site (``bench --site <dev-site> set-config
  allow_cashflow_seeder 1``).

The test runner (``frappe.flags.in_test``) bypasses only the developer-mode
and opt-in checks; the production-site blocklist is never bypassed.

The seeder inspects the site's actual Chart of Accounts (``- HDI`` on Jakarta,
``- HDB`` on Bandung) and maps existing leaf Expense accounts into the default
5-bucket hotel model:

1. ``Salary & Payroll`` (GL) — department payroll, THR, BPJS and employee benefit
   accounts under ``6xxx``.
2. ``Utilities & Building`` (GL) — ``72xx`` Building/Office utilities &
   maintenance plus ``6830`` Engineering Energy Cost (Bandung uses ``6830`` too).
3. ``Operational & F&B Cost`` (GL) — ``51xx–52xx`` Food/Beverage/Guest Supplies,
   ``71xx`` Operational Supplies and all other cash operating expenses, with
   ``7605`` Depreciation and ``6920.001`` Voucher Payment explicitly excluded.
4. ``Cicilan / Loan`` (Manual) — monthly bank/financing installments.
5. ``PB1 & Service Charge Remittance`` (Manual) — monthly cash remittance, with
   accrued reference hints from ``2141.000`` / ``2110.004``.

Only *existing* leaf accounts are written into bucket mappings. New Expense GL
accounts created later intentionally remain unmapped so the dashboard's
Unmapped GL guard surfaces them for manual classification.

This module is not whitelisted; it must be invoked by an operator from bench
console/execute. It never deletes records and never runs from a migration patch.
"""

import re

import frappe
from frappe.utils import flt

DEFAULT_RECONCILIATION_TOLERANCE = 100_000
DEFAULT_HOTEL_SUBTITLE = "Executive Cashflow"
CASHFLOW_SEEDER_ALLOW_FLAG = "allow_cashflow_seeder"
BLOCKED_PRODUCTION_SITES = frozenset({"ihram.dailyinn.id", "ihram-bdg.dailyinn.id"})

DEFAULT_NON_CASH_MODES = (
	{"mode_of_payment": "City Ledger", "classification": "City Ledger"},
	{"mode_of_payment": "Voucher", "classification": "Voucher"},
)

# Exact default bucket definitions per the DailyInn Executive Cashflow concept.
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

REFERENCE_ACCOUNT_RULES = {
	"pb1_reference_account": {
		"label": "PB1 Reference Account",
		"exact_number": "2141.000",
		"number_prefix": "2141",
		"keywords": ("pb1", "pb 1", "reconstructiontax", "pajakrestoran", "pajakdaerah"),
	},
	"service_charge_reference_account": {
		"label": "Service Charge Reference Account",
		"exact_number": "2110.004",
		"number_prefix": "2110",
		"keywords": ("servicecharge",),
	},
}

# Department payroll groups ending in 10: 6010 FO, 6110 HK, 6210 RESTO,
# 6310 KITCHEN, 6410 S&M, 6510 ACC, 6610 HRD, 6710 SECURITY, 6810 ENG, 6910 CORP.
SALARY_GROUP_NUMBERS = frozenset(
	{"6010", "6110", "6210", "6310", "6410", "6510", "6610", "6710", "6810", "6910"}
)
# 6100-6109 department salary leaves and 6200-6208 Employee Benefit leaves.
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


def _normalize_account_identity(account):
	"""Return ``(normalized_number, digit_string, first_four)`` for an Account-like row."""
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
		str(account.get(key) or "")
		for key in ("account_name", "name")
	).lower()


def _compact_name(value):
	return re.sub(r"\s+", "", value or "").lower()


def _is_excluded_account(account, digits, name_lower):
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


def classify_expense_account(account):
	"""Classify an Expense leaf account row into a default bucket category.

	Returns one of ``"salary"``, ``"utilities"``, ``"operational"`` or
	``"excluded"``. Every Expense leaf not excluded is mapped into one of the
	three GL buckets ("other cash operating expenses" fallback), so the
	seeded configuration leaves zero unmapped accounts on the standard COA.
	"""
	_number, digits, first_four = _normalize_account_identity(account)
	name_lower = _account_name_lower(account)
	if _is_excluded_account(account, digits, name_lower):
		return "excluded"
	if _is_salary_account(first_four, name_lower):
		return "salary"
	if _is_utilities_account(first_four, name_lower):
		return "utilities"
	return "operational"


def _account_row(account):
	return {
		"account": account.get("name"),
		"account_name": account.get("account_name") or account.get("name"),
		"company": account.get("company"),
		"account_number": account.get("account_number") or "",
	}


def _account_sort_key(row):
	number, _digits, _first_four = _normalize_account_identity(row)
	return (number or "~", (row.get("account_name") or row.get("name") or "").lower())


def plan_default_buckets(company, accounts):
	"""Pure planning helper: group *accounts* into the 5 default bucket specs.

	*accounts* is a list of Account-like dicts (need ``name`` + ``account_name``;
	``account_number``/``company`` are optional). No DB writes occur.
	"""
	categories = {"salary": [], "utilities": [], "operational": [], "excluded": []}
	for account in accounts:
		category = classify_expense_account(account)
		row = _account_row(account)
		if not row["account"]:
			continue
		if not row["company"]:
			row["company"] = company
		categories[category].append(row)
	for rows in categories.values():
		rows.sort(key=_account_sort_key)

	category_by_bucket = {
		"Salary & Payroll": "salary",
		"Utilities & Building": "utilities",
		"Operational & F&B Cost": "operational",
	}
	plans = []
	for spec in DEFAULT_BUCKETS:
		plan = dict(spec)
		plan["company"] = company
		plan["accounts"] = []
		plan["excluded_accounts"] = []
		plan["warnings"] = []
		category = category_by_bucket.get(spec["bucket_name"])
		if category:
			plan["accounts"] = [dict(r) for r in categories[category]]
			if category == "operational":
				plan["excluded_accounts"] = [dict(r) for r in categories["excluded"]]
			if not plan["accounts"]:
				plan["source_type"] = "Manual"
				plan["warnings"].append(
					f"No existing GL Expense accounts matched {spec['bucket_name']}; "
					"created as Manual so the bucket is still available."
				)
		plans.append(plan)
	return plans


def _find_reference_account(accounts, rule):
	exact_number = rule["exact_number"]
	prefix = rule["number_prefix"]
	keywords = rule["keywords"]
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


def find_reference_accounts(company):
	"""Best-effort lookup of the PB1 and Service Charge accrued reference accounts."""
	if not company:
		return {}
	accounts = frappe.get_all(
		"Account",
		filters={"company": company},
		fields=[
			"name",
			"account_name",
			"account_number",
			"is_group",
			"disabled",
			"root_type",
		],
	)
	return {
		fieldname: _find_reference_account(accounts, rule)
		for fieldname, rule in REFERENCE_ACCOUNT_RULES.items()
	}


def _existing_bucket(bucket_name):
	return frappe.db.get_value(
		"Inn Cashflow Bucket",
		{"bucket_name": bucket_name},
		["name", "bucket_name", "company", "source_type", "display_order", "color_hex", "is_active"],
		as_dict=True,
	)


def _ensure_mode_of_payment(mode, report):
	if frappe.db.exists("Mode of Payment", mode):
		return
	doc = frappe.get_doc(
		{
			"doctype": "Mode of Payment",
			"mode_of_payment": mode,
			"enabled": 1,
			"type": "General",
		}
	)
	doc.insert(ignore_permissions=True)
	report["created_modes"].append(mode)


def _config_flag_enabled(value):
	if isinstance(value, bool):
		return value
	if isinstance(value, (int, float)):
		return value == 1
	return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _normalized_site_name(site=None):
	raw = site if site is not None else getattr(frappe.local, "site", "")
	return str(raw or "").strip().lower().split(":", 1)[0].rstrip(".")


def _assert_seeder_allowed(site=None, conf=None, in_test=None):
	"""Fail closed unless this is an explicit, non-production dev/bench site."""
	site_name = _normalized_site_name(site)
	if site_name in BLOCKED_PRODUCTION_SITES:
		frappe.throw(
			f"Cashflow seeder is disabled on production site {site_name!r}; "
			"this operation is only allowed on an explicit dev/bench site."
		)
	if in_test is None:
		in_test = bool(getattr(frappe.flags, "in_test", False))
	if in_test:
		return
	config = frappe.conf if conf is None else conf
	if not _config_flag_enabled(config.get("developer_mode")):
		frappe.throw(
			"Cashflow seeder refused: developer_mode is off. Run it only on an "
			"explicit dev/bench site with developer_mode=1."
		)
	if not _config_flag_enabled(config.get(CASHFLOW_SEEDER_ALLOW_FLAG)):
		frappe.throw(
			"Cashflow seeder refused: site_config.json must explicitly opt in "
			f"with {CASHFLOW_SEEDER_ALLOW_FLAG}=1 (dev/bench sites only)."
		)


def _assert_single_company(company, current_company):
	current = (current_company or "").strip()
	if current and current != company:
		frappe.throw(
			f"Inn Cashflow Settings.default_company is already {current!r}; "
			f"refusing to seed {company!r} on the same site. Cashflow settings "
			"support one company per site; use a separate site for another company."
		)


def _seed_settings(company, report):
	settings = frappe.get_single("Inn Cashflow Settings")
	was_new = bool(settings.get("__islocal"))
	settings_changed = False
	fields_set = []
	warnings = []

	existing_default_company = (settings.default_company or "").strip()
	if not existing_default_company:
		settings.default_company = company
		fields_set.append("default_company")
		settings_changed = True
		existing_default_company = company
	reference_company = existing_default_company

	if not (settings.hotel_title or "").strip():
		settings.hotel_title = reference_company
		fields_set.append("hotel_title")
		settings_changed = True
	if not (settings.hotel_subtitle or "").strip():
		settings.hotel_subtitle = DEFAULT_HOTEL_SUBTITLE
		fields_set.append("hotel_subtitle")
		settings_changed = True
	if settings.reconciliation_tolerance is None:
		settings.reconciliation_tolerance = DEFAULT_RECONCILIATION_TOLERANCE
		fields_set.append("reconciliation_tolerance")
		settings_changed = True

	existing_modes = {}
	for row in settings.get("non_cash_modes") or []:
		mode = (row.mode_of_payment or "").strip()
		if mode:
			existing_modes[mode] = row
	for default_mode in DEFAULT_NON_CASH_MODES:
		mode = default_mode["mode_of_payment"]
		_ensure_mode_of_payment(mode, report)
		if mode in existing_modes:
			existing_row = existing_modes[mode]
			report["skipped_non_cash_modes"].append(mode)
			if (existing_row.classification or "") != default_mode["classification"]:
				warnings.append(
					f"Existing non-cash mode {mode} has classification "
					f"{existing_row.classification!r}; left untouched."
				)
			continue
		settings.append(
			"non_cash_modes",
			{
				"mode_of_payment": mode,
				"classification": default_mode["classification"],
			},
		)
		existing_modes[mode] = settings.get("non_cash_modes")[-1]
		report["added_non_cash_modes"].append(mode)
		settings_changed = True

	references = find_reference_accounts(reference_company)
	for fieldname, rule in REFERENCE_ACCOUNT_RULES.items():
		current = (settings.get(fieldname) or "").strip()
		if current:
			report["skipped_reference_accounts"][fieldname] = current
			continue
		account = references.get(fieldname)
		if account:
			settings.set(fieldname, account.get("name"))
			report["set_reference_accounts"][fieldname] = account.get("name")
			fields_set.append(fieldname)
			settings_changed = True
		else:
			report["missing_reference_accounts"].append(fieldname)
			warnings.append(
				f"Could not find {rule['label']} (expected {rule['exact_number']}) "
				f"for company {reference_company}; field left blank."
			)

	if settings_changed or was_new:
		settings.save(ignore_permissions=True)
	report["settings_updated"] = bool(settings_changed or was_new)
	report["settings_created"] = was_new
	report["settings_fields_set"] = sorted(fields_set)
	report["settings_warnings"] = warnings


def _seed_buckets(company, plans, report):
	for plan in plans:
		name = plan["bucket_name"]
		existing = _existing_bucket(name)
		if existing:
			report["skipped_buckets"].append(
				{
					"bucket_name": name,
					"name": existing.name,
					"company": existing.company,
					"source_type": existing.source_type,
					"reason": "already_exists",
				}
			)
			if existing.company and existing.company != company:
				report["warnings"].append(
					f"Existing bucket {name!r} belongs to company {existing.company!r}; "
					f"skipped and left untouched (cannot duplicate bucket names)."
				)
			continue

		doc = frappe.get_doc(
			{
				"doctype": "Inn Cashflow Bucket",
				"bucket_name": name,
				"company": company,
				"source_type": plan["source_type"],
				"is_active": 1,
				"display_order": plan["display_order"],
				"color_hex": plan["color_hex"],
				"description": plan["description"],
				"accounts": [
					{
						"account": row["account"],
						"account_name": row["account_name"],
						"company": row["company"] or company,
					}
					for row in plan["accounts"]
				],
				"excluded_accounts": [
					{
						"account": row["account"],
						"account_name": row["account_name"],
						"company": row["company"] or company,
					}
					for row in plan["excluded_accounts"]
				],
			}
		)
		doc.insert(ignore_permissions=True)
		report["created_buckets"].append(
			{
				"bucket_name": name,
				"name": doc.name,
				"source_type": doc.source_type,
				"accounts": len(doc.accounts),
				"excluded_accounts": len(doc.excluded_accounts),
			}
		)
		for warning in plan.get("warnings") or []:
			report["warnings"].append(warning)


def _build_report(company):
	return {
		"company": company,
		"created_buckets": [],
		"skipped_buckets": [],
		"created_modes": [],
		"added_non_cash_modes": [],
		"skipped_non_cash_modes": [],
		"set_reference_accounts": {},
		"skipped_reference_accounts": {},
		"missing_reference_accounts": [],
		"settings_updated": False,
		"settings_created": False,
		"settings_fields_set": [],
		"settings_warnings": [],
		"warnings": [],
		"account_counts": {},
		"unmapped_expense_accounts": [],
	}


def _resolve_target_company(company):
	target = (company or "").strip()
	if target:
		if not frappe.db.exists("Company", target):
			frappe.throw(f"Company {target!r} does not exist.")
		return target
	target = (
		frappe.db.get_single_value("Inn Cashflow Settings", "default_company")
		or frappe.db.get_single_value("Global Defaults", "default_company")
		or ""
	).strip()
	if not target:
		frappe.throw(
			"Pass company=<Company> or configure Global Defaults.default_company first."
		)
	return target


def preview_default_buckets(company=None):
	"""Read-only preview of what :func:`seed_default_buckets` would create."""
	_assert_seeder_allowed()
	company = _resolve_target_company(company)
	accounts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "root_type": "Expense"},
		fields=["name", "account_name", "account_number", "company"],
	)
	plans = plan_default_buckets(company, accounts)
	settings = frappe.get_single("Inn Cashflow Settings")
	_assert_single_company(company, settings.default_company)
	existing_buckets = {
		spec["bucket_name"]: bool(_existing_bucket(spec["bucket_name"]))
		for spec in DEFAULT_BUCKETS
	}
	references = find_reference_accounts(company)
	return {
		"company": company,
		"settings": {
			"default_company": settings.default_company or "",
			"hotel_title": settings.hotel_title or "",
			"hotel_subtitle": settings.hotel_subtitle or "",
			"non_cash_modes": [
				row.mode_of_payment for row in (settings.get("non_cash_modes") or [])
			],
			"pb1_reference_account": (
				(settings.pb1_reference_account or "")
				or (references.get("pb1_reference_account") or {}).get("name")
				or ""
			),
			"service_charge_reference_account": (
				(settings.service_charge_reference_account or "")
				or (references.get("service_charge_reference_account") or {}).get("name")
				or ""
			),
		},
		"existing_buckets": existing_buckets,
		"buckets": [
			{
				"bucket_name": plan["bucket_name"],
				"source_type": plan["source_type"],
				"display_order": plan["display_order"],
				"color_hex": plan["color_hex"],
				"account_count": len(plan["accounts"]),
				"excluded_count": len(plan["excluded_accounts"]),
				"accounts": [row["account"] for row in plan["accounts"]],
				"excluded_accounts": [row["account"] for row in plan["excluded_accounts"]],
				"exists": existing_buckets[plan["bucket_name"]],
				"warnings": list(plan.get("warnings") or []),
			}
			for plan in plans
		],
	}


def seed_default_buckets(company=None, commit=True):
	"""Create missing Cashflow settings + 5 default buckets for *company*.

	Idempotent safeguards:
	- Existing buckets (matched by unique ``bucket_name``) are skipped and
	  never modified — user-edited account mappings, exclusions, colors,
	  ordering and descriptions stay intact.
	- Settings fields are filled only when blank; missing non-cash mode rows
	  and reference accounts are added without overwriting existing values.
	- Only existing Expense leaf accounts are mapped. Accounts later added to
	  the COA remain unmapped and are surfaced by the dashboard's guard.

	Returns a report dict with created/skipped items and warnings. Set
	``commit=False`` when calling from tests/manual transactions.
	"""
	_assert_seeder_allowed()
	company = _resolve_target_company(company)
	_assert_single_company(
		company,
		frappe.db.get_single_value("Inn Cashflow Settings", "default_company"),
	)
	report = _build_report(company)

	accounts = frappe.get_all(
		"Account",
		filters={"company": company, "is_group": 0, "root_type": "Expense"},
		fields=["name", "account_name", "account_number", "company"],
	)
	plans = plan_default_buckets(company, accounts)
	for plan in plans:
		report["account_counts"][plan["bucket_name"]] = {
			"accounts": len(plan["accounts"]),
			"excluded_accounts": len(plan["excluded_accounts"]),
		}

	_seed_settings(company, report)
	_seed_buckets(company, plans, report)

	# Surface any existing active bucket that belongs to another/no company? Not an
	# error; report current company's seeded account coverage so operators can see
	# whether any Expense leaf was intentionally left for manual mapping.
	categorized = {
		row["account"]
		for plan in plans
		for row in (plan["accounts"] + plan["excluded_accounts"])
	}
	report["unmapped_expense_accounts"] = sorted(
		row["name"] for row in accounts if row["name"] not in categorized
	)
	report["warnings"].extend(report.pop("settings_warnings", []))

	if commit:
		frappe.db.commit()
	return report
