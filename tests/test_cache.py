"""The dashboard polls /api/state every 1.5 s. The account checks behind it (claude / gh) are slow, so an
expired value must never make a poll wait: once a value exists, it is returned at once and ONE background
thread fetches the new one (the page stayed blank after a reboot when every poll waited for the check)."""
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402


class CachedTest(unittest.TestCase):
    KEY = "test:slow"

    def setUp(self):
        self.addCleanup(server._cache.pop, self.KEY, None)
        self.calls = 0
        self.release = threading.Event()

    def slow(self):
        self.calls += 1
        if self.calls > 1:
            self.release.wait(5)
        return self.calls

    def test_expired_value_is_returned_at_once_and_refreshed_once(self):
        self.assertEqual(server.cached(self.KEY, 10, self.slow), 1)     # the first call has to wait
        server._cache[self.KEY] = (time.time() - 60, 1)                  # now it has expired
        t = time.time()
        for _ in range(5):                                               # five polls while the check runs
            self.assertEqual(server.cached(self.KEY, 10, self.slow), 1)
        self.assertLess(time.time() - t, 0.5)                            # nobody waited
        self.release.set()
        for _ in range(50):
            if server._cache[self.KEY][1] == 2:
                break
            time.sleep(0.02)
        self.assertEqual(self.calls, 2)                                  # ONE refresh, not five
        self.assertEqual(server.cached(self.KEY, 10, self.slow), 2)

    def test_a_failed_refresh_keeps_the_old_value(self):
        server._cache[self.KEY] = (time.time() - 60, "old")
        server.cached(self.KEY, 10, lambda: 1 / 0)
        for _ in range(50):
            if self.KEY not in server._refreshing:
                break
            time.sleep(0.02)
        self.assertEqual(server.cached(self.KEY, 10, lambda: 1 / 0), "old")


if __name__ == "__main__":
    unittest.main()
