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

The patch is safe to run on production data that already contains active
duplicates: after backfilling ``audit_date``/``charge_type``/``is_active``, it
keeps the earliest active snapshot for each duplicate key and marks the later
duplicate snapshot rows inactive (they are retained, not deleted) before
adding the UNIQUE index. Run ``PRE_MIGRATION_ACTIVE_DUPLICATE_QUERY`` on the
production database first to see whether there are any such rows to review.

Read-only duplicate-count query for production (pre-migration schema, safe to
run from a read-only client):

    SELECT rcp.audit_date AS audit_date,
           p.reservation_id AS reservation_id,
           p.room_id AS room_id,
           COALESCE(NULLIF(TRIM(ft.transaction_type), ''), 'Room Charge') AS charge_type,
           COUNT(*) AS active_snapshot_count,
           GROUP_CONCAT(p.name ORDER BY p.creation, p.name SEPARATOR ', ') AS snapshot_names,
           GROUP_CONCAT(DISTINCT p.parent SEPARATOR ', ') AS posting_names
      FROM `tabInn Room Charge Posted` p
      INNER JOIN `tabInn Room Charge Posting` rcp ON rcp.name = p.parent
      LEFT JOIN `tabInn Folio Transaction` ft ON ft.name = p.folio_transaction_id
      LEFT JOIN `tabInn Folio` f ON f.name = ft.parent
     WHERE p.parenttype = 'Inn Room Charge Posting'
       AND p.reservation_id IS NOT NULL AND TRIM(p.reservation_id) <> ''
       AND p.room_id IS NOT NULL AND TRIM(p.room_id) <> ''
       AND rcp.audit_date IS NOT NULL
       AND (
             TRIM(COALESCE(p.folio_transaction_id, '')) = ''
             OR (
                  ft.name IS NOT NULL
                  AND COALESCE(ft.is_void, 0) = 0
                  AND COALESCE(f.status, 'Open') <> 'Cancel'
             )
       )
     GROUP BY rcp.audit_date, p.reservation_id, p.room_id,
              COALESCE(NULLIF(TRIM(ft.transaction_type), ''), 'Room Charge')
    HAVING COUNT(*) > 1
     ORDER BY audit_date, reservation_id, room_id, charge_type;
"""

from __future__ import unicode_literals

import frappe

TABLE = "tabInn Room Charge Posted"
ACTIVE_KEY_COLUMN = "active_key"
ACTIVE_KEY_INDEX = "uniq_active_room_charge_key"

ACTIVE_KEY_EXPRESSION = """case when `is_active` = 1
    and `reservation_id` is not null and trim(`reservation_id`) <> ''
    and `room_id` is not null and trim(`room_id`) <> ''
    and `audit_date` is not null
    and `charge_type` is not null and trim(`charge_type`) <> ''
  then concat_ws('|', `reservation_id`, `room_id`, `audit_date`, `charge_type`)
  else null end"""

PRE_MIGRATION_ACTIVE_DUPLICATE_QUERY = """SELECT rcp.audit_date AS audit_date,
       p.reservation_id AS reservation_id,
       p.room_id AS room_id,
       COALESCE(NULLIF(TRIM(ft.transaction_type), ''), 'Room Charge') AS charge_type,
       COUNT(*) AS active_snapshot_count,
       GROUP_CONCAT(p.name ORDER BY p.creation, p.name SEPARATOR ', ') AS snapshot_names,
       GROUP_CONCAT(DISTINCT p.parent SEPARATOR ', ') AS posting_names
  FROM `tabInn Room Charge Posted` p
  INNER JOIN `tabInn Room Charge Posting` rcp ON rcp.name = p.parent
  LEFT JOIN `tabInn Folio Transaction` ft ON ft.name = p.folio_transaction_id
  LEFT JOIN `tabInn Folio` f ON f.name = ft.parent
 WHERE p.parenttype = 'Inn Room Charge Posting'
   AND p.reservation_id IS NOT NULL AND TRIM(p.reservation_id) <> ''
   AND p.room_id IS NOT NULL AND TRIM(p.room_id) <> ''
   AND rcp.audit_date IS NOT NULL
   AND (
         TRIM(COALESCE(p.folio_transaction_id, '')) = ''
         OR (
              ft.name IS NOT NULL
              AND COALESCE(ft.is_void, 0) = 0
              AND COALESCE(f.status, 'Open') <> 'Cancel'
         )
   )
 GROUP BY rcp.audit_date, p.reservation_id, p.room_id,
          COALESCE(NULLIF(TRIM(ft.transaction_type), ''), 'Room Charge')
