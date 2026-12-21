"""BillyBob hands-free: say "BillyBob, ..." and talk.

Ears:  full-duplex audio with WebRTC echo cancellation (audio_io.py), Silero voice detector,
       faster-whisper small.en on the CPU. "BillyBob, what's the weather?" works in one breath.
Brain: Open WebUI model "billybob-voice" (streaming, memory on).   Voice: voice server on port 8001.
Hands: desktop.py, a fixed allowlist of local actions, plus voice macros ("BillyBob, work mode") from macros.json.
Eyes:  vision.py, one screenshot only when asked ("BillyBob, what am I looking at?"), local model only.
HUD:   hud/hud_app.py, the always-on-top ring + captions + status panels, driven through hud.py.
Kill switch: Ctrl+Alt+Q stops him talking and cancels a running macro.
He stops talking the moment you talk over him, waits 1.6 s of silence before deciding you're done,
and listens ~5 s for a follow-up after each reply.

First run:  python billybob_handsfree.py --setup   (stores your Open WebUI API key in Windows Credential Manager)
"""
import io
import json
import logging
import queue
import re
import sys
import threading
import time
from pathlib import Path

import keyring
import numpy as np
import requests
import soundfile as sf

import briefing
import desktop
import etsy
import hud
import killswitch
import search
import bigbrain
import brain_engine
import vision

HERE = Path(__file__).resolve().parent
LOG = HERE.parent / "handsfree.log"
OPENWEBUI = "http://127.0.0.1:8080"
VOICE_URL = "http://127.0.0.1:8001/v1/audio/speech"
MODEL = "billybob-voice"
WAKE_RE = re.compile(r"^\W*(?:(?:um|uh|so|and)\W+)?(?:(?:hey|hi|okay|ok|yo|(?:good\W+)?(?:morning|evening|afternoon))\W+)?bill(?:y|ie|i|ey)?[\s-]*bob+(?:by)?\b[\s,.!?]*", re.I)
RATE = 16000
FRAME = 1280                # 80 ms
SPEECH_PROB = 0.5           # Silero VAD, normal listening
BARGE_PROB = 0.6            # Silero VAD while he is talking (mic is echo-cancelled; stricter so leaked echo can't stop him)
BARGE_MIN_S = 0.7           # this much of your voice while he talks = he stops
END_SILENCE_S = 1.6         # pause this long before he decides you've finished
START_TIMEOUT_S = 5.0       # wait for you to start talking (after wake word or for follow-up)
MAX_UTTERANCE_S = 20.0
HISTORY_TURNS = 6
HISTORY_RESET_S = 300
MAX_REPLY_TOKENS = 70       # hard cap so he can't ramble
WORD_BUDGET = 20            # once he's said this many words he finishes the sentence and stops (Bill: cut 50%, then 50% again)
QUESTION_GRACE = 6          # a question may get this many extra words for its punchline
INFO_WORD_BUDGET = 45       # real questions ("why...", "how do I...", "explain...") get room for an actual answer
INFO_RE = re.compile(r"^\W*(?:(?:so|ok|okay|hey|and|but)\W+)?(?:what|why|how|when|where|who|which|whose|"
                     r"can you (?:explain|tell me (?:about|how|why|what))|explain|tell me (?:about|how|why|what)|"
                     r"give me (?:a few|some|the) (?:reasons|ideas|steps|options)|should i|is it|are there|do you know)\b", re.I)
JOKE_RE = re.compile(r"\b(joke|funny|roast|make me laugh)\b", re.I)
QUIET_WORDS = {"stop", "wait", "hold", "on", "enough", "quiet", "shush", "shut", "up", "please", "okay", "ok",
               "thanks", "thank", "you", "that's", "it", "fine", "billybob", "billy", "bob", "hey"}
# Whisper sometimes "hears" these in noise; never treat them as speech
HALLUCINATIONS = ("thanks for watching", "thank you for watching", "please subscribe", "like and subscribe",
                  "see you next time", "bye bye", "subtitles by", "transcribed by")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=[logging.FileHandler(LOG, encoding="utf-8"), logging.StreamHandler(sys.stdout)])
log = logging.getLogger("handsfree")
AUDIO = None   # DuplexAudio, created in main()
KILLED = threading.Event()   # kill switch pressed: stop talking, drop the conversation, wait for "BillyBob"
_kill_started = False
CHECKING = None          # "Checking, sir." audio, made once at startup


def on_kill():
    KILLED.set()
    desktop.KILL.set()
    if AUDIO:
        AUDIO.stop()
    hud.state("idle")
    hud.caption("BillyBob", "Standing down, sir.")
    log.info("Kill switch pressed")


HUD_WORD = re.compile(r"\bhud\b|\bh\.\s?u\.\s?d\b|\bheads[ -]up(?: display)?\b", re.I)
HUD_VERB = re.compile(r"\b(show|hide|bring back|close|bigger|smaller|big|small|expand|shrink|minimi[sz]e|maximi[sz]e)\b", re.I)


