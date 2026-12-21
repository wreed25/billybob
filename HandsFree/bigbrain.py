"""BillyBob's big brain: Claude (Anthropic API), used ONLY when Bill asks for it out loud
("big brain ...", "think hard about ...", "ask Claude ...").

Everything else stays on the laptop. What goes to Claude: that one request, the last few lines of conversation,
the memories that match it, and Etsy listing data when the request is about the shop. Never the always-on mic,
never screenshots, never the document library.

Claude can search the web (max 5 searches a request). BillyBob speaks a short summary; the full answer is saved
to BillyBob\\Reports\\ and opened on screen.

Spending: every request's cost is added up per month in claude_spend.json. Once the month's cap
(brain.json "claude_monthly_cap_usd", default $10) is reached, the big brain politely refuses until next month.
The API key lives in Windows Credential Manager ("BillyBob" / "anthropic_api_key"), never in a file or log.
"""
import json
import logging
import os
import re
import sys
import time
from pathlib import Path

import keyring
import requests

HERE = Path(__file__).resolve().parent
BB = HERE.parent
REPORTS = BB / "Reports"
SPEND = HERE / "claude_spend.json"
API = "https://api.anthropic.com/v1/messages"
log = logging.getLogger("billybob")

TRIGGER = re.compile(r"\b(?:big[\s-]?brain|think (?:hard|deeply|it through)|ask claude|use claude|"
                     r"deep dive|full (?:assessment|report|analysis))\b", re.I)


