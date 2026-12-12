# Simon's LLM Ranking

Multi-dimensional weighted evaluation of large language models.

🔗 **Live Site**: [rank.zhuzihan.com](https://rank.zhuzihan.com) · [GitHub Pages](https://handsomezhuzhu.github.io/LLMrank/)

## Data model (canonical)

**Single source of truth: [`data/models.json`](data/models.json)**

Scores are **not** hand-maintained. Python (`update_rankings.py`) and the site (`index.html`) both compute Formula v5 from this file.

### Schema (per model)

| Field | Meaning |
|-------|---------|
| `arena` | Arena AI rating |
| `ai_index` | Artificial Analysis Intelligence Index |
| `multi` | Multimodal tier, derived from modality coverage (50/70/85/95/100) |
| `eco` | Eco score (display only; not in v4 total) |
| `price.currency` | `USD` or `CNY` |
| `price.input` | $/¥ per **1M input** tokens |
| `price.output` | $/¥ per **1M output** tokens |
| `price.cache_read` | $/¥ per **1M cache-read** tokens |
| `price.cache_write` | $/¥ per **1M cache-write** tokens |
| `openrouter_id` | Optional OpenRouter model id for price refresh |
| `price_source` | `openrouter` \| `manual` |
| `auto_price` | `false` freezes price (manual/official/deprecated); auto OpenRouter refresh skips these |
| `note` | Unused (kept empty for a clean UI) |

**Missing price components use `-1`** (not null). They are ignored when blending the effective price.

Excluded families: **Granite / IBM** is deliberately kept off the ranking even when
both boards list it (`EXCLUDED_PATTERNS` in `new_models.py`).

`corrected_models.json` is a **derived legacy export** (includes computed `s*` / `total`). Prefer editing `data/models.json` only.

## Formula v5 (November 2026)

Capability-first. Weights sum to **100%**.

| Dimension | Weight | Method |
|-----------|--------|--------|
| **Arena** | 30% | Hybrid: linear abs (1300–1520) 65% + in-list percentile 35% |
| **AI Index** | 30% | Hybrid: linear abs (0–60) 65% + percentile 35% |
| **Price** | 20% | Effective $/1M from 4-part price → log vs $1/M ref; missing/free = 20 |
| **Multimodal** | 20% | Tier from non-text input modalities: 0→50, 1→70, 2→85, 3→95, 4→100 |

v5 removed the context dimension entirely — it is not scored and `ctx` is no longer
stored — and moved that 10% into price and multimodal (15% → 20% each); the subheader,
the comparison view and `total_score()` all use the same weights.

### Effective price blend

```
input 25% + output 55% + cache_read 10% + cache_write 10%
```

If a component is `-1` / missing, its weight is redistributed among the present ones.  
CNY amounts convert with `CNY_PER_USD = 7.2` before scoring.

### AI Index precision

The Artificial Analysis API publishes the Intelligence Index as **bare integers**.
A row that already holds a full-precision value (from the old page scrape) must
not be overwritten by the API's integer unless the number actually changed:

```python
api_is_rounded = api == round(api)          # API gave an integer
stored_precise = stored != round(stored)    # we hold decimals
if api_is_rounded and stored_precise and abs(api - stored) <= 1.0:
    keep stored                             # same number, truncated
```

A genuine re-measurement moves the index by more than one point and still lands.
On 2026-12-12 a plain overwrite downgraded 65 rows to integers and shifted every
total (`gemini-4-neon` 61.4 → 62); `gemma-4-26b-a4b` 16.67 → 4.0 is the reference
case for a **real** change.

## Daily update

```bash
python3 update_rankings.py
```

1. **Arena**: Hugging Face `lmarena-ai/leaderboard-dataset` (text / overall). On failure or incomplete payload → **skip Arena field writes** (no partial overwrite).
2. **AI Index**: trusted remote only. Current default skips writes when no remote refresh is available (local cache is not force-applied).
3. **OpenRouter prices**: only models with `auto_price=true` and a live `openrouter_id`. Manual / deprecated / missing-id rows are frozen.
4. Recalculate scores from `data/models.json`, export legacy `corrected_models.json`, touch `last_check.txt`, commit/push when there are real diffs.

## Local preview

GitHub Pages serves `index.html`, which **fetch**es `data/models.json`.  
Open via any static server (file:// may block fetch):

```bash
python3 -m http.server 8080 -d /root/LLMrank
```

## License

MIT