HAVING COUNT(*) > 1
 ORDER BY audit_date, reservation_id, room_id, charge_type"""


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


def _add_missing_columns():
	added = []
	if not _column_exists("audit_date"):
		frappe.db.sql_ddl(
			"""alter table `{0}` add column `audit_date` date default null""".format(
				TABLE
			)
		)
		added.append("audit_date")
	if not _column_exists("charge_type"):
		frappe.db.sql_ddl(
			"""alter table `{0}`
			   add column `charge_type` varchar(140) default 'Room Charge'""".format(TABLE)
		)
		added.append("charge_type")
	if not _column_exists("is_active"):
		frappe.db.sql_ddl(
			"""alter table `{0}`
			   add column `is_active` int(1) not null default 1""".format(TABLE)
		)
		added.append("is_active")
	return added


def _backfill_snapshot_key_fields():
	# Backfill the denormalised key fields from the parent posting / linked folio
	# transaction. Never overwrite values already stored on a snapshot.
	frappe.db.sql(
		"""update `{0}` p
		   inner join `tabInn Room Charge Posting` rcp
		           on rcp.name = p.parent
		          and p.parenttype = 'Inn Room Charge Posting'
		   left join `tabInn Folio Transaction` ft
		          on ft.name = p.folio_transaction_id
		      set p.audit_date = coalesce(p.audit_date, rcp.audit_date),
		          p.charge_type = coalesce(
		              nullif(trim(p.charge_type), ''),
		              nullif(trim(ft.transaction_type), ''),
		              'Room Charge'
		          )
		    where p.audit_date is null
		       or p.charge_type is null
		       or trim(p.charge_type) = ''""".format(TABLE)
	)

	# Mark rows that are not active snapshots. Deliberately only ever flips
	# is_active to 0 here: rerunning the patch must not reactivate rows that a
	# previous run (or an operator) deactivated.
	frappe.db.sql(
		"""update `{0}` p
		   left join `tabInn Folio Transaction` ft
		          on ft.name = p.folio_transaction_id
		   left join `tabInn Folio` f
		          on f.name = ft.parent
		      set p.is_active = 0
		    where p.is_active = 1
		      and not (
		            p.reservation_id is not null and trim(p.reservation_id) <> ''
		        and p.room_id is not null and trim(p.room_id) <> ''
		        and p.audit_date is not null
		        and p.charge_type is not null and trim(p.charge_type) <> ''
		        and (
		              trim(coalesce(p.folio_transaction_id, '')) = ''
		              or (
		                   ft.name is not null
		                   and coalesce(ft.is_void, 0) = 0
		                   and coalesce(f.status, 'Open') <> 'Cancel'
		              )
		        )
		      )""".format(TABLE)
	)


def _add_generated_active_key_column():
	if _column_exists(ACTIVE_KEY_COLUMN):
		return False
	frappe.db.sql_ddl(
		"""alter table `{0}`
		   add column `{1}` varchar(600) as ({2}) stored""".format(
			TABLE, ACTIVE_KEY_COLUMN, ACTIVE_KEY_EXPRESSION
		)
	)
	return True


def deactivate_duplicate_active_snapshots():
	"""Keep the earliest active snapshot per key, deactivate later duplicates.

	Returns the list of duplicate key groups resolved. Rows are retained; only
	``is_active`` is flipped to 0 so the UNIQUE index can be created without
	failing on existing production duplicates.
	"""
	duplicates = frappe.db.sql(
		"""select `{1}` as active_key, count(*) as duplicate_count
		   from `{0}`
		   where `{1}` is not null
		   group by `{1}`
		   having count(*) > 1
		   order by `{1}`""".format(TABLE, ACTIVE_KEY_COLUMN),
		as_dict=True,
	)
	resolved = []
	for duplicate in duplicates:
		names = [
			row[0]
			for row in frappe.db.sql(
				"""select name from `{0}`
				   where `{1}` = %s
				   order by coalesce(creation, '1900-01-01') asc, name asc""".format(
					TABLE, ACTIVE_KEY_COLUMN
				),
				(duplicate.active_key,),
			)
		]
		if len(names) <= 1:
			continue
		keep, deactivate = names[0], names[1:]
		frappe.db.sql(
			"""update `{0}` set is_active = 0 where name in %s""".format(TABLE),
			(deactivate,),
		)
		message = (
			"Room Charge active duplicate key {0}: keeping snapshot {1}, "
			"deactivating duplicate snapshots {2}."
		).format(duplicate.active_key, keep, ", ".join(deactivate))
		frappe.logger("inn").warning(message)
		print(message)
		resolved.append(
			{
				"active_key": duplicate.active_key,
				"kept": keep,
				"deactivated": deactivate,
				"duplicate_count": duplicate.duplicate_count,
			}
		)
	return resolved


def _add_unique_active_key_index():
	if _index_exists(ACTIVE_KEY_INDEX):
		return False
	frappe.db.sql_ddl(
		"""alter table `{0}`
		   add unique key `{1}` (`{2}`)""".format(
			TABLE, ACTIVE_KEY_INDEX, ACTIVE_KEY_COLUMN
		)
	)
	return True


def execute():
	"""Add/backfill the active snapshot key and its UNIQUE index idempotently."""
	if not _table_exists():
		return {"skipped": True, "reason": "table does not exist"}

	if _index_exists(ACTIVE_KEY_INDEX):
		return {"skipped": True, "reason": "unique index already exists"}

	added_columns = _add_missing_columns()
	_backfill_snapshot_key_fields()
	added_active_key = _add_generated_active_key_column()
	resolved_duplicates = deactivate_duplicate_active_snapshots()
	added_index = _add_unique_active_key_index()
	frappe.db.commit()
	return {
		"skipped": False,
		"columns_added": added_columns,
		"active_key_added": added_active_key,
		"duplicates_resolved": resolved_duplicates,
		"unique_index_added": added_index,
		"unique_index": ACTIVE_KEY_INDEX,
	}


if __name__ == "__main__":
	print(PRE_MIGRATION_ACTIVE_DUPLICATE_QUERY)
