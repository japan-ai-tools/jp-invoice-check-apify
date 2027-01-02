"""Reads a Japanese invoice from a PDF that holds text, and turns it into the object that check_invoice takes.

The rule here: never let a bad reading look like a good invoice. Everything that was read is returned, so a person can compare it with
the page, and the amounts are added up and compared with the grand total printed on the invoice. When they differ, `reading` says "unsure".
Needs pdfplumber. Scans and photos hold no text and are refused.
"""
import io
import logging
import re
import unicodedata

NUM = r"[-▲△−]?\s*[¥\\]?\s*\d{1,3}(?:,\d{3})+|[-▲△−]?\s*[¥\\]?\s*\d+"
MONEY = re.compile(rf"(?<![\d.,])({NUM})(?![\d,]*[%.\d])")
RATE = re.compile(r"(?<!\d)(10|8|1)(?:\.0)?\s*%")
DATE = re.compile(r"((?:20\d\d)\s*[年/.-]\s*\d{1,2}\s*[月/.-]\s*\d{1,2}\s*日?|(?:令和|R)\s*(?:\d{1,2}|元)\s*[年/.-]\s*\d{1,2}\s*[月/.-]\s*\d{1,2}\s*日?)")
REG = re.compile(r"T\s*[-:]?\s*(\d(?:[\s-]?\d){8,16})(?!\d)")
CORP = r"(?:株式会社|有限会社|合同会社|合資会社|合名会社|一般社団法人|一般財団法人|社会福祉法人|医療法人|学校法人|\(株\)|\(有\)|\(同\))"
HEAD = re.compile(r"^(品名|品目|品番|商品|商品名|摘要|内容|項目|件名|取引内容|明細|作業内容|工事名|名称|品名・規格|ご請求内容|但し書き)")
AMOUNT = re.compile(r"^(税込|税抜)?(金額|小計|合計金額|価格)")
STOP = re.compile(r"小計|合計|総計|消費税|内税|外税|対象|税率別|備考|振込|お支払|支払期限|登録番号")
END = re.compile(r"^(小計|合計|総計|消費税|税抜(金額|合計|計)|税込(金額|合計|計)|\(?内(訳|消費税)|(10|8|1)%(対象|消費税|計|$|\()|ご?請求(金額|額))")
LATER = re.compile(r"支払|振込|期限|期日|締")
MARK = re.compile(r"[※*☆★◎●]|\(軽\)|軽減|\[軽\]")
MAX_PAGES = 20


class Unreadable(ValueError):
    """The PDF could not be read as an invoice. The sentence says why and what to do."""


def _n(s):
    return unicodedata.normalize("NFKC", s or "").replace("\u3000", " ").replace("‧", "・").replace("･", "・").strip()


def _int(s):
    s = re.sub(r"[\s¥\\,円]", "", s)
    neg = bool(re.match(r"[-▲△−]", s))
    d = re.sub(r"\D", "", s)
    return (-int(d) if neg else int(d)) if d else None


def _money(text):
    return [_int(m[1]) for m in MONEY.finditer(text)]


def _lines(page):
    """Lines of the page, each a list of words (text, x0, x1, top). Words far apart stay apart, so two blocks side by side do not mix."""
    words = [{"t": _n(w["text"]), "x0": w["x0"], "x1": w["x1"], "top": w["top"], "h": w["bottom"] - w["top"]}
             for w in page.extract_words(x_tolerance=2, y_tolerance=3, keep_blank_chars=False) if _n(w["text"])]
    words.sort(key=lambda w: (w["top"] + w["h"] / 2, w["x0"]))
    out = []
    for w in words:
        mid = w["top"] + w["h"] / 2
        if out and abs(out[-1]["mid"] - mid) < max(3, 0.45 * min(w["h"], out[-1]["h"])):
            out[-1]["w"].append(w)
        else:
            out.append({"mid": mid, "h": w["h"], "w": [w]})
    for ln in out:
        ln["w"].sort(key=lambda w: w["x0"])
        segs = []
        for w in ln["w"]:
            if segs and w["x0"] - segs[-1]["x1"] < 1.6 * ln["h"]:
                gap = " " if w["x0"] - segs[-1]["x1"] > 0.15 * ln["h"] else ""
                segs[-1]["t"] += gap + w["t"]
                segs[-1]["x1"] = w["x1"]
            else:
                segs.append(dict(w))
        ln["s"] = segs
        ln["t"] = "  ".join(s["t"] for s in segs)
    return out


