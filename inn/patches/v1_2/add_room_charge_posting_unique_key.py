# -*- coding: utf-8 -*-
# Copyright (c) 2026, Core Initiative and contributors
# For license information, please see license.txt

"""Add a database-level unique guarantee for active Room Charge snapshots.

Two different ``Inn Room Charge Posting`` documents can hold a pending row for
the same ``(reservation, room, audit date, charge type)`` key. The application
idempotency check stops sequential duplicates, but two concurrent postings can
both pass it before either snapshot commits. This patch adds a generated
``active_key`` column to ``tabInn Room Charge Posted`` and a UNIQUE index on it:

* the key is ``reservation_id|room_id|audit_date|charge_type`` while the row
  is active (``is_active = 1`` and all key fields are populated);
* it is NULL otherwise, so multiple voided/orphaned snapshots do not collide,
  and historical rows with empty snapshot fields are unaffected.

The migration is deliberately split into four idempotent steps:

1. A read-only preflight finds active duplicate keys *before any DDL* and
   aborts with a clear, actionable error listing every conflicting snapshot
   and folio transaction. Nothing is changed. Finance must void the extra folio
   charge(s), which makes those snapshots inactive under the existing active
   rule, then ``bench migrate`` can be run again.
2. Add the missing columns and the generated ``active_key`` column (full table
   copy via ``ALGORITHM=COPY``; acceptable for ~40k rows / 19 MB tables).
3. Backfill ``audit_date`` from the parent posting (falling back to the linked
   folio transaction's audit date) and ``charge_type`` from the linked folio
   transaction's ``transaction_type``, using ``Room Charge`` only when there is
   no linked transaction. Blank legacy rows (no link) are active; linked rows
   are active only while their folio transaction is live (not voided and its
   folio is not cancelled).
4. Add the UNIQUE index on ``active_key``.

Every step checks the current schema before acting, so a re-run after a failed
or interrupted migration completes cleanly without reactivating rows already
marked inactive.

Read-only duplicate query for production (pre-migration schema, safe to run
from a read-only client; matches the patch preflight):

    SELECT COALESCE(rcp.audit_date, ft.audit_date) AS audit_date,
           p.reservation_id AS reservation_id,
           p.room_id AS room_id,
           CASE WHEN ft.name IS NOT NULL THEN ft.transaction_type
                ELSE 'Room Charge' END AS charge_type,
           COUNT(*) AS active_snapshot_count,
           GROUP_CONCAT(p.name ORDER BY p.creation, p.name SEPARATOR ', ') AS snapshot_names,
           GROUP_CONCAT(DISTINCT p.parent SEPARATOR ', ') AS posting_names
      FROM `tabInn Room Charge Posted` p
      LEFT JOIN `tabInn Room Charge Posting` rcp
             ON rcp.name = p.parent
            AND p.parenttype = 'Inn Room Charge Posting'
      LEFT JOIN `tabInn Folio Transaction` ft ON ft.name = p.folio_transaction_id
      LEFT JOIN `tabInn Folio` f ON f.name = ft.parent
     WHERE p.parenttype = 'Inn Room Charge Posting'
       AND p.reservation_id IS NOT NULL AND TRIM(p.reservation_id) <> ''
       AND p.room_id IS NOT NULL AND TRIM(p.room_id) <> ''
       AND COALESCE(rcp.audit_date, ft.audit_date) IS NOT NULL
       AND (CASE WHEN ft.name IS NOT NULL THEN ft.transaction_type
                 ELSE 'Room Charge' END) IS NOT NULL
       AND TRIM(CASE WHEN ft.name IS NOT NULL THEN ft.transaction_type
                     ELSE 'Room Charge' END) <> ''
       AND (
             TRIM(COALESCE(p.folio_transaction_id, '')) = ''
             OR (
                  ft.name IS NOT NULL
                  AND COALESCE(ft.is_void, 0) = 0
                  AND COALESCE(f.status, 'Open') <> 'Cancel'
             )
       )
     GROUP BY COALESCE(rcp.audit_date, ft.audit_date), p.reservation_id, p.room_id,
              CASE WHEN ft.name IS NOT NULL THEN ft.transaction_type
                   ELSE 'Room Charge' END
    HAVING COUNT(*) > 1
     ORDER BY audit_date, reservation_id, room_id, charge_type;
"""

