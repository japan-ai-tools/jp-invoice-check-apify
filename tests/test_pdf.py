"""PDF input: links, refusals, what is charged. The PDF reader itself is replaced here, so these tests need no PDF library."""
import io
import json
import unittest
from unittest import mock

from jpinvoice import batch, fetch

GOOD = ({**batch.SAMPLE}, {"sure": True, "why": [], "grand_total": 3530, "pages": 1})
UNSURE = ({**batch.SAMPLE}, {"sure": False, "why": ["x differs"], "grand_total": 9, "pages": 1})
ENV = {"APIFY_TOKEN": "t", "ACTOR_DEFAULT_DATASET_ID": "d"}


def go(inp, read, get=lambda u: b"%PDF"):
    rows, charged = [], []

    def opener(req, timeout=0):
        if req.method == "GET":
            body = inp if req.full_url.endswith("/INPUT") else {} if "records" in req.full_url else []
            return io.BytesIO(json.dumps(body).encode())
        if req.method == "POST":
            rows.extend(json.loads(req.data))
        return io.BytesIO(b"")
    with mock.patch.dict("os.environ", {"ACTOR_DEFAULT_KEY_VALUE_STORE_ID": "s"}), mock.patch.object(batch, "read_apart", side_effect=read):
        try:
            batch.run(ENV, opener, lambda e, r, n: charged.append(n), get)
        except ValueError as e:
            return rows, charged, str(e)
    return rows, charged, None


class Pdf(unittest.TestCase):
    def test_good_pdf_is_checked_and_charged(self):
        rows, charged, err = go({"pdfUrls": ["https://e.com/a.pdf?key=1"]}, [GOOD])
        self.assertTrue(rows[0]["ok"])
        self.assertEqual((charged, err, rows[0]["file"], rows[0]["sample"]), ([1], None, "https://e.com/a.pdf", False))
        self.assertEqual(rows[0]["read"]["buyer"]["name"], "株式会社テスト")

    def test_unsure_reading_gives_no_verdict_and_no_charge(self):
        rows, charged, err = go({"pdfUrls": ["https://e.com/a.pdf", "https://e.com/b.pdf"]}, [UNSURE, GOOD])
        self.assertEqual([m["code"] for m in rows[0]["errors"]], ["E_INPUT"])
        self.assertIn("read", rows[0])
        self.assertEqual((charged, err), ([1], None))

    def test_json_and_pdf_together(self):
        rows, charged, _ = go({"invoices": [batch.SAMPLE], "pdfUrls": "https://e.com/a.pdf"}, [GOOD])
        self.assertEqual((len(rows), charged), (2, [2]))

    def test_link_that_cannot_be_reached(self):
        def get(u):
            raise fetch.CannotGet("the site answered 404.")
        rows, charged, err = go({"pdfUrls": ["https://e.com/a.pdf"]}, [], get)
        self.assertEqual(charged, [])
        self.assertIn("Nothing was charged", err)
        self.assertIn("404", rows[0]["errors"][0]["message"])

    def test_missing_buyer_says_the_reading_may_have_missed_it(self):
        rows, _, _ = go({"pdfUrls": ["https://e.com/a.pdf"]}, [({**batch.SAMPLE, "buyer": {"name": ""}}, GOOD[1])])
        self.assertIn("logo", rows[0]["errors"][0]["message"])

    def test_empty_pdf_list_still_gives_the_sample(self):
        self.assertTrue(batch.plan({"pdfUrls": []})[0][1])

    def test_time_limit_leaves_the_rest_unread_and_free(self):
        out, ok = batch._check_pdf("https://e.com/a.pdf", None, "issue", None, 10)
        self.assertEqual((ok, out["errors"][0]["code"]), (False, "E_INPUT"))
        self.assertLess(batch._time_left({"ACTOR_TIMEOUT_AT": "2020-01-01T00:00:00.000Z"}), 0)
        self.assertEqual(batch._time_left({}), 3600)

    def test_every_reason_has_japanese(self):
        import pathlib
        import re
        from jpinvoice.pdf_ja import ja
        src = "".join(pathlib.Path(batch.__file__).with_name(n).read_text(encoding="utf-8") for n in ("fetch.py", "pdf_read.py"))
        said = re.findall(r'(?:CannotGet|Unreadable|why\.append)\(f?"((?:[^"\\]|\\.)*)"', src)
        self.assertGreater(len(said), 20)
        for t in said:
            t = re.sub(r"\{type[^}]*\}", "OSError", t).replace("{hint}", "")
            t = re.sub(r"\{[^}]*\}", "12", t)
            self.assertRegex(ja(t), r"[ぁ-ん]", t)

    def test_bad_shape(self):
        for v in ([1], [["a"]], 5):
            with self.assertRaises(ValueError):
                batch.plan({"pdfUrls": v})

    def test_private_addresses_are_refused(self):
        for u in ("http://127.0.0.1/a.pdf", "http://169.254.169.254/latest", "http://10.0.0.1/", "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://[64:ff9b::7f00:1]/",
                  "ftp://e.com/a", "file:///etc/passwd", "https://u:p@e.com/", "http://1.1.1.1:22/", "abc", "http://[bad"):
            with self.assertRaises(fetch.CannotGet):
                fetch.get(u)

    def test_sites_that_refuse_robots_are_not_opened(self):
        for u in ("https://drive.google.com/file/d/AbC/view", "https://www.dropbox.com/s/x/a.pdf?dl=0", "https://www.dropbox.com/scl/fi/x/a.pdf", "https://DRIVE.google.com./uc?id=1"):
            with self.assertRaisesRegex(fetch.CannotGet, "not accepted"):
                fetch.get(u, address=lambda h, p: self.fail("connected"))

    def test_file_inside_the_input(self):
        self.assertEqual(fetch.get("data:application/pdf;base64,JVBERg=="), b"%PDF")
        self.assertEqual(batch._shown("data:application/pdf;base64,JVBERg=="), "data:")
        with self.assertRaises(fetch.CannotGet):
            fetch.get("data:application/pdf;base64,***")

    def test_github_page(self):
        self.assertEqual(fetch.direct("https://github.com/a/b/blob/main/x.pdf"), "https://raw.githubusercontent.com/a/b/main/x.pdf")


if __name__ == "__main__":
    unittest.main()
