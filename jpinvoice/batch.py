"""Batch mode on Apify (a normal run, not Standby). Standard library only.

Why: Apify tests every public Actor once a day with its default input. A Standby-only server never writes a
result, so the test would fail and the Actor would be marked "under maintenance". In a normal run this module
checks the invoices given in the input (or one built-in sample when the input has none), writes one dataset
item per invoice and exits.

- Standby runs (APIFY_META_ORIGIN == "STANDBY") keep serving MCP over HTTP as before.
- Charged: one `invoice-checked` event per invoice from the input that was checked. The built-in sample is free.
- An invoice that cannot be read (E_INPUT: a missing amount, a wrong shape) gets its own result item that says what to fix.
  It is not charged and does not stop the others. If none can be read, the run fails after writing those items.
- Apify can start the same run again (it moves a run to another server, or a person resurrects it). The run writes down
  what it has done, so the second start does not charge again. If it stops at the very moment of charging, we lose the charge.
  If the input was changed before the second start, the run fails and says so: it never shows old results as if they were new.
- Input is read from the run's default key-value store (record INPUT); results go to the run's default dataset.
  Apify API: https://docs.apify.com/api/v2 . The token is read from the environment and never printed.
"""
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

from . import __version__
from . import policy as _policy
from .check import check_invoice

API = "https://api.apify.com/v2"
MAX_INVOICES = 1000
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


def is_standby():
    return os.environ.get("APIFY_META_ORIGIN") == "STANDBY"


def _call(method, url, token, payload=None, opener=None):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8", "replace")
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with (opener or urllib.request.urlopen)(req, timeout=30) as r:
        body = r.read()
    return json.loads(body.decode("utf-8")) if body else None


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


def plan(inp):
    """[(invoice, is_sample)] from the input. Bad shapes raise ValueError before anything is charged."""
    inv = (inp or {}).get("invoices")
    if inv in (None, [], {}):
        return [(SAMPLE, True)]
    if isinstance(inv, dict):
        inv = [inv]
    if not isinstance(inv, list) or not all(isinstance(x, dict) for x in inv):
        raise ValueError("`invoices` must be a list of invoice objects (or one object)")
    if len(inv) > MAX_INVOICES:
        raise ValueError(f"at most {MAX_INVOICES} invoices per run (got {len(inv)})")
    return [(x, False) for x in inv]


def _check_one(inv, policy, role, i):
    """The result of one invoice, and whether it could be checked (only then it is charged)."""
    try:
        if not inv.get("items") and not inv.get("totals"):
            raise ValueError("nothing to check: give issuer, date, buyer, items [{description, amount, rate}] and totals [{rate, amount, tax}]")
        return check_invoice(inv, policy=policy, role=role), True
    except ValueError as e:
        return {"ok": False, "errors": [{"level": "error", "code": "E_INPUT", "field": f"invoices[{i}]",
                                         "message": f"This invoice could not be read, so it was not checked and not charged as a check. {e}",
                                         "message_ja": f"この請求書は読めなかったので、検査していません。検査の代金もかかりません。直す所: {e}"}],
                "warnings": []}, False


def run(env=None, opener=None, charge=None):
    """Returns the list of dataset items written. Raises on errors (the run then shows as failed, not silently empty)."""
    env = env if env is not None else os.environ
    auth = env.get("APIFY_TOKEN")
    dataset = env.get("ACTOR_DEFAULT_DATASET_ID")
    if not auth or not dataset:
        raise RuntimeError("not inside an Apify run (APIFY_TOKEN / ACTOR_DEFAULT_DATASET_ID missing)")
    inp = read_input(auth, opener)
    pol = _policy.load(None)
    role = inp.get("role") if inp.get("role") in ("issue", "receive") else "issue"
    items, checked = [], 0
    for i, (inv, sample) in enumerate(plan(inp)):
        out, readable = _check_one(inv, pol, role, i)
        checked += readable
        out["index"] = i
        out["sample"] = sample
        out["checker"] = _policy.fingerprint(pol)
        out["version"] = __version__
        items.append(out)
    state = read_state(auth, opener)
    mark = _mark(inp)
    if state.get("input") not in (None, mark):
        raise ValueError("this run already started with a different input. What it wrote and charged before stays as it is. "
                         "Nothing new was checked or charged. To check other invoices, start a new run.")
    if not state.get("written"):
        rows = _call("GET", f"{API}/datasets/{dataset}/items?limit=1", auth, opener=opener)
        if rows and not state:         # rows of an older version, which kept no note: we cannot tell what it charged
            raise ValueError("this run already has results from an older version of this checker. "
                             "Nothing new was checked or charged. To check these invoices again, start a new run.")
        if not rows:
            if not state:              # the input's mark goes first, so rows never stand without it
                state = {"written": 0, "charged": False, "input": mark}
                write_state(state, auth, opener)
            _call("POST", f"{API}/datasets/{dataset}/items", auth, items, opener)
        state = {**state, "written": len(items)}
        write_state(state, auth, opener)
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
