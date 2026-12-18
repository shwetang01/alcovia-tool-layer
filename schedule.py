"""Booking rules from F016 (winter break) and F017 (notice and monthly limit)."""

import re
from collections import Counter
from datetime import datetime, timedelta

from catalog import ToolError

NOTICE = timedelta(hours=12)
MONTHLY_LIMIT = 3
TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}"
    r"(:[0-9]{2}(\.[0-9]{1,6})?)?(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def parse_time(value):
    if TIMESTAMP.fullmatch(value):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    raise ToolError("invalid_request", "Give a valid date and time with Z or a UTC offset.")


def public_session(row):
    return {
        "session_id": row["session_id"],
        "student_id": row["student_id"],
        "type": row["type"],
        "mentor_name": row["mentor_name"],
        "start": row["start"],
        "duration_min": row["duration_min"],
        "status": row["status"],
        "summary": row["summary_for_family"] or None,
    }


class Schedule:
    def __init__(self, rows, now):
        self.now = now
        self.sessions = {}
        self.moves = Counter()
        # The November 2026 announcement covers this holiday, with both dates inclusive.
        self.break_start = datetime(2026, 12, 30, tzinfo=now.tzinfo)
        self.break_end = datetime(2027, 1, 4, tzinfo=now.tzinfo)
        for row in rows:
            previous = self.sessions.setdefault(row["session_id"], row.copy())
            if previous != row:
                raise ValueError("Conflicting records for the same session ID")

    def during_break(self, start, end):
        return start < self.break_end and self.break_start < end

    def list_for(self, student_id, status):
        matches = []
        for row in self.sessions.values():
            if row["student_id"] != student_id:
                continue
            start = parse_time(row["start"])
            upcoming = row["status"] == "scheduled" and start > self.now
            if status == "upcoming" and not upcoming:
                continue
            if status == "past" and (start > self.now or row["status"] == "cancelled"):
                continue
            end = start + timedelta(minutes=row["duration_min"])
            if upcoming and self.during_break(start, end):
                raise ToolError(
                    "needs_clarification",
                    f"{row['session_id']} is listed at {row['start']} during winter break. "
                    "Ask the coach to confirm before relying on this time.",
                )
            matches.append(public_session(row))
        return sorted(matches, key=lambda row: parse_time(row["start"]))

    def check_move(self, row, new_datetime):
        old = parse_time(row["start"])
        new = parse_time(new_datetime)
        if row["status"] != "scheduled" or old <= self.now:
            raise ToolError("invalid_request", "Only upcoming scheduled sessions can move.")
        if new == old:
            raise ToolError("invalid_request", "The session is already at that time.")
        if min(old, new) < self.now + NOTICE:
            raise ToolError("invalid_request", "Both times must be at least 12 hours away.")
        if self.moves[row["student_id"]] >= MONTHLY_LIMIT:
            raise ToolError("invalid_request", "This student's monthly move limit is reached.")

        try:
            end = new + timedelta(minutes=row["duration_min"])
        except OverflowError:
            raise ToolError("invalid_request", "The session end is out of range.") from None
        if self.during_break(new, end):
            raise ToolError("invalid_request", "Winter break runs from 30 Dec through 3 Jan IST.")

        for other in self.sessions.values():
            if other is row or other["status"] != "scheduled":
                continue
            if other["student_id"] != row["student_id"] and other["mentor_id"] != row["mentor_id"]:
                continue
            start = parse_time(other["start"])
            # Endpoints can touch. Don't disclose whose calendar caused a clash.
            if new < start + timedelta(minutes=other["duration_min"]) and start < end:
                raise ToolError("invalid_request", "That slot is unavailable. Pick another time.")

    def apply(self, action):
        row = self.sessions[action["session_id"]]
        row["start"] = action["new_datetime"]
        # Count requests in the month they were made, even for moves into January.
        if action["timestamp"][:7] == self.now.isoformat()[:7]:
            self.moves[row["student_id"]] += 1
