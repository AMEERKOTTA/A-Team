import http.client
import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402


class SameOriginTest(unittest.TestCase):
    """do_POST must refuse requests a foreign web page sends to the local server."""

    def setUp(self):
        self.calls = []
        patcher = mock.patch.object(server.Handler, "route", lambda h, parts, d: self.calls.append(parts) or {"ok": True})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def post(self, headers):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        c.request("POST", "/api/tickets", body=json.dumps({"text": "x"}),
                  headers={"Content-Type": "application/json", **headers})
        r = c.getresponse()
        body = json.loads(r.read())
        c.close()
        return r.status, body

    def test_same_origin_allowed(self):
        for origin in (f"http://localhost:{server.PORT}", f"http://127.0.0.1:{server.PORT}"):
            self.assertEqual(self.post({"Origin": origin}), (200, {"ok": True}))
        self.assertEqual(len(self.calls), 2)

    def test_foreign_origin_rejected(self):
        for origin in ("https://evil.example", "http://localhost:3000", "null"):
            status, body = self.post({"Origin": origin})
            self.assertEqual(status, 403)
            self.assertIn("error", body)
        self.assertEqual(self.calls, [])

    def test_absent_origin_allowed(self):
        self.assertEqual(self.post({}), (200, {"ok": True}))
        self.assertEqual(self.calls, [["api", "tickets"]])


if __name__ == "__main__":
    unittest.main()
