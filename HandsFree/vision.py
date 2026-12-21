"""BillyBob's eyes: on request only, take ONE screenshot and ask the local model about it.

- Only when Bill asks ("BillyBob, what am I looking at?"). Never watches in the background.
- The screenshot lives in memory for a few seconds and goes only to Ollama on this laptop.
  It is never saved to disk, never logged, never sent to Open WebUI, n8n or through ngrok.
  Goes to Magnitude or Ollama (both local) depending on brain.json.
- Uses billybob-docs (already loaded on the GPU), so no second model eats GPU memory.
"""
import base64
import io
import re
import time

import requests

import brain_engine

OLLAMA = "http://127.0.0.1:11434"
MODEL = "billybob-docs"
MAX_SIDE = 1280          # shrink big screens: faster, and text is still readable

TRIGGER = re.compile(
    r"\b(what(?:'s| is| am i)? (?:on|looking at|this on)? ?(?:my|the) screen|what am i looking at|"
    r"(?:look|looking) at (?:my|the|this) (?:screen|error|page|email|window|chart|listing)|look at this|"
    r"(?:can|could) you see (?:my|the|this)|(?:check|scan|read) (?:my|the|this) (?:screen|error|page|email|window|chart|listing|message)|"
    r"what does (?:this|that) (?:say|error mean|mean)|read (?:this|that)(?: for me| to me)?\b|"
    r"what(?:'s| is) (?:this|that) (?:error|message)|eyes on (?:this|the screen))", re.I)

SYSTEM = ("You are BillyBob, Bill's cheeky British butler AI. You are looking at a screenshot of Bill's screen "
          "that he just asked about. Answer his question about it in one to three short spoken sentences: "
          "plain words, no markdown, no lists, no URLs read out letter by letter. Only describe what is "
          "actually visible; if text is too small or unclear, say so instead of guessing. If it is an error, "
          "say what it means and the most likely fix. Call him sir. A dash of wit is welcome.")


def wants_vision(text):
    return bool(TRIGGER.search(text))


def screenshot_b64():
    """Grab the monitor the mouse is on (primary if unsure). Returns base64 JPEG, held in memory only."""
    import ctypes
    import mss
    from PIL import Image

    with mss.mss() as sct:
        mon = sct.monitors[1]
        try:
            class P(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
            p = P()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
            for m in sct.monitors[1:]:
                if m["left"] <= p.x < m["left"] + m["width"] and m["top"] <= p.y < m["top"] + m["height"]:
                    mon = m
                    break
        except Exception:
            pass
        shot = sct.grab(mon)
    img = Image.frombytes("RGB", shot.size, shot.rgb)
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def ask(question, image_b64=None, timeout=120):
    """Ask the model about the screen. Returns (answer, seconds)."""
    t0 = time.perf_counter()
    img = image_b64 or screenshot_b64()
    # Magnitude or Ollama per brain.json (both on this laptop; the picture never leaves it)
    answer = brain_engine.once([{"role": "system", "content": SYSTEM},
                                {"role": "user", "content": question, "images": [img]}],
                               {"temperature": 0.4}, 160, timeout=timeout).strip()
    answer = re.sub(r"[*_#`]+", "", answer)
    return answer, time.perf_counter() - t0


def has_vision(model=MODEL):
    """True if Ollama reports this model can take images."""
    r = requests.post(f"{OLLAMA}/api/show", json={"model": model}, timeout=30)
    r.raise_for_status()
    return "vision" in (r.json().get("capabilities") or [])


def warm_up():
    """Load the eyes once at startup (a tiny blank picture, never saved) so Bill's first real look is fast.
    Returns seconds taken."""
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(buf, "JPEG")
    return ask("Reply with the single word: ready", base64.b64encode(buf.getvalue()).decode())[1]


def self_test():
    """Draw a known picture and check the model reads it. Prints a plain report."""
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (900, 300), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 64)
    except Exception:
        font = ImageFont.load_default()
    d.text((40, 60), "ERROR 42: PRINTER ON FIRE", fill="red", font=font)
    d.rectangle([40, 190, 300, 260], fill="blue")
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    ans, secs = ask("Read the text in this picture exactly, and name the colour of the box.",
                    base64.b64encode(buf.getvalue()).decode())
    low = ans.lower()
    ok = "fire" in low and "printer" in low and "blue" in low   # he may paraphrase; these words prove he read it
    return ok, ans, secs


if __name__ == "__main__":
    import sys
    if "--check" in sys.argv:
        print("VISION_CAPABLE" if has_vision() else "NO_VISION")
    else:
        ok, ans, secs = self_test()
        print(("PASS" if ok else "FAIL") + f" ({secs:.1f}s): {ans}")
