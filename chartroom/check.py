"""Read-only against the home and the store; the only writes are temp files.
Each check returns (status, name, reason) with status PASS, FAIL or SKIP.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from . import collect, model

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
FM_TEST = "tests/fm-control-relaunch.test.sh"
STORE_SOURCE = "second-brain store"
LAVISH_COLUMNS = ["file", "status", "url", "pending_prompts", "listener"]
CLOSED_REVIEW = {"ended", "closed"}


def run(args, timeout, env=None, cwd=None):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, "timed out after %ds" % timeout
    except OSError as e:
        return 127, str(e)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def tail(text, n=1):
    lines = [x.strip() for x in text.strip().splitlines() if x.strip()]
    return " | ".join(lines[-n:]) if lines else "no output"


def check_sources(out):
    sources = [s for s in out.get("sources") or [] if not s["name"].startswith(STORE_SOURCE)]
    bad = [s for s in sources if not s.get("ok")]
    if not sources:
        return ("FAIL", "sources read", "collection returned no sources")
    if bad:
        return ("FAIL", "sources read", "; ".join("%s: %s" % (s["name"], s.get("error")) for s in bad))
    return ("PASS", "sources read", "%d sources ok" % len(sources))


def check_store(out):
    store = out.get("store") or {}
    if store.get("read"):
        return ("PASS", "second-brain store", "%d portfolio projects at %s" % (len(store.get("projects") or []), store.get("path")))
    error = store.get("error") or "not read"
    if error.startswith("FileNotFoundError"):
        return ("SKIP", "second-brain store", "%s; the board lists all work under Not in a portfolio project" % error)
    return ("FAIL", "second-brain store", error)


def check_tasks(out):
    tasks = out.get("tasks") or []
    bad = [t.get("id", "?") for t in tasks if not (t.get("stage") and t.get("stage_name") and t.get("who"))]
    if bad:
        return ("FAIL", "task stage/who", "unset on: " + ", ".join(bad))
    return ("PASS", "task stage/who", "%d live tasks, all with stage, stage name and who" % len(tasks))


def open_sessions_under(home, lavish):
    prefix = home.rstrip("/") + "/"
    return [s for s in lavish or [] if s["file"].startswith(prefix) and s.get("status") not in CLOSED_REVIEW]


def check_review_links(out, raw):
    open_s = open_sessions_under(raw.get("home") or out.get("home") or "", raw.get("lavish"))
    if not open_s:
        return ("SKIP", "Lavish review links", "no open lavish-axi sessions under the home")
    n = sum(len(t.get("reviews") or []) for t in out.get("tasks") or [])
    if n == 0:
        return ("FAIL", "Lavish review links", "%d open sessions under the home but no task carries a review link" % len(open_s))
    return ("PASS", "Lavish review links", "%d review links on tasks (%d open sessions under the home)" % (n, len(open_s)))


def check_captains_call(out):
    calls = out.get("captains_call")
    if not isinstance(calls, list):
        return ("FAIL", "Captain's Call", "captains_call is not a list")
    bad = [str(c.get("id") or c.get("title") or "?") for c in calls
           if not (c.get("id") and c.get("title") and (c.get("portfolio") or c.get("project")))]
    if bad:
        return ("FAIL", "Captain's Call", "missing id, title or project on: " + ", ".join(bad))
    return ("PASS", "Captain's Call", "%d entries, each with id, title and project" % len(calls))


def check_backlog(out):
    bad = []
    for key in ("landed", "queued"):
        v = out.get(key)
        if not isinstance(v, list):
            bad.append("%s is not a list" % key)
        else:
            bad += ["%s entry without id/title" % key for e in v if not (e.get("id") and e.get("title"))]
    if bad:
        return ("FAIL", "landed/queued", "; ".join(bad))
    return ("PASS", "landed/queued", "%d landed, %d queued" % (len(out["landed"]), len(out["queued"])))


def check_lavish_format(text):
    name = "lavish-axi row format"
    header = re.search(r"^sessions\[(\d+)\]\{([^}]*)\}", text, re.M)
    if not header:
        return ("FAIL", name, "no sessions[N]{...} header in lavish-axi output")
    n = int(header.group(1))
    cols = header.group(2).split(",")
    if cols != LAVISH_COLUMNS[:len(cols)] or len(cols) < 4:
        return ("FAIL", name, "columns are %s, the parser expects %s" % (",".join(cols), ",".join(LAVISH_COLUMNS)))
    rows = [l for l in text.splitlines() if re.match(r"\s+/\S+\.html,", l)]
    unparsed = [l for l in rows if not collect.LAVISH_ROW.match(l)]
    if unparsed:
        return ("FAIL", name, "parser rejects a row (columns %s): %s" % (header.group(2), unparsed[0].strip()[:120]))
    if n and not rows:
        return ("FAIL", name, "header lists %d sessions but no row matched" % n)
    return ("PASS", name, "%d rows parse (columns %s)" % (len(rows), header.group(2)))


def check_receipts(fm_root, home, runner=run):
    name = "fm-inbox.sh receipts"
    rc, text = runner([os.path.join(fm_root, "bin", "fm-inbox.sh"), "receipts", "--all-pending"], 30, env=dict(os.environ, FM_HOME=home))
    return ("PASS", name, "exit 0") if rc == 0 else ("FAIL", name, "exit %d: %s" % (rc, tail(text)))


def check_crew_state(fm_root, home, out, runner=run):
    name = "fm-crew-state.sh"
    live = next((t["id"] for t in out.get("tasks") or [] if t.get("window") and not t.get("stood_down")), None)
    if not live:
        return ("SKIP", name, "no live task with a window")
    env = dict(os.environ, FM_HOME=home, FM_CREW_STATE_NO_FORGE="1")
    rc, text = runner([os.path.join(fm_root, "bin", "fm-crew-state.sh"), live], 30, env=env)
    line = next((l for l in text.splitlines() if l.startswith("state:")), None)
    if rc == 0 and line:
        return ("PASS", name, "%s -> %s" % (live, line.split("·")[0].strip()))
    return ("FAIL", name, "%s: exit %d, %s" % (live, rc, "no 'state:' line: " + tail(text) if not line else line))


def live_checks(home, fm_root, store, runner=run):
    res = []
    cache = tempfile.mkdtemp(prefix="chartroom-check-")
    old = collect.CACHE
    collect.CACHE = cache
    try:
        raw = collect.gather(home, fm_root, store)
        out = model.build(raw)
    except Exception as e:
        return [("FAIL", "collect", "%s: %s" % (type(e).__name__, e))]
    finally:
        collect.CACHE = old
    res += [check_sources(out), check_store(out), check_tasks(out), check_review_links(out, raw), check_captains_call(out), check_backlog(out)]
    rc, text = runner(["lavish-axi"], 20)
    res.append(check_lavish_format(text) if rc == 0 else ("FAIL", "lavish-axi row format", "exit %d: %s" % (rc, tail(text))))
    res.append(check_receipts(fm_root, home, runner))
    res.append(check_crew_state(fm_root, home, out, runner))
    return res


def suite(name, args, timeout, cwd, runner=run):
    rc, text = runner(args, timeout, cwd=cwd)
    if rc == 0:
        return ("PASS", name, tail(text))
    if rc == 124:
        return ("FAIL", name, text)
    nok = [l.strip() for l in text.splitlines() if l.startswith("not ok")]
    return ("FAIL", name, "exit %d: %s" % (rc, "%d not ok, first: %s" % (len(nok), nok[0]) if nok else tail(text, 2)))


def suite_checks(fm_root, sb_tests, quick, timeout, runner=run):
    res = [suite("chartroom unittest", [sys.executable, "-m", "unittest", "discover", "-s", "tests"], 300, REPO, runner)]
    scripts = sorted(f for f in os.listdir(sb_tests) if f.startswith("test-") and f.endswith(".sh")) if sb_tests and os.path.isdir(sb_tests) else []
    if not sb_tests:
        res.append(("SKIP", "second-brain tests", "skipped: no --second-brain-tests directory given"))
    elif not scripts:
        res.append(("SKIP", "second-brain tests", "skipped: no test-*.sh under %s" % sb_tests))
    for f in scripts:
        res.append(suite("second-brain " + f, ["bash", os.path.join(sb_tests, f)], 300, sb_tests, runner))
    path = os.path.join(fm_root, FM_TEST)
    if quick:
        res.append(("SKIP", "firstmate " + os.path.basename(FM_TEST), "skipped: --quick"))
    elif not os.path.isfile(path):
        res.append(("SKIP", "firstmate " + os.path.basename(FM_TEST), "skipped: %s not found" % path))
    elif not shutil.which("pi"):
        res.append(("SKIP", "firstmate " + os.path.basename(FM_TEST), "skipped: needs the pi harness"))
    else:
        res.append(suite("firstmate " + os.path.basename(FM_TEST), ["bash", path], timeout, fm_root, runner))
    return res


def fork_checks(fm_root, required, runner=run):
    res = []
    for item in required:
        if item["type"] == "commit":
            ref = item.get("ref", "main")
            name = "fork commit on %s: %s" % (ref, item["subject"][:60])
            rc, text = runner(["git", "-C", fm_root, "log", "--format=%s", ref], 30)
            if rc != 0:
                res.append(("FAIL", name, "git log %s failed: %s" % (ref, tail(text))))
            elif item["subject"] in text.splitlines():
                res.append(("PASS", name, "present"))
            else:
                res.append(("FAIL", name, "no commit with that subject on %s; the update may have dropped the local fix" % ref))
        else:
            name = "fork marker in %s" % item["file"]
            try:
                with open(os.path.join(fm_root, item["file"])) as f:
                    found = item["text"] in f.read()
            except OSError as e:
                res.append(("FAIL", name, str(e)))
                continue
            res.append(("PASS", name, "'%s' present" % item["text"]) if found else ("FAIL", name, "'%s' not found" % item["text"]))
    return res


def run_all(home, fm_root, store, sb_tests=None, quick=False, timeout=900, fork_config=None, runner=run):
    fm_root = fm_root or home
    required = []
    if fork_config:
        with open(fork_config) as f:
            required = json.load(f)
    return live_checks(home, fm_root, store, runner) + suite_checks(fm_root, sb_tests, quick, timeout, runner) + fork_checks(fm_root, required, runner)


def report(results, write=print):
    for status, name, why in results:
        write("%-4s %s: %s" % (status, name, why))
    n = {s: sum(1 for r in results if r[0] == s) for s in ("PASS", "FAIL", "SKIP")}
    write("%d passed, %d failed, %d skipped" % (n["PASS"], n["FAIL"], n["SKIP"]))
    return 1 if n["FAIL"] else 0
