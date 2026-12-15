"""Version identity, replacement and daily updates with synthetic sources only."""
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import aa_api
import aa_coding as coding
import new_models
import releases
import scoring_v6 as v6
import update_rankings as u


def price(suffix, canonical=None):
    stem = "deepseek/deepseek-v4.1-flash-"
    return dict(id=stem+suffix, canonical_slug=stem+(canonical or "2026"+suffix),
                pricing=dict(prompt="0.000001", completion="0.000002"),
                architecture=dict(input_modalities=["text", "image"]))


def build(stamp):
    day = "2026-" + stamp[:2] + "-" + stamp[2:]
    return dict(name="DeepSeek V4.1 Flash " + stamp, id="flash-" + stamp,
                released=day, build_date=day, vendor="DeepSeek", region="CN",
                price_source="openrouter", price_status="current", price_checked=day,
                price=dict(input=1, output=2), openrouter_id=price(stamp)["id"],
                board_missing=["arena","aa"])


def agent(stamp, rating=1100, effort="Max"):
    return dict(model=f"DeepSeek-V4.1-Flash-{stamp} ({effort})",
                rating=rating, publish_date="2026-12-15")


def aa(stamp, score=42):
    return dict(slug="deepseek-v4-1-flash-"+stamp, intelligence_index=score)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.old, self.new = build("1017"), build("1214")
        self.rows = [self.old, self.new]
        u.update_leaderboard_fields(self.rows, [agent("20261017")], [aa("1017", 25)])
        self.old["coding"] = dict(model=self.old["name"], score=37, checked=date.today().isoformat())
        self.doc = dict(models=self.rows, formula="v6", updated_at="2026-12-13T00:00:00Z")
        u.prepare(self.doc)

    def test_moving_aa_page_needs_a_dated_model(self):
        page = u.obs.FLASH_PAGE
        record = dict(slug=page, model="DeepSeek V4.1 Flash 1214 (Max)",
                      intelligence_index=41, intelligence_index_cost_per_task=.86)
        for label in ("DeepSeek V4.1 Flash", "DeepSeek V4.1 Flash 1215",
                      "DeepSeek V4.1 Pro 1214", "DeepSeek V4.1 Flash 20251214"):
            u.update_leaderboard_fields(self.rows, [], [record | dict(model=label)])
            self.assertNotIn("ai_index", self.new)
        u.update_leaderboard_fields(self.rows, [], [record])
        self.assertEqual((self.new["ai_index"], self.new["aa_effort"], self.new["aa_cost_per_task_usd"]),
                         (41, "max", .86))
        self.assertEqual(self.new["aa_slug"], page)
        self.assertEqual(self.old["ai_index"], 25)
        self.assertEqual(self.new["board_missing"], ["arena"])
        self.assertNotIn("coding", self.new)
        self.assertEqual([m["id"] for m in u.prepare(self.doc)], [self.old["id"]])
        u.update_leaderboard_fields(self.rows,[agent("20261214")],[])
        self.assertEqual([m["id"] for m in u.prepare(self.doc)], [self.new["id"]])

    @patch.object(u, "MIN_AA_ROWS", 1)
    def test_aa_rolling_slug_api_and_board(self):
        page = u.obs.FLASH_PAGE
        label = "DeepSeek V4.1 Flash 1214"
        rows = [dict(release=dict(slug=page, name=label), name="Flash", suffix="Max",
                     intelligenceIndex=41, intelligenceIndexCostPerTask=.86)]
        payload = json.dumps(rows, separators=(",",":"))
        board = u._parse_aa_live_page('self.__next_f.push([1,' + json.dumps(payload) + '])')
        self.assertEqual(board[0]["base_slug"], page+"-1214")
        u.update_leaderboard_fields(self.rows, [], board)
        self.assertEqual(self.new["ai_index"],41)
        api = aa_api.to_records([
            dict(slug=page+"-"+effort, name=label,
                 evaluations=dict(artificial_analysis_intelligence_index=score))
            for effort, score in [("max",41),("high",35)]])
        u.update_leaderboard_fields(self.rows, [], api)
        self.assertEqual(self.new["aa_slug"],page)
        self.assertEqual(self.new["ai_index"],38)
        self.assertEqual(self.new["aa_variants"],{"max":41,"high":35})

    def test_aa_detail_fallback_keeps_older_build_independent(self):
        page = u.obs.FLASH_PAGE
        def get(request, **kwargs):
            from unittest.mock import MagicMock
            if not request.full_url.endswith("/"+page):
                raise OSError()
            resp = MagicMock()
            item = resp.__enter__.return_value
            item.geturl.return_value = request.full_url
            item.read.return_value = (
                b"<h1>DeepSeek V4.1 Flash 1214: Analysis</h1>"
                b"DeepSeek V4.1 Flash 1214 (Max) scores 41 on the Artificial Analysis Intelligence Index. "
                b"On average, it costs $0.86 per task to evaluate DeepSeek V4.1 Flash 1214 (Max) on the Intelligence Index."
            )
            return resp
        with patch.object(u.urllib.request, "urlopen", side_effect=get):
            rows = u.supplement_aa(self.rows, [aa("1017",25)])
        u.update_leaderboard_fields(self.rows, [], rows)
        self.assertEqual(self.new["aa_source"], "model_page")
        self.assertEqual(self.new["aa_cost_per_task_usd"], .86)
        self.assertEqual([m["ai_index"] for m in self.rows], [25,41])

    def test_promotion_before_percentiles_preserves_last_rank(self):
        other = dict(id="other", name="Independent", price_source="openrouter", price_status="current",
                     openrouter_id="other/x", price=dict(input=1,output=2),
                     arena_source="agent_capability", arena=1150, ai_index=33)
        self.doc["models"].append(other)
        previous = u.prepare(self.doc)
        published = self.doc["scores"][self.old["id"]]
        u.update_leaderboard_fields(self.rows, [], [aa("20261214-high",40), aa("1214-low",20)])
        self.assertEqual(u.prepare(self.doc), previous)
        self.assertEqual(self.new["ai_index"], 30)
        self.assertEqual(self.old["ai_index"], 25)
        u.update_leaderboard_fields(self.rows, [agent("1214",1400),agent("20261214",1200,"High")], [])
        ranked = u.prepare(self.doc)
        self.assertEqual(self.new["arena"], 1300)
        self.assertEqual(self.old["arena"], 1100)
        self.assertEqual(self.old["status"], "history")
        self.assertEqual(self.old["last_ranked"]["total"], published["total"])
        self.assertEqual(self.old["last_ranked"]["rank"], published["_rank"]+1)
        self.assertEqual(ranked, u.recalculate_scores([other, self.new]))
        self.assertNotIn(self.old["id"], self.doc["scores"])
        latest = self.doc["scores"][self.new["id"]]
        self.assertIsNone(latest["sCoding"])
        self.assertEqual(v6.effective_weights(latest)["sArena"], 35)
        self.assertEqual(u.prepare(self.doc), ranked)
        self.new["board_missing"] = ["arena"]
        self.assertEqual([r["id"] for r in u.prepare(self.doc)], [r["id"] for r in previous])
        self.old["board_missing"] = ["arena"]
        self.assertEqual([m["id"] for m in u.prepare(self.doc)], ["other"])

    def test_alias_efforts_and_years(self):
        rows = [agent("2026-12-14"), dict(model="DeepSeek V4.1 Flash (High, 20261214)",rating=1200)]
        u.update_leaderboard_fields(self.rows,rows,[aa("20251214")])
        self.assertEqual(self.new["arena"],1150)
        self.assertNotIn("ai_index",self.new)
        self.assertEqual(self.old["ai_index"],25)
        self.assertNotIn(self.new["id"],self.doc["scores"])
        u.update_leaderboard_fields(self.rows,[],[aa("20251214"),aa("1214")])
        self.assertNotIn("ai_index",self.new)

    def test_preview_and_products(self):
        preview = self.old | dict(id="preview", name="Step 5 Preview", vendor="StepFun")
        final = self.new | dict(id="final", name="Step 5", vendor="StepFun")
        for row in (preview, final):
            row.pop("release_family")
        doc = dict(models=[preview,final])
        self.assertEqual(u.prepare(doc)[0]["id"], "preview")
        u.update_leaderboard_fields(doc["models"], [dict(model="Step 5",rating=1001)],
                                    [dict(slug="step-5",intelligence_index=33)])
        self.assertEqual([m["id"] for m in u.prepare(doc)], ["final"])
        self.assertEqual(preview["status"], "history")
        for name in ("Step 5 Max", "Step 5.1", "Step 5 Flash", "Step 5 Vision Exp"):
            alt = dict(id=name,name=name,vendor="StepFun")
            self.assertNotEqual(releases.family(alt),releases.family(final))
        self.assertNotEqual(releases.family(dict(name="Step 5",vendor="Other")), releases.family(final))

    def test_discovery_and_ambiguity(self):
        with patch.object(u, "fetch_arena_leaderboard", return_value=[agent("20261214")]) as fetch, \
             patch.object(u, "fetch_aa_intelligence", return_value=[aa("1214")]), \
             patch.object(u, "AA_FETCHED_LIVE", True), \
             patch.object(u, "fetch_openrouter_models", return_value=[price("1214")]) as catalog:
            found = new_models.find_candidates([self.old])
            self.assertEqual([r["match_key"] for r in found], ["deepseek-v4-1-flash-20261214"])
            self.assertEqual(new_models.find_candidates(self.rows), [])
            for bad in ("1017","20251214","20261213"):
                fetch.return_value = [agent(bad)]
                self.assertEqual(new_models.find_candidates([]), [])
            fetch.return_value = [agent("20261214"),agent("20251214")]
            self.assertEqual(new_models.find_candidates([]), [])
            fetch.return_value = [agent("20261214")]
            catalog.return_value = [price("1214", "20261017")]
            self.assertEqual(new_models.find_candidates([]), [])
        self.assertEqual(releases.split_stamp("Vendor 2507")[1], "")
        self.assertEqual(releases.split_stamp("Vendor 2026-02-29")[1], "")
        self.assertEqual(releases.split_stamp("Vendor 2026-12-14")[1], "20261214")

    def test_coding_isolated_by_build(self):
        pairs = [("SDK - DeepSeek V4.1 Flash (max)","90"),
                 ("SDK - DeepSeek V4.1 Flash 1017 (max)","37"),
                 ("SDK - DeepSeek V4.1 Flash 20261214 (max)","30"),
                 ("SDK - DeepSeek V4.1 Flash 1214 (low)","20")]
        chart = coding.parse_chart(pairs,[coding.slug(x) for x,_ in pairs],len(pairs))
        self.assertEqual(coding.apply_chart(self.rows, chart),2)
        self.assertEqual([m["coding"]["score"] for m in self.rows],[37,25])

    @patch.object(u, "MIN_OPENROUTER_MODELS", 1)
    def test_catalog_redirect_and_recovery(self):
        wrong = price("1017", "20261214")
        wrong["pricing"]["prompt"] = "0.012"
        wrong["architecture"]["input_modalities"] += ["video"]
        u.apply_openrouter_prices(self.rows,[wrong])
        u.sync_multi_from_openrouter(self.rows,[wrong])
        self.assertNotIn("modalities", self.old)
        self.assertEqual(self.old["price"]["input"],1)
        self.assertEqual(self.old["price_status"],"historical")
        u.apply_openrouter_prices(self.rows, [price("1017"),price("1214")])
        self.assertTrue(all(m["price_status"]=="current" for m in self.rows))

    def test_auto_tracking_requires_exact_catalog(self):
        catalog = [price("1214"),price("1214","20261017"),price("0101"),
                   price("1112") | dict(pricing={}),price("1213") | dict(id="~vendor/latest")]
        with patch.object(u,"datetime",wraps=u.datetime) as clock:
            clock.now.return_value = u.datetime.fromisoformat("2026-12-15")
            fresh = u.stage_builds([self.old],catalog)
        self.assertEqual([m["build_date"] for m in fresh],["2026-12-14"])
        self.assertNotIn("coding",fresh[0])
        self.assertFalse(v6.eligible(fresh[0]))
        self.assertEqual(u.mapping_for(fresh[0]),u.mapping_for(self.new))

    def test_daily_refresh_and_outage(self):
        with tempfile.TemporaryDirectory(dir=".") as folder:
            path = Path(folder)
            index = path/"index.html"
            index.write_text("<html></html>")
            snapshot = path/"models.json"
            snapshot.write_text(json.dumps(self.doc))
            with patch.multiple(u, REPO=folder, MODELS_JSON=str(snapshot), INDEX_HTML=str(index),
                    ARENA_JSON=str(path/"arena.json"), AA_JSON=str(path/"aa.json"),
                    LEGACY_JSON=str(path/"legacy.json"), MIN_OPENROUTER_MODELS=1,
                    AA_FETCHED_LIVE=True, ARENA_FETCHED_LIVE=True), \
                 patch.object(u,"fetch_arena_leaderboard",return_value=[agent("1214")]) as arena, \
                 patch.object(u,"fetch_aa_intelligence",return_value=[aa("20261214")]) as intelligence, \
                 patch.object(u,"fetch_openrouter_models",return_value=[price("1017"),price("1214")]) as catalog, \
                 patch.object(u,"refresh_coding"), patch.object(u,"fetch_arena_history",return_value={}), \
                 patch.object(u.urllib.request,"urlopen",side_effect=OSError), \
                 patch.object(u,"git_commit_push",return_value=False), redirect_stdout(StringIO()):
                u.main()
                doc = u.load_doc()
                self.assertEqual(list(doc["scores"]),[self.new["id"]])
                self.assertEqual(doc["models"][0]["status"],"history")
                self.assertEqual(doc["models"][1]["board_missing"],[])
                self.assertEqual([r["name"] for r in json.loads((path/"legacy.json").read_text())],
                                 [self.new["name"]])
                arena.return_value = intelligence.return_value = None
                catalog.side_effect = OSError()
                u.main()
                self.assertEqual(u.load_doc()["scores"],doc["scores"])
                self.assertEqual(u.load_doc()["models"],doc["models"])
