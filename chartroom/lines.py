def _st(c, sid, name, who, nxt, ev, **extra):
    return dict(c=c, id=sid, name=name, who=who, next=nxt, ev=ev, **extra)


LINES = [
    dict(id="nm", kind="Ship", mode="no-mistakes", stations=[
        _st(0, "nm-queued", "Queued", "firstmate", "Dispatch once capacity, blockers and holds clear", "Backlog row under Queued; the brief carries a delivery contract of mode=no-mistakes"),
        _st(1, "nm-dispatched", "Dispatched", "worker", "Worker picks up its instructions", "state/<id>.meta published by fm-spawn; backlog moves to In flight; ledger task.dispatched"),
        _st(2, "nm-building", "Building", "worker", "Worker hands off with a done line, then firstmate starts validation", "Current state: working, source pane, harness busy. Detours: needs-decision or blocked goes to firstmate and back"),
        _st(3, "nm-validating", "Validating", "pipeline", "Pipeline fixes and re-runs, or parks at a gate", "Current state: working, source run-step, validating (running|fixing) or ci running. The step is named only at a gate or in CI", steps=["intent", "rebase", "review", "test", "document", "lint", "push", "pr", "ci"]),
        _st(4, "nm-prready", "PR ready", "firstmate", "Firstmate registers the PR and asks for the merge", "Current state: done, run-step, checks green: PR ready for review; meta pr=; ledger task.pr_ready"),
        _st(5, "nm-mergecall", "Merge call", "captain", "Captain approves; firstmate merges itself only when yolo is on", "PR poll registered (state/<id>.pr-poll) or ledger task.pr_ready; optional captain hold on the backlog row"),
        _st(6, "nm-merged", "Merged", "firstmate", "Firstmate refreshes the clone and cleans up", "Merge wake; .pr-poll-merge-notified; ledger task.merged via=pr"),
        _st(7, "nm-cleaned", "Cleaned up", "firstmate", "Firstmate re-checks the queue", "Meta and status removed; backlog Done with the PR link; ledger task.cleaned_up; data/<id>/ kept"),
    ], gate=_st(3, "nm-gate", "Gate", "firstmate", "Firstmate decides ask-user findings; only an ambiguous one reaches the captain", "Current state: parked, run-step, parked at <step>: N finding(s) · ask-user; status needs-decision [key=nm-<run>-<step>]")),
    dict(id="dp", kind="Ship", mode="direct-PR", stations=[
        _st(0, "dp-queued", "Queued", "firstmate", "Dispatch once capacity, blockers and holds clear", "Backlog row under Queued; brief contract mode=direct-PR"),
        _st(1, "dp-dispatched", "Dispatched", "worker", "Worker picks up its instructions", "state/<id>.meta; backlog In flight; ledger task.dispatched"),
        _st(2, "dp-building", "Building", "worker", "Worker pushes and opens the PR itself", "Current state: working, source pane. No pipeline run exists for this mode"),
        _st(4, "dp-pr", "PR opened", "firstmate", "Firstmate registers the PR and watches checks", "Status done: PR <url>, accepted only when the named head is reachable outside the worker copy"),
        _st(5, "dp-mergecall", "Merge call", "captain", "Captain approves; firstmate merges itself only when yolo is on", "PR poll registered or ledger task.pr_ready"),
        _st(6, "dp-merged", "Merged", "firstmate", "Firstmate refreshes the clone and cleans up", "Merge marker, merge wake, ledger task.merged; current state never says merged in this mode"),
        _st(7, "dp-cleaned", "Cleaned up", "firstmate", "Firstmate re-checks the queue", "Backlog Done with the PR link; ledger task.cleaned_up"),
    ]),
    dict(id="lo", kind="Ship", mode="local-only", stations=[
        _st(0, "lo-queued", "Queued", "firstmate", "Dispatch once capacity, blockers and holds clear", "Backlog row under Queued; brief contract mode=local-only"),
        _st(1, "lo-dispatched", "Dispatched", "worker", "Worker picks up its instructions", "state/<id>.meta; backlog In flight; ledger task.dispatched"),
        _st(2, "lo-building", "Building", "worker", "Worker stops with a clean ready branch", "Current state: working, source pane"),
        _st(4, "lo-ready", "Ready branch", "captain", "Captain approves the landing", "Status done: ready in branch <b>, accepted only when the branch exists in the project clone"),
        _st(5, "lo-landcall", "Landing call", "captain", "Captain approves; firstmate lands itself only when yolo is on", "Captain hold on the backlog row; fm-merge-local refuses while held. Nothing is written to meta"),
        _st(6, "lo-landed", "Landed", "firstmate", "Firstmate cleans up", "Fast-forward of local main; ledger task.merged via=local"),
        _st(7, "lo-cleaned", "Cleaned up", "firstmate", "Firstmate re-checks the queue", "Backlog Done with note local main; ledger task.cleaned_up"),
    ]),
    dict(id="sc", kind="Scout", mode="report, never a PR", stations=[
        _st(0, "sc-queued", "Queued", "firstmate", "Dispatch when asked or unblocked", "Backlog row under Queued (kind: scout)"),
        _st(1, "sc-dispatched", "Dispatched", "worker", "Worker picks up its instructions", "state/<id>.meta with kind=scout; backlog In flight"),
        _st(2, "sc-investigating", "Investigating", "worker", "Worker writes data/<id>/report.md, or hosts a visual review", "Current state: working, source pane. Background agents and shells show in the worker's session"),
        _st(4, "sc-report", "Report", "worker", "Worker finishes, or opens a visual review", "data/<id>/report.md present"),
        _st(5, "sc-review", "Captain review", "captain", "Captain answers on the review page; the worker's open poll returns the feedback", "Open keyed needs-decision; captain hold on the backlog row; a lavish-axi poll alive inside the worker"),
        _st(6, "sc-reported", "Reported", "firstmate", "Firstmate relays the findings; may promote the task to a ship", "Status done: <conclusion>; completion gate attested in meta (decisions_reviewed=1)"),
        _st(7, "sc-cleaned", "Cleaned up", "firstmate", "Report survives; scratch copy discarded", "Backlog Done with the report link; data/<id>/ kept"),
    ]),
]

