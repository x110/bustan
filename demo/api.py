"""Tiny helper: call the Bustan API with the password from app/.env (never printed)."""
import base64, json, os, urllib.request
from pathlib import Path
ENV = Path(__file__).resolve().parent.parent / "app" / ".env"
_pw = next((l.split("=", 1)[1].strip().strip('"').strip("'") for l in ENV.read_text().splitlines() if l.startswith("BUSTAN_PASSWORD=")), "")
BASE = os.environ.get("BUSTAN_URL", "http://localhost:5001")
HEADERS = {"Authorization": "Basic " + base64.b64encode(f"bustan:{_pw}".encode()).decode()} if _pw else {}
def get(path, timeout=600):
    with urllib.request.urlopen(urllib.request.Request(BASE + path, headers=HEADERS), timeout=timeout) as r:
        return json.load(r)
