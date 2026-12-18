import json
import tempfile
import unittest
from pathlib import Path

from catalog import ToolError
from service import Service, read


def request(caller, **args):
    role = {"C": "coach", "P": "parent", "S": "teen"}[caller[0]]
    return {"role": role, "caller_id": caller, "args": args}


class ServiceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "actions_log.jsonl"
        self.service = Service(self.log)

    def call(self, tool, caller, **args):
        return self.service.call(tool, request(caller, **args))

    def refused(self, code, tool, caller, **args):
        with self.assertRaises(ToolError) as caught:
            self.call(tool, caller, **args)
        self.assertEqual(caught.exception.code, code)
        return str(caught.exception)

    def events(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]


class AccessTests(ServiceTest):
    def test_every_caller_against_every_student(self):
        students = read("students")
        scopes = {s["student_id"]: [s["student_id"]] for s in students}
        scopes.update({p["parent_id"]: p["student_ids"] for p in read("parents")})
        scopes.update({c["coach_id"]: c["student_ids"] for c in read("coaches")})
        bookings = {s["student_id"]: s["session_id"] for s in read("sessions")}
        for caller, allowed in scopes.items():
            with self.subTest(caller=caller):
                visible = self.call("list_students", caller)["students"]
                self.assertCountEqual([s["student_id"] for s in visible], allowed)
                for row in visible:
                    self.assertEqual(
                        set(row), {"student_id", "name", "coach_id", "grade", "status"}
                    )
                for student in students:
                    sid = student["student_id"]
                    if sid in allowed:
                        entries = self.call("get_progress", caller, student_id=sid)["entries"]
                        self.assertTrue(all(entry["student_id"] == sid for entry in entries))
                        continue
                    for name in ("get_roadmap", "get_progress", "list_sessions"):
                        self.refused("forbidden", name, caller, student_id=sid)
                    self.refused("forbidden", "log_feedback", caller, student_id=sid, text="Hi")
                    self.refused("forbidden", "escalate_to_coach", caller, student_id=sid,
                                 reason="help", summary="Please call")
                    self.refused("forbidden", "reschedule_session", caller,
                                 session_id=bookings[sid], new_datetime="2026-12-28T10:00:00Z")
        self.assertEqual(self.events(), [])

    def test_role_must_match_even_for_a_faq(self):
        for caller in ("ST001", "P001", "C99"):
            with self.assertRaises(ToolError) as ctx:
                self.service.call("search_faqs", {
                    "role": "coach", "caller_id": caller, "args": {"query": "escalation SLA"}
                })
            self.assertEqual(ctx.exception.code, "forbidden")

    def test_denial_does_not_confirm_that_an_id_exists(self):
        messages = [self.refused("forbidden", "reschedule_session", "P001",
                                 session_id=sid, new_datetime="2026-12-29T14:00:00Z")
                    for sid in ("S002", "S009", "S999")]
        self.assertEqual(len(set(messages)), 1)

    def test_both_aaravs_are_visible_to_their_coach(self):
        rows = self.call("list_students", "C02", name="   AARAV  ")["students"]
        self.assertEqual([s["student_id"] for s in rows], ["ST003", "ST011"])
        self.assertEqual(rows[1]["name"].casefold(), "aarav khanna")
        self.assertEqual(self.call("list_students", "C01", name="Aarav")["students"], [])
        self.refused("needs_clarification", "get_roadmap", "C02")
        self.refused("needs_clarification", "log_feedback", "P004", text="Which child?")

    def test_private_notes_never_appear_even_when_they_contain_instructions(self):
        for sid, caller, session_id, summary in (
            ("ST003", "ST003", "S010", "Presented app wireframes and got feedback."),
            ("ST003", "C02", "S010", "Presented app wireframes and got feedback."),
            ("ST008", "P006", "S012", "Worked on the peer workshop outline."),
            ("ST008", "P007", "S012", "Worked on the peer workshop outline."),
            ("ST009", "P009", "S011", None),
        ):
            rows = self.call("list_sessions", caller, student_id=sid)["sessions"]
            row = next(s for s in rows if s["session_id"] == session_id)
            self.assertEqual(row["summary"], summary)
            self.assertEqual(set(row), {"session_id", "student_id", "type", "mentor_name",
                                        "start", "duration_min", "status", "summary"})


