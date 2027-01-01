"""Check a Japanese qualified invoice (適格請求書) given as a dict.

Rules used (National Tax Agency pamphlet, https://www.nta.go.jp/publication/pamph/shohi/shohizei_11.pdf):
  six required items: issuer name + registration number, transaction date, description (reduced-rate items marked),
  total per tax rate with the rate, consumption tax per tax rate, buyer name.
  Rounding: once per invoice, per tax rate (「一請求書当たり、税率ごとに1回ずつ」). The rounding method itself is free.
Rates: 10%, 8% (reduced), and 1% for food and drink delivered from 2027-04-01 to 2029-03-31 (Act No. 102 of 2026; NTA Q&A
  https://www.nta.go.jp/taxes/shiraberu/zeimokubetsu/shohi/keigenzeiritsu/pdf/0026011-135-03.pdf ). Rate 0 means a line outside
  the tax (非課税・不課税), which may be written on the same invoice but is left out of the per-rate totals.
Registration number: "T" + 13 digits. For corporations the 13 digits are the corporate number (法人番号),
whose first digit is a check digit. Python standard library only, no network.
"""
import datetime
import math
import re
import unicodedata
from fractions import Fraction

RATES = (10, 8, 1)
REDUCED_RATES = (8, 1)
FOOD_1PCT_FROM = datetime.date(2027, 4, 1)      # food and drink: 1% from this day ...
FOOD_1PCT_TO = datetime.date(2029, 3, 31)       # ... to this day, then back to 8%
ROUNDINGS = ("floor", "half_up", "ceil")

_ERA = {"令和": 2018, "平成": 1988}


def _msg(level, code, field, en, ja):
    return {"level": level, "code": code, "field": field, "message": en, "message_ja": ja}


def _round(x, how):
    if how == "floor":
        return math.floor(x)
    if how == "ceil":
        return math.ceil(x)
    if how == "half_up":
        return math.floor(x + Fraction(1, 2)) if x >= 0 else -math.floor(-x + Fraction(1, 2))
    raise ValueError(f"unknown rounding: {how}")


def expected_tax(amount, rate, basis="exclusive", rounding="floor"):
    """Tax for one rate on one invoice. basis: 'exclusive' (税抜) or 'inclusive' (税込)."""
    a = Fraction(int(amount))
    r = Fraction(int(rate))
    raw = a * r / 100 if basis == "exclusive" else a * r / (100 + r)
    return _round(raw, rounding)


def corporate_check_digit(base12):
    """Check digit of a corporate number (法人番号) from its last 12 digits."""
    digits = [int(c) for c in base12][::-1]
    s = sum(d * (1 if i % 2 == 0 else 2) for i, d in enumerate(digits))
    return 9 - s % 9


def _norm(s):
    s = unicodedata.normalize("NFKC", str(s))
    return re.sub(r"[\s\-‐−ー―]", "", s)


def check_registration_number(value):
    """Return {normalized, valid_format, corporate_check_digit_ok, messages}."""
    out = {"input": value, "normalized": None, "valid_format": False, "corporate_check_digit_ok": None, "messages": []}
    if value is None or str(value).strip() == "":
        out["messages"].append(_msg("error", "E_REGNO_MISSING", "issuer.registration_number",
                                    "Registration number is missing (required item 1).",
                                    "登録番号がありません(記載事項1)。"))
        return out
    n = _norm(value)
    if n[:1] == "t":
        n = "T" + n[1:]
    if not re.fullmatch(r"T\d{13}", n):
        out["messages"].append(_msg("error", "E_REGNO_FORMAT", "issuer.registration_number",
                                    f"Registration number must be 'T' + 13 digits; got {value!r}.",
                                    f"登録番号は「T+13桁の数字」です。入力: {value!r}"))
        return out
    out["normalized"] = n
    out["valid_format"] = True
    if n != str(value):
        out["messages"].append(_msg("warning", "W_REGNO_NORMALIZED", "issuer.registration_number",
                                    f"Registration number was normalized to {n}.",
                                    f"登録番号を {n} に整えました(全角・空白・ハイフン)。"))
    ok = int(n[1]) == corporate_check_digit(n[2:])
    out["corporate_check_digit_ok"] = ok
    if not ok:
        out["messages"].append(_msg("warning", "W_REGNO_CHECK_DIGIT", "issuer.registration_number",
                                    "The first digit does not match the corporate-number check digit. "
                                    "If the issuer is a corporation, the number is wrong. "
                                    "Whether it is registered now is not checked (no network).",
                                    "先頭の1桁が法人番号の検査用数字と合いません。発行者が法人なら番号の誤りです。"
                                    "登録が今も有効かは確かめていません(通信しないため)。"))
    return out


