import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread

from server import Server
from service import Service, read


class HttpTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "actions_log.jsonl"
        self.server = Server(("127.0.0.1", 0), Service(self.log))
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None):
        conn = HTTPConnection(*self.server.server_address, timeout=4)
        if isinstance(body, dict):
            body = json.dumps(body)
        try:
            conn.request(method, path, body, {"Content-Type": "application/json"})
            response = conn.getresponse()
            self.assertEqual(response.getheader("Content-Type"), "application/json")
            return json.loads(response.read())
        finally:
            conn.close()

    def test_discovery_matches_the_calls(self):
        tools = self.request("GET", "/tools")
        expected = {row["tool"]: row["request"]["args"] for row in read("sample_calls")}
        self.assertCountEqual([t["name"] for t in tools], expected)
        for tool in tools:
            with self.subTest(name=tool["name"]):
                self.assertTrue(tool["description"])
                params = tool["parameters"]
                self.assertEqual(params["type"], "object")
                self.assertFalse(params["additionalProperties"])
                self.assertLessEqual(set(params["required"]), expected[tool["name"]].keys())
                self.assertLessEqual(expected[tool["name"]].keys(), params["properties"].keys())
                for field in params["properties"].values():
                    self.assertTrue(field["description"])

    def test_all_sample_calls_over_http(self):
        for sample in read("sample_calls"):
            with self.subTest(tool=sample["tool"]):
                actual = self.request("POST", "/tools/" + sample["tool"], sample["request"])
                expected = sample["response"]
                for key in ("task", "feedback"):
                    if key in expected["data"]:
                        id_field = key + "_id"
                        self.assertTrue(actual["data"][key].pop(id_field))
                        expected["data"][key].pop(id_field)
                self.assertEqual(actual, expected)
        self.assertEqual(len(self.log.read_text().splitlines()), 3)

    def test_malformed_and_ambiguous_requests_have_json_errors(self):
        for body in (b"{", b"\xff", b"[]", b'{"role":"teen","role":"coach"}',
                     {"role": "teen", "caller_id": "ST001", "args": None}):
            response = self.request("POST", "/tools/list_students", body)
            self.assertFalse(response["ok"])
            self.assertEqual(response["error"]["code"], "invalid_request")
        response = self.request("POST", "/tools/reset", {})
        self.assertEqual(response["error"]["code"], "not_found")
        self.assertFalse(self.log.exists())

    def test_body_size_limit_is_inclusive(self):
        body = b'{"role":"teen","caller_id":"ST001","args":{}}'
        at_limit = body.ljust(65536, b" ")
        self.assertTrue(self.request("POST", "/tools/list_students", at_limit)["ok"])
        response = self.request("POST", "/tools/list_students", at_limit + b" ")
        self.assertEqual(response["error"]["code"], "invalid_request")

    def test_two_families_cannot_book_the_same_mentor_at_once(self):
        slot = "2026-12-28T17:30:00+05:30"

        def move(pair):
            caller, session = pair
            request = {
                "role": "parent", "caller_id": caller,
                "args": {"session_id": session, "new_datetime": slot},
            }
            return self.request("POST", "/tools/reschedule_session", request)

        def teen_bookings(student):
            listing = self.request("POST", "/tools/list_sessions", {
                "role": "teen", "caller_id": student,
                "args": {"student_id": student, "status": "upcoming"},
            })
            return {row["session_id"]: row["start"] for row in listing["data"]["sessions"]}

        # S001 and S002 share M01. Only one can take the new slot.
        before = {**teen_bookings("ST001"), **teen_bookings("ST005")}
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(move, [("P001", "S001"), ("P004", "S002")]))
        self.assertCountEqual([result["ok"] for result in results], [True, False])
        winner = next(r["data"]["session"]["session_id"] for r in results if r["ok"])
        self.assertEqual(json.loads(self.log.read_text())["session_id"], winner)
        after = {**teen_bookings("ST001"), **teen_bookings("ST005")}
        self.assertEqual(after, {**before, winner: slot})

        self.assertTrue(self.request("POST", "/reset")["ok"])
        self.assertEqual(self.log.read_bytes(), b"")
        self.assertEqual({**teen_bookings("ST001"), **teen_bookings("ST005")}, before)
