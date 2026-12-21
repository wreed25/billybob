"""Full-duplex audio with echo cancellation (WebRTC AudioProcessingModule via livekit).

One stream does both speaker and mic at 48 kHz in 10 ms blocks. Everything BillyBob plays is fed to the
echo canceller as the reference, so his own voice is subtracted from the mic before anything listens.
The cleaned mic is delivered as 16 kHz int16 frames of 1280 samples (80 ms) for the VAD and Whisper.

Dec 19: the audio callback now only copies samples in and out. Echo cancelling and resampling run on a separate
worker thread. Heavy work inside the real-time callback is the classic cause of an audio app freezing solid,
which is what BillyBob did twice (Dec 18 15:00 and Dec 19 09:30).
"""
import queue
import threading
import time

import numpy as np
import sounddevice as sd
from livekit import rtc
from scipy.signal import resample_poly

SR = 48000
BLOCK = 480          # 10 ms: required by the echo canceller
OUT_FRAME = 3840     # 80 ms at 48 kHz -> 1280 samples at 16 kHz


class DuplexAudio:
    def __init__(self):
        self.apm = rtc.AudioProcessingModule(echo_cancellation=True, noise_suppression=True,
                                             high_pass_filter=True, auto_gain_control=True)
        self.q = queue.Queue()
        self._buf = np.zeros(0, dtype=np.int16)
        self._lock = threading.Lock()
        self._acc = np.zeros(0, dtype=np.int16)
        self.raw = queue.Queue(maxsize=500)          # (speaker block, mic block) pairs, 10 ms each
        self._run = True
        self.worker = threading.Thread(target=self._process, daemon=True, name="aec")
        self.worker.start()
        self.stream = sd.Stream(samplerate=SR, blocksize=BLOCK, channels=1, dtype="int16",
                                latency="low", callback=self._callback)
        self.stream.start()
        lat_in, lat_out = self.stream.latency
        self.apm.set_stream_delay_ms(int(round((lat_in + lat_out) * 1000)))
        try:
            i, o = sd.default.device
            self.devices = f"mic: {sd.query_devices(i)['name']} | speaker: {sd.query_devices(o)['name']}"
        except Exception:
            self.devices = "default devices"

    # ---- audio thread ----
    def _callback(self, indata, outdata, frames, t, status):
        with self._lock:
            take = min(frames, len(self._buf))
            out = np.zeros(frames, dtype=np.int16)
            out[:take] = self._buf[:take]
            self._buf = self._buf[take:]
        outdata[:, 0] = out
        if frames != BLOCK:          # the echo canceller needs exact 10 ms blocks
            return
        try:
            self.raw.put_nowait((out, indata[:, 0].copy()))
        except queue.Full:
            pass                     # worker fell behind: drop 10 ms rather than block the audio device

    # ---- worker thread: echo cancelling + resampling, outside the real-time callback ----
    def _process(self):
        while self._run:
            try:
                out, mic_in = self.raw.get(timeout=1)
            except queue.Empty:
                continue
            ref = rtc.AudioFrame(out.tobytes(), SR, 1, BLOCK)
            self.apm.process_reverse_stream(ref)
            mic = rtc.AudioFrame(mic_in.tobytes(), SR, 1, BLOCK)
            self.apm.process_stream(mic)
            self._acc = np.concatenate([self._acc, np.frombuffer(mic.data, dtype=np.int16)])
            while len(self._acc) >= OUT_FRAME:
                chunk, self._acc = self._acc[:OUT_FRAME], self._acc[OUT_FRAME:]
                y = resample_poly(chunk.astype(np.float32), 1, 3)
                self.q.put(np.clip(y, -32768, 32767).astype(np.int16))

    # ---- mic side ----
    def frame(self):
        try:
            return self.q.get(timeout=3)
        except queue.Empty:
            # no audio for 3 s: the device went away (sleep, headphones unplugged...). Restart the app's audio.
            raise RuntimeError("audio stream stalled; reopening devices")

    def flush(self):
        while not self.q.empty():
            self.q.get_nowait()

    # ---- speaker side ----
    def play(self, audio, sr):
        """Queue audio (float -1..1) to play. Returns immediately."""
        a = np.asarray(audio, dtype=np.float32)
        if sr != SR:
            g = np.gcd(SR, sr)
            a = resample_poly(a, SR // g, sr // g)
        pcm = (np.clip(a, -1, 1) * 32767).astype(np.int16)
        with self._lock:
            self._buf = np.concatenate([self._buf, pcm])

    def playing(self):
        with self._lock:
            return len(self._buf) > 0

    def stop(self):
        with self._lock:
            self._buf = np.zeros(0, dtype=np.int16)

    def wait(self):
        t0 = time.time()
        while self.playing():
            if time.time() - t0 > 60 or not self.stream.active:
                self.stop()
                raise RuntimeError("speaker stream stalled; reopening devices")
            time.sleep(0.02)
        time.sleep(0.05)

    def close(self):
        self._run = False
        self.stream.close()
