from __future__ import annotations

import base64
import json
import os
import re
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

TARGET_BUDGET_SEK = 192.00
DATA_FILE = Path(__file__).resolve().parent.parent / "public" / "data.json"

ATG_GAME_ENDPOINTS = {
    "V75": "https://www.atg.se/services/racing/v1/games/V75",
    "V64": "https://www.atg.se/services/racing/v1/games/V64",
}

SOURCE_URLS = {
    "atg": "https://www.atg.se/spel",
    "sverigetravet": "https://www.sverigetravet.se/",
    "svensktravsport": "https://www.travsport.se/",
    "travronden": "https://www.travronden.se/",
    "farsanstrav": "https://www.farsanstrav.se/",
    "nastagangare": "https://www.nastagangare.se/",
    "trav365": "https://www.aftonbladet.se/sportbladet/trav365",
    "expressen_trav": "https://www.expressen.se/sport/trav/",
}

HORSE_DATA_KEYWORDS = (
    "v75", "v64", "v86", "gs75", "startlista", "kusk", "tränare",
    "auto", "volt", "odds", "streck", "spik", "skräll", "stryk",
    "avdelning", "distans", "lopp", "trav", "häst",
)

FORBIDDEN_PLACEHOLDERS = ("ej fastställd", "tbd", "placeholder", "todo")


def load_base_data() -> dict[str, Any]:
    if DATA_FILE.exists():
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    return {"updated_at": datetime.now(timezone.utc).isoformat(), "sources": [], "rounds": []}


def fetch_atg_structured_rounds() -> list[dict[str, Any]]:
    """Hämtar strukturerade V75/V64-startlistor från ATGs publika racing-API."""
    headers = {"User-Agent": "Mozilla/5.0 (compatible; TravAgent/2.0)", "Accept": "application/json"}
    rounds: list[dict[str, Any]] = []

    for game, url in ATG_GAME_ENDPOINTS.items():
        row_price = 0.6 if game == "V75" else 1.0
        target_legs = 7 if game == "V75" else 6
        try:
            resp = requests.get(url, headers=headers, timeout=10)
            if not resp.ok:
                continue
            payload = resp.json()
            upcoming = payload.get("upcoming") or {}
            game_id = upcoming.get("id") or payload.get("id")
            if not game_id:
                continue

            game_resp = requests.get(
                f"https://www.atg.se/services/racing/v1/games/{game_id}",
                headers=headers,
                timeout=10,
            )
            if not game_resp.ok:
                continue
            gdata = game_resp.json()
            races = gdata.get("races") or []
            if len(races) < target_legs:
                continue

            track_name = (
                (gdata.get("tracks") or [{}])[0].get("name")
                or (races[0].get("track") or {}).get("name")
                or "ATG"
            )
            start_time = str(gdata.get("startTime") or races[0].get("startTime") or "")
            game_date = start_time[:10] if len(start_time) >= 10 else datetime.now(timezone.utc).strftime("%Y-%m-%d")

            legs: list[dict[str, Any]] = []
            for idx, race in enumerate(races[:target_legs], start=1):
                starts = race.get("starts") or []
                horses: list[dict[str, Any]] = []
                for s in starts:
                    scratched = bool(s.get("scratched"))
                    horse_obj = s.get("horse") or {}
                    driver_obj = s.get("driver") or {}
                    name = horse_obj.get("name") or f"Häst {s.get('number')}"
                    driver = driver_obj.get("name") or "Okänd kusk"
                    pool = ((s.get("pools") or {}).get(game) or {})
                    dist = pool.get("betDistribution")
                    rank = "A" if isinstance(dist, (int, float)) and dist >= 2500 else ("B" if isinstance(dist, (int, float)) and dist >= 800 else "C")
                    horses.append({
                        "nr": s.get("number"),
                        "name": name,
                        "driver": driver,
                        "pick": not scratched,
                        "rank": rank,
                        "scratch": scratched,
                    })
                if not horses:
                    continue
                legs.append({
                    "leg": idx,
                    "title": f"{game}-{idx} · {race.get('name') or race.get('distance', '')}".strip(" ·"),
                    "horses": horses,
                })

            if len(legs) == target_legs:
                round_obj = {
                    "id": f"{game.lower()}-{game_id}",
                    "game": game,
                    "track": track_name,
                    "date": game_date,
                    "start_time": start_time[11:16] if len(start_time) >= 16 else "",
                    "row_price": row_price,
                    "target_budget": TARGET_BUDGET_SEK,
                    "recommended_rows": int(round(TARGET_BUDGET_SEK / row_price)),
                    "note": f"Hämtad från ATG API ({game_id}). Strykningar markerade automatiskt.",
                    "legs": legs,
                }
                rounds.append(balance_round_to_192(round_obj))
        except Exception:
            continue

    return rounds


