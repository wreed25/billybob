"""BillyBob HUD: an always-on-top window with the animated ring, live captions and status panels.

Runs as its own process so a HUD problem can never stop BillyBob listening or talking.
The hands-free app sends it events on http://127.0.0.1:8765 (this laptop only; nothing is exposed to the network).
  GET  /          the HUD page
  GET  /events    live updates for the page (server-sent events)
  POST /event     {"type": "state", "state": "idle|listen|think|speak|look"}
                  {"type": "caption", "who": "You|BillyBob", "text": "..."}
                  {"type": "window", "cmd": "show|hide"}
Window: full-screen, see-through and click-through (your apps work underneath it), always on top.
Hide/show: say "BillyBob, hide the HUD" / "show the HUD", or press Ctrl+Alt+H.
Settings in hud_config.json:  "style": "dark" (default, solid dark like the original), "dim" (see-through dark)
                              or "transparent" (only the ring and text over your screen);
                              "clickthrough": false (default) or true (clicks pass to the apps underneath).
Panels: time (page clock), home weather (Open-Meteo, every 15 min), Etsy (read-only, every 10 min),
system (nvidia-smi + local health checks, every 20 s). Numbers come straight from those sources, nothing made up.

Run:  .venv\\Scripts\\pythonw.exe hud\\hud_app.py      (the hands-free app starts it for you)
Test: .venv\\Scripts\\python.exe hud\\hud_app.py --demo
"""
import json
import logging
import queue
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))          # HandsFree folder: briefing.py, etsy.py
HOST, PORT = "127.0.0.1", 8765
URL = f"http://{HOST}:{PORT}/"
LOG = HERE.parent.parent / "hud.log"
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=[logging.FileHandler(LOG, encoding="utf-8")])
log = logging.getLogger("hud")

CLIENTS, LOCK = [], threading.Lock()
LAST = {"state": {"type": "state", "state": "idle"}, "caption": None, "status": {"type": "status"}}
WINDOW = None
_hidden = False
_full = True          # full screen, or a smaller window centred on screen
CONFIG = {"style": "dark", "clickthrough": False, "cover": "screen"}
try:
    CONFIG.update(json.loads((HERE / "hud_config.json").read_text(encoding="utf-8")))
except Exception:
    pass


# ------------------------------------------------------------------ events
def broadcast(ev):
    if ev.get("type") in ("state", "caption", "status"):
        LAST[ev["type"]] = ev
    data = f"data: {json.dumps(ev)}\n\n".encode()
    with LOCK:
        for q in list(CLIENTS):
            try:
                q.put_nowait(data)
            except queue.Full:
                pass


