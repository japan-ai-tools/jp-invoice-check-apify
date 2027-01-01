"""Apify refuses more than 5 MB of results in one call. 1,000 invoices with many findings are more than that. No network."""
import copy
import io
import json
import os
import re
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_restart import ENV, Apify, Stop, start  # noqa: E402
from jpinvoice import apify_charge, batch  # noqa: E402

LIMIT = 5_000_000


class Shop(Apify):
    """As in test_restart, plus the 5 MB limit and the offset of a read."""
    largest = 0
    calls = 0

    def answer(self, req):
        if req.full_url.endswith("/items") and req.get_method() == "POST":
            self.largest = max(self.largest, len(req.data))
            self.calls += 1
            if len(req.data) > LIMIT:
                raise urllib.error.HTTPError(req.full_url, 413, "request-too-large", {}, None)
        m = re.search(r"[?&]offset=(\d+)", req.full_url)
        if m:
            return self.rows[int(m.group(1)):][:1]
        return super().answer(req)


def unmarked(n, lines=10):
    """Food invoices whose lines have no reduced-rate mark: one finding per line."""
    one = {**copy.deepcopy(batch.SAMPLE), "items": [{"description": "お茶", "amount": 100, "rate": 8} for _ in range(lines)],
           "totals": [{"rate": 8, "amount": 100 * lines, "tax": 8 * lines}]}
    return {"invoices": [one] * n}


class TestBigResults(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.dict(os.environ, ENV), mock.patch.object(apify_charge, "RETRY_WAIT", 0), mock.patch.object(sys, "stderr", io.StringIO())):
            p.start()
            self.addCleanup(p.stop)

    def test_1000_invoices_with_ten_findings_each(self):
        api = Shop(unmarked(1000))
        start(api)
        self.assertEqual([r["index"] for r in api.rows], list(range(1000)))
        self.assertEqual(api.charged, 1000)
        self.assertLess(api.largest, LIMIT)
        self.assertGreater(api.calls, 1)

    def test_small_results_are_sent_once(self):
        api = Shop(unmarked(20))
        start(api)
        self.assertEqual((api.calls, len(api.rows), api.charged), (1, 20, 20))

    def test_stopped_at_every_call_then_started_again(self):
        with mock.patch.object(batch, "MAX_POST", 9000):        # several parts with few invoices
            probe = Shop(unmarked(7, 3))
            start(probe)
            self.assertGreaterEqual(probe.calls, 3)
            for when in ("before", "after"):
                for n in range(1, probe.n + 1):
                    with self.subTest(when=when, n=n):
                        api = Shop(unmarked(7, 3), stop=(when, n))
                        start(api)
                        api.stop = None
                        start(api)
                        start(api)
                        self.assertEqual([r["index"] for r in api.rows], list(range(7)))
                        self.assertIn(api.charged, (0, 7))      # 0 only when it stopped at the moment of charging

    def test_a_note_of_the_version_before_is_still_understood(self):
        api = Shop(unmarked(7, 3))
        start(api)                                              # all in one call, as 0.3.1 did
        del api.kv[batch.STATE]["parts"]                        # 0.3.1 kept no cuts
        for note in ({**api.kv[batch.STATE]}, {**api.kv[batch.STATE], "written": 0, "charged": False}):
            api.kv[batch.STATE], api.keys = note, {}
            with mock.patch.object(batch, "MAX_POST", 9000):
                start(api)
            self.assertEqual(len(api.rows), 7)
            self.assertEqual(api.charged, 0 if note["charged"] else 7)

    def test_one_result_over_the_limit_says_what_to_do(self):
        api = Shop(unmarked(1, 20000))
        with self.assertRaisesRegex(ValueError, "too large for Apify"):
            start(api)
        self.assertEqual((api.rows, api.charged), ([], 0))

    def test_a_second_start_with_another_version_skips_no_row(self):
        with mock.patch.object(batch, "MAX_POST", 6000):      # 3 rows a part; 2 when the version is long
            for name in ("0.3.2", "x" * 700):
                for n in range(1, 40):
                    for when in ("before", "after"):
                        api = Shop(unmarked(9, 1), stop=(when, n))
                        with mock.patch.object(batch, "__version__", "0.3.2"):
                            start(api)
                        api.stop = None
                        with mock.patch.object(batch, "__version__", name):
                            start(api)
                        self.assertEqual([r["index"] for r in api.rows], list(range(9)))
                        self.assertLessEqual(api.charged, 9)


if __name__ == "__main__":
    unittest.main()
