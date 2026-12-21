"""Logs graphics memory, RAM, CPU and Magnitude's memory every 30 seconds while Bill talks to BillyBob.
Started hidden by magnitude_trial.ps1, stopped by its -Rollback. One copy only. Writes BillyBob\\brain_monitor.log.
Reads numbers only; nothing about what Bill says."""
import ctypes
import socket
import subprocess
import time
from pathlib import Path

BB = Path(__file__).resolve().parent.parent
OUT = BB / "brain_monitor.log"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class MEM(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def ram_free_gb():
    m = MEM(); m.dwLength = ctypes.sizeof(MEM)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.ullAvailPhys / 2**30


def cpu_times():
    idle, kern, user = (ctypes.c_ulonglong() for _ in range(3))
    ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user))
    return idle.value, kern.value + user.value        # kernel time includes idle


def gpu():
    try:
        o = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10,
                           creationflags=NOWIN).stdout.strip()
        used, total, util = (int(x) for x in o.split(","))
        return f"GPU {used / 1024:.1f}/{total / 1024:.0f} GB, {util}% busy"
    except Exception:
        return "GPU ?"


def committed(names):
    ps = (f"Get-Process {names} -ErrorAction SilentlyContinue | Measure-Object PrivateMemorySize64 -Sum | % Sum")
    try:
        b = float(subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                                 timeout=30, creationflags=NOWIN).stdout.strip() or 0)
        return b / 2**30
    except Exception:
        return -1


def main():
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 8767))
    except OSError:
        return
    with OUT.open("a", encoding="utf-8") as f:
        f.write(f"=== monitor started {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
    i0, t0 = cpu_times()
    while True:
        time.sleep(30)
        i1, t1 = cpu_times()
        cpu = 100 * (1 - (i1 - i0) / max(t1 - t0, 1)); i0, t0 = i1, t1
        line = (f"{time.strftime('%H:%M:%S')} | {gpu()} | RAM free {ram_free_gb():.1f} GB | CPU {cpu:.0f}% | "
                f"Magnitude {committed('magnitude-inference'):.1f} GB | Ollama {committed('llama-server'):.1f} GB")
        with OUT.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


if __name__ == "__main__":
    main()