def hud_command(text):
    """'hide the HUD', 'make the HUD bigger'... -> show / hide / big / small, else None."""
    if not HUD_WORD.search(text):
        return None
    m = HUD_VERB.search(text)
    if not m:
        return None
    verb = m.group(1).lower()
    return ("hide" if verb in ("hide", "close") or verb.startswith("minim") else
            "big" if verb in ("bigger", "big", "expand") or verb.startswith("maxim") else
            "small" if verb in ("smaller", "small", "shrink") else "show")


# ---------------------------------------------------------------- setup / key
def get_key():
    return keyring.get_password("BillyBob", "openwebui_api_key")


def setup():
    """Read the API key from the clipboard (copy it first), test it, save it, then clear the clipboard."""
    import subprocess
    key = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard"],
                         capture_output=True, text=True).stdout.strip()
    if not key.startswith("sk-"):
        print("Your clipboard doesn't hold an API key (it should start with sk-). Copy the key and run again.")
        sys.exit(1)
    r = requests.get(f"{OPENWEBUI}/api/models", headers={"Authorization": f"Bearer {key}"}, timeout=10)
    if r.status_code != 200:
        print(f"That key didn't work (HTTP {r.status_code}). Nothing saved. Copy the key again and re-run.")
        sys.exit(1)
    keyring.set_password("BillyBob", "openwebui_api_key", key)
    subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ' '"])
    print("Key works and is saved in Windows Credential Manager. Clipboard cleared.")


# ---------------------------------------------------------------- sound out
def beep(freq=880, dur=0.12, vol=0.25, rate=24000):
    t = np.linspace(0, dur, int(rate * dur), False)
    AUDIO.play((np.sin(2 * np.pi * freq * t) * vol * np.hanning(len(t))).astype(np.float32), rate)
    AUDIO.wait()


def tts(text):
    r = requests.post(VOICE_URL, json={"input": text}, timeout=60)
    r.raise_for_status()
    return sf.read(io.BytesIO(r.content), dtype="float32")


def say(text):
    hud.state("speak")
    hud.caption("BillyBob", text)
    a, sr = tts(text)
    if KILLED.is_set():
        return
    AUDIO.play(a, sr)
    AUDIO.wait()


# ---------------------------------------------------------------- listening
def words(t):
    return re.findall(r"[a-z']+", t.lower())


def find_wake(text):
    """Return (woke, rest). The name must start the utterance or one of its sentences
    ("...so anyway. BillyBob, what time is it?" wakes; "I watched Billy Bob Thornton" doesn't)."""
    parts = re.split(r"(?<=[.!?])\s+", text)
    for i, part in enumerate(parts):
        m = WAKE_RE.search(part)
        if m:
            rest = part[m.end():].strip()
            tail = " ".join(parts[i + 1:]).strip()
            return True, (rest + " " + tail).strip()
    return False, ""


def record(mic, vad, start_timeout=START_TIMEOUT_S, already=None, end_silence=None, max_s=None):
    """Wait for speech to start, then record until END_SILENCE_S of silence. start_timeout=None waits forever.
    already: frames captured during an interruption; keep recording from there."""
    frames, started, silent, waited = (list(already), True, 0.0, 0.0) if already else ([], False, 0.0, 0.0)
    step = FRAME / RATE
    while True:
        f = mic.frame()
        p = vad.predict(f)
        if not started:
            waited += step
            if p >= SPEECH_PROB:
                started = True
                frames.append(f)
            elif start_timeout is not None and waited >= start_timeout:
                return None
            else:
                frames = (frames + [f])[-4:]  # keep ~0.3 s before speech starts
            continue
        frames.append(f)
        silent = 0.0 if p >= SPEECH_PROB else silent + step
        if silent >= (end_silence or END_SILENCE_S) or len(frames) * step >= (max_s or MAX_UTTERANCE_S):
            return np.concatenate(frames).astype(np.float32) / 32768.0


WAKE_WHISPER = None
WAKE_HEAD_S = 3.0                                  # seconds of each clip the fast wake check listens to
WAKE_SHORT_S = 5.0                                 # clips this short skip the fast check: small.en decides
WAKE_HINT = re.compile(r"bil|bob|bub|wob|pill|beebo", re.I)   # loose on purpose: small.en makes the final call


def transcribe(whisper, audio, prompt=None):
    """Speech to text, dropping segments Whisper isn't confident are speech, and known hallucinations."""
    t0 = time.perf_counter()
    segs, _ = whisper.transcribe(audio, language="en", beam_size=1, condition_on_previous_text=False,
                                 initial_prompt=prompt)
    kept = [s.text for s in segs if not (s.no_speech_prob > 0.6 and s.avg_logprob < -0.8)]
    text = " ".join(kept).strip()
    text = re.sub(r"\b(\w+)(?:[\s,.]+\1\b){2,}", r"\1", text, flags=re.I)   # "the the the the" -> "the"
    if any(h in text.lower() for h in HALLUCINATIONS):
        text = ""
    return text, time.perf_counter() - t0