def _cfg():
    try:
        return json.loads((HERE / "brain.json").read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


CFG = _cfg()
MODEL = CFG.get("claude_model", "claude-sonnet-5-5")
CAP = float(CFG.get("claude_monthly_cap_usd", 10))
# USD per million tokens (Claude API price list, Dec 2026) and per web search
PRICES = {"claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50), "claude-opus-5-5": (4.0, 20.0)}
SEARCH_USD = 0.01


class NotReady(Exception):
    """Something BillyBob should say out loud instead of an answer (no key, over budget)."""


def wants(text):
    return bool(TRIGGER.search(text or ""))


def strip_trigger(text):
    t = TRIGGER.sub(" ", text or "")
    t = re.sub(r"^\W*(?:and|to|on|about|please|with|,)\W+", "", t.strip(), flags=re.I)
    return re.sub(r"\s+", " ", t).strip(" ,.")


def key():
    return keyring.get_password("BillyBob", "anthropic_api_key")


# ---------------------------------------------------------------- spending
def spent():
    month = time.strftime("%Y-%m")
    try:
        d = json.loads(SPEND.read_text())
        return d["usd"] if d.get("month") == month else 0.0
    except Exception:
        return 0.0


def _add_spend(usd):
    month = time.strftime("%Y-%m")
    total = spent() + usd
    SPEND.write_text(json.dumps({"month": month, "usd": round(total, 4), "cap": CAP}))
    return total


def _cost(usage):
    pin, pout = PRICES.get(MODEL, PRICES["claude-sonnet-5-5"])
    searches = (usage.get("server_tool_use") or {}).get("web_search_requests", 0)
    tin = usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0) \
        + 0.1 * usage.get("cache_read_input_tokens", 0)
    return tin / 1e6 * pin + usage.get("output_tokens", 0) / 1e6 * pout + searches * SEARCH_USD


# ---------------------------------------------------------------- asking
SYSTEM = """You are the "big brain" behind BillyBob, Bill's voice assistant (a dry, warm British butler who calls him sir).
Bill asked out loud for real work, so do it properly: research with web search when the answer depends on the
world, use the data provided below, and give specific, practical results.

Reply in EXACTLY this format, nothing before it:
SPOKEN: <one to three short spoken sentences BillyBob will say aloud: the headline finding and that the full report is on screen. Plain words, no markdown, no links, no lists.>
REPORT:
<the full answer in Markdown for Bill to read: a short summary first, then the details, numbered recommendations where useful, and a Sources section with links for anything from the web.>

Rules: use only facts from the data provided or from your searches. If something you'd need isn't available (for
example Etsy gives no visitor counts), say exactly what is missing instead of guessing. Never claim to have looked at,
opened or done anything you didn't. Today's date and time: {now}."""


def ask(question, context="", history=None, max_searches=5):
    """Returns (spoken, report_path, cost_usd, seconds). Raises NotReady with a sentence to say aloud."""
    k = key()
    if not k:
        raise NotReady("That one's beyond me, sir. Best hand it to Claude directly.")
    if spent() >= CAP:
        raise NotReady(f"That would go past this month's big-brain budget of {CAP:.0f} dollars, sir.")
    msgs = [m for m in (history or [])[-6:] if m.get("role") in ("user", "assistant") and m.get("content")]
    while msgs and msgs[0]["role"] != "user":
        msgs = msgs[1:]
    user = question + (f"\n\nData from Bill's own systems (exact, read-only):\n{context}" if context else "")
    msgs = msgs + [{"role": "user", "content": user}]
    # the API needs alternating roles: merge any repeats
    merged = []
    for m in msgs:
        if merged and merged[-1]["role"] == m["role"]:
            merged[-1] = {"role": m["role"], "content": merged[-1]["content"] + "\n\n" + m["content"]}
        else:
            merged.append({"role": m["role"], "content": m["content"]})
    body = {"model": MODEL, "max_tokens": 4000,
            "system": SYSTEM.format(now=time.strftime("%A %B %d %Y, %I:%M %p")),
            "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": max_searches}],
            "messages": merged}
    headers = {"x-api-key": k, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    t0, text, cost = time.perf_counter(), "", 0.0
    for _ in range(3):                                   # a long search can pause; continue it
        r = requests.post(API, headers=headers, json=body, timeout=240)
        if r.status_code != 200:
            raise RuntimeError(f"Claude API {r.status_code}: {r.text[:300]}")
        j = r.json()
        cost += _cost(j.get("usage") or {})
        text += "".join(b.get("text", "") for b in j.get("content", []) if b.get("type") == "text")
        if j.get("stop_reason") != "pause_turn":
            break
        body["messages"] = merged + [{"role": "assistant", "content": j["content"]}]
    total = _add_spend(cost)
    secs = time.perf_counter() - t0
    log.info("Big brain (%s): %.1fs, $%.4f this request, $%.2f of $%.0f this month", MODEL, secs, cost, total, CAP)

    m = re.search(r"SPOKEN:\s*(.+?)\s*REPORT:\s*(.*)", text, re.S)
    spoken, report = (m.group(1).strip(), m.group(2).strip()) if m else (text.strip()[:300], text.strip())
    spoken = re.sub(r"[*_#`\[\]]", "", spoken)
    REPORTS.mkdir(exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", question)[:50].strip("-") or "report"
    path = REPORTS / f"{time.strftime('%Y-%m-%d %H%M')} {slug}.md"
    path.write_text(f"# {question}\n\n*BillyBob big brain ({MODEL}), {time.strftime('%Y-%m-%d %H:%M')}, "
                    f"cost about ${cost:.3f}*\n\n{report}\n", encoding="utf-8")
    return spoken, path, cost, secs


def show(path):
    """Open the report on screen (Windows default app for .md, else Notepad)."""
    try:
        os.startfile(str(path))
    except OSError:
        os.system(f'start "" notepad "{path}"')


if __name__ == "__main__":
    # Test:  python bigbrain.py "question"   (costs about a cent or two)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.INFO)
    q = " ".join(a for a in sys.argv[1:]) or "In two sentences, what is a good first step to grow a small Etsy shop selling digital planners?"
    try:
        spoken, path, cost, secs = ask(q, max_searches=1)
        print(f"PASS ({secs:.1f}s, ${cost:.4f}): {spoken}\nReport: {path}\nSpent this month: ${spent():.4f} of ${CAP:.0f}")
    except NotReady as e:
        print("NOT READY:", e)
    except Exception as e:
        print("FAIL:", e)
