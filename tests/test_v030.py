"""0.3.0: the 1% rate for food, and correct invoices that 0.2.0 called wrong. All invoices here are made up."""
import copy
import json
import os
import random
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from jpinvoice import check_invoice, expected_tax, http_server  # noqa: E402
from jpinvoice.server import handle  # noqa: E402

FOOD = json.load(open(os.path.join(ROOT, "examples", "food_one_percent.json"), encoding="utf-8"))
OK = {"issuer": {"name": "株式会社サンプル商事", "registration_number": "T7123456789012"}, "date": "2026-10-28",
      "buyer": {"name": "株式会社テスト"}, "price_basis": "exclusive",
      "items": [{"description": "コピー用紙", "amount": 5997, "rate": 10}, {"description": "※ お茶", "amount": 3579, "rate": 8, "reduced": True}],
      "totals": [{"rate": 10, "amount": 5997, "tax": 599}, {"rate": 8, "amount": 3579, "tax": 286}]}


def codes(r):
    return [m["code"] for m in r["errors"] + r["warnings"]]


def but(base, **k):
    d = copy.deepcopy(base)
    d.update(k)
    return d


class OnePercent(unittest.TestCase):
    def test_example(self):
        r = check_invoice(FOOD)
        self.assertEqual((r["ok"], codes(r)), (True, []))

    def test_edges_of_the_period(self):
        for day, want in (("2027-03-31", ["E_RATE_PERIOD"]), ("2027-04-01", []), ("2029-03-31", []), ("2029-04-01", ["E_RATE_PERIOD"]),
                          ("2027年3月分", ["E_RATE_PERIOD"]), ("2029年4月分", ["E_RATE_PERIOD"]),
                          ({"from": "2027-03-16", "to": "2027-04-15"}, []), ({"from": "2029-03-16", "to": "2029-04-15"}, [])):
            self.assertEqual(codes(check_invoice(but(FOOD, date=day))), want, day)

    def test_eight_percent_in_the_period_is_only_a_warning(self):
        for day, want in (("2027-03-31", []), ("2027-04-01", ["W_RATE_8_IN_1PCT_PERIOD"]), ("2029-03-31", ["W_RATE_8_IN_1PCT_PERIOD"]),
                          ("2029-04-01", []), ({"from": "2027-03-16", "to": "2027-04-15"}, [])):
            r = check_invoice(but(OK, date=day))
            self.assertTrue(r["ok"], day)
            self.assertEqual(codes(r), want, day)

    def test_march_and_april_on_one_invoice(self):          # NTA Q&A 2-2: 8% and 1% on the same invoice
        r = check_invoice(but(FOOD, date="2027年3月16日〜4月15日",
                              items=FOOD["items"] + [{"description": "米(3月)※", "amount": 1000, "rate": 8, "reduced": True}],
                              totals=FOOD["totals"] + [{"rate": 8, "amount": 1000, "tax": 80}]))
        self.assertEqual((r["ok"], codes(r)), (True, []))

    def test_tax_can_be_zero_yen(self):                     # NTA Q&A 2-4: 88 yen -> 0.88 -> 0
        d = but(FOOD, items=[{"description": "菓子※", "amount": 88, "rate": 1, "reduced": True}], totals=[{"rate": 1, "amount": 88, "tax": 0}])
        self.assertTrue(check_invoice(d)["ok"])

    def test_mark_is_still_needed(self):
        self.assertEqual(codes(check_invoice(but(FOOD, items=[{"description": "米", "amount": 28630, "rate": 1}, FOOD["items"][2]]))),
                         ["E_REDUCED_NOT_MARKED"])

    def test_line_rounding_is_named(self):
        d = but(FOOD, items=[{"description": "菓子※", "amount": 150, "rate": 1, "reduced": True}] * 4, totals=[{"rate": 1, "amount": 600, "tax": 4}])
        self.assertEqual(codes(check_invoice(d)), ["E_TAX_LINE_ROUNDING"])

    def test_return_after_the_period(self):
        d = but(FOOD, date="2029-04-10", items=[{"description": "返品 米※", "amount": -1000, "rate": 1, "reduced": True}],
                totals=[{"rate": 1, "amount": -1000, "tax": -10}])
        r = check_invoice(d)
        self.assertEqual((r["ok"], codes(r)), (True, ["W_RATE_PERIOD"]))

    def test_tax_tool(self):
        r = handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "jp_invoice_tax", "arguments": {"amount": 28630, "rate": 1}}})["result"]
        self.assertEqual(r["structuredContent"]["tax"], 286)


