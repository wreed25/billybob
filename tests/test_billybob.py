r"""
BillyBob acceptance test: one command, PASS / WARN / FAIL for every piece.
READ-ONLY: it changes no settings, models or files (it only writes a results file).

Run (voice server may be running or not; the test reports either way):
  & "$HOME\BillyBob\Voice\.venv\Scripts\python.exe" "$HOME\Downloads\test_billybob.py"

First run asks for your Open WebUI API key (input hidden). To skip the prompt next
time, set it once:  [Environment]::SetEnvironmentVariable("BILLYBOB_API_KEY","sk-...","User")

Results: printed table + BillyBob\tests\results_<time>.json
"""
import getpass
import io
import json
import os
import subprocess
import time
import urllib.request
from datetime import datetime

OLLAMA = "http://127.0.0.1:11434"
OWUI = "http://127.0.0.1:8080"
VOICE = "http://127.0.0.1:8001"
TUNNEL = os.environ.get("BILLYBOB_TUNNEL_URL", "")            # your public tunnel address
LIBRARY_ID = os.environ.get("BILLYBOB_LIBRARY_ID", "")          # Open WebUI knowledge collection id
DOCS_MODEL = "billybob-docs"
MIN_FREE_VRAM_MIB = 2048

results = []


def record(name, status, detail, **data):
    results.append({"test": name, "status": status, "detail": detail, **data})
    color = {"PASS": "\033[92m", "WARN": "\033[93m", "FAIL": "\033[91m"}.get(status, "")
    print(f"{color}{status:4}\033[0m  {name:34} {detail}", flush=True)


def http(url, body=None, headers=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        code = r.status
    return code, raw, time.perf_counter() - t0


def gpu():
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total",
                          "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=15).stdout
    used, total = [int(x) for x in out.strip().split(",")]
    return used, total


def ps(cmd):
    return subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                          capture_output=True, text=True, timeout=30).stdout.strip()


