"""Batch mode on Apify (a normal run, not Standby). Standard library only, except for reading PDFs (pdf_read.py needs pdfplumber).

Why: Apify tests every public Actor once a day with its default input. A Standby-only server never writes a
result, so the test would fail and the Actor would be marked "under maintenance". In a normal run this module
checks the invoices given in the input (or one built-in sample when the input has none), writes one dataset
item per invoice and exits.

- Standby runs (APIFY_META_ORIGIN == "STANDBY") keep serving MCP over HTTP as before.
- Charged: one `invoice-checked` event per invoice from the input that was checked. The built-in sample is free.
- An invoice in the wrong field (`invoice`, `data`, or the invoice itself as the input) stops the run before anything is
  charged. Otherwise the sample would be checked and its "ok" would look like the customer's own.
- An invoice that cannot be read (E_INPUT: a missing amount, a wrong shape) gets its own result item that says what to fix.
  It is not charged and does not stop the others. If none can be read, the run fails after writing those items.
- A PDF in `pdfUrls` is downloaded, read and checked like any other invoice. The result carries what was read. When the amounts read do not add up
  to the grand total on the page, the reading is not trusted: no verdict and no charge.
- Apify can start the same run again (it moves a run to another server, or a person resurrects it). The run writes down
  what it has done, so the second start does not charge again. If it stops at the very moment of charging, we lose the charge.
  If the input was changed before the second start, the run fails and says so: it never shows old results as if they were new.
- Input is read from the run's default key-value store (record INPUT); results go to the run's default dataset.
  Apify API: https://docs.apify.com/api/v2 . The token is read from the environment and never printed.
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

from datetime import datetime

from . import __version__
from . import policy as _policy
from .check import check_invoice
from .fetch import CannotGet, get
from .pdf_ja import ja
from .pdf_read import Unreadable, read_apart

API = "https://api.apify.com/v2"
MAX_INVOICES = 1000
MAX_PDFS = 100
MAX_POST = 4_000_000            # bytes of results sent at once. Apify refuses more than 5 MB (https://docs.apify.com/api/v2/dataset-items-post)
STATE = "JP_INVOICE_STATE"      # what this run has already done, kept in its own key-value store

# A correct sample (fictional names; the registration number has a valid check digit). Used when the input has no invoices.
SAMPLE = {
    "issuer": {"name": "株式会社サンプル商事", "registration_number": "T7123456789012"},
    "date": "2026-10-28",
    "buyer": {"name": "株式会社テスト"},
    "price_basis": "exclusive",
    "items": [{"description": "コピー用紙", "amount": 1999, "rate": 10},
              {"description": "※ お茶", "amount": 1234, "rate": 8, "reduced": True}],
    "totals": [{"rate": 10, "amount": 1999, "tax": 199}, {"rate": 8, "amount": 1234, "tax": 98}],
}

SAMPLE_NOTE = {
    "note": "This is the result of our built-in sample, not of an invoice of yours. To check your own, put it in the `invoices` field.",
    "note_ja": "これは、もとから入っている見本の結果です。あなたの請求書は検査していません。調べるには、`invoices` の欄に入れてください。",
}

# Names that tell an invoice from other data. One of STRONG, or two of WEAK in the same object, is an invoice.
STRONG = {"issuer", "buyer", "seller", "totals", "pricebasis", "registrationnumber", "発行者", "発行元", "登録番号",
          "品目", "明細", "宛先", "税率", "税込金額", "合計金額"}
WEAK = {"items", "lineitems", "lines", "date", "amount", "rate", "tax", "taxrate", "total", "subtotal", "customer",
        "supplier", "vendor", "reduced", "日付", "取引日", "会社名", "品名", "金額", "税額", "合計"}
# Only these field names are repeated in the error. Any other name may itself be customer data (a number, a person).
SAY = {"invoice", "Invoice", "Invoices", "INVOICES", "invoice_data", "invoiceData", "invoice_json", "data", "body", "input", "item", "items",
       "json", "payload", "text", "content", "url", "urls", "file", "files", "pdf", "document", "documents", "record", "records", "請求書"}
MAX_LOOK = 20000                # values looked at before we stop and say "this is data, not an empty input"


# Findings that say "it is not there". On a PDF the reading may have missed it, so these say so.
NOT_SEEN = {"E_BUYER_MISSING", "E_ISSUER_NAME_MISSING", "E_DATE_MISSING", "E_REGNO_MISSING"}


class Pdf(str):
    """A link to an invoice in a PDF."""


def is_standby():
    return os.environ.get("APIFY_META_ORIGIN") == "STANDBY"


def _call(method, url, token, payload=None, opener=None):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8", "replace")
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with (opener or urllib.request.urlopen)(req, timeout=30) as r:
        body = r.read()
    return json.loads(body.decode("utf-8")) if body else None


def message(items):
    """One line for the end of the run, so a person or an AI agent sees the outcome without opening the results. Counts only, nothing from the invoices."""
    if items and items[0].get("sample"):
        return "Built-in sample checked, not charged as a check. No invoice was given. Put yours in `invoices`, or links to PDFs in `pdfUrls`."
    unread = sum(1 for it in items if any(m.get("code") == "E_INPUT" for m in it["errors"]))
    bad = sum(1 for it in items if not it["ok"]) - unread
    good = len(items) - unread - bad
    warned = sum(1 for it in items if it["ok"] and it["warnings"])
    text = f"{len(items)} invoice{'' if len(items) == 1 else 's'}: {good} passed the checks, {bad} with errors"
    if unread:
        text += f", {unread} could not be read (not charged as a check)"
    if warned:
        text += f". {warned} passed with warnings"
    return text + (". See `errors` in each result for what to fix." if bad or unread else ".")


def say(text, opener=None):
    """Shows `text` as the run's status message. It can never stop or change the run."""
    auth, run_id = os.environ.get("APIFY_TOKEN"), os.environ.get("ACTOR_RUN_ID")
    if not auth or not run_id:
        return False
    try:
        _call("PUT", f"{API}/actor-runs/{run_id}", auth, {"statusMessage": text[:900], "isStatusMessageTerminal": True}, opener)
        return True
    except Exception as e:             # the results are already stored: a missing message is only a missing message
        sys.stderr.write(f"the status message could not be set ({type(e).__name__})\n")
        return False