class CorrectInvoicesPass(unittest.TestCase):
    def test_dates(self):
        for d in ("2026年10月分", "令和8年10月分", "R8.10.28", "2026-10", "2026/10/01〜2026/10/31", "2026年10月1日から10月31日まで",
                  "2026年10月1日～10月31日", "2026-10-28T09:00:00+09:00", 20261028, "２０２６年１０月２８日", "2026/10/1〜10/31", "2026年10月1日~31日",
                  "2026/10/1-2026/10/31", "2026-10-01/2026-10-31", "2026年12月20日〜1月10日", "2026年10月28日(水)", "2026-10-28 10:00"):
            r = check_invoice(but(OK, date=d))
            self.assertEqual((r["ok"], codes(r)), (True, []), d)
        self.assertEqual(codes(check_invoice(but(OK, date="10月分"))), ["W_DATE_NO_YEAR"])
        for d in ("2026-02-30", "2026年13月分", "10/28", "October", "2026", {"from": "2026-10-01"}, ["2026-10-01"], "〜", "2026-10-28T99:99", "令和0年1月1日", "平成50年1月1日",
                  "2026-10-31〜2026-10-01", "2026年10月5日〜40日", 2027.10):
            self.assertEqual(codes(check_invoice(but(OK, date=d))), ["E_DATE_INVALID"], d)

    def test_totals_written_with_tax(self):
        r = check_invoice(but(OK, totals=[{"rate": 10, "amount": 6596, "tax": 599}, {"rate": 8, "amount": 3865, "tax": 286}]))
        self.assertTrue(r["ok"])
        self.assertEqual(r["by_rate"][0]["stated_amount_basis"], "inclusive")
        self.assertIn("E_TOTAL_MISMATCH", codes(check_invoice(but(OK, totals=[{"rate": 10, "amount": 6595, "tax": 599}, OK["totals"][1]]))))

    def test_lines_outside_the_tax(self):
        d = but(OK, items=OK["items"] + [{"description": "入湯税", "amount": 150, "rate": 0}])
        r = check_invoice(d)
        self.assertEqual((r["ok"], codes(r), r["outside_tax_total"]), (True, [], 150))
        self.assertTrue(check_invoice(but(d, totals=OK["totals"] + [{"rate": 0, "amount": 150, "tax": 0}]))["ok"])
        self.assertEqual(codes(check_invoice(but(d, totals=OK["totals"] + [{"rate": 0, "amount": 150, "tax": 15}]))), ["E_TAX_ON_ZERO_RATE"])
        self.assertEqual(codes(check_invoice(but(d, totals=OK["totals"] + [{"rate": 0, "amount": 100}]))), ["E_TOTAL_MISMATCH"])

    def test_numbers_written_as_text(self):
        d = but(OK, items=[{"description": "紙", "amount": "¥5,997", "rate": "10%"}, {"description": "茶※", "amount": "3,579円", "rate": 8.0}],
                totals=[{"rate": "10", "amount": "5,997", "tax": "599"}, {"rate": "8%", "amount": 3579.0, "tax": "２８６"}])
        self.assertTrue(check_invoice(d)["ok"])
        for bad in ("5,99", "5997.5", 5997.5, float("nan"), float("inf"), None, True, "", [1]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                check_invoice(but(OK, items=[{"description": "紙", "amount": bad, "rate": 10}]))

    def test_mark_in_the_text(self):
        def go(text, **k):
            return codes(check_invoice(but(OK, items=[dict({"description": text, "amount": 1000, "rate": 8}, **k)],
                                           totals=[{"rate": 8, "amount": 1000, "tax": 80}])))
        for t in ("※ お茶", "お茶※", "お茶(※)", "お茶※(500ml)", "お茶(軽)", "お茶(軽減税率対象)", "お茶 軽減8%"):
            self.assertEqual(go(t), ["W_MARK_FROM_TEXT"], t)
        for t in ("お茶", "お茶 軽減税率適用外", "お茶(軽減税率 対象外)", "お茶(軽減税率ではない)", "お茶 軽減税率は対象外", "お茶 軽減税率の適用なし",
                  "お茶 軽減税率対象ではありません", "お茶 非軽減", "軽減なし お茶", "※軽減税率対象外 お茶", "腰の負担軽減クッション",
                  "負担軽減サポート飲料", "※"):
            self.assertEqual(go(t), ["E_REDUCED_NOT_MARKED"], t)
        self.assertEqual(go("※ お茶", reduced=False), ["E_REDUCED_NOT_MARKED"])
        for w in ("なし", "×", "対象外", "標準"):
            self.assertEqual(go("お茶", reduced=w), ["E_REDUCED_NOT_MARKED"], w)
        self.assertEqual(go("お茶", reduced="○"), [])
        for w in ("軽減対象", "✓", "on", "8%", "軽減税率8%", "対象品目", "軽減(外食を除く)", "外税・軽減", "軽減 No.1"):       # passed before 0.3.0, so it still passes, with a question
            self.assertEqual(go("お茶", reduced=w), ["W_MARK_UNCLEAR"], w)
        for w in (1.0, 2):
            self.assertEqual(go("お茶", reduced=w), [], w)
        ten = but(OK, items=[dict(OK["items"][0], reduced="標準課税"), OK["items"][1]])                    # wrong or unclear: not ok, as before
        self.assertEqual(codes(check_invoice(ten)), ["E_REDUCED_RATE_MISMATCH", "W_MARK_UNCLEAR"])
        self.assertEqual(go("※標準税率の品"), ["E_REDUCED_NOT_MARKED"])

    def test_totals_that_could_hide_a_mistake(self):
        two = but(OK, items=[{"description": "紙", "amount": 10000, "rate": 10}, {"description": "茶", "amount": 1000, "rate": 8, "reduced": True}],
                  totals=[{"rate": 10, "amount": 11000, "tax": 1000}, {"rate": 8, "amount": 1000, "tax": 80}])
        self.assertEqual(codes(check_invoice(two)), ["W_TOTAL_BASIS_MIXED"])
        paid = but(OK, items=[{"description": "工事", "amount": 10000, "rate": 10}, {"description": "立替", "amount": 1000, "rate": 0}],
                   totals=[{"rate": 10, "amount": 11000, "tax": 1000}])
        self.assertEqual(codes(check_invoice(paid)), ["W_TOTAL_UNCLEAR"])

        for z in ([1000, 500], [300, 700, 50], [1000]):
            d = but(paid, items=paid["items"][:1] + [{"description": "立替", "amount": a, "rate": 0} for a in z])
            self.assertEqual(codes(check_invoice(d)), ["W_TOTAL_UNCLEAR"], z)
        rent = but(OK, items=[{"description": "家賃", "amount": 10000, "rate": 0}], totals=[{"rate": 10, "amount": 10000, "tax": 1000}])
        self.assertIn("E_TAX_ON_ZERO_RATE", codes(check_invoice(rent)))
        self.assertFalse(check_invoice(but(rent, totals=[{"rate": 0, "amount": 10000, "tax": 1000}]))["ok"])

    def test_zero_yen_tax_next_to_a_total_with_tax(self):
        d = but(FOOD, items=[{"description": "菓子", "amount": 88, "rate": 1, "reduced": True}, {"description": "箱", "amount": 10000, "rate": 10}],
                totals=[{"rate": 1, "amount": 88, "tax": 0}, {"rate": 10, "amount": 11000, "tax": 1000}])
        self.assertEqual(codes(check_invoice(d)), [])

    def test_long_period_with_one_year(self):
        for d in ("2026年4月1日〜3月31日", "2026年11月〜3月", "2026年10月31日〜9月1日", "2026/10/31〜9/30", "2026年10月〜9月"):
            r = check_invoice(but(OK, date=d))
            self.assertEqual((r["ok"], "W_DATE_YEAR_GUESSED" in codes(r)), (True, True), d)
        for d in ("2026年4月1日〜2027年3月31日", "令和8年4月1日〜令和9年3月31日", "2026-04-01〜2027-03-31"):
            self.assertEqual(codes(check_invoice(but(OK, date=d))), [], d)

    def test_month_range_and_names_with_nashi(self):
        for day in ("2027/3〜4", "2027-03〜04", "2027年3月〜4月"):
            self.assertEqual(codes(check_invoice(but(FOOD, date=day))), [], day)
        self.assertEqual(codes(check_invoice(but(FOOD, date="2027年5月1日〜4月30日"))), ["W_DATE_YEAR_GUESSED"])
        for t in ("種なしぶどう※", "※ 骨なしチキン", "砂糖なし紅茶(軽減税率対象)"):
            d = but(OK, items=[{"description": t, "amount": 1000, "rate": 8}], totals=[{"rate": 8, "amount": 1000, "tax": 80}])
            self.assertEqual(codes(check_invoice(d)), ["W_MARK_FROM_TEXT"], t)

    def test_says_what_to_fix(self):
        r = check_invoice(but(OK, items=[{"description": "工事", "amount": 11000, "rate": 10}], totals=[{"rate": 10, "amount": 11000, "tax": 1000}]))
        self.assertIn("price_basis", r["errors"][0]["message"])

    def test_units(self):
        for k, v in (("amount", "1000%"), ("rate", "10円"), ("rate", "¥10")):
            with self.assertRaises(ValueError):
                check_invoice(but(OK, items=[dict(OK["items"][0], **{k: v})]))

    def test_reduced_false_as_text(self):
        d = but(OK, items=[dict(OK["items"][0], reduced="false")] + OK["items"][1:])
        self.assertTrue(check_invoice(d)["ok"])


class NoCrashNoCharge(unittest.TestCase):
    BAD = [{}, {"items": {}}, {"date": "x"}, {"issuer": "x"}, {"date": "2026-10-28", "lines": []},
           but(OK, items=[{"description": "切手", "amount": 100, "rate": 0}], totals=[]), but(OK, items=["a"]), but(OK, items=[None]), but(OK, items={"a": 1}), but(OK, totals={"rate": 10}),
           but(OK, issuer=[1]), but(OK, buyer=5), but(OK, totals=OK["totals"] + OK["totals"][:1]), but(OK, price_basis=["x"]),
           but(OK, price_basis="both")]

    def test_bad_shapes(self):
        for inv in self.BAD:
            paid = []
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "jp_invoice_check", "arguments": {"invoice": inv}}}).encode()
            _, out = http_server.process(body, lambda e, r: paid.append(e))
            self.assertNotIn("error", out, inv)
            self.assertTrue(out["result"]["isError"], inv)
            self.assertEqual(paid, [], inv)

    def test_broken_requests_get_an_answer(self):
        for body in (b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":"x"}', b'{"a":' + b"9" * 5000 + b"}", b"[" * 200000, b"\xff"):
            self.assertIn("error", http_server.process(body)[1])

    def test_arguments_not_an_object(self):
        r = handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "jp_invoice_check", "arguments": "x"}})
        self.assertTrue(r["result"]["isError"])
        r = handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "jp_invoice_tax", "arguments": {"amount": 100, "rate": True}}})
        self.assertTrue(r["result"]["isError"])

    def test_random_correct_invoices(self):
        rnd = random.Random(30)
        for _ in range(3000):
            basis, how = rnd.choice(["exclusive", "inclusive"]), rnd.choice(["floor", "half_up", "ceil"])
            items = [{"description": "品 ※" if r != 10 else "品", "amount": rnd.randint(1, 99999), "rate": r, "reduced": r != 10}
                     for r in (rnd.choice([10, 1]) for _ in range(rnd.randint(1, 9)))]
            tot, other = [], rnd.random() < .5
            for r in {i["rate"] for i in items}:
                a = sum(i["amount"] for i in items if i["rate"] == r)
                t = expected_tax(a, r, basis, how)
                tot.append({"rate": r, "amount": a + (0 if not other else t if basis == "exclusive" else -t), "tax": t})
            r = check_invoice(but(FOOD, price_basis=basis, items=items, totals=tot))
            self.assertEqual((r["ok"], codes(r)), (True, []))


if __name__ == "__main__":
    unittest.main()