from __future__ import unicode_literals

import frappe

TABLE = "tabInn Room Charge Posted"
POSTING_TABLE = "tabInn Room Charge Posting"
FOLIO_TRANSACTION_TABLE = "tabInn Folio Transaction"
FOLIO_TABLE = "tabInn Folio"

ACTIVE_KEY_COLUMN = "active_key"
ACTIVE_KEY_INDEX = "uniq_active_room_charge_key"

ACTIVE_KEY_EXPRESSION = """case when `is_active` = 1
    and `reservation_id` is not null and trim(`reservation_id`) <> ''
    and `room_id` is not null and trim(`room_id`) <> ''
    and `audit_date` is not null
    and `charge_type` is not null and trim(`charge_type`) <> ''
  then concat_ws('|', `reservation_id`, `room_id`, `audit_date`, `charge_type`)
  else null end"""

# Kept for operators/tests: the documented, read-only preflight query against
# the pre-migration schema. Runtime preflight uses the same expressions built
# from the constants below so it also works on a partially migrated table.
PRE_MIGRATION_ACTIVE_DUPLICATE_QUERY = """SELECT COALESCE(rcp.audit_date, ft.audit_date) AS audit_date,
       p.reservation_id AS reservation_id,
       p.room_id AS room_id,
       CASE WHEN ft.name IS NOT NULL THEN ft.transaction_type
            ELSE 'Room Charge' END AS charge_type,
       COUNT(*) AS active_snapshot_count,
       GROUP_CONCAT(p.name ORDER BY COALESCE(p.creation, '1900-01-01'), p.name SEPARATOR ', ') AS snapshot_names,
       GROUP_CONCAT(DISTINCT p.parent SEPARATOR ', ') AS posting_names,
       GROUP_CONCAT(
           COALESCE(NULLIF(TRIM(p.folio_transaction_id), ''), '<blank legacy>')
           ORDER BY COALESCE(p.creation, '1900-01-01'), p.name SEPARATOR ', '
       ) AS folio_transaction_ids
  FROM `tabInn Room Charge Posted` p
  LEFT JOIN `tabInn Room Charge Posting` rcp
         ON rcp.name = p.parent
        AND p.parenttype = 'Inn Room Charge Posting'
  LEFT JOIN `tabInn Folio Transaction` ft ON ft.name = p.folio_transaction_id
  LEFT JOIN `tabInn Folio` f ON f.name = ft.parent
 WHERE p.parenttype = 'Inn Room Charge Posting'
   AND p.reservation_id IS NOT NULL AND TRIM(p.reservation_id) <> ''
   AND p.room_id IS NOT NULL AND TRIM(p.room_id) <> ''
   AND COALESCE(rcp.audit_date, ft.audit_date) IS NOT NULL
   AND (CASE WHEN ft.name IS NOT NULL THEN ft.transaction_type
             ELSE 'Room Charge' END) IS NOT NULL
   AND TRIM(CASE WHEN ft.name IS NOT NULL THEN ft.transaction_type
                 ELSE 'Room Charge' END) <> ''
   AND (
         TRIM(COALESCE(p.folio_transaction_id, '')) = ''
         OR (
              ft.name IS NOT NULL
              AND COALESCE(ft.is_void, 0) = 0
              AND COALESCE(f.status, 'Open') <> 'Cancel'
         )
   )
 GROUP BY COALESCE(rcp.audit_date, ft.audit_date), p.reservation_id, p.room_id,
          CASE WHEN ft.name IS NOT NULL THEN ft.transaction_type
               ELSE 'Room Charge' END
HAVING COUNT(*) > 1
 ORDER BY audit_date, reservation_id, room_id, charge_type"""


class ActiveRoomChargeSnapshotDuplicateError(frappe.ValidationError):
	"""Raised when preflight finds active duplicate snapshot keys."""


def _table_exists():
	try:
		return bool(
			frappe.db.sql(
				"""select 1 from information_schema.tables
				   where table_schema = database()
				     and table_name = %s
				   limit 1""",
				(TABLE,),
			)
		)
	except Exception:
		return False


