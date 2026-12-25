# -*- coding: utf-8 -*-
# Copyright (c) 2026, Core Initiative and contributors
# For license information, please see license.txt

from __future__ import unicode_literals
import argparse
import datetime
import sys
import frappe
from frappe.utils import get_datetime, getdate


def _normalize_dt(value):
    """Normalize a creation timestamp (str, naive datetime, or tz-aware datetime) to naive datetime.

    Frappe/MariaDB stores `creation` as naive site-local `datetime(6)`. Stripping `tzinfo`
    on tz-aware inputs prevents `TypeError` when callers mix naive and offset-aware values.
    """
    if not value:
        return None
    dt = get_datetime(value)
    if dt is not None and dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return dt


def _coalesce_changes(changes):
    """Collapse multiple updates to the same (booking_name, field) into a single net change.

    Preserves the original pre-repair `old_value` from the first change and the final
    `new_value` / `reason` from the last change, dropping no-ops where final == original.
    """
    coalesced = []
    index_by_key = {}

    for c in changes:
        key = (c["name"], c["field"])
        if key not in index_by_key:
            index_by_key[key] = len(coalesced)
            coalesced.append(dict(c))
        else:
            existing = coalesced[index_by_key[key]]
            existing["new_value"] = c["new_value"]
            existing["reason"] = c["reason"]

    return [c for c in coalesced if str(c["old_value"]) != str(c["new_value"])]