def fetch_source_snippets() -> dict[str, dict[str, Any]]:
    headers = {"User-Agent": "Mozilla/5.0 (compatible; TravAgent/2.0)"}
    snapshots: dict[str, dict[str, Any]] = {}
    for name, url in SOURCE_URLS.items():
        try:
            resp = requests.get(url, headers=headers, timeout=8)
            soup = BeautifulSoup(resp.text, "html.parser")
            for tag in soup(["script", "style", "noscript"]):
                tag.decompose()
            text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
            lower = text.lower()
            matched = [kw for kw in HORSE_DATA_KEYWORDS if kw in lower]
            has_horse_data = resp.ok and len(matched) >= 2
            snapshots[name] = {
                "url": url,
                "status": resp.status_code,
                "ok": resp.ok,
                "has_horse_data": has_horse_data,
                "horse_hits": len(matched),
                "matched_terms": matched[:8],
                "snippet": text[:2000] if has_horse_data else "",
            }
        except Exception as exc:
            snapshots[name] = {
                "url": url,
                "status": None,
                "ok": False,
                "has_horse_data": False,
                "horse_hits": 0,
                "matched_terms": [],
                "error": str(exc),
            }
    return snapshots


def hook_validate_budget(round_data: dict[str, Any]) -> tuple[bool, str, int, float]:
    row_price = float(round_data.get("row_price", 0))
    rows = 1
    for leg in round_data.get("legs", []):
        picked = [h for h in leg.get("horses", []) if h.get("pick") and not h.get("scratch")]
        if not picked:
            return False, f"Avdelning {leg.get('leg')} saknar aktiva val", 0, 0.0
        rows *= len(picked)
    cost = round(rows * row_price, 2)
    if abs(cost - TARGET_BUDGET_SEK) > 0.01:
        return False, f"{rows} rader x {row_price:.2f} kr = {cost:.2f} kr (kräver 192,00 kr)", rows, cost
    return True, f"OK ({rows} rader = {cost:.2f} kr)", rows, cost


def hook_validate_no_placeholders(data: dict[str, Any]) -> tuple[bool, str]:
    rounds = data.get("rounds") or []
    if not rounds:
        return False, "Inga omgångar i data"
    for r in rounds:
        for leg in r.get("legs", []):
            for h in leg.get("horses", []):
                blob = f"{h.get('name', '')} {h.get('driver', '')}".lower()
                if any(bad in blob for bad in FORBIDDEN_PLACEHOLDERS):
                    return False, f"Platshållare hittad i {r.get('id')}: {h.get('name')}"
    return True, "OK"


def balance_round_to_192(round_data: dict[str, Any]) -> dict[str, Any]:
    row_price = float(round_data.get("row_price", 0.6))
    target_rows = int(round(TARGET_BUDGET_SEK / row_price))
    legs = round_data.get("legs", [])
    if not legs:
        return round_data

    for leg in legs:
        horses = leg.get("horses", [])
        active = [h for h in horses if h.get("pick") and not h.get("scratch")]
        if not active:
            non_scratched = [h for h in horses if not h.get("scratch")]
            chosen = non_scratched[0] if non_scratched else (horses[0] if horses else None)
            if chosen:
                chosen["scratch"] = False
                chosen["pick"] = True

    def current_rows() -> int:
        total = 1
        for leg in legs:
            active = [h for h in leg.get("horses", []) if h.get("pick") and not h.get("scratch")]
            total *= max(1, len(active))
        return total

    # Prioritera att behålla A-hästar vid nedtrimning
    for leg in reversed(legs):
        while current_rows() > target_rows:
            active = [h for h in leg.get("horses", []) if h.get("pick") and not h.get("scratch")]
            if len(active) <= 1:
                break
            c_or_b = [h for h in active if h.get("rank") != "A"]
            victim = c_or_b[-1] if c_or_b else active[-1]
            victim["pick"] = False

    # Utöka med A/B-hästar först
    for leg in legs:
        while current_rows() < target_rows:
            horses = leg.get("horses", [])
            unpicked = [h for h in horses if not h.get("pick") and not h.get("scratch")]
            if not unpicked:
                break
            unpicked.sort(key=lambda h: {"A": 0, "B": 1, "C": 2}.get(h.get("rank", "C"), 3))
            unpicked[0]["pick"] = True

    round_data["recommended_rows"] = current_rows()
    return round_data