def _column_exists(column):
	return bool(
		frappe.db.sql(
			"""select 1 from information_schema.columns
			   where table_schema = database()
			     and table_name = %s
			     and column_name = %s
			   limit 1""",
			(TABLE, column),
		)
	)


def _index_exists(index_name):
	return bool(
		frappe.db.sql(
			"""select 1 from information_schema.statistics
			   where table_schema = database()
			     and table_name = %s
			     and index_name = %s
			   limit 1""",
			(TABLE, index_name),
		)
	)


def _preflight_audit_date_expression():
	# On a pre-migration table only the parent posting / linked transaction can
	# supply the audit date. On a partially migrated table, preserve an already
	# populated snapshot audit_date just as the backfill does.
	if _column_exists("audit_date"):
		return "coalesce(p.`audit_date`, rcp.`audit_date`, ft.`audit_date`)"
	return "coalesce(rcp.`audit_date`, ft.`audit_date`)"


def _preflight_charge_type_expression():
	return (
		"(case when ft.`name` is not null then ft.`transaction_type` "
		"else 'Room Charge' end)"
	)


def _preflight_active_where(audit_expr, charge_expr):
	return """p.`parenttype` = 'Inn Room Charge Posting'
		and p.`reservation_id` is not null and trim(p.`reservation_id`) <> ''
		and p.`room_id` is not null and trim(p.`room_id`) <> ''
		and {audit_expr} is not null
		and {charge_expr} is not null
		and trim({charge_expr}) <> ''
		and (
			trim(coalesce(p.`folio_transaction_id`, '')) = ''
			or (
				ft.`name` is not null
				and coalesce(ft.`is_void`, 0) = 0
				and coalesce(f.`status`, 'Open') <> 'Cancel'
			)
		)""".format(audit_expr=audit_expr, charge_expr=charge_expr)


def preflight_active_duplicates():
	"""Return active duplicate key groups using only read-only SELECTs.

	The active rule matches the application:
	* a blank ``folio_transaction_id`` is a legacy snapshot and stays active;
	* a linked snapshot is active only when its ``Inn Folio Transaction`` exists,
	  is not voided and its folio is not cancelled;
	* the key columns must be populated (otherwise no generated key exists).
	"""
	if not _table_exists():
		return []

	audit_expr = _preflight_audit_date_expression()
	charge_expr = _preflight_charge_type_expression()
	active_where = _preflight_active_where(audit_expr, charge_expr)
	rows = frappe.db.sql(
		"""select {audit_expr} as audit_date,
		          p.`reservation_id` as reservation_id,
		          p.`room_id` as room_id,
		          {charge_expr} as charge_type,
		          p.`name` as snapshot_name,
		          p.`parent` as posting_name,
		          p.`folio_transaction_id` as folio_transaction_id,
		          p.`creation` as snapshot_creation,
		          ft.`name` as linked_transaction_id,
		          ft.`transaction_type` as linked_transaction_type,
		          ft.`is_void` as linked_is_void,
		          f.`status` as folio_status
		     from `{table}` p
		     left join `{posting_table}` rcp
		            on rcp.`name` = p.`parent`
		           and p.`parenttype` = 'Inn Room Charge Posting'
		     left join `{trx_table}` ft
		            on ft.`name` = p.`folio_transaction_id`
		     left join `{folio_table}` f
		            on f.`name` = ft.`parent`
		    where {active_where}
		    order by audit_date, p.`reservation_id`, p.`room_id`, charge_type,
		             coalesce(p.`creation`, '1900-01-01'), p.`name`""".format(
			audit_expr=audit_expr,
			charge_expr=charge_expr,
			active_where=active_where,
			table=TABLE,
			posting_table=POSTING_TABLE,
			trx_table=FOLIO_TRANSACTION_TABLE,
			folio_table=FOLIO_TABLE,
		),
		as_dict=True,
	)

	grouped = {}
	for row in rows:
		audit_date = row.get("audit_date")
		audit_date = str(audit_date) if audit_date is not None else None
		key = (
			audit_date,
			row.get("reservation_id"),
			row.get("room_id"),
			row.get("charge_type"),
		)
		snapshot = {
			"snapshot_name": row.get("snapshot_name"),
			"posting_name": row.get("posting_name"),
			"folio_transaction_id": row.get("folio_transaction_id") or "",
			"linked_transaction_id": row.get("linked_transaction_id"),
			"linked_transaction_type": row.get("linked_transaction_type"),
			"linked_is_void": row.get("linked_is_void"),
			"folio_status": row.get("folio_status"),
			"snapshot_creation": (
				str(row.get("snapshot_creation"))
				if row.get("snapshot_creation") is not None
				else ""
			),
		}
		grouped.setdefault(key, []).append(snapshot)

	duplicates = []
	for key, snapshots in grouped.items():
		if len(snapshots) <= 1:
			continue
		audit_date, reservation_id, room_id, charge_type = key
		duplicates.append(
			{
				"active_key": "|".join(
					[reservation_id or "", room_id or "", audit_date or "", charge_type or ""]
				),
				"reservation_id": reservation_id,
				"room_id": room_id,
				"audit_date": audit_date,
				"charge_type": charge_type,
				"active_snapshot_count": len(snapshots),
				"snapshot_names": [snap["snapshot_name"] for snap in snapshots],
				"folio_transaction_ids": [
					snap["folio_transaction_id"]
					for snap in snapshots
					if snap["folio_transaction_id"]
				],
				"snapshots": snapshots,
			}
		)
	return duplicates