# ---------------------------------------------------------------- memory
REMEMBER_RE = re.compile(r"\b(?:remember|don't forget|do not forget|make a note|note down|keep in mind)\b"
                         r"\W+(?:that\W+|this\W+)?(.{3,})", re.I)
RECALL_RE = re.compile(r"\b(?:do|did|can|could) you (?:still )?remember\b(?! that\b)|\bwhat do you remember\b|"
                       r"\bremember (?:when|what|who|where|how|my)\b|\byou remember\?", re.I)
FORGET_RE = re.compile(r"^\W*(?:please\W+)?forget\W+(?:about\W+|that\W+)?(.{3,})", re.I)


def remember(key, fact):
    fact = fact.strip().rstrip(".!?")
    r = requests.post(f"{OPENWEBUI}/api/v1/memories/add", timeout=30,
                      headers={"Authorization": f"Bearer {key}"}, json={"content": f"Bill told me: {fact}."})
    r.raise_for_status()
    log.info("Memory saved: %s", fact)


def forget(key, what):
    h = {"Authorization": f"Bearer {key}"}
    r = requests.post(f"{OPENWEBUI}/api/v1/memories/query", headers=h, timeout=30, json={"content": what, "k": 1})
    r.raise_for_status()
    j = r.json()
    ids, docs = j.get("ids", [[]])[0], j.get("documents", [[]])[0]
    if not ids:
        return None
    requests.delete(f"{OPENWEBUI}/api/v1/memories/{ids[0]}", headers=h, timeout=30).raise_for_status()
    log.info("Memory deleted: %s", docs[0])
    return docs[0]


OLLAMA = "http://127.0.0.1:11434"
EXTRACT_MODEL = "billybob-docs"   # already loaded in the GPU, so this costs ~0.3 s and no extra memory
EXTRACT_SYS = """You pick out lasting facts about Bill from one thing he just said to his assistant.
Save a fact ONLY when Bill calmly states something about himself: his family and friends (who they are), his work,
businesses, projects, plans, schedule, places, pets, possessions, or a clear like or dislike ("my favourite team is...").
Do NOT save: questions, requests, commands, greetings, jokes, banter, arguments, insults, swearing, sarcasm,
corrections of the assistant, opinions about the assistant, temporary moods, single words he repeated, or anything
the assistant said. Never save anyone's sexuality, health, religion or politics. When in doubt, save nothing.
Write each fact as a short sentence starting with "Bill", in plain words, as stated. Never guess or add details.
Reply with JSON only: {"facts": ["..."]} and use {"facts": []} when there is nothing to save."""

# second line of defence: things the extractor must never store, whatever it says
JUNK_FACT = re.compile(r"\b(gay|lesbian|straight|homosexual|bisexual|sexual|penis|vagina|religion|religious|"
                       r"democrat|republican|diagnos|illness|disease|the word|says he|said he|thinks|likes the word)\b", re.I)
HEATED = re.compile(r"\b(fuck\w*|shit\w*|dick\w*|dipshit|asshole|bitch\w*|bastard|stupid|idiot|shut up)\b", re.I)


def _similar(a, b):
    wa, wb = set(words(a)), set(words(b))
    return bool(wa) and len(wa & wb) / len(wa) >= 0.8


def auto_memory(key, said):
    """Background: pull lasting facts out of what Bill said and save any new ones."""
    if HEATED.search(said) or len(said.split()) < 4:
        return                                  # arguments and fragments aren't facts about Bill
    try:
        reply = brain_engine.once([{"role": "system", "content": EXTRACT_SYS}, {"role": "user", "content": said}],
                                  {"temperature": 0}, 200, json_mode=True, timeout=60)
        facts = brain_engine.parse_json(reply).get("facts", [])
        h = {"Authorization": f"Bearer {key}"}
        for fact in facts:
            fact = str(fact).strip()
            if len(fact) < 8 or JUNK_FACT.search(fact):
                continue
            q = requests.post(f"{OPENWEBUI}/api/v1/memories/query", headers=h, timeout=30,
                              json={"content": fact, "k": 1})
            docs = q.json().get("documents", [[]])[0] if q.ok else []
            if docs and _similar(fact, docs[0]):
                continue
            requests.post(f"{OPENWEBUI}/api/v1/memories/add", headers=h, timeout=30,
                          json={"content": fact}).raise_for_status()
            log.info("Memory saved (auto): %s", fact)
    except Exception as e:
        log.warning("Auto-memory skipped: %s", e)


# ---------------------------------------------------------------- brain
def clock():
    """Real local time and what the app can do, since the model knows neither."""
    now = time.localtime()
    return {"role": "system", "content": "Current local date and time: "
            + time.strftime("%A, %B %d, %Y, %I:%M %p", now).replace(" 0", " ") + " (Eastern). "
            "You are talking through Bill's hands-free app. When Bill asks it to open something "
            "(Chrome, Excel, VS Code, n8n, his Etsy shop, Gmail, AOL Mail, his folders) or change the volume, "
            "the app really does it, so if your history says you opened something, it is open on his screen. "
            "He can also say '<name> mode' (work, shop, inbox or his own) to open a set of apps at once. "
            "When he asks you to look at his screen, the app takes one screenshot and answers separately; "
            "otherwise you cannot see his screen or email. For questions about the world the app searches the "
            "internet for you and gives you the results below as Live info; answer from those and name the source "
            "in a few words. If no Live info is given and it's about current events, say you couldn't look it up. You only know his Etsy shop numbers when they are given "
            "to you below as Live Etsy data; otherwise say you can't see them."}


