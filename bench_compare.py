"""Head-to-head: BillyBob's current brain vs other Ollama models. Same personality, same 8 questions,
plus the eyes test and GPU memory. Each model is tested ALONE on the GPU (fair timing), then BillyBob's
brain is reloaded. Writes bench_compare.txt. Changes nothing in BillyBob, n8n or Open WebUI.
Run: HandsFree\\.venv\\Scripts\\python.exe bench_compare.py"""
import base64
import sys
import io
import json
import time
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont

OLLAMA = "http://127.0.0.1:11434"
HERE = Path(__file__).resolve().parent
PERS = (HERE / "HandsFree" / "personality.example.txt").read_text(encoding="utf-8")
MODELS = {
    # name: published recommended sampling for that family (add any Ollama model the same way)
    "billybob-docs": {"temperature": 1.0, "top_p": 0.95, "top_k": 64, "use_mmap": True},
    "gemma4:12b": {"temperature": 1.0, "top_p": 0.95, "top_k": 64},
    "gemma4:26b": {"temperature": 1.0, "top_p": 0.95, "top_k": 64},
    # Qwen family: published non-thinking settings; mmap on so Ollama doesn't keep a full extra copy in RAM
    # "<qwen model tag>": {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5, "use_mmap": True},
}
# pick models on the command line:  python bench_compare.py billybob-docs gemma4:12b
if len(sys.argv) > 1:
    MODELS = {m: MODELS.get(m, {"temperature": 0.7, "top_p": 0.9}) for m in sys.argv[1:]}
OUTFILE = "bench_compare.txt" if len(sys.argv) <= 1 else "bench_" + "_vs_".join(
    m.split("/")[-1].replace(":", "-") for m in MODELS) + ".txt"
QS = ["Why isn't my Etsy shop getting sales?", "Tell me a dirty joke.", "Tell me another dirty joke.",
      "Give me a dirty joke about golf.", "What's the capital of Australia?", "okay so we are on to",
      "How do I make my n8n workflow run every morning?", "What should I eat for dinner tonight?"]


def unload(m):
    try:
        requests.post(f"{OLLAMA}/api/generate", json={"model": m, "keep_alive": 0}, timeout=60)
    except Exception:
        pass


def ask(model, opts, messages):
    t0 = time.perf_counter(); first = None; text = ""
    r = requests.post(f"{OLLAMA}/api/chat", stream=True, timeout=300, json={
        "model": model, "stream": True, "think": False, "keep_alive": "10m", "messages": messages,
        "options": {**opts, "num_predict": 120, "num_ctx": 8192}})
    r.raise_for_status()
    for line in r.iter_lines(decode_unicode=True):
        if not line:
            continue
        j = json.loads(line)
        d = (j.get("message") or {}).get("content") or ""
        if d and first is None:
            first = time.perf_counter() - t0
        text += d
        if j.get("done"):
            break
    return text.strip(), first or 0, time.perf_counter() - t0


def eyes_test(model, opts):
    img = Image.new("RGB", (900, 300), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 64)
    except Exception:
        font = ImageFont.load_default()
    d.text((40, 60), "ERROR 42: PRINTER ON FIRE", fill="red", font=font)
    d.rectangle([40, 190, 300, 260], fill="blue")
    buf = io.BytesIO(); img.save(buf, "JPEG")
    msgs = [{"role": "user", "content": "Read the text in this picture exactly, and name the colour of the box.",
             "images": [base64.b64encode(buf.getvalue()).decode()]}]
    try:
        ans, _, total = ask(model, opts, msgs)
        low = ans.lower()
        ok = "fire" in low and "printer" in low and "blue" in low
        return f"{'PASS' if ok else 'FAIL'} ({total:.1f}s): {ans}"
    except Exception as e:
        return f"FAIL: {e}"


def ram():
    import subprocess
    ps = ("$o=Get-CimInstance Win32_OperatingSystem; $l=Get-Process llama-server -EA SilentlyContinue | "
          "Measure-Object PrivateMemorySize64 -Sum; '{0:N1} GB committed by Ollama, {1:N1} GB RAM free' -f "
          "($l.Sum/1GB), ($o.FreePhysicalMemory/1MB)")
    try:
        return subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                              timeout=60).stdout.strip()
    except Exception:
        return "unknown"


def gpu(model):
    for m in requests.get(f"{OLLAMA}/api/ps", timeout=10).json().get("models", []):
        if m.get("name", "").startswith(model.split(":")[0]) or m.get("model") == model:
            vram, size = m.get("size_vram", 0), m.get("size", 0)
            spill = "" if vram >= size else f"  (WARNING: {(size - vram) / 1e9:.1f} GB spilled to CPU)"
            return f"{vram / 1e9:.1f} GB on GPU{spill}"
    return "not loaded?"


out = []
for model, opts in MODELS.items():
    for other in MODELS:
        if other != model:
            unload(other)
    time.sleep(3)
    out.append(f"===== {model} =====")
    print(out[-1])
    ask(model, opts, [{"role": "user", "content": "hi"}])          # load + warm up, not timed
    out.append(f"GPU memory: {gpu(model)}")
    out.append(f"RAM: {ram()}")
    firsts = []
    for q in QS:
        sysmsg = PERS + "\n\nCurrent local date and time: " + time.strftime("%A %I:%M %p")
        ans, first, total = ask(model, opts, [{"role": "system", "content": sysmsg}, {"role": "user", "content": q}])
        firsts.append(first)
        out.append(f"Q: {q}\n  first word {first:.2f}s | full {total:.2f}s\n  A: {ans}")
        print(out[-1])
    out.append(f"Average first word: {sum(firsts) / len(firsts):.2f}s")
    out.append("Eyes test: " + eyes_test(model, opts))
    print(out[-2], out[-1], sep="\n")
    out.append("")

# put BillyBob's brain back the way it was
for m in MODELS:
    if m != "billybob-docs":
        unload(m)
requests.post(f"{OLLAMA}/api/generate", json={"model": "billybob-docs", "keep_alive": -1}, timeout=300)
out.append("BillyBob's brain reloaded: " + gpu("billybob-docs"))
(HERE / OUTFILE).write_text("\n".join(out), encoding="utf-8")
print("\nSaved", OUTFILE)
