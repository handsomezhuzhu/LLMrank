#!/usr/bin/env python3
"""
LLM Ranking Daily Update Script
================================
Single source of truth: data/models.json

Each model stores:
  - arena, ai_index (leaderboard scores)
  - multi, eco (capability)
  - price.{currency,input,output,cache_read,cache_write}  ($ or ¥ per 1M tokens; missing=-1)

This script:
1. Optionally scrapes Arena / Artificial Analysis (best-effort)
2. Optionally refreshes price from OpenRouter for mapped models
3. Recalculates Formula v6 scores purely from models.json
4. Writes derived views (corrected_models.json for legacy) and updates index.html subheader
5. Git commit + push

index.html loads data/models.json at runtime and renders the generated scores.
"""

from __future__ import annotations

import io
import json
import math
import scoring_v6 as v6
import releases
import aa_coding
import measurements as obs
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from typing import Any

# Windows defaults text files to cp936/GBK, which cannot decode these UTF-8
# files (model names contain em dashes and CJK). Pinning UTF-8 is a no-op on
# Linux/macOS and makes the scripts run unchanged on a Windows checkout.
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def open_text(path: str, mode: str = "r"):
    """Open a repo text file as UTF-8 on every platform."""
    return io.open(path, mode, encoding="utf-8", newline="" if "w" in mode else None)

REPO = os.path.dirname(os.path.abspath(__file__))
MODELS_JSON = os.path.join(REPO, "data", "models.json")
LEGACY_JSON = os.path.join(REPO, "corrected_models.json")
INDEX_HTML = os.path.join(REPO, "index.html")
ARENA_JSON = os.path.join(REPO, "data", "arena_agent_capability.json")
AA_JSON = os.path.join(REPO, "data", "aa_intelligence_index.json")

# USD per CNY for price scoring when currency == CNY
CNY_PER_USD = 7.2

# ── Formula v6 ──────────────────────────────────────────────────────────────

def lin_norm(v: float, lo: float, hi: float) -> float:
    if hi == lo:
        return 0.0
    return max(0.0, min(100.0, (v - lo) / (hi - lo) * 100.0))