SHOP_RE = re.compile(r"\b(sales|sold anything|sell anything|orders?|revenue|made any money|how(?:'s| is| are| did) (?:the |my )?(?:shop|etsy|store)"
                     r"|etsy (?:numbers|stats))\b", re.I)


def shop_period(q):
    q = q.lower()
    if "yesterday" in q:
        return "yesterday"
    if "this week" in q or "the week" in q:
        return "week"
    if "this month" in q or "the month" in q:
        return "month"
    if "30 days" in q or "thirty days" in q or "last month" in q:
        return "30 days"
    return "today"


def shop_context(q):
    """Live Etsy numbers for BillyBob, if Bill asked about the shop and Etsy is connected."""
    if not SHOP_RE.search(q):
        return []
    if not etsy.connected():
        return [{"role": "system", "content": "Etsy is not connected yet, so you cannot see his sales. Say so."}]
    try:
        data = etsy.summary(shop_period(q))
        log.info("Etsy: %s", data)
        return [{"role": "system", "content": "Live Etsy data (exact, read-only; use these numbers, don't round "
                 "or invent others, and Etsy's API gives no visitor/traffic counts): " + data}]
    except Exception as e:
        log.error("Etsy lookup failed: %s", e)
        return [{"role": "system", "content": "The Etsy lookup failed just now. Tell Bill you couldn't reach the shop."}]


def sentences(stream_text):
    """Yield complete sentences as text streams in; drop a cut-off last fragment."""
    buf = ""
    for piece in stream_text:
        buf += piece
        while True:
            m = re.search(r"[.!?](\s|$)", buf)
            if not m or m.end() == len(buf) and not buf.endswith((" ", "\n")):
                break
            yield buf[:m.end()].strip()
            buf = buf[m.end():]
    if buf.strip() and re.search(r"[.!?]\W*$", buf.strip()):
        yield buf.strip()


# ---------------------------------------------------------------- the brain (direct to Ollama)
# Voice talks straight to Ollama: no Open WebUI tools, background tasks or blanket memory injection, which made him
# slow and off-topic. Same model already loaded on the GPU. n8n / Open WebUI chat are unchanged.
VOICE_MODEL = "billybob-docs"
# Qwen's published settings for non-thinking chat: temperature 0.7, top_p 0.8, top_k 20, presence_penalty 1.5
VOICE_OPTIONS = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5}
try:   # the brain swap scripts write the right settings for whichever model billybob-docs is built on
    VOICE_OPTIONS = json.loads((Path(__file__).resolve().parent / "brain.json").read_text(encoding="utf-8"))["voice_options"]
except Exception:
    pass
MEM_MIN_SCORE = 0.68      # Open WebUI memory match score (0-1, higher = closer); only related memories are used
PERSONALITY_FILE = Path(__file__).resolve().parent / "personality.txt"   # your own (not committed)
if not PERSONALITY_FILE.exists():
    PERSONALITY_FILE = PERSONALITY_FILE.with_name("personality.example.txt")


def personality():
    try:
        return PERSONALITY_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return "You are BillyBob, Bill's British butler AI. Answer what he asked in one short spoken sentence."


def related_memories(key, question):
    """Only memories that actually relate to this question, so one fact doesn't leak into every answer."""
    try:
        r = requests.post(f"{OPENWEBUI}/api/v1/memories/query", timeout=3,
                          headers={"Authorization": f"Bearer {key}"}, json={"content": question, "k": 3})
        r.raise_for_status()
        j = r.json()
        docs, scores = (j.get("documents") or [[]])[0], (j.get("distances") or [[]])[0]
        picked = [d for d, sc in zip(docs, scores) if sc is not None and sc >= MEM_MIN_SCORE]
        log.info("Memory match: %s", ", ".join(f"{sc:.2f}" for sc in scores) or "none")
        return picked
    except Exception as e:
        log.warning("Memory lookup skipped: %s", e)
        return []


_MEM = {}


def prefetch_memories(key, question):
    """Start the memory lookup right away, in parallel with web search, instead of after it."""
    box = {}
    t = threading.Thread(target=lambda: box.update(m=related_memories(key, question)), daemon=True)
    t.start()
    _MEM.clear()
    _MEM[question] = (t, box)


def build_messages(key, question, extra, history):
    """One clean system message (personality + time + related memories + any live data), then the conversation."""
    parts = [personality(), clock()["content"]]
    if question in _MEM:
        t, box = _MEM.pop(question)
        t.join(timeout=3)
        mems = box.get("m", [])
    else:
        mems = related_memories(key, question) if question else []
    if mems:
        parts.append("Things Bill has told you before (use only if relevant): " + " ".join(mems))
    parts += [m["content"] for m in extra]
    return [{"role": "system", "content": "\n\n".join(parts)}] + history


