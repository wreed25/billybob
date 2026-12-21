"""Add a traffic policy to BillyBob's ngrok tunnel: only the API paths n8n needs get through,
everything else (login page, web app, websockets) is blocked at ngrok; plus a per-IP rate limit.
The authtoken is carried over untouched and never printed.

Usage: python ngrok_lockdown.py <ngrok.yml path>
"""
import sys

import yaml

ALLOWED = ["/api/chat/completions", "/api/models", "/health"]
POLICY = {
    "on_http_request": [
        {
            "name": "Only BillyBob's API is public",
            "expressions": ["!(req.url.path in " + str(ALLOWED).replace("'", "'") + ")"],
            "actions": [{"type": "deny", "config": {"status_code": 403}}],
        },
        {
            "name": "Rate limit per IP",
            "actions": [{"type": "rate-limit", "config": {
                "name": "30 per minute", "algorithm": "sliding_window",
                "capacity": 30, "rate": "60s", "bucket_key": ["conn.client_ip"]}}],
        },
    ]
}

path = sys.argv[1]
cfg = yaml.safe_load(open(path, encoding="utf-8-sig")) or {}

token = cfg.get("authtoken") or (cfg.get("agent") or {}).get("authtoken")
if not token:
    sys.exit("No authtoken found in the config. Nothing changed.")

# find the tunnel/endpoint that points at Open WebUI (port 8080)
url, upstream, name = None, None, "billybob"
for n, t in (cfg.get("tunnels") or {}).items():
    addr = str(t.get("addr", ""))
    if addr.endswith("8080"):
        name, upstream = n, addr
        dom = t.get("domain") or t.get("hostname") or t.get("url")
        if dom:
            url = dom if dom.startswith("http") else "https://" + dom
for e in (cfg.get("endpoints") or []):
    up = str((e.get("upstream") or {}).get("url", ""))
    if up.endswith("8080"):
        name, upstream, url = e.get("name", name), up, e.get("url")
if not (url and upstream):
    sys.exit("Couldn't find the port-8080 tunnel and its domain in the config. Nothing changed.")

agent = dict(cfg.get("agent") or {})
agent["authtoken"] = token
new = {
    "version": "3",
    "agent": agent,
    "endpoints": [{"name": name, "url": url, "upstream": {"url": upstream}, "traffic_policy": POLICY}],
}
with open(path, "w", encoding="utf-8") as f:
    yaml.safe_dump(new, f, sort_keys=False)
print(f"Locked down tunnel '{name}': {url} -> {upstream}")
print("Public paths allowed:", ", ".join(ALLOWED))