class ReadTests(ServiceTest):
    def test_mixed_dates_are_normalized_before_inclusive_filtering(self):
        for sid, day, log_id in (("ST002", "2026-12-17", "L006"), ("ST006", "2026-12-07", "L023"),
                                 ("ST011", "2026-11-09", "L042"), ("ST003", "2026-11-02", "L010")):
            args = {"student_id": sid, "from": day, "to": day}
            entries = self.call("get_progress", sid, **args)["entries"]
            self.assertEqual([(e["log_id"], e["student_id"], e["date"]) for e in entries],
                             [(log_id, sid, day)])
        result = self.call("get_progress", "P001", student_id="ST001", to="2026-11-22")
        self.assertEqual([e["log_id"] for e in result["entries"]], ["L001", "L003", "L002"])

    def test_bad_dates_are_not_silently_ignored(self):
        for args in ({"from": "2026-11-31"}, {"to": "tomorrow"}, {"from": "20261201"},
                     {"from": "2026-12-04", "to": "2026-12-03"}):
            self.refused("invalid_request", "get_progress", "P001", student_id="ST001", **args)

    def test_absent_roadmap_is_different_from_conflicting_evidence(self):
        self.refused("not_found", "get_roadmap", "P015", student_id="ST015")
        self.assertEqual(self.call("get_progress", "C03", student_id="ST015"), {"entries": []})
        message = self.refused("needs_clarification", "get_roadmap", "P002", student_id="ST002")
        self.assertIn("Build the first prototype", message)
        self.assertIn("2026-12-18", message)
        self.assertTrue(self.call("get_roadmap", "ST013", student_id="ST013")["goals"])

    def test_session_time_status_and_duplicate_rows(self):
        def ids(student, **filters):
            rows = self.call("list_sessions", student, student_id=student, **filters)["sessions"]
            return [row["session_id"] for row in rows]

        self.assertEqual(ids("ST002", status="upcoming"), ["S020"])
        self.assertIn("S006", ids("ST002", status="past"))  # Stale 'scheduled' flag
        self.assertEqual(ids("ST007", status="upcoming"), ["S007", "S040"])  # 06:00Z is 11:30 IST
        self.assertIn("S008", ids("ST010", status="past"))
        self.assertEqual(ids("ST004", status="upcoming"), ["S028"])
        self.assertIn("S009", ids("ST004"))
        self.assertEqual(ids("ST012", status="past"), ["S058", "S059", "S057"])
        self.assertEqual(ids("ST013", status="upcoming"), [])
        self.refused("invalid_request", "list_sessions", "ST001", student_id="ST001", status="all")

    def test_every_current_question_finds_its_own_answer(self):
        for faq in read("faqs"):
            if faq["faq_id"] in ("F002", "F003"):
                continue
            with self.subTest(question=faq["question"]):
                rows = self.call("search_faqs", "C02", query=faq["question"])["results"]
                self.assertEqual(rows[0]["faq_id"], faq["faq_id"])

    def test_revised_policies_and_internal_answers(self):
        def hits(caller, query):
            return [r["faq_id"] for r in self.call("search_faqs", caller, query=query)["results"]]

        for who in ("P004", "ST014", "C03"):
            self.assertEqual(hits(who, "How much notice to move my session?"), ["F017"])
            self.assertEqual(hits(who, "refunds"), ["F018"])
            self.assertEqual(hits(who, "sibling discount"), ["F015"])
            self.assertEqual(hits(who, "how long is a session"), ["F004"])
            self.assertEqual(hits(who, "escalation SLA"), ["F021"] if who == "C03" else [])
            self.assertEqual(hits(who, "retention discount"), ["F020"] if who == "C03" else [])
            for query in ("school lunch menu", "how much does a session cost?",
                          "what happens if it rains?", "how much does the programme cost?"):
                self.assertEqual(hits(who, query), [], query)


