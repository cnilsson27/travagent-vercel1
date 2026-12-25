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
    "avdelning", "distans", "lopp", "trav", "häst", "skor", "barfota",
)

FORBIDDEN_PLACEHOLDERS = ("ej fastställd", "tbd", "placeholder", "todo")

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
                {"leg": 1, "title": "Avdelning 1", "horses": [{"nr": 1, "name": "Häst 1", "driver": "Kusk", "pick": True, "rank": "A", "scratch": False}]},
            ],
        }
    ],
}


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
    req_headers = {"User-Agent": "Mozilla/5.0 (compatible; TravAgent/2.1)"}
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


def _extract_shoe_summary(horse_obj: dict[str, Any], start_obj: dict[str, Any]) -> str:
    shoe_info = (
        start_obj.get("shoes")
        or horse_obj.get("shoes")
        or start_obj.get("shoeInfo")
        or horse_obj.get("shoeInfo")
        or {}
    )
    if isinstance(shoe_info, dict):
        if shoe_info.get("reported") is False:
            return ""
        front = shoe_info.get("front") or {}
        back = shoe_info.get("back") or {}

        def _side(d: Any) -> str:
            if not isinstance(d, dict):
                return "?"
            has_shoe = d.get("hasShoe")
            if has_shoe is None:
                has_shoe = d.get("shoe")
            if has_shoe is False or d.get("barefoot") is True:
                tag = "BF"
            elif has_shoe is True:
                tag = "S"
            else:
                tag = "?"
            return tag + ("*" if d.get("changed") else "")

        return f"F:{_side(front)}/B:{_side(back)}"
    return str(shoe_info).strip()

def _extract_form_summary(horse_obj: dict[str, Any]) -> str:
    record = horse_obj.get("record") or {}
    if isinstance(record, dict):
        code = str(record.get("code") or "").strip()
        time_str = _format_record_time(record.get("time"))
        if code or time_str:
            return f"{code} {time_str}".strip()
    results = horse_obj.get("results")
    if isinstance(results, list) and results:
        return ",".join(str(r) for r in results[:5])
    return ""


def _extract_odds_and_share(start_obj: dict[str, Any], game: str) -> tuple[float | None, float | None]:
    pools = start_obj.get("pools") or {}
    game_pool = pools.get(game) or {}
    share = game_pool.get("betDistribution")
    vinnar = (pools.get("Vinnare") or {}).get("odds")
    if vinnar is None:
        vinnar = (start_obj.get("liveOdds") or {}).get("odds")
    try:
        share_val = float(share) if share is not None else None
    except (TypeError, ValueError):
        share_val = None
    try:
        odds_val = float(vinnar) / 100.0 if isinstance(vinnar, (int, float)) and vinnar > 200 else (float(vinnar) if vinnar is not None else None)
    except (TypeError, ValueError):
        odds_val = None
    return odds_val, share_val


