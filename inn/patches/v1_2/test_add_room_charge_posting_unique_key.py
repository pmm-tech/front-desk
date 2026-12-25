# -*- coding: utf-8 -*-
# Copyright (c) 2026, Core Initiative and contributors
# For license information, please see license.txt

from __future__ import unicode_literals

from unittest.mock import patch as mock_patch

import frappe
from frappe.tests.utils import FrappeTestCase

from inn.patches.v1_2 import add_room_charge_posting_unique_key as migration


class TestAddRoomChargePostingUniqueKey(FrappeTestCase):
	def test_pre_migration_duplicate_query_is_read_only_and_runs_on_old_schema(self):
		query = migration.PRE_MIGRATION_ACTIVE_DUPLICATE_QUERY
		lower = query.lower()
		self.assertTrue(query.lstrip().upper().startswith("SELECT"))
		self.assertIn("having count(*) > 1", lower)
		self.assertNotIn("for update", lower)
		self.assertNotIn("lock in share mode", lower)
		# Must work before the patch runs, without referencing new columns.
		self.assertNotIn("active_key", lower)
		self.assertNotIn("is_active", lower)
		rows = frappe.db.sql(query, as_dict=True)
		self.assertIsInstance(rows, list)

	def test_execute_is_idempotent_and_schema_is_installed(self):
		self.assertTrue(migration._column_exists("audit_date"))
		self.assertTrue(migration._column_exists("charge_type"))
		self.assertTrue(migration._column_exists("is_active"))
		self.assertTrue(migration._column_exists(migration.ACTIVE_KEY_COLUMN))
		self.assertTrue(migration._index_exists(migration.ACTIVE_KEY_INDEX))
		summary = migration.execute()
		self.assertTrue(summary.get("skipped"))
		self.assertTrue(migration._index_exists(migration.ACTIVE_KEY_INDEX))


