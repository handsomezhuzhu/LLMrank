"""Offline board, price and source tests, using synthetic payloads only."""
import json
import unittest
from datetime import date
from unittest.mock import patch
import aa_api
import aa_coding
import audit_mappings
import measurements as obs
import new_models
import scoring_v6 as v
import update_rankings as u


class MeasurementTests(unittest.TestCase):
    def setUp(self):
        self.m = dict(id="step-5", name="Step 5", arena_source="agent_capability",
                      arena=1234, ai_index=40, openrouter_id="stepfun/step-5",
                      price=dict(input=1, output=2), price_source="openrouter", price_status="current",price_checked="2026-12-12")

    def test_weight(self):
        base = dict(sArena=100, sAI=100, sTask=0, sPrice=0, sMulti=0)
        self.assertEqual(v.combine(base), 70)
        self.assertEqual(v.combine(base | {"sCoding": 0}), 60)
        self.assertEqual(v.combine(base | {"sCoding": None}), 70)
        self.assertEqual(v.effective_weights(base), dict(sArena=35,sAI=35,sPrice=10,sTask=5,sMulti=15))
        del base["sTask"]
        self.assertEqual(v.combine(base),70)
        m = self.m | dict(sCoding=100, coding=dict(score=98,checked="2020-01-01"))
        self.assertIsNone(u.recalculate_scores([m])[0]["sCoding"])

    def test_aa_efforts(self):
        def row(slug, score, cost):
            return dict(slug=slug, evaluations=dict(artificial_analysis_intelligence_index=score),
                        artificial_analysis_intelligence_index_cost=dict(cost_per_task=dict(total_cost=cost)))
        rows = [row("qwen4-max", 43, 2), row("qwen4-max-high", 43, 2),
                row("qwen4-max-low", 31, 1), row("qwen4-max-medium",None,4),
                row("qwen4-max-low",31,1),row("qwen4",0,None),
                row("step-5-preview",29,3.94),row("step-5",40,1.48)]
        for sample in (rows, rows[::-1]):
            records = aa_api.to_records(sample)
            out = obs.aa_by_release(records)
            self.assertEqual(len(out),4)
            self.assertEqual(out["qwen4-max"]["intelligence_index"],37)
            self.assertEqual(out["qwen4-max"][obs.COST],1.5)
            self.assertEqual(out["qwen4"]["intelligence_index"],0)
            self.assertEqual(out["step-5-preview"]["intelligence_index"],29)
            self.assertEqual(out["step-5"]["intelligence_index"],40)
        self.assertEqual(obs.aa_base("kimi-k2-thinking"), "kimi-k2-thinking")

    @patch.object(u, "MIN_AA_ROWS", 1)
    def test_page_efforts_and_partial_cost(self):
        rows = [dict(release=dict(slug="model-2", name="Model 2"), intelligenceIndex=score,
                     intelligenceIndexCostPerTask=cost, suffix=effort)
                for effort,score,cost in [("Max, Default Fallback",51,3),("Low",25,None),("High",None,9)]]
        payload = json.dumps(rows,separators=(",",":"))
        result = u._parse_aa_live_page('self.__next_f.push([1,'+json.dumps(payload)+'])')
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]["intelligence_index"],38)
        self.assertEqual(result[0][obs.COST],3)
        self.assertEqual(result[0]["aa_task_variants"],{"max":3})

    def test_new_aa_index_requires_complete_table_and_distinct_settings(self):
        def parse(rows, truncate=False):
            body = json.dumps({"initialModels":rows},separators=(",",":"))
            return u._parse_aa_live_page('self.__next_f.push([1,' +
                                         json.dumps(body[:-2] if truncate else body) + '])')
        rows = [dict(id=str(i), release=dict(slug=f"model-{i//2}",name=f"Model {i//2}"),
                     suffix=("High" if i%2 else "Low"), intelligenceIndex=40 if i<70 else None)
                for i in range(250)]
        with patch.object(u, "AA_LIVE_RELEASES", {}):
            self.assertEqual(len(parse(rows)),35)
            self.assertIsNone(parse(rows[:100]))
            self.assertIsNone(parse(rows, truncate=True))
            self.assertIsNone(parse(rows[:-1]+[rows[0]]))
            self.assertIsNone(parse([r | dict(suffix="High") for r in rows]))
            self.assertIsNone(parse([r | dict(intelligenceIndex=None) for r in rows]))

    def test_release_boundaries(self):
        self.assertNotIn("step-5", audit_mappings.KNOWN_FIXES)
        self.assertNotEqual(new_models._normalize_name("Step 5 Preview"), new_models._normalize_name("Step 5"))
        rows = [dict(model="Step 5 (High)",rating=1200),dict(model="Step 5 (Low)",rating=1000),
                dict(model="Step 5 Preview",rating=950),dict(model="Step 5 (Low)",rating=1000)]
        m = self.m | dict(board_missing=["arena"])
        preview = dict(name="Step 5 Preview")
        u.update_leaderboard_fields([m,preview],rows,[dict(slug="step-5-preview",intelligence_index=29)])
        self.assertEqual((m["arena"],m["ai_index"]),(1100,40))
        self.assertEqual((preview["arena"],preview["ai_index"]),(950,29))
        self.assertEqual(m["board_missing"],[])
        self.assertIn("Qwen4-Max",obs.arena_by_release([dict(model="Qwen4-Max (xHigh)",rating=1010)]))
        self.assertNotEqual(obs.release_name("Model (High, 20260813)"),"Model")

    def test_detail_and_provenance(self):
        page = b"""<h1>Step 5: Intelligence, Performance &amp; Price Analysis</h1>
          <script>Step 5 scores 99 on the Artificial Analysis Intelligence Index</script>
          Step 5 scores <b>40</b> on the Artificial Analysis Intelligence Index.
          On average, it costs $1.48 per task to evaluate Step 5 on the Intelligence Index."""
        self.assertIsNone(obs.parse_detail(page.decode(),"step-5-preview"))
        self.assertIsNone(obs.parse_detail("<h1>Step 5: Analysis</h1>N/A","step-5"))
        m = self.m | dict(board_missing=["aa"],ai_index=39.75)
        self.assertEqual(u.model_status(m),"prior_aa")
        with patch.object(u.urllib.request, "urlopen") as get:
            response = get.return_value.__enter__.return_value
            response.read.return_value=page
            response.geturl.return_value="https://artificialanalysis.ai/models/step-5"
            result=u.supplement_aa([m],[dict(slug="step-5", intelligence_index=None)])
            response.geturl.return_value+="-"+"preview"
            self.assertEqual(u.supplement_aa([m],[]),[])
        u.update_leaderboard_fields([m],[],result)
        self.assertEqual((u.model_status(m),m["aa_source"],m["ai_index"],m["aa_cost_per_task_usd"]),
                         ("verified","model_page",39.75,1.48))
        self.assertEqual(m["aa_checked"],date.today().isoformat())
        # A single model_page headline must not overwrite a multi-effort mean.
        multi = self.m | dict(ai_index=46.5, aa_effort="mean", aa_variants=dict(high=48, low=45))
        u.update_leaderboard_fields([multi],[],result)
        self.assertEqual((multi["ai_index"], multi["aa_effort"]), (46.5, "mean"))
        self.assertEqual(multi["aa_variants"], dict(high=48, low=45))

    @patch.object(u,"MIN_OPENROUTER_MODELS",1)
    def test_price_policy(self):
        for source in ("manual","artificialanalysis","unavailable"):
            self.assertFalse(v.eligible(self.m | dict(price_source=source)))
        self.assertTrue(v.eligible(self.m | dict(price_source="historical",price_snapshot="2026-12-12")))
        self.assertTrue(v.eligible(self.m | dict(price_source="official",price_checked="2026-12-24")))
        self.assertFalse(v.eligible(self.m | dict(price_source="official", price_checked=None, price_snapshot=None)))
        for bad in (None, float("nan"), -1, True):
            self.assertFalse(v.priced(self.m | dict(price=dict(input=bad, output=1))))
        free = dict(id="other/free",pricing=dict(prompt="0",completion="0"))
        m=self.m.copy()
        u.apply_openrouter_prices([m],[])
        self.assertEqual(m,self.m)
        u.apply_openrouter_prices([m],[free, dict(id=m["openrouter_id"],pricing=dict(prompt="1"))])
        self.assertEqual(m["price_status"],"historical")
        self.assertEqual(m["price"],dict(input=1, output=2))
        u.apply_openrouter_prices([m],[free|dict(id=m["openrouter_id"])])
        self.assertTrue(v.eligible(m))
        self.assertEqual((m["price_status"],m["price"]["input"],m["price"]["output"]),("current",0,0))
        u.update_leaderboard_fields([m],[],[dict(slug="step-5",intelligence_index=40,price_input=100,
                                                  price_output=100,cache_read=4)])
        self.assertEqual((m["price"]["input"],m["price"]["cache_read"]),(0,-1))

    def test_non_or_candidate_not_saved(self):
        doc = {"models":[self.m, self.m | dict(id="b",price_source="artificialanalysis")]}
        u.prepare(doc)
        self.assertEqual(len(doc["models"]),1)
        self.assertEqual(list(doc["scores"]),["step-5"])

    def test_discovery(self):
        with patch.object(new_models,"collect_arena",return_value={"step-5":dict(name="Step 5",rating=1100,publish_date="2026-12-12")}), \
             patch.object(new_models,"collect_aa",return_value={"step-5":dict(ai_index=40,best_slug="step-5")}), \
             patch.object(u,"fetch_openrouter_models") as fetch:
            fetch.return_value=[dict(id="vendor/step-5-preview",pricing=dict(prompt="1",completion="2"))]
            self.assertEqual(new_models.find_candidates([]),[])
            fetch.return_value.append(dict(id="vendor/step-5",pricing=dict(prompt="0",completion="0")))
            self.assertEqual(new_models.find_candidates([])[0]["openrouter_id"],"vendor/step-5")

    def test_coding_fallback_does_not_overwrite_mean(self):
        m=self.m | dict(coding=dict(score=40, variants=dict(high=50,low=30)))
        with patch.object(aa_coding,"fetch_chart",side_effect=OSError),patch.object(u.urllib.request,"urlopen") as http:
            u.refresh_coding([m])
            http.assert_not_called()
        self.assertEqual(m["coding"]["score"],40)
