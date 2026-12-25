# -*- coding: utf-8 -*-
# Copyright (c) 2026, Core Initiative and contributors
# For license information, please see license.txt

from __future__ import unicode_literals
import datetime
import unittest
from frappe.utils import getdate
from inn.patches.v1_2.fix_overlapping_room_move_bookings import plan_room_booking_repair


class TestFixOverlappingRoomMoveBookings(unittest.TestCase):
    def test_mid_stay_move_truncates_old_booking_end(self):
        """Old room booking end must be truncated to move_date on mid-stay move."""
        res_id = "RSV-29690"
        moves = [
            {
                "name": "MV-001",
                "reservation_id": res_id,
                "old_room_id": "R-1012",
                "new_room": "R-1014",
                "arrival": "2026-10-31",
                "departure": "2026-11-02",
                "creation": "2026-10-31 14:00:00",
            }
        ]
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-001",
                    "reference_name": res_id,
                    "room_id": "R-1012",
                    "start": "2026-10-28",
                    "end": "2026-11-02",  # Corrupted end date!
                    "room_availability": "Room Sold",
                    "status": "Finished",
                },
                {
                    "name": "BK-002",
                    "reference_name": res_id,
                    "room_id": "R-1014",
                    "start": "2026-10-31",
                    "end": "2026-11-02",
                    "room_availability": "Room Sold",
                    "status": "Stayed",
                },
            ]
        }

        changes = plan_room_booking_repair(bookings_by_res, moves)

        # Expected: BK-001 end date updated from 2026-11-02 to 2026-10-31
        end_changes = [c for c in changes if c["name"] == "BK-001" and c["field"] == "end"]
        self.assertEqual(len(end_changes), 1)
        self.assertEqual(end_changes[0]["new_value"], "2026-10-31")
        self.assertEqual(end_changes[0]["reason"], "mid_stay_truncation")

    def test_same_day_move_cancels_old_booking(self):
        """Old room booking on same-day move (start == move_date) must be canceled."""
        res_id = "RSV-29700"
        moves = [
            {
                "name": "MV-002",
                "reservation_id": res_id,
                "old_room_id": "R-1001",
                "new_room": "R-1002",
                "arrival": "2026-10-31",
                "departure": "2026-11-02",
                "creation": "2026-10-31 15:00:00",
            }
        ]
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-SAME-OLD",
                    "reference_name": res_id,
                    "room_id": "R-1001",
                    "start": "2026-10-31",
                    "end": "2026-11-02",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                },
                {
                    "name": "BK-SAME-NEW",
                    "reference_name": res_id,
                    "room_id": "R-1002",
                    "start": "2026-10-31",
                    "end": "2026-11-02",
                    "room_availability": "Room Sold",
                    "status": "Stayed",
                },
            ]
        }

        changes = plan_room_booking_repair(bookings_by_res, moves)

        status_changes = [c for c in changes if c["name"] == "BK-SAME-OLD" and c["field"] == "status"]
        self.assertEqual(len(status_changes), 1)
        self.assertEqual(status_changes[0]["new_value"], "Canceled")
        self.assertEqual(status_changes[0]["reason"], "same_day_cancellation")

    def test_corrupted_new_booking_start_date_restored(self):
        """New booking start date backdated to arrival must be restored to move_date."""
        res_id = "RSV-29705"
        moves = [
            {
                "name": "MV-003",
                "reservation_id": res_id,
                "old_room_id": "R-1005",
                "new_room": "R-1006",
                "arrival": "2026-10-31",
                "departure": "2026-11-03",
                "creation": "2026-10-31 16:00:00",
            }
        ]
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-OLD",
                    "reference_name": res_id,
                    "room_id": "R-1005",
                    "start": "2026-10-29",
                    "end": "2026-10-31",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                },
                {
                    "name": "BK-NEW",
                    "reference_name": res_id,
                    "room_id": "R-1006",
                    "start": "2026-10-29",  # Corrupted start date!
                    "end": "2026-11-03",
                    "room_availability": "Room Sold",
                    "status": "Stayed",
                },
            ]
        }

        changes = plan_room_booking_repair(bookings_by_res, moves)

        start_changes = [c for c in changes if c["name"] == "BK-NEW" and c["field"] == "start"]
        self.assertEqual(len(start_changes), 1)
        self.assertEqual(start_changes[0]["new_value"], "2026-10-31")
        self.assertEqual(start_changes[0]["reason"], "start_date_restoration")

    def test_secondary_sweep_truncates_overlapping_segments(self):
        """Multi-segment reservation without move record has overlap resolved in pass 2."""
        res_id = "RSV-99999"
        moves = []
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-SWEEP-1",
                    "reference_name": res_id,
                    "room_id": "R-201",
                    "start": "2026-10-28",
                    "end": "2026-11-02",  # Overlaps with BK-SWEEP-2
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-10-28 10:00:00",
                },
                {
                    "name": "BK-SWEEP-2",
                    "reference_name": res_id,
                    "room_id": "R-202",
                    "start": "2026-10-31",
                    "end": "2026-11-02",
                    "room_availability": "Room Sold",
                    "status": "Stayed",
                    "creation": "2026-10-31 10:00:00",
                },
            ]
        }

        changes = plan_room_booking_repair(bookings_by_res, moves)

        end_changes = [c for c in changes if c["name"] == "BK-SWEEP-1" and c["field"] == "end"]
        self.assertEqual(len(end_changes), 1)
        self.assertEqual(end_changes[0]["new_value"], "2026-10-31")

    def test_pingpong_midstay_move_preserves_later_booking_and_tiles_stay(self):
        """A->B->A mid-stay ping-pong (RSV-00744 pattern) must tile cleanly with no inverted dates."""
        res_id = "RSV-00744"
        moves = [
            {
                "name": "MV-PP-1",
                "reservation_id": res_id,
                "old_room_id": "R-430",
                "new_room": "R-422",
                "arrival": "2024-07-26 00:00:00",
                "departure": "2024-07-29 12:00:00",
                "creation": "2024-07-26 13:30:26.816629",
            },
            {
                "name": "MV-PP-2",
                "reservation_id": res_id,
                "old_room_id": "R-422",
                "new_room": "R-430",
                "arrival": "2024-07-30 00:00:00",
                "departure": "2024-07-31 12:00:00",
                "creation": "2024-07-30 12:30:40.980142",
            },
        ]
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-A1",
                    "reference_name": res_id,
                    "room_id": "R-430",
                    "start": "2024-07-24",
                    "end": "2024-07-29",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2024-07-22 18:00:46.629942",
                },
                {
                    "name": "BK-B",
                    "reference_name": res_id,
                    "room_id": "R-422",
                    "start": "2024-07-24",
                    "end": "2024-07-31",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2024-07-26 13:30:26.892510",
                },
                {
                    "name": "BK-A2",
                    "reference_name": res_id,
                    "room_id": "R-430",
                    "start": "2024-07-24",
                    "end": "2024-08-09",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2024-07-30 12:30:41.061090",
                },
            ]
        }

        changes = plan_room_booking_repair(bookings_by_res, moves)
        self.assertTrue(len(changes) > 0)

        by_name = {b["name"]: b for b in bookings_by_res[res_id]}
        self.assertEqual((getdate(by_name["BK-A1"]["start"]), getdate(by_name["BK-A1"]["end"]), by_name["BK-A1"]["status"]),
                         (getdate("2024-07-24"), getdate("2024-07-26"), "Finished"))
        self.assertEqual((getdate(by_name["BK-B"]["start"]), getdate(by_name["BK-B"]["end"]), by_name["BK-B"]["status"]),
                         (getdate("2024-07-26"), getdate("2024-07-30"), "Finished"))
        self.assertEqual((getdate(by_name["BK-A2"]["start"]), getdate(by_name["BK-A2"]["end"]), by_name["BK-A2"]["status"]),
                         (getdate("2024-07-30"), getdate("2024-08-09"), "Finished"))

        for b in bookings_by_res[res_id]:
            self.assertLessEqual(getdate(b["start"]), getdate(b["end"]))

        # Idempotent on re-run
        self.assertEqual(plan_room_booking_repair(bookings_by_res, moves), [])

    def test_pingpong_same_day_clean_stay_produces_no_false_positive(self):
        """Clean A->B->A->C stay (RSV-31766 pattern) must propose zero changes."""
        res_id = "RSV-31766"
        moves = [
            {
                "name": "MV-1",
                "reservation_id": res_id,
                "old_room_id": "R-606",
                "new_room": "R-1212",
                "arrival": "2026-12-07 00:00:00",
                "departure": "2026-12-09 12:00:00",
                "creation": "2026-12-07 23:51:02.009991",
            },
            {
                "name": "MV-2",
                "reservation_id": res_id,
                "old_room_id": "R-1212",
                "new_room": "R-606",
                "arrival": "2026-12-07 00:00:00",
                "departure": "2026-12-09 12:00:00",
                "creation": "2026-12-07 23:52:31.372936",
            },
            {
                "name": "MV-3",
                "reservation_id": res_id,
                "old_room_id": "R-606",
                "new_room": "R-1306",
                "arrival": "2026-12-08 00:00:00",
                "departure": "2026-12-09 12:00:00",
                "creation": "2026-12-08 21:09:10.939286",
            },
        ]
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-1",
                    "reference_name": res_id,
                    "room_id": "R-606",
                    "start": "2026-12-07",
                    "end": "2026-12-07",
                    "room_availability": "Room Sold",
                    "status": "Canceled",
                    "creation": "2026-12-04 09:40:50.988538",
                },
                {
                    "name": "BK-2",
                    "reference_name": res_id,
                    "room_id": "R-1212",
                    "start": "2026-12-07",
                    "end": "2026-12-07",
                    "room_availability": "Room Sold",
                    "status": "Canceled",
                    "creation": "2026-12-07 23:51:02.058273",
                },
                {
                    "name": "BK-3",
                    "reference_name": res_id,
                    "room_id": "R-606",
                    "start": "2026-12-07",
                    "end": "2026-12-08",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-12-07 23:52:31.426082",
                },
                {
                    "name": "BK-4",
                    "reference_name": res_id,
                    "room_id": "R-1306",
                    "start": "2026-12-08",
                    "end": "2026-12-09",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-12-08 21:09:10.985583",
                },
            ]
        }

        changes = plan_room_booking_repair(bookings_by_res, moves)
        self.assertEqual(changes, [])

    def test_pingpong_same_day_legacy_moves_do_not_wipe_return_segment(self):
        """Legacy un-repaired same-day A->B->A moves must keep the final return segment active."""
        res_id = "RSV-29407"
        moves = [
            {
                "name": "MV-SD-1",
                "reservation_id": res_id,
                "old_room_id": "R-1104",
                "new_room": "R-1109",
                "arrival": "2026-10-22 00:00:00",
                "departure": "2026-10-23 12:00:00",
                "creation": datetime.datetime(2026, 10, 22, 16, 27, 7, 810056),
            },
            {
                "name": "MV-SD-2",
                "reservation_id": res_id,
                "old_room_id": "R-1109",
                "new_room": "R-1104",
                "arrival": "2026-10-22 00:00:00",
                "departure": "2026-10-23 12:00:00",
                "creation": "2026-10-22 16:29:09.821257",
            },
        ]
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-ORIG",
                    "reference_name": res_id,
                    "room_id": "R-1104",
                    "start": "2026-10-22",
                    "end": "2026-10-23",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": datetime.datetime(2026, 10, 22, 14, 58, 45, 680149),
                },
                {
                    "name": "BK-MID",
                    "reference_name": res_id,
                    "room_id": "R-1109",
                    "start": "2026-10-22",
                    "end": "2026-10-23",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-10-22 16:27:07.858338",
                },
                {
                    "name": "BK-RET",
                    "reference_name": res_id,
                    "room_id": "R-1104",
                    "start": "2026-10-22",
                    "end": "2026-10-23",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": datetime.datetime(2026, 10, 22, 16, 29, 9, 849610),
                },
            ]
        }

        plan_room_booking_repair(bookings_by_res, moves)

        by_name = {b["name"]: b for b in bookings_by_res[res_id]}
        self.assertEqual(by_name["BK-ORIG"]["status"], "Canceled")
        self.assertEqual(by_name["BK-MID"]["status"], "Canceled")
        self.assertEqual(by_name["BK-RET"]["status"], "Finished")
        self.assertEqual((getdate(by_name["BK-RET"]["start"]), getdate(by_name["BK-RET"]["end"])),
                         (getdate("2026-10-22"), getdate("2026-10-23")))
        self.assertEqual(plan_room_booking_repair(bookings_by_res, moves), [])
