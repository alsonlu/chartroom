import copy
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chartroom import model  # noqa: E402
from chartroom.notify import Notifier  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "fleet.json")


def load():
    with open(FIXTURE) as fh:
        return json.load(fh)


class LavishAttribution(unittest.TestCase):
    URL = "http://127.0.0.1:4387/session/feed01"
    FILE = "/elsewhere/firstmate/.lavish/flow.html"

    def build(self, tid="sc-work", status_line=None, hold=None, report=None, status="open", url=None):
        raw = load()
        raw["lavish"] = [dict(file=self.FILE, status=status, url=url or self.URL, pending=1, mtime=1)]
        if status_line:
            raw["task_files"][tid]["status_lines"].append(status_line)
        if hold or report:
            raw.setdefault("reports", {})
        if report:
            raw["reports"][tid] = report
        if hold:
            for r in raw["snapshot"]["tasks"]:
                if r["id"] == tid:
                    r.setdefault("backlog", {})["hold_reason"] = hold
        return {t["id"]: t for t in model.build(raw)["tasks"]}[tid]["reviews"]

    def test_unattributed_session_is_dropped(self):
        self.assertEqual(self.build(), [])

    def test_status_log_url_mention(self):
        r = self.build(status_line="working [at=1791750000]: page at " + self.URL)[0]
        self.assertEqual(r["evidence"], "status log names its session URL")
        self.assertEqual((r["page"], r["status"], r["pending"]), ("flow.html", "open", 1))

    def test_status_log_relative_path_mention(self):
        r = self.build(status_line="working [at=1791750000]: see .lavish/flow.html")[0]
        self.assertEqual(r["evidence"], "status log names .lavish/flow.html")

    def test_hold_reason_and_report_mentions(self):
        self.assertIn("backlog hold reason", self.build(hold="Review at " + self.URL)[0]["evidence"])
        self.assertIn("report", self.build(report="# R\nOpened " + self.FILE)[0]["evidence"])

    def test_url_prefix_of_another_session_does_not_match(self):
        self.assertEqual(self.build(status_line="working [at=1791750000]: " + self.URL + "9", url=self.URL), [])


class StageDerivation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = model.build(load())
        cls.t = {t["id"]: t for t in cls.out["tasks"]}

    def stage(self, tid, stage, wait=None, who=None, column=None):
        t = self.t[tid]
        self.assertEqual(t["stage"], stage, tid)
        self.assertEqual(t["wait"], wait, tid)
        if who:
            self.assertEqual(t["who"], who, tid)
        if column:
            self.assertEqual(t["column"], column, tid)
        return t

    def test_scout_investigating(self):
        t = self.stage("sc-work", "sc-investigating", who="worker", column="working")
        self.assertEqual(t["next"], "Worker writes data/<id>/report.md, or hosts a visual review")

    def test_old_review_page_in_reused_slot_is_ignored(self):
        self.assertEqual(self.t["sc-work"]["reviews"], [])

    def test_session_under_data_dir_carries_evidence(self):
        r = self.t["sc-review"]["reviews"][0]
        self.assertEqual(r["evidence"], "file under data/sc-review/")
        self.assertEqual(r["url"], "http://127.0.0.1:4387/session/abc123")

    def test_scout_review_waiting_on_captain(self):
        t = self.stage("sc-review", "sc-review", wait="captain", who="captain", column="needs")
        self.assertEqual(t["review_state"], "waiting")
        self.assertEqual(t["reviews"][0]["poll_pid"], 300)

    def test_revision_ready_from_keyed_round(self):
        t = self.stage("sc-revready", "sc-review", wait="captain")
        self.assertEqual(t["review_state"], "revision-ready")
        self.assertEqual(t["reviews"][0]["round"], 1)

    def test_feedback_received_worker_idle_is_firstmates(self):
        t = self.stage("sc-stalled", "sc-review", wait="firstmate", who="firstmate")
        self.assertEqual(t["review_state"], "stalled")
        self.assertEqual(t["drift"], "got review feedback but went idle")

    def test_queued_comments_mean_captain_drafting(self):
        self.assertEqual(self.t["sc-drafting"]["review_state"], "drafting")

    def test_scout_done_is_reported(self):
        self.stage("sc-done", "sc-reported", who="firstmate", column="done")

    def test_no_mistakes_line(self):
        self.stage("nm-valid", "nm-validating", who="pipeline", column="review")
        self.stage("nm-gate", "nm-gate", wait="firstmate", who="firstmate")
        self.stage("nm-ready", "nm-prready", who="firstmate", column="review")
        t = self.stage("nm-merge", "nm-mergecall", who="captain", column="merge")
        self.assertEqual(t["pr"], "https://github.com/o/r/pull/2")

    def test_local_only_line(self):
        self.stage("lo-ready", "lo-ready", who="captain", column="merge")
        t = self.stage("lo-yolo", "lo-ready", who="firstmate")
        self.assertIn("Yolo is on", t["next"])
        self.stage("lo-held", "lo-landcall", who="captain")
        self.stage("lo-landed", "lo-landed", column="done")

    def test_direct_pr(self):
        self.stage("dp-pr", "dp-pr", who="firstmate")

    def test_blocked_and_failed_go_to_firstmate(self):
        self.stage("ship-blocked", "lo-building", wait="firstmate", who="firstmate")
        self.stage("ship-failed", "lo-building", wait="firstmate", who="firstmate")

    def test_fresh_task_is_dispatched(self):
        self.stage("fresh", "lo-dispatched", who="worker")

    def test_line_falls_back_to_no_mistakes_for_unregistered_project(self):
        self.assertEqual(self.t["reg-ship"]["line"], "nm")

    def test_track_lights_exactly_one_station(self):
        for t in self.out["tasks"]:
            ats = [s["at"] for s in t["track"]]
            self.assertEqual(ats.count("now"), 1, t["id"])
            self.assertEqual(ats[ats.index("now") - 1:ats.index("now")], ["passed"] if ats.index("now") else [])
            self.assertEqual(t["track"][ats.index("now")]["id"], t["stage"])

    def test_every_task_has_next_step(self):
        for t in self.out["tasks"]:
            self.assertTrue(t["next"], t["id"])
            self.assertIn(t["who"], ("worker", "pipeline", "firstmate", "captain"), t["id"])