def chat_stream(key, messages, max_tokens=None):
    """Stream the reply from Ollama. Falls back to Open WebUI only if Ollama can't be reached."""
    t_req = time.perf_counter()
    try:
        # Magnitude or Ollama, per brain.json; Magnitude falls back to Ollama by itself
        for delta in brain_engine.stream(messages, VOICE_OPTIONS, max_tokens or MAX_REPLY_TOKENS):
            if t_req:
                log.info("Timing: brain's first word %.2fs (%s)", time.perf_counter() - t_req, brain_engine.engine())
                t_req = None
            yield delta
    except requests.RequestException as e:
        if t_req is None:
            raise                      # failed mid-reply: don't start a second answer
        log.warning("Brain failed (%s); using Open WebUI", e)
        yield from chat_stream_webui(key, messages, max_tokens)


def chat_stream_webui(key, messages, max_tokens=None):
    r = requests.post(f"{OPENWEBUI}/api/chat/completions", stream=True, timeout=120,
                      headers={"Authorization": f"Bearer {key}"},
                      json={"model": MODEL, "messages": messages, "stream": True,
                            "max_tokens": max_tokens or MAX_REPLY_TOKENS, "features": {"memory": True}})
    r.raise_for_status()
    for line in r.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            delta = json.loads(data)["choices"][0]["delta"].get("content")
        except (KeyError, IndexError, json.JSONDecodeError):
            continue
        if delta:
            yield delta


VOICE_GROW = 1.6      # each spoken piece can be up to 1.6x the words of the one before (voice makes ~2x real time)
VOICE_MAX = 22        # longest piece, in words
WEAK_END = {"the", "a", "an", "of", "to", "and", "or", "but", "with", "in", "on", "at", "for", "from", "by",
            "your", "my", "his", "her", "their", "our", "its", "is", "are", "was", "be", "that", "this"}


