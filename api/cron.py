from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

TARGET_BUDGET_SEK = 192.00
DATA_FILE = Path(__file__).resolve().parent.parent / "public" / "data.json"


def hook_validate_budget(round_data: dict[str, Any]) -> tuple[bool, str]:
    """Deterministisk hook: säkerställer exakt radkostnad = 192,00 kr."""
    row_price = float(round_data.get("row_price", 0))
    rows = 1
    for leg in round_data.get("legs", []):
        picked = sum(1 for h in leg.get("horses", []) if h.get("pick"))
        rows *= picked
    cost = round(rows * row_price, 2)
    if abs(cost - TARGET_BUDGET_SEK) > 0.01:
        return False, f"{round_data.get('game')} {round_data.get('track')}: {rows} rader × {row_price} kr = {cost:.2f} kr"
    return True, f"OK ({rows} rader = {cost:.2f} kr)"


def fetch_latest_rounds() -> dict[str, Any]:
    """
    Läser aktuell basdata. Byt ut mot skarpa hämtningar från ATG/SverigeTravet/Farsans Trav
    eller LLM-agent (med ANTHROPIC_API_KEY) och skriv ev. till Vercel Blob / KV / Upstash.
    """
    if DATA_FILE.exists():
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    else:
        data = {"sources": [], "rounds": []}
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    return data


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        cron_secret = os.getenv("CRON_SECRET")
        if cron_secret:
            auth = self.headers.get("Authorization", "")
            if auth != f"Bearer {cron_secret}":
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Unauthorized"}).encode("utf-8"))
                return

        data = fetch_latest_rounds()
        checks = []
        for r in data.get("rounds", []):
            ok, msg = hook_validate_budget(r)
            checks.append({"round": r.get("id"), "ok": ok, "message": msg})
            if not ok:
                self.send_response(422)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "blocked_by_hook", "checks": checks}, ensure_ascii=False).encode("utf-8"))
                return

        resp = {
            "status": "ok",
            "updated_at": data["updated_at"],
            "rounds_count": len(data.get("rounds", [])),
            "checks": checks
        }
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(json.dumps(resp, ensure_ascii=False).encode("utf-8"))