def format_duplicate_error(duplicates):
	lines = [
		"Aborting migration of Inn Room Charge Posted: {0} active duplicate "
		"Room Charge posting key(s) found. No schema changes were made.".format(
			len(duplicates)
		),
		"Finance must void the extra folio charge(s) so their snapshots become "
		"inactive, then run bench migrate again.",
	]
	for index, group in enumerate(duplicates, 1):
		lines.append("")
		lines.append(
			"{0}. reservation={1}, room={2}, audit_date={3}, charge_type={4} "
			"({5} active snapshots)".format(
				index,
				group.get("reservation_id"),
				group.get("room_id"),
				group.get("audit_date"),
				group.get("charge_type"),
				group.get("active_snapshot_count"),
			)
		)
		for snap in group.get("snapshots", []):
			folio_transaction_id = snap.get("folio_transaction_id") or "<blank legacy>"
			details = [
				"snapshot={0}".format(snap.get("snapshot_name")),
				"posting={0}".format(snap.get("posting_name")),
				"folio_transaction_id={0}".format(folio_transaction_id),
			]
			if snap.get("linked_transaction_id"):
				details.append(
					"transaction_type={0}".format(
						snap.get("linked_transaction_type")
						if snap.get("linked_transaction_type") is not None
						else ""
					)
				)
				details.append("is_void={0}".format(snap.get("linked_is_void")))
				details.append("folio_status={0}".format(snap.get("folio_status")))
			elif folio_transaction_id != "<blank legacy>":
				details.append("linked_transaction=missing")
			lines.append("   - " + ", ".join(details))
	return "\n".join(lines)


def assert_no_active_duplicates():
	"""Raise before any DDL if active duplicate snapshot keys exist."""
	duplicates = preflight_active_duplicates()
	if duplicates:
		raise ActiveRoomChargeSnapshotDuplicateError(
			format_duplicate_error(duplicates)
		)
	return []


def _add_missing_columns():
	"""Add all missing columns (including generated active_key) in one COPY ALTER."""
	additions = []
	added = []

	if not _column_exists("audit_date"):
		additions.append("add column `audit_date` date default null")
		added.append("audit_date")
	if not _column_exists("charge_type"):
		# Deliberately no 'Room Charge' column default: legacy rows with a
		# linked folio transaction must take that transaction's type in backfill.
		additions.append("add column `charge_type` varchar(140) default null")
		added.append("charge_type")
	if not _column_exists("is_active"):
		additions.append("add column `is_active` int(1) not null default 1")
		added.append("is_active")
	if not _column_exists(ACTIVE_KEY_COLUMN):
		additions.append(
			"add column `{0}` varchar(600) as ({1}) stored".format(
				ACTIVE_KEY_COLUMN, ACTIVE_KEY_EXPRESSION
			)
		)
		added.append(ACTIVE_KEY_COLUMN)

	if not additions:
		return added

	frappe.db.sql_ddl(
		"alter table `{0}`\n\t\t   {1}, algorithm=copy".format(
			TABLE, ",\n\t\t   ".join(additions)
		)
	)
	return added


