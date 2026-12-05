"""A second A Team must not be able to take the port while the first one has it (Windows SO_REUSEADDR
let it, so two copies ran side by side, both handing out tickets)."""
import sys
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402


class ExclusivePortTest(unittest.TestCase):
    def test_second_server_cannot_bind(self):
        first = server.ExclusiveServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        try:
            port = first.server_address[1]
            with self.assertRaises(OSError):
                server.ExclusiveServer(("127.0.0.1", port), BaseHTTPRequestHandler).server_close()
        finally:
            first.server_close()

    def test_port_is_free_again_after_close(self):
        first = server.ExclusiveServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        port = first.server_address[1]
        first.server_close()
        server.ExclusiveServer(("127.0.0.1", port), BaseHTTPRequestHandler).server_close()


if __name__ == "__main__":
    unittest.main()
