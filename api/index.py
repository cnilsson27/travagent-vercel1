from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

TARGET_BUDGET_SEK = 192.00
DATA_FILE = Path(__file__).resolve().parent.parent / "public" / "data.json"


def load_data() -> dict[str, Any]:
    if DATA_FILE.exists():
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    return {"updated_at": datetime.now(timezone.utc).isoformat(), "sources": [], "rounds": []}


def hook_validate_budget(round_data: dict[str, Any]) -> tuple[bool, str]:
    row_price = float(round_data.get("row_price", 0))
    rows = 1
    for leg in round_data.get("legs", []):
        picked = sum(1 for h in leg.get("horses", []) if h.get("pick"))
        rows *= picked
    cost = round(rows * row_price, 2)
    if abs(cost - TARGET_BUDGET_SEK) > 0.01:
        return False, f"{round_data.get('game')} {round_data.get('track')}: {rows} rader x {row_price} kr = {cost:.2f} kr"
    return True, f"OK ({rows} rader = {cost:.2f} kr)"


class handler(BaseHTTPRequestHandler):
    def _send_json(self, status: int, payload: dict[str, Any], cache: str | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if cache:
            self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path

        if path == "/api/cron":
            cron_secret = os.getenv("CRON_SECRET")
            if cron_secret and self.headers.get("Authorization", "") != f"Bearer {cron_secret}":
                self._send_json(401, {"error": "Unauthorized"})
                return

            data = load_data()
            data["updated_at"] = datetime.now(timezone.utc).isoformat()
            checks = []
            for r in data.get("rounds", []):
                ok, msg = hook_validate_budget(r)
                checks.append({"round": r.get("id"), "ok": ok, "message": msg})
                if not ok:
                    self._send_json(422, {"status": "blocked_by_hook", "checks": checks})
                    return

            self._send_json(200, {
                "status": "ok",
                "updated_at": data["updated_at"],
                "rounds_count": len(data.get("rounds", [])),
                "checks": checks,
            })
            return

        data = load_data()
        self._send_json(200, data, cache="s-maxage=300, stale-while-revalidate=600")
