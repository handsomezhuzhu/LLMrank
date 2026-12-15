"""Release identity is separate from effort, board publication and price dates."""
import re
from collections import defaultdict
from datetime import date

STAMP = re.compile(r"^(.+?)[ _-]((?:20\d\d)?\d{4}|20\d\d-\d\d-\d\d)$")
PREVIEW = re.compile(r"[ -]preview$", re.I)


def split_stamp(name):
    """Only terminal MMDD / YYYYMMDD / YYYY-MM-DD calendar dates qualify."""
    match = STAMP.fullmatch(name or "")
    if match:
        digits = match[2].replace("-", "")
        try:
            date(int(digits[:-4] or "2000"), int(digits[-4:-2]), int(digits[-2:]))
            return match[1], digits
        except ValueError:
            pass
    return name, ""


def product(m):
    name = m.get("name") or m["id"]
    base, suffix = split_stamp(name)
    day = (m.get("build_date") or m.get("released") or "").replace("-", "")
    return base if suffix and day.endswith(suffix) else name


def family(m):
    # Only remove an attested build and the Preview qualifier. Keep version,
    # size, product tier (including Max), and vendor in the key.
    if m.get("release_family"):
        return m["release_family"]
    base = PREVIEW.sub("", product(m))
    return (m.get("vendor", "") + "/" + re.sub(r"[ _]+", "-", base)).casefold()


def priority(m):
    return (not PREVIEW.search(product(m)), m.get("build_date") or m.get("released") or "", m["id"])


def select(models, eligible):
    """Resolve the cohort before calculating *any* capability percentile."""
    winners = {}
    for m in models:
        if eligible(m):
            key = family(m)
            if key not in winners or priority(m) > priority(winners[key]):
                winners[key] = m
    return winners


class DateKeys:
    """Expand short dates only with one corroborating year for this exact stem."""
    def __init__(self, names=()):
        self.years = defaultdict(set)
        for name in names:
            self.add(name)

    @staticmethod
    def parts(name):
        stem, suffix = split_stamp(name)
        if suffix:
            stem = re.sub(r"[- _]+", "-", stem.casefold())
        return stem, suffix

    def add(self, name, build_date=None):
        stem, suffix = self.parts(name)
        full = (build_date or "").replace("-", "")
        if suffix and full and full.endswith(suffix):
            self.years[stem, suffix[-4:]].add(full)
        if len(suffix) == 8:
            self.years[stem, suffix[-4:]].add(suffix)

    def key(self, name):
        stem, suffix = self.parts(name)
        if not suffix:
            return name
        if len(suffix) == 4:
            dates = self.years[stem, suffix]
            if len(dates) > 1:
                return None
            if dates:
                suffix = next(iter(dates))
        return stem + "-" + suffix


def aliases(bindings, observed):
    """Resolve observed spellings back to explicitly registered source keys."""
    index = DateKeys(observed)
    for key, day in bindings:
        index.add(key, day)
    targets = {}
    for key, day in bindings:
        if day:
            stem, suffix = index.parts(key)
            if suffix and day.replace("-", "").endswith(suffix):
                targets[stem + "-" + day.replace("-", "")] = key
    result = {}
    for name in observed:
        key = index.key(name)
        if key is None:
            result[name] = None
        elif key in targets:
            result[name] = targets[key]
    return result


def catalog_date(entry):
    """A fixed OpenRouter ID and its canonical slug must describe the same build."""
    base, suffix = split_stamp(entry.get("id"))
    stem, full = split_stamp(entry.get("canonical_slug"))
    if suffix and base == stem and len(full) == 8 and full.endswith(suffix):
        return f"{full[:4]}-{full[4:6]}-{full[6:]}"
    return None


def price_matches(m, entry):
    day = m.get("build_date")
    if not day:
        return True
    if not entry or entry.get("id") != m.get("openrouter_id"):
        return False
    if entry.get("canonical_slug"):
        return catalog_date(entry) == day
    # Without a canonical slug only a full date in the ID is unambiguous.
    return split_stamp(entry["id"])[1] == day.replace("-", "")
