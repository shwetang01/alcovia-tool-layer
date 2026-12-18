import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock

from catalog import TOOLS, ToolError
from service import Service

MAX_BODY = 64 * 1024


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def reply(self, body, status=200):
        payload = json.dumps(body).encode("utf-8")
        self.send_response_only(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def error(self, code, message, status=200):
        self.reply({"ok": False, "error": {"code": code, "message": message}}, status)

    def do_GET(self):
        if self.path == "/tools":
            self.reply([{"name": name, **spec} for name, spec in TOOLS.items()])
        else:
            self.error("not_found", "Unknown endpoint.", 404)

    def read_body(self):
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(lengths) > 1:
            raise ValueError
        size = int(lengths[0]) if lengths else 0
        if size < 0:
            raise ValueError
        if size == 0 and self.path == "/reset":
            return {}
        # Closing with unread bytes can reset the connection before the client gets the error.
        # Read at most one byte past the limit, regardless of the advertised length.
        payload = self.rfile.read(min(size, MAX_BODY + 1))
        if size > MAX_BODY or len(payload) != size:
            raise ValueError
        return json.loads(payload.decode("utf-8"), object_pairs_hook=unique_keys)

    def do_POST(self):
        try:
            body = self.read_body()
        except (ValueError, RecursionError, TimeoutError):
            self.error("invalid_request", "Send valid JSON up to 64 KiB with unique keys.", 400)
            return

        try:
            # No other request can book the same slot between the check and the write.
            with self.server.lock:
                if self.path == "/reset":
                    if body != {}:
                        raise ToolError("invalid_request", "Reset takes no arguments.")
                    self.server.service.reset()
                    data = {}
                elif self.path.startswith("/tools/"):
                    data = self.server.service.call(self.path.removeprefix("/tools/"), body)
                else:
                    raise ToolError("not_found", "Unknown endpoint.")
        except ToolError as exc:
            self.error(exc.code, str(exc))
        except OSError:
            self.error("invalid_request", "Could not save the change. Check storage.", 500)
        else:
            self.reply({"ok": True, "data": data})


class Server(ThreadingHTTPServer):
    def __init__(self, address, service):
        self.service = service
        self.lock = Lock()
        super().__init__(address, Handler)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    with Server(("127.0.0.1", port), Service()) as server:
        print(f"Serving on http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
