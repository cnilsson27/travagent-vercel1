from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from datetime import datetime, timezone

DATA_FILE = Path(__file__).resolve().parent.parent / "public" / "data.json"


def load_data() -> dict:
    if DATA_FILE.exists():
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "sources": [],
        "rounds": []
    }


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        data = load_data()
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "s-maxage=300, stale-while-revalidate=600")
        self.end_headers()
        self.wfile.write(body)