def read_input(token, opener=None):
    store = os.environ.get("ACTOR_DEFAULT_KEY_VALUE_STORE_ID")
    if not store:
        return {}
    try:
        return _call("GET", f"{API}/key-value-stores/{store}/records/INPUT", token, opener=opener) or {}
    except urllib.error.HTTPError as e:
        if e.code == 404:          # no input given
            return {}
        raise


def _state_url():
    store = os.environ.get("ACTOR_DEFAULT_KEY_VALUE_STORE_ID")
    return f"{API}/key-value-stores/{store}/records/{STATE}" if store else None


def read_state(token, opener=None):
    url = _state_url()
    try:
        return (_call("GET", url, token, opener=opener) or {}) if url else {}
    except urllib.error.HTTPError as e:
        if e.code == 404:          # the first start of this run
            return {}
        raise


def write_state(state, token, opener=None):
    url = _state_url()
    if url:
        _call("PUT", url, token, state, opener)


def _mark(inp):
    """A short fingerprint of the input. The note keeps this, never the invoices themselves."""
    return hashlib.sha256(json.dumps(inp, sort_keys=True, ensure_ascii=False).encode("utf-8", "replace")).hexdigest()[:16]


def _name(key):
    return re.sub(r"[\W_]+", "", str(key)).lower()


def _empty(v):
    return v in (None, "", [], {}, False)


