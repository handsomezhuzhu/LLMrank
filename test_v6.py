import unittest
from datetime import date
from unittest.mock import patch, MagicMock
import scoring_v6 as v
import update_rankings as u
import aa_api


class Formula(unittest.TestCase):
    def setUp(self):
        self.m = dict(id='model', arena_source='agent_capability', arena=1150, ai_index=35,
                      price_source="openrouter", openrouter_id="lab/model",
                      price_status="current", price=dict(input=.05*10**1.5, output=.05*10**1.5))

    def test_cost(self):
        self.assertEqual([v.cost_score(x) for x in (-1, None, 0, .05, 50, 1e8)],
                         [None, None, 100, 100, 0, 0])
        self.assertAlmostEqual(v.cost_score(.5), 200/3)
        self.assertEqual(u.effective_price_usd(dict(input=7.2, output=-1,currency='CNY')),1)

    def test_missing(self):
        self.assertEqual(v.combine(dict(sArena=80,sAI=20)),50)
        self.assertEqual(v.combine(dict(sArena=80,sAI=20,sCoding=0)),42.9)
        self.assertEqual(v.combine(dict(sArena=100,sAI=0,sCoding=100,sTask=100,sPrice=0,sMulti=0)),45)
        self.assertEqual(sum(v.WEIGHTS.values()),100)

    def test_dual(self):
        for changes in [dict(arena_source='text'),dict(ai_index_imputed=True),dict(ai_index=None),
                        dict(arena=float('nan')),dict(arena_carried_over=True)]:
            self.assertFalse(v.eligible(self.m | changes))
        self.assertTrue(v.eligible(self.m | dict(ai_index=0)))

    def test_ranks(self):
        self.assertEqual(u.recalculate_scores([self.m])[0]['total'],50)
        rows=u.recalculate_scores([self.m,self.m|dict(id='b'),self.m|dict(id='c',arena=200,ai_index=0)])
        self.assertEqual([r['_rank'] for r in rows],[0,0,2])
        self.assertEqual(rows[0]['sArena'],58.8)
        self.assertEqual(rows[-1]['total'],15)  # price alone contributes 30% of 50

    def test_ingest(self):
        row=dict(category='overall',model_name='X',index_score=1200,rating=1501,
                 leaderboard_publish_date='2026-12-12',session_count=33)
        self.assertIsNone(u.agent_rows([row|dict(index_score=None)]))
        with patch.object(u,'MIN_ARENA_ROWS',1):
            results=u._normalize_arena_rows(u.agent_rows([row,row|dict(category='other')]))
            self.assertEqual((results[0]['rating'],results[0]['publish_date']), (1200,'2026-12-12'))

    @patch("aa_coding.fetch_chart", side_effect=ImportError)
    def test_tool_match(self, _chart):
        entry=dict(checked='2020-01-01',score=1,label='Tool with Model',source='https://artificialanalysis.ai/agents/coding-agents/tool')
        self.m['coding']=entry
        self.assertIsNone(v.coding_score(self.m))
        with patch.object(u.urllib.request,'urlopen') as http:
            for label,expected in [('Different',None),('Model',55)]:
                http.return_value.__enter__.return_value.read.return_value=(
                    'Tool with '+label+' scores 55 on the Artificial Analysis Coding Agent Index').encode()
                u.refresh_coding([self.m])
                self.assertEqual(v.coding_score(self.m),expected)

    def test_aa(self):
        r=dict(slug='fixture', evaluations=dict(artificial_analysis_intelligence_index=42),
               artificial_analysis_intelligence_index_cost=dict(cost_per_task=dict(total_cost=.25)))
        for extra in [{},dict(performance=None),dict(performance_v3={},series_v3=[],measurements_v3=[]),
                      dict(performance_v3=None, series_v3=None, measurements_v3=None)]:
            out=aa_api.to_records([r|extra])[0]
            self.assertEqual((out['intelligence_index'],out['intelligence_index_cost_per_task']),(42,.25))
