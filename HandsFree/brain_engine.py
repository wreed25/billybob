"""Which engine runs BillyBob's brain: Magnitude or Ollama. One place for voice, eyes and memory saving.

brain.json decides:
    {"engine": "magnitude", "magnitude_model": "hf:...", "voice_options": {...}}
    {"engine": "ollama", "voice_options": {...}}          (or no "engine" key = Ollama, exactly as before)

Magnitude (OpenAI-compatible API on 127.0.0.1:10100, this laptop only) splits the model across the graphics card,
RAM and SSD. If Magnitude doesn't answer, every call falls back to Ollama's billybob-docs automatically, so
BillyBob never goes silent. Screenshots still never leave this laptop: both engines are local.
"""
import json
import logging
import re
import time
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
OLLAMA = "http://127.0.0.1:11434"
OLLAMA_MODEL = "billybob-docs"
MAGNITUDE = "http://127.0.0.1:10100/inference/v1"
log = logging.getLogger("billybob")


def _cfg():
    try:
        return json.loads((HERE / "brain.json").read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


CFG = _cfg()
ENGINE = CFG.get("engine", "ollama")
MAG_MODEL = CFG.get("magnitude_model", "")
_mag_extras_ok = True      # top_k is a llama.cpp extra; dropped automatically if Magnitude ever rejects it


def engine():
    return "magnitude" if ENGINE == "magnitude" and MAG_MODEL else "ollama"


# ---------------------------------------------------------------- Magnitude (OpenAI format)
def _mag_messages(messages):
    """Ollama-style images (list of base64) -> OpenAI image_url content parts."""
    out = []
    for m in messages:
        imgs = m.get("images")
        if imgs:
            parts = [{"type": "text", "text": m.get("content", "")}]
            parts += [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b}} for b in imgs]
            out.append({"role": m["role"], "content": parts})
        else:
            out.append({"role": m["role"], "content": m.get("content", "")})
    return out


def _mag_body(messages, opts, max_tokens, stream, json_mode=False):
    body = {"model": MAG_MODEL, "messages": _mag_messages(messages), "stream": stream, "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": False}}       # thinking off, as tested
    for k in ("temperature", "top_p", "presence_penalty"):
        if k in opts:
            body[k] = opts[k]
    if _mag_extras_ok and "top_k" in opts:
        body["top_k"] = opts["top_k"]
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    return body


def _mag_post(body, stream, timeout):
    global _mag_extras_ok
    r = requests.post(f"{MAGNITUDE}/chat/completions", json=body, stream=stream, timeout=timeout)
    if r.status_code == 400 and ("top_k" in body or "response_format" in body):
        log.warning("Magnitude rejected an extra setting (%s); retrying without it", r.text[:150])
        body.pop("top_k", None)
        body.pop("response_format", None)
        _mag_extras_ok = False
        r = requests.post(f"{MAGNITUDE}/chat/completions", json=body, stream=stream, timeout=timeout)
    r.raise_for_status()
    return r


# ---------------------------------------------------------------- public calls
def stream(messages, opts, max_tokens, timeout=120):
    """Yield the reply piece by piece. Magnitude first (if chosen), Ollama if Magnitude can't be reached."""
    if engine() == "magnitude":
        try:
            r = _mag_post(_mag_body(messages, opts, max_tokens, True), True, timeout)
        except requests.RequestException as e:
            log.warning("Magnitude failed (%s); using Ollama", e)
        else:
            for line in r.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    piece = json.loads(data)["choices"][0].get("delta", {}).get("content")
                except (KeyError, IndexError, json.JSONDecodeError):
                    continue
                if piece:
                    yield piece
            return
    r = requests.post(f"{OLLAMA}/api/chat", stream=True, timeout=timeout, json={
        "model": OLLAMA_MODEL, "messages": messages, "stream": True, "think": False, "keep_alive": -1,
        "options": {**opts, "num_predict": max_tokens}})
    r.raise_for_status()
    for line in r.iter_lines(decode_unicode=True):
        if not line:
            continue
        try:
            j = json.loads(line)
        except json.JSONDecodeError:
            continue
        piece = (j.get("message") or {}).get("content")
        if piece:
            yield piece
        if j.get("done"):
            break


def once(messages, opts, max_tokens, json_mode=False, timeout=120):
    """Whole reply in one go (eyes, memory saving)."""
    if engine() == "magnitude":
        try:
            r = _mag_post(_mag_body(messages, opts, max_tokens, False, json_mode), False, timeout)
            return r.json()["choices"][0]["message"]["content"] or ""
        except requests.RequestException as e:
            log.warning("Magnitude failed (%s); using Ollama", e)
    body = {"model": OLLAMA_MODEL, "stream": False, "think": False, "keep_alive": -1,
            "options": {**opts, "num_predict": max_tokens}, "messages": messages}
    if json_mode:
        body["format"] = "json"
    r = requests.post(f"{OLLAMA}/api/chat", timeout=timeout, json=body)
    if r.status_code != 200:
        raise RuntimeError(f"Ollama said {r.status_code}: {r.text[:200]}")
    return r.json()["message"]["content"] or ""


def parse_json(text):
    """JSON out of a reply, even if the model wrapped it in ``` fences or added a sentence."""
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0) if m else text)


if __name__ == "__main__":
    # quick check:  python brain_engine.py
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # replies can contain emoji
    logging.basicConfig(level=logging.INFO)
    print("Engine:", engine(), MAG_MODEL if engine() == "magnitude" else OLLAMA_MODEL)
    opts = CFG.get("voice_options", {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5})
    for q in ["What's the capital of Australia? One sentence.", "Tell me a dirty joke.", "Say hello in five words."]:
        t0 = time.perf_counter(); first = None; text = ""
        for p in stream([{"role": "user", "content": q}], opts, 80):
            if first is None:
                first = time.perf_counter() - t0
            text += p
        print(f"  first word {first or 0:.2f}s | full {time.perf_counter() - t0:.2f}s | {text.strip()[:120]}")
    print("  JSON:", parse_json(once([{"role": "system", "content": 'Reply with JSON only: {"facts": ["..."]}'},
                                       {"role": "user", "content": "My dog is named Rex."}],
                                      {"temperature": 0}, 80, json_mode=True)))