def load_base_data() -> dict[str, Any]:
    if DATA_FILE.exists():
        try:
            data = json.loads(DATA_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict) and data.get("rounds"):
                return data
        except Exception:
            pass
    # P? Vercel ligger public/data.json p? CDN och inte alltid p? disk i Python-funktionen
    import urllib.request
    base = (
        os.environ.get("VERCEL_PROJECT_PRODUCTION_URL")
        or os.environ.get("VERCEL_URL")
        or "travagent-vercel1.vercel.app"
    ).strip().removeprefix("https://").removeprefix("http://").rstrip("/")
    try:
        req = urllib.request.Request(
            f"https://{base}/data.json",
            headers={"User-Agent": "travagent-api", "Cache-Control": "no-cache"},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8-sig"))
            if isinstance(data, dict) and data.get("rounds"):
                return data
    except Exception:
        pass
    seed = json.loads(json.dumps(FALLBACK_SEED))
    seed["updated_at"] = datetime.now(timezone.utc).isoformat()
    return seed


LAST_SHOE_SAMPLE: dict[str, Any] = {}


def fetch_atg_structured_rounds() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Hämtar startlistor samt rik signaldata (form, skor, vagn, odds, streck, distans) från ATG racinginfo."""
    headers = {"Accept": "application/json", "Referer": "https://www.atg.se/"}
    rounds: list[dict[str, Any]] = []
    global LAST_SHOE_SAMPLE
    LAST_SHOE_SAMPLE = {}
    dossiers: dict[str, Any] = {}

    for game in ("V75", "V64", "V86", "GS75"):
        row_price = 0.6 if game == "V75" else (0.25 if game == "V86" else 1.0)
        target_legs = 7 if game in ("V75", "GS75") else (8 if game == "V86" else 6)
        url = f"https://www.atg.se/services/racinginfo/v1/api/products/{game}"
        try:
            _, body, ok = _http_request(url, headers=headers, timeout=10)
            if not ok:
                continue
            payload = json.loads(body)
            upcoming = payload.get("upcoming")
            game_id = (
                upcoming[0].get("id") if isinstance(upcoming, list) and upcoming
                else (upcoming.get("id") if isinstance(upcoming, dict) else None)
            ) or payload.get("id")
            if not game_id:
                continue

            _, gbody, gok = _http_request(
                f"https://www.atg.se/services/racinginfo/v1/api/games/{game_id}",
                headers=headers,
                timeout=10,
            )
            if not gok:
                continue
            gdata = json.loads(gbody)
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
            round_id = f"{game.lower()}-{game_id}"

            legs: list[dict[str, Any]] = []
            dossier_legs: list[dict[str, Any]] = []

            for idx, race in enumerate(races[:target_legs], start=1):
                distance = race.get("distance")
                start_method = race.get("startMethod") or ""
                conditions = race.get("conditions") or ""
                horses: list[dict[str, Any]] = []
                race_signals: list[dict[str, Any]] = []

                for s in (race.get("starts") or []):
                    scratched = bool(s.get("scratched"))
                    horse_obj = s.get("horse") or {}
                    driver_obj = s.get("driver") or {}
                    name = horse_obj.get("name") or f"Häst {s.get('number')}"
                    driver = (
                        f"{driver_obj.get('firstName', '')} {driver_obj.get('lastName', '')}".strip()
                        or driver_obj.get("name")
                        or "Okänd kusk"
                    )
                    odds_val, share_val = _extract_odds_and_share(s, game)
                    if not LAST_SHOE_SAMPLE:
                        LAST_SHOE_SAMPLE = {
                            "horse_shoes": horse_obj.get("shoes"),
                            "horse_shoeInfo": horse_obj.get("shoeInfo"),
                            "start_keys": list(s.keys())[:15],
                        }
                    shoes_str = _extract_shoe_summary(horse_obj, s)
                    form_str = _extract_form_summary(horse_obj)
                    sulky = (horse_obj.get("sulky") or {}).get("type") or s.get("sulky") or ""
                    post_pos = s.get("postPosition") or s.get("number")

                    # Grundvärde som kombinerar streckandel och lågt odds (värdeindikator)
                    score = 0.0
                    if share_val is not None:
                        score += share_val / 100.0
                    if odds_val is not None and odds_val > 0:
                        score += min(25.0, 40.0 / odds_val)
                    if "BF" in shoes_str:
                        score += 6.0

                    rank = "A" if score >= 32 else ("B" if score >= 14 else "C")
                    horses.append({
                        "nr": s.get("number"),
                        "name": name,
                        "driver": driver,
                        "pick": not scratched,
                        "rank": rank,
                        "scratch": scratched,
                        "odds": odds_val,
                        "share_pct": round(share_val / 100.0, 1) if share_val is not None else None,
                        "shoes": shoes_str,
                        "form": form_str,
                    })
                    race_signals.append({
                        "nr": s.get("number"),
                        "name": name,
                        "driver": driver,
                        "post": post_pos,
                        "scratch": scratched,
                        "odds": odds_val,
                        "share_pct": round(share_val / 100.0, 1) if share_val is not None else None,
                        "shoes": shoes_str,
                        "sulky": sulky,
                        "form": form_str,
                    })

                if horses:
                    legs.append({
                        "leg": idx,
                        "title": f"{game}-{idx} · {race.get('name') or distance or ''}".strip(" ·"),
                        "distance": distance,
                        "start_method": start_method,
                        "horses": horses,
                    })
                    dossier_legs.append({
                        "leg": idx,
                        "distance": distance,
                        "start_method": start_method,
                        "conditions": str(conditions)[:160],
                        "starts": race_signals,
                    })

            if len(legs) == target_legs:
                round_obj = {
                    "id": round_id,
                    "game": game,
                    "track": track_name,
                    "date": game_date,
                    "start_time": start_time[11:16] if len(start_time) >= 16 else "",
                    "row_price": row_price,
                    "target_budget": TARGET_BUDGET_SEK,
                    "recommended_rows": int(round(TARGET_BUDGET_SEK / row_price)),
                    "note": f"ATG racinginfo ({game_id}) + form/skor/odds/streck-analys.",
                    "legs": legs,
                }
                rounds.append(balance_round_to_192(round_obj))
                dossiers[round_id] = dossier_legs
        except Exception:
            continue

    return rounds, dossiers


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
                "snippet": text[:2400] if has_horse_data else "",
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

    rank_order = {"A": 0, "B": 1, "C": 2}
    caps = [sum(1 for h in leg.get("horses", []) if not h.get("scratch")) for leg in legs]
    n_legs = len(legs)
    ideal_k = target_rows ** (1.0 / n_legs)

    def find_counts(idx: int, remaining: int) -> list[int] | None:
        if idx == n_legs:
            return [] if remaining == 1 else None
        max_k = min(caps[idx], remaining)
        candidates = [k for k in range(1, max_k + 1) if remaining % k == 0]
        candidates.sort(key=lambda k: (abs(k - ideal_k), 1 if k == 1 else 0, -k))
        for k in candidates:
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
            available.sort(
                key=lambda h: (
                    rank_order.get(h.get("rank", "C"), 3),
                    -(h.get("share_pct") or 0.0),
                    h.get("odds") if isinstance(h.get("odds"), (int, float)) else 999.0,
                )
            )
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
    cleaned = re.sub(r"(?m)^\s*//.*$", "", cleaned)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    return cleaned.strip()


def _merge_ai_annotations(base_data: dict[str, Any], parsed: dict[str, Any]) -> dict[str, Any]:
    merged = json.loads(json.dumps(base_data, ensure_ascii=False))
    annotations: dict[tuple[str, int, int], dict[str, Any]] = {}

    raw_picks = parsed.get("picks")
    if isinstance(raw_picks, list):
        for item in raw_picks:
            if not isinstance(item, dict):
                continue
            try:
                key = (str(item.get("round_id", "")), int(item.get("leg", 0)), int(item.get("nr", 0)))
                annotations[key] = item
            except (TypeError, ValueError):
                continue

    # Bakåtkompatibilitet om modellen ändå skickade rounds
    if not annotations and isinstance(parsed.get("rounds"), list):
        for r in parsed["rounds"]:
            rid = str(r.get("id", ""))
            for leg in (r.get("legs") or []):
                lnum = int(leg.get("leg", 0) or 0)
                for h in (leg.get("horses") or []):
                    try:
                        annotations[(rid, lnum, int(h.get("nr", 0)))] = h
                    except (TypeError, ValueError):
                        continue

    for r in (merged.get("rounds") or []):
        rid = str(r.get("id", ""))
        for leg in (r.get("legs") or []):
            lnum = int(leg.get("leg", 0) or 0)
            for h in (leg.get("horses") or []):
                try:
                    nr = int(h.get("nr", 0))
                except (TypeError, ValueError):
                    continue
                ann = annotations.get((rid, lnum, nr))
                if not ann:
                    continue
                rank = str(ann.get("rank") or "").upper()
                if rank in ("A", "B", "C"):
                    h["rank"] = rank
                note = str(ann.get("note") or "").strip()
                if note:
                    h["note"] = note[:90]
                if "scratch" in ann and isinstance(ann["scratch"], bool) and h.get("scratch") is False:
                    h["scratch"] = ann["scratch"]
    return merged


def _format_record_time(val: Any) -> str:
    if isinstance(val, dict):
        m = val.get("minutes")
        s = val.get("seconds")
        t = val.get("tenths")
        if m is not None and s is not None:
            m_i = int(m)
            s_i = int(s)
            tenth = f",{int(t)}" if t is not None else ""
            return f"{m_i}.{s_i:02d}{tenth}" if m_i > 0 else f"{s_i}{tenth}"
    if val is None:
        return ""
    raw = str(val).strip()
    if raw.startswith("{") and "minutes" in raw:
        m_match = re.search(r"['\"]?minutes['\"]?\s*:\s*(\d+)", raw)
        s_match = re.search(r"['\"]?seconds['\"]?\s*:\s*(\d+)", raw)
        t_match = re.search(r"['\"]?tenths['\"]?\s*:\s*(\d+)", raw)
        if m_match and s_match:
            m_i = int(m_match.group(1))
            s_i = int(s_match.group(1))
            t_s = f",{int(t_match.group(1))}" if t_match else ""
            return f"{m_i}.{s_i:02d}{t_s}" if m_i > 0 else f"{s_i}{t_s}"
    return raw


def run_ai_agent(
    base_data: dict[str, Any],
    snapshots: dict[str, dict[str, Any]],
    dossiers: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    valid_sources = {
        k: v.get("snippet", "")
        for k, v in snapshots.items()
        if v.get("has_horse_data") and v.get("snippet")
    }
    compact_rounds = []
    for r in (base_data.get("rounds") or []):
        legs_summary = []
        for leg in (r.get("legs") or []):
            horses_summary = [
                {
                    "nr": h.get("nr"),
                    "name": h.get("name"),
                    "driver": h.get("driver"),
                    "rank": h.get("rank"),
                    "scratch": h.get("scratch"),
                    "share_pct": h.get("share_pct"),
                    "shoes": h.get("shoes"),
                    "form": _format_record_time(h.get("form")),
                }
                for h in (leg.get("horses") or [])
            ]
            legs_summary.append({"leg": leg.get("leg"), "horses": horses_summary})
        compact_rounds.append({"id": r.get("id"), "game": r.get("game"), "track": r.get("track"), "legs": legs_summary})

    prompt = (
        "Du är en svensk travexpert och spelanalytiker för V75, V64, V86 och GS75. "
        "Bedöm ALLA omgångar och avdelningar i DATA utifrån ATG_SIGNALER och KALLOR. "
        "Returnera ENDAST JSON med nyckeln 'picks': en lista av objekt "
        "{\"round_id\":\"...\",\"leg\":1,\"nr\":5,\"rank\":\"A|B|C\",\"note\":\"kort motivering max 8 ord\"}. "
        "Skriv INTE om rounds eller legs. Hitta INTE på hästar eller kuskar.\n\n"
        f"DATA={json.dumps(compact_rounds, ensure_ascii=False)[:10000]}\n\n"
        f"ATG_SIGNALER={json.dumps(dossiers, ensure_ascii=False)[:6000]}\n\n"
        f"KALLOR={json.dumps(valid_sources, ensure_ascii=False)[:4000]}"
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
                    "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 8192},
                },
                timeout=25,
            )
            if not ok:
                return base_data, f"gemini_api_http_{status}:{body[:180]}"
            payload = json.loads(body)
            text = payload["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(_clean_json_text(text))
            if isinstance(parsed, dict) and (isinstance(parsed.get("picks"), list) or isinstance(parsed.get("rounds"), list)):
                merged = _merge_ai_annotations(base_data, parsed)
                return merged, f"gemini_api:{model}"
        except Exception as exc:
            return base_data, f"gemini_api_error:{exc}"

    return base_data, "deterministic_fallback_no_api_key"

def apply_leg_counts(round_data: dict[str, Any], counts: list[int], boosts: dict[int, set[int]] | None = None) -> dict[str, Any]:
    rank_order = {"A": 0, "B": 1, "C": 2}
    legs = round_data.get("legs", [])
    boosts = boosts or {}
    for leg, k in zip(legs, counts):
        lnum = int(leg.get("leg", 0) or 0)
        boosted = boosts.get(lnum, set())
        horses = leg.get("horses", [])
        for h in horses:
            h["pick"] = False
        available = [h for h in horses if not h.get("scratch")]
        available.sort(
            key=lambda h: (
                0 if h.get("nr") in boosted and h.get("rank") != "C" else 1,
                rank_order.get(h.get("rank", "C"), 3),
                0 if h.get("nr") in boosted else 1,
                -(h.get("share_pct") or 0.0),
                h.get("odds") if isinstance(h.get("odds"), (int, float)) else 999.0,
            )
        )
        for h in available[:k]:
            h["pick"] = True
    total = 1
    for leg in legs:
        total *= max(1, sum(1 for h in leg.get("horses", []) if h.get("pick") and not h.get("scratch")))
    round_data["recommended_rows"] = total
    return round_data


def run_coupon_optimizer_agent(round_data: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Steg 2: Value/Spik-agent & Systemkonstruktör som optimerar 192 kr-strukturen per omgång."""
    gemini_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    if not gemini_key:
        return balance_round_to_192(round_data), "optimizer_skipped_no_key"

    row_price = float(round_data.get("row_price", 0.6))
    target_rows = int(round(TARGET_BUDGET_SEK / row_price))
    legs = round_data.get("legs", [])
    if not legs:
        return round_data, "optimizer_skipped_no_legs"

    caps = [sum(1 for h in leg.get("horses", []) if not h.get("scratch")) for leg in legs]
    compact = []
    for leg, cap in zip(legs, caps):
        top_horses = sorted(
            [h for h in leg.get("horses", []) if not h.get("scratch")],
            key=lambda h: ({"A": 0, "B": 1, "C": 2}.get(h.get("rank", "C"), 3), -(h.get("share_pct") or 0.0)),
        )[:6]
        compact.append({
            "leg": leg.get("leg"),
            "max_horses": cap,
            "top": [
                {
                    "nr": h.get("nr"),
                    "name": h.get("name"),
                    "rank": h.get("rank"),
                    "share_pct": h.get("share_pct"),
                    "shoes": h.get("shoes"),
                    "form": h.get("form"),
                }
                for h in top_horses
            ],
        })

    prompt = (
        f"Du är systemkonstruktör och spelvärdesagent för {round_data.get('game')} ({round_data.get('track')}). "
        f"Välj antal hästar per avdelning så att PRODUKTEN blir EXAKT {target_rows} rader (= 192,00 kr). "
        "Lägg spik (1) där det finns en tydlig A-häst med bra värde/streck. Gardera brett i öppna lopp. "
        "Håll varje tal mellan 1 och max_horses för respektive avdelning. "
        "Valfritt: ange 'boosts' med skräll/value-hästar (nr) som ska prioriteras vid uttag. "
        "Svara ENDAST med JSON: "
        "{\"counts\":[...],\"strategy\":\"kort motivering max 14 ord\",\"boosts\":[{\"leg\":1,\"nr\":3}]}\n\n"
        f"AVDELNINGAR={json.dumps(compact, ensure_ascii=False)}"
    )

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
                "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 512},
            },
            timeout=12,
        )
        if not ok:
            return balance_round_to_192(round_data), f"optimizer_fallback_http_{status}"
        payload = json.loads(body)
        text = payload["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(_clean_json_text(text))
        counts = parsed.get("counts")
        if not isinstance(counts, list) or len(counts) != len(legs):
            return balance_round_to_192(round_data), "optimizer_fallback_bad_len"

        counts_int = [int(c) for c in counts]
        prod = 1
        for c, cap in zip(counts_int, caps):
            if c < 1 or c > cap:
                return balance_round_to_192(round_data), "optimizer_fallback_out_of_bounds"
            prod *= c

        if prod != target_rows:
            return balance_round_to_192(round_data), f"optimizer_fallback_prod_{prod}"

        boosts_map: dict[int, set[int]] = {}
        for b in (parsed.get("boosts") or []):
            if isinstance(b, dict) and b.get("leg") is not None and b.get("nr") is not None:
                boosts_map.setdefault(int(b["leg"]), set()).add(int(b["nr"]))

        round_data = apply_leg_counts(round_data, counts_int, boosts_map)
        strategy = str(parsed.get("strategy") or "").strip()
        if strategy:
            round_data["optimizer_strategy"] = strategy[:140]
            round_data["note"] = f"{round_data.get('note', '')} | Strategi: {strategy[:120]}".strip(" |")
        return round_data, f"optimizer_ok:{'x'.join(str(c) for c in counts_int)}"
    except Exception as exc:
        return balance_round_to_192(round_data), f"optimizer_fallback_err:{str(exc)[:60]}"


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
    atg_rounds, dossiers = fetch_atg_structured_rounds()
    snapshots = fetch_source_snippets()

    working_data = dict(base_data)
    if atg_rounds:
        working_data["rounds"] = atg_rounds
        working_data["data_status"] = "atg_live_api"
    else:
        working_data["data_status"] = base_data.get("data_status", "seed_awaiting_live_sync")

    for _r in (working_data.get("rounds") or []):
        for _l in (_r.get("legs") or []):
            for _h in (_l.get("horses") or []):
                if "form" in _h:
                    _h["form"] = _format_record_time(_h.get("form"))
    candidate, agent_mode = run_ai_agent(working_data, snapshots, dossiers)

    ok_ph, ph_msg = hook_validate_no_placeholders(candidate)
    if not ok_ph:
        return {
            "status": "blocked_by_placeholder_hook",
            "reason": ph_msg,
            "agent_mode": agent_mode, "optimizer_modes": optimizer_modes,
        }

    checks = []
    balanced_rounds = []
    optimizer_modes: dict[str, str] = {}
    for r in candidate.get("rounds", []):
        r, opt_mode = run_coupon_optimizer_agent(r)
        optimizer_modes[str(r.get('id'))] = opt_mode
        ok, msg, rows, cost = hook_validate_budget(r)
        checks.append({"round": r.get("id"), "ok": ok, "rows": rows, "cost": cost, "message": msg})
        if not ok:
            return {
                "status": "blocked_by_budget_hook",
                "agent_mode": agent_mode, "optimizer_modes": optimizer_modes,
                "checks": checks,
            }
        balanced_rounds.append(r)

    candidate["rounds"] = balanced_rounds
    candidate["updated_at"] = datetime.now(timezone.utc).isoformat()
    candidate["agent_mode"] = agent_mode
    candidate["optimizer_modes"] = optimizer_modes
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
        "agent_mode": agent_mode, "optimizer_modes": optimizer_modes,
        "atg_rounds_fetched": len(atg_rounds),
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
