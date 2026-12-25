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

        self.assertEqual(changes, [
            {
                "name": "BK-001",
                "reservation_id": res_id,
                "room_id": "R-1012",
                "field": "end",
                "old_value": "2026-11-02",
                "new_value": "2026-10-31",
                "reason": "mid_stay_truncation",
            }
        ])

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

        self.assertEqual(changes, [
            {
                "name": "BK-SAME-OLD",
                "reservation_id": res_id,
                "room_id": "R-1001",
                "field": "status",
                "old_value": "Finished",
                "new_value": "Canceled",
                "reason": "same_day_cancellation",
            },
            {
                "name": "BK-SAME-OLD",
                "reservation_id": res_id,
                "room_id": "R-1001",
                "field": "end",
                "old_value": "2026-11-02",
                "new_value": "2026-10-31",
                "reason": "same_day_cancellation",
            },
        ])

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

        self.assertEqual(changes, [
            {
                "name": "BK-NEW",
                "reservation_id": res_id,
                "room_id": "R-1006",
                "field": "start",
                "old_value": "2026-10-29",
                "new_value": "2026-10-31",
                "reason": "start_date_restoration",
            }
        ])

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

        self.assertEqual(changes, [
            {
                "name": "BK-SWEEP-1",
                "reservation_id": res_id,
                "room_id": "R-201",
                "field": "end",
                "old_value": "2026-11-02",
                "new_value": "2026-10-31",
                "reason": "mid_stay_truncation",
            }
        ])

    def test_single_move_with_timestamps_and_exact_creation_equality(self):
        """Genuine mid-stay overlap with creation timestamps (including Stayed->Finished and == boundary)."""
        res_id = "RSV-29800"
        moves = [
            {
                "name": "MV-EQ",
                "reservation_id": res_id,
                "old_room_id": "R-301",
                "new_room": "R-302",
                "arrival": "2026-11-02",
                "departure": "2026-11-04",
                "creation": "2026-11-02 14:00:00",
            }
        ]
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-OLD-EQ",
                    "reference_name": res_id,
                    "room_id": "R-301",
                    "start": "2026-11-01",
                    "end": "2026-11-04",
                    "room_availability": "Room Sold",
                    "status": "Stayed",
                    "creation": "2026-11-02 14:00:00",  # exact == boundary
                },
                {
                    "name": "BK-NEW-EQ",
                    "reference_name": res_id,
                    "room_id": "R-302",
                    "start": "2026-11-01",
                    "end": "2026-11-04",
                    "room_availability": "Room Sold",
                    "status": "Stayed",
                    "creation": "2026-11-02 14:00:00",  # exact == boundary
                },
            ]
        }

        changes = plan_room_booking_repair(bookings_by_res, moves)

        self.assertEqual(changes, [
            {
                "name": "BK-OLD-EQ",
                "reservation_id": res_id,
                "room_id": "R-301",
                "field": "status",
                "old_value": "Stayed",
                "new_value": "Finished",
                "reason": "mid_stay_truncation",
            },
            {
                "name": "BK-OLD-EQ",
                "reservation_id": res_id,
                "room_id": "R-301",
                "field": "end",
                "old_value": "2026-11-04",
                "new_value": "2026-11-02",
                "reason": "mid_stay_truncation",
            },
            {
                "name": "BK-NEW-EQ",
                "reservation_id": res_id,
                "room_id": "R-302",
                "field": "start",
                "old_value": "2026-11-01",
                "new_value": "2026-11-02",
                "reason": "start_date_restoration",
            },
        ])
        self.assertEqual(plan_room_booking_repair(bookings_by_res, moves), [])

    def test_start_date_restoration_skips_when_move_date_exceeds_booking_end(self):
        """Non-inversion guard (move_date <= b_end) prevents setting start > end even without creation."""
        res_id = "RSV-NO-INVERT"
        moves = [
            {
                "name": "MV-LATE",
                "reservation_id": res_id,
                "old_room_id": "R-401",
                "new_room": "R-402",
                "arrival": "2026-11-10",
                "departure": "2026-11-12",
            }
        ]
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-EARLIER-VISIT",
                    "reference_name": res_id,
                    "room_id": "R-402",
                    "start": "2026-11-05",
                    "end": "2026-11-08",  # move_date (Nov 10) > b_end (Nov 8)
                    "room_availability": "Room Sold",
                    "status": "Finished",
                },
            ]
        }

        changes = plan_room_booking_repair(bookings_by_res, moves)
        self.assertEqual(changes, [])

    def test_pingpong_midstay_move_preserves_later_booking_and_tiles_stay(self):
        """A->B->A mid-stay ping-pong (RSV-00744 pattern) must tile cleanly with exact change list."""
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
                    "status": "Stayed",
                    "creation": "2024-07-22 18:00:46.629942",
                },
                {
                    "name": "BK-B",
                    "reference_name": res_id,
                    "room_id": "R-422",
                    "start": "2024-07-24",
                    "end": "2024-07-31",
                    "room_availability": "Room Sold",
                    "status": "Stayed",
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
        self.assertEqual(changes, [
            {
                "name": "BK-A1",
                "reservation_id": res_id,
                "room_id": "R-430",
                "field": "status",
                "old_value": "Stayed",
                "new_value": "Finished",
                "reason": "mid_stay_truncation",
            },
            {
                "name": "BK-A1",
                "reservation_id": res_id,
                "room_id": "R-430",
                "field": "end",
                "old_value": "2024-07-29",
                "new_value": "2024-07-26",
                "reason": "mid_stay_truncation",
            },
            {
                "name": "BK-B",
                "reservation_id": res_id,
                "room_id": "R-422",
                "field": "start",
                "old_value": "2024-07-24",
                "new_value": "2024-07-26",
                "reason": "start_date_restoration",
            },
            {
                "name": "BK-B",
                "reservation_id": res_id,
                "room_id": "R-422",
                "field": "status",
                "old_value": "Stayed",
                "new_value": "Finished",
                "reason": "mid_stay_truncation",
            },
            {
                "name": "BK-B",
                "reservation_id": res_id,
                "room_id": "R-422",
                "field": "end",
                "old_value": "2024-07-31",
                "new_value": "2024-07-30",
                "reason": "mid_stay_truncation",
            },
            {
                "name": "BK-A2",
                "reservation_id": res_id,
                "room_id": "R-430",
                "field": "start",
                "old_value": "2024-07-24",
                "new_value": "2024-07-30",
                "reason": "start_date_restoration",
            },
        ])

        by_name = {b["name"]: b for b in bookings_by_res[res_id]}
        self.assertEqual((getdate(by_name["BK-A1"]["start"]), getdate(by_name["BK-A1"]["end"]), by_name["BK-A1"]["status"]),
                         (getdate("2024-07-24"), getdate("2024-07-26"), "Finished"))
        self.assertEqual((getdate(by_name["BK-B"]["start"]), getdate(by_name["BK-B"]["end"]), by_name["BK-B"]["status"]),
                         (getdate("2024-07-26"), getdate("2024-07-30"), "Finished"))
        self.assertEqual((getdate(by_name["BK-A2"]["start"]), getdate(by_name["BK-A2"]["end"]), by_name["BK-A2"]["status"]),
                         (getdate("2024-07-30"), getdate("2024-08-09"), "Finished"))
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

        changes = plan_room_booking_repair(bookings_by_res, moves)
        self.assertEqual(changes, [
            {
                "name": "BK-ORIG",
                "reservation_id": res_id,
                "room_id": "R-1104",
                "field": "status",
                "old_value": "Finished",
                "new_value": "Canceled",
                "reason": "same_day_cancellation",
            },
            {
                "name": "BK-ORIG",
                "reservation_id": res_id,
                "room_id": "R-1104",
                "field": "end",
                "old_value": "2026-10-23",
                "new_value": "2026-10-22",
                "reason": "same_day_cancellation",
            },
            {
                "name": "BK-MID",
                "reservation_id": res_id,
                "room_id": "R-1109",
                "field": "status",
                "old_value": "Finished",
                "new_value": "Canceled",
                "reason": "same_day_cancellation",
            },
            {
                "name": "BK-MID",
                "reservation_id": res_id,
                "room_id": "R-1109",
                "field": "end",
                "old_value": "2026-10-23",
                "new_value": "2026-10-22",
                "reason": "same_day_cancellation",
            },
        ])

        by_name = {b["name"]: b for b in bookings_by_res[res_id]}
        self.assertEqual(by_name["BK-RET"]["status"], "Finished")
        self.assertEqual((getdate(by_name["BK-RET"]["start"]), getdate(by_name["BK-RET"]["end"])),
                         (getdate("2026-10-22"), getdate("2026-10-23")))
        self.assertEqual(plan_room_booking_repair(bookings_by_res, moves), [])

    def test_reentering_room_a_b_c_b_emits_no_duplicate_start_restoration(self):
        """A->B->C->B re-entry must upper-bound new_room matching and emit one change per (booking, field)."""
        res_id = "RSV-ABCB"
        moves = [
            {
                "name": "MV-1",
                "reservation_id": res_id,
                "old_room_id": "R-A",
                "new_room": "R-B",
                "arrival": "2026-09-02",
                "departure": "2026-09-06",
                "creation": "2026-09-02 12:00:00",
            },
            {
                "name": "MV-2",
                "reservation_id": res_id,
                "old_room_id": "R-B",
                "new_room": "R-C",
                "arrival": "2026-09-03",
                "departure": "2026-09-06",
                "creation": "2026-09-03 12:00:00",
            },
            {
                "name": "MV-3",
                "reservation_id": res_id,
                "old_room_id": "R-C",
                "new_room": "R-B",
                "arrival": "2026-09-04",
                "departure": "2026-09-06",
                "creation": "2026-09-04 12:00:00",
            },
        ]
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-A",
                    "reference_name": res_id,
                    "room_id": "R-A",
                    "start": "2026-09-01",
                    "end": "2026-09-06",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-09-01 10:00:00",
                },
                {
                    "name": "BK-B1",
                    "reference_name": res_id,
                    "room_id": "R-B",
                    "start": "2026-09-01",
                    "end": "2026-09-06",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-09-02 12:00:01",
                },
                {
                    "name": "BK-C",
                    "reference_name": res_id,
                    "room_id": "R-C",
                    "start": "2026-09-01",
                    "end": "2026-09-06",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-09-03 12:00:01",
                },
                {
                    "name": "BK-B2",
                    "reference_name": res_id,
                    "room_id": "R-B",
                    "start": "2026-09-01",  # Backdated to arrival
                    "end": "2026-09-06",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-09-04 12:00:01",
                },
            ]
        }

        changes = plan_room_booking_repair(bookings_by_res, moves)

        # No duplicate (name, field) pairs
        keys = [(c["name"], c["field"]) for c in changes]
        self.assertEqual(len(keys), len(set(keys)))

        self.assertEqual(changes, [
            {"name": "BK-A", "reservation_id": res_id, "room_id": "R-A", "field": "end", "old_value": "2026-09-06", "new_value": "2026-09-02", "reason": "mid_stay_truncation"},
            {"name": "BK-B1", "reservation_id": res_id, "room_id": "R-B", "field": "start", "old_value": "2026-09-01", "new_value": "2026-09-02", "reason": "start_date_restoration"},
            {"name": "BK-B1", "reservation_id": res_id, "room_id": "R-B", "field": "end", "old_value": "2026-09-06", "new_value": "2026-09-03", "reason": "mid_stay_truncation"},
            {"name": "BK-C", "reservation_id": res_id, "room_id": "R-C", "field": "start", "old_value": "2026-09-01", "new_value": "2026-09-03", "reason": "start_date_restoration"},
            {"name": "BK-C", "reservation_id": res_id, "room_id": "R-C", "field": "end", "old_value": "2026-09-06", "new_value": "2026-09-04", "reason": "mid_stay_truncation"},
            {"name": "BK-B2", "reservation_id": res_id, "room_id": "R-B", "field": "start", "old_value": "2026-09-01", "new_value": "2026-09-04", "reason": "start_date_restoration"},
        ])
        self.assertEqual(plan_room_booking_repair(bookings_by_res, moves), [])

    def test_case_a_canceled_post_move_booking_does_not_touch_pre_move_booking(self):
        """Case (a): Canceled post-move booking in window satisfies window check; pre-move booking untouched."""
        res_id = "RSV-CASE-A"
        moves = [
            {
                "name": "MV-A-1",
                "reservation_id": res_id,
                "old_room_id": "R-501",
                "new_room": "R-502",
                "arrival": "2026-11-14",
                "departure": "2026-11-16",
                "creation": "2026-11-14 15:00:00",
            }
        ]
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-A-PRE",
                    "reference_name": res_id,
                    "room_id": "R-502",
                    "start": "2026-11-13",
                    "end": "2026-11-16",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-11-12 10:00:00",  # Pre-move booking in new_room
                },
                {
                    "name": "BK-A-POST-CANCELED",
                    "reference_name": res_id,
                    "room_id": "R-502",
                    "start": "2026-11-14",
                    "end": "2026-11-14",
                    "room_availability": "Room Sold",
                    "status": "Canceled",
                    "creation": "2026-11-14 15:00:01",  # In window, Canceled
                },
            ]
        }

        manual_review = []
        changes = plan_room_booking_repair(bookings_by_res, moves, manual_review=manual_review)
        self.assertEqual(changes, [])
        self.assertEqual(manual_review, [])
        self.assertEqual(getdate(bookings_by_res[res_id][0]["start"]), getdate("2026-11-13"))

    def test_case_b_sole_original_booking_or_late_manual_move_excluded_for_manual_review(self):
        """Case (b): No post-move booking in window (sole pre-move / late manual move) emits no changes and flags manual review."""
        res_id = "RSV-CASE-B"
        moves = [
            {
                "name": "MV-B-1",
                "reservation_id": res_id,
                "old_room_id": "R-501",
                "new_room": "R-502",
                "arrival": "2026-11-14",
                "departure": "2026-11-16",
                "creation": "2026-11-14 15:00:00",
            }
        ]
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-B-OLD",
                    "reference_name": res_id,
                    "room_id": "R-501",
                    "start": "2026-11-13",
                    "end": "2026-11-16",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-11-12 10:00:00",
                },
                {
                    "name": "BK-B-PRE-NEW",
                    "reference_name": res_id,
                    "room_id": "R-502",
                    "start": "2026-11-13",  # Pre-move booking in new_room (late manual move / sole original)
                    "end": "2026-11-16",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-11-14 14:30:00",  # Before move_creation
                },
            ]
        }

        manual_review = []
        changes = plan_room_booking_repair(bookings_by_res, moves, manual_review=manual_review)
        self.assertEqual(changes, [])
        self.assertEqual(len(manual_review), 1)
        self.assertEqual(manual_review[0]["reservation_id"], res_id)
        self.assertEqual(manual_review[0]["move_name"], "MV-B-1")
        self.assertEqual([b["name"] for b in manual_review[0]["bookings"]], ["BK-B-OLD", "BK-B-PRE-NEW"])
        self.assertIn("manual review", manual_review[0]["why"])
        # Neither Pass 1 nor Pass 2 mutated any booking
        self.assertEqual(bookings_by_res[res_id][0]["status"], "Finished")
        self.assertEqual(getdate(bookings_by_res[res_id][0]["end"]), getdate("2026-11-16"))
        self.assertEqual(getdate(bookings_by_res[res_id][1]["start"]), getdate("2026-11-13"))

    def test_case_c_second_move_into_same_room_without_post_move_booking_excluded(self):
        """Case (c): Second move into room B with no post-move booking excludes reservation instead of hijacking first move's booking."""
        res_id = "RSV-CASE-C"
        moves = [
            {
                "name": "MV-C-1",
                "reservation_id": res_id,
                "old_room_id": "R-A",
                "new_room": "R-B",
                "arrival": "2026-09-02",
                "departure": "2026-09-06",
                "creation": "2026-09-02 12:00:00",
            },
            {
                "name": "MV-C-2",
                "reservation_id": res_id,
                "old_room_id": "R-C",
                "new_room": "R-B",
                "arrival": "2026-09-04",
                "departure": "2026-09-06",
                "creation": "2026-09-04 12:00:00",  # No booking in R-B at >= T2
            },
        ]
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-C-A",
                    "reference_name": res_id,
                    "room_id": "R-A",
                    "start": "2026-09-01",
                    "end": "2026-09-02",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-09-01 10:00:00",
                },
                {
                    "name": "BK-C-B1",
                    "reference_name": res_id,
                    "room_id": "R-B",
                    "start": "2026-09-02",
                    "end": "2026-09-06",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-09-02 12:00:01",
                },
            ]
        }

        manual_review = []
        changes = plan_room_booking_repair(bookings_by_res, moves, manual_review=manual_review)
        self.assertEqual(changes, [])
        self.assertEqual(len(manual_review), 1)
        self.assertEqual(manual_review[0]["reservation_id"], res_id)
        self.assertEqual(manual_review[0]["move_name"], "MV-C-2")
        self.assertEqual(getdate(bookings_by_res[res_id][1]["start"]), getdate("2026-09-02"))

    def test_mixed_tz_aware_and_naive_creation_and_pass2_none_creation_order(self):
        """Mixed tz-aware/naive creation timestamps must not raise TypeError, and Pass 2 handles creation=None."""
        res_id = "RSV-TZ"
        moves = [
            {
                "name": "MV-TZ",
                "reservation_id": res_id,
                "old_room_id": "R-701",
                "new_room": "R-702",
                "arrival": "2026-11-05",
                "departure": "2026-11-07",
                "creation": "2026-11-05T14:00:00+07:00",  # tz-aware ISO string
            }
        ]
        bookings_by_res = {
            res_id: [
                {
                    "name": "BK-TZ-OLD",
                    "reference_name": res_id,
                    "room_id": "R-701",
                    "start": "2026-11-04",
                    "end": "2026-11-07",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-11-04 10:00:00",  # naive string
                },
                {
                    "name": "BK-TZ-NEW",
                    "reference_name": res_id,
                    "room_id": "R-702",
                    "start": "2026-11-04",
                    "end": "2026-11-07",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": datetime.datetime(2026, 11, 5, 14, 0, 1),  # naive datetime
                },
            ],
            "RSV-PASS2-NONE": [
                {
                    "name": "BK-P2-DATED",
                    "reference_name": "RSV-PASS2-NONE",
                    "room_id": "R-802",
                    "start": "2026-11-05",
                    "end": "2026-11-07",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": "2026-11-05 14:00:00",
                },
                {
                    "name": "BK-P2-NONE",
                    "reference_name": "RSV-PASS2-NONE",
                    "room_id": "R-801",
                    "start": "2026-11-05",
                    "end": "2026-11-07",
                    "room_availability": "Room Sold",
                    "status": "Finished",
                    "creation": None,  # Must sort before dated booking, not as string "None"
                },
            ],
        }

        changes = plan_room_booking_repair(bookings_by_res, moves)
        self.assertEqual(changes, [
            {"name": "BK-TZ-OLD", "reservation_id": res_id, "room_id": "R-701", "field": "end", "old_value": "2026-11-07", "new_value": "2026-11-05", "reason": "mid_stay_truncation"},
            {"name": "BK-TZ-NEW", "reservation_id": res_id, "room_id": "R-702", "field": "start", "old_value": "2026-11-04", "new_value": "2026-11-05", "reason": "start_date_restoration"},
            {"name": "BK-P2-NONE", "reservation_id": "RSV-PASS2-NONE", "room_id": "R-801", "field": "status", "old_value": "Finished", "new_value": "Canceled", "reason": "same_day_cancellation"},
            {"name": "BK-P2-NONE", "reservation_id": "RSV-PASS2-NONE", "room_id": "R-801", "field": "end", "old_value": "2026-11-07", "new_value": "2026-11-05", "reason": "same_day_cancellation"},
        ])
