"""The line shown at the end of a run: right counts, no customer data, and never able to break a run."""
import json
import os
import unittest
from unittest import mock

from jpinvoice import batch, http_server

BAD = json.loads(json.dumps(batch.SAMPLE))
BAD["totals"][0]["tax"] = 250


def results(*invoices):
    return [dict(batch._check_one(i, None, "issue", n)[0], sample=False) for n, i in enumerate(invoices)]


class Message(unittest.TestCase):
    def test_counts(self):
        self.assertEqual(batch.message(results(batch.SAMPLE)), "1 invoice: 1 passed the checks, 0 with errors.")
        m = batch.message(results(batch.SAMPLE, BAD, {}))
        self.assertTrue(m.startswith("3 invoices: 1 passed the checks, 1 with errors, 1 could not be read (not charged as a check)"), m)
        self.assertIn("See `errors`", m)
        self.assertNotIn("サンプル商事", m)

    def test_sample_is_named(self):
        self.assertIn("Built-in sample", batch.message([{"sample": True, "ok": True, "errors": [], "warnings": []}]))

    def test_say_sends_one_put_and_hides_failures(self):
        sent = []

        def opener(req, timeout=0):
            sent.append((req.method, req.full_url, json.loads(req.data)))
            raise OSError("down")
        with mock.patch.dict(os.environ, {"APIFY_TOKEN": "t", "ACTOR_RUN_ID": "r1"}):
            self.assertFalse(batch.say("x" * 2000, opener))
        self.assertEqual(sent[0][:2], ("PUT", "https://api.apify.com/v2/actor-runs/r1"))
        self.assertEqual(len(sent[0][2]["statusMessage"]), 900)
        self.assertTrue(sent[0][2]["isStatusMessageTerminal"])

    def test_outside_apify_nothing_is_sent(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(batch.say("x", lambda *a, **k: self.fail("sent")))

    def test_main_says_result_and_error(self):
        said = []
        with mock.patch.dict(os.environ, {"ACTOR_WEB_SERVER_PORT": "1"}), mock.patch.object(batch, "say", said.append):
            with mock.patch.object(batch, "run", return_value=results(BAD)):
                http_server.main([])
            with mock.patch.object(batch, "run", side_effect=ValueError("put it in `invoices`")):
                self.assertRaises(ValueError, http_server.main, [])
        self.assertIn("1 with errors", said[0])
        self.assertEqual(said[1], "put it in `invoices`")


if __name__ == "__main__":
    unittest.main()
