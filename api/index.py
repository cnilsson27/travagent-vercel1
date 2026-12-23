from __future__ import annotations

import base64
import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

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


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip = True

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip = False

    def handle_data(self, data: str) -> None:
        if not self._skip and data.strip():
            self.parts.append(data.strip())


def _html_to_text(raw_html: str) -> str:
    parser = _TextExtractor()
    parser.feed(raw_html)
    text = html.unescape(" ".join(parser.parts))
    return re.sub(r"\s+", " ", text).strip()


def _http_request(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: int = 10,
) -> tuple[int, str, bool]:
    req_headers = {"User-Agent": "Mozilla/5.0 (compatible; TravAgent/2.0)"}
    if headers:
        req_headers.update(headers)
    data_bytes = None
    if json_body is not None:
        data_bytes = json.dumps(json_body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data_bytes, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read().decode("utf-8", errors="replace")
            return status, body, 200 <= status < 300
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
        return exc.code, body, False


FALLBACK_SEED: dict[str, Any] = {
    "data_status": "seed_awaiting_live_sync",
    "storage_mode": "embedded_seed",
    "sources": list(SOURCE_URLS.values()),
    "rounds": [
        {
            "id": "v75-seed",
            "game": "V75",
            "track": "Väntar på ATG-synk",
            "date": "2026-12-23",
            "start_time": "20:00",
            "row_price": 0.6,
            "target_budget": 192.0,
            "recommended_rows": 320,
            "note": "Inbyggd startmall (0,60 kr/rad, 320 rader = 192,00 kr).",
            "legs": [
                {"leg": 1, "title": "Avdelning 1", "horses": [{"nr": 1, "name": "Häst 1", "driver": "Kusk", "pick": True, "rank": "A", "scratch": False}, {"nr": 2, "name": "Häst 2", "driver": "Kusk", "pick": True, "rank": "B", "scratch": False}, {"nr": 3, "name": "Häst 3", "driver": "Kusk", "pick": True, "rank": "B", "scratch": False}, {"nr": 4, "name": "Häst 4", "driver": "Kusk", "pick": True, "rank": "C", "scratch": False}]},
                {"leg": 2, "title": "Avdelning 2", "horses": [{"nr": 1, "name": "Häst 1", "driver": "Kusk", "pick": True, "rank": "A", "scratch": False}]},
                {"leg": 3, "title": "Avdelning 3", "horses": [{"nr": 1, "name": "Häst 1", "driver": "Kusk", "pick": True, "rank": "A", "scratch": False}, {"nr": 2, "name": "Häst 2", "driver": "Kusk", "pick": True, "rank": "B", "scratch": False}]},
                {"leg": 4, "title": "Avdelning 4", "horses": [{"nr": 1, "name": "Häst 1", "driver": "Kusk", "pick": True, "rank": "A", "scratch": False}, {"nr": 2, "name": "Häst 2", "driver": "Kusk", "pick": True, "rank": "B", "scratch": False}, {"nr": 3, "name": "Häst 3", "driver": "Kusk", "pick": True, "rank": "B", "scratch": False}, {"nr": 4, "name": "Häst 4", "driver": "Kusk", "pick": True, "rank": "C", "scratch": False}]},
                {"leg": 5, "title": "Avdelning 5", "horses": [{"nr": 1, "name": "Häst 1", "driver": "Kusk", "pick": True, "rank": "A", "scratch": False}]},
                {"leg": 6, "title": "Avdelning 6", "horses": [{"nr": 1, "name": "Häst 1", "driver": "Kusk", "pick": True, "rank": "A", "scratch": False}, {"nr": 2, "name": "Häst 2", "driver": "Kusk", "pick": True, "rank": "B", "scratch": False}, {"nr": 3, "name": "Häst 3", "driver": "Kusk", "pick": True, "rank": "B", "scratch": False}, {"nr": 4, "name": "Häst 4", "driver": "Kusk", "pick": True, "rank": "C", "scratch": False}, {"nr": 5, "name": "Häst 5", "driver": "Kusk", "pick": True, "rank": "C", "scratch": False}]},
                {"leg": 7, "title": "Avdelning 7", "horses": [{"nr": 1, "name": "Häst 1", "driver": "Kusk", "pick": True, "rank": "A", "scratch": False}, {"nr": 2, "name": "Häst 2", "driver": "Kusk", "pick": True, "rank": "B", "scratch": False}]}
            ]
        }
    ]
}


def load_base_data() -> dict[str, Any]:
    if DATA_FILE.exists():
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("rounds"):
            return data
    seed = json.loads(json.dumps(FALLBACK_SEED))
    seed["updated_at"] = datetime.now(timezone.utc).isoformat()
    return seed


LAST_ATG_DEBUG: list[dict[str, Any]] = []


def fetch_atg_structured_rounds() -> list[dict[str, Any]]:
    global LAST_ATG_DEBUG
    LAST_ATG_DEBUG = []
    headers = {"Accept": "application/json", "Referer": "https://www.atg.se/"}
    rounds: list[dict[str, Any]] = []

    for game in ("V75", "V64", "V86", "GS75"):
        row_price = 0.6 if game == "V75" else (0.25 if game == "V86" else 1.0)
        target_legs = 7 if game in ("V75", "GS75") else (8 if game == "V86" else 6)
        candidate_urls = (
            f"https://www.atg.se/services/racinginfo/v1/api/products/{game}",
            f"https://www.atg.se/services/racing/v1/games/{game}",
        )
        for url in candidate_urls:
            try:
                status, body, ok = _http_request(url, headers=headers, timeout=10)
                if not ok:
                    LAST_ATG_DEBUG.append({"game": game, "url": url, "status": status, "error": body[:160]})
                    continue
                payload = json.loads(body)
                upcoming = payload.get("upcoming")
                game_id = None
                if isinstance(upcoming, list) and upcoming:
                    game_id = upcoming[0].get("id")
                elif isinstance(upcoming, dict):
                    game_id = upcoming.get("id")
                game_id = game_id or payload.get("id")
                if not game_id:
                    LAST_ATG_DEBUG.append({"game": game, "url": url, "status": status, "keys": list(payload.keys())[:8], "error": "no_game_id"})
                    continue

                game_url = (
                    f"https://www.atg.se/services/racinginfo/v1/api/games/{game_id}"
                    if "racinginfo" in url
                    else f"https://www.atg.se/services/racing/v1/games/{game_id}"
                )
                gstatus, gbody, gok = _http_request(game_url, headers=headers, timeout=10)
                if not gok:
                    LAST_ATG_DEBUG.append({"game": game, "url": game_url, "status": gstatus, "error": gbody[:160]})
                    continue
                gdata = json.loads(gbody)
                races = gdata.get("races") or []
                if len(races) < target_legs:
                    LAST_ATG_DEBUG.append({"game": game, "game_id": game_id, "races": len(races), "error": "too_few_races"})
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
                    horses: list[dict[str, Any]] = []
                    for s in (race.get("starts") or []):
                        scratched = bool(s.get("scratched"))
                        name = (s.get("horse") or {}).get("name") or f"Häst {s.get('number')}"
                        driver = (s.get("driver") or {}).get("name") or "Okänd kusk"
                        dist = (((s.get("pools") or {}).get(game) or {}).get("betDistribution"))
                        rank = "A" if isinstance(dist, (int, float)) and dist >= 2500 else ("B" if isinstance(dist, (int, float)) and dist >= 800 else "C")
                        horses.append({
                            "nr": s.get("number"),
                            "name": name,
                            "driver": driver,
                            "pick": not scratched,
                            "rank": rank,
                            "scratch": scratched,
                        })
                    if horses:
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
                    LAST_ATG_DEBUG.append({"game": game, "game_id": game_id, "ok": True, "legs": len(legs)})
                    break
            except Exception as exc:
                LAST_ATG_DEBUG.append({"game": game, "url": url, "error": str(exc)})
                continue

    return rounds

def fetch_source_snippets() -> dict[str, dict[str, Any]]:
    snapshots: dict[str, dict[str, Any]] = {}
    for name, url in SOURCE_URLS.items():
        try:
            status, body, ok = _http_request(url, timeout=8)
            text = _html_to_text(body)
            lower = text.lower()
            matched = [kw for kw in HORSE_DATA_KEYWORDS if kw in lower]
            has_horse_data = ok and len(matched) >= 2
            snapshots[name] = {
                "url": url,
                "status": status,
                "ok": ok,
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

    # Välj en mål-faktorisering av target_rows (t.ex. 320 = 4*1*2*4*1*5*2)
    rank_order = {"A": 0, "B": 1, "C": 2}
    caps = []
    for leg in legs:
        available = [h for h in leg.get("horses", []) if not h.get("scratch")]
        caps.append(len(available))

    # Gredigt + rekursivt försök att hitta exakt produkt == target_rows
    def find_counts(idx: int, remaining: int) -> list[int] | None:
        if idx == len(legs):
            return [] if remaining == 1 else None
        max_k = min(caps[idx], remaining)
        for k in range(max_k, 0, -1):
            if remaining % k == 0:
                rest = find_counts(idx + 1, remaining // k)
                if rest is not None:
                    return [k] + rest
        return None

    counts = find_counts(0, target_rows)
    if counts is not None:
        for leg, k in zip(legs, counts):
            horses = leg.get("horses", [])
            for h in horses:
                h["pick"] = False
            available = [h for h in horses if not h.get("scratch")]
            available.sort(key=lambda h: rank_order.get(h.get("rank", "C"), 3))
            for h in available[:k]:
                h["pick"] = True

    total = 1
    for leg in legs:
        total *= max(1, sum(1 for h in leg.get("horses", []) if h.get("pick") and not h.get("scratch")))
    round_data["recommended_rows"] = total
    return round_data

def _clean_json_text(text: str) -> str:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.MULTILINE).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start:end + 1]
    # Ta bort // kommentarer och trailing commas som ibland slinker med
    cleaned = re.sub(r"(?m)^\s*//.*$", "", cleaned)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    return cleaned.strip()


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
        model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            f"?key={urllib.parse.quote(gemini_key)}"
        )
        try:
            status, body, ok = _http_request(
                url,
                method="POST",
                json_body={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json"},
                },
                timeout=25,
            )
            if not ok:
                return base_data, f"gemini_api_http_{status}:{body[:180]}"
            payload = json.loads(body)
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
            status, body, ok = _http_request(
                "https://api.anthropic.com/v1/messages",
                method="POST",
                headers={
                    "x-api-key": anthropic_key,
                    "anthropic-version": "2023-06-01",
                },
                json_body={
                    "model": model,
                    "max_tokens": 3500,
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=25,
            )
            if not ok:
                return base_data, f"claude_api_http_{status}:{body[:180]}"
            payload = json.loads(body)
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
        _, get_body, get_ok = _http_request(f"{url}?ref={urllib.parse.quote(branch)}", headers=headers, timeout=10)
        sha = json.loads(get_body).get("sha") if get_ok else None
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
        put_status, put_body, put_ok = _http_request(url, method="PUT", headers=headers, json_body=body, timeout=15)
        if put_ok:
            return {"persisted": True, "target": f"{repo}:{branch}/{path}"}
        return {"persisted": False, "reason": f"GitHub HTTP {put_status}: {put_body[:200]}"}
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
            "agent_mode": agent_mode, "debug": {"data_file_exists": DATA_FILE.exists(), "has_gemini_key": bool((os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()), "has_github_token": bool(os.getenv("GITHUB_TOKEN", "").strip()), "has_github_repo": bool(os.getenv("GITHUB_REPO", "").strip())},
        }

    checks = []
    for r in candidate.get("rounds", []):
        r = balance_round_to_192(r)
        ok, msg, rows, cost = hook_validate_budget(r)
        checks.append({"round": r.get("id"), "ok": ok, "rows": rows, "cost": cost, "message": msg})
        if not ok:
            return {
                "status": "blocked_by_budget_hook",
                "agent_mode": agent_mode, "debug": {"data_file_exists": DATA_FILE.exists(), "has_gemini_key": bool((os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()), "has_github_token": bool(os.getenv("GITHUB_TOKEN", "").strip()), "has_github_repo": bool(os.getenv("GITHUB_REPO", "").strip())},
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
        "agent_mode": agent_mode, "debug": {"data_file_exists": DATA_FILE.exists(), "has_gemini_key": bool((os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()), "has_github_token": bool(os.getenv("GITHUB_TOKEN", "").strip()), "has_github_repo": bool(os.getenv("GITHUB_REPO", "").strip())},
        "atg_rounds_fetched": len(atg_rounds), "atg_debug": LAST_ATG_DEBUG,
        "persistence": persistence,
        "data": candidate,
        "checks": checks,
    }


def _authorized_agent_request(headers: Any) -> bool:
    secret = os.getenv("AGENT_SECRET", "").strip()
    if not secret:
        return True
    auth = headers.get("Authorization", "")
    bearer = auth[7:].strip() if auth.startswith("Bearer ") else ""
    provided = headers.get("X-Agent-Secret", "") or bearer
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
        path = urllib.parse.urlparse(self.path).path

        if path in ("/api/cron", "/cron"):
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
        path = urllib.parse.urlparse(self.path).path
        if not _authorized_agent_request(self.headers):
            self._send_json(401, {"error": "Unauthorized"})
            return

        if path in ("/api/run-agent", "/api/index", "/run-agent"):
            result = execute_pipeline()
            code = 200 if result.get("status") == "ok" else 422
            self._send_json(code, result)
            return

        if path in ("/api/save-coupon", "/save-coupon"):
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
