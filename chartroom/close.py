"""The one write path: a Close request is a note dropped in firstmate's captain inbox via fm-inbox.sh.

Chartroom never closes anything itself; firstmate reads the note and decides. The pending marker is derived
from the inbox's own receipts, so it survives page refreshes and shows firstmate's reply once one is published.
"""
import json
import os
import re
import subprocess
import time

TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
NONCE = re.compile(r"[A-Za-z0-9]{8,64}")
PREFIX = "chartroom-close-"
BODY = re.compile(r'Close task (\S+) \(".*"\) - requested from Chartroom\.', re.S)


class CloseError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


def inbox_script(fm_root, home):
    return os.path.join(fm_root or home, "bin", "fm-inbox.sh")


def request_id(task_id, nonce=None, now=None):
    """Stable per (task, click): the client nonce when given, else a 60 s time bucket."""
    suffix = nonce or "t%d" % int((now if now is not None else time.time()) // 60)
    return PREFIX + task_id + "-" + suffix


def note_body(task_id, title):
    title = re.sub(r"\s+", " ", title or "").replace('"', "'").strip()
    return 'Close task %s ("%s") - requested from Chartroom.' % (task_id, title)


def open_task(data, task_id):
    """The task card in a collected state that may be closed, else None."""
    return next((t for t in (data or {}).get("tasks") or [] if t["id"] == task_id and t.get("can_close")), None)


def submit(fm_root, home, data, task_id, nonce=None, timeout=20):
    """Validate and send one close request; returns the parsed fm-inbox note result."""
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        raise CloseError(400, "bad task id")
    if nonce is not None and not (isinstance(nonce, str) and NONCE.fullmatch(nonce)):
        raise CloseError(400, "bad nonce")
    task = open_task(data, task_id)
    if task is None:
        raise CloseError(409, "%s is not an open task on the board" % task_id)
    rid = request_id(task_id, nonce)
    body = note_body(task_id, (task.get("backlog") or {}).get("title"))
    try:
        r = subprocess.run([inbox_script(fm_root, home), "note", "--request-id", rid, "--json", "-"], input=body,
                           capture_output=True, text=True, timeout=timeout, env=dict(os.environ, FM_HOME=home))
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CloseError(502, "fm-inbox.sh did not run: %s" % e)
    try:
        out = json.loads(r.stdout)
    except ValueError:
        out = None
    if r.returncode not in (0, 3) or not isinstance(out, dict):
        raise CloseError(502, "fm-inbox.sh exit %d: %s" % (r.returncode, (r.stderr or r.stdout).strip()[:200]))
    out["request_id"] = rid
    return out


def receipts(fm_root, home):
    r = subprocess.run([inbox_script(fm_root, home), "receipts", "--all-pending"], capture_output=True, text=True, timeout=15,
                       env=dict(os.environ, FM_HOME=home), stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError("exit %d: %s" % (r.returncode, (r.stderr or r.stdout).strip()[:200]))
    return json.loads(r.stdout)


def requests_by_task(rcpts):
    """task id -> the Close request Chartroom sent for it: pending if any note is unhandled, else the newest handled one."""
    best = {}
    for state, notes in (("pending", (rcpts or {}).get("pending") or []), ("handled", (rcpts or {}).get("handled") or [])):
        for n in notes:
            m = BODY.fullmatch(n.get("body") or "")
            if not m or not (n.get("request_id") or "").startswith(PREFIX):
                continue
            reply = n.get("reply") or None
            cur = dict(state=state, note=n.get("id"), at=n.get("at"), reply=dict(body=reply.get("body"), at=reply.get("at")) if reply else None)
            old = best.get(m.group(1))
            rank = lambda x: (x["state"] == "pending", x["at"] or "", x["note"] or "")
            if old is None or rank(cur) > rank(old):
                best[m.group(1)] = cur
    return best
