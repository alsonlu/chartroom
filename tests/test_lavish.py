import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chartroom import collect  # noqa: E402

OLD = '''sessions[1]{file,status,url,pending_prompts}:
  /tmp/a.html,open,"http://127.0.0.1:4387/session/aa",2
'''
NEW = '''sessions[2]{file,status,url,pending_prompts,listener}:
  /tmp/b.html,open,"http://127.0.0.1:4387/session/bb",0,agent-listener
  /tmp/c.html,feedback,"http://127.0.0.1:4387/session/cc",1,none
'''


def parse(out):
    with mock.patch.object(collect, "sh", return_value=out):
        return collect.lavish_sessions()


class LavishSessions(unittest.TestCase):
    def test_row_without_listener(self):
        r = parse(OLD)
        self.assertEqual([(x["file"], x["status"], x["url"], x["pending"], x["listener"]) for x in r],
                         [("/tmp/a.html", "open", "http://127.0.0.1:4387/session/aa", 2, None)])

    def test_row_with_listener(self):
        r = parse(NEW)
        self.assertEqual([(x["file"], x["pending"], x["listener"]) for x in r],
                         [("/tmp/b.html", 0, "agent-listener"), ("/tmp/c.html", 1, "none")])


if __name__ == "__main__":
    unittest.main()
