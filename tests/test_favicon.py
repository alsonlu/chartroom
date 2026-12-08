import os
import re
import sys
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from chartroom import server  # noqa: E402


class FaviconTest(unittest.TestCase):
    def setUp(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.handler(None))
        self.base = "http://127.0.0.1:%d" % srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

    def test_icon_is_served_and_linked_from_every_page(self):
        with urllib.request.urlopen(self.base + "/favicon.svg") as r:
            self.assertEqual(r.headers["Content-Type"], "image/svg+xml")
            self.assertIn(b"<svg", r.read())
        for page in ("/", "/report.html", "/explainer.html"):
            with urllib.request.urlopen(self.base + page) as r:
                self.assertRegex(r.read().decode(), r'<link rel="icon" href="favicon\.svg"')


if __name__ == "__main__":
    unittest.main()