_ERA_SHORT = {"R": "令和", "H": "平成"}
_YEAR = r"(?:(\d{4})|(令和|平成|[RrHh])\s?(\d{1,2}|元))"


def _year(g4, era, n):
    if g4:
        return int(g4)
    k = 1 if n == "元" else int(n)
    era = _ERA_SHORT.get(era.upper(), era)
    return _ERA[era] + k if k >= 1 and not (era == "平成" and k > 31) else 0      # 0 is not a year: rejected below


def _parse_date(s):
    """One day. None if it cannot be read or is not on the calendar."""
    t = unicodedata.normalize("NFKC", str(s)).strip()
    t = re.sub(r"\s?\([月火水木金土日](曜日?)?\)$", "", t)                                      # 2026年10月28日(水)
    t = re.sub(r"[T\s]([01]\d|2[0-3]):[0-5]\d(:[0-5]\d(\.\d+)?)?\s?(Z|[+-]\d{2}:?\d{2})?$", "", t)   # a time of day
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", t)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.fullmatch(_YEAR + r"\s?[-/年.]\s?(\d{1,2})\s?[-/月.]\s?(\d{1,2})\s?日?", t)
        if not m:
            return None
        y, mo, d = _year(*m.group(1, 2, 3)), int(m.group(4)), int(m.group(5))
    try:
        return datetime.date(y, mo, d)
    except ValueError:
        return None