def voice_pieces(text, cap):
    """Split a sentence into pieces that grow in size, breaking at commas where possible, so the next piece is
    always ready before the current one finishes playing (no dead air mid-answer). Returns (pieces, new cap)."""
    ws, out, i = text.split(), [], 0
    while i < len(ws):
        n = max(3, int(cap))
        j = min(len(ws), i + n)
        if j < len(ws):
            back = [k for k in range(j, i + max(3, n // 2) - 1, -1) if ws[k - 1][-1] in ",;:"]
            ahead = [k for k in range(j + 1, min(len(ws), j + n // 2) + 1) if ws[k - 1][-1] in ",;:"]
            if back:                                            # break right after punctuation...
                j = back[0]
            elif ahead:                                         # ...even a few words past the limit
                j = ahead[0]
            else:                                               # no punctuation: don't end on "the", "of"...
                while j - 1 > i + 3 and ws[j - 1].lower() in WEAK_END:
                    j -= 1
            if len(ws) - j < 3:                                 # never leave a tiny tail on its own
                j = len(ws)
        out.append(" ".join(ws[i:j]))
        cap = min(VOICE_MAX, max(cap, (j - i) * VOICE_GROW))
        i = j
    return out, cap


def speak_reply(key, messages, mic, vad, budget=None):
    """Stream the reply sentence by sentence; stop the instant Bill talks over him.
    Returns (what he actually said, frames of Bill's interruption or None)."""
    audio_q, parts, stop = queue.Queue(maxsize=3), [], threading.Event()

    def producer():
        try:
            said, last, t0, n, cap = 0, "", time.perf_counter(), 0, 3.0
            for s in sentences(chat_stream(key, messages, 120 if (budget or 0) > WORD_BUDGET else None)):
                # stop once over budget, but let a question get its answer (a joke's punchline)
                limit = budget or WORD_BUDGET
                over = said >= limit and not (last.endswith("?") and said < limit + QUESTION_GRACE)
                if stop.is_set() or over:
                    break
                last = s
                if n == 0 and len(s.split()) > 8 and "," in s:
                    # speak a short opening phrase first, so his voice starts sooner
                    head, tail = s.split(",", 1)
                    if len(head.split()) >= 3 and tail.strip():
                        log.info("Timing: first phrase ready %.2fs", time.perf_counter() - t0)
                        audio_q.put((head + ",",) + tts(head + ","))
                        cap = len(head.split()) * VOICE_GROW
                        s = tail.strip()
                        n += 1
                if n == 0:
                    log.info("Timing: first sentence ready %.2fs (%d words, prompt ~%d chars)", time.perf_counter() - t0,
                             len(s.split()), sum(len(m["content"]) for m in messages))
                    t_t = time.perf_counter()
                    a = tts(s)
                    log.info("Timing: voice for first sentence %.2fs", time.perf_counter() - t_t)
                    audio_q.put((s,) + a)
                    cap = len(s.split()) * VOICE_GROW
                else:
                    pieces, cap = voice_pieces(s, cap)
                    for piece in pieces:
                        if stop.is_set():
                            break
                        audio_q.put((piece,) + tts(piece))
                n += 1
                said += len(s.split())
        except Exception as e:
            log.error("Reply failed: %s", e)
        finally:
            audio_q.put(None)

    threading.Thread(target=producer, daemon=True).start()
    first, barge = True, None
    step = FRAME / RATE
    while (item := audio_q.get()) is not None:
        text, audio, sr = item
        if KILLED.is_set():
            stop.set()
            break
        if first:
            log.info("First audio")
            hud.state("speak")
            first = False
        parts.append(text)
        hud.caption("BillyBob", " ".join(parts))
        mic.flush()
        AUDIO.play(audio, sr)
        speech, gap = [], 0
        while AUDIO.playing():
            if KILLED.is_set():
                AUDIO.stop()
                stop.set()
                break
            f = mic.frame()                       # echo-cancelled: his own voice is already removed
            if vad.predict(f) >= BARGE_PROB:
                speech.append(f)
                gap = 0
            elif speech:
                gap += 1
                speech.append(f)
                if gap > 3:
                    speech, gap = [], 0
            if sum(1 for _ in speech) * step >= BARGE_MIN_S and gap == 0:
                AUDIO.stop()
                stop.set()
                barge = speech
                log.info("Interrupted by Bill")
                break
        if barge or KILLED.is_set():
            break
    if barge or KILLED.is_set():
        stop.set()
        while audio_q.get() is not None:   # let the producer finish quietly
            pass
    else:
        AUDIO.wait()
        if first:
            beep(220, 0.3, 0.2)  # low tone: something went wrong, see handsfree.log
    return " ".join(parts), barge


# ---------------------------------------------------------------- main loop
def echo_of(heard, spoken):
    """True if what we 'heard' during an interruption is mostly his own words leaking back in."""
    h, s = set(words(heard)), set(words(spoken))
    return bool(h) and len(h & s) / len(h) >= 0.5


# what Whisper tends to invent from leftover noise after a false interruption
NOISE_WORDS = {"thank you", "thanks", "thank you very much", "bye", "bye bye", "you", "yes", "yeah", "okay", "so", "a"}


def raise_priority():
    """Voice work gets the CPU first, so a busy computer (or the HUD) can't break echo cancellation."""
    try:
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x80)   # HIGH
        log.info("Process priority: high")
    except Exception as e:
        log.warning("Couldn't raise priority: %s", e)


HEARTBEAT = Path(__file__).resolve().parent.parent / "heartbeat.txt"


def heartbeat():
    """Proof of life for the watchdog. If this whole program freezes, these writes stop and it gets restarted."""
    while True:
        try:
            HEARTBEAT.write_text(str(time.time()))
        except Exception:
            pass
        time.sleep(2)


def start_watchdog():
    import subprocess
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").exists() else exe
    try:
        subprocess.Popen([str(pyw), str(Path(__file__).resolve().parent / "watchdog.py")],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0))
    except Exception as e:
        log.warning("Watchdog not started: %s", e)


_hb_started = False


def main():
    global AUDIO, _hb_started
    raise_priority()
    if not _hb_started:
        threading.Thread(target=heartbeat, daemon=True, name="heartbeat").start()
        start_watchdog()             # separate program; only one copy ever runs
        _hb_started = True
    key = get_key()
    if not key:
        print("No API key saved. Run:  python billybob_handsfree.py --setup")
        sys.exit(1)

    from faster_whisper import WhisperModel
    from openwakeword.vad import VAD
    from audio_io import DuplexAudio

    log.info("Loading voice detector and speech recognition...")
    vad = VAD()
    whisper = WhisperModel("small.en", device="cpu", compute_type="int8", cpu_threads=6)
    whisper.transcribe(np.zeros(RATE, dtype=np.float32))  # warm-up
    # Fast wake check: a tiny model hears only the start of each clip ("BillyBob" must start the sentence),
    # so TV chatter costs a fraction of a second instead of seconds. small.en still does the real listening.
    global WAKE_WHISPER
    try:
        WAKE_WHISPER = WhisperModel("tiny.en", device="cpu", compute_type="int8", cpu_threads=2)
        WAKE_WHISPER.transcribe(np.zeros(RATE, dtype=np.float32))
        log.info("Fast wake check ready (tiny.en, first %.1fs of each clip)", WAKE_HEAD_S)
    except Exception as e:
        WAKE_WHISPER = None
        log.warning("Fast wake check unavailable (%s); using small.en for everything", e)
    AUDIO = DuplexAudio()
    log.info("Echo cancellation on (stream delay %s ms)", int(round(sum(AUDIO.stream.latency) * 1000)))
    log.info("Audio devices: %s", AUDIO.devices)
    global _kill_started
    if not _kill_started:
        killswitch.start(on_kill)
        _kill_started = True
    log.info("HUD: %s", "starting" if hud.launch() else "could not start (BillyBob works without it)")

    def make_checking():
        global CHECKING
        try:
            CHECKING = tts("Checking, sir.")
        except Exception as e:
            log.warning("Couldn't pre-record 'Checking': %s", e)
    threading.Thread(target=make_checking, daemon=True).start()

    def warm_eyes():
        try:
            log.info("Eyes warmed up (%.1fs)", vision.warm_up())
        except Exception as e:
            log.warning("Eyes warm-up skipped: %s", e)
    threading.Thread(target=warm_eyes, daemon=True).start()
    try:
        loop(AUDIO, vad, whisper, key)
    finally:
        AUDIO.close()


def loop(mic, vad, whisper, key):
    history, last_turn = [], 0.0
    log.info('Hands-free ready. Say "BillyBob".')
    hud.state("idle")

    while True:
        # Listen to any speech; wake only if it starts with "BillyBob"
        audio = record(mic, vad, start_timeout=None, end_silence=0.7, max_s=10)
        # Short clips (how people talk to him) always get the full check; only long ones (TV, chatter) are
        # pre-screened by the fast model, which is told to expect "BillyBob" so it doesn't drop the name.
        if WAKE_WHISPER is not None and len(audio) > RATE * WAKE_SHORT_S:
            head, hsecs = transcribe(WAKE_WHISPER, audio[:int(RATE * WAKE_HEAD_S)], prompt="BillyBob")
            if not WAKE_HINT.search(head):
                if head:
                    log.info("Not a wake (fast %.2fs): %s", hsecs, " ".join(head.split()[:8]))
                continue
        text, secs = transcribe(whisper, audio)
        woke, question = find_wake(text)
        if not woke:
            if text:                                     # first few words only: enough to spot a missed "BillyBob"
                log.info("Not a wake (%.2fs): %s", secs, " ".join(text.split()[:8]))
            continue
        log.info("Wake (%.2fs): %s", secs, text)
        KILLED.clear()
        hud.state("listen")
        hud.caption("You", text)
        if not question and re.match(r"\W*good\W+morning|\W*morning\b", text, re.I):
            question = "good morning"            # "Good morning, BillyBob" -> straight to the briefing
        beep()
        mic.flush()

        follow_up = False
        while True:
            if KILLED.is_set():
                break
            if not question:
                hud.state("listen")
                audio = record(mic, vad)
                if audio is None:
                    if follow_up:
                        beep(520, 0.1, 0.15)  # soft "going quiet" tone
                    break
                question, secs = transcribe(whisper, audio)
                log.info("Heard (%.2fs): %s", secs, question)
                question = find_wake(question)[1] or question  # drop a repeated "BillyBob,"
                if question:
                    hud.caption("You", question)
            if len(question) < 2:
                break

            # HUD window: show / hide / bigger / smaller
            cmd = hud_command(question)
            if cmd:
                if cmd != "hide" and not hud.running():
                    hud.launch()
                hud.window(cmd)
                log.info("HUD: %s", cmd)
                say({"hide": "Out of sight, sir.", "big": "Full glory, sir.", "small": "Tucked in the corner, sir.",
                     "show": "Here I am, sir."}[cmd])
                mic.flush()
                question, follow_up = "", True
                continue

            # Forget something
            m = FORGET_RE.match(question)
            if m:
                what = m.group(1).strip(" .!?").lower()
                if len(what.split()) < 2 or what in ("that", "it", "this", "everything", "all of it"):
                    say("Be specific, sir. Forget what, exactly?")
                else:
                    gone = forget(key, what)
                    say("Done, sir. Wiped it." if gone else "I couldn't find anything like that in my notes, sir.")
                mic.flush()
                question, follow_up = "", True
                continue

            # Desktop actions (fixed allowlist)
            try:
                action = desktop.handle(question)
            except Exception as e:
                log.error("Desktop action failed: %s", e)
                action = "That didn't work, sir. Check the log."
            if action:
                log.info("Desktop: %s -> %s", question, action)
                say(action)
                history.append({"role": "user", "content": question})
                history.append({"role": "assistant", "content": action})
                last_turn = time.time()
                mic.flush()
                question, follow_up = "", True
                continue

            # Big brain: Claude, only when Bill asks for it ("big brain", "think hard", "ask Claude").
            # Sends just this request (+ recent lines, matching memories, Etsy data if it's about the shop).
            if bigbrain.wants(question):
                ask = bigbrain.strip_trigger(question)
                if len(ask.split()) < 4:                       # "big brain that" -> his previous request
                    prev = [m["content"] for m in history if m["role"] == "user"]
                    ask = (prev[-1] + " " + ask).strip() if prev else ask
                hud.state("think")
                say("Handing that to the big brain, sir. Give me a minute.")
                ctx = []
                mems = related_memories(key, ask)
                if mems:
                    ctx.append("Things Bill has told BillyBob before: " + " ".join(mems))
                if re.search(r"\b(etsy|shop|store|listings?|products?|sales)\b", ask, re.I) and etsy.connected():
                    try:
                        ctx.append(etsy.summary("30 days"))
                        ctx.append(etsy.listings_report())
                    except Exception as e:
                        log.error("Etsy data for big brain failed: %s", e)
                        ctx.append("Etsy data could not be fetched just now.")
                path = None
                try:
                    answer, path, cost, bsecs = bigbrain.ask(ask, "\n\n".join(ctx), history)
                    log.info("Big brain answered (%.1fs, $%.3f): %s -> %s", bsecs, cost, answer, path)
                except bigbrain.NotReady as e:
                    answer = str(e)
                except Exception as e:
                    log.error("Big brain failed: %s", e)
                    answer = "The big brain didn't answer, sir. The details are in the log."
                if path:
                    bigbrain.show(path)
                if not KILLED.is_set():
                    say(answer)
                history.append({"role": "user", "content": ask})
                history.append({"role": "assistant", "content": answer + (" [full report saved and opened on screen]" if path else "")})
                last_turn = time.time()
                mic.flush()
                question, follow_up = "", True
                continue

            # Eyes: one screenshot, only because Bill asked. Never saved or logged.
            if vision.wants_vision(question):
                hud.state("look")
                try:
                    answer, vsecs = vision.ask(question)
                    log.info("Vision (%.1fs): %s -> %s", vsecs, question, answer)
                except Exception as e:
                    log.error("Vision failed: %s", e)
                    answer = "My eyes aren't working just now, sir. The details are in the log."
                if not KILLED.is_set():
                    say(answer)
                history.append({"role": "user", "content": question + " [Bill asked you to look at his screen]"})
                history.append({"role": "assistant", "content": answer})
                last_turn = time.time()
                mic.flush()
                question, follow_up = "", True
                continue

            # Remember something (then let him reply normally)
            m = REMEMBER_RE.search(question)
            if m and not RECALL_RE.search(question):
                remember(key, m.group(1))
            else:
                threading.Thread(target=auto_memory, args=(key, question), daemon=True).start()

            if time.time() - last_turn > HISTORY_RESET_S:
                history = []
            history.append({"role": "user", "content": question})
            prefetch_memories(key, question)
            hud.state("think")
            t1 = time.perf_counter()
            extra = shop_context(question)
            # Internet lookup for real questions about the world (like ChatGPT/Claude with search on)
            if not extra and not briefing.TRIGGER.search(question) and search.wants(question):
                hud.state("search")
                found = {}
                t_s = threading.Thread(target=lambda: found.update(r=search.lookup(question)), daemon=True)
                t_s.start()
                if CHECKING:                       # pre-recorded at startup; plays while the search runs
                    hud.caption("BillyBob", "Checking, sir.")
                    AUDIO.play(*CHECKING)
                t_s.join(timeout=15)
                facts, src, ssecs = found.get("r", ("", "", 15.0))
                log.info("Search (%.1fs, %s): %s", ssecs, src or "nothing", facts[:300].replace("\n", " | "))
                if facts:
                    extra = [{"role": "system", "content": f"Live info, looked up online just now (source: {src}). "
                              "Answer Bill's question from this, mention the source in a few words, and if it "
                              f"doesn't actually answer him, say you couldn't find it:\n{facts}"}]
                hud.state("think")
            budget = INFO_WORD_BUDGET if INFO_RE.search(question) or JOKE_RE.search(question) or extra else None
            # (a joke needs room for setup + punchline, so jokes get the same 30 words as real questions)
            if briefing.TRIGGER.search(question):
                facts = briefing.facts()
                log.info("Briefing: %s", facts)
                extra = [{"role": "system", "content": "Bill wants his morning briefing. Give it in two or three short "
                          "spoken sentences in your usual voice, using ONLY these facts and their exact numbers "
                          "(say temperatures as degrees; if something couldn't be reached, say so briefly): " + facts}]
                budget = 50
            reply, barge = speak_reply(key, build_messages(key, question, extra, history[-HISTORY_TURNS * 2:]),
                                       mic, vad, budget)
            log.info("Replied (%.2fs total)%s: %s", time.perf_counter() - t1, " [cut off]" if barge else "", reply)
            if reply:
                history.append({"role": "assistant", "content": reply + (" [Bill interrupted me here.]" if barge else "")})
            last_turn = time.time()
            follow_up = True     # listen for a follow-up without saying BillyBob again
            if KILLED.is_set():
                break

            if barge:
                # Bill talked over him: finish recording what Bill is saying and answer that
                audio = record(mic, vad, already=barge)
                question, secs = transcribe(whisper, audio)
                question = find_wake(question)[1] or question
                log.info("Heard after interruption (%.2fs): %s", secs, question)
                clean = " ".join(words(question))
                if echo_of(question, reply):
                    log.info("That was my own echo, ignoring it")
                    question = ""
                elif clean in NOISE_WORDS:
                    log.info("Just noise, ignoring it")
                    question = ""
                elif not words(question) or set(words(question)) <= QUIET_WORDS:
                    question = ""    # just "stop" / "hang on": stay quiet and listen
                continue

            mic.flush()
            question = ""
        hud.state("idle")


if __name__ == "__main__":
    if "--setup" in sys.argv:
        setup()
    else:
        while True:
            try:
                main()
            except KeyboardInterrupt:
                break
            except Exception as e:
                log.exception("Crashed, restarting in 5 s: %s", e)
                time.sleep(5)
