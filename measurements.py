"""One raw observation per release and source before any percentile calculation."""
import re
from collections import defaultdict
from html import unescape
from statistics import fmean

from scoring_v6 import valid
from releases import split_stamp


# Never strip release suffixes like Preview, dates, or Qwen4-Max.
EFFORTS = ("non-reasoning", "reasoning", "minimal", "medium", "xhigh", "high",
           "max", "low", "none", "thinking", "persistent", "off")
EFFORT = re.compile(r" \((" + "|".join(EFFORTS) + r")\)$", re.I)
DATED_EFFORT = re.compile(r" \((" + "|".join(EFFORTS) + r"), (20\d{6})\)$", re.I)
COST = "intelligence_index_cost_per_task"


def release_name(name):
    return DATED_EFFORT.sub(r"-\2", EFFORT.sub("", name or ""))


def aa_base(slug):
    slug = str(slug or "")
    if re.fullmatch(r"qwen[\d-]+-max(?:-preview)?|kimi-k2-thinking", slug):
        return slug
    for effort in EFFORTS:
        if slug.endswith("-" + effort):
            return slug[:-len(effort)-1]
    return slug


def arena_by_release(rows, aliases=None):
    groups = defaultdict(dict)
    for row in rows:
        name = row.get("model") or row.get("name") or row.get("modelKey")
        if name and valid(row.get("rating")):
            base = release_name(name)
            key = (aliases or {}).get(base, base)
            if key:
                effort = EFFORT.search(name) or DATED_EFFORT.search(name)
                setting = effort[1].lower() if effort else "default"
                groups[key][setting] = (name, row)
    result = {}
    for base, variants in groups.items():
        samples = dict(variants.values())
        configs = {k: samples[k]["rating"] for k in sorted(samples)}
        result[base] = dict(samples[min(samples)], rating=fmean(configs.values()),
                            arena_variants=configs)
    return result


# AA assigns the undated URL to the latest build. Keep the link distinct
# from the dated identity used by the updater and the discovery report.
FLASH_PAGE = "deepseek-v4-1-flash"


def flash_identity(name):
    label = re.sub(r"[^a-z0-9]+", "-", release_name(name).lower()).strip("-")
    stem, stamp = split_stamp(aa_base(label))
    return f"{stem}-{stamp}" if stem == FLASH_PAGE and stamp else None


def aa_identity(row):
    base = row.get("base_slug") or aa_base(row.get("slug") or row.get("id"))
    if base == FLASH_PAGE:
        return flash_identity(row.get("model") or row.get("name"))
    return base


def aa_by_release(rows, aliases=None):
    """Prefer explicit effort rows to an unlabelled duplicate of the default."""
    groups = defaultdict(dict)
    for row in rows:
        slug = row.get("slug") or row.get("id")
        score = row.get("intelligence_index", row.get("index", row.get("score")))
        if not slug or not valid(score) or score > 100:
            continue
        source = row.get("base_slug") or aa_base(slug)
        effort = row.get("aa_effort") or slug[len(source)+1:] or "default"
        base = aa_identity(row)
        if source == FLASH_PAGE:
            row = dict(row, aa_page_slug=FLASH_PAGE)
            match = EFFORT.search(row.get("model") or row.get("name") or "")
            if effort == "default" and match:
                effort = match[1].casefold()
        base = (aliases or {}).get(base, base)
        if not base:
            continue
        # A previously grouped row retains its original sample and precision.
        groups[base][effort.casefold()] = dict(row, intelligence_index=float(score), base_slug=base)
    result = {}
    for base, variants in groups.items():
        if len(variants) > 1:
            default = variants.pop("default", None)
            if default and all(default["intelligence_index"] != v["intelligence_index"] for v in variants.values()):
                variants["standard"] = default
        keys = sorted(variants)
        item = variants[keys[0]].copy()
        if len(keys) > 1:
            parts = {k: variants[k]["intelligence_index"] for k in keys}
            costs = {k: variants[k][COST] for k in keys if valid(variants[k].get(COST))}
            item.update(slug=base, aa_variants=parts, aa_effort="mean",
                        intelligence_index=fmean(parts.values()))
            item["aa_task_variants"] = costs
            item[COST] = fmean(costs.values()) if costs else None
        else:
            item["aa_effort"] = keys[0]
        result[base] = item
    return result


def parse_detail(page, slug):
    """Read only the named model's summary. Never use a related-model comparison."""
    visible = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", page, flags=re.I | re.S)
    heading = re.search(r"<h1\b[^>]*>(.*?)</h1>", visible, re.I | re.S)
    if not heading:
        return None
    def plain(html):
        return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())
    name = plain(heading[1]).split(":")[0].strip()
    expected = {"qwen3-8-max": "qwen3-8-max-0902"}.get(slug, slug)
    if slug == FLASH_PAGE:
        if not flash_identity(name):
            return None
    elif not name or re.sub("[^a-z0-9]+", "-", name.lower()).strip("-") not in (slug, expected):
        return None
    body = plain(visible[heading.end():])
    match = re.search(r"(?<![\w-])" + re.escape(name) +
                      r"(?: \(([^()]{1,50})\))? scores (\d+(?:\.\d+)?) on the Artificial Analysis Intelligence Index\b", body)
    if not match or float(match[2]) > 100:
        return None
    cost = re.search(r"it costs \$([\d]+(?:\.\d+)?) per task to evaluate " +
                     re.escape(name) + r"(?: \([^()]+\))? on the Intelligence Index", body[match.end():match.end()+1200])
    return dict(slug=slug, model=name, intelligence_index=float(match[2]),
                aa_effort=(match[1] or "default").lower(), aa_source="model_page",
                intelligence_index_cost_per_task=float(cost[1]) if cost else None)