def _clean_json_text(text: str) -> str:
    return re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())


def run_ai_agent(base_data: dict[str, Any], snapshots: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], str]:
    valid_sources = {
        k: v.get("snippet", "")
        for k, v in snapshots.items()
        if v.get("has_horse_data") and v.get("snippet")
    }
    prompt = (
        "Du är en svensk travagent för V75 och V64. "
        "Granska befintlig JSON och verifierade källutdrag. "
        "Uppdatera A/B/C-ranking och pick/scratch-flaggor baserat på källorna. "
        "Hitta INTE på hästnamn eller kuskar som inte finns i indatan. "
        "Behåll exakt JSON-schema (rounds, legs, horses med nr, name, driver, pick, rank, scratch). "
        "Svara ENDAST med giltig JSON.\n\n"
        f"DATA={json.dumps(base_data, ensure_ascii=False)}\n\n"
        f"KALLOR={json.dumps(valid_sources, ensure_ascii=False)[:8000]}"
    )

    gemini_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    if gemini_key:
        model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            resp = requests.post(
                url,
                params={"key": gemini_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json"},
                },
                timeout=25,
            )
            resp.raise_for_status()
            payload = resp.json()
            text = payload["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(_clean_json_text(text))
            if isinstance(parsed, dict) and isinstance(parsed.get("rounds"), list) and parsed["rounds"]:
                return parsed, f"gemini_api:{model}"
        except Exception as exc:
            return base_data, f"gemini_api_error:{exc}"

    anthropic_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if anthropic_key:
        model = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-5").strip()
        try:
            resp = requests.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": anthropic_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": model,
                    "max_tokens": 3500,
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=25,
            )
            resp.raise_for_status()
            payload = resp.json()
            text = "".join(
                block.get("text", "")
                for block in payload.get("content", [])
                if block.get("type") == "text"
            )
            parsed = json.loads(_clean_json_text(text))
            if isinstance(parsed, dict) and isinstance(parsed.get("rounds"), list) and parsed["rounds"]:
                return parsed, f"claude_api:{model}"
        except Exception as exc:
            return base_data, f"claude_api_error:{exc}"

    return base_data, "deterministic_fallback_no_api_key"


def persist_to_github_if_configured(data: dict[str, Any]) -> dict[str, Any]:
    token = os.getenv("GITHUB_TOKEN", "").strip()
    repo = os.getenv("GITHUB_REPO", "").strip()
    branch = os.getenv("GITHUB_BRANCH", "main").strip()
    path = "public/data.json"

    if not token or not repo:
        return {"persisted": False, "reason": "GITHUB_TOKEN eller GITHUB_REPO saknas"}

    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    try:
        get_resp = requests.get(url, headers=headers, params={"ref": branch}, timeout=10)
        sha = get_resp.json().get("sha") if get_resp.ok else None
        content_b64 = base64.b64encode(
            json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        ).decode("ascii")
        body: dict[str, Any] = {
            "message": f"chore(agent): skarp uppdatering {data.get('updated_at')}",
            "content": content_b64,
            "branch": branch,
        }
        if sha:
            body["sha"] = sha
        put_resp = requests.put(url, headers=headers, json=body, timeout=15)
        if put_resp.ok:
            return {"persisted": True, "target": f"{repo}:{branch}/{path}"}
        return {"persisted": False, "reason": f"GitHub HTTP {put_resp.status_code}: {put_resp.text[:200]}"}
    except Exception as exc:
        return {"persisted": False, "reason": str(exc)}


