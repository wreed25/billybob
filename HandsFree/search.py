"""BillyBob's internet lookups: free, no accounts, no API keys, read-only.

- Sports (NFL): ESPN's public site API for exact game times, opponents, TV and scores.
- Everything else current: ddgs web search (aggregates Bing, Brave, DuckDuckGo, Google, ...).
Only Bill's question goes out; nothing personal is ever sent. Results become facts for the brain to answer from.
"""
import re
import time
from datetime import datetime, timedelta, timezone

import requests

from settings import S

ESPN = "https://site.api.espn.com/apis/site/v2/sports/football/nfl"

# words that mean "this needs fresh information"
CURRENT_RE = re.compile(
    r"\b(today|tonight|tomorrow|yesterday|this (?:week|weekend|morning|afternoon|evening|year|season)|next (?:week|game)|"
    r"latest|current(?:ly)?|right now|news|score|scores|who won|who's winning|did .{1,30} win|game|games|playing|play|"
    r"kick ?off|schedule|price of|how much (?:is|are|does)|stock|bitcoin|weather in|forecast for|"
    r"search|look up|google|find out|what happened|release date|open (?:now|today)|hours)\b", re.I)

NFL_TEAMS = {
    "ari": ["cardinals", "arizona"], "atl": ["falcons", "atlanta"], "bal": ["ravens", "baltimore"],
    "buf": ["bills", "buffalo"], "car": ["panthers", "carolina"], "chi": ["bears", "chicago"],
    "cin": ["bengals", "cincinnati"], "cle": ["browns", "cleveland"], "dal": ["cowboys", "dallas"],
    "den": ["broncos", "denver"], "det": ["lions", "detroit"], "gb": ["packers", "green bay", "pack"],
    "hou": ["texans", "houston"], "ind": ["colts", "indianapolis"], "jax": ["jaguars", "jacksonville", "jags"],
    "kc": ["chiefs", "kansas city"], "lv": ["raiders", "las vegas"], "lac": ["chargers"], "lar": ["rams"],
    "mia": ["dolphins", "miami"], "min": ["vikings", "minnesota"], "ne": ["patriots", "new england", "pats"],
    "no": ["saints", "new orleans"], "nyg": ["giants"], "nyj": ["jets"], "phi": ["eagles", "philadelphia"],
    "pit": ["steelers", "pittsburgh"], "sf": ["49ers", "niners", "san francisco"], "sea": ["seahawks", "seattle"],
    "tb": ["buccaneers", "bucs", "tampa bay"], "ten": ["titans", "tennessee"], "wsh": ["commanders", "washington"],
}
SPORTS_RE = re.compile(r"\b(play|plays|playing|game|games|kick ?off|score|won|win|lose|lost|schedule|next|"
                       r"record|standing|vs|versus|against)\b", re.I)


# any real question about the world (like ChatGPT/Claude with search on)
QUESTION_RE = re.compile(
    r"^\W*(?:(?:so|ok|okay|hey|and|but|well|um|uh)\W+)*(?:what|what's|whats|who|who's|whos|when|when's|where|where's|"
    r"which|why|how|is|are|was|were|does|do|did|can|could|will|should|has|have|tell me|give me|explain|"
    r"find|look up|search|check)\b", re.I)
# things that are about Bill, BillyBob or just banter: no web needed
SKIP_RE = re.compile(
    r"\b(joke|jokes|funny|roast|how are you|how're you|you doing|your name|who are you|are you (?:there|awake|ok)|"
    r"remember|my favou?rite|do you know me|about me|i am|i'm|my (?:name|wife|daughter|son|friend)|"
    r"what time is it|what's the time|what day is it|what's the date|today's date|thank|good morning|goodnight|"
    r"volume|mute|lock (?:the|my)|mode\b|hud|screen|looking at)\b|^\W*(?:please\W+)?(?:open|close|launch|pull up)\b", re.I)


def wants(question):
    """Search when it's a real question about the world, or anything needing fresh info."""
    q = question.strip()
    if WEATHER_RE.search(q) and not re.search(r"\bhud\b", q, re.I):
        return True
    if len(q.split()) < 3 or SKIP_RE.search(q):
        return bool(CURRENT_RE.search(q)) and not SKIP_RE.search(q)
    return bool(QUESTION_RE.search(q) or CURRENT_RE.search(q))


def nfl_team(question):
    q = question.lower()
    for abbr, names in NFL_TEAMS.items():
        if any(re.search(r"\b" + re.escape(n) + r"\b", q) for n in names):
            return abbr
    return None


def _local(iso):
    """ESPN times are UTC; say them in Bill's local time (the laptop's clock)."""
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    return dt.strftime("%A %B %d at %I:%M %p").replace(" 0", " ")


def _describe(ev):
    comp = (ev.get("competitions") or [{}])[0]
    teams = comp.get("competitors") or []

    def score(t):
        sc = t.get("score")
        return sc.get("displayValue", "?") if isinstance(sc, dict) else (sc if sc is not None else "?")
    names = ev.get("name") or " vs ".join(t.get("team", {}).get("displayName", "?") for t in teams)
    status = comp.get("status", {}).get("type", {})
    venue = (comp.get("venue") or {}).get("fullName")
    tv = ", ".join(b["media"]["shortName"] for b in comp.get("broadcasts") or [] if b.get("media", {}).get("shortName"))
    line = ", ".join(f"{t.get('team', {}).get('displayName', '?')} {score(t)}" for t in teams)
    if status.get("completed"):
        return f"{names}, {_local(ev['date'])}. Final score: {line}."
    if status.get("state") == "in":
        return f"{names} is on right now: {line}, {status.get('detail', '')}."
    out = f"{names}, {_local(ev['date'])}"
    if venue:
        out += f", at {venue}"
    if tv:
        out += f", on {tv}"
    return out + "."


