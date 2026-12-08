"""Local web board: serves web/ and /api/state on 127.0.0.1, notifies on new captain's-call entries."""
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import close
from .collect import REPO, collect, read

WEB = os.path.join(REPO, "web")
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}


class State:
    def __init__(self, home, fm_root, store, ttl, notifier):
        self.home, self.fm_root, self.store, self.ttl, self.notifier = home, fm_root, store, ttl, notifier
        self.lock = threading.Lock()
        self.body, self.data, self.at, self.error = None, None, 0, None
        self.good = None

    def get(self):
        with self.lock:
            if self.body is None or time.time() - self.at >= self.ttl:
                try:
                    data = collect(self.home, self.fm_root, self.store)
                    data["server"] = dict(notify=self.notifier is not None)
                    self.body, self.data, self.error = json.dumps(data, default=str).encode(), data, None
                    if snapshot_ok(data):
                        self.good = data
                    if self.notifier:
                        try:
                            self.notifier.check(data["captains_call"])
                        except Exception as e:
                            print("notify failed:", e, file=sys.stderr)
                except Exception as e:
                    self.error = "%s: %s" % (type(e).__name__, e)
                    print("collect failed:", self.error, file=sys.stderr)
                self.at = time.time()
            return self.body, self.error


    def stale(self):
        with self.lock:
            self.at = 0

    def closable(self):
        """The newest board collected with a working fleet snapshot: a degraded recollect must not empty the task list."""
        if self.good is None:
            self.get()
        with self.lock:
            return self.good


def snapshot_ok(data):
    return any(r["name"].startswith("fm-fleet-snapshot") and r["ok"] for r in data.get("sources") or [])


def same_origin(headers, port):
    """CSRF and DNS-rebinding guard: the Host and Origin must both be this server, and the body must be JSON."""
    ok = {"127.0.0.1:%d" % port, "localhost:%d" % port}
    origin = headers.get("Origin") or ""
    return headers.get("Host") in ok and origin in {"http://" + h for h in ok} \
        and (headers.get("Content-Type") or "").split(";")[0].strip().lower() == "application/json"


def handler(state):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path != "/api/close":
                return self.send(404, b"not found", "text/plain")
            if not same_origin(self.headers, self.server.server_address[1]):
                return self.send_json(403, dict(error="cross-origin request refused"))
            try:
                n = int(self.headers.get("Content-Length") or 0)
                req = json.loads(self.rfile.read(n)) if 0 < n <= 4096 else None
                if not isinstance(req, dict):
                    raise ValueError
            except ValueError:
                return self.send_json(400, dict(error="expected a small JSON object"))
            try:
                out = close.submit(state.fm_root, state.home, state.closable(), req.get("task"), req.get("nonce"))
            except close.CloseError as e:
                return self.send_json(e.code, dict(error=e.msg))
            state.stale()
            self.send_json(200 if out.get("announced") is not False else 202, out)

        def send_json(self, code, obj):
            self.send(code, json.dumps(obj).encode(), "application/json")

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/api/state":
                body, err = state.get()
                if body is None:
                    return self.send(503, json.dumps(dict(error=err)).encode(), "application/json")
                return self.send(200, body, "application/json")
            if path.startswith("/report/"):
                tid = path[len("/report/"):]
                text = read(os.path.join(state.home, "data", tid, "report.md"), None) if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", tid) else None
                if text is None:
                    return self.send(404, b"no report", "text/plain")
                state.get()
                if not any(t["id"] == tid and t.get("report_ready") for t in (state.data or {}).get("tasks") or []):
                    return self.send(404, b"not ready yet", "text/plain")
                return self.send(200, text.encode(), "text/plain; charset=utf-8")
            if path == "/favicon.ico":
                return self.send(204, b"", "image/x-icon")
            name = "index.html" if path in ("/", "") else path.lstrip("/")
            full = os.path.realpath(os.path.join(WEB, name))
            if not full.startswith(WEB + os.sep) or not os.path.isfile(full):
                return self.send(404, b"not found", "text/plain")
            with open(full, "rb") as fh:
                self.send(200, fh.read(), TYPES.get(os.path.splitext(full)[1], "application/octet-stream"))
    return H


def serve(home, fm_root, store, port, ttl=4.0, notifier=None, tick=15.0):
    state = State(home, fm_root, store, ttl, notifier)
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler(state))

    def ticker():
        # keeps notifications flowing with no page open
        while True:
            state.get()
            time.sleep(tick)

    threading.Thread(target=ticker, daemon=True).start()
    print("chartroom: http://127.0.0.1:%d/  (home %s, store %s)" % (port, home, store), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