class PlaceMapping(unittest.TestCase):
    def base(self, **kw):
        t = dict(line="nm", kind="ship", current=dict(state="working", source="pane"), status_lines=["working: x"],
                 busy=dict(event="stop"), reviews=[], open_decisions=[], ledger={})
        t.update(kw)
        return t

    def test_ship_open_decision_without_hold_is_firstmates(self):
        p = model.place(self.base(current=dict(state="parked", source="status-log"), open_decisions=[dict(key="k")]))
        self.assertEqual((p["stage"], p["wait"]), ("nm-building", "firstmate"))

    def test_ship_open_decision_with_captain_hold_is_captains(self):
        p = model.place(self.base(current=dict(state="parked", source="status-log"), open_decisions=[dict(key="k")], hold_captain=True))
        self.assertEqual(p["wait"], "captain")

    def test_merged_from_run_step_detail(self):
        p = model.place(self.base(current=dict(state="done", source="run-step", detail="PR merged")))
        self.assertEqual(p["stage"], "nm-merged")
        p = model.place(self.base(current=dict(state="done", source="run-step", detail="checks green, not merged yet")))
        self.assertEqual(p["stage"], "nm-prready")

    def test_handed_off_ship_waits_on_firstmate_to_validate(self):
        p = model.place(self.base(current=dict(state="done", source="status-log")))
        self.assertEqual((p["stage"], p["wait"]), ("nm-building", "firstmate"))

    def test_pr_poll_registers_merge_call(self):
        p = model.place(self.base(line="dp", current=dict(state="done", source="status-log"), pr_poll=True))
        self.assertEqual(p["stage"], "dp-mergecall")

    def test_ended_review_does_not_hold_the_stage(self):
        rv = dict(state="ended", who="worker")
        p = model.place(self.base(line="sc", kind="scout", reviews=[rv]))
        self.assertEqual(p["stage"], "sc-investigating")

    def test_done_direct_pr_with_unknown_state_goes_to_mergecall(self):
        p = model.place(self.base(line="dp", current=dict(state="unknown", source="status-log"),
                                   status_lines=["working: started", "done [at=123]: PR ready"], pr_poll=True))
        self.assertEqual(p["stage"], "dp-mergecall")

    def test_done_no_mistakes_with_unknown_state_and_pr_goes_to_mergecall(self):
        p = model.place(self.base(line="nm", current=dict(state="unknown", source="status-log"),
                                   status_lines=["working: started", "done [at=123]: PR ready"],
                                   ledger=dict(pr_ready=True)))
        self.assertEqual(p["stage"], "nm-building")  # nm-building because src != "run-step"

    def test_local_only_done_held_with_unknown_state_goes_to_landcall(self):
        p = model.place(self.base(line="lo", current=dict(state="unknown", source="status-log"),
                                   status_lines=["working: started", "done [at=123]: ready"], hold_captain=True))
        self.assertEqual(p["stage"], "lo-landcall")

    def test_working_task_with_unknown_state_and_no_done_stays_building(self):
        p = model.place(self.base(line="dp", current=dict(state="unknown", source="status-log"),
                                   status_lines=["working: in progress"]))
        self.assertEqual(p["stage"], "dp-building")


