import json
import re
from datetime import date, datetime
from pathlib import Path
from uuid import uuid4

from catalog import TOOLS, ToolError, validate_args
from faqs import current_faqs, search
from schedule import Schedule, parse_time, public_session

ROOT = Path(__file__).resolve().parent


def read(name):
    return json.loads((ROOT / "data" / f"{name}.json").read_text(encoding="utf-8"))


def build_rosters():
    parents = {p["parent_id"]: p["student_ids"] for p in read("parents")}
    coaches = {c["coach_id"]: c["student_ids"] for c in read("coaches")}
    rosters = {}
    for row in read("students"):
        sid = row["student_id"]
        student = {key: row[key] for key in ("student_id", "name", "grade", "coach_id", "status")}
        student["name"] = " ".join(student["name"].split())
        rosters["teen", sid] = {sid: student}
        # Require both ends of each relationship to agree.
        for parent in row["parent_ids"]:
            if sid in parents.get(parent, []):
                rosters.setdefault(("parent", parent), {})[sid] = student
        coach = student["coach_id"]
        if sid in coaches.get(coach, []):
            rosters.setdefault(("coach", coach), {})[sid] = student
    return rosters


def load_progress():
    by_student = {}
    for row in read("progress_logs"):
        sid = row["student_id"].strip().upper()
        day = row["date"]
        if "/" in day:
            day = datetime.strptime(day, "%d/%m/%Y").date().isoformat()
        entry = {"student_id": sid, "date": day, "log_id": row["log_id"], "text": row["text"]}
        by_student.setdefault(sid, []).append(entry)
    for entries in by_student.values():
        entries.sort(key=lambda row: row["date"])
    return by_student


def date_bound(value):
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            date.fromisoformat(value)
            return value
        except ValueError:
            pass
    raise ToolError("invalid_request", "Use a valid calendar date in YYYY-MM-DD format.")


def progress_in_range(entries, args):
    first = date_bound(args["from"]) if "from" in args else date.min.isoformat()
    last = date_bound(args["to"]) if "to" in args else date.max.isoformat()
    if first > last:
        raise ToolError("invalid_request", "The start date must be on or before the end date.")
    return [entry for entry in entries if first <= entry["date"] <= last]


def checked_roadmap(roadmap, entries):
    if roadmap is None:
        raise ToolError("not_found", "This student has no roadmap on file.")
    # L057 names the exact milestone. Don't infer a status from unrelated free text.
    done = {
        m["title"]
        for goal in roadmap["goals"]
        for m in goal["milestones"]
        if m["status"] == "done"
    }
    for entry in entries:
        pending = re.match(r"^'(.+)' is still pending\b", entry["text"])
        if entry["date"] > roadmap["updated_at"] and pending and pending[1] in done:
            raise ToolError(
                "needs_clarification",
                f"The roadmap marks '{pending[1]}' done, but the {entry['date']} note says "
                "it is still pending. Ask the coach to confirm its status.",
            )
    return roadmap


def denied():
    return ToolError("forbidden", "Access denied. Use only IDs available to this caller.")


def make_task(student, reason):
    return {
        "task_id": f"T-{uuid4().hex}",
        "student_id": student["student_id"],
        "coach_id": student["coach_id"],
        "reason": reason,
    }


class Service:
    def __init__(self, log_path=ROOT / "actions_log.jsonl"):
        self.now = parse_time(read("meta")["now"])
        self.rosters = build_rosters()
        self.progress = load_progress()
        self.roadmaps = {r["student_id"]: r for r in read("roadmaps")}
        self.faqs = current_faqs(read("faqs"))
        self.schedule = Schedule(read("sessions"), self.now)
        self.log_path = log_path
        if self.log_path.exists():
            self.replay_moves()

    def replay_moves(self):
        with self.log_path.open(encoding="utf-8") as log:
            for line in log:
                event = json.loads(line)
                if event["tool"] == "reschedule_session":
                    self.schedule.apply(event)

    def reset(self):
        original = Schedule(read("sessions"), self.now)
        self.log_path.write_text("", encoding="utf-8")
        self.schedule = original

    def caller_roster(self, body):
        if not isinstance(body, dict) or body.keys() != {"role", "caller_id", "args"}:
            raise ToolError("invalid_request", "Provide role, caller_id and args.")
        role, caller = body["role"], body["caller_id"]
        if role not in ("teen", "parent", "coach") or not isinstance(caller, str):
            raise ToolError("invalid_request", "Supply a valid role and caller ID.")
        roster = self.rosters.get((role, caller))
        if not roster:
            raise denied()
        return roster

    def call(self, name, body):
        if name not in TOOLS:
            raise ToolError("not_found", "Unknown tool. See GET /tools.")
        roster = self.caller_roster(body)
        args = body["args"]
        validate_args(name, args)

        if name == "list_students":
            term = " ".join(args.get("name", "").casefold().split())
            return {"students": [s for s in roster.values() if term in s["name"].casefold()]}
        if name == "search_faqs":
            return {"results": search(self.faqs, body["role"], args["query"])}

        # Resolve the owner from the booking itself, before checking any booking details.
        if name == "reschedule_session":
            session = self.schedule.sessions.get(args["session_id"])
            if session is None:
                raise denied()
            sid = session["student_id"]
        else:
            sid = args["student_id"]
        if sid not in roster:
            raise denied()

        if name == "get_roadmap":
            return checked_roadmap(self.roadmaps.get(sid), self.progress.get(sid, []))
        if name == "get_progress":
            return {"entries": progress_in_range(self.progress.get(sid, []), args)}
        if name == "list_sessions":
            return {"sessions": self.schedule.list_for(sid, args.get("status"))}

        event = {
            "timestamp": self.now.isoformat(),
            "tool": name,
            "role": body["role"],
            "caller_id": body["caller_id"],
            "student_id": sid,
            **args,
        }
        if name == "reschedule_session":
            if roster[sid]["status"] != "active":
                raise ToolError("invalid_request", "This student's programme is paused.")
            self.schedule.check_move(session, args["new_datetime"])
            self.append({**event, "old_datetime": session["start"]})
            self.schedule.apply(event)
            return {"session": public_session(session)}

        if name == "escalate_to_coach":
            coach = roster[sid]["coach_id"]
            if sid not in self.rosters.get(("coach", coach), {}):
                raise ToolError("needs_clarification", "Confirm the assigned coach first.")
            task = make_task(roster[sid], args["reason"])
            self.append({**event, **task})
            return {"task": task}

        if name == "log_feedback":
            feedback = {"feedback_id": f"FB-{uuid4().hex}", "student_id": sid}
            self.append({**event, **feedback})
            return {"feedback": feedback}

    def append(self, event):
        # Write first. If the log can't be opened the booking must stay where it was.
        with self.log_path.open("a", encoding="utf-8") as log:
            log.write(json.dumps(event) + "\n")