def _squeeze(s):
    return re.sub(r"(?<=[^\x00-\x7f])\s+(?=[^\x00-\x7f])", "", s)


def _table_rows(tables, state):
    """Items from ruled tables. `state` keeps the columns for a table that goes on over the page without repeating its header."""
    found = []
    for tb in tables:
        want = state.get("n")
        if state.get("open") and want and len(tb[0]) != want:   # the last rows share a grid with the totals, which adds empty columns
            tb = [x if len(x := [c for c in r if c is not None]) == want else r for r in tb]
        rows = [[_squeeze(_n(c).replace("\n", " ")) for c in r] for r in tb]
        for i, r in enumerate(rows):
            cols = _columns(r)
            if cols:
                state["cols"], state["n"], state["open"] = cols, len(r), True
                got = _from_rows(rows[i + 1:], cols, state)
                found += got
                break
        else:
            if state.get("open") and rows and len(rows[0]) == state["n"]:
                found += _from_rows(rows, state["cols"], state)
    return found


def _rate_table(tables):
    """Totals written with the rates side by side: | | 10%対象 | 8%対象 | / | 税抜金額 | ... | / | 消費税額 | ... |"""
    for tb in tables:
        rows = [[re.sub(r"\s", "", _n(c)) for c in r] for r in tb]
        for i, r in enumerate(rows):
            at = {j: int(m[1]) for j, c in enumerate(r) if (m := re.match(r"^(?:税率)?(10|8|1)%(?:対象)?(?:計|額|分)?$", c))}
            if not at or any(_money(RATE.sub(" ", c)) for c in r):
                continue
            net, tax, gross = {}, {}, {}
            for q in rows[i + 1:]:
                label = q[0] if q else ""
                to = tax if re.search(r"消費税|税額", label) else gross if "税込" in label else net if re.search(r"税抜|対象|金額|小計|計", label) else None
                if to is not None:
                    for j, rate in at.items():
                        n = _money(q[j]) if j < len(q) else []
                        if n:
                            to.setdefault(rate, n[-1])
            if tax and (net or gross):
                base = net or gross
                return {x: {k: v for k, v in (("amount", base.get(x)), ("tax", tax.get(x))) if v is not None} for x in base}
    return {}


def _columns(cells):
    """Which column is what, or None when this is not the header of the item table."""
    c = [re.sub(r"\s", "", x or "") for x in cells]
    desc = next((i for i, x in enumerate(c) if HEAD.match(x)), None)
    amts = [i for i, x in enumerate(c) if AMOUNT.match(x)]
    if desc is None or not amts:
        return None
    a = amts[0]
    for i in amts:                                   # 金額(税抜) and 金額(税込) side by side: the one before tax
        if "税抜" in c[i]:
            a = i
    rate = next((i for i, x in enumerate(c) if re.match(r"^(消費)?税率|^税区分|^税$", x)), None)
    mark = next((i for i, x in enumerate(c) if re.match(r"^(軽減|軽税|軽|※|印)", x)), None)
    gross = "inclusive" if "税込" in c[a] else "exclusive" if "税抜" in c[a] else None
    return {"desc": desc, "amount": a, "rate": rate, "mark": mark, "gross": gross}


