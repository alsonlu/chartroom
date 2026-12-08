import datetime as dt
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chartroom import collect, model, portfolio, server  # noqa: E402

HERE = os.path.dirname(__file__)
STORE = os.path.join(HERE, "fixtures", "store")
STARTER_STORE = os.path.join(HERE, "fixtures", "starter-store")


def epoch(day):
    return int(dt.datetime.combine(dt.date.fromisoformat(day), dt.time(12)).timestamp())


NOW = epoch("2026-10-11")


def store():
    return collect.store_files(STORE)


def pf(now=NOW):
    return portfolio.projects(store(), now)


class StoreReading(unittest.TestCase):
    def test_reads_only_portfolio_projects(self):
        s = store()
        self.assertEqual(sorted(s["projects"]), ["alpha", "beta", "gamma"])
        self.assertIsNone(s["projects"]["beta"]["log"])
        self.assertEqual(s["projects"]["gamma"], dict(claude=None, log=None))

    def test_absent_store_raises_for_the_source_row(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(FileNotFoundError):
                collect.store_files(os.path.join(d, "missing"))


class RootParsing(unittest.TestCase):
    def test_portfolio_section_only(self):
        r = portfolio.parse_root(store()["root"])
        self.assertEqual(r["as_of"], "2026-10-01")
        self.assertEqual([p["slug"] for p in r["portfolio"]], ["alpha", "beta", "gamma"])
        a = r["portfolio"][0]
        self.assertEqual((a["goal"], a["as_of"], a["src"]), ("Retire the alpha service", "2026-10-01", "captain"))
        g = r["portfolio"][2]
        self.assertEqual((g["goal"], g["as_of"], g["src"]), ("No project folder yet", None, None))


class HeaderParsing(unittest.TestCase):
    def test_fields_claims_and_sections(self):
        h = portfolio.parse_header(store()["projects"]["alpha"]["claude"])
        self.assertEqual((h["project"], h["slug"], h["status"], h["as_of"], h["src"]), ("Alpha retirement", "alpha", "active", "2026-10-01", "captain"))
        self.assertEqual(h["claims"]["jira"], ["ALP", "OPS-12"])
        self.assertEqual(h["claims"]["repos"], ["o/alpha", "o/shared"])
        self.assertEqual(h["claims"]["keywords"], ["alpha", "widget", "deprecat"])
        self.assertEqual(h["claims"]["people"], ["Pat"])
        self.assertEqual(h["goal"], "Retire the alpha service")
        self.assertEqual(h["end_state"], "Alpha deleted; callers moved to beta")
        self.assertEqual(h["notes"], "Some notes.")

    def test_missing_fields_are_unknown(self):
        h = portfolio.parse_header(store()["projects"]["beta"]["claude"])
        self.assertIsNone(h["as_of"])
        self.assertIsNone(h["src"])
        self.assertEqual(h["claims"]["jira"], [])
        self.assertIsNone(h["claims"]["slack"])
        self.assertIsNone(h["end_state"])
        self.assertIsNone(portfolio.parse_header(None))


class LogParsing(unittest.TestCase):
    def test_entries_and_provenance(self):
        log = portfolio.parse_log(store()["projects"]["alpha"]["log"])
        self.assertEqual([(e["date"], e["kind"]) for e in log], [("2026-09-28", "link"), ("2026-09-30", "decision"), ("2026-10-01", "fact"), ("2026-09-29", "note")])
        self.assertEqual(log[0]["text"], "Strategy doc (draft) for alpha")
        self.assertEqual((log[0]["src"], log[0]["as_of"]), ("https://docs.example/a", "2026-09-28"))
        self.assertEqual(log[1]["text"], "Keep the read path (for now), drop writes")
        self.assertEqual(log[1]["src"], "slack #proj-alpha 2026-09-30 10:14 (Pat)")
        self.assertEqual(log[1]["prov"], ["filed here by hand", "second provenance line"])
        self.assertEqual((log[2]["src"], log[2]["as_of"]), (None, None))

    def test_recent_is_newest_first_by_date(self):
        a = pf()[0]
        self.assertEqual([e["date"] for e in a["recent"]], ["2026-10-01", "2026-09-30", "2026-09-29", "2026-09-28"])
        self.assertEqual((a["log_read"], a["log_count"]), (True, 4))
        self.assertFalse(pf()[1]["log_read"])


class Staleness(unittest.TestCase):
    def test_fourteen_days_is_the_line(self):
        self.assertFalse(pf(epoch("2026-10-15"))[0]["stale"])
        a = pf(epoch("2026-10-16"))[0]
        self.assertEqual((a["age_days"], a["stale"]), (15, True))

    def test_header_as_of_first_then_portfolio_line(self):
        a, b, g = pf()
        self.assertEqual((a["as_of"], a["as_of_from"]), ("2026-10-01", "project header"))
        self.assertEqual((b["as_of"], b["as_of_from"], b["age_days"], b["stale"]), ("2026-09-20", "portfolio line", 21, True))
        self.assertEqual((g["as_of"], g["age_days"], g["stale"], g["header_read"]), (None, None, False, False))
        self.assertEqual(g["title"], "gamma")


class Matching(unittest.TestCase):
    ORIGINS = {"alpha-clone": "git@github.com:O/alpha.git", "beta-clone": "https://github.com/o/beta", "shared": "git@github.com:o/shared.git", "local": None}

    def assign(self, **item):
        return portfolio.assign(item, pf(), self.ORIGINS)

    def test_origin_forms(self):
        self.assertEqual(portfolio.origin_repo("git@github.com:example-org/api.git"), "example-org/api")
        self.assertEqual(portfolio.origin_repo("https://github.com/example-org/board.git"), "example-org/board")
        self.assertIsNone(portfolio.origin_repo(None))

    def test_repo_tier(self):
        m = self.assign(repo="alpha-clone", title="Something unrelated")
        self.assertEqual((m["project"], m["evidence"]), ("alpha", ["repo o/alpha"]))

    def test_keywords_beat_repo(self):
        m = self.assign(repo="beta-clone", title="Alpha widget deprecation")
        self.assertEqual((m["project"], m["evidence"]), ("alpha", ["keyword alpha", "keyword widget", "keyword deprecat"]))

    def test_jira_beats_repo(self):
        m = self.assign(repo="beta-clone", title="Fix it", branch="fm/alp-42-fix")
        self.assertEqual((m["project"], m["evidence"]), ("alpha", ["jira ALP-42"]))

    def test_repo_is_the_fallback_when_no_project_claims_by_jira_or_keyword(self):
        m = self.assign(repo="beta-clone", title="Something unrelated")
        self.assertEqual((m["project"], m["evidence"]), ("beta", ["repo o/beta"]))

    def test_keyword_tie_is_not_broken_by_repo(self):
        m = self.assign(repo="alpha-clone", title="Widget polish")
        self.assertEqual((m["project"], m["tie"]), (None, ["alpha", "beta"]))

    def test_explicit_beats_jira_keyword_and_repo(self):
        m = portfolio.assign(dict(id="t", repo="alpha-clone", title="Alpha widget", branch="fm/alp-1"), pf(), self.ORIGINS, explicit="beta")
        self.assertEqual((m["project"], m["evidence"]), ("beta", ["explicit data/t/portfolio"]))

    def test_jira_tier_from_branch_and_body(self):
        m = self.assign(repo="local", title="Fix it", branch="fm/alp-42-fix")
        self.assertEqual((m["project"], m["evidence"]), ("alpha", ["jira ALP-42"]))
        m = self.assign(repo="local", title="Fix it", body="see OPS-12 and OPS-120")
        self.assertEqual(m["evidence"], ["jira OPS-12"])

    def test_jira_beats_keywords(self):
        m = self.assign(repo="local", title="Beta widget", body="ALP-1")
        self.assertEqual((m["project"], m["evidence"]), ("alpha", ["jira ALP-1", "keyword widget"]))

    def test_keyword_tier_title_only(self):
        m = self.assign(repo="local", title="Deprecate the old thing")
        self.assertEqual((m["project"], m["evidence"]), ("alpha", ["keyword deprecat"]))
        self.assertIsNone(self.assign(repo="local", title="Plain", body="alpha alpha")["project"])

    def test_keyword_is_word_start(self):
        self.assertIsNone(self.assign(repo="local", title="Metabeta rollout")["project"])

    def test_more_keywords_win(self):
        self.assertEqual(self.assign(repo="local", title="Alpha widget")["project"], "alpha")

    def test_keyword_tie_is_unassigned(self):
        m = self.assign(repo="local", title="Widget polish")
        self.assertEqual((m["project"], m["tie"]), (None, ["alpha", "beta"]))
        self.assertEqual(m["evidence"], ["keyword widget", "keyword widget"])

    def test_repo_tie_is_unassigned(self):
        m = self.assign(repo="shared", title="Shared lib bump")
        self.assertEqual((m["project"], m["tie"]), (None, ["alpha", "beta"]))

    def test_no_match(self):
        m = self.assign(repo="local", title="Unrelated")
        self.assertEqual((m["project"], m["evidence"], m["tie"]), (None, [], None))


class ExplicitFile(unittest.TestCase):
    def test_first_line_is_the_slug(self):
        with tempfile.TemporaryDirectory() as d:
            for tid, text in (("a", "beta\nignored\n"), ("b", "\n  alpha  \n"), ("c", "")):
                os.makedirs(os.path.join(d, "data", tid))
                with open(os.path.join(d, "data", tid, "portfolio"), "w") as fh:
                    fh.write(text)
            self.assertEqual(collect.task_portfolios(d), {"a": "beta", "b": "alpha"})


class BoardFrames(unittest.TestCase):
    def raw(self, with_store=True):
        with open(os.path.join(HERE, "fixtures", "fleet.json")) as fh:
            raw = json.load(fh)
        raw["now"] = NOW
        raw["origins"] = {"proj": "git@github.com:o/alpha.git", "lonely": None}
        raw["store"] = store() if with_store else None
        raw["store_path"] = STORE
        return raw

    def test_tabs_are_portfolio_projects_then_unassigned(self):
        out = model.build(self.raw())
        self.assertEqual([p["key"] for p in out["projects"]], ["p-pf-alpha", "p-pf-beta", "p-pf-gamma", "p-none"])
        a, beta, _g, none = out["projects"]
        self.assertIn("sc-work", a["live"])
        self.assertEqual(none["live"], ["reg-ship"])
        self.assertEqual([r["name"] for r in none["repos"]], ["lonely"])
        self.assertEqual((beta["live"], beta["store"]["title"]), ([], "Beta launch"))
        self.assertEqual(a["store"]["goal"], "Retire the alpha service")

    def test_pending_lists_calls_then_parked(self):
        a = model.build(self.raw())["projects"][0]
        self.assertEqual([x["id"] for x in a["pending"]], a["calls"] + a["aged"])
        rev = next(x for x in a["pending"] if x["id"] == "decision:sc-review:sc-review")
        self.assertEqual((rev["title"], rev["parked"], rev["link"]), ("Task sc-review", False, "http://127.0.0.1:4387/session/abc123"))
        self.assertIn("Lavish", rev["question"])
        old = next(x for x in a["pending"] if x["id"] == "old-call")
        self.assertEqual((old["parked"], old["since"] is not None), (True, True))

    def test_pending_is_empty_when_nothing_waits(self):
        out = model.build(self.raw())
        self.assertTrue(all(p["pending"] == [] for p in out["projects"][1:]))

    def test_items_carry_project_and_evidence(self):
        out = model.build(self.raw())
        t = next(t for t in out["tasks"] if t["id"] == "sc-work")
        self.assertEqual((t["portfolio"], t["portfolio_title"], t["project"]), ("alpha", "Alpha retirement", "proj"))
        self.assertEqual(t["match"]["evidence"], ["repo o/alpha"])
        self.assertTrue(all(c["portfolio"] == "alpha" for c in out["captains_call"]))
        self.assertTrue(all(q["portfolio"] == "alpha" for q in out["queued"] + out["landed"] + out["aged_calls"]))

    def test_explicit_portfolio_beats_repo_match(self):
        raw = self.raw()
        raw["portfolios"] = {"sc-work": "beta"}
        out = model.build(raw)
        t = next(t for t in out["tasks"] if t["id"] == "sc-work")
        self.assertEqual((t["portfolio"], t["match"]["evidence"]), ("beta", ["explicit data/sc-work/portfolio"]))
        self.assertIn("sc-work", out["projects"][1]["live"])

    def test_unknown_explicit_slug_falls_back(self):
        raw = self.raw()
        raw["portfolios"] = {"sc-work": "nope"}
        t = next(t for t in model.build(raw)["tasks"] if t["id"] == "sc-work")
        self.assertEqual((t["portfolio"], t["match"]["evidence"]), ("alpha", ["repo o/alpha"]))

    def decision_raw(self, lines, repo="lonely", explicit=None):
        raw = self.raw()
        raw["snapshot"]["backlog"]["records"].append(dict(id="dec", kind="captain", state="queued", repo=repo, title="Decide it", hold_kind="captain",
                                                           hold_bucket="live", hold_reason="Which way?", body_lines=lines))
        raw["portfolios"] = explicit or {}
        return raw

    def dec(self, raw):
        return next(c for c in model.build(raw)["captains_call"] if c["id"].endswith("dec") or c.get("task") == "dec")

    def test_origin_without_explicit_follows_origin_match_over_repo(self):
        raw = self.decision_raw(["Origin: sc-work"], repo="shared")
        self.assertEqual(self.dec(raw)["portfolio"], "alpha")  # repo shared alone ties alpha/beta
        raw = self.decision_raw(["Origin: sc-work"], explicit={"sc-work": "beta"})
        m = self.dec(raw)["match"]
        self.assertEqual((m["project"], m["evidence"]), ("beta", ["origin sc-work -> data/sc-work/portfolio"]))

    def test_origin_with_portfolio_wins_over_repo_match(self):
        raw = self.decision_raw(["Captain hold origin: sc-work"], repo="proj", explicit={"sc-work": "beta"})
        self.assertEqual(self.dec(raw)["portfolio"], "beta")

    def test_decision_explicit_portfolio_wins_over_origin(self):
        raw = self.decision_raw(["Origin: sc-work"], explicit={"sc-work": "beta", "dec": "alpha"})
        m = self.dec(raw)["match"]
        self.assertEqual((m["project"], m["evidence"]), ("alpha", ["explicit data/dec/portfolio"]))

    def test_no_origin_keeps_repo_match(self):
        raw = self.decision_raw(["Captain hold set: 2026-10-15T21:09:09Z"], repo="proj", explicit={"sc-work": "beta"})
        m = self.dec(raw)["match"]
        self.assertEqual((m["project"], m["evidence"]), ("alpha", ["repo o/alpha"]))

    def test_closed_origin_task_uses_its_portfolio_file(self):
        raw = self.decision_raw(["Captain hold origin: closed-one"], repo="proj", explicit={"closed-one": "beta"})
        m = self.dec(raw)["match"]
        self.assertEqual((m["project"], m["evidence"]), ("beta", ["origin closed-one -> data/closed-one/portfolio"]))
        raw = self.decision_raw(["Captain hold origin: closed-one"], repo="proj", explicit={"closed-one": "nosuch"})
        self.assertEqual(self.dec(raw)["portfolio"], "alpha")

    def test_unmatched_origin_falls_back(self):
        raw = self.decision_raw(["Origin: ghost"], repo="proj")
        self.assertEqual(self.dec(raw)["portfolio"], "alpha")

    def test_absent_store_keeps_the_board(self):
        raw = self.raw(with_store=False)
        raw["sources"].append(dict(name="second-brain store (read-only)", ok=False, error="FileNotFoundError: no store"))
        out = model.build(raw)
        self.assertEqual([p["key"] for p in out["projects"]], ["p-none"])
        self.assertEqual(len(out["projects"][0]["live"]), len(out["tasks"]))
        self.assertEqual((out["store"]["read"], out["store"]["error"]), (False, "FileNotFoundError: no store"))


class BoardWithoutAStore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(self.home, "state"))
        with open(os.path.join(HERE, "fixtures", "fleet.json")) as fh:
            self.snapshot = json.load(fh)["snapshot"]
        for name, value in (("fleet_snapshot", self.snapshot), ("inbox_ready", None), ("ps_table", []), ("tmux_windows", []),
                            ("claude_agents", []), ("lavish_sessions", []), ("firstmate_actions", {})):
            patcher = mock.patch.object(collect, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(collect.close, "receipts", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def board(self, store):
        state = server.State(self.home, self.home, store, 0, None)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.handler(state))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with urllib.request.urlopen("http://127.0.0.1:%d/api/state" % srv.server_address[1]) as r:
            self.assertEqual(r.status, 200)
            return json.load(r)

    def assert_all_work_unassigned(self, out):
        self.assertEqual([p["key"] for p in out["projects"]], ["p-none"])
        self.assertEqual(sorted(out["projects"][0]["live"]), sorted(t["id"] for t in self.snapshot["tasks"]))
        self.assertTrue(out["tasks"])

    def test_missing_store_directory(self):
        out = self.board(os.path.join(self.tmp, "no-such-store"))
        self.assert_all_work_unassigned(out)
        self.assertFalse(out["store"]["read"])
        self.assertTrue(out["store"]["error"].startswith("FileNotFoundError: no second-brain store"))

    def test_empty_store_directory(self):
        empty = os.path.join(self.tmp, "empty-store")
        os.makedirs(empty)
        out = self.board(empty)
        self.assert_all_work_unassigned(out)
        self.assertEqual((out["store"]["read"], out["store"]["path"]), (False, empty))
        self.assertTrue(out["store"]["error"].startswith("FileNotFoundError: no second-brain store"))

    def test_fresh_starter_store_with_an_empty_portfolio(self):
        out = self.board(STARTER_STORE)
        self.assert_all_work_unassigned(out)
        self.assertEqual((out["store"]["read"], out["store"]["error"], out["store"]["projects"]), (True, None, []))
        self.assertEqual(out["store"]["as_of"], "2026-10-11")


if __name__ == "__main__":
    unittest.main()
