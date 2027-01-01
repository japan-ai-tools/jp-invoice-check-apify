"""The same Apify run can start twice (moved to another server, or resurrected). It must not charge twice. No network."""
import copy
import io
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from jpinvoice import apify_charge, batch  # noqa: E402

ENV = {"APIFY_TOKEN": "t", "ACTOR_RUN_ID": "r1", "ACTOR_DEFAULT_DATASET_ID": "ds1", "ACTOR_DEFAULT_KEY_VALUE_STORE_ID": "kv1"}


class Stop(BaseException):
    """The server goes away."""


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Apify:
    """A stand-in for Apify. One idempotency key counts once, as the docs say (keys here never expire)."""

    def __init__(self, inp, stop=None, lose=(), refuse=0):
        self.kv, self.rows, self.keys, self.n = {"INPUT": inp}, [], {}, 0
        self.stop, self.lose, self.refuse, self.posts = stop, lose, refuse, 0

    def __call__(self, req, timeout=None):
        self.n += 1
        n = self.n
        if self.stop == ("before", n):
            raise Stop()
        out = self.answer(req)
        if self.stop == ("after", n):
            raise Stop()
        return Resp(json.dumps(out).encode())

    def answer(self, req):
        url, body = req.full_url, json.loads(req.data) if req.data else None
        if "/records/" in url:
            name = url.rsplit("/", 1)[1]
            if req.get_method() == "PUT":
                self.kv[name] = body
                return {}
            if name not in self.kv:
                raise urllib.error.HTTPError(url, 404, "nf", {}, None)
            return self.kv[name]
        if url.endswith("/charge"):
            self.posts += 1
            if self.refuse:
                raise urllib.error.HTTPError(url, self.refuse, "no", {}, None)
            self.keys[req.headers["Idempotency-key"]] = body["count"]
            if self.posts in self.lose:                 # counted, but the answer never came back
                raise urllib.error.URLError("lost")
            return {}
        if req.get_method() == "POST":
            self.rows += body
            return {}
        return self.rows[:1]

    @property
    def charged(self):
        return sum(self.keys.values())


def start(api):
    try:
        return batch.run(opener=api, charge=apify_charge.charge_from_env(opener=api))
    except Stop:
        return None


def many(n):
    return {"invoices": [copy.deepcopy(batch.SAMPLE) for _ in range(n)]}


class TestRestart(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.dict(os.environ, ENV), mock.patch.object(apify_charge, "RETRY_WAIT", 0), mock.patch.object(sys, "stderr", io.StringIO())):
            p.start()
            self.addCleanup(p.stop)

    def test_one_start_charges_every_invoice_in_one_call(self):
        api = Apify(many(1000))
        start(api)
        self.assertEqual((api.charged, api.posts, len(api.rows)), (1000, 1, 1000))

    def test_a_finished_run_started_again_charges_nothing(self):
        api = Apify(many(5))
        start(api)
        start(api)
        self.assertEqual((api.charged, len(api.rows)), (5, 5))

    def test_a_stop_at_any_call_never_charges_twice(self):
        clean = Apify(many(5))
        start(clean)
        short = 0
        for when in ("before", "after"):
            for n in range(1, clean.n + 1):
                api = Apify(many(5), stop=(when, n))
                start(api)
                api.stop = None
                start(api)
                self.assertEqual(len(api.rows), 5, (when, n))
                self.assertIn(api.charged, (0, 5), (when, n))
                short += api.charged == 0
        self.assertEqual(short, 2)          # only a stop between the note and the charge; that costs us, not the customer

    def test_a_lost_answer_is_tried_again_with_the_same_key(self):
        api = Apify(many(5), lose=(1, 2))
        start(api)
        self.assertEqual((api.charged, api.posts, len(api.keys)), (5, 3, 1))

    def test_a_refused_charge_is_not_repeated_and_the_results_stay(self):
        api = Apify(many(5), refuse=403)
        self.assertEqual(len(start(api)), 5)
        self.assertEqual((api.charged, api.posts, len(api.rows)), (0, 1, 5))

    def test_unreadable_run_fails_again_and_adds_no_rows(self):
        api = Apify({"invoices": [{}]})
        for _ in range(2):
            with self.assertRaises(ValueError):
                start(api)
        self.assertEqual((api.charged, len(api.rows)), (0, 1))

    def test_a_changed_input_on_a_second_start_fails_loudly_and_charges_nothing_new(self):
        api = Apify(many(2))
        start(api)
        api.kv["INPUT"] = many(5)
        with self.assertRaises(ValueError) as e:
            start(api)
        self.assertIn("start a new run", str(e.exception))
        self.assertEqual((api.charged, len(api.rows)), (2, 2))
        api.kv["INPUT"] = many(2)                     # the same input again is fine
        self.assertEqual(len(start(api)), 2)
        self.assertEqual((api.charged, len(api.rows)), (2, 2))
        self.assertNotIn("サンプル", json.dumps(api.kv["JP_INVOICE_STATE"], ensure_ascii=False))     # the note holds no invoice text

    def test_a_changed_input_after_a_stop_at_any_call_never_charges_or_shows_old_rows_as_new(self):
        clean = Apify(many(2))
        start(clean)
        for when in ("before", "after"):
            for n in range(1, clean.n + 1):
                api = Apify(many(2), stop=(when, n))
                start(api)
                api.stop, api.kv["INPUT"] = None, many(5)
                try:
                    start(api)
                    self.assertEqual((api.charged, len(api.rows)), (5, 5), (when, n))     # nothing was done before: all new
                except ValueError:
                    self.assertIn(len(api.rows), (0, 2), (when, n))
                    self.assertLessEqual(api.charged, len(api.rows), (when, n))

    def test_rows_of_an_older_version_are_not_charged_again(self):
        api = Apify(many(2))
        api.rows = [{"ok": True}, {"ok": True}]
        with self.assertRaises(ValueError):
            start(api)
        self.assertEqual((api.charged, len(api.rows)), (0, 2))

    def test_the_free_sample_stays_free(self):
        api = Apify({})
        start(api)
        start(api)
        self.assertEqual((api.posts, len(api.rows)), (0, 1))


if __name__ == "__main__":
    unittest.main()