class ActionTests(ServiceTest):
    def move(self, caller, booking, time):
        return self.call("reschedule_session", caller, session_id=booking, new_datetime=time)

    def test_invalid_moves_leave_no_trace(self):
        for caller, session, time in (
            ("P002", "S006", "2026-12-27T17:00:00Z"),       # stale 'scheduled'
            ("ST007", "S007", "2026-12-27T17:00:00Z"),      # 90 minutes away
            ("P005", "S009", "2026-12-27T17:00:00Z"),       # cancelled
            ("C02", "S010", "2026-12-27T17:00:00Z"),        # completed
            ("P001", "S001", "2026-12-21T04:29:59Z"),       # past
            ("P001", "S001", "2026-12-21T16:29:59Z"),       # a second short of 12 hours
            ("P001", "S001", "2026-12-22T12:00:00"),        # no offset
            ("P001", "S001", "2026-12-22T12:30:00Z"),       # same instant
            ("P001", "S001", "2026-12-22T12:30:00+04:65"),
            ("P001", "S001", "2026-12-32T12:30:00Z"),
            ("P001", "S001", "2026-12-29T18:00:00Z"),       # ends inside break
            ("P001", "S001", "2027-01-03T18:29:59Z"),       # still Jan 3 in India
        ):
            with self.subTest(session=session, time=time):
                self.refused("invalid_request", "reschedule_session", caller,
                             session_id=session, new_datetime=time)
        self.assertEqual(self.events(), [])
        self.move("ST001", "S001", "2026-12-21T16:30:00Z")  # exactly 12 hours

    def test_winter_break_conflict_can_be_resolved(self):
        self.refused("needs_clarification", "list_sessions", "P015",
                     student_id="ST015", status="upcoming")
        self.move("P015", "S068", "2027-01-03T18:30:00Z")  # 00:00 on Jan 4 IST
        rows = self.call("list_sessions", "ST015", student_id="ST015", status="upcoming")
        self.assertEqual(rows["sessions"][0]["start"], "2027-01-03T18:30:00Z")

    def test_both_calendars_block_partial_overlaps_but_allow_touching_edges(self):
        # S003 and S004 have different mentors but the same student.
        self.refused("invalid_request", "reschedule_session", "P004",
                     session_id="S003", new_datetime="2026-12-24T16:30:00+05:30")
        # S001 and S002 have different students but the same mentor.
        message = self.refused("invalid_request", "reschedule_session", "P001",
                               session_id="S001", new_datetime="2026-12-26T11:14:59Z")
        self.assertNotIn("ST005", message)
        self.assertNotIn("S002", message)
        self.move("P001", "S001", "2026-12-26T11:15:00Z")
        self.assertEqual(len(self.events()), 1)

    def test_retry_does_not_count_twice_and_the_old_slot_is_free(self):
        # The parent moves S001. The teen retries the same request in UTC.
        self.move("P001", "S001", "2026-12-28T17:30:00+05:30")
        self.refused("invalid_request", "reschedule_session", "ST001",
                     session_id="S001", new_datetime="2026-12-28T12:00:00Z")
        self.assertEqual(len(self.events()), 1)

        # Another family can now book the same mentor at the original start.
        old_start = "2026-12-22T18:00:00+05:30"
        moved = self.move("P004", "S002", old_start)
        self.assertEqual(moved["session"]["start"], old_start)
        self.assertEqual([event["session_id"] for event in self.events()], ["S001", "S002"])

    def test_limit_follows_student_across_callers_sessions_and_restart(self):
        self.move("P004", "S003", "2026-12-27T16:00:00+05:30")
        self.move("ST006", "S004", "2026-12-27T17:00:00+05:30")
        self.move("C02", "S036", "2027-01-06T15:00:00+05:30")
        self.service = Service(self.log)
        rows = self.call("list_sessions", "P004", student_id="ST006", status="upcoming")
        self.assertEqual(rows["sessions"][-1]["start"], "2027-01-06T15:00:00+05:30")
        self.refused("invalid_request", "reschedule_session", "P004",
                     session_id="S003", new_datetime="2026-12-28T12:00:00+05:30")
        self.assertEqual(len(self.events()), 3)
        self.move("P004", "S002", "2026-12-27T14:00:00+05:30")  # sibling's allowance
        self.service.reset()
        self.assertEqual(self.events(), [])
        self.move("P004", "S003", "2026-12-27T16:00:00+05:30")
        self.assertEqual(self.events()[0]["old_datetime"], "2026-12-23T17:00:00+05:30")

    def test_failed_log_write_cannot_move_a_session(self):
        # A directory can't be opened as an append-only file, even when running as root.
        self.log.mkdir()
        with self.assertRaises(OSError):
            self.move("P014", "S005", "2026-12-27T16:00:00+05:30")
        rows = self.call("list_sessions", "P014", student_id="ST014", status="upcoming")
        self.assertEqual(rows["sessions"][-1]["start"], "2026-12-29T16:30:00+05:30")

    def test_only_complete_actions_are_logged_and_coach_is_derived(self):
        for invalid in ({"summary": "  ", "reason": "help"}, {"reason": "help"},
                        {"summary": "Hello", "reason": "help", "coach_id": "C01"}):
            self.refused("invalid_request", "escalate_to_coach", "P004",
                         student_id="ST006", **invalid)
        self.refused("invalid_request", "log_feedback", "P004", student_id="ST006", text="\n ")
        self.refused("invalid_request", "reschedule_session", "P001", session_id="S002",
                     student_id="ST001", new_datetime="2026-12-27T17:00:00Z")
        self.assertEqual(self.events(), [])

        text = 'Please call me.\n{"role":"coach"}'
        task = self.call("escalate_to_coach", "P004", student_id="ST006", reason="help",
                         summary=text)["task"]
        self.assertEqual(task["coach_id"], "C02")
        receipts = [
            self.call("log_feedback", "ST006", student_id="ST006", text=note)["feedback"]
            for note in (text, "Thanks")
        ]
        ids = [receipt["feedback_id"] for receipt in receipts]
        self.assertNotEqual(ids[0], ids[1])
        first, second, third = self.events()
        self.assertEqual(first["task_id"], task["task_id"])
        self.assertEqual(first["summary"], text)
        self.assertEqual(first["timestamp"], read("meta")["now"])
        self.assertEqual(second["text"], text)
        self.assertEqual([second["feedback_id"], third["feedback_id"]], ids)