def _named_invoice(key, value):
    """A field named like an invoice that holds more than a number (`maxInvoices: 10` is a setting)."""
    if _name(key) == "invoicechecked":      # our own charge event, in a notice about a run
        return False
    return ("invoice" in _name(key) or "請求" in _name(key)) and not _empty(value) and not isinstance(value, (int, float))


def _is_invoice(d):
    names = {_name(k) for k, v in d.items() if not _empty(v)}
    return bool(names & STRONG) or len(names & WEAK) > 1


def _is_invoice_text(t):
    """A long text, a file name, or a text with a Japanese invoice word or a registration number."""
    return bool((len(t) > 200 and not re.match(r"https?:", t, re.I)) or re.search(r"\.(pdf|png|jpe?g|json|csv|xlsx?|xml|txt)$", t, re.I) or re.search(r"請求書|登録番号|T\d{13}", t))


def _holds_invoice(value):
    """True if the value is an invoice, or holds one at any depth, also as a text."""
    todo, seen = [value], 0
    while todo:
        v = todo.pop()
        seen += 1
        if seen > MAX_LOOK:
            return True
        if isinstance(v, dict):
            if _is_invoice(v) or any(_named_invoice(k, x) for k, x in v.items()):
                return True
            todo += v.values()
        elif isinstance(v, list):
            todo += v
        elif isinstance(v, str):
            t = v.strip()
            if _is_invoice_text(t):
                return True
            if t[:1] in ("{", "["):
                try:
                    todo.append(json.loads(t))
                except (ValueError, RecursionError):
                    if v is value:
                        return True
            elif v is value and re.match(r"(https?|data):", t, re.I):      # a link alone in a field; a link deeper down is often a setting
                return True
    return False


def _lost_invoice(inp):
    """With no `invoices`: where the input seems to hold an invoice, or None. An empty input and a harmless extra field give None."""
    if not isinstance(inp, dict):
        return "the input itself"
    for k, v in inp.items():
        if k in ("invoices", "pdfUrls") or _empty(v) or (k == "role" and isinstance(v, str)):
            continue
        if isinstance(v, str) and re.search("webhook|callback|schema|proxy", _name(k)):
            continue
        if _named_invoice(k, v) or _holds_invoice(v):
            return f"the field `{k}`" if k in SAY else "another field"
    return "the input itself" if _is_invoice(inp) else None


def plan(inp):
    """[(invoice, is_sample)] from the input. Bad shapes raise ValueError before anything is charged."""
    inp = inp or {}
    inv = inp.get("invoices") if isinstance(inp, dict) else None
    links = _links(inp.get("pdfUrls")) if isinstance(inp, dict) else []
    if links:
        if len(links) > MAX_PDFS:
            raise ValueError(f"at most {MAX_PDFS} PDFs per run (got {len(links)})")
        return (plan({"invoices": inv}) if inv not in (None, [], {}) else []) + [(Pdf(u), False) for u in links]
    if inv in (None, [], {}):
        lost = _lost_invoice(inp)
        if lost:
            raise ValueError(f"no invoice was checked and no check was charged. `invoices` is empty, but {lost} seems to hold an invoice, a file or a link. "
                             'Put your invoices in the field `invoices` (this exact name), as a list: {"invoices": [{"issuer": ..., "date": ..., '
                             '"buyer": ..., "items": [...], "totals": [...]}]}. Links to PDF files go in `pdfUrls`: {"pdfUrls": ["https://..."]}. Images and scans cannot be read.')
        return [(SAMPLE, True)]
    if isinstance(inv, dict):
        inv = [inv]
    if not isinstance(inv, list) or not all(isinstance(x, dict) for x in inv):
        raise ValueError("`invoices` must be a list of invoice objects (or one object)")
    if len(inv) > MAX_INVOICES:
        raise ValueError(f"at most {MAX_INVOICES} invoices per run (got {len(inv)})")
    return [(x, False) for x in inv]