def nfl_facts(abbr):
    r = requests.get(f"{ESPN}/teams/{abbr}/schedule", timeout=8)
    r.raise_for_status()
    events = r.json().get("events") or []
    now = datetime.now(timezone.utc)
    past, upcoming = [], []
    for ev in events:
        try:
            when = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
        except Exception:
            continue
        done = (ev.get("competitions") or [{}])[0].get("status", {}).get("type", {}).get("completed")
        if done or when < now - timedelta(hours=5):
            past.append((when, ev))
        else:
            upcoming.append((when, ev))         # includes a game that's on right now
    facts = []
    if upcoming:
        facts.append("Next game: " + _describe(min(upcoming, key=lambda x: x[0])[1]))
    if past:
        facts.append("Last game: " + _describe(max(past, key=lambda x: x[0])[1]))
    return " ".join(facts) or "ESPN has no games listed right now."


def web_facts(question, n=5):
    from ddgs import DDGS
    q = re.sub(r"^\W*(?:hey\W+)?bill(?:y|ie)?\W*bob\W*", "", question, flags=re.I).strip(" ?.!") or question
    results = DDGS().text(q, max_results=n) or []
    lines, sources = [], []
    for r in results[:n]:
        body = re.sub(r"\s+", " ", r.get("body", ""))[:300]
        lines.append(f"- {r.get('title', '')}: {body}")
        host = re.sub(r"^https?://(www\.)?", "", r.get("href", "")).split("/")[0]
        if host and host not in sources:
            sources.append(host)
    return "\n".join(lines), sources


WEATHER_RE = re.compile(r"\b(weather|temperature|forecast|rain|raining|snow|snowing|how (?:hot|cold|warm)|"
                        r"degrees|humid|windy|sunny|cloudy|umbrella|jacket)\b", re.I)
PLACE_RE = re.compile(r"\b(?:in|for|at|near)\s+([a-z][\w.'-]*(?:[\s,]+[a-z][\w.'-]*){0,3})", re.I)
NOT_PLACE = re.compile(r"[\s,]*\b(today|tonight|tomorrow|this|right|now|later|the|weekend|week|morning|afternoon|"
                       r"evening|going|like|outside|currently)\b.*$", re.I)
WMO = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy", 51: "light drizzle",
       53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain",
       67: "freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "rain showers",
       81: "rain showers", 82: "heavy showers", 85: "snow showers", 86: "heavy snow showers", 95: "thunderstorms",
       96: "thunderstorms with hail", 99: "thunderstorms with hail"}


def weather_facts(question):
    """Live forecast from Open-Meteo (free, no key) for any city; home (settings.json) if no place is named."""
    m = PLACE_RE.search(question)
    place = NOT_PLACE.sub("", m.group(1)).strip(" ,.?") if m else ""
    if place and place.lower() not in (S["home"]["short"].lower(), "home", "town"):
        g = requests.get("https://geocoding-api.open-meteo.com/v1/search", timeout=8,
                         params={"name": place.split(",")[0], "count": 1, "language": "en"}).json()
        if not g.get("results"):
            return None
        loc = g["results"][0]
        lat, lon = loc["latitude"], loc["longitude"]
        name = ", ".join(x for x in (loc.get("name"), loc.get("admin1"), loc.get("country_code")) if x)
    else:
        lat, lon, name = S["home"]["lat"], S["home"]["lon"], S["home"]["name"]
    j = requests.get("https://api.open-meteo.com/v1/forecast", timeout=8, params={
        "latitude": lat, "longitude": lon, "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
        "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "timezone": "auto", "forecast_days": 2}).json()
    c, d = j["current"], j["daily"]
    return (f"{name} right now: {round(c['temperature_2m'])}°F (feels like {round(c['apparent_temperature'])}°F), "
            f"{WMO.get(c['weather_code'], 'unsettled')}, wind {round(c['wind_speed_10m'])} mph. "
            f"Today: high {round(d['temperature_2m_max'][0])}°F, low {round(d['temperature_2m_min'][0])}°F, "
            f"{d['precipitation_probability_max'][0]}% chance of precipitation. "
            f"Tomorrow: {WMO.get(d['weather_code'][1], 'unsettled')}, high {round(d['temperature_2m_max'][1])}°F, "
            f"low {round(d['temperature_2m_min'][1])}°F, {d['precipitation_probability_max'][1]}% chance of precipitation.")


def lookup(question):
    """Returns (facts_for_the_brain, short_source_label, seconds). Never raises."""
    t0 = time.perf_counter()
    if WEATHER_RE.search(question):
        try:
            w = weather_facts(question)
            if w:
                return w, "Open-Meteo", time.perf_counter() - t0
        except Exception:
            pass
    team = nfl_team(question)
    if team and SPORTS_RE.search(question):
        try:
            return nfl_facts(team), "ESPN", time.perf_counter() - t0
        except Exception:
            pass                                   # ESPN changed or is down: fall back to web search
    try:
        facts, sources = web_facts(question)
        if facts:
            return facts, ", ".join(sources[:3]) or "the web", time.perf_counter() - t0
    except Exception as e:
        return f"(Web search failed: {type(e).__name__})", "", time.perf_counter() - t0
    return "", "", time.perf_counter() - t0


if __name__ == "__main__":
    import sys
    q = " ".join(sys.argv[1:]) or "What time do the Packers play tomorrow?"
    facts, src, secs = lookup(q)
    print(f"[{src}] ({secs:.1f}s)\n{facts}")
