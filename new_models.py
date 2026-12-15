#!/usr/bin/env python3
"""Detect models that NEWLY appear on BOTH leaderboards at once.

Report exact release matches with Arena, AA and a complete OpenRouter price.
This command only prints a proposal.

Usage (from the repo root):

    python3 new_models.py                 # human-readable report
    python3 new_models.py --json          # machine-readable proposal
    python3 new_models.py --json -o out.json

Exit codes: 0 = ran fine (candidates may or may not exist), 1 = a data source
failed and no conclusion can be drawn.

On exit 0 with candidates, the caller decides whether to add them. Adding means:
pick a display name, add both a `MODEL_MAPPING` entry and a `models.json` row
(see --json output for the exact arena/ai_index values to carry over).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata

import update_rankings as u
import releases

from measurements import aa_base as _base_slug, release_name

# Families the owner keeps off the ranking even when both boards list them.
# Matched against the normalized candidate name.
EXCLUDED_PATTERNS = ("granite",)

# Vendor noise that differs between the two boards ("-it", "-instruct").
_NAME_NOISE = re.compile(
    r"(-it|-instruct|:\s*free|\bfree\b)$"
)


def _normalize_name(name: str) -> str:
    """Loose key for matching a display name across boards."""
    s = unicodedata.normalize("NFKD", str(name)).lower().strip()
    s = s.replace("&", " and ")
    s = release_name(s)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    while True:
        stripped = _NAME_NOISE.sub("", s)
        if stripped == s:
            break
        s = stripped
    return s


def collect_arena() -> dict[str, dict]:
    """model-key -> {name, rating} for the current Arena Agent Capability overall board."""
    rows = u.fetch_arena_leaderboard()
    if not rows:
        raise RuntimeError(
            "Arena board unavailable (HF snapshot fetch/validation failed)"
        )
    return {_normalize_name(name): dict(row, name=name)
            for name, row in u.obs.arena_by_release(rows).items()}


def collect_aa() -> dict[str, dict]:
    """base-slug -> {name, ai_index, best_slug} for the AA index.

    Only a *live* fetch counts; a stale on-disk snapshot must not be used to
    argue that something is on the board today.
    """
    rows = u.fetch_aa_intelligence()
    if not rows or not u.AA_FETCHED_LIVE:
        raise RuntimeError(
            "AI Index unavailable (no trusted live refresh; local cache is not evidence)"
        )
    return {name: {"name": row.get("model") or name, "ai_index": row["intelligence_index"],
                   "best_slug": name}
            for name, row in u.obs.aa_by_release(rows).items()}


def _aliases(model: dict) -> set[str]:
    """Every normalized key under which an existing model may appear."""
    keys = set()
    for field in ("name", "id", "slug", "openrouter_id"):
        val = model.get(field)
        if not val:
            continue
        val = str(val).split("/")[-1]        # openrouter_id: vendor/model
        keys.add(_normalize_name(val))
        keys.add(_normalize_name(_base_slug(val)))
    mapping = u.mapping_for(model)
    if mapping:
        arena_key, aa_slug = mapping
        if arena_key:
            keys.add(_normalize_name(arena_key))
        if aa_slug:
            keys.add(_normalize_name(_base_slug(str(aa_slug))))
    return {k for k in keys if k}


def find_candidates(models: list[dict]) -> list[dict]:
    """Models on both boards that the ranking does not carry yet."""
    arena = collect_arena()
    aa = collect_aa()

    known: set[str] = set()
    for m in models:
        known |= _aliases(m)
    # An old mapping can become eligible again after an exact listing returns.
    catalog = u.fetch_openrouter_models()
    prices = u.openrouter_price_map(catalog)
    dates = releases.DateKeys([*arena, *aa, *known])
    ids = {}
    for entry in catalog:
        oid = entry.get("id", "")
        if not u.v6.usable_price(prices.get(oid)) or oid.startswith("~"):
            continue
        if ":" in oid and not oid.endswith(":free"):
            continue
        key = _normalize_name(oid.split("/")[-1])
        if releases.split_stamp(key)[1] and entry.get("canonical_slug"):
            day = releases.catalog_date(entry)
            if not day:
                continue
            dates.add(key, day)
        ids.setdefault(key, []).append(oid)
    known = {dates.key(k) for k in known}

    def unique(rows):
        # Ambiguous year or multiple source IDs for one build require review.
        out = {}
        for key, row in rows.items():
            resolved = dates.key(key)
            if resolved:
                out[resolved] = row if resolved not in out else None
        return out

    arena, aa, ids = unique(arena), unique(aa), unique(ids)
    found = []
    for key, a_row in arena.items():
        if not a_row or key in known:
            continue
        if any(p in key for p in EXCLUDED_PATTERNS):
            continue
        aa_row = aa.get(key)
        if not aa_row or not ids.get(key):
            continue
        choices = [oid for oid in ids[key] if ":" not in oid] or ids[key]
        if len(choices) != 1:
            continue
        found.append({
            "suggested_name": a_row["name"],
            "openrouter_id": choices[0],
            "arena": a_row["rating"],
            "arena_source": "agent_capability",
            "arena_config": a_row["name"],
            "arena_publish_date": a_row["publish_date"],
            "ai_index": round(aa_row["ai_index"], 4),
            "arena_org": a_row.get("organization", ""),
            "aa_slug": aa_row["best_slug"],
            "match_key": key,
        })
    found.sort(key=lambda c: c["ai_index"], reverse=True)
    return found


def _release_conflict(own_base: str, aa_base: str) -> bool:
    """True when the AA slug names a *different release* than the ranked row.

    Catches version bumps (row `kimi-k3`, AA `kimi-k3-1-pro`) while accepting
    build/size suffixes (`deepseek-v4-1-flash` vs `...-1017`, `muse-glimmer` vs
    `muse-glimmer-30b`) and vendor alias words (`command-a` vs `command-a-plus`).
    """
    if not aa_base or not own_base or aa_base == own_base:
        return False
    own, a = releases.split_stamp(own_base)
    target, b = releases.split_stamp(aa_base)
    if own == target and a and b:
        return not (a.endswith(b) or b.endswith(a))
    if ("preview" in own_base.split("-")) != ("preview" in aa_base.split("-")):
        return True
    for short, long in ((own_base, aa_base), (aa_base, own_base)):
        if long.startswith(short + "-"):
            extra = long[len(short) + 1:].split("-")
            # "1-pro" is a new release; "1017", "30b", "plus" are the same one.
            return len(extra) >= 2 and extra[0].isdigit() and not extra[0].isalpha()
    return False


def mapping_conflicts(aa: dict[str, dict]) -> list[dict]:
    """Mappings whose AA slug is on the board under a *different* model name.

    A wrong slug both hides a real dual-board candidate (the slug counts as
    already known) and grafts that model's score onto the wrong row, so it is
    reported instead of ignored.
    """
    out = []
    for display, (_arena_key, aa_slug) in u.MODEL_MAPPING.items():
        if not aa_slug:
            continue
        row = aa.get(_base_slug(str(aa_slug)))
        if not row:
            continue
        own_base = _base_slug(_normalize_name(display))
        aa_base = _base_slug(_normalize_name(row.get("name") or ""))
        if _release_conflict(own_base, aa_base):
            out.append({
                "mapped_model": display,
                "aa_slug": str(aa_slug),
                "aa_lists": row.get("name"),
                "ai_index": row.get("ai_index"),
            })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true", help="print a JSON proposal")
    ap.add_argument("-o", "--output", help="write the proposal to this path too")
    args = ap.parse_args()

    doc = u.load_doc()
    models = doc["models"]
    try:
        candidates = find_candidates(models)
    except (OSError, RuntimeError) as e:
        print(f"new_models: {e}", file=sys.stderr)
        return 1

    try:
        conflicts = mapping_conflicts(collect_aa())
    except RuntimeError:
        conflicts = []

    payload = {
        "checked_at": u.datetime.now(u.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tracked_models": len(models),
        "candidates": candidates,
        "mapping_conflicts": conflicts,
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        if not candidates:
            print(f"No new dual-board models (tracked {len(models)}).")
        else:
            print(f"NEW on both boards ({len(candidates)}):")
            for c in candidates:
                print(f"  {c['suggested_name']:32s} Arena={c['arena']:<9} "
                      f"AI={c['ai_index']:<7} slug={c['aa_slug']}")
            print("\nThese are proposals only; add a MODEL_MAPPING entry and a "
                  "models.json row to admit one.")
        if conflicts:
            print(f"\nMAPPING CONFLICTS ({len(conflicts)}) — slug belongs to another model:")
            for c in conflicts:
                print(f"  {c['mapped_model']:28s} -> {c['aa_slug']:22s} "
                      f"but AA lists {c['aa_lists']!r} (AI {c['ai_index']})")
    if args.output:
        with open(args.output, "w") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
            f.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