def execute_pipeline() -> dict[str, Any]:
    base_data = load_base_data()
    atg_rounds = fetch_atg_structured_rounds()
    snapshots = fetch_source_snippets()

    working_data = dict(base_data)
    if atg_rounds:
        working_data["rounds"] = atg_rounds
        working_data["data_status"] = "atg_live_api"
    else:
        working_data["data_status"] = base_data.get("data_status", "seed_awaiting_live_sync")

    candidate, agent_mode = run_ai_agent(working_data, snapshots)

    ok_ph, ph_msg = hook_validate_no_placeholders(candidate)
    if not ok_ph:
        return {
            "status": "blocked_by_placeholder_hook",
            "reason": ph_msg,
            "agent_mode": agent_mode,
        }

    checks = []
    for r in candidate.get("rounds", []):
        r = balance_round_to_192(r)
        ok, msg, rows, cost = hook_validate_budget(r)
        checks.append({"round": r.get("id"), "ok": ok, "rows": rows, "cost": cost, "message": msg})
        if not ok:
            return {
                "status": "blocked_by_budget_hook",
                "agent_mode": agent_mode,
                "checks": checks,
            }

    candidate["updated_at"] = datetime.now(timezone.utc).isoformat()
    candidate["agent_mode"] = agent_mode
    candidate["atg_rounds_fetched"] = len(atg_rounds)
    candidate["source_health"] = {
        k: {
            "status": v.get("status"),
            "ok": v.get("ok"),
            "has_horse_data": v.get("has_horse_data"),
            "horse_hits": v.get("horse_hits"),
            "matched_terms": v.get("matched_terms"),
            "error": v.get("error"),
        }
        for k, v in snapshots.items()
    }

    persistence = persist_to_github_if_configured(candidate)
    candidate["storage_mode"] = "github_api_persisted" if persistence.get("persisted") else "ephemeral_memory"
    return {
        "status": "ok",
        "agent_mode": agent_mode,
        "atg_rounds_fetched": len(atg_rounds),
        "persistence": persistence,
        "data": candidate,
        "checks": checks,
    }


def _authorized_agent_request(headers: Any) -> bool:
    secret = os.getenv("AGENT_SECRET", "").strip()
    if not secret:
        return True
    provided = headers.get("X-Agent-Secret", "") or headers.get("Authorization", "").removeprefix("Bearer ").strip()
    return provided == secret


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
            result = execute_pipeline()
            code = 200 if result.get("status") == "ok" else 422
            self._send_json(code, {
                "status": result.get("status"),
                "agent_mode": result.get("agent_mode"),
                "atg_rounds_fetched": result.get("atg_rounds_fetched"),
                "persistence": result.get("persistence"),
                "checks": result.get("checks"),
                "updated_at": result.get("data", {}).get("updated_at"),
            })
            return

        data = load_base_data()
        self._send_json(200, data, cache="s-maxage=30, stale-while-revalidate=60")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if not _authorized_agent_request(self.headers):
            self._send_json(401, {"error": "Unauthorized"})
            return

        if path == "/api/run-agent":
            result = execute_pipeline()
            code = 200 if result.get("status") == "ok" else 422
            self._send_json(code, result)
            return

        if path == "/api/save-coupon":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                self._send_json(400, {"error": "Invalid JSON"})
                return

            rounds = payload.get("rounds") or []
            checks = []
            for r in rounds:
                ok, msg, rows, cost = hook_validate_budget(r)
                checks.append({"round": r.get("id"), "ok": ok, "rows": rows, "cost": cost, "message": msg})
                if not ok:
                    self._send_json(422, {"status": "blocked_by_budget_hook", "checks": checks})
                    return

            payload["updated_at"] = datetime.now(timezone.utc).isoformat()
            payload["data_status"] = "manual_coupon_saved"
            persistence = persist_to_github_if_configured(payload)
            payload["storage_mode"] = "github_api_persisted" if persistence.get("persisted") else "ephemeral_memory"
            self._send_json(200, {"status": "ok", "persistence": persistence, "checks": checks, "data": payload})
            return

        self._send_json(404, {"error": "Not found"})