def _from_rows(rows, cols, state=None):
    out = []
    for r in rows:
        get = lambda k: (r[cols[k]] or "") if cols.get(k) is not None and cols[k] < len(r) else ""
        d, a = get("desc"), get("amount")
        first = next((re.sub(r"\s", "", x) for x in r if x and x.strip()), "")
        if END.match(first):
            if state is not None:
                state["open"] = False
            break
        nums = _money(a)
        if not d and not nums:
            continue
        if not nums:                                 # a second line of the description
            if out and d and not any(_money(x or "") for i, x in enumerate(r) if i != cols["desc"]):
                out[-1]["description"] += " " + d
            continue
        rt = RATE.search(get("rate")) or (re.fullmatch(r"\s*(10|8|1)\s*", get("rate")) if cols.get("rate") is not None else None)
        zero = bool(re.search(r"非課税|不課税|対象外|^0%?$", get("rate")))
        mk = bool(MARK.search(d) or MARK.search(get("rate")) or MARK.search(get("mark")) or re.search(r"[○〇]", get("mark")))
        out.append({"description": d, "amount": nums[-1], "rate": 0 if zero else int(rt[1]) if rt else None, "marked": mk, "gross": cols["gross"]})
    return out


def _loose_rows(lines):
    """Items from tables without rules: the header's words give the columns, and each number goes to the nearest one."""
    for i, ln in enumerate(lines):
        segs = [dict(w, t=re.sub(r"\s", "", w["t"])) for w in ln["s"]]
        numbered = False
        for w in segs:                               # "No 品名" printed so close that it reads as one word
            m = re.match(r"(No\.?|番号|項番|#|日付|月日)(?=\D)(.+)$", w["t"], re.I)
            if m and HEAD.match(m[2]):
                w["t"], numbered = m[2], True
        cols = _columns([s["t"] for s in segs])
        if not cols:
            continue
        right = [(s["x0"] + s["x1"]) / 2 for s in segs]
        rows, miss = [], 0
        for nx in lines[i + 1:]:
            row = [""] * len(segs)
            for w in nx["s"]:
                txt, c = w["t"], (w["x0"] + w["x1"]) / 2
                if w["x0"] < segs[cols["desc"]]["x1"] + 40 and not re.fullmatch(rf"(?:{NUM})\s*円?", txt) and cols["desc"] <= 1:
                    k = cols["desc"]
                else:
                    k = min(range(len(segs)), key=lambda j: min(abs(right[j] - c), abs(segs[j]["x1"] - w["x1"]), abs(segs[j]["x0"] - w["x0"])))
                row[k] = (row[k] + " " + txt).strip()
            if STOP.search(re.sub(r"\s", "", nx["t"])[:14]) and not row[cols["amount"]] == "" or re.match(r"(小計|合計|消費税|10%|8%|1%|税率)", re.sub(r"\s", "", nx["t"])):
                break
            rows.append(row)
            miss = 0 if _money(row[cols["amount"]]) else miss + 1
            if miss > 3:
                break
        got = _from_rows(rows, cols)
        if numbered and got and all(re.match(rf"{k}(?!\d)", x["description"]) for k, x in enumerate(got, 1)):
            for k, x in enumerate(got, 1):
                x["description"] = x["description"][len(str(k)):].strip(" .")
        if got:
            return got
    return []


