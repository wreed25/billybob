# BillyBob: a private, hands-free voice assistant that runs on one gaming laptop

BillyBob is a JARVIS-style voice assistant built from free, open-source parts. It wakes on its name, answers out loud in a British voice, looks things up online, reads the screen on request, reports live Etsy sales, shows a full-screen HUD, and answers questions from a private document library for n8n Cloud workflows. Speech, documents, memories and screenshots never leave the laptop.

This README covers how it works, the engineering decisions behind it, and the measurements that drove them, including the experiments that didn't work.

**Hardware:** Lenovo Legion Pro 7i Gen 10: RTX 5080 Laptop GPU (16 GB VRAM), Core Ultra 9 275HX, 32 GB RAM, Windows 11.

## Architecture

```mermaid
flowchart TB
    Bill([Bill talks: "BillyBob, ..."]) --> HF
    Browser([Browser, localhost only]) --> OW

    subgraph Laptop
        HF["Hands-free app (Python)<br/>mic · echo cancellation · voice detection<br/>Whisper speech-to-text · wake word<br/>commands · memory · search · eyes · HUD"]
        OW["Open WebUI<br/>document library (RAG) · memory store · API"]
        BRAIN["Ollama: the brain<br/>Gemma 4 26B (MoE), ~95% on GPU"]
        TTS["Kokoro-82M voice server<br/>CPU, high priority"]
        DESK["Desktop actions<br/>fixed allowlist"]
        HUD["HUD window<br/>pywebview + SSE"]
        WD["Watchdog<br/>heartbeat + priority keeper"]
        HF -->|streams reply| BRAIN
        HF --> TTS
        HF --> DESK
        HF --> HUD
        HF -->|memory lookup| OW
        OW --> BRAIN
        WD -. restarts if frozen .-> HF
    end

    HF -->|live info| NET[(Web search · ESPN · Open-Meteo · Etsy API, read-only)]
    N8N[(n8n Cloud)] --> NG[ngrok tunnel<br/>3 API paths, rate-limited] --> OW
```

## What happens when you say "BillyBob, ..."

1. **Listen.** The mic runs constantly through WebRTC echo cancellation, so BillyBob doesn't hear himself. A voice detector (Silero) marks where speech starts and stops.
2. **Wake check, in two stages.** Long clips (usually TV or background chatter) are pre-screened by `tiny.en` on their first 3 seconds, primed to expect "BillyBob". Short clips, and any clip that might be a wake, go to `small.en` for an accurate transcript. Nothing is processed unless the sentence starts with "BillyBob".
3. **Fast paths first.** HUD commands, "forget...", desktop actions, voice macros ("work mode") and "look at my screen" are handled without the language model, or with one screenshot held in memory only.
4. **Context.** The real date and time are always added. Weather, NFL schedules, web results or Etsy numbers are added when the question needs them. Only saved memories scoring 0.68 or higher for relevance are included.
5. **Think and speak at the same time.** The reply streams from Ollama sentence by sentence. Each piece is synthesized while the previous one plays, and the pieces grow in length (roughly 1.6x each) so the next is always ready before the current one ends.
6. **Barge-in.** If Bill talks over him, he stops mid-sentence and answers that instead. Echo and noise filters keep his own voice from triggering this.

## Measured results that drove the design

| Decision | Before | After | How it was measured |
|---|---|---|---|
| Voice talks straight to Ollama instead of through Open WebUI | 7 to 10 s to answer, often off-topic | about 1.1 to 1.4 s to first word | `bench_voice.py` |
| Turn memory-mapping on (Ollama turns it off on Windows + CUDA by default) | 22.0 GB RAM committed | 15.1 GB | Process memory before and after |
| Voice server at high priority, brain at below-normal | 0.92 s to make each second of speech, worst 1.02 (audible crackle) | 0.44 s, worst 0.52 | `voice_load_test.py`, voice made while the brain is busy |
| Two-stage wake check | 1.6 to 22.1 s per TV clip (wake word missed) | 0.36 to 2.4 s | `handsfree.log` timings with a game on TV |
| Growing speech pieces | up to 2.5 s of dead air mid-answer | next piece ready before the current one ends | `voice.log` synthesis timings |

## Choosing the brain: what fits in 16 GB VRAM and 32 GB RAM

| Brain | Where it runs | First word | Notes |
|---|---|---|---|
| Qwen 3.5 9B (start) | 100% GPU | fast | Fit easily, but rambled and drifted off-topic |
| **Gemma 4 26B, mixture-of-experts (current)** | 95% GPU, 14 GB | **0.36 s average** | Smooth voice; reads the eyes test correctly; RAM to spare |
| Qwen4 35B-A3B, 2-bit, Ollama | 54% GPU / 46% CPU, 25 GB | 1.6 to 4.3 s live | Smartest answers, but filled RAM (2 to 4 GB left) and starved the voice |
| Same Qwen4 in Magnitude (VRAM/RAM/SSD expert tiering) | GPU + RAM + SSD | 0.32 to 0.51 s | 3 to 4 times faster than Ollama on the same model, but its RAM grew to 28.9 GB overnight even with a 15 GB cap; parked |