def _parse_month(s):
    """A month such as 2026年10月分, 令和8年10月 or 2026-10 -> (first day, last day). None if it is not a month."""
    m = re.fullmatch(_YEAR + r"\s?[-/年.]\s?(\d{1,2})(?:\s?月\s?分?)?", unicodedata.normalize("NFKC", str(s)).strip())
    if not m or not 1 <= int(m.group(4)) <= 12:
        return None
    y, mo = _year(*m.group(1, 2, 3)), int(m.group(4))
    try:
        first = datetime.date(y, mo, 1)
        return first, (datetime.date(y + mo // 12, mo % 12 + 1, 1) - datetime.timedelta(days=1))
    except ValueError:
        return None


def _span(s):
    """A day or a month -> (first day, last day)."""
    d = _parse_date(s)
    return (d, d) if d else _parse_month(s)


def _fill_end(a, b):
    """The end of a period often leaves out the year or the month: 2026年12月20日〜1月10日, 2026/10/1〜10/31, 10月1日〜31日."""
    first = _span(a)
    if first is None:
        return b
    m = re.fullmatch(r"(?:(\d{1,2})[月/])?(?:(\d{1,2})日?|分)?", b)
    if not m or not (m.group(1) or m.group(2)):
        return b
    mo, day = m.group(1), m.group(2)
    if first[0] != first[1] and not mo and re.fullmatch(r"\d{1,2}", b):   # 2027/3〜4: the start is a month, so the end is one too
        mo, day = b, None
    mo = int(mo or first[0].month)
    y = first[0].year + (1 if mo < first[0].month else 0)                # _check_date warns when this makes a long period
    return f"{y}-{mo}-{day}" if day else f"{y}-{mo}"


def _period(d):
    """(first day, last day) for a day, a month, 'A〜B', or {"from", "to"}. Returns (span, the part that cannot be read)."""
    if isinstance(d, dict):
        parts = [d.get("from"), d.get("to")]
    else:
        t = unicodedata.normalize("NFKC", str(d)).strip()
        two = re.fullmatch(r"(\d{4}([-/.])\d{1,2}\2\d{1,2})\s?[-/]\s?(\d{4}([-/.])\d{1,2}\4\d{1,2})", t)   # 2026/10/1-2026/10/31
        parts = [two.group(1), two.group(3)] if two else [p.strip() for p in re.split(r"\s?[~〜–—]\s?|から|--|\sto\s", t)]
        if len(parts) == 2:
            parts[1] = _fill_end(parts[0], re.sub(r"まで$", "", parts[1]).strip())
        else:
            parts = [d]
    spans = []
    for p in parts:
        sp = None if p is None else _span(p)
        if sp is None:
            return None, p
        spans.append(sp)
    return (spans[0][0], spans[-1][1]), None


def _check_date(inv, msgs):
    """Returns (ok, span). span is None when the days are not known."""
    d = inv.get("date")
    if isinstance(d, float):              # 2027.10 as a number is 2027.1: October would be read as January
        msgs.append(_msg("error", "E_DATE_INVALID", "date", "Date must be text, not a decimal number. Use YYYY-MM-DD or 2026-10.",
                         "日付は小数ではなく文字で入れてください。例: 2026-10-28、2026-10(月)。"))
        return False, None
    if d in (None, "", {}):
        msgs.append(_msg("error", "E_DATE_MISSING", "date", "Transaction date is missing (required item 2).",
                         "取引年月日がありません(記載事項2)。"))
        return False, None
    if isinstance(d, str) and re.fullmatch(r"(1[0-2]|[1-9])月分", unicodedata.normalize("NFKC", d).strip()):
        msgs.append(_msg("warning", "W_DATE_NO_YEAR", "date", f"{d!r} has no year here. Make sure the year is clear on the invoice. "
                         "Without it, whether food should be 8% or 1% was not checked.",
                         f"{d!r} に年がありません。請求書のどこかで年が分かるか確かめてください。"
                         "年が無いので、飲食料品が8%か1%かは見ていません。"))
        return True, None
    span, bad = _period(d)
    if span is None:
        msgs.append(_msg("error", "E_DATE_INVALID", "date", f"Date is not on the calendar or could not be read: {bad!r}. Use YYYY-MM-DD, a month (2026-10), or {{from, to}}.",
                         f"日付が暦にない、または読めません: {bad!r}。2026-10-28、2026-10(月)、{{from, to}} の形で入れてください。"))
        return False, None
    if span[0] > span[1]:
        msgs.append(_msg("error", "E_DATE_INVALID", "date", "Period 'from' is after 'to'. If it runs into the next year, write both years.",
                         "期間の始めが終わりより後です。年をまたぐ時は、両方に年を書いてください。"))
        return False, None
    if isinstance(d, str) and (span[1] - span[0]).days > 100 and span[1].year > span[0].year:
        if len(re.findall(_YEAR + r"\s?[-/年.]", unicodedata.normalize("NFKC", d))) < 2:      # 4月1日〜3月31日, or a mistake
            msgs.append(_msg("warning", "W_DATE_YEAR_GUESSED", "date",
                             f"The year is written once, so {d!r} was read as {span[0]} to {span[1]}. If that is wrong, write both years.",
                             f"年が1つだけなので、{d!r} を {span[0]} から {span[1]} までと読みました。ちがう時は、両方に年を書いてください。"))
    return True, span


_MAX_YEN = 10 ** 15       # longer numbers are a mistake, and could not be written back as JSON


def _int(v, unit="円"):
    """A whole number within reason. See _whole for what is read."""
    n = _whole(v, unit)
    if abs(n) >= _MAX_YEN:
        raise ValueError
    return n


def _whole(v, unit):
    """Whole number. unit is what may follow it: 円 for money, % for a rate. 5997.0, "5,997", "¥5,997", "5,997円" and "10%" are read; 5997.5 and "about 6000" are not."""
    if isinstance(v, bool):
        raise ValueError
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")) or v != int(v):
            raise ValueError
        return int(v)
    if isinstance(v, str):
        t = unicodedata.normalize("NFKC", v).strip().replace("\u2212", "-")
        t = re.sub(r"^[▲△]\s?", "-", t)                         # ▲1,000 is a minus sign in Japanese accounts
        if unit == "円":
            t = re.sub(r"^(-?)[¥\\](-?)", r"\1\2", t)
        t = re.sub(rf"\s?{unit}$", "", t)
        if re.fullmatch(r"-?(\d+|\d{1,3}(,\d{3})+)", t):
            return int(t.replace(",", ""))
    raise ValueError


_MARK_YES = {"true", "1", "yes", "y", "※", "*", "○", "〇", "◯", "はい", "軽減", "対象", "軽減税率", "軽減税率対象", "☆", "★", "軽", "有", "あり", "該当"}
_MARK_NO = {"", "false", "0", "no", "n", "いいえ", "なし", "無", "無し", "×", "x", "-", "対象外", "非対象", "標準", "標準税率", "none", "null"}


def _marked(v, field):
    """The "reduced" field: true/false, or the words people write in that column. Returns (marked, sure).

    A word that is not on the lists counts as a mark, as it did before 0.3.0; the caller then asks the person to confirm.
    """
    if v is None or isinstance(v, (bool, int, float)):
        return bool(v), True
    if not isinstance(v, str):
        raise ValueError(f"{field} must be true or false")
    t = unicodedata.normalize("NFKC", str(v)).strip().lower()
    if t in _MARK_YES:
        return True, True
    if t in _MARK_NO:
        return False, True
    return True, False


def _marked_in_text(desc):
    """The reduced-rate mark seems to be written in the item's own text (※ お茶, お茶※, お茶(軽減税率対象)).

    A ※ can also start an ordinary note, so the caller tells the person to confirm what it means.
    """
    t = re.sub(r"\s", "", unicodedata.normalize("NFKC", str(desc or "")))
    if re.search(r"(対象|適用)(除?外|前)|(軽減(税率)?|対象|適用)[^、。(※]{0,4}?(なし|無し|ない|いいえ|ありません)|非軽減|非対象|標準税率", t) or not re.sub(r"[※*()]", "", t):
        return False
    return bool(t[0] in "※*" or t[-1] in "※*" or re.search(r"※\(|\(※\)|[\[(]軽減?[\])]|軽減税率?(対象|適用)|軽減対象|軽減(税率)?[81]%", t))


def _adds_up(parts, want):
    """Can some of these lines add up to want? All of them, or any choice among the first 12."""
    if sum(parts) == want or want in parts:
        return True
    sums = {0}
    for p in parts[:12]:
        sums |= {x + p for x in sums}
    return want in sums


def _party(v, field):
    """issuer / buyer: an object, or just the name."""
    if v is None:
        return {}
    if isinstance(v, str):
        return {"name": v}
    if not isinstance(v, dict):
        raise ValueError(f"{field} must be an object with a name")
    return v


def _rows(v, field):
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
        raise ValueError(f"{field} must be a list of objects")
    return v


def _check_rate_period(rate, amount, span, field, msgs):
    """The 1% rate for food and drink exists only from 2027-04-01 to 2029-03-31."""
    if span is None:
        return
    first, last = span
    if rate == 1 and (last < FOOD_1PCT_FROM or first > FOOD_1PCT_TO):
        # a return or discount for a sale made in the 1% period is still 1%, so a minus line is only a warning
        level = "warning" if amount < 0 and first > FOOD_1PCT_TO else "error"
        more, more_ja = (("A return or discount keeps the rate of the original sale, so check the date of that sale.",
                          "返品や値引きは、元の売上の税率のままです。元の売上の日付を確かめてください。") if level == "warning" else
                         ("Food and drink outside that period is 8%.", "その外の日の飲食料品は8%です。"))
        msgs.append(_msg(level, "E_RATE_PERIOD" if level == "error" else "W_RATE_PERIOD", field,
                         "The 1% rate is for food and drink delivered from 2027-04-01 to 2029-03-31. The date on this invoice is outside that. " + more,
                         "税率1%は、2027年4月1日から2029年3月31日までに引き渡す飲食料品の税率です。この請求書の日付はその外です。" + more_ja))
    elif rate == 8 and first >= FOOD_1PCT_FROM and last <= FOOD_1PCT_TO:
        msgs.append(_msg("warning", "W_RATE_8_IN_1PCT_PERIOD", field,
                         "Food and drink delivered from 2027-04-01 to 2029-03-31 is taxed at 1%, not 8%. 8% is still right for "
                         "subscribed newspapers, for a few contracts and mail orders made before 2027, and for returns of earlier sales.",
                         "2027年4月1日から2029年3月31日までに引き渡す飲食料品は、8%ではなく1%です。8%のままでよいのは、"
                         "定期購読の新聞、2027年より前の一部の契約と通信販売、前の売上の返品などです。"))


def check_invoice(inv, rounding=None, policy=None, role="issue"):
    """Check one invoice. Returns {ok, errors, warnings, required_items, by_rate, policy_check}.

    policy: your company's rule {"rounding": ..., "price_basis": ...} (see policy.py). When it is set, it wins over
            the invoice's own "rounding" field, and the invoice is compared with it.
    role:   "issue"   = an invoice you send. Not following your rule is an error.
            "receive" = an invoice a supplier sent you. Their method may differ legally; the difference is a warning
                        that says which method they used and how many yen it moves.

    inv = {
      "issuer": {"name": str, "registration_number": "T1234567890123"},
      "date": "2026-10-28" | "令和8年10月28日" | {"from": ..., "to": ...},
      "buyer": {"name": str},
      "price_basis": "exclusive" | "inclusive",          # amounts are before tax / tax included
      "items": [{"description": str, "amount": int, "rate": 10 | 8 | 1 | 0, "reduced": bool}],   # 0 = 非課税・不課税
      "totals": [{"rate": 10, "amount": int, "tax": int}],
      "rounding": "floor" | "half_up" | "ceil"            # optional; if absent any of the three is accepted
    }
    """
    if not isinstance(inv, dict):
        raise ValueError("invoice must be an object")
    msgs = []
    req = {}
    issuer = _party(inv.get("issuer"), "issuer")
    rn = check_registration_number(issuer.get("registration_number"))
    msgs += rn["messages"]
    has_name = bool(str(issuer.get("name") or "").strip())
    if not has_name:
        msgs.append(_msg("error", "E_ISSUER_NAME_MISSING", "issuer.name", "Issuer name is missing (required item 1).",
                         "発行者の氏名・名称がありません(記載事項1)。"))
    req["1_issuer_and_registration_number"] = has_name and rn["valid_format"]
    req["2_transaction_date"], span = _check_date(inv, msgs)

    basis = inv.get("price_basis") or "exclusive"
    basis = {"税抜": "exclusive", "税抜き": "exclusive", "税込": "inclusive", "税込み": "inclusive"}.get(str(basis), basis)
    if basis not in ("exclusive", "inclusive"):
        raise ValueError("price_basis must be 'exclusive' or 'inclusive'")
    if role not in ("issue", "receive"):
        raise ValueError("role must be 'issue' or 'receive'")
    if policy:
        if inv.get("rounding") and inv.get("rounding") != policy["rounding"]:
            msgs.append(_msg("warning", "W_INVOICE_ROUNDING_IGNORED", "rounding",
                             f"The invoice says rounding={inv.get('rounding')!r}; the company policy ({policy['rounding']}) is used instead.",
                             f"請求書側の端数処理の指定({inv.get('rounding')})は使わず、社内規則({policy['rounding']})で検査しました。"))
        rounding = None                       # check against all methods first, then compare with the policy below
    else:
        rounding = rounding or inv.get("rounding")
    if rounding is not None and rounding not in ROUNDINGS:
        raise ValueError(f"rounding must be one of {ROUNDINGS}")

    items = _rows(inv.get("items"), "items")
    item_ok = bool(items)
    if not items:
        msgs.append(_msg("error", "E_ITEMS_MISSING", "items", "No line items (required item 3).", "取引の内容がありません(記載事項3)。"))
    sums, line_tax, zero, zeros, rate_seen = {}, {}, None, [], set()
    for i, it in enumerate(items):
        f = f"items[{i}]"
        if not str(it.get("description") or "").strip():
            msgs.append(_msg("error", "E_ITEM_DESCRIPTION_MISSING", f + ".description", "Line item has no description.",
                             "取引の内容(品名など)が空です。"))
            item_ok = False
        try:
            amt = _int(it.get("amount"))
            rate = _int(it.get("rate"), "%")
        except ValueError:
            raise ValueError(f"{f}: amount and rate must be whole numbers of 15 digits or fewer (10 for 10%, 0 for a line outside the tax such as 非課税); got amount={it.get('amount')!r}, rate={it.get('rate')!r}")
        if rate == 0:                         # 非課税・不課税: allowed on the invoice, but not part of the per-rate totals
            zero = (zero or 0) + amt
            zeros.append(amt)
            continue
        if rate not in RATES:
            msgs.append(_msg("error", "E_RATE_INVALID", f + ".rate",
                             f"Rate must be 10, 8 or 1 (0 for a line outside the tax); got {rate}.",
                             f"税率は10、8、1のどれかです(税の対象でない行は0)。入力: {rate}"))
            item_ok = False
            continue
        if (rate, amt < 0) not in rate_seen:  # say it once per rate, not once per line
            rate_seen.add((rate, amt < 0))
            _check_rate_period(rate, amt, span, f + ".rate", msgs)
        reduced, sure = _marked(it.get("reduced"), f + ".reduced")
        if not sure and "word" not in rate_seen:
            rate_seen.add("word")
            msgs.append(_msg("warning", "W_MARK_UNCLEAR", f + ".reduced",
                             "reduced should be true or false. Words other than the usual ones (such as ※, ○, 対象外) were read as marked, here and on any other line. Please confirm.",
                             "reduced は true か false で入れてください。よくある言葉(※、○、対象外など)のほかは、この行もほかの行も「印あり」と読みました。確かめてください。"))
        if rate in REDUCED_RATES and not reduced and it.get("reduced") is None and _marked_in_text(it.get("description")):
            reduced = True
            if "text" not in rate_seen:
                rate_seen.add("text")
                msgs.append(_msg("warning", "W_MARK_FROM_TEXT", f + ".description",
                                 "The reduced-rate mark was read from the item's text. Confirm that it means the reduced rate on this "
                                 "invoice, then send reduced: true.",
                                 "軽減税率の印を、品目の文から読みました。この請求書で、その印が軽減税率の意味かを確かめて、reduced を true にしてください。"))
        if rate in REDUCED_RATES and not reduced:
            msgs.append(_msg("error", "E_REDUCED_NOT_MARKED", f + ".reduced",
                             f"{rate}% item is not marked as reduced-rate (required item 3: mark reduced-rate items, e.g. ※). "
                             "If the invoice has a mark, send reduced: true.",
                             f"{rate}%の品目に軽減税率の対象である印(※など)がありません(記載事項3)。請求書に印があるなら、reduced を true にしてください。"))
            item_ok = False
        if rate == 10 and reduced:
            msgs.append(_msg("error", "E_REDUCED_RATE_MISMATCH", f + ".reduced", "Item is marked reduced-rate but has rate 10.",
                             "軽減税率の印があるのに税率が10%です。"))
            item_ok = False
        sums[rate] = sums.get(rate, 0) + amt
        line_tax.setdefault(rate, {r: 0 for r in ROUNDINGS})
        for r in ROUNDINGS:
            line_tax[rate][r] += expected_tax(amt, rate, basis, r)
    req["3_description_and_reduced_mark"] = item_ok

    totals = {}
    for j, t in enumerate(_rows(inv.get("totals"), "totals")):
        row = dict(t)
        for k in ("rate", "amount", "tax"):
            if k != "rate" and (row.get(k) is None or row.get(k) == ""):
                row[k] = None
                continue
            try:
                row[k] = _int(row.get(k), "%" if k == "rate" else "円")
            except ValueError:
                raise ValueError(f"totals[{j}].{k} must be a whole number of 15 digits or fewer; got {row.get(k)!r}")
        if row["rate"] in totals:
            raise ValueError(f"totals has more than one row for {row['rate']}%. Give one row per rate.")
        totals[row["rate"]] = row
    if zero is not None and not sums and not any(m["code"] == "E_RATE_INVALID" for m in msgs):
        if not any(t["tax"] for t in totals.values()):
            raise ValueError("every line has rate 0 (outside the tax). There is no consumption tax to check on this invoice.")
        for rate, t in totals.items():
            if rate and t["tax"]:
                msgs.append(_msg("error", "E_TAX_ON_ZERO_RATE", f"totals[{rate}].tax",
                                 f"The invoice states {t['tax']} yen of tax at {rate}%, but every line is outside the tax (rate 0).",
                                 f"{rate}%の消費税額 {t['tax']} 円がありますが、品目は全部、税の対象外(0)です。"))
    t_ok, x_ok, by_rate = bool(sums), bool(sums), []
    for rate in sorted(sums, reverse=True):
        exp = {r: expected_tax(sums[rate], rate, basis, r) for r in ROUNDINGS}
        row = {"rate": rate, "items_total": sums[rate], "expected_tax": exp, "line_rounding_tax": line_tax[rate],
               "stated_amount": None, "stated_amount_basis": None, "stated_tax": None, "matched_rounding": None}
        by_rate.append(row)
        t = totals.get(rate)
        if t is None:
            msgs.append(_msg("error", "E_TOTAL_BY_RATE_MISSING", "totals",
                             f"No total for the {rate}% rate (required items 4 and 5).",
                             f"{rate}%の合計と税額の行がありません(記載事項4・5)。"))
            t_ok = x_ok = False
            continue
        if t.get("amount") is None:
            msgs.append(_msg("error", "E_TOTAL_BY_RATE_MISSING", f"totals[{rate}].amount", f"No total amount for {rate}%.",
                             f"{rate}%の合計額がありません(記載事項4)。"))
            t_ok = False
        else:
            row["stated_amount"] = t["amount"]
            # The per-rate total may be written before or after tax, whichever way the lines are written.
            other = None if t.get("tax") is None else sums[rate] + (t["tax"] if basis == "exclusive" else -t["tax"])
            if t["amount"] == sums[rate]:
                row["stated_amount_basis"] = basis if t.get("tax") else "both"      # with 0 yen of tax the two are the same
            elif t["amount"] == other:
                row["stated_amount_basis"] = "inclusive" if basis == "exclusive" else "exclusive"
                extra = t["amount"] - sums[rate]
                if extra and _adds_up(zeros, extra):
                    msgs.append(_msg("warning", "W_TOTAL_UNCLEAR", f"totals[{rate}].amount",
                                     f"{rate}% total {t['amount']} fits two readings: with the tax, or with {extra} yen outside the tax added. "
                                     "The second one is wrong. Check which it is.",
                                     f"{rate}%の合計額 {t['amount']} は、税込の額とも、税の対象外の {extra} 円を足した額とも読めます。後の方なら誤りです。"))
            else:
                msgs.append(_msg("error", "E_TOTAL_MISMATCH", f"totals[{rate}].amount",
                                 f"{rate}% total is {t['amount']} but the items add up to {sums[rate]}"
                                 + ("." if other is None else f" ({other} {'with' if basis == 'exclusive' else 'without'} the stated tax).")
                                 + (f" It looks like the {zero} yen outside the tax was added in." if zero and t["amount"] == sums[rate] + zero else ""),
                                 f"{rate}%の合計額 {t['amount']} が品目の合計 {sums[rate]} と合いません。"
                                 + (f"税の対象外の {zero} 円が入っているようです。" if zero and t["amount"] == sums[rate] + zero else "")))
                t_ok = False
        if t.get("tax") is None:
            msgs.append(_msg("error", "E_TAX_MISSING", f"totals[{rate}].tax", f"No consumption tax for {rate}% (required item 5).",
                             f"{rate}%の消費税額がありません(記載事項5)。"))
            x_ok = False
            continue
        row["stated_tax"] = st = t["tax"]
        allowed = [rounding] if rounding else list(ROUNDINGS)
        hit = [r for r in allowed if exp[r] == st]
        if hit:
            row["matched_rounding"] = hit[0]
            continue
        x_ok = False
        if any(line_tax[rate][r] == st for r in allowed):
            msgs.append(_msg("error", "E_TAX_LINE_ROUNDING", f"totals[{rate}].tax",
                             f"{rate}% tax {st} equals the sum of per-line rounded taxes. The rule is to round once per "
                             f"invoice per rate: expected {', '.join(f'{exp[r]} ({r})' for r in allowed)}.",
                             f"{rate}%の税額 {st} は品目ごとに端数処理した合計です。端数処理は1つの請求書につき税率ごとに1回: "
                             f"正しくは {', '.join(f'{exp[r]}({r})' for r in allowed)}。"))
        else:
            flip = "inclusive" if basis == "exclusive" else "exclusive"
            fits = any(expected_tax(sums[rate], rate, flip, r) == st for r in allowed)
            msgs.append(_msg("error", "E_TAX_MISMATCH", f"totals[{rate}].tax",
                             f"{rate}% tax {st} does not match: expected {', '.join(f'{exp[r]} ({r})' for r in allowed)}."
                             + (f" It fits if the line amounts are {'with' if flip == 'inclusive' else 'before'} tax; if so, set price_basis to {flip}." if fits else ""),
                             f"{rate}%の税額 {st} が合いません。正しくは {', '.join(f'{exp[r]}({r})' for r in allowed)}。"
                             + (f"金額が{_BJA[flip]}なら合います。その時は price_basis を {flip} にしてください。" if fits else "")))
    if len({r["stated_amount_basis"] for r in by_rate} - {None, "both"}) > 1:
        msgs.append(_msg("warning", "W_TOTAL_BASIS_MIXED", "totals",
                         "Some per-rate totals are written with tax and some before tax. Write them all the same way.",
                         "税率ごとの合計に、税込と税抜が混ざっています。どちらかにそろえてください。"))
    if 0 in totals:
        z = totals.pop(0)
        if z["tax"]:
            msgs.append(_msg("error", "E_TAX_ON_ZERO_RATE", "totals[0].tax", "A total outside the tax (rate 0) has consumption tax on it.",
                             "税の対象外(0)の合計に、消費税額が付いています。"))
        if z["amount"] is not None and z["amount"] != (zero or 0):
            msgs.append(_msg("error", "E_TOTAL_MISMATCH", "totals[0].amount",
                             f"The total outside the tax is {z['amount']} but the rate 0 lines add up to {zero or 0}.",
                             f"税の対象外の合計額 {z['amount']} が、その品目の合計 {zero or 0} と合いません。"))
    for rate in totals:
        if rate not in sums:
            msgs.append(_msg("warning", "W_TOTAL_WITHOUT_ITEMS", "totals", f"Total row for {rate}% has no items.",
                             f"{rate}%の合計行がありますが、その税率の品目がありません。"))
    req["4_total_per_rate_with_rate"] = t_ok
    req["5_tax_per_rate"] = x_ok
    buyer = _party(inv.get("buyer"), "buyer")
    req["6_buyer_name"] = bool(str(buyer.get("name") or "").strip())
    if not req["6_buyer_name"]:
        msgs.append(_msg("error", "E_BUYER_MISSING", "buyer.name", "Buyer name is missing (required item 6).",
                         "交付を受ける事業者(買い手)の氏名・名称がありません(記載事項6)。"))
    policy_check = _compare_policy(policy, role, basis, by_rate, msgs) if policy else None
    errors = [m for m in msgs if m["level"] == "error"]
    warnings = [m for m in msgs if m["level"] == "warning"]
    return {"ok": not errors, "errors": errors, "warnings": warnings, "required_items": req, "policy_check": policy_check,
            "registration_number": {k: rn[k] for k in ("normalized", "valid_format", "corporate_check_digit_ok")},
            "by_rate": by_rate, "outside_tax_total": zero, "price_basis": basis,
            "not_checked": ["whether the registration number is currently registered (needs the NTA site)",
                            "whether each item really belongs to the rate written on it (for example, whether it counts as food)",
                            "simplified invoices (適格簡易請求書) and other special cases"]}


_RJA = {"floor": "切捨て", "half_up": "四捨五入", "ceil": "切上げ"}
_BJA = {"exclusive": "税抜", "inclusive": "税込"}


def _compare_policy(policy, role, basis, by_rate, msgs):
    """Compare what the invoice did with the company rule, rate by rate."""
    level = "error" if role == "issue" else "warning"
    pr, pb = policy["rounding"], policy["price_basis"]
    rows = []
    if basis != pb:
        msgs.append(_msg(level, "E_POLICY_PRICE_BASIS" if level == "error" else "W_POLICY_PRICE_BASIS", "price_basis",
                         f"Amounts are {basis}; the company policy is {pb}.",
                         f"金額は{_BJA[basis]}で書かれていますが、社内規則は{_BJA[pb]}です。"))
    for row in by_rate:
        used = row["matched_rounding"]
        ours = row["expected_tax"][pr]
        diff = None if row["stated_tax"] is None else row["stated_tax"] - ours
        rows.append({"rate": row["rate"], "invoice_rounding": used, "policy_rounding": pr,
                     "stated_tax": row["stated_tax"], "tax_by_policy": ours, "difference": diff,
                     "same": used is not None and row["stated_tax"] == ours})
        if used is not None and row["stated_tax"] != ours:
            msgs.append(_msg(level, "E_POLICY_ROUNDING" if level == "error" else "W_POLICY_ROUNDING", f"totals[{row['rate']}].tax",
                             f"{row['rate']}% tax {row['stated_tax']} uses {used}; the company policy is {pr} "
                             f"({ours}), a difference of {diff:+d} yen.",
                             f"{row['rate']}%の税額 {row['stated_tax']} は{_RJA[used]}で計算されています。社内規則は{_RJA[pr]}"
                             f"({ours}円)なので、{diff:+d}円ずれます。"))
    return {"policy": policy, "role": role, "by_rate": rows,
            "same": basis == pb and all(r["same"] for r in rows)}
