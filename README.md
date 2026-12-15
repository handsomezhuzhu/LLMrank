# Simon's LLM Ranking

Multi-dimensional weighted evaluation of large language models.

🔗 **Live Site**: [rank.zhuzihan.com](https://rank.zhuzihan.com) · [GitHub Pages](https://handsomezhuzhu.github.io/LLMrank/)

## Data model (canonical)

**Single source of truth: [`data/models.json`](data/models.json)**

Scores are **not** hand-maintained. Python computes Formula v6 during each save. The site reads the generated `scores` map from the same snapshot.

### Schema (per model)

| Field | Meaning |
|-------|---------|
| `arena` | Arena Agent Capability overall index_score |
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

## Formula v6 (December 2026)

| Dimension | Weight | Scale |
|---|---:|---|
| Arena Agent Capability | 30% | 800–1500 |
| AA Intelligence Index | 30% | 0–70 |
| AA Coding Agent Index | 10% | 0–70 |
| Token price | 10% | USD per million |
| AA Intelligence Index task cost | 5% | USD per task |
| Multimodal | 15% | 0–4 extra modalities earn 50, 70, 85, 95, 100 |

The first three dimensions blend 65% clipped linear score with 35% percentile among ranked models with a measurement. Ties use average ranks, singleton samples use 50. Both cost scores fall linearly in log space from 100 at $0.05 to 0 at $50 and clamp outside that interval. Zero cost earns 100. Missing optional dimensions drop from the denominator. Round the final weighted mean to one decimal before assigning competition ranks.

Each ranked model needs a current Arena Agent measurement and a measured AA Intelligence Index. A previous AA value is labeled stale. Records with only Text Arena data remain candidates. Historical `arena_text_legacy` is never scored. Set `arena_source` to `agent_capability` only for verified Agent data. Run `python3 new_models.py --json` to review new matches.

### AA Coding Agent Index coverage

The [public AA Index chart](https://artificialanalysis.ai/agents/coding-agents#artificial-analysis-coding-agent-index-chart) initially shows a subset of configurations. The updater selects all with routers disabled in a fresh browser. No AA login or paid coding endpoint is required. For this step install Chromium alongside Playwright in the environment that runs the daily updater.

```sh
python3 -m pip install playwright
python3 -m playwright install chromium
```

Each ranked model contributes at most one observation to the percentile distribution. Match complete model names, preserving versions and Preview/Max suffixes. Keep existing tool and effort choices pinned. For a new match, use a unique available configuration or select the unique one with the Arena reasoning effort. Ambiguous matches stay unscored. A build-specific alias must be explicit. Each record includes a direct chart link, AA configuration ID, tool, effort, benchmark version and check date.

Version changes, malformed charts and browser failures trigger a fallback to exact tool summaries. Unconfirmed scores retain their original check date and expire at the first refresh after 30 days. A missing optional score carries no weight.

For offline regeneration call `u.save_doc(doc)` and `u.export_legacy(u.recalculate_scores(doc["models"]))` with `import update_rankings as u`. Run `python3 -m unittest test_v6 test_aa_coding` and `node test_ui.cjs` before publishing.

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

1. **Arena**: Hugging Face `lmarena-ai/leaderboard-dataset` (agent_capability / overall). On failure or incomplete payload → **skip Arena field writes** (no partial overwrite).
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