def main():
    print(f"=== BillyBob acceptance test  {datetime.now():%Y-%m-%d %H:%M} ===\n")
    key = os.environ.get("BILLYBOB_API_KEY") or getpass.getpass("Open WebUI API key (hidden, Enter to skip those tests): ").strip()
    auth = {"Authorization": f"Bearer {key}"} if key else None

    # 1. Ollama up
    try:
        _, raw, _ = http(OLLAMA + "/api/version")
        record("Ollama running", "PASS", "version " + json.loads(raw).get("version", "?"))
    except Exception as e:
        record("Ollama running", "FAIL", str(e)[:120])
        return finish()

    # 2. Docs model loads, and how much of it sits on the GPU
    try:
        http(OLLAMA + "/api/generate", {"model": DOCS_MODEL, "prompt": "", "keep_alive": "30m"}, timeout=180)
        _, raw, _ = http(OLLAMA + "/api/ps")
        m = next((x for x in json.loads(raw)["models"] if x["name"].startswith(DOCS_MODEL)), None)
        pct = round(100 * m["size_vram"] / m["size"]) if m and m["size"] else 0
        others = [x["name"] for x in json.loads(raw)["models"] if not x["name"].startswith(DOCS_MODEL)]
        status = "PASS" if pct >= 99 else "FAIL"
        record("Docs model on GPU", status, f"{pct}% GPU, {m['size']/1e9:.1f} GB loaded"
               + (f"; ALSO loaded: {', '.join(others)}" if others else ""),
               gpu_percent=pct, size_gb=round(m["size"] / 1e9, 2), other_models=others)
    except Exception as e:
        record("Docs model on GPU", "FAIL", "load failed: " + str(e)[:120])

    # 3. Warm short reply (thinking off), the voice-style request
    try:
        times = []
        for _ in range(3):
            _, raw, secs = http(OLLAMA + "/api/chat", {
                "model": DOCS_MODEL, "stream": False, "think": False,
                "messages": [{"role": "user", "content": "Greet me in one short sentence."}]}, timeout=180)
            times.append(secs)
        avg = sum(times) / len(times)
        record("Warm text reply (think off)", "PASS" if avg < 2 else "FAIL",
               f"avg {avg:.2f}s over 3 (target < 2s)", seconds=[round(t, 2) for t in times])
    except Exception as e:
        record("Warm text reply (think off)", "FAIL", str(e)[:120])

    # 4. GPU headroom
    try:
        used, total = gpu()
        free = total - used
        record("GPU memory headroom", "PASS" if free >= MIN_FREE_VRAM_MIB else "WARN",
               f"{free} MiB free of {total} (want >= {MIN_FREE_VRAM_MIB})", used_mib=used, total_mib=total)
    except Exception as e:
        record("GPU memory headroom", "WARN", "nvidia-smi failed: " + str(e)[:80])

    # 5. Open WebUI up
    try:
        code, _, _ = http(OWUI + "/health")
        record("Open WebUI running", "PASS" if code == 200 else "FAIL", f"HTTP {code}")
    except Exception as e:
        record("Open WebUI running", "FAIL", str(e)[:120])

    # 6. Document retrieval through Open WebUI (the same call n8n makes)
    if auth:
        try:
            _, raw, secs = http(OWUI + "/api/chat/completions", {
                "model": DOCS_MODEL, "stream": False,
                "files": [{"type": "collection", "id": LIBRARY_ID}],
                "messages": [{"role": "user", "content": "What's the suggested price for the Savings Planner?"}]},
                headers=auth, timeout=240)
            ans = json.loads(raw)["choices"][0]["message"]["content"]
            ok = "9.99" in ans
            record("Docs answer ($9.99)", "PASS" if ok else "FAIL", f"{secs:.1f}s: {ans.strip()[:70]}", seconds=round(secs, 1))
        except Exception as e:
            record("Docs answer ($9.99)", "FAIL", str(e)[:120])
    else:
        record("Docs answer ($9.99)", "WARN", "skipped (no API key)")

    # 7. Tunnel that n8n uses
    if auth:
        try:
            code, _, _ = http(TUNNEL + "/api/models", headers={**auth, "ngrok-skip-browser-warning": "true"})
            record("ngrok tunnel for n8n", "PASS" if code == 200 else "FAIL", f"HTTP {code}")
        except Exception as e:
            record("ngrok tunnel for n8n", "FAIL", str(e)[:120])
    else:
        record("ngrok tunnel for n8n", "WARN", "skipped (no API key)")

    # 8. Voice server (original engine, port 8001)
    try:
        http(VOICE + "/health", timeout=10)
        import soundfile as sf
        _, raw, secs = http(VOICE + "/v1/audio/speech",
                            {"model": "billybob-tts", "voice": "billybob", "input": "Good morning, Bill. How can I help?"},
                            timeout=120)
        data, sr = sf.read(io.BytesIO(raw))
        dur = len(data) / sr
        rtf = dur / secs
        record("Voice server (8001)", "PASS", f"{secs:.2f}s to make {dur:.2f}s of audio (RTF {rtf:.2f})",
               synth_s=round(secs, 2), audio_s=round(dur, 2), rtf=round(rtf, 2))
    except Exception as e:
        record("Voice server (8001)", "WARN", "not running or failed: " + str(e)[:90])

    # 9. Auto-start pieces
    st = ps("(Get-ScheduledTask -TaskName 'BillyBob Open WebUI' -ErrorAction SilentlyContinue).State")
    record("Open WebUI auto-start task", "PASS" if st in ("Running", "Ready") else "FAIL", st or "missing")
    ng = ps("(Get-Service ngrok -ErrorAction SilentlyContinue).Status")
    record("ngrok service", "PASS" if ng == "Running" else "FAIL", ng or "missing")
    fa = ps("[Environment]::GetEnvironmentVariable('OLLAMA_FLASH_ATTENTION','User')")
    record("Flash attention setting", "PASS", f"OLLAMA_FLASH_ATTENTION={fa or '(not set = Ollama default)'}", value=fa)

    finish()


def finish():
    counts = {s: sum(r["status"] == s for r in results) for s in ("PASS", "WARN", "FAIL")}
    print(f"\nRESULT: {counts['PASS']} pass, {counts['WARN']} warn, {counts['FAIL']} fail")
    outdir = os.path.join(os.path.expanduser("~"), "BillyBob", "tests")
    os.makedirs(outdir, exist_ok=True)
    path = os.path.join(outdir, f"results_{datetime.now():%Y%m%d_%H%M%S}.json")
    with open(path, "w") as f:
        json.dump({"time": datetime.now().isoformat(), "summary": counts, "results": results}, f, indent=2)
    print("Saved:", path)


if __name__ == "__main__":
    os.system("")  # turn on colors in Windows console
    main()
