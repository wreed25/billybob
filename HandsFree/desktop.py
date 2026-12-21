"""BillyBob desktop control: a fixed allowlist of local actions. Nothing outside this list can run.
Lives only in the hands-free app on this laptop; nothing here is reachable through Open WebUI or ngrok.
"""
import ctypes
import os
import re
import shutil
import json
import subprocess
import threading
import time
import webbrowser
from pathlib import Path

HOME = Path.home()
HERE = Path(__file__).resolve().parent
KILL = threading.Event()          # set by the kill switch: stops a macro mid-way
MACRO_GAP_S = 1.5                 # pause between steps so windows don't pile up

# name -> (spoken name, how to open it)
TARGETS = {
    "chrome":     ("Chrome",       ("app", "chrome")),
    "excel":      ("Excel",        ("app", "excel")),
    "vs code":    ("VS Code",      ("code", None)),
    "n8n":        ("n8n",          ("url", "https://billy1210.app.n8n.cloud")),
    "etsy":       ("your Etsy shop", ("url", "https://www.etsy.com/your/shops/me/dashboard")),
    "gmail":      ("Gmail",        ("url", "https://mail.google.com")),
    "aol":        ("AOL Mail",     ("url", "https://mail.aol.com")),
    "billybob":   ("the BillyBob folder", ("folder", HOME / "BillyBob")),
    "downloads":  ("Downloads",    ("folder", HOME / "Downloads")),
}

# what you might call each one -> target key
ALIASES = {
    "chrome": ["chrome", "google chrome", "the browser", "browser", "internet"],
    "excel": ["excel", "microsoft excel", "a spreadsheet", "spreadsheet"],
    "vs code": ["vs code", "vscode", "visual studio code", "code", "visual studio", "v s code"],
    "n8n": ["n8n", "n 8 n", "n eight n", "nate n", "naden", "n-8-n", "my workflows", "workflows"],
    "etsy": ["etsy", "etsy shop", "my shop", "the shop", "shop manager", "etsy dashboard", "my etsy"],
    "gmail": ["gmail", "g mail", "google mail", "my gmail"],
    "aol": ["aol", "aol mail", "a o l", "a.o.l.", "my aol", "aol email"],
    "billybob": ["billybob folder", "billy bob folder", "billybob", "billy bob", "your folder", "your files"],
    "downloads": ["downloads", "download folder", "downloads folder", "my downloads"],
}

OPEN_RE = re.compile(r"^\W*(?:can you\W+|could you\W+|please\W+)*(open|launch|start|pull up|bring up|fire up|go to|show me|load)"
                     r"\W+(?:up\W+)?(?:my\W+|the\W+|a\W+)?(.+?)(?:\W+(?:for me|please|now))*\W*$", re.I)

VK = {"up": 0xAF, "down": 0xAE, "mute": 0xAD, "playpause": 0xB3, "next": 0xB0, "prev": 0xB1}


def _key(vk, times=1):
    for _ in range(times):
        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk, 0, 2, 0)


def _norm(t):
    return re.sub(r"[^a-z0-9 ]", " ", t.lower()).split()


def match_target(phrase):
    words = " ".join(_norm(phrase))
    best = None
    for key, names in ALIASES.items():
        for n in names:
            n2 = " ".join(_norm(n))
            if words == n2 or re.search(rf"\b{re.escape(n2)}\b", words):
                if not best or len(n2) > best[1]:
                    best = (key, len(n2))
    return best[0] if best else None


def _open(key):
    name, (kind, arg) = TARGETS[key]
    if kind == "url":
        webbrowser.open(arg)
    elif kind == "folder":
        os.startfile(str(arg))
    elif kind == "app":
        subprocess.Popen(f'start "" {arg}', shell=True)
    elif kind == "code":
        exe = shutil.which("code") or str(HOME / "AppData/Local/Programs/Microsoft VS Code/Code.exe")
        subprocess.Popen(f'"{exe}"', shell=True)
    return name


def load_macros():
    """Voice macros from macros.json (Bill can edit it). Unknown steps are skipped, never guessed."""
    try:
        raw = json.loads((HERE / "macros.json").read_text(encoding="utf-8"))
    except Exception:
        raw = {}
    out = {}
    for name, steps in raw.items():
        if name.startswith("_") or not isinstance(steps, list):
            continue
        keys = [k for k in (match_target(str(s)) for s in steps) if k]
        if keys:
            out[name.lower().strip()] = keys
    return out


MACRO_RE = re.compile(r"\b(?:start |switch to |go to |go into |enter |activate |time for )?([a-z0-9 ]{2,20}?) mode\b")


def run_macro(keys):
    KILL.clear()

    def go():
        for i, k in enumerate(keys):
            if KILL.is_set():
                return
            _open(k)
            if i < len(keys) - 1:
                time.sleep(MACRO_GAP_S)
    threading.Thread(target=go, daemon=True).start()


def handle(text):
    """If text is a desktop command, do it and return what BillyBob should say. Otherwise return None."""
    t = " ".join(_norm(text))

    macros = load_macros()
    if re.search(r"\b(what|which) modes?\b|\blist (your|my|the) modes\b", t) and macros:
        return "Your modes, sir: " + ", ".join(macros) + "."
    m = MACRO_RE.search(t)
    if m:
        name = m.group(1).split()[-1]
        if name in macros:
            names = [TARGETS[k][0] for k in macros[name]]
            run_macro(macros[name])
            return f"{name.capitalize()} mode, sir. Opening " + (", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0]) + "."

    if re.search(r"\block\b.*\b(computer|screen|laptop|pc)\b", t):
        ctypes.windll.user32.LockWorkStation()
        return "Locking up, sir. Don't wander off with the keys."
    if re.search(r"\b(unmute|mute)\b", t):
        _key(VK["mute"])
        return "Sound's back, sir." if "unmute" in t else "Muted, sir."
    if re.search(r"\b(louder|volume up|turn (it|the volume|the sound) up|crank it)\b", t):
        _key(VK["up"], 5)
        return "Louder it is."
    if re.search(r"\b(quieter|softer|volume down|turn (it|the volume|the sound) down)\b", t):
        _key(VK["down"], 5)
        return "Bringing it down, sir."
    if re.search(r"\b(pause|resume|play) (the )?(music|song|video|it)\b", t):
        _key(VK["playpause"])
        return "Done."
    if re.search(r"\b(next|skip) (song|track)\b", t):
        _key(VK["next"])
        return "Skipping."
    if re.search(r"\b(previous|last) (song|track)\b", t):
        _key(VK["prev"])
        return "Going back one."

    m = OPEN_RE.match(text)
    if m:
        key = match_target(m.group(2))
        if not key:
            if m.group(1).lower() not in ("open", "launch", "pull up", "bring up", "fire up"):
                return None   # "go to sleep", "show me a joke"... that's just chat
            return f"{m.group(2).strip().rstrip('.')} isn't on my list, sir. I can open Chrome, Excel, VS Code, n8n, your Etsy shop, Gmail, AOL Mail, the BillyBob folder or Downloads."
        name = _open(key)
        return f"Opening {name}, sir."
    return None