def _totals(lines):
    """Per-rate totals {rate: {"amount", "tax"}}, the plain subtotal, the grand total, and whether per-rate amounts are written with tax."""
    per, sub, grand, tax_all, basis = {}, None, None, None, None
    hdr = None
    for ln in lines:
        t = re.sub(r"(?<=\d)\s*,\s*(?=\d{3})", ",", ln["t"])
        flat = re.sub(r"\s", "", t)
        nums = _money(RATE.sub(" ", t))
        if re.search(r"税率", flat) and re.search(r"対象|金額|合計", flat) and re.search(r"消費税|税額", flat) and not nums:
            hdr = True
            if "税込" in flat:
                basis = "inclusive"
            elif "税抜" in flat:
                basis = "exclusive"
            continue
        rates = [int(m[1]) for m in RATE.finditer(t)]
        if len(rates) == 1 and nums:
            r, slot = rates[0], per.setdefault(rates[0], {})
            about_tax = re.search(r"消費税|税額|内税|外税", flat)
            about_sum = re.search(r"対象|計|税抜|税込", flat)
            if (hdr or about_sum) and len(nums) >= 2 and (hdr or about_tax):
                slot.setdefault("amount", nums[0])
                slot.setdefault("tax", nums[1])
            elif about_tax and not re.search(r"対象額?計?[:¥\\\d]", flat):
                slot.setdefault("tax", nums[-1])
            elif about_sum:
                slot.setdefault("amount", nums[-1])
            elif not slot:
                per.pop(r)
            if re.search(r"税込", flat) and r in per:
                basis = basis or "inclusive"
            elif re.search(r"税抜", flat) and r in per:
                basis = basis or "exclusive"
            continue
        if not nums:
            continue
        if re.search(r"小計|税抜合計|税抜金額", flat) and sub is None:
            sub = nums[-1]
        elif re.search(r"消費税", flat) and not rates and tax_all is None:
            tax_all = nums[-1]
        elif re.search(r"合計|総計|請求金額|請求額|税込", flat):
            grand = nums[-1] if grand is None else max(grand, nums[-1])
    return per, sub, grand, tax_all, basis


def _names(lines, text):
    """(buyer, issuer). The buyer stands before 御中 / 様. The issuer is the company name nearest to the registration number."""
    buyer = issuer = None
    segs = [(k, re.sub(r"\s+", " ", s["t"]), s) for k, ln in enumerate(lines) for s in ln["s"]]
    for j, (k, s, w) in enumerate(segs):
        m = re.match(r"^(?:請求先|宛先|お客様名)?[::]?\s*(.{1,60}?)\s*(御中|様|殿)$", s)
        if m and not re.search(r"お客$|担当|^(御|ご)", m[1]):
            buyer = m[1]
            break
        if s in ("御中", "様", "殿"):
            prev = [x for x in segs if x[0] == k and x[2]["x1"] <= w["x0"]]
            if prev:
                buyer = prev[-1][1]
                break
    reg = next(((k, w) for k, s, w in segs if REG.search(s) or "登録番号" in s), None)
    bad = re.compile(r"銀行|信用金庫|支店|口座|名義|御中|様$|殿$|登録番号|TEL|FAX|〒|@|http|請求書|請求金額|合計|担当|備考", re.I)
    cands = []
    for k, s, w in segs:
        m = re.match(r"^(?:発行者|発行元|請求元|会社名|事業者名|屋号|氏名)[::]?\s*(.+)$", s)
        if m and not bad.search(m[1]):
            cands.append((-5, m[1]))
        elif re.search(CORP, s) and not bad.search(s) and not (buyer and buyer in s) and len(s) <= 50:
            cands.append((abs(k - reg[0]) + abs(w["x0"] - reg[1]["x0"]) / 60 if reg else k, s))
    if cands:
        issuer = min(cands, key=lambda c: c[0])[1]
    elif reg:                                        # a sole trader has no 株式会社: the line above the registration number or the address, in the same block
        near = [(k, s) for k, s, w in segs if reg[0] - 7 <= k < reg[0] and min(abs(w["x0"] - reg[1]["x0"]), abs(w["x1"] - reg[1]["x1"])) < 60 and not bad.search(s)
                and not MONEY.search(s) and not DATE.search(s) and s != buyer and not re.search(r"[都道府県市区町村]\S*\d|ビル|丁目|番地", s)]
        if near:
            issuer = near[0][1]
    return buyer, issuer