def plan_room_booking_repair(bookings_by_res, moves, manual_review=None):
    """Pure helper that plans the repairs for room move overlaps.

    Assumes standard `create_move_room_by_reservation` insert order
    (`old_booking.creation <= move.creation <= new_booking.creation`) when both
    timestamps are present. If a move has a `creation` timestamp and `new_room`,
    but no `Inn Room Booking` of any status (including `Canceled`) exists for
    `new_room` in `[move.creation, next_move.creation)`, the entire reservation
    is excluded from automatic changes and appended to `manual_review` (if
    provided) for manual inspection rather than guessing a pre-move booking.

    Returns a deduplicated list of change dictionaries (at most one per `(name, field)`):
    [{
        'name': booking_name,
        'reservation_id': res_id,
        'room_id': room_id,
        'field': 'end' | 'start' | 'status',
        'old_value': ...,
        'new_value': ...,
        'reason': 'mid_stay_truncation' | 'same_day_cancellation' | 'start_date_restoration'
    }]
    """
    changes = []
    processed_bookings = set()
    excluded_reservations = set()

    # Group moves per reservation in deterministic chronological order so we can
    # upper-bound `new_room` matching by the next move's creation timestamp.
    moves_by_res = {}
    for idx, move in enumerate(moves):
        res_id = move.get("reservation_id")
        moves_by_res.setdefault(res_id, []).append((idx, move))

    for res_id in moves_by_res:
        moves_by_res[res_id].sort(
            key=lambda item: (
                _normalize_dt(item[1].get("creation")) or datetime.datetime.min,
                str(item[1].get("name") or ""),
                item[0],
            )
        )

    # Pre-check: detect late-manual-move / missing-post-move-booking reservations
    # and exclude them from ALL automatic changes (both Pass 1 and Pass 2).
    for res_id in sorted(moves_by_res.keys(), key=lambda x: str(x or "")):
        res_moves = [m for _, m in moves_by_res[res_id]]
        res_bookings = bookings_by_res.get(res_id, [])

        for move_idx, move in enumerate(res_moves):
            new_room = move.get("new_room")
            move_creation = _normalize_dt(move.get("creation"))
            if not new_room or move_creation is None:
                continue

            next_move_creation = (
                _normalize_dt(res_moves[move_idx + 1].get("creation"))
                if move_idx + 1 < len(res_moves)
                else None
            )

            # Check ALL bookings in `new_room` regardless of status (Canceled included).
            # A booking without a `creation` timestamp counts as matching so legacy/partial
            # fixtures without booking timestamps are not falsely excluded.
            has_booking_in_window = False
            for b in res_bookings:
                if b.get("room_id") != new_room:
                    continue
                b_creation = _normalize_dt(b.get("creation"))
                if b_creation is None:
                    has_booking_in_window = True
                    break
                if b_creation >= move_creation and (
                    next_move_creation is None or b_creation < next_move_creation
                ):
                    has_booking_in_window = True
                    break

            if not has_booking_in_window:
                excluded_reservations.add(res_id)
                if manual_review is not None:
                    window_end = str(next_move_creation) if next_move_creation else "inf"
                    manual_review.append({
                        "reservation_id": res_id,
                        "move_name": move.get("name"),
                        "old_room_id": move.get("old_room_id"),
                        "new_room": new_room,
                        "move_creation": str(move.get("creation")),
                        "bookings": [
                            {
                                "name": b.get("name"),
                                "room_id": b.get("room_id"),
                                "start": str(b.get("start")),
                                "end": str(b.get("end")),
                                "status": b.get("status"),
                                "creation": str(b.get("creation")),
                            }
                            for b in res_bookings
                        ],
                        "why": (
                            "No Inn Room Booking (any status, Canceled included) found for "
                            "new_room {0} in creation window [{1}, {2}); excluded from automatic "
                            "repair for manual review (possible late-recorded manual move)."
                        ).format(new_room, move_creation, window_end),
                    })
                break

    # Pass 1: Correlate with historical Inn Move Room records
    for res_id in sorted(moves_by_res.keys(), key=lambda x: str(x or "")):
        if res_id in excluded_reservations:
            continue

        res_moves = [m for _, m in moves_by_res[res_id]]
        res_bookings = bookings_by_res.get(res_id, [])

        for move_idx, move in enumerate(res_moves):
            old_room = move.get("old_room_id")
            new_room = move.get("new_room")
            move_date_raw = move.get("arrival") or move.get("creation")
            if not move_date_raw:
                continue
            move_date = getdate(move_date_raw)
            move_creation = _normalize_dt(move.get("creation"))
            next_move_creation = (
                _normalize_dt(res_moves[move_idx + 1].get("creation"))
                if move_idx + 1 < len(res_moves)
                else None
            )

            # Check old room bookings (only segments that existed at or before the move;
            # prevents an earlier A->B move from canceling/truncating a later B->A booking).
            for b in res_bookings:
                if b.get("room_id") == old_room and b.get("status") != "Canceled":
                    b_creation = _normalize_dt(b.get("creation"))
                    if move_creation and b_creation and b_creation > move_creation:
                        continue
                    b_start = getdate(b.get("start"))
                    b_end = getdate(b.get("end"))

                    if b_start <= move_date < b_end:
                        if move_date == b_start:
                            # Same-day move: guest spent 0 nights in old room
                            if b.get("status") != "Canceled":
                                changes.append({
                                    "name": b.get("name"),
                                    "reservation_id": res_id,
                                    "room_id": old_room,
                                    "field": "status",
                                    "old_value": b.get("status"),
                                    "new_value": "Canceled",
                                    "reason": "same_day_cancellation",
                                })
                                b["status"] = "Canceled"
                            if b_end != move_date:
                                changes.append({
                                    "name": b.get("name"),
                                    "reservation_id": res_id,
                                    "room_id": old_room,
                                    "field": "end",
                                    "old_value": str(b_end),
                                    "new_value": str(move_date),
                                    "reason": "same_day_cancellation",
                                })
                                b["end"] = move_date
                        else:
                            # Mid-stay move: truncate end to move_date
                            if b.get("status") != "Finished":
                                changes.append({
                                    "name": b.get("name"),
                                    "reservation_id": res_id,
                                    "room_id": old_room,
                                    "field": "status",
                                    "old_value": b.get("status"),
                                    "new_value": "Finished",
                                    "reason": "mid_stay_truncation",
                                })
                                b["status"] = "Finished"
                            if b_end != move_date:
                                changes.append({
                                    "name": b.get("name"),
                                    "reservation_id": res_id,
                                    "room_id": old_room,
                                    "field": "end",
                                    "old_value": str(b_end),
                                    "new_value": str(move_date),
                                    "reason": "mid_stay_truncation",
                                })
                                b["end"] = move_date

                        processed_bookings.add(b.get("name"))

            # Check new room bookings (restore start date if backdated to reservation arrival).
            # Match only bookings in `new_room` created in `[move_creation, next_move_creation)`
            # so neither an earlier stay in `new_room` (A->B->A) nor a later re-entry into
            # `new_room` (A->B->C->B) is matched by this move.
            for b in res_bookings:
                if b.get("room_id") == new_room and b.get("status") != "Canceled":
                    b_creation = _normalize_dt(b.get("creation"))
                    if move_creation and b_creation:
                        if b_creation < move_creation:
                            continue
                        if next_move_creation and b_creation >= next_move_creation:
                            continue
                    b_start = getdate(b.get("start"))
                    b_end = getdate(b.get("end")) if b.get("end") else None
                    if b_start < move_date and (b_end is None or move_date <= b_end):
                        changes.append({
                            "name": b.get("name"),
                            "reservation_id": res_id,
                            "room_id": new_room,
                            "field": "start",
                            "old_value": str(b_start),
                            "new_value": str(move_date),
                            "reason": "start_date_restoration",
                        })
                        b["start"] = move_date
                        processed_bookings.add(b.get("name"))

    # Pass 2: Secondary sweep for any remaining multi-segment overlaps
    for res_id in sorted(bookings_by_res.keys(), key=lambda x: str(x or "")):
        if res_id in excluded_reservations:
            continue

        res_bookings = bookings_by_res[res_id]
        active_segments = [
            b for b in res_bookings
            if b.get("room_availability") == "Room Sold" and b.get("status") in ("Stayed", "Finished")
        ]
        if len(active_segments) <= 1:
            continue

        # Sort segments chronologically with deterministic name tiebreaker
        active_segments.sort(
            key=lambda x: (
                getdate(x.get("start")),
                _normalize_dt(x.get("creation")) or datetime.datetime.min,
                str(x.get("name") or ""),
            )
        )

        for i in range(len(active_segments) - 1):
            cur = active_segments[i]
            nxt = active_segments[i + 1]

            cur_start = getdate(cur.get("start"))
            cur_end = getdate(cur.get("end"))
            nxt_start = getdate(nxt.get("start"))

            if cur_end > nxt_start:
                if cur_start == nxt_start:
                    # Same-day overlap: cancel earlier segment
                    if cur.get("status") != "Canceled":
                        changes.append({
                            "name": cur.get("name"),
                            "reservation_id": res_id,
                            "room_id": cur.get("room_id"),
                            "field": "status",
                            "old_value": cur.get("status"),
                            "new_value": "Canceled",
                            "reason": "same_day_cancellation",
                        })
                        cur["status"] = "Canceled"
                    if cur_end != cur_start:
                        changes.append({
                            "name": cur.get("name"),
                            "reservation_id": res_id,
                            "room_id": cur.get("room_id"),
                            "field": "end",
                            "old_value": str(cur_end),
                            "new_value": str(cur_start),
                            "reason": "same_day_cancellation",
                        })
                        cur["end"] = cur_start
                else:
                    # Mid-stay overlap: truncate cur_end to nxt_start
                    if cur_end != nxt_start:
                        changes.append({
                            "name": cur.get("name"),
                            "reservation_id": res_id,
                            "room_id": cur.get("room_id"),
                            "field": "end",
                            "old_value": str(cur_end),
                            "new_value": str(nxt_start),
                            "reason": "mid_stay_truncation",
                        })
                        cur["end"] = nxt_start

    return _coalesce_changes(changes)