def percentile_scores(vals: list[float]) -> list[float]:
    n = len(vals)
    order = sorted(range(n), key=lambda i: vals[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg = (i + j) / 2.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    if n == 1:
        return [50.0]
    return [r / (n - 1) * 100.0 for r in ranks]


def hybrid(abs_score: float, perc_score: float, w_abs: float = 0.65) -> float:
    return abs_score * w_abs + perc_score * (1.0 - w_abs)


def to_usd(amount: float, currency: str) -> float:
    c = (currency or "USD").upper()
    if c in ("USD", "US$"):
        return amount
    if c in ("CNY", "RMB", "¥", "元"):
        return amount / CNY_PER_USD
    return amount


def price_component(price: dict[str, Any], key: str) -> float | None:
    """Return USD/1M for a component, or None if missing (-1 / null)."""
    if not price:
        return None
    raw = price.get(key, -1)
    if not v6.valid(raw):
        return None
    return to_usd(float(raw), str(price.get("currency", "USD")))


def effective_price_usd(price: dict[str, Any] | None) -> float | None:
    """
    Blend input/output/cache into one effective $/1M for scoring.

    Default weights when all present:
      input 25% + output 55% + cache_read 10% + cache_write 10%

    Missing components (sentinel -1) redistribute their weight among available ones.
    If only output is known, use output. If nothing known, return None.
    """
    if not price:
        return None
    weights = {
        "input": 0.25,
        "output": 0.55,
        "cache_read": 0.10,
        "cache_write": 0.10,
    }
    parts: dict[str, float] = {}
    for k in weights:
        v = price_component(price, k)
        if v is not None:
            parts[k] = v
    if not parts:
        return None
    wsum = sum(weights[k] for k in parts)
    return sum(parts[k] * (weights[k] / wsum) for k in parts)


# Multimodal score from modality coverage: how many non-text input modalities a
# model accepts, per OpenRouter's architecture.input_modalities. Derived data, so
# it can never drift the way a hand-maintained tag does.
MULTI_TIER_SCORE = {0: 50, 1: 70, 2: 85, 3: 95, 4: 100}
MULTI_MODALITIES = ("image", "file", "video", "audio")


def modalities_to_multi(modalities: list[str] | None) -> int:
    """Map a modality list to the canonical tier (50/75/100 or a tier score)."""
    if not modalities:
        return 50
    return MULTI_TIER_SCORE[min(len(set(modalities) & set(MULTI_MODALITIES)), 4)]


def score_multi(multi: float) -> int:
    """A tier value is already its score; anything else is clamped to the ladder."""
    if multi in MULTI_TIER_SCORE.values():
        return int(multi)
    return int(round(40 + (multi or 0) * 0.6))


# ── External data fetch ─────────────────────────────────────────────────────
# Policy: never write partial/failed leaderboard scrapes into models.json.
# Prefer stable HTTP sources; fall back to on-disk cache only.

MIN_ARENA_ROWS = 50
MIN_AA_ROWS = 50
MIN_OPENROUTER_MODELS = 50

AA_LIVE_URL = "https://artificialanalysis.ai/leaderboards/models?status=all"
AA_FETCH_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; LLMrank/1.0; +https://rank.zhuzihan.com)",
    "Accept": "text/html,application/xhtml+xml",
}
AA_FETCHED_LIVE = False
ARENA_FETCHED_LIVE = False
AA_LIVE_RELEASES = {}


def _http_json(url: str, headers: dict | None = None, timeout: int = 60) -> Any:
    req = urllib.request.Request(
        url,
        headers=headers or {"User-Agent": "LLMrank/1.0 (+https://rank.zhuzihan.com)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _normalize_arena_rows(rows: list[dict]) -> list[dict] | None:
    """Normalize to [{model, rating, organization?, votes?}, ...]."""
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        name = r.get("model") or r.get("model_name") or r.get("modelDisplayName") or r.get("modelKey") or r.get("name")
        rating = r.get("rating")
        if rating is None:
            rating = r.get("score")
        if not name or not v6.valid(rating):
            continue
        try:
            rating_f = float(rating)
        except Exception:
            continue
        out.append(
            {
                "model": str(name),
                "modelKey": str(r.get("modelKey") or name),
                "rating": rating_f,
                "publish_date": str(r.get("publish_date") or "")[:10],
                "organization": r.get("organization") or r.get("vendor") or "",
                "votes": int(r.get("votes") or r.get("vote_count") or 0),
            }
        )
    if len(out) < MIN_ARENA_ROWS:
        return None
    # de-dupe by model, keep highest rating
    best: dict[str, dict] = {}
    for row in out:
        prev = best.get(row["model"])
        if prev is None or row["rating"] > prev["rating"]:
            best[row["model"]] = row
    return list(best.values()) if len(best) >= MIN_ARENA_ROWS else None


def _normalize_aa_rows(rows: list[dict]) -> list[dict] | None:
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        slug = r.get("slug") or r.get("id")
        name = r.get("model") or r.get("name") or slug
        score = (
            r.get("intelligence_index")
            or r.get("index")
            or r.get("score")
            or r.get("artificial_analysis_intelligence_index")
        )
        if not slug or score is None:
            continue
        try:
            score_f = float(score)
        except Exception:
            continue
        out.append(
            {
                "model": str(name or slug),
                "slug": str(slug),
                "intelligence_index": score_f,
            }
        )
    if len(out) < MIN_AA_ROWS:
        return None
    best: dict[str, dict] = {}
    for row in out:
        prev = best.get(row["slug"])
        if prev is None or row["intelligence_index"] > prev["intelligence_index"]:
            best[row["slug"]] = row
    return list(best.values())


ARENA_HF_LATEST_URL = (
    "https://huggingface.co/datasets/lmarena-ai/leaderboard-dataset/"
    "resolve/main/agent_capability/latest-00000-of-00001.parquet"
)

# Full history of every Arena snapshot, used only to carry forward a rating for a
# model that has dropped off the latest board.
ARENA_HF_FULL_URL = (
    "https://huggingface.co/datasets/lmarena-ai/leaderboard-dataset/"
    "resolve/main/agent_capability/full-00000-of-00001.parquet"
)

# A carried-forward Arena rating is only trustworthy for so long: Arena's scale
# drifts as the vote pool changes, so an old snapshot is not comparable with the
# current board. Beyond this many days the rating is treated as expired.
ARENA_STALE_DAYS = 90


def _fetch_arena_from_hf() -> list[dict] | None:
    """Arena's site sits behind a Cloudflare bot wall that refuses every automated
    client (plain HTTP and headless/headed Chromium alike). Use Arena's own official
    Hugging Face dataset instead: the "latest" agent capability snapshot, overall category.

    The snapshot trails the live site by a few days, which is fine for a daily job.
    Returns rows in the same shape _normalize_arena_rows accepts.
    """
    import io

    req = urllib.request.Request(
        ARENA_HF_LATEST_URL,
        headers={"User-Agent": "LLMrank/1.0 (+https://rank.zhuzihan.com)"},
    )
    with urllib.request.urlopen(req, timeout=120) as response:
        blob = response.read()
    if len(blob) < 1024:
        raise RuntimeError(f"HF parquet too small: {len(blob)} bytes")
    try:
        import pyarrow.parquet as pq
    except ImportError as e:  # pragma: no cover - depends on the host
        raise RuntimeError("pyarrow not installed; run: pip install pyarrow") from e
    table = pq.read_table(io.BytesIO(blob))
    return agent_rows(table.to_pylist())


def agent_rows(records):
    rows = [
        {
            "model": r.get("model_name"),
            "modelKey": r.get("model_name"),
            "rating": r.get("index_score"),
            "organization": r.get("organization") or "",
            "votes": r.get("session_count") or 0,
            "publish_date": r.get("leaderboard_publish_date"),
        }
        for r in records
        if r.get("category") == "overall" and v6.valid(r.get("index_score"))
    ]
    if rows:
        dates = {r.get("publish_date") for r in rows if r.get("publish_date")}
        if len(dates) != 1 or any(not r["publish_date"] for r in rows):
            return None
        print(f"  Arena Agent Capability dated {max(dates)}")
    return rows or None


def fetch_arena_history() -> dict[str, dict]:
    """Last rating Arena published for each model, from the full HF history.

    Returns {arena model name: {"rating": float, "publish_date": date}}.
    The full snapshot is ~60 MB, so it is fetched once per run and only queried
    for models that are missing from the latest board.
    """
    import io
    from datetime import date as _date

    req = urllib.request.Request(
        ARENA_HF_FULL_URL,
        headers={"User-Agent": "LLMrank/1.0 (+https://rank.zhuzihan.com)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as response:
            blob = response.read()
        if len(blob) < 1024:
            raise RuntimeError(f"HF parquet too small: {len(blob)} bytes")
        import pyarrow.parquet as pq

        table = pq.read_table(io.BytesIO(blob))
    except Exception as e:
        print(f"  Arena history unavailable — cannot carry forward dropped models: {e}")
        return {}

    best: dict[str, dict] = {}
    for r in table.to_pylist():
        if r.get("category") != "overall":
            continue
        name = r.get("model_name")
        rating = r.get("index_score")
        raw_date = r.get("leaderboard_publish_date")
        if not name or not v6.valid(rating) or raw_date is None:
            continue
        if isinstance(raw_date, _date):
            day = raw_date
        else:
            try:
                day = _date.fromisoformat(str(raw_date)[:10])
            except ValueError:
                continue
        prev = best.get(name)
        if prev is None or day > prev["publish_date"]:
            best[name] = {"rating": float(rating), "publish_date": day}
    if best:
        newest = max(v["publish_date"] for v in best.values())
        print(f"  Arena history loaded: {len(best)} models, newest snapshot {newest}")
    return best


def fetch_arena_leaderboard() -> list[dict] | None:
    """Fetch the current overall Arena leaderboard from its official HF dataset."""
    global ARENA_FETCHED_LIVE
    ARENA_FETCHED_LIVE = False
    normalized = None
    try:
        normalized = _normalize_arena_rows(_fetch_arena_from_hf() or [])
    except Exception as e:
        print(f"  Arena HF fetch failed: {e}")
    if not normalized:
        print("  Arena HF snapshot did not yield a validated overall leaderboard")
        return None
    print(f"  Arena fetch ok (HF): {len(normalized)} overall models")
    ARENA_FETCHED_LIVE = True
    return normalized

def _parse_aa_live_page(page: str) -> list[dict] | None:
    """Extract scored model records from Artificial Analysis's rendered RSC payload."""
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"((?:\\.|[^"\\])*)"\]\)', page, re.S)
    if not chunks:
        return None
    try:
        text = "".join(json.loads('"' + chunk + '"') for chunk in chunks)
    except Exception:
        return None
    decoder = json.JSONDecoder()
    records = []
    # Release dates are separate sibling records in the RSC payload, e.g.
    # {"slug":"gpt-6-luna","name":"GPT-6 Luna","deprecated":false,"releaseDate":"2026-09-22",...}
    release_date_pattern = re.compile(r'\{"slug":"([^"\\]+)","name":"[^"\\]+","deprecated":(?:true|false),"releaseDate":"([^"\\]+)"')
    releases = {slug: date for slug, date in release_date_pattern.findall(text)}
    # Same record, nested form: {"release":{"slug":"...","name":"..."},"name":..,"shortName":..,"suffix":..,"deprecated":..,"isReasoning":..}
    nested_release_pattern = re.compile(
        r'"release":\{"slug":"([^"\\]+)","name":"[^"\\]+"\},"name":"[^"\\]+","shortName":[^,]+,"suffix":[^,]+,"deprecated":(?:true|false),'
        r'"isReasoning":(?:true|false),"isOpenWeights":(?:true|false)'
    )
    for _m in nested_release_pattern.finditer(text):
        releases.setdefault(_m.group(1), None)
    # Models used to be flat ({"slug":...}) and were nested under "release" when AA
    # reshaped its RSC payload; accept both so a redesign does not silently drop
    # the whole index back to cache.
    flat_starts = [m.start() for m in re.finditer(r'\{"slug":"[^"\\]+","name":"[^"\\]+","shortName":', text)]
    nested_starts = []
    pos = 0
    needle = '"release":{"slug":"'
    while True:
        i = text.find(needle, pos)
        if i < 0:
            break
        pos = i + 1
        start = text.rfind("{", 0, i)
        if start >= 0:
            nested_starts.append(start)
    # A new index version can launch with many scored settings but fewer
    # distinct releases. Only trust that case on an intact public table.
    table = None
    initial = re.search(r'"initialModels":\s*(?=\[)', text)
    if initial:
        try:
            table, _ = decoder.raw_decode(text, initial.end())
        except ValueError:
            return None
        if not all(isinstance(r, dict) for r in table):
            return None
        source_rows = table
    else:
        source_rows = []
        for start in flat_starts + nested_starts:
            try:
                row, _ = decoder.raw_decode(text, start)
            except ValueError:
                continue
            source_rows.append(row)
    for row in source_rows:
        release = row.get("release") if isinstance(row.get("release"), dict) else {}
        slug = release.get("slug") or row.get("slug")
        score = row.get("intelligenceIndex")
        if not slug or not v6.valid(score):
            continue
        suffix = str(row.get("suffix") or "").lower().strip(" ()")
        effort = suffix.split(",")[0].strip()
        records.append({
            "aa_effort": effort if effort in obs.EFFORTS else "",
            "aa_source": "leaderboard",
            "slug": slug,
            "model": (release.get("name") if slug == obs.FLASH_PAGE else None)
                     or row.get("name") or release.get("name") or slug,
            "intelligence_index": float(score),
            "deprecated": bool(row.get("deprecated", False)),
            "released": releases.get(slug),
            "price_input": row.get("price1mInputTokens"),
            "price_output": row.get("price1mOutputTokens"),
            "cache_read": row.get("cacheHitPrice"),
            "cache_write": row.get("cacheWritePrice"),
            "intelligence_index_cost_per_task": row.get("intelligenceIndexCostPerTask"),
        })
    out = list(obs.aa_by_release(records).values())
    if len(out) < MIN_AA_ROWS:
        # AA v5.1 initially covers 39 releases with 90+ settings. Count
        # distinct scored settings only after removing repeated headlines.
        settings = sum(len(r.get("aa_variants") or {}) or 1 for r in out)
        if (table is None or len(table) < 200 or len(out) < 30 or settings < MIN_AA_ROWS
                or len({r.get("id") for r in table if r.get("id")}) != len(table)
                or any("intelligenceIndex" not in r for r in table)):
            return None
    global AA_LIVE_RELEASES
    AA_LIVE_RELEASES = releases
    return out


def fetch_aa_intelligence() -> list[dict] | None:
    """Fetch current AA Intelligence Index records.

    Order of preference:
      1. the HTML/RSC scrape of /leaderboards/models?status=all — carries full
         floating-point precision for every score, effort variant, and task cost;
      2. the official Data API (`AA_API_KEY` in the environment) — fallback when
         the live page cannot be scraped (note: free API rounds scores to integers);
      3. the on-disk cache (never written back as fresh).
    """
    global AA_FETCHED_LIVE, AA_LIVE_RELEASES
    AA_FETCHED_LIVE = False
    AA_LIVE_RELEASES = {}

    # 1. Page scrape (full floating-point precision).
    for url in (AA_LIVE_URL, AA_LIVE_URL.split("?")[0]):
        try:
            req = urllib.request.Request(url, headers=AA_FETCH_HEADERS)
            with urllib.request.urlopen(req, timeout=60) as response:
                page = response.read().decode("utf-8", "replace")
            live = _parse_aa_live_page(page)
            if live:
                AA_FETCHED_LIVE = True
                print(f"  AA live fetch ok: {len(live)} models")
                return live
        except Exception as exc:
            print(f"  AA live fetch failed: {type(exc).__name__}")

    # 2. Official API fallback. Imported lazily so the scraper still works without
    # the module and so a key is never required just to run the script.
    if os.environ.get("AA_API_KEY", "").strip():
        try:
            import aa_api
            api_records = aa_api.fetch_aa_api()
            if api_records:
                AA_FETCHED_LIVE = True
                AA_LIVE_RELEASES = {r["slug"]: r.get("released") for r in api_records if r.get("released")}
                return api_records
            print("  AA API returned nothing usable - falling back to cache")
        except Exception as e:
            print(f"  AA API unavailable ({e}) - falling back to cache")
    try:
        if os.path.exists(AA_JSON):
            with open_text(AA_JSON) as f:
                cached = json.load(f)
            if isinstance(cached, list):
                normalized = _normalize_aa_rows(cached)
                if normalized:
                    print(f"  AA using cached snapshot: {len(normalized)} models")
                    return normalized
        print("  AA cache unavailable/invalid — skip update")
        return None
    except Exception as e:
        print(f"  AA cache load failed: {e}")
        return None


# Back-compat names used by older cron prompts / imports
def try_scrape_arena():
    return fetch_arena_leaderboard()


def try_scrape_aa():
    return fetch_aa_intelligence()


def fetch_openrouter_models(api_key: str | None = None) -> list[dict]:
    headers = {"User-Agent": "LLMrank/1.0"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request("https://openrouter.ai/api/v1/models", headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.load(r)
    models = data.get("data") if isinstance(data, dict) else data
    if isinstance(data, dict) and ((data.get("links") or {}).get("next")
                                   or (data.get("total_count") or 0) > len(models or [])):
        raise RuntimeError("Incomplete OpenRouter catalog")
    if not isinstance(models, list) or len(models) < MIN_OPENROUTER_MODELS:
        raise RuntimeError(f"OpenRouter payload too small: {type(models)} len={len(models) if isinstance(models, list) else 'n/a'}")
    return models


def to_per_m(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        number = float(v)
        return round(number * 1_000_000, 6) if v6.valid(number) else None
    except Exception:
        return None


def openrouter_price_map(or_models: list[dict]) -> dict[str, dict]:
    out = {}
    for m in or_models:
        p = m.get("pricing") or {}
        mid = m.get("id")
        if not mid:
            continue
        out[mid] = {
            "input": to_per_m(p.get("prompt")),
            "output": to_per_m(p.get("completion")),
            "cache_read": to_per_m(p.get("input_cache_read")),
            "cache_write": to_per_m(p.get("input_cache_write") or p.get("input_cache_write_1h")),
        }
    return out


# Explicit Arena / AA slug mapping (display name -> (arena_alias, aa_slug))
# Arena aliases are the exact live display names from the Agent Capability dataset
# (e.g. "Claude Opus 5.5 (High)"); AA slugs are Artificial Analysis model slugs.
MODEL_MAPPING = {
    "GPT-6.3 Astra": ("GPT-6.3 Astra (Max)", "gpt-6-3-astra"),
    "Muse Wonder Full": ("Muse Wonder Full (Max)", "muse-wonder-full"),
    "MiniMax M4": ("MiniMax-M4", "minimax-m4"),
    "Qwen4 Max": ("Qwen4-Max (xHigh)", "qwen4-max"),
    "GLM-5.4": ("GLM-5.4 (Max)", "glm-5-4"),
    "Muse Ember 1.1": ("Muse Ember 1.1 (Max)", "muse-ember-1-1"),
    "Amazon Ergo": ("Ergo", "amazon-ergo"),
    "Tencent Hy4": ("Hy4", "tencent-hy4"),
    "Tencent Hy4 Flash": ("Hy4 Flash", "tencent-hy4-flash"),
    "Gemini Helium": ("Gemini Helium", "gemini-helium"),
    "Mistral 5 Flash": ("Mistral 5 Flash", "mistral-5-0-flash"),
    "Mistral 5 Nano": ("Mistral 5 Nano", "mistral-5-0-nano"),
    "ERNIE 5.5 Flash Preview": ("ERNIE 5.5 Flash Preview", "ernie-5-5-flash"),
    "Solar Mini 4.5": ("Solar Mini 4.5", "solar-mini-4-5"),
    "MiniMax M3.1 Flash": ("MiniMax-M3.1-Flash", "minimax-m3-1-flash"),
    "Qwen3.8 Flash Next": ("Qwen3.8-Flash-Next", "qwen3-8-flash-next"),
    "Qwen4 35B A3B": ("Qwen4-35B-A3B", "qwen4-35b-a3b"),
    "Beam 1.0": ("Beam 1.0 501B A23B", "reflection-beam"),
    "Gemini 4 Carbon": ("Gemini 4 Carbon (High)", "gemini-4-carbon"),
    "Claude Haiku 5.5": ("Claude Haiku 5.5 (High)", "claude-haiku-5-5"),
    "Nemotron 3 Ultra 550B": ("Nemotron 3 Ultra", "nemotron-3-ultra-550b-a55b"),
    "Nemotron 3.5 Super VL": ("NVIDIA-Nemotron-3.5-Super-VL-120B-A12B (NVFP4)", "nemotron-3-5-super-vl"),
    "Nemotron 3.5 Lightning": ("NVIDIA-Nemotron-3.5-Lightning-30B-A3B (NVFP4)", "nemotron-3-5-lightning"),
    "Command A+": ("Command A (03-2025)", "command-a-plus"),
    "Hy3": ("Hy3", "hy3"),
    "Inkling": ("Inkling", "inkling"),
    "Inkling Small": ("Inkling-Small", "inkling-small"),
    "Muse Glimmer 30B": ("Muse Glimmer", "muse-glimmer"),
    "Muse Glimmer 1.5": ("Muse Glimmer 1.5 (xhigh)", "muse-glimmer-1-5"),
    "Claude Fable 5.1": ("Claude Fable 5.1 (Max)", "claude-fable-5-1"),
    "Muse Spark 1.3": ("Muse Spark 1.3 (Max)", "muse-spark-1-3"),
    "GPT-5.6 Terra": ("GPT-5.6 Terra (xHigh)", "gpt-5-6-terra"),
    "MiniMax M3": ("MiniMax-M3", "minimax-m3"),
    "Claude Opus 5": ("Claude Opus 5 (Max)", "claude-opus-5"),
    "Gemini 3.8 Flash": ("Gemini 3.8 Flash (High)", "gemini-3-8-flash"),
    "GLM-5.3": ("GLM-5.3 (Max)", "glm-5-3"),
    "GLM-5.3 Flash": ("GLM-5.3-Flash", "glm-5-3-flash"),
    "Qwen3.8 Max": ("Qwen3.8-Max", "qwen3-8-max"),
    "Grok 4.5": ("Grok 4.5", "grok-4-5"),
    "Claude Opus 5.5": ("Claude Opus 5.5 (Max)", "claude-opus-5-5"),
    "Claude Opus 5.6": ("Claude Opus 5.6", "claude-opus-5-6"),
    "GPT-6 Luna": ("GPT-6 Luna (Max)", "gpt-6-luna"),
    "GPT-6 Sol": ("GPT-6 Sol (Max)", "gpt-6-sol"),
    "GPT-5.6 Luna": ("GPT-5.6 Luna (xHigh)", "gpt-5-6-luna"),
    "Muse Spark 1.2": ("Muse Spark 1.2 (xHigh)", "muse-spark-1-2"),
    "Muse Spark 1.1": ("Muse Spark 1.1", "muse-spark-1-1"),
    "MiMo V2.6 Pro": ("MiMo-V2.6-Pro", "mimo-v2-6-pro"),
    "MiMo V2.6 Flash": ("MiMo-V2.6-Flash", "mimo-v2-6-flash"),
    "DeepSeek V4.1 Flash 1017": ("DeepSeek-V4.1-Flash-20261017 (Max)", "deepseek-v4-1-flash-1017"),
    "DeepSeek V4.1 Flash 1214": ("DeepSeek-V4.1-Flash-20261214", "deepseek-v4-1-flash-1214"),
    "Gemini 3.5 Flash Lite": ("Gemini 3.5 Flash-Lite", "gemini-3-5-flash-lite"),
    "Gemini 3.1 Flash-Lite Preview": ("Gemini 3.1 Flash-Lite Preview", "gemini-3-1-flash-lite-preview"),
    "Qwen3.7 Plus": ("Qwen3.7-Plus", "qwen3-7-plus"),
    "Qwen3.8 27B": ("Qwen3.8-27B", "qwen3-8-27b"),
    "Gemma 4 31B": ("Gemma 4 31B", "gemma-4-31b"),
    "Gemma 4 26B A4B": ("Gemma 4 26B A4B", "gemma-4-26b-a4b"),
    "Solar Pro 4": ("Solar Pro 4", "solar-pro-4"),
    "Mistral Medium 3.5": ("Mistral Medium 3.5", "mistral-medium-3-5"),
    "GPT-5.4 mini": ("GPT-5.4 mini (High)", "gpt-5-4-mini"),
    "GPT-5.4 nano": ("GPT-5.4 nano (High)", "gpt-5-4-nano"),
    "Mistral Large 4": ("Mistral Large 4", "mistral-large-4"),
    "Grok 4.7": ("Grok 4.7 (xHigh)", "grok-4-7"),
    "GPT-6 Astra": ("GPT-6 Astra (Max)", "gpt-6-astra"),
    "Gemini 3.7 Flash": ("Gemini 3.7 Flash (High)", "gemini-3-7-flash"),
    "Gemini 3.6 Flash": ("Gemini 3.6 Flash (High)", "gemini-3-6-flash"),
    "Claude Opus 4.7": ("Claude Opus 4.7", "claude-opus-4-7"),
    "GPT-5.5 High": ("GPT-5.5 (High)", "gpt-5-5-high"),
    "Claude Opus 4.8": ("Claude Opus 4.8", "claude-opus-4-8"),
    "Gemini 3.5 Flash": ("Gemini 3.5 Flash (High)", "gemini-3-5-flash"),
    "Gemini 3.1 Pro Preview": ("Gemini 3.1 Pro Preview", "gemini-3-1-pro-preview"),
    "GPT-5.4 High": ("GPT-5.4 (High)", "gpt-5-4"),
    "Claude Opus 4.6": ("Claude Opus 4.6", "claude-opus-4-6"),
    "GLM-5.2": ("GLM-5.2 (Max)", "glm-5-2"),
    "GPT-5.5": ("GPT-5.5", "gpt-5-5"),
    "Claude Sonnet 4.6": ("Claude Sonnet 4.6", "claude-sonnet-4-6"),
    "GPT-5.5 Instant": ("GPT-5.5 Instant", "gpt-5-5-instant-06-26"),
    "Gemini 3 Pro": ("Gemini 3 Pro", "gemini-3-pro"),
    "Qwen3.7 Max": ("Qwen3.7-Max-Preview", "qwen3-7-max"),
    "Gemini 3 Flash": ("Gemini 3 Flash", "gemini-3-flash"),
    "GPT-5.2": ("GPT-5.2", "gpt-5-2"),
    "Muse Spark": ("Muse Spark", "muse-spark"),
    "MiMo V2.5 Pro": ("MiMo-V2.5-Pro", "mimo-v2-5-pro"),
    "GLM-5.1": ("GLM-5.1", "glm-5-1"),
    "DeepSeek V4 Pro 0813": ("DeepSeek-V4-Pro (High, 20260813)", "deepseek-v4-pro"),
    "GPT-5.4": ("GPT-5.4", "gpt-5-4"),
    "Grok 4.6": ("Grok 4.6 (xHigh)", "grok-4-6"),
    "Grok 4.20": ("Grok 4.20 Beta 1", "grok-4-20"),
    "Kimi K2.7 Code": (None, "kimi-k2-7-code"),
    "Kimi K2.6": ("Kimi K2.6", "kimi-k2-6"),
    "DeepSeek V4 Flash 0731": ("DeepSeek-V4-Flash-20260731", "deepseek-v4-flash-0731"),
    "MiMo V2 Pro": ("MiMo-V2-Pro", "mimo-v2-pro"),
    "Qwen3.6 Max": ("Qwen3.6-Max-Preview", "qwen3-6-max"),
    "MiMo V2.5": ("MiMo-V2.5", "mimo-v2-5-pro"),
    "GLM-5": ("GLM-5", "glm-5"),
    "GPT-5.1 High": ("GPT-5.1 (High)", "gpt-5-1"),
    "Qwen3.6 Plus": ("Qwen3.6-Plus", "qwen3-6-plus"),
    "Grok 4.3": ("Grok 4.3", "grok-4-3"),
    "Grok 4.1": ("Grok 4.1", "grok-4"),
    "Kimi K2.5": ("Kimi K2.5 (Thinking)", "kimi-k2-5"),
    "Gemini 2.5 Pro": ("Gemini 2.5 Pro", "gemini-2-5-pro"),
    "GPT-5": ("GPT-5 (High)", "gpt-5"),
    "MiniMax M2.7": ("MiniMax-M2.7", "minimax-m2-7"),
    "GLM-4.7": ("GLM-4.7", "glm-4-7"),
    "Qwen3.5-397B": ("Qwen3.5-397B-A17B", "qwen3-5-397b-a17b"),
    "o3": ("o3 (2025-04-16)", "o3"),
    "Kimi K2 Thinking": ("Kimi K2 Thinking Turbo", "kimi-k2-thinking"),
    "Grok 4 Fast": ("Grok 4 Fast (Reasoning)", "grok-4-fast"),
    "Qwen3.5-122B": ("Qwen3.5-122B-A10B", "qwen3-5-122b-a10b"),
    "Qwen3.5-27B": ("Qwen3.5-27B", "qwen3-5-27b"),
    "DeepSeek V3.2": ("DeepSeek-V3.2", "deepseek-v3-2"),
    "MiniMax M2.5": ("MiniMax-M2.5", "minimax-m2-5"),
    "GPT-5 mini": ("GPT-5 mini (High)", "gpt-5-mini"),
    "Qwen3 Max": ("Qwen3-Max (2025-09-23)", "qwen3-max"),
    "GLM-4.6": ("GLM-4.6", "glm-4-6"),
    "DeepSeek V3.1": ("DeepSeek-V3.1", "deepseek-v3-1"),
    "Qwen3.5-35B": ("Qwen3.5-35B-A3B", "qwen3-5-35b-a3b"),
    "GLM-4.5": ("GLM-4.5", "glm-4-5-air"),
    "GPT-4o": ("ChatGPT-4o Latest (20250326)", "gpt-4o"),
    "GPT-4.1": ("GPT-4.1 (2025-04-14)", "gpt-4-1"),
    "Step 3.5 Flash": ("Step-3.5-Flash", "step-3-5-flash"),
    "Gemini 2.5 Flash": ("Gemini 2.5 Flash", "gemini-2-5-flash"),
    "o1": ("o1 (2024-12-17)", "o1"),
    "Kimi K2": ("Kimi K2 Preview (0711)", "kimi-k2"),
    "Mistral Large 3": ("Mistral Large 3", "mistral-large-3"),
    "Grok 3": ("Grok 3 Preview (02-24)", "grok-3"),
    "Claude Haiku 4.5": ("Claude Haiku 4.5 (20251001)", "claude-3-5-haiku"),
    "DeepSeek R1": ("DeepSeek-R1", "deepseek-r1"),
    "DeepSeek V3": ("DeepSeek-V3", "deepseek-v3"),
    "Qwen3-235B": ("Qwen3-235B-A22B", "qwen3-235b-a22b-instruct-2507"),
    "Claude Fable 5": ("Claude Fable 5 (High)", "claude-fable-5"),
    "gpt-oss-120b": ("gpt-oss-120b", "gpt-oss-120b"),
    "Gemini 4 Neon": ("Gemini 4 Neon (xHigh)", "gemini-4-neon"),
    "Gemini 4 Hydrogen": ("Gemini 4 Hydrogen (xHigh)", "gemini-4-hydrogen"),
    "GPT-5.6 Sol High": ("GPT-5.6 Sol (xHigh)", "gpt-5-6-sol"),
    "Kimi K3": ("Kimi K3 (Max)", "kimi-k3"),
    "Kimi K3.1 Pro": ("Kimi K3.1 Pro (Max)", "kimi-k3-1-pro"),
    "Kimi K3.2 Flash": ("Kimi K3.2 Flash (Max)", "kimi-k3-2-flash"),
    "Muse Wonder": ("Muse Wonder (Max)", "muse-wonder"),
    "Gemini 4 Argon": ("Gemini 4 Argon (High)", "gemini-4-argon"),
    "Step 5": ("Step 5", "step-5"),
    "Muse Ember": ("Muse Ember 1.0 (Max)", "muse-ember"),
    "Step 5 Preview": ("Step 5 Preview", "step-5-preview"),
    "GPT-6.1 Sol": ("GPT-6.1 Sol (Max)", "gpt-6-1-sol"),
    "Claude Sonnet 5.5": ("Claude Sonnet 5.5 (Max)", "claude-sonnet-5-5"),
    "Claude Sonnet 5.6": ("Claude Sonnet 5.6", "claude-sonnet-5-6"),
    "Claude Fable 5.2": ("Claude Fable 5.2 (Max)", "claude-fable-5-2"),
    "GPT-6.1 Terra": ("GPT-6.1 Terra (Max)", "gpt-6-1-terra"),
    "GPT-6.2 Astra": ("GPT-6.2 Astra (Max)", "gpt-6-2-astra"),
    "GPT-6.2 Sol": ("GPT-6.2 Sol (Max)", "gpt-6-2-sol"),
    "Inkling 2 Mini": ("Inkling 2 Mini", "inkling-2-mini"),
    "Inkling 2 Small": ("Inkling 2 Small", "inkling-2-small"),
}



def mapping_for(m):
    source = m.get("tracking")
    return (source["arena"], source["aa"]) if source else MODEL_MAPPING.get(m["name"])


def arena_releases(models, rows):
    keys = [(obs.release_name(pair[0]), m["build_date"]) for m in models
            if m.get("build_date") and (pair := mapping_for(m)) and pair[0]]
    observed = {obs.release_name(r.get("model") or r.get("name") or r.get("modelKey")) for r in rows}
    return obs.arena_by_release(rows, releases.aliases(keys, observed))


def aa_releases(models, rows):
    keys = [(pair[1], m["build_date"]) for m in models
            if m.get("build_date") and (pair := mapping_for(m)) and pair[1]]
    observed = {key for r in rows if (key := obs.aa_identity(r))}
    return obs.aa_by_release(rows, releases.aliases(keys, observed))


def load_doc() -> dict:
    with open_text(MODELS_JSON) as f:
        return json.load(f)


def save_doc(doc: dict) -> None:
    if doc.get("formula") != "v6" or not prepare(doc):
        raise ValueError("Refusing invalid or empty v6 snapshot")
    doc["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open_text(MODELS_JSON, "w") as f:
        json.dump(doc, f, indent=2, ensure_ascii=False)
        f.write("\n")


def update_leaderboard_fields(
    models: list[dict], arena_data, aa_data, arena_history: dict | None = None
) -> list[str]:
    """Refresh Arena ratings and AI Index values from the live boards.

    A model missing from the latest Arena board keeps its rating only if the
    full history still has one; the date it was last published is recorded so
    the row can say how old it is. Nothing is invented when the history has no
    record either.
    """
    from datetime import date as _date

    arena_map = arena_releases(models, arena_data)
    aa_map = aa_releases(models, aa_data or [])
    changes = []
    for m in models:
        name = m["name"]
        mapping = mapping_for(m)
        if not mapping:
            # No mapping: leave whatever score the row already carries.
            continue
        arena_key, aa_slug = mapping
        arena_row = arena_map.get(obs.release_name(arena_key)) if arena_key else None
        if arena_row and arena_row.get("rating") is not None:
            new_rating = float(arena_row["rating"])
            old = m.get("arena")
            if old is None or abs(new_rating - float(old)) > 0.01:
                changes.append(f"  {name}: Arena {old} -> {new_rating:.2f}")
            m["arena_source"] = "agent_capability"
            configs = arena_row["arena_variants"]
            m["arena_config"] = next(iter(configs)) if len(configs) == 1 else obs.release_name(arena_key)
            if len(configs) > 1:
                m["arena_variants"] = configs
            else:
                m.pop("arena_variants", None)
            m["board_missing"] = [b for b in m.get("board_missing", []) if b != "arena"]
            m["arena"] = new_rating
            m["arena_publish_date"] = str(arena_row.get("publish_date") or "")[:10] or None
            m.pop("arena_carried_over", None)
        elif arena_history and arena_key in arena_history:
            # Dropped from the latest board: fall back to the last rating Arena
            # actually published for this model.
            rec = arena_history[arena_key]
            days = (_date.today() - rec["publish_date"]).days
            old = m.get("arena")
            if old is None or abs(rec["rating"] - float(old)) > 0.01:
                changes.append(
                    f"  {name}: Arena {old} -> {rec['rating']:.2f} "
                    f"(last published {rec['publish_date']}, {days}d ago)"
                )
            m["arena_source"] = "agent_capability"
            m.pop("arena_variants", None)
            m["arena"] = rec["rating"]
            m["arena_publish_date"] = str(rec["publish_date"])
            m["arena_carried_over"] = True
            m["arena_age_days"] = days
        # Absent from a fresh board: keep the last known rating untouched.
        entry = aa_map.get(aa_slug)
        if entry and not (entry.get("aa_source") == "model_page" and m.get("aa_variants")):
            old = m.get("ai_index")
            new_ii = float(entry["intelligence_index"])
            effort = entry.get("aa_effort") or "default"
            # Keep finer precision only on a comparable, single observation.
            if (v6.valid(old) and not m.get("ai_index_imputed") and not entry.get("aa_variants")
                    and not m.get("aa_variants") and m.get("aa_effort", effort) == effort
                    and new_ii.is_integer() and not float(old).is_integer() and abs(old-new_ii) <= 1):
                new_ii = old
            if old != new_ii:
                changes.append(f"  {name}: AI Index {old} -> {new_ii:.4f}")
            page_slug = entry.get("aa_page_slug") or obs.aa_base(entry.get("slug")) or aa_slug
            m.update(ai_index=new_ii, aa_effort=effort, aa_slug=page_slug,
                     aa_source=entry.get("aa_source") or "leaderboard",
                     aa_checked=_date.today().isoformat())
            m["board_missing"] = [b for b in m.get("board_missing", []) if b != "aa"]
            for key in ("ai_index_imputed", "ai_index_neighbours", "aa_variants", "aa_task_variants", "aa_cost_per_task_usd"):
                m.pop(key, None)
            if entry.get("aa_variants"):
                m["aa_variants"] = entry["aa_variants"]
                m["aa_task_variants"] = entry.get("aa_task_variants", {})
            if v6.valid(entry.get(obs.COST)):
                m["aa_cost_per_task_usd"] = float(entry[obs.COST])
            release_date = AA_LIVE_RELEASES.get(aa_slug)
            if release_date and not m.get("build_date"):
                m["released"] = release_date
    return changes


def should_auto_refresh_price(m: dict) -> bool:
    """
    Skip manual / deprecated / redirected legacy models.
    auto_price=False or price_source=manual freezes official list prices.
    Missing openrouter_id also skips.
    """
    if m.get("auto_price") is False:
        return False
    if str(m.get("price_source") or "").lower() == "manual":
        return False
    if m.get("deprecated") is True:
        return False
    oid = m.get("openrouter_id")
    if not oid:
        return False
    return True


def openrouter_modality_map(or_models: list[dict]) -> dict[str, list[str]]:
    """model id -> its input modalities, per OpenRouter's architecture block."""
    out: dict[str, list[str]] = {}
    for m in or_models:
        mid = m.get("id")
        if not mid:
            continue
        arch = m.get("architecture") or {}
        mods = arch.get("input_modalities")
        if isinstance(mods, list) and mods:
            out[mid] = [str(x) for x in mods]
    return out


def sync_multi_from_openrouter(models: list[dict], or_models: list[dict]) -> list[str]:
    """Recompute every row's multimodal tag from its modality coverage.

    Models with no OpenRouter listing keep their current tag (they simply have no
    modality data to derive from).
    """
    mmap = openrouter_modality_map(or_models)
    entries = {r.get("id"): r for r in or_models}
    changes = []
    for m in models:
        oid = m.get("openrouter_id")
        mods = mmap.get(oid) if oid else None
        if not mods or not releases.price_matches(m, entries.get(oid)):
            continue
        want = modalities_to_multi(mods)
        if m.get("multi") != want:
            changes.append(f"  {m['name']}: multi {m.get('multi')} -> {want} "
                           f"({','.join(sorted(set(mods) & set(MULTI_MODALITIES))) or 'text only'})")
            m["multi"] = want
        m["modalities"] = sorted(mods)
    return changes


def refresh_prices_from_openrouter(
    models: list[dict], api_key: str | None = None, cache: dict | None = None
) -> list[str]:
    """Refresh prices. `cache` receives the raw OpenRouter payload so the
    modality pass can reuse it instead of fetching twice."""
    try:
        or_models = fetch_openrouter_models(api_key)
    except Exception as e:
        print(f"  OpenRouter fetch failed — keeping existing prices: {type(e).__name__}")
        return []
    return apply_openrouter_prices(models, or_models, cache)


def stage_builds(models, catalog):
    """Track a newer dated ID only within a known, explicitly priced product."""
    parents = {}
    known = {m.get("openrouter_id") for m in models}
    used_ids = {m["id"] for m in models}
    for m in models:
        oid = m.get("openrouter_id")
        if not oid or not v6.priced(m) or not mapping_for(m) or not m.get("released"):
            continue
        base = releases.split_stamp(oid)[0] if m.get("build_date") else oid
        if base not in parents or releases.priority(m) > releases.priority(parents[base]):
            parents[base] = m
    fresh = []
    used_names = {m["name"] for m in models}
    for item in catalog:
        oid = item.get("id") or ""
        day = releases.catalog_date(item)
        stem, suffix = releases.split_stamp(oid)
        parent = parents.get(stem)
        if (not day or not parent or oid in known or day <= parent["released"]
                or oid.startswith("~") or ":" in oid or day > datetime.now(timezone.utc).date().isoformat()):
            continue
        if not v6.usable_price(openrouter_price_map([item]).get(oid)):
            continue
        arena, aa = mapping_for(parent)
        if not arena or not aa:
            continue
        stamp = day.replace("-", "")
        key = re.sub("[^a-z0-9]+", "-", stem.split("/")[-1]) + "-" + stamp
        name = releases.product(parent) + " " + suffix
        if key in used_ids or name in used_names:
            continue
        used_ids.add(key)
        used_names.add(name)
        arena_stem = releases.split_stamp(obs.release_name(arena))[0]
        aa_stem = releases.split_stamp(aa)[0]
        # No benchmark, pricing, modality or coding values are inherited.
        fresh.append(dict(id=key, name=name,
                          vendor=parent["vendor"], region=parent.get("region"),
                          release_family=releases.family(parent), released=day, build_date=day,
                          url="https://openrouter.ai/" + oid, openrouter_id=oid, auto_price=True,
                          tracking=dict(arena=arena_stem + "-" + stamp, aa=aa_stem + "-" + suffix),
                          board_missing=["aa", "arena"], status="candidate"))
    return fresh


def apply_openrouter_prices(models, or_models, cache=None):
    pmap = openrouter_price_map(or_models)
    if sum(v6.usable_price(p) for p in pmap.values()) < MIN_OPENROUTER_MODELS:
        print("  OpenRouter catalog incomplete — skip price update")
        return []
    if cache is not None:
        cache["or_models"] = or_models
        if cache.get("discover_builds"):
            models.extend(stage_builds(models, or_models))
    entries = {r.get("id"): r for r in or_models}
    changes = []
    skipped = missing = 0
    for m in models:
        if not should_auto_refresh_price(m):
            skipped += 1
            continue
        oid = m["openrouter_id"]
        src = pmap.get(oid)
        if not v6.usable_price(src) or not releases.price_matches(m, entries.get(oid)):
            if (m.get("price_source") == "openrouter" and v6.usable_price(m.get("price"))
                    and (m.get("price_checked") or m.get("price_snapshot"))):
                m["price_status"] = "historical"
            missing += 1
            continue
        m["price_status"] = "current"
        m["price_checked"] = datetime.now(timezone.utc).date().isoformat()
        price = m.setdefault("price", {"currency": "USD"})
        price["currency"] = "USD"
        before = (
            price.get("input"),
            price.get("output"),
            price.get("cache_read"),
            price.get("cache_write"),
        )
        price["input"] = src["input"] if src["input"] is not None else -1
        price["output"] = src["output"] if src["output"] is not None else -1
        price["cache_read"] = src["cache_read"] if src["cache_read"] is not None else -1
        price["cache_write"] = src["cache_write"] if src["cache_write"] is not None else -1
        m["price_source"] = "openrouter"
        m["auto_price"] = True
        after = (
            price.get("input"),
            price.get("output"),
            price.get("cache_read"),
            price.get("cache_write"),
        )
        if before != after:
            changes.append(f"  {m['name']}: price refreshed via {oid}")
    print(f"  OpenRouter: updated {len(changes)}, skipped frozen/manual {skipped}, missing id {missing}")
    return changes


_aa_base_slug = obs.aa_base


def supplement_aa(models, rows):
    """A model outside the default table may still have a measured index."""
    from concurrent.futures import ThreadPoolExecutor
    measured = aa_releases(models, rows)
    targets = {pair[1] for m in models if v6.priced(m) and not m.get("aa_variants") and (pair := mapping_for(m))}
    def fetch(slug):
        try:
            url = "https://artificialanalysis.ai/models/" + slug
            req = urllib.request.Request(url, headers=AA_FETCH_HEADERS)
            with urllib.request.urlopen(req, timeout=10) as response:
                if response.geturl().rstrip("/") != url:
                    return None
                page = response.read().decode("utf-8", "replace")
            return obs.parse_detail(page, slug)
        except (OSError, ValueError):
            return None

    missing = targets - set(measured) - {None}
    if any(releases.split_stamp(slug)[0] == obs.FLASH_PAGE for slug in missing):
        missing.add(obs.FLASH_PAGE)
    with ThreadPoolExecutor(max_workers=3) as pool:
        pages = [item for item in pool.map(fetch, sorted(missing)) if item]
    for key, item in aa_releases(models, pages).items():
        if key in targets:
            measured.setdefault(key, item)
    return list(measured.values())


def arena_expired(m: dict, max_age_days: int = ARENA_STALE_DAYS) -> bool:
    """True when this row's Arena rating came from history and is older than the
    freshness window, so it should not be compared with the current board."""
    if not m.get("arena_carried_over"):
        return False
    age = m.get("arena_age_days")
    if age is None:
        return False
    return age > max_age_days


def model_status(m: dict) -> str:
    if not v6.eligible(m):
        return "candidate"
    return "prior_aa" if "aa" in m.get("board_missing", []) else "verified"


def recalculate_scores(models):
    return v6.rank(models, percentile_scores, effective_price_usd)


def prepare(doc):
    doc["models"] = [m for m in doc["models"] if v6.priced(m)]
    winners = releases.select(doc["models"], v6.eligible)
    previous = doc.get("scores", {})
    for m in doc["models"]:
        key = m["release_family"] = releases.family(m)
        winner = winners.get(key)
        m["status"] = model_status(m)
        if winner is not m:
            if winner and releases.priority(m) < releases.priority(winner):
                m["status"] = "history"
            if m["id"] in previous:
                # Preserve the *published* normalized total in its original cohort.
                old = previous[m["id"]]
                m["last_ranked"] = dict(total=old["total"], as_of=doc.get("updated_at"),
                                        rank=old["_rank"] + 1)
        else:
            m.pop("last_ranked", None)
    ranked = recalculate_scores(doc["models"])
    if len({m["id"] for m in doc["models"]}) != len(doc["models"]):
        raise ValueError("Duplicate model id")
    doc["scores"] = {m["id"]: {k:m[k] for k in (*v6.WEIGHTS, "total", "_rank",
                     "effective_price_usd", "coding_index")} for m in ranked}
    return ranked


def refresh_coding(models):
    """Read the main chart first. Fall back to exact public summaries on failure."""
    from html import unescape
    try:
        rows = aa_coding.fetch_chart()
        count = aa_coding.apply_chart(models, rows)
        print(f"AA Coding Agent: matched {count} models from {len(rows)} configurations")
        return
    except Exception as exc:
        # Browser failures can contain a lengthy browser launch log.
        print(f"AA Coding Agent chart unavailable ({type(exc).__name__}). "
              "Check Playwright and Chromium. Trying tool summaries.")

    pages = {}
    for m in models:
        entry = m.get("coding")
        if not entry or entry.get("variants"):
            continue
        tool = entry.get("tool")
        source = aa_coding.URL + "/" + aa_coding.slug(tool) if tool else entry["source"]
        if not re.fullmatch(r"https://artificialanalysis[.]ai/agents/coding-agents/[a-z0-9-]+", source):
            continue
        if source not in pages:
            pages[source] = ""
            try:
                req = urllib.request.Request(source, headers=AA_FETCH_HEADERS)
                with urllib.request.urlopen(req, timeout=15) as response:
                    page = response.read().decode("utf8", "replace")
                plain = " ".join(unescape(re.sub(r"<[^>]+>", " ", page)).split())
                if entry.get("version") and f"Coding Agent Index v{aa_coding.VERSION} " not in plain:
                    continue
                pages[source] = plain
            except (OSError, ValueError):
                continue
        pattern = re.escape(entry["label"]) + r" scores (\d+(?:\.\d+)?) on the Artificial Analysis Coding Agent Index"
        match = re.search(pattern, pages[source])
        if match and 0 <= float(match[1]) <= 100:
            entry.update(score=float(match[1]), checked=datetime.now(timezone.utc).date().isoformat())


def export_legacy(scored: list[dict]) -> None:
    legacy = []
    for m in scored:
        legacy.append(
            {
                "name": m["name"],
                "vendor": m["vendor"],
                "r": m.get("region") or m.get("r"),
                "arena": m["arena"],
                "ai_index": m["ai_index"],
                "eco": m.get("eco", 0),
                "po": (m.get("price") or {}).get("output", -1),
                "price_input": (m.get("price") or {}).get("input", -1),
                "price_output": (m.get("price") or {}).get("output", -1),
                "price_cache_read": (m.get("price") or {}).get("cache_read", -1),
                "price_cache_write": (m.get("price") or {}).get("cache_write", -1),
                "price_currency": (m.get("price") or {}).get("currency", "USD"),
                "multi": m.get("multi", 0),
                "note": m.get("note", ""),
                "url": m.get("url", ""),
                "openrouter_id": m.get("openrouter_id"),
                "price_status": m.get("price_status"),
                "status": m["status"],
                "sArena": m["sArena"],
                "sCoding": m["sCoding"], "sTask": m["sTask"],
                "sAI": m["sAI"],
                "sPrice": m["sPrice"],
                "sMulti": m["sMulti"],
                "sEco": m.get("sEco", 0),
                "total": m["total"],
            }
        )
    with open_text(LEGACY_JSON, "w") as f:
        json.dump(legacy, f, indent=2, ensure_ascii=False)
        f.write("\n")


def update_subheader(html_content: str, num_models: int) -> str:
    month_year = datetime.now().strftime("%B %Y")
    pattern = r'<p class="sub">.*?</p>'
    replacement = f'<p class="sub">Multi-Dimension Weighted Evaluation · {month_year} · {num_models} Models · data/models.json</p>'
    return re.sub(pattern, replacement, html_content)


def git_commit_push(message: str) -> bool:
    subprocess.run(["git", "add", "--", MODELS_JSON, LEGACY_JSON, INDEX_HTML, "last_check.txt"], cwd=REPO, check=True)
    result = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=REPO)
    if result.returncode == 0:
        print("No changes to commit.")
        return False
    subprocess.run(["git", "commit", "-m", message], cwd=REPO, check=True)
    # LLMRANK_NO_PUSH=1 commits locally but never pushes, so a dry run can
    # inspect the outcome without touching origin.
    if os.environ.get("LLMRANK_NO_PUSH") == "1":
        print("LLMRANK_NO_PUSH=1 - committed locally, not pushed.")
        return True
    subprocess.run(["git", "push"], cwd=REPO, check=True)
    return True


def main():
    today = datetime.now().strftime("%Y-%m-%d")
    print(f"=== LLM Ranking Update: {today} ===\n")

    doc = load_doc()
    models = doc["models"]
    print(f"Loaded {len(models)} models from data/models.json")

    # Load on-disk leaderboard caches as fallback (never invent data).
    arena_data, aa_data = [], []
    if os.path.exists(ARENA_JSON):
        with open_text(ARENA_JSON) as f:
            arena_data = json.load(f)
    if os.path.exists(AA_JSON):
        with open_text(AA_JSON) as f:
            aa_data = json.load(f)

    print("\n1. Fetching Arena ratings...")
    new_arena = fetch_arena_leaderboard()
    arena_fresh = bool(new_arena and ARENA_FETCHED_LIVE)
    previous = max((m.get("arena_publish_date") or "" for m in models), default="")
    if new_arena and max(r["publish_date"] for r in new_arena) < previous:
        print("Refusing older Agent Capability snapshot")
        new_arena, arena_fresh = None, False
    if arena_fresh:
        arena_data = new_arena
        with open_text(ARENA_JSON, "w") as f:
            json.dump(arena_data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        print(f"  Cache rewritten: {len(arena_data)} entries")
    else:
        print("  Fetch failed/incomplete — will NOT patch Arena fields from stale/partial data")

    print("\n2. Fetching AI Index...")
    new_aa = fetch_aa_intelligence()
    aa_fresh = bool(new_aa and AA_FETCHED_LIVE)
    if new_aa:
        aa_data = new_aa
        if aa_fresh:
            with open_text(AA_JSON, "w") as f:
                json.dump(aa_data, f, indent=2, ensure_ascii=False)
                f.write("\n")
            print(f"  Refreshed AA cache: {len(aa_data)} models")
        else:
            print(f"  Using AA snapshot fallback: {len(aa_data)} models (not written as fresh)")
    else:
        print("  No AA update")

    print("\n3. Checking OpenRouter prices and dated releases...")
    or_cache = {"discover_builds": True}
    pchanges = refresh_prices_from_openrouter(models, cache=or_cache)
    if pchanges:
        for c in pchanges[:20]:
            print(c)
        if len(pchanges) > 20:
            print(f"  ... +{len(pchanges)-20} more")
    else:
        print("  No price changes / fetch skipped")

    print("\n3b. Recomputing multimodal tiers from modality coverage...")
    if or_cache.get("or_models"):
        mchanges = sync_multi_from_openrouter(models, or_cache["or_models"])
        if mchanges:
            print(f"  Updated {len(mchanges)} model(s):")
            for c in mchanges:
                print(c)
        else:
            print("  All tiers already match modality coverage")
    else:
        print("  Skipped (no OpenRouter payload)")

    print("\n4. Updating leaderboard fields...")
    # A model missing from a fresh fetch KEEPS its last known score (the owner's
    # rule: stay listed, carry the old value forward). Only a genuinely new
    # observation overwrites a field; nothing is ever nulled out by absence.
    apply_arena = arena_data if arena_fresh else []
    apply_aa = supplement_aa(models, aa_data) if aa_fresh else []
    if not arena_fresh:
        print("  Skipping Arena field writes (fetch not fresh)")
    if not aa_fresh:
        print("  Skipping AI Index field writes (no trusted remote refresh)")
    # Only pull the 60 MB history when a listed model has actually dropped off the
    # latest board — otherwise there is nothing to carry forward.
    arena_history: dict = {}
    if arena_fresh:
        live_names = set(arena_releases(models, apply_arena))
        dropped = []
        for model in models:
            mapping = mapping_for(model)
            key = mapping[0] if mapping else None
            if key and model.get("arena") is not None and obs.release_name(key) not in live_names:
                dropped.append(model.get("name"))
        if dropped:
            print(f"  {len(dropped)} model(s) missing from latest Arena board — "
                  f"checking history for their last published rating")
            arena_history = fetch_arena_history()
    changes = update_leaderboard_fields(models, apply_arena, apply_aa, arena_history)
    live_arena_keys = set(arena_releases(models, apply_arena))
    live_aa_slugs = set(aa_releases(models, apply_aa))
    missing_arena, missing_aa = [], []
    for model in models:
        mapping = mapping_for(model)
        arena_key, aa_slug = mapping if mapping else (None, None)
        gone = [b for b in model.get("board_missing", []) if (b == "aa" and not aa_fresh) or (b == "arena" and not arena_fresh)]
        if arena_fresh and arena_key and obs.release_name(arena_key) not in live_arena_keys:
            missing_arena.append(model.get("name"))
            gone.append("arena")
        if aa_fresh and aa_slug and aa_slug not in live_aa_slugs:
            missing_aa.append(model.get("name"))
            gone.append("aa")

        model["board_missing"] = sorted(gone)
    if missing_arena:
        print(f"  Not on current Arena board ({len(missing_arena)}) — keeping last known rating:")
        for name in missing_arena:
            print(f"    {name}")
    if missing_aa:
        print(f"  Not on current AI Index ({len(missing_aa)}) — keeping last known index:")
        for name in missing_aa:
            print(f"    {name}")
    if changes:
        for c in changes:
            print(c)
    else:
        print("  No leaderboard field changes")

    print("\n5. Recalculating scores from models.json...")
    refresh_coding(models)
    scored = prepare(doc)
    for m in scored[:10]:
        print(m["name"], m["total"])

    print("\n6. Saving...")
    save_doc(doc)
    export_legacy(scored)
    print(f"  Saved {MODELS_JSON}")
    print(f"  Saved legacy {LEGACY_JSON}")

    with open_text(INDEX_HTML) as f:
        html = f.read()
    html = update_subheader(html, len(scored))
    with open_text(INDEX_HTML, "w") as f:
        f.write(html)
    print(f"  Updated subheader in {INDEX_HTML}")

    with open_text(os.path.join(REPO, "last_check.txt"), "w") as f:
        f.write(datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ\n"))

    print("\n7. Git push...")
    pushed = git_commit_push(f"update: models.json source + price reaudit {today}")
    if not pushed:
        print("  No changes")
    elif os.environ.get("LLMRANK_NO_PUSH") == "1":
        print("  Committed locally (not pushed)")
    else:
        print("  Pushed")

    top3 = scored[:3]
    summary = f"[LLMrank] rankings updated ({today}): "
    summary += " | ".join([f"#{i+1} {m['name']}({m['total']})" for i, m in enumerate(top3)])
    if not arena_fresh:
        summary += " | Arena fetch skipped"
    if not aa_fresh:
        summary += " | AI Index fetch skipped"
    print(f"\n{summary}")
    return summary


if __name__ == "__main__":
    main()