class TestRoomChargePostingMigrationSimulation(FrappeTestCase):
	"""Run the migration against isolated old-schema tables."""

	def setUp(self):
		self.original_tables = (
			migration.TABLE,
			migration.POSTING_TABLE,
			migration.FOLIO_TRANSACTION_TABLE,
			migration.FOLIO_TABLE,
		)
		self.posted = "_t163_mig_posted"
		self.posting = "_t163_mig_posting"
		self.trx = "_t163_mig_trx"
		self.folio = "_t163_mig_folio"
		migration.TABLE = self.posted
		migration.POSTING_TABLE = self.posting
		migration.FOLIO_TRANSACTION_TABLE = self.trx
		migration.FOLIO_TABLE = self.folio
		self._create_old_schema_tables()

	def tearDown(self):
		try:
			for table in (self.posted, self.posting, self.trx, self.folio):
				frappe.db.sql_ddl("drop table if exists `{0}`".format(table))
			frappe.db.commit()
		finally:
			(
				migration.TABLE,
				migration.POSTING_TABLE,
				migration.FOLIO_TRANSACTION_TABLE,
				migration.FOLIO_TABLE,
			) = self.original_tables

	def _create_old_schema_tables(self):
		for table in (self.posted, self.posting, self.trx, self.folio):
			frappe.db.sql_ddl("drop table if exists `{0}`".format(table))
		frappe.db.sql_ddl(
			"""create table `{0}` (
				`name` varchar(140) not null,
				`creation` datetime(6) default null,
				`modified` datetime(6) default null,
				`owner` varchar(140) default null,
				`modified_by` varchar(140) default null,
				`docstatus` int(1) not null default 0,
				`idx` int(8) not null default 0,
				`reservation_id` varchar(140) default null,
				`room_id` varchar(140) default null,
				`folio_transaction_id` varchar(140) default null,
				`parent` varchar(140) default null,
				`parenttype` varchar(140) default null,
				primary key (`name`),
				key `parent` (`parent`)
			) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci""".format(
				self.posted
			)
		)
		frappe.db.sql_ddl(
			"""create table `{0}` (
				`name` varchar(140) not null,
				`audit_date` date default null,
				primary key (`name`)
			) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci""".format(
				self.posting
			)
		)
		frappe.db.sql_ddl(
			"""create table `{0}` (
				`name` varchar(140) not null,
				`transaction_type` varchar(140) default null,
				`is_void` int(1) not null default 0,
				`parent` varchar(140) default null,
				`audit_date` date default null,
				primary key (`name`)
			) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci""".format(
				self.trx
			)
		)
		frappe.db.sql_ddl(
			"""create table `{0}` (
				`name` varchar(140) not null,
				`status` varchar(140) default null,
				primary key (`name`)
			) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci""".format(
				self.folio
			)
		)
		frappe.db.commit()

	def _add_posting(self, name, audit_date=None):
		frappe.db.sql(
			"insert into `{0}` (`name`, `audit_date`) values (%s, %s)".format(
				self.posting
			),
			(name, audit_date),
		)

	def _add_folio(self, name, status="Open"):
		frappe.db.sql(
			"insert into `{0}` (`name`, `status`) values (%s, %s)".format(self.folio),
			(name, status),
		)

	def _add_trx(
		self,
		name,
		transaction_type="Room Charge",
		is_void=0,
		parent=None,
		audit_date=None,
	):
		frappe.db.sql(
			"""insert into `{0}`
			   (`name`, `transaction_type`, `is_void`, `parent`, `audit_date`)
			   values (%s, %s, %s, %s, %s)""".format(self.trx),
			(name, transaction_type, is_void, parent, audit_date),
		)

	def _add_snapshot(
		self,
		name,
		reservation_id,
		room_id,
		parent,
		folio_transaction_id=None,
		creation="2026-01-01 00:00:00",
	):
		frappe.db.sql(
			"""insert into `{0}`
			   (`name`, `creation`, `modified`, `owner`, `modified_by`, `docstatus`, `idx`,
			    `reservation_id`, `room_id`, `folio_transaction_id`, `parent`, `parenttype`)
			   values (%s, %s, %s, 'Administrator', 'Administrator', 0, 0, %s, %s, %s, %s,
			           'Inn Room Charge Posting')""".format(self.posted),
			(
				name,
				creation,
				creation,
				reservation_id,
				room_id,
				folio_transaction_id,
				parent,
			),
		)

	def _snapshot_state(self, name):
		rows = frappe.db.sql(
			"""select `name`, `audit_date`, `charge_type`, `is_active`, `active_key`
			   from `{0}` where `name` = %s""".format(self.posted),
			(name,),
			as_dict=True,
		)
		self.assertEqual(len(rows), 1)
		row = rows[0]
		return {
			"audit_date": str(row.audit_date) if row.audit_date is not None else None,
			"charge_type": row.charge_type,
			"is_active": row.is_active,
			"active_key": row.active_key,
		}

	def test_preflight_aborts_on_reviewer_legacy_plus_live_linked_case_without_ddl(self):
		self._add_posting("RCP-EXACT", "2026-01-10")
		self._add_folio("FOL-EXACT", "Open")
		self._add_trx(
			"FT-EXACT-LIVE",
			transaction_type="Room Charge",
			is_void=0,
			parent="FOL-EXACT",
			audit_date="2026-01-10",
		)
		# Reviewer's exact case: older blank legacy snapshot + newer linked live one.
		self._add_snapshot(
			"SN-EXACT-LEGACY",
			"RSV-EXACT",
			"R-EXACT",
			"RCP-EXACT",
			folio_transaction_id=None,
			creation="2026-01-10 01:00:00",
		)
		self._add_snapshot(
			"SN-EXACT-LINKED",
			"RSV-EXACT",
			"R-EXACT",
			"RCP-EXACT",
			folio_transaction_id="FT-EXACT-LIVE",
			creation="2026-01-10 02:00:00",
		)
		frappe.db.commit()

		duplicates = migration.preflight_active_duplicates()
		self.assertEqual(len(duplicates), 1)
		self.assertEqual(duplicates[0]["reservation_id"], "RSV-EXACT")
		self.assertEqual(duplicates[0]["room_id"], "R-EXACT")
		self.assertEqual(duplicates[0]["audit_date"], "2026-01-10")
		self.assertEqual(duplicates[0]["charge_type"], "Room Charge")
		self.assertEqual(
			duplicates[0]["snapshot_names"],
			["SN-EXACT-LEGACY", "SN-EXACT-LINKED"],
		)

		with self.assertRaises(frappe.ValidationError) as context:
			migration.execute()
		message = str(context.exception)
		for expected in (
			"RSV-EXACT",
			"R-EXACT",
			"2026-01-10",
			"SN-EXACT-LEGACY",
			"SN-EXACT-LINKED",
			"FT-EXACT-LIVE",
			"<blank legacy>",
		):
			self.assertIn(expected, message)

		# Aborted before any DDL: schema and rows are untouched.
		for column in (
			"audit_date",
			"charge_type",
			"is_active",
			migration.ACTIVE_KEY_COLUMN,
		):
			self.assertFalse(migration._column_exists(column))
		self.assertFalse(migration._index_exists(migration.ACTIVE_KEY_INDEX))
		rows = frappe.db.sql(
			"""select `name`, `folio_transaction_id`, `reservation_id`, `room_id`
			   from `{0}` order by `name`""".format(self.posted),
			as_dict=True,
		)
		self.assertEqual(
			[
				(row.name, row.folio_transaction_id, row.reservation_id, row.room_id)
				for row in rows
			],
			[
				("SN-EXACT-LEGACY", None, "RSV-EXACT", "R-EXACT"),
				("SN-EXACT-LINKED", "FT-EXACT-LIVE", "RSV-EXACT", "R-EXACT"),
			],
		)

		# Finance voids the extra linked folio charge; the void rule makes the
		# linked snapshot inactive, so preflight passes and migration completes.
		frappe.db.sql(
			"update `{0}` set `is_void` = 1 where `name` = %s".format(self.trx),
			("FT-EXACT-LIVE",),
		)
		frappe.db.commit()
		self.assertEqual(migration.preflight_active_duplicates(), [])
		summary = migration.execute()
		self.assertFalse(summary.get("skipped"))
		self.assertTrue(migration._index_exists(migration.ACTIVE_KEY_INDEX))

		legacy = self._snapshot_state("SN-EXACT-LEGACY")
		self.assertEqual(legacy["charge_type"], "Room Charge")
		self.assertEqual(legacy["is_active"], 1)
		self.assertEqual(
			legacy["active_key"],
			"RSV-EXACT|R-EXACT|2026-01-10|Room Charge",
		)
		linked = self._snapshot_state("SN-EXACT-LINKED")
		self.assertEqual(linked["charge_type"], "Room Charge")
		self.assertEqual(linked["is_active"], 0)
		self.assertIsNone(linked["active_key"])

	def test_backfill_charge_type_and_active_rule_for_old_rows(self):
		self._add_posting("RCP-DATE", "2026-01-15")
		self._add_posting("RCP-NULLDATE", None)
		self._add_folio("FOL-OPEN", "Open")
		self._add_folio("FOL-CANCEL", "Cancel")
		self._add_trx(
			"FT-ROOM",
			transaction_type="Room Charge",
			is_void=0,
			parent="FOL-OPEN",
			audit_date="2026-01-15",
		)
		self._add_trx(
			"FT-BREAKFAST",
			transaction_type="Breakfast Charge",
			is_void=0,
			parent="FOL-OPEN",
			audit_date="2026-01-15",
		)
		self._add_trx(
			"FT-VOID",
			transaction_type="Breakfast Charge",
			is_void=1,
			parent="FOL-OPEN",
			audit_date="2026-01-15",
		)
		self._add_trx(
			"FT-CANCEL",
			transaction_type="Room Charge",
			is_void=0,
			parent="FOL-CANCEL",
			audit_date="2026-01-15",
		)
		self._add_trx(
			"FT-NULLDATE",
			transaction_type="Room Charge",
			is_void=0,
			parent="FOL-OPEN",
			audit_date="2026-01-14",
		)
		self._add_snapshot(
			"SN-LEGACY", "RSV-LEGACY", "R-LEGACY", "RCP-DATE", folio_transaction_id=None
		)
		self._add_snapshot(
			"SN-ROOM", "RSV-ROOM", "R-ROOM", "RCP-DATE", folio_transaction_id="FT-ROOM"
		)
		self._add_snapshot(
			"SN-BREAKFAST",
			"RSV-BREAKFAST",
			"R-BREAKFAST",
			"RCP-DATE",
			folio_transaction_id="FT-BREAKFAST",
		)
		self._add_snapshot(
			"SN-VOID", "RSV-VOID", "R-VOID", "RCP-DATE", folio_transaction_id="FT-VOID"
		)
		self._add_snapshot(
			"SN-CANCEL",
			"RSV-CANCEL",
			"R-CANCEL",
			"RCP-DATE",
			folio_transaction_id="FT-CANCEL",
		)
		self._add_snapshot(
			"SN-ORPHAN",
			"RSV-ORPHAN",
			"R-ORPHAN",
			"RCP-DATE",
			folio_transaction_id="FT-MISSING",
		)
		self._add_snapshot(
			"SN-NULLDATE",
			"RSV-NULLDATE",
			"R-NULLDATE",
			"RCP-NULLDATE",
			folio_transaction_id="FT-NULLDATE",
		)
		frappe.db.commit()

		summary = migration.execute()
		self.assertFalse(summary.get("skipped"))
		self.assertTrue(migration._index_exists(migration.ACTIVE_KEY_INDEX))

		legacy = self._snapshot_state("SN-LEGACY")
		self.assertEqual(legacy["audit_date"], "2026-01-15")
		self.assertEqual(legacy["charge_type"], "Room Charge")
		self.assertEqual(legacy["is_active"], 1)
		self.assertEqual(
			legacy["active_key"],
			"RSV-LEGACY|R-LEGACY|2026-01-15|Room Charge",
		)

		room = self._snapshot_state("SN-ROOM")
		self.assertEqual(room["audit_date"], "2026-01-15")
		self.assertEqual(room["charge_type"], "Room Charge")
		self.assertEqual(room["is_active"], 1)
		self.assertEqual(
			room["active_key"], "RSV-ROOM|R-ROOM|2026-01-15|Room Charge"
		)

		# Linked transaction type is backfilled, not the old 'Room Charge' default.
		breakfast = self._snapshot_state("SN-BREAKFAST")
		self.assertEqual(breakfast["audit_date"], "2026-01-15")
		self.assertEqual(breakfast["charge_type"], "Breakfast Charge")
		self.assertEqual(breakfast["is_active"], 1)
		self.assertEqual(
			breakfast["active_key"],
			"RSV-BREAKFAST|R-BREAKFAST|2026-01-15|Breakfast Charge",
		)

		void = self._snapshot_state("SN-VOID")
		self.assertEqual(void["charge_type"], "Breakfast Charge")
		self.assertEqual(void["is_active"], 0)
		self.assertIsNone(void["active_key"])

		cancel = self._snapshot_state("SN-CANCEL")
		self.assertEqual(cancel["charge_type"], "Room Charge")
		self.assertEqual(cancel["is_active"], 0)
		self.assertIsNone(cancel["active_key"])

		# No linked transaction (orphan) defaults to Room Charge and is inactive.
		orphan = self._snapshot_state("SN-ORPHAN")
		self.assertEqual(orphan["charge_type"], "Room Charge")
		self.assertEqual(orphan["is_active"], 0)
		self.assertIsNone(orphan["active_key"])

		# Parent posting audit_date NULL falls back to the linked transaction's date.
		null_date = self._snapshot_state("SN-NULLDATE")
		self.assertEqual(null_date["audit_date"], "2026-01-14")
		self.assertEqual(null_date["charge_type"], "Room Charge")
		self.assertEqual(null_date["is_active"], 1)
		self.assertEqual(
			null_date["active_key"],
			"RSV-NULLDATE|R-NULLDATE|2026-01-14|Room Charge",
		)

	def test_rerun_after_partial_failure_completes_idempotently(self):
		self._add_posting("RCP-RETRY", "2026-02-01")
		self._add_snapshot(
			"SN-RETRY", "RSV-RETRY", "R-RETRY", "RCP-RETRY", folio_transaction_id=None
		)
		frappe.db.commit()

		with mock_patch.object(
			migration,
			"_add_unique_active_key_index",
			side_effect=RuntimeError("simulated failure adding unique index"),
		):
			with self.assertRaises(RuntimeError):
				migration.execute()

		# Columns were added (DDL commits) but the index step failed.
		self.assertTrue(migration._column_exists("audit_date"))
		self.assertTrue(migration._column_exists(migration.ACTIVE_KEY_COLUMN))
		self.assertFalse(migration._index_exists(migration.ACTIVE_KEY_INDEX))
		# Simulate connection rollback of the uncommitted backfill UPDATE.
		frappe.db.rollback()
		self.assertIsNone(self._snapshot_state("SN-RETRY")["audit_date"])

		summary = migration.execute()
		self.assertFalse(summary.get("skipped"))
		self.assertEqual(summary.get("columns_added"), [])
		self.assertTrue(summary.get("unique_index_added"))
		self.assertTrue(migration._index_exists(migration.ACTIVE_KEY_INDEX))
		row = self._snapshot_state("SN-RETRY")
		self.assertEqual(row["audit_date"], "2026-02-01")
		self.assertEqual(row["charge_type"], "Room Charge")
		self.assertEqual(row["is_active"], 1)
		self.assertEqual(
			row["active_key"], "RSV-RETRY|R-RETRY|2026-02-01|Room Charge"
		)

		# A completed re-run is a no-op.
		second = migration.execute()
		self.assertTrue(second.get("skipped"))

	def test_partially_migrated_base_columns_overwrite_old_charge_type_default(self):
		self._add_posting("RCP-PARTIAL", "2026-03-01")
		self._add_folio("FOL-PARTIAL", "Open")
		self._add_trx(
			"FT-PARTIAL-BF",
			transaction_type="Breakfast Charge",
			is_void=0,
			parent="FOL-PARTIAL",
			audit_date="2026-03-01",
		)
		self._add_snapshot(
			"SN-PARTIAL",
			"RSV-PARTIAL",
			"R-PARTIAL",
			"RCP-PARTIAL",
			folio_transaction_id="FT-PARTIAL-BF",
		)
		frappe.db.commit()
		# Simulate an earlier patch/schema sync that added only the base columns
		# with the old 'Room Charge' default and no active_key/index.
		frappe.db.sql_ddl(
			"""alter table `{0}`
			   add column `audit_date` date default null,
			   add column `charge_type` varchar(140) default 'Room Charge',
			   add column `is_active` int(1) not null default 1""".format(
				self.posted
			)
		)
		frappe.db.commit()
		partial_charge_type = frappe.db.sql(
			"select `charge_type` from `{0}` where `name` = %s".format(self.posted),
			("SN-PARTIAL",),
		)[0][0]
		self.assertEqual(partial_charge_type, "Room Charge")

		summary = migration.execute()
		self.assertFalse(summary.get("skipped"))
		self.assertIn(migration.ACTIVE_KEY_COLUMN, summary.get("columns_added", []))
		self.assertTrue(migration._index_exists(migration.ACTIVE_KEY_INDEX))
		row = self._snapshot_state("SN-PARTIAL")
		self.assertEqual(row["charge_type"], "Breakfast Charge")
		self.assertEqual(row["is_active"], 1)
		self.assertEqual(
			row["active_key"],
			"RSV-PARTIAL|R-PARTIAL|2026-03-01|Breakfast Charge",
		)

	def test_preflight_sql_grouping_detects_case_accent_and_trailing_space_duplicates(self):
		self._add_posting("RCP-VARIANTS", "2026-04-01")
		# Case-insensitive duplicate (utf8mb4_unicode_ci).
		self._add_snapshot(
			"SN-CASE-UPPER", "RSV-CASE", "R-CASE", "RCP-VARIANTS", creation="2026-04-01 01:00:00"
		)
		self._add_snapshot(
			"SN-CASE-LOWER", "rsv-case", "R-CASE", "RCP-VARIANTS", creation="2026-04-01 02:00:00"
		)
		# PAD SPACE duplicate: trailing space in room_id.
		self._add_snapshot(
			"SN-TRAIL-PLAIN", "RSV-TRAIL", "R-TRAIL", "RCP-VARIANTS", creation="2026-04-01 03:00:00"
		)
		self._add_snapshot(
			"SN-TRAIL-SPACE", "RSV-TRAIL", "R-TRAIL ", "RCP-VARIANTS", creation="2026-04-01 04:00:00"
		)
		# Accent-insensitive duplicate.
		self._add_snapshot(
			"SN-ACCENT-PLAIN", "RSV-ACCENT", "R-ACCENT", "RCP-VARIANTS", creation="2026-04-01 05:00:00"
		)
		self._add_snapshot(
			"SN-ACCENT-ACUTE", "RSV-ÁCCENT", "R-ACCENT", "RCP-VARIANTS", creation="2026-04-01 06:00:00"
		)
		frappe.db.commit()

		duplicates = migration.preflight_active_duplicates()
		self.assertEqual(len(duplicates), 3)
		by_snapshots = {
			frozenset(group["snapshot_names"]): group for group in duplicates
		}
		self.assertIn(
			frozenset(["SN-CASE-UPPER", "SN-CASE-LOWER"]), by_snapshots
		)
		self.assertIn(
			frozenset(["SN-TRAIL-PLAIN", "SN-TRAIL-SPACE"]), by_snapshots
		)
		self.assertIn(
			frozenset(["SN-ACCENT-PLAIN", "SN-ACCENT-ACUTE"]), by_snapshots
		)
		for group in duplicates:
			self.assertEqual(group["active_snapshot_count"], 2)

		# The documented read-only production query reaches the same verdict.
		documented_query = migration.PRE_MIGRATION_ACTIVE_DUPLICATE_QUERY
		for real_table, temp_table in (
			("tabInn Room Charge Posted", self.posted),
			("tabInn Room Charge Posting", self.posting),
			("tabInn Folio Transaction", self.trx),
			("tabInn Folio", self.folio),
		):
			documented_query = documented_query.replace(real_table, temp_table)
		self.assertEqual(len(frappe.db.sql(documented_query, as_dict=True)), 3)

		with self.assertRaises(frappe.ValidationError) as context:
			migration.execute()
		message = str(context.exception)
		for expected in (
			"SN-CASE-UPPER",
			"SN-CASE-LOWER",
			"SN-TRAIL-PLAIN",
			"SN-TRAIL-SPACE",
			"SN-ACCENT-PLAIN",
			"SN-ACCENT-ACUTE",
			"RSV-CASE",
			"rsv-case",
			"RSV-TRAIL",
			"R-TRAIL ",
			"RSV-ACCENT",
			"RSV-ÁCCENT",
		):
			self.assertIn(expected, message)

		# Aborted before any DDL/index build: no 1062, schema remains old.
		for column in (
			"audit_date",
			"charge_type",
			"is_active",
			migration.ACTIVE_KEY_COLUMN,
		):
			self.assertFalse(migration._column_exists(column))
		self.assertFalse(migration._index_exists(migration.ACTIVE_KEY_INDEX))
		self.assertEqual(
			frappe.db.sql("select count(*) from `{0}`".format(self.posted))[0][0], 6
		)

	def test_preflight_respects_is_active_zero_on_partially_migrated_table(self):
		self._add_posting("RCP-PARTIAL-INACTIVE", "2026-05-01")
		self._add_folio("FOL-PARTIAL-INACTIVE", "Open")
		self._add_trx(
			"FT-PARTIAL-SHARED",
			transaction_type="Room Charge",
			is_void=0,
			parent="FOL-PARTIAL-INACTIVE",
			audit_date="2026-05-01",
		)
		self._add_snapshot(
			"SN-PARTIAL-ACTIVE",
			"RSV-PARTIAL-INACTIVE",
			"R-PARTIAL-INACTIVE",
			"RCP-PARTIAL-INACTIVE",
			folio_transaction_id="FT-PARTIAL-SHARED",
			creation="2026-05-01 01:00:00",
		)
		self._add_snapshot(
			"SN-PARTIAL-INACTIVE",
			"RSV-PARTIAL-INACTIVE",
			"R-PARTIAL-INACTIVE",
			"RCP-PARTIAL-INACTIVE",
			folio_transaction_id="FT-PARTIAL-SHARED",
			creation="2026-05-01 02:00:00",
		)
		frappe.db.commit()

		# Partially migrated state: base columns + generated active_key exist,
		# no unique index; one row is already inactive (e.g. from an earlier
		# partial run / old patch) while the other is active.
		added = migration._add_missing_columns()
		self.assertIn(migration.ACTIVE_KEY_COLUMN, added)
		frappe.db.sql(
			"""update `{0}`
			      set `audit_date` = '2026-05-01', `charge_type` = 'Room Charge',
			          `is_active` = 1
			    where `name` = 'SN-PARTIAL-ACTIVE'""".format(self.posted)
		)
		frappe.db.sql(
			"""update `{0}`
			      set `audit_date` = '2026-05-01', `charge_type` = 'Room Charge',
			          `is_active` = 0
			    where `name` = 'SN-PARTIAL-INACTIVE'""".format(self.posted)
		)
		frappe.db.commit()
		self.assertFalse(migration._index_exists(migration.ACTIVE_KEY_INDEX))
		self.assertIsNotNone(self._snapshot_state("SN-PARTIAL-ACTIVE")["active_key"])
		self.assertIsNone(self._snapshot_state("SN-PARTIAL-INACTIVE")["active_key"])

		# Inactive live-linked row must not count as an active duplicate.
		self.assertEqual(migration.preflight_active_duplicates(), [])
		summary = migration.execute()
		self.assertFalse(summary.get("skipped"))
		self.assertEqual(summary.get("columns_added"), [])
		self.assertTrue(summary.get("unique_index_added"))
		self.assertTrue(migration._index_exists(migration.ACTIVE_KEY_INDEX))
		active = self._snapshot_state("SN-PARTIAL-ACTIVE")
		self.assertEqual(active["is_active"], 1)
		self.assertEqual(
			active["active_key"],
			"RSV-PARTIAL-INACTIVE|R-PARTIAL-INACTIVE|2026-05-01|Room Charge",
		)
		inactive = self._snapshot_state("SN-PARTIAL-INACTIVE")
		self.assertEqual(inactive["is_active"], 0)
		self.assertIsNone(inactive["active_key"])