def _links(v):
    """The links in `pdfUrls`: a list of texts, of {"url": ...}, or one alone."""
    v = [v] if isinstance(v, (str, dict)) else v or []
    if not isinstance(v, list):
        raise ValueError('`pdfUrls` must be a list of links: {"pdfUrls": ["https://..."]}')
    out = [x.get("url") if isinstance(x, dict) else x for x in v]
    out = [x for x in out if x not in (None, "")]
    if not all(isinstance(x, str) for x in out):
        raise ValueError('`pdfUrls` must be a list of links: {"pdfUrls": ["https://..."]}')
    return [x.strip() for x in out if x.strip()]


def _unread(field, why, why_ja=None):
    return {"ok": False, "errors": [{"level": "error", "code": "E_INPUT", "field": field,
                                     "message": f"This invoice could not be read, so it was not checked and not charged as a check. {why}",
                                     "message_ja": f"この請求書は読めなかったので、検査していません。検査の代金もかかりません。直す所: {why_ja or ja(why)}"}],
            "warnings": []}


def _time_left(env):
    """Seconds until Apify stops this run, less a reserve for storing the results. Without a limit: an hour."""
    try:
        end = datetime.fromisoformat(env["ACTOR_TIMEOUT_AT"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError):
        return 3600
    return end - time.time() - 25


def _check_pdf(url, policy, role, fetch, left=3600):
    """Like _check_one, for a PDF. What was read comes back in `read` and `reading`, so it can be compared with the page."""
    if left < 75:                      # one download and one reading may take this long
        return {**_unread("pdfUrls", "The run's time limit came too close, so this PDF was not opened. Send it in a new run, or set a longer timeout."),
                "file": _shown(url)}, False
    try:
        inv, reading = read_apart(fetch(url))
    except (CannotGet, Unreadable) as e:
        return {**_unread("pdfUrls", e), "file": _shown(url)}, False
    more = {"file": _shown(url), "read": inv, "reading": reading}
    if not reading["sure"]:
        return {**_unread("pdfUrls", "The PDF was opened, but the reading is not sure enough to judge the invoice: " + "; ".join(reading["why"])
                          + ". Compare `read` with the page, correct it and send it in `invoices`.",
                          "PDFは開けましたが、判定できるほど確かに読めませんでした。" + "。".join(ja(w) for w in reading["why"])
                          + "。`read` をPDFと見くらべて直し、`invoices` に入れてください。"), **more}, False
    try:
        out = check_invoice(inv, policy=policy, role=role)
    except ValueError as e:
        return {**_unread("pdfUrls", e), **more}, False
    for m in out["errors"]:
        if m["code"] in NOT_SEEN:
            m["message"] += " (Not found in the PDF's text. If the page shows it, for example inside a logo or a stamp, the reading missed it.)"
            m["message_ja"] = m.get("message_ja", "") + "(PDFの文字の中に見つかりませんでした。ロゴや印かんの絵の中にある時は読めません。)"
    return {**out, **more}, True


def _shown(url):
    """The link without its query: that part may hold a key."""
    if url[:5].lower() == "data:":
        return "data:"
    return url.split("?")[0].split("#")[0][:500]


def _parts(items, cuts=None):
    """The results cut into lists small enough to send. `cuts` (from the run's note) repeats the cuts of the first start,
    so a second start with another version of this code, whose results differ in size, cannot skip or repeat a row."""
    if cuts and sum(cuts) == len(items):
        ends = [sum(cuts[:i + 1]) for i in range(len(cuts))]
        return [items[e - n:e] for e, n in zip(ends, cuts)]
    parts, size = [], 0
    for it in items:
        n = len(json.dumps(it, ensure_ascii=False).encode("utf-8", "replace")) + 2
        if not parts or size + n > MAX_POST:
            parts.append([])
            size = 0
        parts[-1].append(it)
        size += n
    return parts


def _check_one(inv, policy, role, i):
    """The result of one invoice, and whether it could be checked (only then it is charged)."""
    try:
        if not inv.get("items") and not inv.get("totals"):
            raise ValueError("nothing to check: give issuer, date, buyer, items [{description, amount, rate}] and totals [{rate, amount, tax}]")
        return check_invoice(inv, policy=policy, role=role), True
    except ValueError as e:
        return _unread(f"invoices[{i}]", e), False


def run(env=None, opener=None, charge=None, fetch=get):
    """Returns the list of dataset items written. Raises on errors (the run then shows as failed, not silently empty)."""
    env = env if env is not None else os.environ
    auth = env.get("APIFY_TOKEN")
    dataset = env.get("ACTOR_DEFAULT_DATASET_ID")
    if not auth or not dataset:
        raise RuntimeError("not inside an Apify run (APIFY_TOKEN / ACTOR_DEFAULT_DATASET_ID missing)")
    inp = read_input(auth, opener)
    pol = _policy.load(None)
    todo = plan(inp)
    role = inp.get("role") if inp.get("role") in ("issue", "receive") else "issue"
    items, checked = [], 0
    for i, (inv, sample) in enumerate(todo):
        out, readable = _check_pdf(inv, pol, role, fetch, _time_left(env)) if isinstance(inv, Pdf) else _check_one(inv, pol, role, i)
        checked += readable
        out["index"] = i
        out["sample"] = sample
        if sample:
            out.update(SAMPLE_NOTE)
        out["checker"] = _policy.fingerprint(pol)
        out["version"] = __version__
        items.append(out)
    state = read_state(auth, opener)
    mark = _mark(inp)
    if state.get("input") not in (None, mark):
        raise ValueError("this run already started with a different input. What it wrote and charged before stays as it is. "
                         "Nothing new was checked or charged. To check other invoices, start a new run.")
    done = state.get("written") or 0
    if done < len(items):
        rows = _call("GET", f"{API}/datasets/{dataset}/items?limit=1", auth, opener=opener)
        if rows and not state:         # rows of an older version, which kept no note: we cannot tell what it charged
            raise ValueError("this run already has results from an older version of this checker. "
                             "Nothing new was checked or charged. To check these invoices again, start a new run.")
        again = bool(state)            # a second start: a part may stand in the dataset without a note
        if not state:                  # the input's mark goes first, so rows never stand without it
            state = {"written": 0, "charged": False, "input": mark, "parts": [len(p) for p in _parts(items)]}
            write_state(state, auth, opener)
        at = 0
        for part in _parts(items, state.get("parts")):
            if at >= done:
                there = again and _call("GET", f"{API}/datasets/{dataset}/items?limit=1&offset={at}", auth, opener=opener)
                if not there:
                    try:
                        _call("POST", f"{API}/datasets/{dataset}/items", auth, part, opener)
                    except urllib.error.HTTPError as e:
                        if e.code != 413:
                            raise
                        raise ValueError(f"the results are too large for Apify to store (around invoices[{at}]), so the run stopped and no check was "
                                         "charged. An invoice with many thousands of lines can cause this. Leave it out and start a new run.") from None
                state = {**state, "written": at + len(part)}
                write_state(state, auth, opener)
            at += len(part)
    count = sum(1 for it in items if not it["sample"] and not any(m["code"] == "E_INPUT" for m in it["errors"]))
    if charge and count and not state.get("charged"):
        write_state({**state, "charged": True}, auth, opener)      # the note first: a stop here costs us, not the customer
        charge("invoice-checked", None, count)
    sys.stderr.write(f"jp-invoice-check {__version__}: checked {checked} invoice(s)"
                     + (f", {len(items) - checked} could not be read (not charged, see E_INPUT in the results)" if checked < len(items) else "")
                     + (" (built-in sample, not charged)" if items and items[0]["sample"] else "") + "\n")
    if not checked:                       # the log never holds what the invoice said
        raise ValueError("none of the invoices could be read. Nothing was charged for checking. Each result item says what to fix.")
    return items
