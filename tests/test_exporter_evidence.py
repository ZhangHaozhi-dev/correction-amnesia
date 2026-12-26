"""Pin the exporter span accounting quoted in the DEV post evidence.

Regression guard for the blind-review P0: the before run's retrieval
miss emits NO memory.retrieval span, so the two runs total 7 spans
including transactions — not 8, and retrieval is not "x2".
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

    def test_total_is_seven_including_transactions(self):
        self.assertEqual(self.plan["total_spans_including_transactions"], 7)
        self.assertEqual(
            self.plan["runs"]["before"]["span_count_including_transaction"], 3
        )
        self.assertEqual(
            self.plan["runs"]["after"]["span_count_including_transaction"], 4
        )

    def test_retrieval_only_in_after(self):
        self.assertEqual(
            self.plan["memory_retrieval_spans"], {"before": 0, "after": 1}
        )
        before_names = [
            s["name"] for s in self.plan["runs"]["before"]["child_spans"]
        ]
        self.assertEqual(before_names, ["memory.write", "gen_ai.chat"])
        after = self.plan["runs"]["after"]["child_spans"]
        self.assertEqual(
            [s["name"] for s in after],
            ["memory.write", "memory.retrieval", "gen_ai.chat"],
        )
        self.assertEqual(after[1]["status"], "hit")

    def test_answers_stale_before_corrected_after(self):
        self.assertEqual(
            self.plan["runs"]["before"]["answer"],
            {"value": "old@example.test", "source": "stale_default",
             "refused": False},
        )
        self.assertEqual(
            self.plan["runs"]["after"]["answer"],
            {"value": "new@example.test", "source": "correction",
             "refused": False},
        )

    def test_gen_ai_attributes_mapped_and_conversation_grouped(self):
        for mode in ("before", "after"):
            run = self.plan["runs"][mode]
            for span in run["child_spans"]:
                self.assertEqual(
                    span["attributes"]["gen_ai.conversation.id"],
                    f"correction-amnesia-{mode}",
                )
            chat = run["child_spans"][-1]
            self.assertEqual(
                chat["attributes"]["gen_ai.request.model"], "local-stand-in"
            )
            self.assertEqual(chat["attributes"]["gen_ai.usage.input_tokens"], 42)
            self.assertEqual(chat["attributes"]["gen_ai.usage.output_tokens"], 8)


class TestSpanEvidenceArtifacts(unittest.TestCase):
    def test_markdown_table_states_absence_and_total(self):
        table = markdown_table()
        self.assertIn("0 — ABSENT (the bug signature)", table)
        self.assertIn("Total spans including both", table)
        self.assertIn(": 7 ", table)
        self.assertIn("not a Sentry screenshot", table)

    def test_svg_labels_absence_and_disclaims_screenshot(self):
        svg = svg_diagram()
        self.assertIn("memory.retrieval — ABSENT", svg)
        self.assertIn("not a Sentry screenshot", svg)
        self.assertIn("Total 7 spans", svg)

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