def _date(lines):
    best = None
    for k, ln in enumerate(lines):
        for m in DATE.finditer(ln["t"]):
            before = re.sub(r"\s", "", ln["t"][:m.start()])[-10:]
            if LATER.search(before):
                continue
            rank = 0 if re.search(r"取引(年月)?日|納品日|引渡|作業日|工事完了|売上日", before) else 1 if re.search(r"請求日|発行日|日付|年月日", before) else 2
            if best is None or rank < best[0]:
                best = (rank, re.sub(r"\s", "", m[1]))
    if not best:
        return None
    d = best[1]
    m = re.match(r"(?:令和|R)(\d+|元)\D(\d+)\D(\d+)", d)
    if m:
        y = 2018 + (1 if m[1] == "元" else int(m[1]))
        return f"{y:04d}-{int(m[2]):02d}-{int(m[3]):02d}"
    m = re.match(r"(20\d\d)\D(\d+)\D(\d+)", d)
    return f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}"


def _fit_rates(items, per):
    """Lines without a rate on an invoice with two rates: when exactly one way of sharing them out gives the written totals, take it."""
    blank = [it for it in items if it["rate"] is None and not it["marked"]]
    low = [r for r in per if r != 10 and "amount" in per[r]]
    if len(per) != 2 or len(low) != 1 or 10 not in per or not blank or len(blank) > 16 or any(it["rate"] is not None for it in items):
        return
    want = per[low[0]]["amount"] - sum(it["amount"] for it in items if it["marked"])
    if want <= 0:
        return
    hits = [m for m in range(1, 1 << len(blank)) if sum(it["amount"] for i, it in enumerate(blank) if m >> i & 1) == want]
    if len(hits) == 1:
        for i, it in enumerate(blank):
            it["rate"] = low[0] if hits[0] >> i & 1 else 10


