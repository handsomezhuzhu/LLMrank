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
| `eco` | Legacy eco score, excluded from v6 |
| `price.currency` | `USD` or `CNY` |
| `price.input` | $/¥ per **1M input** tokens |
| `price.output` | $/¥ per **1M output** tokens |
| `price.cache_read` | $/¥ per **1M cache-read** tokens |
| `price.cache_write` | $/¥ per **1M cache-write** tokens |
| `release_family` | Vendor and product including major/minor version and tier. Only one qualifying row per family ranks. |
| `build_date`, `released` | Pinned ISO build day, when available, and public release date. Neither is the board publication date. |
| `tracking` | Exact Arena and AA release keys for automatically tracked dated builds |
| `last_ranked` | Last published total, rank and snapshot time when a release leaves the main ranking |
| `openrouter_id` | Exact release ID from the OpenRouter catalog |
| `price_source` | `openrouter`, a dated `official` list price, or an explicitly migrated `historical` price |
| `price_status` | `current`, `official` or `historical`, independent of benchmark status |
| `arena_variants`, `aa_variants`, `coding.variants` | Measured raw scores by setting when a release has several |
| `aa_task_variants` | USD per task by setting, excluding missing task costs |
| `aa_source`, `aa_checked` | Last confirmed source and check date, when known |
| `auto_price` | `false` freezes price (manual/official/deprecated); auto OpenRouter refresh skips these |
| `note` | Unused (kept empty for a clean UI) |

Both input and output prices are required. Missing cache components use `-1` and drop out of the blend. A listed free route with two explicit zeros is valid and labeled Free. An unpriced new release is excluded from both the ranking and the published candidates. No price is copied from AA or a similar model.

When both boards score a release but OpenRouter has no listing yet, its vendor's published list price may stand in: `price_source: official` with a dated `price_checked`/`price_snapshot`, `auto_price: false`, and the source named in `note`. The row ranks at that rate and is labeled **Official price**. Replace it with the catalog quote once OpenRouter lists the model.

If a previously priced release disappears from a valid catalog, keep its last complete rate and mark it Historical price. The next exact match restores live pricing. A failed or incomplete catalog leaves prices and price status untouched. The legacy Kimi K2 and Kimi K2 Thinking manual rates have a dated snapshot and remain frozen.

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

The first three dimensions blend 65% clipped linear score with 35% percentile among ranked models with a measurement. Ties use average ranks, singleton samples use 50. Both cost scores fall linearly in log space from 100 at $0.05 to 0 at $50 and clamp outside that interval. Zero cost earns 100. With missing or expired Coding, Agent and Intelligence each receive 35%. A real zero keeps its 10% weight. Any missing task cost or modality redistributes within the 30% price, task and modality group. Round the final weighted mean to one decimal before assigning competition ranks.

Each ranked release needs a current Arena Agent measurement, a measured AA Intelligence Index and a qualifying price. The [full AA table](https://artificialanalysis.ai/leaderboards/models?status=all) includes releases outside the default Current view. If a model is absent, check its exact AA model page. A previously measured index with no current confirmation is marked **Prior AA**. Candidates with no current Agent measurement receive no total. Text Arena history never enters the score.

### Reasoning settings

For each source separately, take the arithmetic mean of distinct measured effort settings of the same release before computing percentiles. Preserve Preview, build dates and product names such as Qwen4 Max. Exclude missing observations and count identical configurations once. An unlabelled headline that repeats a scored effort adds no extra vote. Average task costs across the scored efforts that report a cost and show partial coverage. Keep the raw components in the snapshot for inspection.

Run `python3 new_models.py --json` for exact, priced candidate matches. The updater can promote an existing priced candidate after Arena and AA both report a measurement for that version.

### Dated builds and previews

A release must qualify on its own. Within each product the latest eligible final release takes precedence, with the latest eligible preview as fallback. Selection happens before all three percentile calculations. Version numbers, sizes, Max, Flash and experimental variants remain distinct. An incomplete replacement stays a candidate. An older release superseded by an eligible one has status `history`, keeps its own measurements and last published total, and leaves both `scores` and the legacy export. If no release qualifies, none ranks.

The daily job stages newer, individually priced OpenRouter IDs under an existing dated product or a known product with a release date. This requires the same vendor and product stem and a full matching date in `canonical_slug`. Short MMDD and full YYYYMMDD or YYYY-MM-DD spellings match only when the year is unambiguous. A conflicting canonical date never updates a saved price or modality. For other products run `new_models.py` and review the proposed aliases before adding them. Do not map a floating API alias to a dated build.

The UI opens a release timeline from the model name. `release_events` adds dated public milestones without ranking rows or imputed scores. The older DeepSeek Flash milestones follow the [official release log](https://api-docs.deepseek.com/zh-cn/updates/). April's public announcement and provider build labels are kept separate. The October and December builds of V4.1 Flash use independent OpenRouter IDs, agent measurements, AA indexes and coding configurations.

### AA Coding Agent Index coverage

The [public AA Index chart](https://artificialanalysis.ai/agents/coding-agents#artificial-analysis-coding-agent-index-chart) initially shows a subset of configurations. The updater selects all with routers disabled in a fresh browser. No AA login or paid coding endpoint is required. For this step install Chromium alongside Playwright in the environment that runs the daily updater.

```sh
python3 -m pip install playwright
python3 -m playwright install chromium
```

Each release contributes once to the percentile distribution. Keep one tool per release and average its measured reasoning settings. Ambiguous tool matches stay unscored. Chart links select all included configuration IDs. If the chart fails, an exact summary can update a single configuration. A summary cannot replace a multi-setting average. Unconfirmed scores keep their original check date and expire at the first refresh after 30 days.

For offline regeneration call `u.save_doc(doc)` and `u.export_legacy(u.recalculate_scores(doc["models"]))` with `import update_rankings as u`. Run `python3 -m unittest test_v6 test_aa_coding test_measurements test_releases` and `node test_ui.cjs` before publishing.

### Effective price blend

```
input 25% + output 55% + cache_read 10% + cache_write 10%
```

If a component is `-1` / missing, its weight is redistributed among the present ones.  
CNY amounts convert with `CNY_PER_USD = 7.2` before scoring.

### AI Index precision

For a single matching measurement, preserve stored decimals when a new integer observation differs by at most one index point. A change of effort or a new set of measured settings triggers a fresh calculation. Multi-setting means use the actual observations from one snapshot, with no intermediate rounding.

## Daily update

```bash
python3 update_rankings.py
```

1. Fetch Agent Capability overall from Hugging Face. Reject incomplete or older snapshots.
2. Check the AA language model feed or public leaderboard and exact model summaries. A local fallback cannot mark scores as freshly checked.
3. Check the OpenRouter catalog for newer dated builds and complete prices. Reuse its input modalities, match each release to the two boards and refresh AA Coding Agent coverage.
4. Select one eligible release per product. Recalculate from `data/models.json`, export `corrected_models.json`, update `last_check.txt` and publish changes.

## Local preview

GitHub Pages serves `index.html`, which **fetch**es `data/models.json`.  
Open via any static server (file:// may block fetch):

```bash
python3 -m http.server 8080 -d /root/LLMrank
```

## License

MIT