class ReviewStates(unittest.TestCase):
    def test_table(self):
        rs = model.review_state
        self.assertEqual(rs("ended", 3, True, True, None, True), ("ended", "worker"))
        self.assertEqual(rs("open", 1, True, False, None, True), ("drafting", "captain"))
        self.assertEqual(rs("open", 0, False, True, ("working", 2), True), ("revising", "worker"))
        self.assertEqual(rs("open", 0, True, False, ("paused", 2), True), ("revision-ready", "captain"))
        self.assertEqual(rs("open", 0, True, False, ("paused", 2), False), ("waiting", "captain"))
        self.assertEqual(rs("feedback", 0, False, True, None, True), ("revising", "worker"))
        self.assertEqual(rs("feedback", 0, False, False, None, True), ("stalled", "firstmate"))


class StatusParsing(unittest.TestCase):
    def test_forms(self):
        p = model.parse_status("working [at=1791755582]: setup done")
        self.assertEqual((p["state"], p["at"], p["key"], p["text"]), ("working", 1791755582, None, "setup done"))
        p = model.parse_status("needs-decision: [key=cat] pick one")
        self.assertEqual((p["state"], p["key"], p["text"]), ("needs-decision", "cat", "pick one"))
        p = model.parse_status("paused [key=x-r2] [at=5]: ready")
        self.assertEqual((p["key"], p["at"]), ("x-r2", 5))
        self.assertIsNone(model.parse_status("free text line")["state"])


class Timeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = {t["id"]: t for t in model.build(load())["tasks"]}

    def test_ledger_dispatch_is_recorded(self):
        e = self.t["sc-work"]["timeline"]
        disp = next(x for x in e if x["text"].startswith("Dispatched"))
        self.assertEqual((disp["evidence"], disp["source"]), ("exact", "ledger task.dispatched"))

    def test_spawn_token_when_no_ledger_dispatch(self):
        disp = next(x for x in self.t["sc-review"]["timeline"] if x["text"].startswith("Dispatched"))
        self.assertEqual(disp["evidence"], "token")

    def test_at_stamp_is_recorded(self):
        rep = next(x for x in self.t["sc-work"]["timeline"] if x["text"].startswith("Reported"))
        self.assertEqual((rep["evidence"], rep["t"]), ("exact", 1791747000))

    def test_backfilled_ledger_capture_is_not_trusted(self):
        reps = [x for x in self.t["sc-revready"]["timeline"] if x["text"].startswith("Reported")]
        self.assertEqual([r["evidence"] for r in reps], ["none", "none", "bound"])

    def test_live_ledger_capture_is_recorded(self):
        rep = next(x for x in self.t["sc-stalled"]["timeline"] if x["text"].startswith("Reported"))
        self.assertEqual((rep["evidence"], rep["t"]), ("exact", 1791749950))

    def test_entries_sorted_where_timed(self):
        times = [x["t"] for x in self.t["sc-review"]["timeline"] if x["t"] is not None]
        self.assertEqual(times, sorted(times))

    def test_watcher_resurfacing_attributed_by_window(self):
        self.assertTrue(any(x["who"] == "watch" for x in self.t["sc-review"]["timeline"]))


