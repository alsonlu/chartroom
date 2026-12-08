import copy
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chartroom import close, model, server  # noqa: E402
from test_model import load  # noqa: E402

STUB = """#!/usr/bin/env bash
echo "$FM_HOME" > "$STUB_DIR/home"
printf '%s\\n' "$@" > "$STUB_DIR/args"
cat > "$STUB_DIR/stdin"
cat "$STUB_DIR/reply"
exit "$(cat "$STUB_DIR/exit")"
"""
OK = '{"schema":"fm-inbox-note.v1","outcome":"created","id":"n1","request_id":"x","saved":true,"announced":true,"acknowledged":false}'


def note(nid, tid, rid=None, reply=None, at="2026-10-20T10:00:00Z", title="T"):
    return dict(id=nid, at=at, request_id=rid if rid is not None else close.PREFIX + tid + "-abcd1234",
                body=close.note_body(tid, title), reply=reply)


def build(open_ids=(), receipts=None):
    raw = load()
    raw["close_receipts"] = receipts
    return {t["id"]: t for t in model.build(raw)["tasks"]}


class Visibility(unittest.TestCase):
    def test_button_only_for_open_backlog_rows(self):
        tasks = build()
        self.assertTrue(tasks)
        for t in tasks.values():
            st = (t["backlog"] or {}).get("state")
            self.assertEqual(t["can_close"], bool(st) and st != "done", t["id"])
        self.assertTrue(any(t["can_close"] for t in tasks.values()))

    def test_closed_row_has_no_button(self):
        raw = load()
        tid = raw["snapshot"]["tasks"][0]["id"]
        raw["snapshot"]["tasks"][0].setdefault("backlog", {})["state"] = "done"
        t = {x["id"]: x for x in model.build(raw)["tasks"]}[tid]
        self.assertFalse(t["can_close"])

    def test_stood_down_research_task_can_close(self):
        raw = load()
        tid = next(r["id"] for r in raw["snapshot"]["backlog"]["records"] if r.get("kind") == "scout" and r.get("state") != "done")
        raw["reports"] = {tid: "## Verdict\nDone.\n"}
        raw["snapshot"]["tasks"] = [t for t in raw["snapshot"]["tasks"] if t["id"] != tid]
        t = {x["id"]: x for x in model.build(raw)["tasks"]}[tid]
        self.assertTrue(t["stood_down"] and t["can_close"])


class Derivation(unittest.TestCase):
    def test_pending_then_handled_with_reply(self):
        self.assertEqual(close.requests_by_task({"pending": [note("n1", "a")], "handled": []})["a"]["state"], "pending")
        h = close.requests_by_task({"pending": [], "handled": [note("n1", "a", reply=dict(body="blocked: unlanded work", at="x"))]})["a"]
        self.assertEqual((h["state"], h["reply"]["body"]), ("handled", "blocked: unlanded work"))

    def test_pending_wins_over_older_and_newer_handled(self):
        r = close.requests_by_task({"pending": [note("n1", "a", at="2026-10-20T09:00:00Z")], "handled": [note("n2", "a", at="2026-10-20T11:00:00Z")]})
        self.assertEqual(r["a"]["note"], "n1")

    def test_newest_handled_wins(self):
        r = close.requests_by_task({"pending": [], "handled": [note("n1", "a", at="2026-10-20T09:00:00Z"), note("n2", "a", at="2026-10-20T10:00:00Z")]})
        self.assertEqual(r["a"]["note"], "n2")

    def test_ignores_notes_not_sent_by_chartroom(self):
        other = note("n1", "a", rid="")
        other["request_id"] = None
        free = dict(note("n2", "a"), body="please close a")
        self.assertEqual(close.requests_by_task({"pending": [other, free], "handled": []}), {})

    def test_title_with_quotes_and_newlines_round_trips(self):
        n = note("n1", "a", title='Say "hi"\nthere')
        self.assertEqual(list(close.requests_by_task({"pending": [n], "handled": []})), ["a"])

    def test_model_marks_task(self):
        tid = next(t for t, v in build().items() if v["can_close"])
        tasks = build(receipts={"pending": [note("n1", tid)], "handled": []})
        self.assertEqual(tasks[tid]["close_request"]["state"], "pending")
        self.assertIsNone(build(receipts=None)[tid]["close_request"])

    def test_pending_survives_every_rebuild(self):
        tid = next(t for t, v in build().items() if v["can_close"])
        r = {"pending": [note("n1", tid)], "handled": []}
        self.assertEqual([build(receipts=copy.deepcopy(r))[tid]["close_request"]["state"] for _ in range(3)], ["pending"] * 3)