STATION = {}
for _L in LINES:
    for _s in _L["stations"]:
        STATION[_s["id"]] = dict(_s, line=_L["id"])
    if _L.get("gate"):
        STATION[_L["gate"]["id"]] = dict(_L["gate"], line=_L["id"])


def line_stations(line_id):
    """Stations in track order, with the gate after Validating."""
    L = next(x for x in LINES if x["id"] == line_id)
    out = []
    for s in L["stations"]:
        out.append(s)
        if L.get("gate") and s["c"] == 3:
            out.append(L["gate"])
    return out


LOOP_STEPS = [
    dict(id="watch", name="Watch", who="watcher", next="Sleep, check, absorb or wake; heartbeat at 600·2^streak s"),
    dict(id="triage", name="Triage", who="watcher", next="Absorb declared waits; surface anything actionable"),
    dict(id="enqueue", name="Enqueue", who="watcher", next="Append the wake row to state/.wake-queue"),
    dict(id="rewake", name="Rewake", who="Stop hook", next="Deliver the wake to firstmate's session"),
    dict(id="drain", name="Drain", who="firstmate", next="Present the queued rows"),
    dict(id="handle", name="Handle", who="firstmate", next="Act on the rows, then acknowledge through the printed sequence"),
    dict(id="ack", name="Ack", who="firstmate", next="Acknowledge through the printed sequence"),
    dict(id="rearm", name="Re-arm", who="Stop hook", next="Turn end relaunches or attaches the watcher"),
]

REVIEW_LABEL = {
    "waiting": "waiting on the captain",
    "drafting": "captain drafting - comments queued, not sent",
    "revision-ready": "revision ready - waiting on the captain",
    "revising": "feedback received - worker revising",
    "stalled": "feedback received - worker went idle",
    "ended": "review ended - worker finishing",
}
REVIEW_NEXT = {
    "waiting": "Captain reviews the page; feedback returns through the worker's open poll",
    "drafting": "Captain sends the queued comments from the review panel",
    "revision-ready": "Captain looks at the revision; the poll is open again",
    "revising": "Worker is applying the captain's feedback, then hands back for review and re-opens the poll with its reply",
    "stalled": "Firstmate checks why the worker stopped after feedback",
    "ended": "Worker finishes the report and reports done",
}