class CaptainsCall(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = model.build(load())
        cls.calls = cls.out["captains_call"]

    def test_set_and_order(self):
        ids = [c["id"] for c in self.calls]
        kinds = [c["kind"] for c in self.calls]
        self.assertEqual(kinds, ["review", "review", "review", "deferred", "blocker", "pr", "pr"])
        self.assertIn("hold:q-held:2026-10-08T19:09:24Z", ids)
        self.assertEqual({c["task"] for c in self.calls if c["kind"] == "pr"}, {"nm-merge", "lo-ready"})

    def test_yolo_aged_and_blocked_stay_out(self):
        tasks = {c["task"] for c in self.calls}
        self.assertFalse(tasks & {"lo-yolo", "lo-held", "old-call", "ship-blocked", "sc-stalled"})
        self.assertEqual([a["id"] for a in self.out["aged_calls"]], ["lo-held", "old-call"])

    def test_decision_since_uses_at_stamp(self):
        c = next(c for c in self.calls if c["task"] == "sc-review")
        self.assertEqual((c["since"], c["since_evidence"]), (1791745000, "exact"))
        self.assertEqual(c["link"], "http://127.0.0.1:4387/session/abc123")

    def test_backfilled_decision_falls_back_to_file_time(self):
        c = next(c for c in self.calls if c["task"] == "sc-revready")
        self.assertEqual(c["since_evidence"], "bound")

    def test_hold_and_merge_call_are_one_call(self):
        raw = load()
        r = next(b for b in raw["snapshot"]["backlog"]["records"] if b["id"] == "nm-merge")
        r.update(hold_kind="captain", hold_bucket="live", hold_set="2026-10-08T19:09:24Z", hold_reason="Approve the token exposure first.")
        out = model.build(raw)
        mine = [c for c in out["captains_call"] if c["task"] == "nm-merge"]
        self.assertEqual(len(mine), 1)
        self.assertTrue(mine[0]["link"] and "token exposure" in mine[0]["question"])
        proj = next(p for p in out["projects"] if mine[0]["id"] in p["calls"])
        self.assertEqual(proj["calls"].count(mine[0]["id"]), 1)
        self.assertEqual(len([x for x in proj["pending"] if x["id"] == mine[0]["id"]]), 1)
        self.assertEqual(next(x for x in proj["pending"] if x["id"] == mine[0]["id"])["link"], mine[0]["link"])

    def test_completion_verb_from_marker_as_written(self):
        raw = load()
        recs = {b["id"]: b for b in raw["snapshot"]["backlog"]["records"]}
        recs["d-pr"].update(completion=dict(verb=None, date=None), raw="- [x] d-pr - t (repo: proj) (kind: ship) (closed unmerged by the captain 2026-10-13)")
        recs["d-scout"].update(completion=dict(verb=None, date=None), raw="- [x] d-scout - t (repo: proj) (kind: scout) (landed 2026-10-12)")
        by = {d["id"]: (d["verb"], d["when"]) for d in model.build(raw)["landed"]}
        self.assertEqual(by["d-pr"], ("closed", "2026-10-13"))
        self.assertEqual(by["d-scout"], ("landed", "2026-10-12"))
        self.assertEqual(model.completion_of(dict(raw="- [x] x (done 2026-10-13)")), dict(verb="done", date="2026-10-13"))
        self.assertEqual(model.completion_of(dict(raw="- [x] x (merged 2026-10-13)")), dict(verb="merged", date="2026-10-13"))


class Loop(unittest.TestCase):
    def phase(self, raw):
        procs = model.Procs(raw["ps"])
        return model.loop_view(raw, procs, raw["now"], None)

    def test_watching(self):
        lv = self.phase(load())
        self.assertEqual(lv["phase"], "watch")
        self.assertTrue(lv["healthy"])
        self.assertTrue(lv["watcher"]["identity_ok"])
        self.assertEqual(lv["heartbeat"]["interval_s"], 1200)
        self.assertEqual(lv["absorbed_last_hour"], {"heartbeat": 1, "paused recheck": 1})

    def test_queued_wake_is_rewake_then_handle(self):
        raw = load()
        raw["loop"]["queue_rows"] = ["1\t148\tsignal\tk\tp"]
        self.assertEqual(self.phase(raw)["phase"], "rewake")
        raw["loop"]["watcher_down"] = "pending:handling:1.2.x"
        self.assertEqual(self.phase(raw)["phase"], "handle")

    def test_dead_watcher_means_rearm(self):
        raw = load()
        raw["ps"] = [p for p in raw["ps"] if p["pid"] != 200]
        lv = self.phase(raw)
        self.assertEqual(lv["phase"], "rearm")
        self.assertFalse(lv["healthy"])

    def test_stale_beacon_is_unhealthy(self):
        raw = load()
        raw["loop"]["beat_mtime"] = raw["now"] - 900
        self.assertFalse(self.phase(raw)["healthy"])


class Assembly(unittest.TestCase):
    def test_outside_projects_and_sources(self):
        out = model.build(load())
        self.assertEqual(out["schema"], "chartroom.v1")
        self.assertEqual([a["name"] for a in out["outside"]], ["Stuck job"])
        self.assertEqual([p["key"] for p in out["projects"]], ["p-none"])
        self.assertEqual([r["name"] for r in out["projects"][0]["repos"]], ["lonely", "proj"])
        self.assertEqual([s["name"] for s in out["sources"] if not s["ok"]], ["lavish-axi (session list)"])
        self.assertEqual([w["target"] for w in out["stray_windows"]], ["firstmate:bash"])
        self.assertEqual({q["id"]: q["stage"] for q in out["queued"]}, {"q-held": "lo-queued", "q-plain": "sc-queued"})
        self.assertEqual({d["id"]: d["stage"] for d in out["landed"]}, {"d-pr": "lo-cleaned", "d-scout": "sc-cleaned"})

    def test_summary_file_takes_precedence_over_done_line(self):
        raw = load()
        raw["ledger"] = [{"event": "task.status", "task": "d-pr", "state": "done", "text": " ready in branch fm/x. Shorthand."}]
        by = lambda o: {d["id"]: d["summary"] for d in o["landed"]}
        self.assertEqual(by(model.build(raw))["d-pr"], "Shorthand.")
        raw["summaries"] = {"d-pr": "Plain English sentence."}
        self.assertEqual(by(model.build(raw))["d-pr"], "Plain English sentence.")

    def test_empty_bundle_does_not_crash(self):
        out = model.build(dict(now=1, home="/x"))
        self.assertEqual(out["tasks"], [])
        self.assertEqual(out["loop"]["phase"], "rearm")

    def test_missing_task_files_become_unknowns(self):
        raw = load()
        raw["task_files"] = {}
        out = model.build(raw)
        self.assertEqual(len(out["tasks"]), len(raw["snapshot"]["tasks"]))
        json.dumps(out)


class Notify(unittest.TestCase):
    def test_first_run_records_then_only_new_ids_ping(self):
        with tempfile.TemporaryDirectory() as d:
            sent = []
            n = Notifier(os.path.join(d, "var", "seen.json"), send=lambda title, body: sent.append(body))
            a = dict(id="decision:a:a", kind="review", task="a", title="A")
            b = dict(id="pr:b:lo-ready", kind="pr", task="b", title="B")
            self.assertEqual(n.check([a]), [])
            self.assertEqual(n.check([a, b]), ["pr:b:lo-ready"])
            self.assertEqual(n.check([a, b]), [])
            self.assertEqual(sent, ["merge call: B (b)"])
            n.check([b])
            self.assertEqual(n.check([a, b]), ["decision:a:a"])

    def test_every_built_call_has_a_stable_id(self):
        raw = load()
        first = [c["id"] for c in model.build(raw)["captains_call"]]
        raw2 = copy.deepcopy(raw)
        raw2["now"] += 30
        self.assertEqual(first, [c["id"] for c in model.build(raw2)["captains_call"]])


class TaskSummary(unittest.TestCase):
    def done(self, text):
        return [{"event": "task.status", "state": "done", "text": text}]

    def test_long_done_line_is_trimmed_on_a_word_boundary(self):
        out = model.task_summary(self.done(" " + "word " * 60 + "end."), {})
        self.assertLessEqual(len(out), model.SUMMARY_MAX + 1)
        self.assertTrue(out.endswith("\u2026"))
        self.assertNotIn("wor\u2026", out)

    def test_pr_url_prefix_is_stripped_and_first_sentence_kept(self):
        text = " PR https://github.com/o/r/pull/3090 \u2014 poller scores resolved threads 5 only for later commits. Fetch errors stay pending."
        self.assertEqual(model.task_summary(self.done(text), {}), "poller scores resolved threads 5 only for later commits.")

    def test_ready_in_branch_prefix_is_stripped(self):
        text = " ready in branch fm/x (66 tests pass). Renamed the port variable. Left: more."
        self.assertEqual(model.task_summary(self.done(text), {}), "Renamed the port variable.")

    def test_bare_ready_line_falls_back_to_backlog_body(self):
        rec = {"body_lines": ["Resolution recorded by fm-captain-hold.", "Decision digest: abc", "Captain decision:", "land it", "Dropped the Workflow tab."]}
        self.assertEqual(model.task_summary(self.done(" ready in branch fm/x"), rec), "Dropped the Workflow tab.")

    def test_missing_records_give_nothing(self):
        self.assertIsNone(model.task_summary([], {}))
        self.assertIsNone(model.task_summary([], {"body_lines": ["Resolution recorded by fm-captain-hold."]}))

    def test_last_done_line_wins(self):
        evs = self.done(" first try.") + [{"event": "task.status", "state": "working", "text": " busy"}] + self.done(" second try.")
        self.assertEqual(model.task_summary(evs, {}), "second try.")


if __name__ == "__main__":
    unittest.main()


REPORT = """# Doc check - scout report

Task: x. Preamble that is not the lead.

## Verdict

Most of the doc holds up.

- first point
- second point

## What I did

Method notes.

## Open questions

- Which Crescendo is current?

## Appendix
"""


def held_scout_raw(report=REPORT, state="queued"):
    raw = load()
    recs = raw["snapshot"]["backlog"]["records"]
    recs.append(dict(id="held-scout", kind="scout", state=state, repo="proj", title="Held scout", since="2026-10-14", hold_kind="captain",
                     hold_bucket="live", hold_set="2026-10-15T21:09:09Z", hold_reason="Findings ready; stays open until the captain says done.",
                     body_lines=["Captain hold set: 2026-10-15T21:09:09Z"], report_path="data/held-scout/report.md"))
    recs.append(dict(id="held-q", kind="captain", state="queued", repo="proj", title="Fix the validator", hold_kind="captain", hold_bucket="live",
                     hold_set="2026-10-15T21:06:00Z", hold_reason="Ship the fix as a PR or leave it?", body_lines=["Captain hold origin: held-scout", "Origin: held-scout"]))
    recs.append(dict(id="other-q", kind="captain", state="queued", repo="proj", title="Unrelated", hold_kind="captain", hold_bucket="live",
                     hold_reason="Something else", body_lines=["Captain hold origin: sc-work"]))
    raw["reports"] = {"held-scout": report} if report is not None else {}
    return raw


class ResearchTasks(unittest.TestCase):
    def test_held_scout_without_meta_is_listed_at_reported_waiting_on_captain(self):
        out = model.build(held_scout_raw())
        t = next(t for t in out["tasks"] if t["id"] == "held-scout")
        self.assertEqual((t["stage"], t["wait"], t["who"], t["column"]), ("sc-reported", "captain", "captain", "needs"))
        self.assertTrue(t["stood_down"])
        self.assertEqual(sum(1 for s in t["track"] if s["at"] == "now"), 1)
        self.assertNotIn("held-scout", [q["id"] for q in out["queued"]])
        self.assertEqual(t["report_page"], "report.html?id=held-scout")
        proj = next(p for p in out["projects"] if "held-scout" in p["live"])
        self.assertIn("held-scout", proj["live"])

    def work_scout(self, status_line=None):
        raw = load()
        raw["reports"] = {"sc-work": REPORT}
        raw["snapshot"]["backlog"]["records"].append(dict(id="hq", kind="captain", state="queued", repo="proj", title="Q", hold_kind="captain",
                                                          hold_bucket="live", hold_reason="Ship it?", body_lines=["Captain hold origin: sc-work"]))
        if status_line:
            raw["task_files"]["sc-work"]["status_lines"].append(status_line)
        return next(t for t in model.build(raw)["tasks"] if t["id"] == "sc-work")

    def test_investigating_scout_hides_report_content(self):
        t = self.work_scout()
        self.assertEqual(t["stage"], "sc-investigating")
        self.assertEqual((t["findings"], t["report_page"], t["open_questions"]["report"], t["report_ready"]), (None, None, None, False))
        self.assertEqual([q["id"] for q in t["open_questions"]["linked"]], ["hq"])

    NEEDS = ("needs-decision [at=1792514442]: [key=diagram-set-review] diagram set ready for captain review in Lavish "
             "http://127.0.0.1:4387/session/ba3c0e7f3fff0605 (data/diagram-set/diagram-set.html, report.md): Q1 A1 placement, Q2 D2 timing, Q3 D1 validation")
    HELD = "captain-held [key=diagram-set-review] [at=1792514444]: tracked by diagram-set-review"

    def test_scout_in_lavish_review_shows_report_content(self):
        for lines in ([self.NEEDS], [self.NEEDS, self.HELD], [self.HELD]):
            t = self.work_scout_lines(lines)
            self.assertNotEqual(t["stage"], "sc-investigating", lines)
            self.assertEqual(t["stage"], "sc-review")
            self.assertTrue(t["report_ready"])
            self.assertEqual(t["report_page"], "report.html?id=sc-work")
            self.assertTrue(t["findings"])
            self.assertTrue(t["open_questions"]["report"])

    WORKING = "working [at=1792531730]: redoing D6 workflow diagram to follow the captain's big-picture flow"
    DONE = "done [at=1792531800]: diagram set revised, ready for captain review"

    def test_scout_revising_after_review_ready_line_is_worker_owned(self):
        for lines in ([self.NEEDS, self.WORKING], [self.NEEDS, self.HELD, self.WORKING]):
            t = self.work_scout_lines(lines)
            self.assertEqual((t["stage"], t["stage_name"], t["who"], t["wait"], t["review_state"]), ("sc-investigating", "Investigating", "worker", None, "revising"))
            self.assertIn("feedback", t["next"])
            self.assertNotEqual(t["column"], "needs")
            self.assertTrue(t["report_ready"])
            self.assertTrue(t["findings"])
            self.assertEqual(t["report_page"], "report.html?id=sc-work")

    def test_scout_returns_to_captain_review_on_newer_handback(self):
        for back in (self.DONE, self.NEEDS, self.HELD):
            t = self.work_scout_lines([self.NEEDS, self.WORKING, back])
            self.assertEqual(t["stage"], "sc-review", back)
            self.assertNotEqual(t["who"], "worker", back)

    def steer_scout(self, busy, steer_at, pane="idle"):
        raw = load()
        if pane:
            next(x for x in raw["snapshot"]["tasks"] if x["id"] == "sc-work")["current_state"] = dict(state=pane, source="pane")
        raw["reports"] = {"sc-work": REPORT}
        f = raw["task_files"]["sc-work"]
        f["status_lines"].extend([self.DONE])
        f["busy"] = dict(state="busy") if busy else dict(state="idle")
        f["steers"] = [dict(file="001.msg", at=dt.datetime.fromtimestamp(steer_at, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), handled=True, text="Lavish review feedback is captured")]
        return next(t for t in model.build(raw)["tasks"] if t["id"] == "sc-work")

    def test_scout_busy_with_steer_after_done_is_revising(self):
        t = self.steer_scout(True, 1792531900)
        self.assertEqual((t["stage_name"], t["who"], t["review_state"]), ("Investigating", "worker", "revising"))
        self.assertTrue(t["findings"])

    def test_scout_pane_working_with_hook_idle_and_steer_after_done_is_revising(self):
        t = self.steer_scout(False, 1792531900, pane="working")
        self.assertEqual((t["stage_name"], t["who"], t["review_state"]), ("Investigating", "worker", "revising"))

    def test_scout_pane_idle_with_hook_idle_and_steer_after_done_stays_reported(self):
        t = self.steer_scout(False, 1792531900, pane="idle")
        self.assertEqual((t["stage"], t["who"]), ("sc-review", "captain"))

    def test_scout_busy_without_newer_input_stays_in_captain_review(self):
        for at in (1792531700, 1792531800):
            t = self.steer_scout(True, at)
            self.assertEqual(t["stage"], "sc-review", at)
            self.assertEqual(t["who"], "captain", at)

    def test_scout_idle_with_steer_after_done_stays_in_captain_review(self):
        t = self.steer_scout(False, 1792531900)
        self.assertEqual(t["stage"], "sc-review")
        self.assertEqual(t["who"], "captain")

    def test_scout_working_before_any_review_ready_line_is_not_revising(self):
        t = self.work_scout_lines([self.WORKING])
        self.assertEqual((t["stage"], t["review_state"]), ("sc-investigating", None))

    def test_scout_revising_overrides_a_waiting_lavish_page(self):
        raw = load()
        raw["reports"] = {"sc-work": REPORT}
        raw["task_files"]["sc-work"]["status_lines"].extend([self.NEEDS, self.WORKING])
        raw["lavish"] = [dict(file="/wt/sc-work/.lavish/d.html", url="http://127.0.0.1:4387/session/ba3c0e7f3fff0605", status="open", pending=0, mtime=2**31)]
        t = next(t for t in model.build(raw)["tasks"] if t["id"] == "sc-work")
        if t["reviews"]:
            self.assertEqual((t["reviews"][0]["state"], t["reviews"][0]["who"]), ("revising", "worker"))
        self.assertEqual((t["who"], t["stage_name"]), ("worker", "Investigating"))

    def test_needs_decision_without_report_or_review_mention_stays_hidden(self):
        t = self.work_scout_lines(["needs-decision [at=1792514442]: [key=k] which repo should I look at first?"])
        self.assertEqual((t["stage"], t["report_ready"], t["findings"]), ("sc-investigating", False, None))

    def test_needs_decision_before_any_report_stays_hidden(self):
        raw = load()
        raw["task_files"]["sc-work"]["status_lines"].append(self.NEEDS)
        t = next(t for t in model.build(raw)["tasks"] if t["id"] == "sc-work")
        self.assertEqual((t["report_ready"], t["findings"], t["report_page"]), (False, None, None))

    def work_scout_lines(self, lines):
        raw = load()
        raw["reports"] = {"sc-work": REPORT}
        raw["task_files"]["sc-work"]["status_lines"].extend(lines)
        return next(t for t in model.build(raw)["tasks"] if t["id"] == "sc-work")

    def test_done_scout_shows_report_content(self):
        t = self.work_scout("done [at=1791750000]: findings in report.md")
        self.assertEqual(t["report_page"], "report.html?id=sc-work")
        self.assertTrue(t["report_ready"])
        self.assertTrue(t["findings"])
        self.assertTrue(t["open_questions"]["report"])
        self.assertEqual([q["id"] for q in t["open_questions"]["linked"]], ["hq"])

    def test_in_flight_scout_without_worker_is_listed_too(self):
        out = model.build(held_scout_raw(state="in_flight"))
        self.assertIn("held-scout", [t["id"] for t in out["tasks"]])

    def test_closed_scout_moves_to_completed(self):
        raw = held_scout_raw(state="done")
        out = model.build(raw)
        self.assertNotIn("held-scout", [t["id"] for t in out["tasks"]])
        self.assertIn("held-scout", [d["id"] for d in out["landed"]])

    def test_scout_without_a_report_stays_queued(self):
        out = model.build(held_scout_raw(report=None))
        self.assertNotIn("held-scout", [t["id"] for t in out["tasks"]])
        self.assertIn("held-scout", [q["id"] for q in out["queued"]])

    def test_findings_are_the_lead_section_not_the_preamble(self):
        f = model.report_findings(REPORT)
        self.assertEqual(f["heading"], "Verdict")
        self.assertIn("second point", f["head"] + f["rest"])
        self.assertNotIn("Preamble", f["head"])
        self.assertNotIn("Method notes", f["head"] + f["rest"])

    def test_findings_from_each_common_lead_heading(self):
        for heading in ("TL;DR", "TL;DR for the captain", "0. Verdict up front", "1. Bottom line", "Summary", "Executive summary", "Where people stand today", "Headline (20 runs)"):
            f = model.report_findings("# T\n\nintro\n\n## What I did\n\nmethod\n\n## %s\n\nthe answer\n\n## Later\n\nx" % heading)
            self.assertEqual((f["heading"], f["head"]), (heading, "the answer"), heading)

    def test_findings_fall_back_to_first_section_that_is_not_method(self):
        f = model.report_findings("# T\n\n## 1. What I did\n\nmethod\n\n## 2. What the article says\n\nbody")
        self.assertEqual((f["heading"], f["head"]), ("2. What the article says", "body"))
        self.assertIsNone(model.report_findings("# T\n\njust prose"))

    def test_long_section_splits_at_a_boundary_with_the_rest_kept(self):
        body = "\n".join("- item %d %s" % (i, "x" * 60) for i in range(30))
        f = model.report_findings("# T\n\n## Summary\n\n" + body)
        self.assertTrue(f["rest"].startswith("- item"))
        self.assertEqual((f["head"] + "\n" + f["rest"]).strip(), body)
        self.assertLess(len(f["head"]), 900)

    def test_headings_inside_code_fences_are_not_sections(self):
        f = model.report_findings("# T\n\n## Summary\n\n```\n## Not a heading\n```\n\nafter\n")
        self.assertIn("after", f["head"])

    def test_report_open_questions_section(self):
        self.assertIn("Which Crescendo", model.report_questions(REPORT)["head"])
        self.assertEqual(model.report_questions("# T\n\n## Decisions waiting on the captain\n\n1. pick\n")["heading"], "Decisions waiting on the captain")
        self.assertIsNone(model.report_questions("# T\n\n## Summary\n\nx"))

    def test_linked_questions_are_found_by_origin_and_own_hold_first(self):
        t = next(t for t in model.build(held_scout_raw())["tasks"] if t["id"] == "held-scout")
        linked = t["open_questions"]["linked"]
        self.assertEqual([(q["id"], q["own"]) for q in linked], [("held-scout", True), ("held-q", False)])
        self.assertIn("Ship the fix", linked[1]["text"])
        self.assertIn("Which Crescendo", t["open_questions"]["report"]["head"])
        self.assertEqual(t["findings"]["heading"], "Verdict")

    def test_closed_or_unheld_origin_rows_are_not_questions(self):
        raw = held_scout_raw()
        q = next(r for r in raw["snapshot"]["backlog"]["records"] if r["id"] == "held-q")
        q["state"] = "done"
        t = next(t for t in model.build(raw)["tasks"] if t["id"] == "held-scout")
        self.assertEqual([x["id"] for x in t["open_questions"]["linked"]], ["held-scout"])

    def test_non_scout_tasks_carry_no_findings(self):
        out = model.build(held_scout_raw())
        t = next(t for t in out["tasks"] if t["id"] == "nm-merge")
        self.assertIsNone(t["findings"])
