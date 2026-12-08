"""Desktop notifications for new captain's-call entries only, deduplicated in this repo's var/."""
import json
import os
import subprocess

from .collect import REPO

SEEN = os.path.join(REPO, "var", "notified.json")
KIND_WORD = {"review": "review ready", "decision": "decision needed", "deferred": "waiting for the word",
             "blocker": "worker failed", "pr": "merge call", "credential": "login needed"}


def message(entry):
    return "%s: %s (%s)" % (KIND_WORD.get(entry["kind"], entry["kind"]), entry.get("title") or entry["task"], entry["task"])


def osascript(title, body):
    # argv keeps task text out of the AppleScript source
    subprocess.run(["osascript", "-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run",
                    title, body[:220]], capture_output=True, timeout=10)


class Notifier:
    def __init__(self, path=SEEN, send=osascript):
        self.path, self.send = path, send

    def _load(self):
        try:
            with open(self.path) as fh:
                return set(json.load(fh).get("seen", []))
        except (OSError, ValueError):
            return None

    def _save(self, seen):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(dict(seen=sorted(seen)), fh, indent=1)
        os.replace(tmp, self.path)

    def check(self, calls):
        """Notify each entry id not seen before. The first run only records the current set."""
        seen = self._load()
        ids = {c["id"] for c in calls}
        sent = []
        if seen is not None:
            for c in calls:
                if c["id"] not in seen:
                    self.send("Firstmate - captain's call", message(c))
                    sent.append(c["id"])
        # keep ids that are still open so a re-opened call notifies again
        self._save(ids)
        return sent
