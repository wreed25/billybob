"""BillyBob watchdog: a tiny separate program that notices if the hands-free app freezes and restarts it.

The hands-free app writes a heartbeat file every 2 seconds. If that heartbeat goes quiet for 45 seconds while the
app is still running, it's frozen (that's what happened Dec 18 15:00 and Dec 19 09:30), so the watchdog restarts it.
Every minute it also keeps the brain engines below normal priority so the voice never crackles.
Started automatically by the hands-free app; only one copy ever runs. Logs to BillyBob\\watchdog.log.
"""
import logging
import socket
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BB = HERE.parent
HEARTBEAT = BB / "heartbeat.txt"
STALE_S = 45
COOLDOWN_S = 120
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=[logging.FileHandler(BB / "watchdog.log", encoding="utf-8")])
log = logging.getLogger("watchdog")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def app_running():
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
          "Where-Object { $_.CommandLine -like '*billybob_handsfree.py*' } | Measure-Object | % Count")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                             timeout=30, creationflags=NOWIN).stdout.strip()
        return int(out or 0) > 0
    except Exception:
        return True          # can't tell: don't act


def keep_voice_first():
    """Brain engines (Ollama's llama-server, Magnitude) run below normal so the voice and hearing always win the CPU."""
    ps = ("Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -like 'llama-server*' -or "
          "$_.ProcessName -like 'magnitude*' } | Where-Object { $_.PriorityClass -ne 'BelowNormal' } | "
          "ForEach-Object { try { $_.PriorityClass = 'BelowNormal' } catch {} }")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=30,
                       creationflags=NOWIN)
    except Exception:
        pass


def restart():
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                      str(BB / "restart_handsfree.ps1")], creationflags=NOWIN)


def main():
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 8766))      # single instance
    except OSError:
        return
    log.info("Watchdog on: restarts BillyBob if he freezes for %ss", STALE_S)
    last_restart, last_priority = 0.0, 0.0
    while True:
        time.sleep(5)
        if time.time() - last_priority > 60:          # brain restarts or reloads get put back below normal
            keep_voice_first()
            last_priority = time.time()
        try:
            age = time.time() - float(HEARTBEAT.read_text().strip())
        except Exception:
            continue                         # no heartbeat yet (starting up)
        if age > STALE_S and time.time() - last_restart > COOLDOWN_S and app_running():
            log.warning("BillyBob frozen (no heartbeat for %.0fs). Restarting him.", age)
            restart()
            last_restart = time.time()


if __name__ == "__main__":
    main()