def _backfill_snapshot_key_fields():
	# Backfill audit_date from the parent posting (or the linked transaction's
	# audit_date if the posting date is missing), and charge_type strictly from
	# the linked transaction type. Default to 'Room Charge' only when there is
	# no linked transaction (blank legacy snapshot or missing/orphan link).
	frappe.db.sql(
		"""update `{table}` p
		   left join `{posting_table}` rcp
		          on rcp.`name` = p.`parent`
		         and p.`parenttype` = 'Inn Room Charge Posting'
		   left join `{trx_table}` ft
		          on ft.`name` = p.`folio_transaction_id`
		      set p.`audit_date` = coalesce(p.`audit_date`, rcp.`audit_date`, ft.`audit_date`),
		          p.`charge_type` = (case when ft.`name` is not null
		                                  then ft.`transaction_type`
		                                  else 'Room Charge' end)""".format(
			table=TABLE,
			posting_table=POSTING_TABLE,
			trx_table=FOLIO_TRANSACTION_TABLE,
		)
	)

	# Recompute is_active from the backfilled fields. Preserve rows already
	# marked inactive (is_active = 0) so a re-run never reactivates a snapshot
	# that a previous run or an operator deactivated.
	frappe.db.sql(
		"""update `{table}` p
		   left join `{trx_table}` ft
		          on ft.`name` = p.`folio_transaction_id`
		   left join `{folio_table}` f
		          on f.`name` = ft.`parent`
		      set p.`is_active` = (case
		            when p.`is_active` = 0 then 0
		            when p.`parenttype` = 'Inn Room Charge Posting'
		             and p.`reservation_id` is not null
		             and trim(p.`reservation_id`) <> ''
		             and p.`room_id` is not null
		             and trim(p.`room_id`) <> ''
		             and p.`audit_date` is not null
		             and p.`charge_type` is not null
		             and trim(p.`charge_type`) <> ''
		             and (
		                   trim(coalesce(p.`folio_transaction_id`, '')) = ''
		                   or (
		                        ft.`name` is not null
		                        and coalesce(ft.`is_void`, 0) = 0
		                        and coalesce(f.`status`, 'Open') <> 'Cancel'
		                   )
		             )
		            then 1
		            else 0
		          end)""".format(
			table=TABLE,
			trx_table=FOLIO_TRANSACTION_TABLE,
			folio_table=FOLIO_TABLE,
		)
	)


def _add_unique_active_key_index():
	if _index_exists(ACTIVE_KEY_INDEX):
		return False
	frappe.db.sql_ddl(
		"""alter table `{0}`
		   add unique key `{1}` (`{2}`), algorithm=copy""".format(
			TABLE, ACTIVE_KEY_INDEX, ACTIVE_KEY_COLUMN
		)
	)
	return True


def execute():
	"""Validate preflight, then add/backfill the active key and UNIQUE index."""
	if not _table_exists():
		return {"skipped": True, "reason": "table does not exist"}

	# Step 1: read-only preflight before any DDL; abort with nothing changed.
	assert_no_active_duplicates()

	required_columns = (
		"audit_date",
		"charge_type",
		"is_active",
		ACTIVE_KEY_COLUMN,
	)
	if _index_exists(ACTIVE_KEY_INDEX) and all(
		_column_exists(column) for column in required_columns
	):
		return {"skipped": True, "reason": "unique index already exists"}

	# Step 2: add missing columns (full COPY table copy for ~40k rows).
	added_columns = _add_missing_columns()

	# Step 3: backfill key fields and active state from posting / folio data.
	_backfill_snapshot_key_fields()

	# Step 4: add the UNIQUE index on the generated active key.
	added_index = _add_unique_active_key_index()
	frappe.db.commit()
	return {
		"skipped": False,
		"preflight_duplicate_groups": 0,
		"columns_added": added_columns,
		"active_key_added": ACTIVE_KEY_COLUMN in added_columns,
		"unique_index_added": added_index,
		"unique_index": ACTIVE_KEY_INDEX,
	}


if __name__ == "__main__":
	print(PRE_MIGRATION_ACTIVE_DUPLICATE_QUERY)