def styles():
    """Taskbar button + always on top (or click-through overlay mode, if turned on in hud_config.json)."""
    try:
        import ctypes
        u = ctypes.windll.user32
        hwnd = u.FindWindowW(None, "BillyBob HUD")
        if not hwnd:
            return False
        GWL_EXSTYLE, WS_EX_TRANSPARENT, WS_EX_LAYERED, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = -20, 0x20, 0x80000, 0x80, 0x8000000
        old = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if CONFIG.get("clickthrough", False):
            ex = old | WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        else:
            ex = old & ~(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
        if ex != old:
            u.ShowWindow(hwnd, 0)                 # taskbar button only updates when re-shown
            u.SetWindowLongW(hwnd, GWL_EXSTYLE, ex)
            u.ShowWindow(hwnd, 5)
            if CONFIG.get("clickthrough", False):
                u.SetLayeredWindowAttributes(hwnd, 0, 255, 0x2)
        return True
    except Exception as e:
        log.warning("Window styles: %s", e)
        return False


def apply_size():
    """Full screen uses pywebview's own fullscreen (sized by Windows Forms itself, so display scaling
    can't shrink it). Window mode is 60% of the screen, centred."""
    try:
        form = WINDOW.native
        if _full:
            if form.is_fullscreen:
                WINDOW.toggle_fullscreen()        # re-apply cleanly (e.g. after a restore)
            WINDOW.toggle_fullscreen()
        else:
            if form.is_fullscreen:
                WINDOW.toggle_fullscreen()
            import webview
            sc = webview.screens[0]
            w, h = int(sc.width * .6), int(sc.height * .6)
            WINDOW.resize(w, h)
            WINDOW.move(sc.x + (sc.width - w) // 2, sc.y + (sc.height - h) // 2)
        WINDOW.on_top = True
        log.info("HUD %s", "full screen" if _full else "windowed")
    except Exception as e:
        log.warning("Couldn't size window: %s", e)


def window_cmd(cmd):
    global _hidden, _full
    if WINDOW is None:
        return
    try:
        if cmd == "toggle":
            cmd = "show" if _hidden else "hide"
        if cmd == "hide":
            WINDOW.minimize()                   # stays on the taskbar: click it there to bring it back
            _hidden = True
        else:
            if cmd in ("big", "full"):
                _full = True
            elif cmd in ("small", "window"):
                _full = False
            elif cmd == "size":
                _full = not _full
            WINDOW.restore()
            WINDOW.show()
            _hidden = False
            time.sleep(0.3)
            apply_size()
        log.info("HUD %s", "hidden" if _hidden else "shown")
    except Exception as e:
        log.warning("Window command %s failed: %s", cmd, e)


def hotkey():
    """Ctrl+Alt+H shows/hides the HUD (the overlay is click-through, so it has no buttons)."""
    try:
        import ctypes
        import ctypes.wintypes as wt
        u = ctypes.windll.user32
        if not u.RegisterHotKey(None, 0xB0C, 0x2 | 0x1 | 0x4000, 0x48):
            log.warning("Ctrl+Alt+H is taken by another app; use your voice to hide/show the HUD.")
            return
        msg = wt.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == 0x0312:
                threading.Thread(target=window_cmd, args=("toggle",), daemon=True).start()
    except Exception as e:
        log.warning("Hotkey off: %s", e)


class Api:
    """Buttons on the HUD page call these."""
    def minimize(self):
        threading.Thread(target=window_cmd, args=("hide",), daemon=True).start()

    def toggle_size(self):
        threading.Thread(target=window_cmd, args=("size",), daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            body = (HERE / "hud.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        elif path == "/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            q = queue.Queue(maxsize=200)
            for ev in (LAST["state"], LAST["caption"], LAST["status"]):
                if ev:
                    q.put(f"data: {json.dumps(ev)}\n\n".encode())
            with LOCK:
                CLIENTS.append(q)
            try:
                while True:
                    try:
                        self.wfile.write(q.get(timeout=15))
                    except queue.Empty:
                        self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
            except Exception:
                pass
            finally:
                with LOCK:
                    CLIENTS.remove(q)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path != "/event":
            self.send_response(404)
            self.end_headers()
            return
        try:
            ev = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0))
            if ev.get("type") == "window":
                window_cmd(ev.get("cmd", ""))
            elif ev.get("type") in ("state", "caption"):
                broadcast({k: str(v)[:600] for k, v in ev.items()})
            self.send_response(204)
        except Exception:
            self.send_response(400)
        self.end_headers()


# ------------------------------------------------------------------ status panels
STATUS = {"type": "status"}


def get_weather():
    import briefing
    r = requests.get("https://api.open-meteo.com/v1/forecast", timeout=15, params={
        "latitude": briefing.LAT, "longitude": briefing.LON, "current": "temperature_2m,weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
        "temperature_unit": "fahrenheit", "timezone": "America/New_York", "forecast_days": 1})
    r.raise_for_status()
    j = r.json()
    cur, day = j["current"], j["daily"]
    return {"now": round(cur["temperature_2m"]), "sky": briefing.WMO.get(cur["weather_code"], "unsettled").capitalize(),
            "high": round(day["temperature_2m_max"][0]), "low": round(day["temperature_2m_min"][0]),
            "precip": day["precipitation_probability_max"][0]}


def money(v, cur):
    return f"${v:,.2f}" if cur == "USD" else f"{v:,.2f} {cur}"


def get_etsy():
    import etsy
    if not etsy.connected():
        raise RuntimeError("Not connected")
    t, y = etsy.sales("today"), etsy.sales("yesterday")
    return {"today_rev": money(t["revenue"], t["currency"]), "today_orders": t["orders"],
            "y_rev": money(y["revenue"], y["currency"]), "y_orders": y["orders"]}


def up(url):
    try:
        return requests.get(url, timeout=3).ok
    except Exception:
        return False


def get_system():
    s = {}
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip().splitlines()[0]
        used, total = (int(x) for x in out.split(","))
        s["gpu"] = f"{used / 1024:.1f} / {total / 1024:.0f} GB"
    except Exception:
        s["gpu"] = "Unknown"
    try:
        ps = requests.get("http://127.0.0.1:11434/api/ps", timeout=3).json().get("models", [])
        names = [m.get("name", "") for m in ps]
        s["brain_ok"] = any(n.startswith("billybob-docs") for n in names)
        s["brain"] = "Loaded" if s["brain_ok"] else "Not loaded"
    except Exception:
        s["brain_ok"], s["brain"] = False, "Ollama down"
    s["voice_ok"] = up("http://127.0.0.1:8001/health")
    s["voice"] = "Kokoro up" if s["voice_ok"] else "Down"
    s["webui_ok"] = up("http://127.0.0.1:8080/health")
    s["webui"] = "Up" if s["webui_ok"] else "Down"
    return s


def poller():
    next_w = next_e = 0
    while True:
        now = time.time()
        if now >= next_w:
            try:
                STATUS["weather"] = get_weather()
                STATUS.pop("weather_error", None)
            except Exception as e:
                STATUS["weather"], STATUS["weather_error"] = None, "Unavailable"
                log.warning("Weather: %s", e)
            next_w = now + 900
        if now >= next_e:
            try:
                STATUS["etsy"] = get_etsy()
                STATUS.pop("etsy_error", None)
            except Exception as e:
                STATUS["etsy"], STATUS["etsy_error"] = None, ("Not connected" if "Not connected" in str(e) else "Unavailable")
                log.warning("Etsy: %s", e)
            next_e = now + 600
        STATUS["system"] = get_system()
        broadcast(dict(STATUS))
        time.sleep(20)


# ------------------------------------------------------------------ window
def port_busy():
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((HOST, PORT)) == 0


def demo():
    script = [("listen", "You", "Good morning, BillyBob."), ("think", None, None),
              ("speak", "BillyBob", "Morning, sir. This is a HUD test, so no real news yet."),
              ("look", "You", "What am I looking at?"), ("speak", "BillyBob", "A very handsome control panel, sir."),
              ("idle", "BillyBob", 'Say "BillyBob" and I\'m all yours, sir.')]
    time.sleep(4)
    for st, who, text in script:
        broadcast({"type": "state", "state": st})
        if who:
            broadcast({"type": "caption", "who": who, "text": text})
        time.sleep(2.5)


def main():
    global WINDOW
    try:   # the HUD is eye candy: it always yields the CPU to BillyBob's voice and ears (WebView2 children inherit this)
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)   # BELOW_NORMAL
    except Exception:
        pass
    if port_busy():
        print("HUD already running.")
        return
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    threading.Thread(target=poller, daemon=True).start()
    if "--demo" in sys.argv:
        threading.Thread(target=demo, daemon=True).start()
    log.info("HUD server on %s", URL)
    if "--no-window" in sys.argv:
        while True:
            time.sleep(3600)
    try:
        import webview
        url = URL + "?style=" + str(CONFIG.get("style", "dark"))
        WINDOW = webview.create_window("BillyBob HUD", url, width=1280, height=720, frameless=True, on_top=True,
                                       fullscreen=True,
                                       transparent=True, focus=not CONFIG.get("clickthrough", False),
                                       background_color="#02070d", easy_drag=False, js_api=Api())

        def place():
            threading.Thread(target=hotkey, daemon=True).start()
            for _ in range(10):             # the window may take a moment to exist
                time.sleep(0.5)
                if styles():
                    break
        webview.start(place)
    except Exception as e:
        log.warning("pywebview unavailable (%s); opening in Chrome app mode", e)
        subprocess.Popen(f'start "" chrome --app={URL} --start-fullscreen', shell=True)
        while True:
            time.sleep(3600)


if __name__ == "__main__":
    main()
