"""Personal settings (home location, tunnel address, Etsy app key...) live in settings.json, which is never
committed. settings.example.json shows the shape; copy it to settings.json and fill it in."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
_f = HERE / "settings.json"
S = json.loads((_f if _f.exists() else HERE / "settings.example.json").read_text(encoding="utf-8-sig"))