**The honest ceiling.** On the Artificial Analysis Intelligence Index v5.1 (December 2026), the smartest model that fits this laptop, Qwen4 35B-A3B, scores 24 with thinking on. The top cloud models score 55 to 62. So BillyBob is a fast, private assistant for quick answers, live info and voice control, not a replacement for frontier models on research or multi-step work. He's told to say so instead of pretending.

## Security and privacy

- Only one way in from the internet: an ngrok tunnel locked to three API paths (chat, model list, health), rate-limited to 30 requests per minute, so n8n Cloud can query the document library. Ollama's own port is never exposed.
- API keys and tokens live in Windows Credential Manager (`keyring`), never in files or logs. Personal settings sit in `HandsFree/settings.json` and `personality.txt`, both git-ignored.
- Etsy access is read-only (OAuth with PKCE; scopes `shops_r listings_r transactions_r`).
- Desktop control is a fixed allowlist: no closing apps, no shutdown, no file deletion. **Ctrl+Alt+Q** is a kill switch.
- Screen vision is on request only: one screenshot, in memory, never saved or sent anywhere.
- Optional `bigbrain.py` sends only requests Bill explicitly asks for to the Claude API, with a monthly spending cap. It's off by default and not configured.

## Reliability

- **Watchdog:** a separate process restarts the app if its heartbeat stops for 45 seconds. It was added after two real freezes where the app stayed running but stopped listening. Every minute it also keeps the brain engines below normal priority.
- **Self-healing audio:** reconnects when the mic or speakers change, for example after sleep or unplugging headphones.
- **Acceptance test:** `tests/test_billybob.py` runs 11 PASS/WARN/FAIL checks covering the model on GPU, reply speed, GPU headroom, Open WebUI, a known document answer, the tunnel, the voice server, auto-start, ngrok and flash attention.
- **Monitor:** `brain_monitor.py` logs GPU, RAM, CPU and engine memory every 30 seconds. It's how the Magnitude memory growth was caught.

## Lessons learned

1. **Measure under the real load.** Bench tests ran Qwen4 at 1.6 s with nothing else going. Live, with speech recognition, the HUD and the voice running together, it was 1.6 to 4.3 s with crackle.
2. **Windows scheduling matters.** Task Scheduler starts tasks at below-normal priority, which starved the voice server whenever the brain spilled onto the CPU. One `SetPriorityClass` call fixed what looked like an audio bug.
3. **Default settings aren't neutral.** Ollama disables memory-mapping on Windows + CUDA. Turning it on saved about 7 GB of RAM.
4. **A memory cap isn't a guarantee.** Magnitude's RAM limit didn't bound total process memory. Only an overnight monitor log showed it.
5. **Personality can cause hallucinations.** A persona that says "I'll have a look, sir" without a tool to look will invent results. The fix was an explicit can/can't-do list in the system prompt.
6. **Know the ceiling.** Local models on a 16 GB GPU are 2 to 3 times behind frontier models on hard tasks. The right design uses them where privacy, cost and latency matter most.

## Repo layout

```
HandsFree/            the hands-free app: listening, wake word, brain, voice, commands, HUD, watchdog
  hud/                HUD window (pywebview) and its local server
  settings.example.json   copy to settings.json and fill in (git-ignored)
  personality.example.txt copy to personality.txt to customise (git-ignored)
Voice/Kokoro/         Kokoro-82M text-to-speech server (FastAPI, port 8001)
tests/                acceptance test
*.ps1                 install, restart and ngrok lock-down scripts (Windows)
bench_compare.py      head-to-head brain benchmark
voice_load_test.py    voice speed while the brain is busy
Modelfile.docs.gemma26    Ollama model definition for the brain
```

## Setup (Windows)

1. Install [Ollama](https://ollama.com) and [Open WebUI](https://openwebui.com), then build the brain: `ollama create billybob-docs -f Modelfile.docs.gemma26`.
2. Voice server: create a venv in `Voice/Kokoro`, run `pip install -r requirements.txt`, download `kokoro-v1.0.onnx` and `voices-v1.0.bin`, then run `kokoro_server.py`.
3. Hands-free app: create a venv in `HandsFree`, run `pip install -r requirements.txt`, copy `settings.example.json` to `settings.json` and fill it in, then run `install_handsfree.ps1` to register auto-start.
4. Run the acceptance test: `python tests/test_billybob.py`.

## License

MIT. See [LICENSE](LICENSE).

## Built with

Ollama · Open WebUI · Gemma 4 · faster-whisper · Silero VAD · LiveKit WebRTC audio processing · Kokoro-82M · pywebview · n8n · ngrok · Open-Meteo · Etsy Open API v3 · ESPN public API · DDGS