def read(data):
    """(invoice, reading). `reading` = {"sure": bool, "why": [...], "grand_total": int or None, "pages": int}"""
    try:
        import pdfplumber
    except ImportError:
        raise Unreadable("PDF reading is not installed here. Send the invoice as JSON in `invoices`.") from None
    logging.getLogger("pdfminer").setLevel(logging.CRITICAL)        # its remarks about fonts would fill the log
    if not data[:1024].lstrip().startswith(b"%PDF"):
        raise Unreadable("the link did not give a PDF file. Open it in a private browser window: if a login page or a preview appears, it is not a direct link.")
    lines, items, text, state, grid = [], [], "", {}, {}
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            n = len(pdf.pages)
            if n > MAX_PAGES:
                raise Unreadable(f"the PDF has {n} pages. At most {MAX_PAGES} pages, and one invoice per PDF.")
            for p in pdf.pages:
                ls = _lines(p)
                text += "\n".join(x["t"] for x in ls) + "\n"
                tables = p.extract_tables() or []
                grid = grid or _rate_table(tables)
                items += _table_rows(tables, state) or ([] if items else _loose_rows(ls))
                lines += ls
    except Unreadable:
        raise
    except Exception as e:
        raise Unreadable(f"the PDF could not be opened ({type(e).__name__}). It may be damaged or locked with a password.") from None
    if len(re.sub(r"\s", "", text)) < 20:
        raise Unreadable("the PDF holds a picture, not text (a scan or a photo). Only PDFs made by invoicing software, Excel or a browser can be read.")
    regs = {re.sub(r"\D", "", m[1]) for m in REG.finditer(text)}
    if len({r for r in regs if len(r) == 13}) > 1 and len(re.findall(r"請求書", text)) > 1:
        raise Unreadable("the PDF seems to hold more than one invoice. Send one invoice per PDF.")
    why = []
    per, sub, grand, tax_all, tb = _totals(lines)
    per = grid or per
    buyer, issuer = _names(lines, text)
    if len(per) == 1:
        slot = next(iter(per.values()))
        if "amount" not in slot and sub is not None:
            slot["amount"] = sub
        if "tax" not in slot and tax_all is not None:
            slot["tax"] = tax_all
    only = next(iter(per)) if len(per) == 1 else None
    legend = re.search(r"(※|\*|☆|★|◎|●|\(軽\))[^\n]{0,12}軽減", text)
    rows, guessed = [], 0
    _fit_rates(items, per)
    for it in items:
        r = it["rate"]
        if r is None:
            low = next((x for x in (8, 1) if x in per), None)
            r = low if it["marked"] and low else only if only is not None else 10 if per else 10
            guessed += only is None and not (it["marked"] and low)
        rows.append({"description": it["description"], "amount": it["amount"], "rate": r, **({"reduced": bool(it["marked"])} if r in (8, 1) else {})})
    if guessed and len(per) > 1 and not legend:
        why.append("some lines show no tax rate, so they were read as 10%")
    gross = next((it["gross"] for it in items if it["gross"]), None)
    basis = gross
    if basis is None:                                # not written over the column: whichever way the lines fit the totals
        s = {r: sum(x["amount"] for x in rows if x["rate"] == r) for r in per}
        fit = lambda f: bool(per) and all("amount" in v and "tax" in v and abs(f(v, s[r])) <= 0 for r, v in per.items())
        taxed = lambda inc: bool(per) and all("tax" in v and abs(v["tax"] - s[r] * r / (100 + r if inc else 100)) <= 1 for r, v in per.items())
        basis = "inclusive" if taxed(True) and not taxed(False) else "exclusive"
        del fit
    inv = {"issuer": {"name": issuer or "", "registration_number": None}, "date": _date(lines), "buyer": {"name": buyer or ""}, "price_basis": basis,
           "items": rows, "totals": [{"rate": r, "amount": v.get("amount"), "tax": v.get("tax")} for r, v in sorted(per.items(), reverse=True)]}
    full = next((m[0] for m in REG.finditer(text)), None)
    if full:
        inv["issuer"]["registration_number"] = re.sub(r"[\s:-]", "", full)
    # Does what we read add up to what the page says at the end?
    if not rows:
        why.append("no table of items was found")
    if grand is None:
        why.append("no grand total was found to compare with")
    else:
        zero = sum(x["amount"] for x in rows if x["rate"] == 0)
        lines_sum = sum(x["amount"] for x in rows if x["rate"])
        tax = sum(v.get("tax") or 0 for v in per.values()) if per else tax_all or 0
        made = lines_sum + zero + (0 if basis == "inclusive" else tax)
        if made != grand:
            why.append(f"the lines that were read come to {made} yen with tax, but the page says {grand} yen")
    return inv, {"sure": not why, "why": why, "grand_total": grand, "pages": n}


def read_apart(data, limit_s=60):
    """`read` in a process of its own, so a strange PDF cannot stop or fill up the run."""
    import json
    import os
    import subprocess
    import sys
    try:
        p = subprocess.run([sys.executable, "-m", "jpinvoice.pdf_read"], input=data, capture_output=True, timeout=limit_s, check=False,
                           env={k: v for k, v in os.environ.items() if "TOKEN" not in k and "PASSWORD" not in k})
        out = json.loads(p.stdout.decode("utf-8"))
    except subprocess.TimeoutExpired:
        raise Unreadable(f"reading the PDF took over {limit_s} seconds.") from None
    except ValueError:
        raise Unreadable("the PDF could not be read.") from None
    if "unreadable" in out:
        raise Unreadable(out["unreadable"])
    return out["invoice"], out["reading"]


if __name__ == "__main__":
    import json
    import sys
    try:
        got = dict(zip(("invoice", "reading"), read(sys.stdin.buffer.read())))
    except Unreadable as e:
        got = {"unreadable": str(e)}
    sys.stdout.buffer.write(json.dumps(got, ensure_ascii=False).encode("utf-8", "replace"))
