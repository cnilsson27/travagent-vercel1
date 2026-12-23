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

SOURCE_URLS = {
    "atg": "https://www.atg.se/spel",
    "sverigetravet": "https://www.sverigetravet.se/",
    "farsanstrav": "https://www.farsanstrav.se/",
    "nastagangare": "https://www.nastagangare.se/",
    "travronden": "https://www.travronden.se/",
    "svensktravsport": "https://www.travsport.se/",
    "trav365": "https://www.aftonbladet.se/sportbladet/trav365",
    "expressen_trav": "https://www.expressen.se/sport/trav/",
}

HORSE_DATA_KEYWORDS = (
    "v75", "v64", "v86", "gs75", "startlista", "kusk", "tränare",
    "auto", "volt", "odds", "streck", "spik", "skräll", "stryk",
    "avdelning", "distans", "lopp", "trav", "häst",
)


def load_base_data() -> dict[str, Any]:
    if DATA_FILE.exists():
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    return {"updated_at": datetime.now(timezone.utc).isoformat(), "sources": [], "rounds": []}


def fetch_source_snippets() -> dict[str, dict[str, Any]]:
    headers = {"User-Agent": "Mozilla/5.0 (compatible; TravAgent/1.0)"}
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
        picked = [
            h for h in leg.get("horses", [])
            if h.get("pick") and not h.get("scratch")
        ]
        if not picked:
            return False, f"Avdelning {leg.get('leg')} saknar aktiva val", 0, 0.0
        rows *= len(picked)
    cost = round(rows * row_price, 2)
    if abs(cost - TARGET_BUDGET_SEK) > 0.01:
        return False, f"{rows} rader x {row_price:.2f} kr = {cost:.2f} kr (kräver 192,00 kr)", rows, cost
    return True, f"OK ({rows} rader = {cost:.2f} kr)", rows, cost


def balance_round_to_192(round_data: dict[str, Any]) -> dict[str, Any]:
    row_price = float(round_data.get("row_price", 0.6))
    target_rows = int(round(TARGET_BUDGET_SEK / row_price))
    legs = round_data.get("legs", [])
    if not legs:
        return round_data

    for leg in legs:
        horses = leg.get("horses", [])
        active = [h for h in horses if h.get("pick") and not h.get("scratch")]
        if not active and horses:
            horses[0]["scratch"] = False
            horses[0]["pick"] = True

    def current_rows() -> int:
        total = 1
        for leg in legs:
            active = [h for h in leg.get("horses", []) if h.get("pick") and not h.get("scratch")]
            total *= max(1, len(active))
        return total

    for leg in reversed(legs):
        while current_rows() > target_rows:
            active = [h for h in leg.get("horses", []) if h.get("pick") and not h.get("scratch")]
            if len(active) <= 1:
                break
            active[-1]["pick"] = False

    for leg in legs:
        while current_rows() < target_rows:
            horses = leg.get("horses", [])
            unpicked = [h for h in horses if not h.get("pick") and not h.get("scratch")]
            if not unpicked:
                break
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
        "Granska befintlig JSON och källutdrag som innehåller verifierad hästdata. "
        "Behåll exakt JSON-schema (rounds, legs, horses med nr, name, driver, pick, rank, scratch). "
        "Se till att varje omgång har rimlig A/B/C-ranking och target_budget=192.0. "
        "Svara ENDAST med giltig JSON utan markdown-block.\n\n"
        f"BEFINTLIG_DATA={json.dumps(base_data, ensure_ascii=False)}\n\n"
        f"VERIFIERADE_KALLOR={json.dumps(valid_sources, ensure_ascii=False)[:8000]}"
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
            "message": f"chore(agent): uppdatera travdata {data.get('updated_at')}",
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
    snapshots = fetch_source_snippets()
    candidate, agent_mode = run_ai_agent(base_data, snapshots)

    checks = []
    for r in candidate.get("rounds", []):
        r = balance_round_to_192(r)
        ok, msg, rows, cost = hook_validate_budget(r)
        checks.append({"round": r.get("id"), "ok": ok, "rows": rows, "cost": cost, "message": msg})
        if not ok:
            return {
                "status": "blocked_by_hook",
                "agent_mode": agent_mode,
                "source_health": {
                    k: {
                        "status": v.get("status"),
                        "ok": v.get("ok"),
                        "has_horse_data": v.get("has_horse_data"),
                        "horse_hits": v.get("horse_hits"),
                    }
                    for k, v in snapshots.items()
                },
                "checks": checks,
            }

    candidate["updated_at"] = datetime.now(timezone.utc).isoformat()
    candidate["agent_mode"] = agent_mode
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
        "persistence": persistence,
        "data": candidate,
        "checks": checks,
    }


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
                "persistence": result.get("persistence"),
                "checks": result.get("checks"),
                "updated_at": result.get("data", {}).get("updated_at"),
            })
            return

        data = load_base_data()
        self._send_json(200, data, cache="s-maxage=60, stale-while-revalidate=120")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path != "/api/run-agent":
            self._send_json(404, {"error": "Not found"})
            return
        result = execute_pipeline()
        code = 200 if result.get("status") == "ok" else 422
        self._send_json(code, result)