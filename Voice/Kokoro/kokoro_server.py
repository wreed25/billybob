"""BillyBob voice server - Kokoro-82M (voice bm_lewis), runs on CPU.
Same API as the old voice server (port 8001), so Open WebUI needs no changes.
"""
import io
import logging
import re
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response, StreamingResponse
from kokoro_onnx import Kokoro
from pydantic import BaseModel

HERE = Path(__file__).resolve().parent
VOICE_NAME = "lewis70_george30"   # approved Dec 16: sample A (70% bm_lewis + 30% bm_george)
BASE_SPEED = 0.92                  # calmer pace
LANG = "en-gb"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("billybob-voice")

# Voice first: Task Scheduler starts this below normal priority, so a busy brain starved the voice (crackle).
# High priority makes the voice get the CPU first. Windows only; harmless anywhere else.
try:
    import ctypes
    ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x80)  # HIGH_PRIORITY_CLASS
    log.info("Voice server priority: High (voice first)")
except Exception as e:
    log.warning("Couldn't raise voice priority: %s", e)

log.info("Loading BillyBob's voice (Kokoro %s, CPU)...", VOICE_NAME)
kokoro = Kokoro(str(HERE / "kokoro-v1.0.onnx"), str(HERE / "voices-v1.0.bin"))
VOICE = 0.7 * kokoro.get_voice_style("bm_lewis") + 0.3 * kokoro.get_voice_style("bm_george")
kokoro.create("Ready.", voice=VOICE, speed=1.0, lang=LANG)  # warm-up
log.info("BillyBob's voice is ready, sir. (Kokoro %s, speed %.2f)", VOICE_NAME, BASE_SPEED)

app = FastAPI(title="BillyBob Voice Server (Kokoro)")


class SpeechRequest(BaseModel):
    model: str = "billybob-tts"
    input: str
    voice: str = "billybob"
    response_format: str = "wav"
    speed: float = 1.0


def clean(req):
    text = re.sub(r"[*#`_>|]", "", req.input).strip()
    if not text:
        raise HTTPException(400, "Input text is empty.")
    if len(text) > 4000:
        raise HTTPException(400, "Input exceeds 4000 characters.")
    speed = min(max((req.speed or 1.0) * BASE_SPEED, 0.5), 2.0)
    return text, speed


@app.get("/health")
def health():
    return {"status": "ready", "voice": VOICE_NAME, "engine": "Kokoro-82M (ONNX, CPU)", "processing": "local"}


@app.get("/v1/models")
def models():
    return {"object": "list", "data": [{"id": "billybob-tts", "object": "model", "owned_by": "local"}]}


@app.post("/v1/audio/speech")
def speech(req: SpeechRequest):
    text, speed = clean(req)
    t0 = time.perf_counter()
    audio, sr = kokoro.create(text, voice=VOICE, speed=speed, lang=LANG)
    secs = time.perf_counter() - t0
    log.info("Speech generated in %.2fs for %.2fs of audio", secs, len(audio) / sr)
    buf = io.BytesIO()
    sf.write(buf, audio, sr, format="WAV", subtype="PCM_16")
    return Response(content=buf.getvalue(), media_type="audio/wav")


@app.post("/v1/audio/speech/stream")
def speech_stream(req: SpeechRequest):
    text, speed = clean(req)
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]

    def gen():
        for s in sentences:
            audio, _ = kokoro.create(s, voice=VOICE, speed=speed, lang=LANG)
            yield (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()

    return StreamingResponse(gen(), media_type="audio/pcm", headers={"X-Sample-Rate": "24000"})


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8001, workers=1)
