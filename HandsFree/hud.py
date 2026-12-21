"""Tiny client the hands-free app uses to drive the HUD. Fire-and-forget: if the HUD is closed or broken,
nothing here can slow BillyBob down or crash him."""
import subprocess
import sys
import threading
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
URL = "http://127.0.0.1:8765"
_s = requests.Session()


def _post(ev):
    try:
        _s.post(f"{URL}/event", json=ev, timeout=0.3)
    except Exception:
        pass


def send(ev):
    threading.Thread(target=_post, args=(ev,), daemon=True).start()


def state(s):
    send({"type": "state", "state": s})


def caption(who, text):
    send({"type": "caption", "who": who, "text": text})


def window(cmd):
    send({"type": "window", "cmd": cmd})


def running():
    try:
        return _s.get(f"{URL}/health", timeout=0.5).ok
    except Exception:
        return False


def launch():
    """Start the HUD window if it isn't up. Uses pythonw so no console window appears."""
    if running():
        return True
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe") if exe.name.lower() == "python.exe" else exe
    if not pyw.exists():
        pyw = exe
    try:
        subprocess.Popen([str(pyw), str(HERE / "hud" / "hud_app.py")], cwd=str(HERE),
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0))
        return True
    except Exception:
        return False