class Route(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        os.makedirs(os.path.join(d, "bin"))
        script = os.path.join(d, "bin", "fm-inbox.sh")
        with open(script, "w") as fh:
            fh.write(STUB)
        os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR)
        os.environ["STUB_DIR"] = d
        self.addCleanup(os.environ.pop, "STUB_DIR", None)
        self.put("reply", OK)
        self.put("exit", "0")
        self.data = model.build(load())
        self.tid = next(t["id"] for t in self.data["tasks"] if t["can_close"])
        self.title = self.data["tasks"][[t["id"] for t in self.data["tasks"]].index(self.tid)]["backlog"].get("title")
        self.closed = next((t["id"] for t in self.data["tasks"] if not t["can_close"]), None)
        outer = self

        class S:
            home, fm_root, data = "/fake/home", d, outer.data
            stales = 0

            def get(self):
                return b"{}", None

            def closable(self):
                return outer.data

            def stale(self):
                S.stales += 1
        self.state = S()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.handler(self.state))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def put(self, name, text):
        with open(os.path.join(self.tmp.name, name), "w") as fh:
            fh.write(text)

    def got(self, name):
        with open(os.path.join(self.tmp.name, name)) as fh:
            return fh.read()

    def post(self, payload, origin="auto", host=None, ctype="application/json", path="/api/close"):
        headers = {"Content-Type": ctype}
        if origin == "auto":
            origin = "http://127.0.0.1:%d" % self.port
        if origin:
            headers["Origin"] = origin
        if host:
            headers["Host"] = host
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), json.dumps(payload).encode(), headers, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            raw = e.read()
            e.close()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {}

    def test_sends_note_through_fm_inbox_with_stable_request_id(self):
        code, out = self.post(dict(task=self.tid, nonce="abcd1234ef"))
        self.assertEqual(code, 200)
        rid = close.PREFIX + self.tid + "-abcd1234ef"
        self.assertEqual(out["request_id"], rid)
        self.assertEqual(self.got("args").split(), ["note", "--request-id", rid, "--json", "-"])
        self.assertEqual(self.got("home").strip(), "/fake/home")
        self.assertEqual(self.got("stdin"), close.note_body(self.tid, self.title))
        self.assertTrue(self.got("stdin").startswith("Close task %s (" % self.tid))
        self.assertEqual(self.state.stales, 1)

    def test_double_click_uses_same_request_id(self):
        self.post(dict(task=self.tid, nonce="abcd1234ef"))
        first = self.got("args")
        self.put("reply", OK.replace("created", "replay"))
        code, out = self.post(dict(task=self.tid, nonce="abcd1234ef"))
        self.assertEqual((code, out["outcome"], self.got("args")), (200, "replay", first))

    def test_unannounced_note_is_accepted_for_retry(self):
        self.put("reply", OK.replace('"announced":true', '"announced":false'))
        self.put("exit", "3")
        code, out = self.post(dict(task=self.tid, nonce="abcd1234ef"))
        self.assertEqual((code, out["announced"]), (202, False))

    def test_fm_inbox_failure_is_a_502(self):
        self.put("reply", "")
        self.put("exit", "1")
        self.assertEqual(self.post(dict(task=self.tid, nonce="abcd1234ef"))[0], 502)

    def test_refuses_cross_origin_and_foreign_host(self):
        for kw in (dict(origin="http://evil.example"), dict(origin=None), dict(host="evil.example"), dict(ctype="text/plain")):
            self.assertEqual(self.post(dict(task=self.tid), **kw)[0], 403, kw)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "args")))

    def test_refuses_unknown_closed_and_malformed(self):
        self.assertEqual(self.post(dict(task="no-such-task"))[0], 409)
        if self.closed:
            self.assertEqual(self.post(dict(task=self.closed))[0], 409)
        self.assertEqual(self.post(dict(task="../x"))[0], 400)
        self.assertEqual(self.post(dict(task=self.tid, nonce="bad nonce!"))[0], 400)
        self.assertEqual(self.post([1])[0], 400)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "args")))

    def test_other_paths_are_not_post_routes(self):
        self.assertEqual(self.post(dict(task=self.tid), path="/api/state")[0], 404)


class DegradedRecollect(unittest.TestCase):
    """The first Close marks the board stale; the next POST used to recollect, and a failed snapshot emptied the task list."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        os.makedirs(os.path.join(d, "bin"))
        script = os.path.join(d, "bin", "fm-inbox.sh")
        with open(script, "w") as fh:
            fh.write(STUB)
        os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR)
        os.environ["STUB_DIR"] = d
        self.addCleanup(os.environ.pop, "STUB_DIR", None)
        for name, text in (("reply", OK), ("exit", "0")):
            with open(os.path.join(d, name), "w") as fh:
                fh.write(text)
        self.collects = 0
        outer = self

        def collect(home, fm_root, store):
            outer.collects += 1
            raw = load()
            raw["sources"] = [dict(name="fm-fleet-snapshot.sh --json", ok=True, error=None)]
            if outer.collects > 1:
                raw["snapshot"] = dict(tasks=[], backlog={})
                raw["sources"] = [dict(name="fm-fleet-snapshot.sh --json", ok=False, error="TimeoutExpired")]
            return model.build(raw)
        real, server.collect = server.collect, collect
        self.addCleanup(setattr, server, "collect", real)
        self.state = server.State("/fake/home", d, None, 4.0, None)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), server.handler(self.state))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def post(self, task):
        req = urllib.request.Request("http://127.0.0.1:%d/api/close" % self.port, json.dumps(dict(task=task, nonce="abcd1234ef" + task.replace("-", ""))).encode(),
                                     {"Content-Type": "application/json", "Origin": "http://127.0.0.1:%d" % self.port}, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status
        except urllib.error.HTTPError as e:
            e.close()
            return e.code

    def test_every_close_lands_when_the_recollect_after_the_first_degrades(self):
        ids = [t["id"] for t in model.build(load())["tasks"] if t["can_close"]][:3]
        self.assertEqual([self.post(t) for t in ids], [200, 200, 200])

    def test_closing_a_task_the_board_never_had_is_still_refused(self):
        self.assertEqual(self.post("no-such-task"), 409)


if __name__ == "__main__":
    unittest.main()
