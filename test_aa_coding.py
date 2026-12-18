"""Offline tests for AA chart discovery, identity and failure handling."""
from datetime import date
import unittest
from unittest.mock import patch

import aa_coding as ac
import update_rankings as u


def chart(pairs):
    return ac.parse_chart(pairs, [ac.slug(name) for name, _ in pairs], len(pairs))


class CodingTests(unittest.TestCase):
    def test_distinct_default_and_repeated_headline(self):
        for score, expected in [("49", 44), ("39", 39)]:
            m = dict(name="Model")
            rows = chart([("Tool - Model", score), ("Tool - Model (high)", "39")])
            ac.apply_chart([m], rows)
            self.assertEqual(m["coding"]["score"], expected)
            if score == "49":
                self.assertEqual(m["coding"]["variants"], {"standard":49, "high":39})
            else:
                self.assertNotIn("variants", m["coding"])

    def test_dsh_short_label_preserves_tool_and_build(self):
        m = dict(name="DeepSeek V4.1 Flash 1017", coding=dict(tool="DeepSeek Harness"))
        rows = chart([("DSH - DeepSeek V4.1 Flash 1214 (max)", "49"),
                      ("DSH - DeepSeek V4.1 Flash 1017 (max)", "37")])
        self.assertEqual(ac.apply_chart([m], rows), 1)
        self.assertEqual(m["coding"]["score"], 37)
        self.assertEqual(m["coding"]["tool"], "DSH")

    def test_multi_effort_and_order(self):
        rows = chart([("Tool - Model 3 (xhigh)", "58"), ("Tool - Model 3 (max)", "49")])
        m = dict(name="Model 3", arena_config="Model 3 (Max)")
        ac.apply_chart([m], rows)
        self.assertEqual(m["coding"]["score"], 53.5)
        m["arena_config"] = "Model 3 (xHigh)"
        ac.apply_chart([m], rows[::-1])
        self.assertEqual(m["coding"]["variants"], {"max":49, "xhigh":58})
        self.assertIn("?agents=tool-model-3-max,tool-model-3-xhigh#", m["coding"]["source"])

    def test_config_label_and_fallback(self):
        config = "cli-fable-5-2-high-default-fallback"
        rows = ac.parse_chart([("CLI - Fable 5.2 (high)", "34")], [config], 1)
        self.assertEqual(rows[0]["label"], "CLI with Fable 5.2 (High, Default Fallback)")
        self.assertEqual(rows[0]["config"], config)

    def test_no_transfers(self):
        rows = chart([("A - Model 1.1 (high)", "88"), ("B - Model 1.1 (high)", "70"),
                      ("A - Model 1 Preview", "51"), ("A - Model 1 Max", "22"),
                      ("A - Model 10", "0")])
        models = [dict(name=n, arena_config=n+" (High)") for n in ("Model 1", "Model 1.1", "Model 10")]
        self.assertEqual(ac.apply_chart(models, rows), 1)
        self.assertTrue(all("coding" not in m for m in models[:2]))
        self.assertEqual(models[2]["coding"]["score"], 0)

    def test_bad_charts(self):
        with self.assertRaises(ValueError):
            ac.parse_chart([("Tool - Model","70")],["tool-model"],2)
        with self.assertRaises(ValueError):
            ac.parse_chart([("Tool - Model","70")],["tool-model-2"],1)
        for value in ("nan", "101", "-1", "—", "$3"):
            with self.assertRaises(ValueError):
                chart([("Tool - Model", value)])
        with self.assertRaises(ValueError):
            chart([("Tool - A", "23"), ("Tool - B", "55")])

    def test_duplicate_match_aborts_before_write(self):
        models = [dict(name="Model 1"), dict(name="Model-1")]
        with self.assertRaises(ValueError):
            ac.apply_chart(models, chart([("Tool - Model 1","70")]))
        self.assertFalse(any("coding" in m for m in models))

    def test_new_model_and_changed_efforts(self):
        rows = chart([("Tool - New", "43"), ("Tool - Old (low)", "39")])
        old = dict(tool="Tool",config="tool-old-max", score=47, checked="2020-01-01")
        models = [dict(name="New"), dict(name="Old", coding=old.copy())]
        with patch.object(ac, "fetch_chart", return_value=rows):
            u.refresh_coding(models)
        self.assertEqual(models[0]["coding"]["score"], 43)
        self.assertEqual(models[0]["coding"]["checked"], date.today().isoformat())
        self.assertEqual(models[1]["coding"]["score"], 39)
        self.assertNotIn("variants",models[1]["coding"])

    def test_summary_fallback(self):
        models = [dict(name="A"), dict(name="B")]
        ac.apply_chart(models, chart([("Tool - A","44"), ("Tool - B","43")]))
        for m in models:
            m["coding"]["checked"] = "2020-01-01"
        with patch.object(ac, "fetch_chart", side_effect=ImportError), patch.object(u.urllib.request, "urlopen") as http:
            http.return_value.__enter__.return_value.read.return_value = (
                b"Coding Agent Index v2.1 incorporates ... Tool with A scores 50 on the Artificial Analysis Coding Agent Index")
            u.refresh_coding(models)
            self.assertEqual(http.call_count, 1)
        self.assertEqual(models[0]["coding"]["score"], 50)
        self.assertEqual(models[1]["coding"]["checked"], "2020-01-01")