def execute(dry_run=False):
    """Repair historical overlapping room move bookings.

    Can be run via:
    - bench migrate (dry_run=False)
    - bench execute inn.patches.v1_2.fix_overlapping_room_move_bookings.execute --kwargs '{"dry_run": True}'
    """
    if isinstance(dry_run, str):
        dry_run = dry_run.lower() in ("true", "1", "yes")

    print("\n" + "=" * 80)
    print("Repair Overlapping Room Move Bookings (dry_run={0})".format(dry_run))
    print("=" * 80)

    # 1. Fetch all Inn Move Room records
    moves = frappe.db.sql("""
        SELECT name, reservation_id, old_room_id, new_room, arrival, departure, creation
        FROM `tabInn Move Room`
        ORDER BY creation ASC, name ASC
    """, as_dict=True)

    print("Found {0} Inn Move Room records to analyze.".format(len(moves)))

    # 2. Fetch all Room Bookings for reservations that have moves or multiple segments
    bookings_raw = frappe.db.sql("""
        SELECT name, reference_name, room_id, start, end, room_availability, status, creation
        FROM `tabInn Room Booking`
        WHERE reference_type = 'Inn Reservation'
        ORDER BY start ASC, creation ASC, name ASC
    """, as_dict=True)

    bookings_by_res = {}
    for b in bookings_raw:
        res_id = b.get("reference_name")
        if res_id:
            bookings_by_res.setdefault(res_id, []).append(b)

    # 3. Plan repairs
    manual_review = []
    changes = plan_room_booking_repair(bookings_by_res, moves, manual_review=manual_review)

    print("Identified {0} booking updates needed across {1} distinct reservations.".format(
        len(changes),
        len(set(c["reservation_id"] for c in changes))
    ))

    if manual_review:
        print("\nExcluded {0} reservation(s) for manual review:".format(len(manual_review)))
        for item in manual_review:
            print("  - {0} (move {1} {2}->{3} at {4}): {5}".format(
                item["reservation_id"],
                item["move_name"],
                item["old_room_id"],
                item["new_room"],
                item["move_creation"],
                item["why"],
            ))
            for b in item["bookings"]:
                print("      booking {0}: room={1} {2}..{3} status={4} creation={5}".format(
                    b["name"], b["room_id"], b["start"], b["end"], b["status"], b["creation"]
                ))

    if not changes:
        print("No overlapping room bookings found. Database is clean.")
        return {
            "dry_run": dry_run,
            "changes_count": 0,
            "changes": [],
            "manual_review": manual_review,
        }

    # Print summary table
    print("\n{:<15} {:<12} {:<10} {:<8} {:<15} {:<15} {:<22}".format(
        "Booking", "Reservation", "Room", "Field", "Old Value", "New Value", "Reason"
    ))
    print("-" * 100)
    for c in changes:
        print("{:<15} {:<12} {:<10} {:<8} {:<15} {:<15} {:<22}".format(
            c["name"], c["reservation_id"], c["room_id"], c["field"],
            str(c["old_value"]), str(c["new_value"]), c["reason"]
        ))
    print("-" * 100)

    if dry_run:
        print("\n[DRY RUN] No changes were written to the database.")
        frappe.db.rollback()
    else:
        print("\nApplying updates to `tabInn Room Booking`...")
        for c in changes:
            frappe.db.sql("""
                UPDATE `tabInn Room Booking`
                SET `{0}` = %s
                WHERE name = %s
            """.format(c["field"]), (c["new_value"], c["name"]))

        frappe.db.commit()
        print("Successfully committed {0} updates.".format(len(changes)))

    return {
        "dry_run": dry_run,
        "changes_count": len(changes),
        "changes": changes,
        "manual_review": manual_review,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Repair overlapping room move bookings.")
    parser.add_argument("--dry-run", action="store_true", default=False, help="Inspect changes without committing")
    args = parser.parse_args()

    execute(dry_run=args.dry_run)
