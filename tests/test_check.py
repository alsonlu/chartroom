import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chartroom import check  # noqa: E402

HOME = "/h"
GOOD = dict(
    home=HOME,
    sources=[dict(name="a", ok=True, error=None)],
    tasks=[dict(id="t1", stage="s", stage_name="S", who="captain", window="w", reviews=[dict(url="u")])],
    captains_call=[dict(id="c1", title="T", project="p")],
    landed=[dict(id="l1", title="L")], queued=[dict(id="q1", title="Q")],
)
REQUIRED = [
    {"type": "commit", "ref": "main", "subject": "fix: keep the local change"},
    {"type": "marker", "file": "bin/fm-lib.sh", "text": "local marker"},
]
RAW = dict(home=HOME, lavish=[dict(file="/h/.lavish/a.html", status="open")])
ROW = '  /h/.lavish/a.html,open,"http://127.0.0.1:4387/session/aa",0,none\n'


def bad(**kw):
    o = copy.deepcopy(GOOD)
    o.update(kw)
    return o


class LiveChecks(unittest.TestCase):
    def test_good(self):
        for r in (check.check_sources(GOOD), check.check_tasks(GOOD), check.check_review_links(GOOD, RAW),
                  check.check_captains_call(GOOD), check.check_backlog(GOOD)):
            self.assertEqual(r[0], "PASS", r)

    def test_failing_source_named(self):
        r = check.check_sources(bad(sources=[dict(name="lavish-axi", ok=False, error="boom")]))
        self.assertEqual(r[0], "FAIL")
        self.assertIn("lavish-axi: boom", r[2])

    def test_task_missing_who(self):
        t = dict(GOOD["tasks"][0], who=None)
        r = check.check_tasks(bad(tasks=[t]))
        self.assertEqual((r[0], "t1" in r[2]), ("FAIL", True))

    def test_missing_review_links(self):
        t = dict(GOOD["tasks"][0], reviews=[])
        self.assertEqual(check.check_review_links(bad(tasks=[t]), RAW)[0], "FAIL")

    def test_no_open_sessions_skips(self):
        raw = dict(RAW, lavish=[dict(file="/h/x.html", status="ended"), dict(file="/elsewhere/y.html", status="open")])
        t = dict(GOOD["tasks"][0], reviews=[])
        self.assertEqual(check.check_review_links(bad(tasks=[t]), raw)[0], "SKIP")

    def test_captains_call_entry_without_project(self):
        self.assertEqual(check.check_captains_call(bad(captains_call=[dict(id="c", title="T")]))[0], "FAIL")

    def test_backlog_unparsed(self):
        self.assertEqual(check.check_backlog(bad(landed=None))[0], "FAIL")

    def test_store_source_is_left_to_the_store_check(self):
        out = bad(sources=GOOD["sources"] + [dict(name="second-brain store (read-only)", ok=False, error="FileNotFoundError: no store")])
        self.assertEqual(check.check_sources(out)[0], "PASS")

    def test_store_read_absent_and_broken(self):
        read = bad(store=dict(path="/s", read=True, error=None, projects=[dict(slug="a")]))
        self.assertEqual(check.check_store(read)[:2], ("PASS", "second-brain store"))
        absent = bad(store=dict(path="/s", read=False, error="FileNotFoundError: no second-brain store at /s (no CLAUDE.md)", projects=[]))
        self.assertEqual(check.check_store(absent)[0], "SKIP")
        broken = bad(store=dict(path="/s", read=False, error="PermissionError: denied", projects=[]))
        self.assertEqual(check.check_store(broken), ("FAIL", "second-brain store", "PermissionError: denied"))


