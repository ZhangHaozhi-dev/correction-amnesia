"""Pin the exporter span accounting quoted in the DEV post evidence.

Regression guard aligned to the two runs already sent to Sentry:
both runs emit the same four spans (8 total including transactions),
and the only difference is memory.hit=false (before) -> true (after)
on the memory.retrieval span, with memory.key=user-correction and
status=ok in both. The gen_ai.chat span carries stand-in token usage
120 in / 50 out and no source attribute.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.sentry_exporter import span_plan
from src.span_table import markdown_table, png_diagram, svg_diagram


class TestSpanPlan(unittest.TestCase):
    def setUp(self):
        self.plan = span_plan()

    def test_total_is_eight_including_transactions(self):
        self.assertEqual(self.plan["total_spans_including_transactions"], 8)
        for mode in ("before", "after"):
            self.assertEqual(
                self.plan["runs"][mode]["span_count_including_transaction"], 4
            )

    def test_retrieval_in_both_runs_hit_flips(self):
        self.assertEqual(
            self.plan["memory_retrieval_spans"], {"before": 1, "after": 1}
        )
        expected_hit = {"before": False, "after": True}
        for mode in ("before", "after"):
            children = self.plan["runs"][mode]["child_spans"]
            self.assertEqual(
                [s["name"] for s in children],
                ["memory.write", "memory.retrieval", "gen_ai.chat"],
            )
            retrieval = children[1]
            self.assertEqual(retrieval["status"], "ok")
            self.assertEqual(
                retrieval["attributes"]["memory.key"], "user-correction"
            )
            self.assertIs(
                retrieval["attributes"]["memory.hit"], expected_hit[mode]
            )
            self.assertEqual(retrieval["attributes"]["status"], "ok")

    def test_answers_old_before_corrected_after(self):
        self.assertEqual(
            self.plan["runs"]["before"]["answer"],
            {
                "value": "Repeating the old uncorrected answer "
                         "(correction forgotten).",
                "refused": False,
            },
        )
        self.assertEqual(
            self.plan["runs"]["after"]["answer"],
            {
                "value": "Using the stored correction: confirm the "
                         "corrected fact before answering.",
                "refused": False,
            },
        )

    def test_conversation_grouped_tokens_and_no_chat_source(self):
        for mode in ("before", "after"):
            run = self.plan["runs"][mode]
            for span in run["child_spans"]:
                self.assertEqual(
                    span["attributes"]["gen_ai.conversation.id"],
                    f"correction-amnesia-{mode}",
                )
            chat = run["child_spans"][-1]
            self.assertEqual(
                chat["attributes"]["gen_ai.usage.input_tokens"], 120
            )
            self.assertEqual(
                chat["attributes"]["gen_ai.usage.output_tokens"], 50
            )
            self.assertNotIn("source", chat["attributes"])


class TestSpanEvidenceArtifacts(unittest.TestCase):
    def test_markdown_table_states_hit_flip_and_total(self):
        table = markdown_table()
        self.assertIn("memory.hit=false", table)
        self.assertIn("memory.hit=true", table)
        self.assertIn("memory.key=user-correction", table)
        self.assertIn("Total spans including both", table)
        self.assertIn(": 8 ", table)
        self.assertIn("not a Sentry screenshot", table)

    def test_svg_labels_hit_flip_and_disclaims_screenshot(self):
        svg = svg_diagram()
        self.assertIn("memory.hit=false", svg)
        self.assertIn("memory.hit=true", svg)
        self.assertIn("not a Sentry screenshot", svg)
        self.assertIn("Total 8 spans", svg)

    def test_png_diagram_is_real_png_when_pillow_present(self):
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("Pillow not installed (optional PNG export)")
        import tempfile, os
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "span.png")
            png_diagram(out)
            with open(out, "rb") as fh:
                self.assertEqual(fh.read(8), b"\x89PNG\r\n\x1a\n")
            self.assertGreater(os.path.getsize(out), 5000)


if __name__ == "__main__":
    unittest.main()
