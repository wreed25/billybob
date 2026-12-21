"""BillyBob <-> Etsy, READ-ONLY (scopes: shops_r listings_r transactions_r).
Keys and tokens live in Windows Credential Manager (keyring), never in files.

Setup (one time):  python etsy.py --setup
Quick check:       python etsy.py --today
"""
import base64
import hashlib
import http.server
import json
import os
import secrets
import subprocess
import sys
import threading
import re
import time
import urllib.parse
import webbrowser

import keyring
import requests

SVC = "BillyBob-Etsy"
DIAG = os.path.join(os.path.expanduser("~"), "BillyBob", "etsy_setup.log")


def diag(msg):
    with open(DIAG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%H:%M:%S ") + msg + "\n")
API = "https://api.etsy.com/v3/application"
TOKEN_URL = "https://api.etsy.com/v3/public/oauth/token"
CONNECT_URL = "https://www.etsy.com/oauth/connect"
REDIRECT = "http://localhost:3003/callback"
SCOPES = "shops_r listings_r transactions_r"
from settings import S

KEYSTRING = S["etsy_keystring"]          # your Etsy app keystring (in settings.json)
KEYSTRING_CANDIDATES = [KEYSTRING]


def find_keystring(secret):
    """Ask Etsy which spelling of the keystring is real (ping endpoint, no shop access needed)."""
    saved = _get("keystring")
    last = ""
    diag(f"secret length {len(secret)}, first char is {'digit' if secret[:1].isdigit() else 'letter'}, "
         f"last char is {'digit' if secret[-1:].isdigit() else 'letter'}")
    for ks in ([saved] if saved else []) + [k for k in KEYSTRING_CANDIDATES if k != saved]:
        for label, key in (("keystring:secret", f"{ks}:{secret}"), ("keystring only", ks)):
            try:
                r = requests.get(f"{API}/openapi-ping", headers={"x-api-key": key}, timeout=15)
                diag(f"ping {ks} [{label}] -> HTTP {r.status_code} {r.text[:200]}")
            except requests.RequestException as e:
                diag(f"ping {ks} [{label}] -> network error {e}")
                last = f"network error: {e}"
                continue
            if r.status_code == 200 and label == "keystring:secret":
                return ks
            last = f"HTTP {r.status_code}: {r.text[:160]}"
    print("  Etsy's answer:", last)
    return None


# ---------------------------------------------------------------- stored secrets
def _get(name):
    return keyring.get_password(SVC, name)


def _set(name, value):
    keyring.set_password(SVC, name, value)


def _clipboard():
    return subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard"],
                          capture_output=True, text=True).stdout.strip()


def _clear_clipboard():
    subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ' '"])


def _api_key():
    return f"{_get('keystring')}:{_get('shared_secret')}"


# ---------------------------------------------------------------- tokens
def _save_tokens(j):
    _set("access_token", j["access_token"])
    _set("refresh_token", j["refresh_token"])
    _set("expires_at", str(int(time.time()) + int(j.get("expires_in", 3600)) - 60))


def access_token():
    """A valid access token, refreshing it when needed (refresh tokens last about 90 days)."""
    if int(_get("expires_at") or 0) > time.time():
        return _get("access_token")
    r = requests.post(TOKEN_URL, timeout=30, data={
        "grant_type": "refresh_token", "client_id": _get("keystring"), "refresh_token": _get("refresh_token")})
    if r.status_code != 200:
        raise RuntimeError(f"Etsy sign-in expired ({r.status_code}). Run etsy setup again.")
    _save_tokens(r.json())
    return _get("access_token")


def _get_api(path, **params):
    r = requests.get(f"{API}{path}", params=params, timeout=30,
                     headers={"x-api-key": _api_key(), "Authorization": f"Bearer {access_token()}"})
    if r.status_code != 200:
        raise RuntimeError(f"Etsy API {path} -> {r.status_code}: {r.text[:200]}")
    return r.json()