class Formats(unittest.TestCase):
    def test_current_format(self):
        r = check.check_lavish_format("sessions[1]{file,status,url,pending_prompts,listener}:\n" + ROW)
        self.assertEqual(r[0], "PASS")

    def test_drifted_row(self):
        r = check.check_lavish_format("sessions[1]{file,status,url,pending_prompts,listener,age}:\n" + ROW.rstrip() + ",5m\n")
        self.assertEqual(r[0], "FAIL")
        r = check.check_lavish_format("sessions[1]{file,status,url,pending_prompts}:\n  /h/a.html,open,http://x/session/aa,0\n")
        self.assertEqual(r[0], "FAIL")

    def test_no_header(self):
        self.assertEqual(check.check_lavish_format("nothing")[0], "FAIL")

    def test_crew_state_without_state_line(self):
        out = dict(tasks=[dict(id="t1", window="w")])
        self.assertEqual(check.check_crew_state("/x", HOME, out, lambda *a, **k: (0, "oops"))[0], "FAIL")
        self.assertEqual(check.check_crew_state("/x", HOME, out, lambda *a, **k: (0, "state: working · source: pane"))[0], "PASS")

    def test_receipts_exit(self):
        self.assertEqual(check.check_receipts("/x", HOME, lambda *a, **k: (1, "nope"))[0], "FAIL")


def git(root, *a):
    subprocess.run(["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)


class ForkAndSuites(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        git(self.root, "init", "-b", "main")
        os.makedirs(os.path.join(self.root, "bin"))
        with open(os.path.join(self.root, "bin", "fm-lib.sh"), "w") as f:
            f.write("echo local marker\n")
        git(self.root, "add", ".")
        git(self.root, "commit", "-m", REQUIRED[0]["subject"])

    def tearDown(self):
        self.tmp.cleanup()

    def test_fork_present(self):
        self.assertEqual([r[0] for r in check.fork_checks(self.root, REQUIRED)], ["PASS", "PASS"])

    def test_missing_local_commit(self):
        git(self.root, "commit", "--amend", "-m", "something else")
        self.assertEqual([r[0] for r in check.fork_checks(self.root, REQUIRED)], ["FAIL", "PASS"])

    def test_missing_marker(self):
        with open(os.path.join(self.root, "bin", "fm-lib.sh"), "w") as f:
            f.write("echo other\n")
        self.assertEqual([r[0] for r in check.fork_checks(self.root, REQUIRED)], ["PASS", "FAIL"])

    def run_all(self, **kw):
        with mock.patch.object(check, "live_checks", return_value=[("PASS", "live", "ok")]), \
                mock.patch.object(check, "suite_checks", return_value=[("PASS", "suites", "ok")]):
            return check.run_all(HOME, self.root, None, **kw)

    def test_default_check_is_live_collection_and_suites_only(self):
        git(self.root, "commit", "--amend", "-m", "something else")
        self.assertEqual([r[1] for r in self.run_all()], ["live", "suites"])

    def test_fork_config_adds_its_items(self):
        path = os.path.join(self.root, "fork.json")
        with open(path, "w") as f:
            json.dump(REQUIRED, f)
        self.assertEqual([r[0] for r in self.run_all(fork_config=path)], ["PASS", "PASS", "PASS", "PASS"])

    def test_suites_skip_and_fail(self):
        calls = []

        def runner(args, timeout, env=None, cwd=None):
            calls.append(args)
            return 1, "red"

        res = check.suite_checks(self.root, "/nonexistent", True, 5, runner)
        self.assertEqual([r[0] for r in res], ["FAIL", "SKIP", "SKIP"])
        self.assertIn("no test-*.sh under /nonexistent", res[1][2])
        res = check.suite_checks(self.root, None, True, 5, runner)
        self.assertEqual((res[1][0], res[1][2]), ("SKIP", "skipped: no --second-brain-tests directory given"))

    def test_report_exit_code(self):
        out = []
        self.assertEqual(check.report([("PASS", "a", "ok"), ("SKIP", "b", "s")], out.append), 0)
        self.assertEqual(check.report([("PASS", "a", "ok"), ("FAIL", "b", "x")], out.append), 1)
        self.assertEqual(out[-1], "1 passed, 1 failed, 0 skipped")


if __name__ == "__main__":
    unittest.main()
