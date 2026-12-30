"""Public AA Coding Agent Index. No account, API credentials or router scores."""
from collections import defaultdict
from datetime import date
from statistics import fmean
import re
import releases
from urllib.parse import parse_qs, urlsplit

URL = "https://artificialanalysis.ai/agents/coding-agents"
CHART = "artificial-analysis-coding-agent-index-chart"
VERSION = "2.1"
EFFORT = re.compile(r" \((max|xhigh|high|medium|low|minimal)\)$", re.I)


def slug(label):
    return re.sub("[^a-z0-9]+", "-", label.lower()).strip("-")


def model_key(name):
    # Preserve release numbers, decimal points, suffixes (including Max) and '+'.
    return re.sub(r"[-\s_]+", " ", name.strip().casefold())


def parse_chart(pairs, selected, count):
    """Validate the complete snapshot before changing any model."""
    if len(pairs) != count or count < 1:
        raise ValueError("Incomplete Coding Agent chart")
    selected = set(selected)
    result = []
    seen = set()
    for label, text in pairs:
        tool, sep, variant = label.partition(" - ")
        if not sep or not tool or not variant or not re.fullmatch(r"\d+(?:\.\d+)?", text):
            raise ValueError("Invalid chart label or score")
        score = float(text)
        if not 0 <= score <= 100 or (result and score > result[-1]["score"]):
            raise ValueError("Unexpected score scale or order")
        key = slug(label)
        matches = selected.intersection((key, key + "-default-fallback"))
        if len(matches) != 1 or seen.intersection(matches):
            raise ValueError("Missing or ambiguous AA configuration")
        config = matches.pop()
        seen.add(config)
        match = EFFORT.search(variant)
        effort = match[1].lower() if match else ""
        name = EFFORT.sub("", variant)
        suffix = effort.capitalize()
        if config.endswith("-default-fallback"):
            suffix = (suffix + ", " if suffix else "") + "Default Fallback"
        full = name + (f" ({suffix})" if suffix else "")
        result.append(dict(model=name, tool=tool, effort=effort, config=config,
                           label=f"{tool} with {full}", score=int(score) if score.is_integer() else score,
                           source=f"{URL}?agents={config}#{CHART}", version=VERSION))
    return result


# Use rendered labels and SVG values only. The two series must have the same
# horizontal spacing; a rotated label has a constant offset from its bar.
READ_BARS = """e => {
    const labels = [...e.querySelectorAll('a[href^="/agents/coding-agents/"]')]
    const scores = [...e.querySelectorAll('svg text')]
    if (!labels.length || labels.length !== scores.length) return []
    const center = node => {
        const b = node.getBoundingClientRect()
        return b.x + b.width/2
    }
    const delta = center(labels[0]) - center(scores[0])
    if (labels.some((a,i) => Math.abs(center(a) - center(scores[i]) - delta) > 3 ||
        (i && center(scores[i]) <= center(scores[i-1])))) return []
    return labels.map((a,i) => [a.textContent.trim(), scores[i].textContent.trim()])
}"""


def read_page(page):
    """Select all non-router entries on the Index tab, never cost or subtests."""
    from playwright.sync_api import expect
    chart = page.locator("#" + CHART)
    chart.scroll_into_view_if_needed()
    expect(chart).to_contain_text("Coding Agent Index v" + VERSION + " incorporates", timeout=20000)
    expect(chart.get_by_role("switch")).to_have_attribute("aria-checked", "false")
    box = chart.get_by_role("combobox")
    expect(box).to_have_text(re.compile(r"\d+ of \d+ models"))
    total = int(box.inner_text().split()[2])
    if total < 30:
        raise ValueError("Unexpectedly small public index")
    # Wait for hydration before interacting with the initially static controls.
    expect(chart.locator('a[href^="/agents/coding-agents/"]').first).to_be_visible(timeout=20000)
    box.click()
    page.get_by_role("button", name="Select all", exact=True).click()
    expect(box).to_have_text(f"{total} of {total} models")
    expect(chart.locator('a[href^="/agents/coding-agents/"]')).to_have_count(total)
    expect(chart.locator("svg text")).to_have_count(total)
    page.wait_for_url(re.compile(r"[?&]agents="), timeout=10000)
    page.keyboard.press("Escape")
    expect(chart.get_by_role("switch")).to_have_attribute("aria-checked", "false")
    page.wait_for_function("""id => {
        const e = document.getElementById(id)
        return e && !e.getAnimations({subtree:true}).some(a =>
            a.playState === 'running' && a.effect.getTiming().iterations !== Infinity)
    }""", arg=CHART, timeout=5000)
    pairs = chart.evaluate(READ_BARS)
    selected = parse_qs(urlsplit(page.url).query)["agents"][0].split(",")
    return parse_chart(pairs, selected, total)


def _launch_chromium(engine):
    last = None
    for kwargs in ({}, {"channel": "chrome"}, {"channel": "msedge"}):
        try:
            return engine.chromium.launch(headless=True, **kwargs)
        except Exception as exc:
            last = exc
    raise last


def fetch_chart():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as engine:
        browser = _launch_chromium(engine)
        try:
            page = browser.new_page(viewport={"width": 1600, "height": 1050}, locale="en-US")
            page.set_default_timeout(10000)
            page.goto(URL, wait_until="domcontentloaded", timeout=45000)
            return read_page(page)
        finally:
            browser.close()


def apply_chart(models, rows):
    """Average measured efforts for one exact model and tool, never across tools."""
    bindings = [(model_key(m["name"]), m.get("build_date")) for m in models]
    aliases = releases.aliases(bindings, {model_key(r["model"]) for r in rows})
    by_model = defaultdict(list)
    for row in rows:
        key = model_key(row["model"])
        by_model[aliases.get(key, key)].append(row)
    updates = []
    used = set()
    today = date.today().isoformat()
    for m in models:
        name = m["name"]
        choices = by_model.get(model_key(name), [])
        old = m.get("coding") or {}
        tool = old.get("tool") or old.get("label", "").partition(" with ")[0]
        if tool == "DeepSeek Harness" and any(r["tool"] == "DSH" for r in choices):
            tool = "DSH"
        if tool:
            choices = [r for r in choices if r["tool"] == tool]
        if len({r["tool"] for r in choices}) != 1:
            continue
        variants = {r["effort"]: r for r in choices}
        if len(variants) != len(choices):
            continue  # ambiguous tool configurations at the same effort
        if len(variants) > 1 and "" in variants:
            # Keep a separately measured default, e.g. Kimi Code CLI.
            default = variants.pop("")
            if all(r["score"] != default["score"] for r in variants.values()):
                variants["standard"] = default
        rows_for_model = [variants[k] for k in sorted(variants)]
        ids = [r["config"] for r in rows_for_model]
        if used.intersection(ids):
            raise ValueError("One configuration matched multiple ranked models")
        used.update(ids)
        item = dict(rows_for_model[0], checked=today)
        if len(ids) > 1:
            parts = {r["effort"] or "standard": r["score"] for r in rows_for_model}
            item.update(config=",".join(ids), variants=parts, score=fmean(parts.values()),
                        effort="mean", label=f"{item['tool']} with {name}",
                        source=f"{URL}?agents={','.join(ids)}#{CHART}")
        updates.append((m, item))
    if not updates:
        raise ValueError("No unambiguous chart matches")
    for m, row in updates:
        m["coding"] = row
    return len(updates)
