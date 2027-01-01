"""An invoice in the wrong field must never end with the "ok" of the built-in sample. No network."""
import copy
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_batch import ENV, stub  # noqa: E402
from jpinvoice import batch  # noqa: E402

ONE = copy.deepcopy(batch.SAMPLE)
ONE["issuer"]["name"] = "SECRET-NAME"

LOST = {
    "invoice": {"invoice": ONE}, "Invoices": {"Invoices": [ONE]}, "data": {"data": [ONE]}, "the invoice itself": ONE,
    "a list": [ONE], "wrapped in input": {"input": {"invoices": [ONE]}}, "invoices empty too": {"invoices": [], "invoice": ONE},
    "only a role besides": {"role": "receive", "invoice_data": ONE}, "JSON as text": {"data": json.dumps(ONE)},
    "broken JSON": {"body": '{"issuer": '}, "a link": {"url": "https://example.com/a"}, "a file name": {"file": "a.PDF"},
    "camel case": {"payload": {"registrationNumber": "T1"}}, "two weak names": {"x": [{"amount": 1, "rate": 10}]},
    "Japanese": {"請求書": {"a": 1}}, "Japanese fields": {"data": {"登録番号": "T1"}}, "a short Japanese text": {"text": "請求書 合計 1,100円"}, "a file in a list": {"files": ["https://e.com/a.pdf"]},
    "a file deeper": {"startUrls": [{"url": "https://e.com/invoice.pdf"}]}, "JSON deeper": {"body": {"data": json.dumps(ONE)}},
    "base64": {"attachments": [{"name": "a", "content": "QUJD" * 99}]}, "in role": {"role": ONE}, "a name that is data": {"SECRET-NAME": ONE},
    "a number as name": {"T7123456789012": ONE}, "a text": "abc",
    "deep": {"a": {"b": [{"c": ONE}]}}, "a very long name": {"SECRET-NAME " * 9: ONE},
}
HARMLESS = {
    "empty": {}, "helloWorld": {"helloWorld": 123}, "a word": {"helloWorld": "hello"}, "role": {"role": "receive"}, "empty list": {"invoices": []},
    "null": {"invoices": None, "invoice": None}, "empty others": {"invoice": {}, "data": [], "text": ""}, "proxy": {"proxyConfiguration": {"useApifyProxy": True}},
    "one weak name": {"date": "2026-10-28"}, "numbers": {"maxItems": 10, "debug": False, "maxInvoices": 10},
    "settings": {"webhookUrl": "https://e.com/x", "$schema": "https://e.com/s.json"}, "start links": {"startUrls": [{"url": "https://apify.com"}]},
    "a long link": {"startUrls": [{"url": "https://e.com/?q=" + "a" * 300}]},
    "a notice with prices": {"resource": {"pricing": {"invoice-checked": {"eventTitle": "Invoice checked"}}}},
    "a run's own notice": {"eventType": "ACTOR.RUN.SUCCEEDED", "resource": {"chargedEventCounts": {"invoice-checked": 3}}},
}


class TestWrongField(unittest.TestCase):
    def go(self, inp):
        opener, calls = stub(inp)
        charged, err = [], io.StringIO()
        with mock.patch.dict(os.environ, ENV), mock.patch.object(sys, "stderr", err):
            try:
                out = batch.run(env=ENV, opener=opener, charge=lambda e, r, n=1: charged.append(n))
            except ValueError as e:
                out = e
        return out, calls, charged, err.getvalue()

    def test_stops_and_says_which_field(self):
        for name, inp in LOST.items():
            with self.subTest(name):
                out, calls, charged, err = self.go(inp)
                self.assertIsInstance(out, ValueError)
                self.assertIn("field `invoices`", str(out))
                self.assertNotRegex(str(out) + err, "SECRET-NAME|T7123")
                self.assertEqual((charged, [c for c in calls if c[0] != "GET"]), ([], []))
        self.assertIn("the field `data`", str(self.go(LOST["data"])[0]))

    def test_empty_and_harmless_inputs_still_check_the_sample(self):
        for name, inp in HARMLESS.items():
            with self.subTest(name):
                out, calls, charged, _ = self.go(inp)
                self.assertEqual((len(out), out[0]["ok"], out[0]["sample"], charged), (1, True, True, []))
                self.assertIn("not of an invoice of yours", out[0]["note"])
                self.assertIn("見本", out[0]["note_ja"])

    def test_real_invoices_get_no_sample_note_and_are_charged_as_before(self):
        for inp in ({"invoices": [ONE]}, {"invoices": ONE}, {"invoices": [ONE], "extra": {"invoice": 1}}):
            out, _, charged, _ = self.go(inp)
            self.assertEqual((out[0]["ok"], out[0]["sample"], "note" in out[0], charged), (True, False, False, [1]))

    def test_huge_or_deep_input_ends(self):
        deep = {"z": 1}
        for _ in range(400):
            deep = {"z": deep}
        self.assertEqual(self.go({"x": deep})[0][0]["sample"], True)
        self.assertIsInstance(self.go({"x": [1] * 30000})[0], ValueError)


if __name__ == "__main__":
    unittest.main()
