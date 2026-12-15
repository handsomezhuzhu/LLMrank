"""Formula v6. All displayed scores are derived from the same snapshot."""
import math
from datetime import date

WEIGHTS = dict(sArena=30, sAI=30, sCoding=10, sPrice=10, sTask=5, sMulti=15)


def valid(x):
    return type(x) in (float, int) and math.isfinite(x) and x >= 0


def cost_score(x):
    """USD, log scale between five cents and fifty dollars."""
    if not valid(x):
        return None
    return 100 * (1 - math.log10(min(50, max(.05, x)) / .05) / 3)


def combine(scores):
    present = [(scores[k], w) for k, w in WEIGHTS.items() if valid(scores.get(k))]
    weight = sum(w for _, w in present)
    return round(sum(x*w for x,w in present)/weight, 1) if weight else None


def eligible(m):
    return (m.get("arena_source") == "agent_capability" and valid(m.get("arena"))
            and valid(m.get("ai_index")) and not m.get("ai_index_imputed")
            and not m.get("arena_carried_over") and "arena" not in m.get("board_missing", []))


def coding_score(m):
    item = m.get("coding") or {}
    try:
        age = (date.today() - date.fromisoformat(item["checked"])).days
    except (KeyError, TypeError, ValueError):
        return None
    score = item.get("score")
    return score if 0 <= age <= 30 and valid(score) and score <= 100 else None


def rank(models, percentile, price):
    rows = [m.copy() for m in models if eligible(m)]
    for m in rows:
        m["coding_index"] = coding_score(m)
    for key, out, lo, hi in (("arena","sArena",800,1500), ("ai_index","sAI",0,70),
                             ("coding_index","sCoding",0,70)):
        subset = [m for m in rows if valid(m.get(key))]
        for m, pct in zip(subset, percentile([m[key] for m in subset])):
            absolute = min(1, max(0, (m[key]-lo)/(hi-lo)))
            m[out] = 65*absolute + .35*pct
    for m in rows:
        eff = price(m.get("price"))
        m.update(sPrice=cost_score(eff), sTask=cost_score(m.get("aa_cost_per_task_usd")),
                 effective_price_usd=round(eff, 6) if valid(eff) else None,
                 sMulti=m.get("multi") if m.get("multi") in (50,70,85,95,100) else None)
        m["total"] = combine(m)
        for k in WEIGHTS:
            m[k] = round(m[k],1) if valid(m.get(k)) else None
    rows.sort(key=lambda m: (-m["total"], m["id"]))
    for i,m in enumerate(rows):
        m["_rank"] = rows[i-1]["_rank"] if i and m["total"] == rows[i-1]["total"] else i
    return rows
