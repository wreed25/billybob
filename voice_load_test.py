"""Times BillyBob's voice (Kokoro, port 8001) WHILE the brain is busy writing a long answer, like in real use.
Ratio = seconds to make the audio / seconds the audio lasts. Under 1.0 = smooth; over 1.0 = gaps and crackle.
Run with the HandsFree venv python. Prints one summary line."""
import io
import sys
import threading
import time

import requests
import soundfile as sf

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent / "HandsFree"))
import brain_engine  # noqa: E402

LINES = ["Right sir, the Packers kick off at one o'clock this afternoon.",
         "They're playing at Lambeau Field, and it should be a cold one.",
         "Shall I remind you about twenty minutes before the game starts?",
         "Your Etsy shop had a quiet morning, but the weekend usually picks up.",
         "I'd keep an eye on the debt planner listing, it's getting views."]


def busy_brain(stop):
    msgs = [{"role": "user", "content": "Write a long, detailed history of the Green Bay Packers."}]
    while not stop.is_set():
        try:
            for _ in brain_engine.stream(msgs, {"temperature": 0.7, "top_p": 0.8}, 400):
                if stop.is_set():
                    break
        except Exception:
            time.sleep(1)


def main():
    stop = threading.Event()
    t = threading.Thread(target=busy_brain, args=(stop,), daemon=True)
    t.start()
    time.sleep(3)                                   # let the brain get going
    ratios = []
    for line in LINES:
        t0 = time.perf_counter()
        r = requests.post("http://127.0.0.1:8001/v1/audio/speech", json={"input": line}, timeout=60)
        made = time.perf_counter() - t0
        audio, sr = sf.read(io.BytesIO(r.content))
        ratios.append(made / (len(audio) / sr))
    stop.set()
    print(f"voice ratio while brain busy: avg {sum(ratios) / len(ratios):.2f}, worst {max(ratios):.2f} "
          f"(under 1.0 = smooth) | each: " + ", ".join(f"{x:.2f}" for x in ratios))


if __name__ == "__main__":
    main()