# ---------------------------------------------------------------- one-time setup
def setup():
    import re
    import getpass
    ks = KEYSTRING                                   # public half of the key, built in
    ss = None if "--new-secret" in sys.argv else _get("shared_secret")
    if ss:
        print("\nUsing the Etsy shared secret already saved in Windows Credential Manager.")
    while not ss:
        typed = getpass.getpass("\nType your Etsy SHARED SECRET (typing stays hidden), then press Enter... ")
        src = "typed" if typed.strip() else "clipboard"
        raw = typed.strip() or _clipboard()
        found = [t for t in re.findall(r"\b[A-Za-z0-9]{6,64}\b", raw) if t != ks]
        diag(f"secret source: {src}, raw length {len(raw)}, candidates found {len(found)}")
        if found:
            ss = found[0]
            print(f"  Got it: shared secret ({len(ss)} characters; check that matches the dashboard)")
        else:
            print("  That didn't look right. Try typing it again.")
    print("Checking the keystring with Etsy...")
    ks = find_keystring(ss)
    if not ks:
        sys.exit("Etsy didn't accept the key. The shared secret is probably mistyped: run etsy_setup.ps1 -NewSecret and retype it.")
    _set("keystring", ks)
    _set("shared_secret", ss)
    print(f"  Etsy accepted keystring {ks[:4]}...{ks[-4:]}. Keys saved in Windows Credential Manager.")

    # OAuth with PKCE
    verifier = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    got = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            ok = "code" in got and got.get("state") == state
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            msg = "BillyBob is connected to your Etsy shop. You can close this tab." if ok else \
                  "Something went wrong. Go back to PowerShell for details."
            self.wfile.write(f"<html><body style='font-family:sans-serif;font-size:20px;padding:40px'>{msg}</body></html>".encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 3003), Handler)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    url = CONNECT_URL + "?" + urllib.parse.urlencode({
        "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPES, "client_id": ks,
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
    print("\nChrome is opening Etsy. Sign in to your Etsy seller account if asked, check it says READ access only, then click Allow.")
    webbrowser.open(url)
    for _ in range(300):
        if got:
            break
        time.sleep(1)
    srv.server_close()
    if got.get("state") != state or "code" not in got:
        sys.exit(f"Etsy didn't send back an approval ({got.get('error_description') or got.get('error') or 'timed out'}).")

    r = requests.post(TOKEN_URL, timeout=30, data={
        "grant_type": "authorization_code", "client_id": ks, "redirect_uri": REDIRECT,
        "code": got["code"], "code_verifier": verifier})
    if r.status_code != 200:
        sys.exit(f"Token request failed ({r.status_code}): {r.text[:300]}")
    _save_tokens(r.json())

    user_id = _get("access_token").split(".")[0]
    shops = _get_api(f"/users/{user_id}/shops")
    shop = shops["results"][0] if "results" in shops else shops
    _set("shop_id", str(shop["shop_id"]))
    _set("shop_name", shop.get("shop_name", ""))
    print(f"\nCONNECTED to Etsy shop: {shop.get('shop_name')} (read-only).")
    print(summary("today"))


# ---------------------------------------------------------------- what BillyBob can ask
def _range(period):
    lt = time.localtime()
    midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    now = time.time()
    if period == "yesterday":
        return midnight - 86400, midnight
    if period == "week":
        return midnight - lt.tm_wday * 86400, now
    if period == "month":
        return time.mktime((lt.tm_year, lt.tm_mon, 1, 0, 0, 0, 0, 0, -1)), now
    if period == "30 days":
        return now - 30 * 86400, now
    return midnight, now


def sales(period="today"):
    """Orders and revenue for a period, from Etsy receipts."""
    start, end = _range(period)
    shop = _get("shop_id")
    orders, total, cur, offset = 0, 0.0, "USD", 0
    while True:
        j = _get_api(f"/shops/{shop}/receipts", min_created=int(start), max_created=int(end),
                     limit=100, offset=offset)
        for rc in j.get("results", []):
            g = rc.get("grandtotal") or {}
            if g.get("divisor"):
                total += g["amount"] / g["divisor"]
                cur = g.get("currency_code", cur)
            orders += 1
        offset += 100
        if offset >= j.get("count", 0):
            break
    return {"period": period, "orders": orders, "revenue": round(total, 2), "currency": cur}


def active_listings():
    j = _get_api(f"/shops/{_get('shop_id')}/listings/active", limit=1)
    return j.get("count", 0)


def listings_report(limit=100):
    """Every active listing with its title, price, views, favourites, stock and tags, as plain text for the
    big brain's shop reviews. Read-only."""
    shop = _get("shop_id")
    out, offset, total = [], 0, None
    while total is None or (offset < total and offset < limit):
        j = _get_api(f"/shops/{shop}/listings/active", limit=min(100, limit - offset), offset=offset)
        total = j.get("count", 0)
        for L in j.get("results", []):
            p = L.get("price") or {}
            price = f"{p['amount'] / p['divisor']:.2f} {p.get('currency_code', '')}" if p.get("divisor") else "?"
            made = time.strftime("%Y-%m-%d", time.localtime(L.get("creation_timestamp") or L.get("created_timestamp") or 0))
            desc = re.sub(r"\s+", " ", L.get("description") or "")[:300]
            out.append(f"- {L.get('title', '')} | price {price} | views {L.get('views', '?')} | "
                       f"favourites {L.get('num_favorers', '?')} | in stock {L.get('quantity', '?')} | listed {made} | "
                       f"tags: {', '.join(L.get('tags') or [])} | {L.get('url', '')}\n  Description start: {desc}")
        offset += 100
    return f"Etsy shop {_get('shop_name')}: {total} active listing(s).\n" + "\n".join(out)


def summary(period="today"):
    s = sales(period)
    when = {"today": "today", "yesterday": "yesterday", "week": "this week", "month": "this month",
            "30 days": "in the last 30 days"}[period]
    return (f"Etsy shop {_get('shop_name')}: {s['orders']} order(s) {when}, "
            f"{s['revenue']:.2f} {s['currency']} in sales (order totals incl. shipping and tax). "
            f"Active listings: {active_listings()}.")


def connected():
    return bool(_get("refresh_token") and _get("shop_id"))


if __name__ == "__main__":
    if "--setup" in sys.argv:
        setup()
    elif "--today" in sys.argv:
        print(summary("today"))
