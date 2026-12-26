import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.benchmark import CASES, run_benchmark, run_case
from src.memory_agent import MemoryAgent, SpanRecorder, canonical_key


class TestCorrectionAmnesia(unittest.TestCase):
    def test_before_repeats_8_of_10(self):
        summary = run_benchmark("before")
        self.assertEqual(summary["cases"], 10)
        self.assertEqual(summary["repeats"], 8)

    def test_after_repeats_0_of_10(self):
        summary = run_benchmark("after")
        self.assertEqual(summary["repeats"], 0)
        for row in summary["rows"]:
            self.assertEqual(row["source"], "correction")

    def test_before_miss_emits_no_retrieval_span(self):
        # The diagnostic signature: write span ok, retrieval span absent,
        # model answers from the stale default.
        row = run_case("before", CASES[0])
        self.assertIn("memory.write", row["spans"])
        self.assertNotIn("memory.retrieval", row["spans"])
        self.assertEqual(row["source"], "stale_default")

    def test_after_emits_write_retrieval_model_spans(self):
        row = run_case("after", CASES[0])
        self.assertEqual(
            row["spans"], ["memory.write", "memory.retrieval", "gen_ai.chat"]
        )

    def test_tampered_value_fails_receipt_and_refuses(self):
        recorder = SpanRecorder()
        agent = MemoryAgent("after", {"primary_account": "old@example.test"}, recorder)
        agent.correct("primary account", "new@example.test", "session-1")
        stored = agent.store.get("primary_account")
        stored.value = "attacker@example.test"  # tamper after write
        result = agent.answer("account", "session-2")
        self.assertTrue(result["refused"])
        self.assertEqual(result["reason"], "receipt_mismatch")
        self.assertIsNone(result["value"])

    def test_tampered_session_id_fails_receipt_and_refuses(self):
        recorder = SpanRecorder()
        agent = MemoryAgent("after", {"primary_account": "old@example.test"}, recorder)
        agent.correct("primary account", "new@example.test", "session-1")
        stored = agent.store.get("primary_account")
        stored.session_id = "spoofed"  # tamper provenance after write
        result = agent.answer("account", "session-2")
        self.assertTrue(result["refused"])
        self.assertEqual(result["reason"], "receipt_mismatch")
        self.assertIsNone(result["value"])

    def test_emit_attributes_cannot_override_conversation_id(self):
        recorder = SpanRecorder()
        span = recorder.emit(
            "memory.write", "s1", **{"gen_ai.conversation.id": "spoofed"}
        )
        self.assertEqual(span["attributes"]["gen_ai.conversation.id"], "s1")
        self.assertEqual(span["conversation_id"], "s1")

    def test_no_correction_on_file_refuses_instead_of_stale_guess(self):
        recorder = SpanRecorder()
        agent = MemoryAgent("after", {"primary_account": "old@example.test"}, recorder)
        result = agent.answer("account", "session-2")
        self.assertTrue(result["refused"])
        self.assertEqual(result["reason"], "no_correction_on_file")

    def test_receipts_chain_across_corrections(self):
        recorder = SpanRecorder()
        agent = MemoryAgent("after", {}, recorder)
        first = agent.correct("primary account", "a@example.test", "s1")
        second = agent.correct("home timezone", "Asia/Shanghai", "s1")
        self.assertEqual(first.prev_receipt, "genesis")
        self.assertEqual(second.prev_receipt, first.receipt)
        self.assertNotEqual(first.receipt, second.receipt)

    def test_alias_resolution(self):
        self.assertEqual(canonical_key("Account"), "primary_account")
        self.assertEqual(canonical_key("primary_account"), "primary_account")
        self.assertEqual(canonical_key("  TZ "), "home_timezone")
        # Alias-keyed stale defaults are canonicalised at construction,
        # so the before-mode fallback finds them instead of answering
        # None; conflicting duplicates for one canonical key fail loud.
        agent = MemoryAgent("before", {"account": "old@example.test"},
                            SpanRecorder())
        result = agent.answer("primary account", "s1")
        self.assertEqual(result["value"], "old@example.test")
        self.assertEqual(result["source"], "stale_default")
        with self.assertRaises(ValueError):
            MemoryAgent("before", {"account": "a@example.test",
                                   "login": "b@example.test"},
                        SpanRecorder())
        with self.assertRaises(ValueError):
            MemoryAgent("before", {"\u200b": "a@example.test"}, SpanRecorder())

    def test_superseded_correction_replay_refuses(self):
        # A stale replica replays the first (internally consistent)
        # correction after a second one superseded it: the hash still
        # verifies, so only the latest-receipt check can catch it.
        recorder = SpanRecorder()
        agent = MemoryAgent("after", {"primary_account": "old@example.test"}, recorder)
        first = agent.correct("primary account", "v1@example.test", "s1")
        agent.correct("account", "v2@example.test", "s1")
        latest = agent.answer("login", "s2")
        self.assertEqual(latest["value"], "v2@example.test")
        agent.store._data["primary_account"] = first  # rollback / replay
        result = agent.answer("login", "s3")
        self.assertTrue(result["refused"])
        self.assertEqual(result["reason"], "receipt_mismatch")
        self.assertIsNone(result["value"])
        retrieval = [s for s in recorder.spans if s["name"] == "memory.retrieval"]
        self.assertEqual(retrieval[-1]["attributes"]["status"], "receipt_mismatch")

    def test_empty_correction_rejected_without_write_span(self):
        recorder = SpanRecorder()
        agent = MemoryAgent("after", {"primary_account": "old@example.test"}, recorder)
        with self.assertRaises(ValueError):
            agent.correct("  ", "new@example.test", "s1")
        with self.assertRaises(ValueError):
            agent.correct("primary account", "   ", "s1")
        self.assertNotIn("memory.write", recorder.names())
        self.assertIsNone(agent.store.get("primary_account"))
        # Blank / non-string asked keys fail before any span, both modes
        # (before mode used to AttributeError / answer None as stale).
        for mode in ("before", "after"):
            rec = SpanRecorder()
            asker = MemoryAgent(mode, {}, rec)
            with self.assertRaises(ValueError):
                asker.answer(" \u200b ", "s1")
            with self.assertRaises(TypeError):
                asker.answer(123, "s1")
            self.assertEqual(rec.spans, [])

    def test_cross_key_correction_refuses(self):
        # A correction misrouted under another key is internally
        # consistent and latest for its own key; only binding the
        # receipt to the asked key stops it answering a different fact.
        recorder = SpanRecorder()
        agent = MemoryAgent("after", {"home_timezone": "UTC"}, recorder)
        correction = agent.correct("primary account", "new@example.test", "s1")
        agent.store._data["home_timezone"] = correction
        result = agent.answer("timezone", "s2")
        self.assertTrue(result["refused"])
        self.assertEqual(result["reason"], "receipt_mismatch")
        self.assertIsNone(result["value"])
        # The rightful key still answers.
        self.assertEqual(agent.answer("account", "s3")["value"], "new@example.test")

    def test_fullwidth_alias_resolves_to_correction(self):
        # Full-width IME input must not resurrect the amnesia bug.
        recorder = SpanRecorder()
        agent = MemoryAgent("after", {"primary_account": "old@example.test"}, recorder)
        agent.correct("primary account", "new@example.test", "s1")
        self.assertEqual(canonical_key("ＡＣＣＯＵＮＴ"), "primary_account")
        result = agent.answer("ＡＣＣＯＵＮＴ", "s2")
        self.assertFalse(result["refused"])
        self.assertEqual(result["value"], "new@example.test")
        self.assertEqual(result["source"], "correction")

    def test_padded_value_stripped_and_non_string_rejected(self):
        recorder = SpanRecorder()
        agent = MemoryAgent("after", {}, recorder)
        agent.correct("account", "  new@example.test  ", "s1")
        self.assertEqual(agent.answer("account", "s2")["value"], "new@example.test")
        for bad_key, bad_value in [("account", None), (None, "x"), ("account", 123)]:
            with self.assertRaises(TypeError):
                agent.correct(bad_key, bad_value, "s3")
        # Failed writes emit no write span beyond the first good one.
        self.assertEqual(recorder.names().count("memory.write"), 1)

    def test_invisible_format_chars_neither_miss_nor_masquerade(self):
        # Zero-width space / BOM (copy-paste, IME debris) in the asked
        # alias must not resurrect the amnesia miss, and an invisible-only
        # key or value must not pass the blank check as a stored fact.
        recorder = SpanRecorder()
        agent = MemoryAgent("after", {"primary_account": "old@example.test"}, recorder)
        agent.correct("primary account", "new@example.test", "s1")
        self.assertEqual(canonical_key("acc\u200bount"), "primary_account")
        self.assertEqual(canonical_key("\ufeffaccount"), "primary_account")
        for ask in ("acc\u200bount", "\ufeffaccount"):
            result = agent.answer(ask, "s2")
            self.assertFalse(result["refused"])
            self.assertEqual(result["value"], "new@example.test")
        writes_before = recorder.names().count("memory.write")
        with self.assertRaises(ValueError):
            agent.correct("\u200b", "x@example.test", "s3")
        with self.assertRaises(ValueError):
            agent.correct("account", "\ufeff\u200b", "s3")
        self.assertEqual(recorder.names().count("memory.write"), writes_before)
        # Edge debris is cleaned like padding; interior ZWJ is kept.
        agent.correct("display name", "\ufeffAlex\u200dZ\u200b", "s4")
        self.assertEqual(agent.answer("name", "s5")["value"], "Alex\u200dZ")

    def test_blank_or_non_string_session_id_rejected_without_side_effects(self):
        # Spans are correlated by conversation_id; a blank/mistyped
        # session id must fail loudly before storing or emitting, not
        # silently produce an uncorrelated trace.
        recorder = SpanRecorder()
        agent = MemoryAgent("after", {"primary_account": "old@example.test"}, recorder)
        for bad in (None, 123, b"s1"):
            with self.assertRaises(TypeError):
                agent.correct("account", "new@example.test", bad)
        for bad in ("", "   ", "\u200b\ufeff", " \u200b "):
            with self.assertRaises(ValueError):
                agent.correct("account", "new@example.test", bad)
        self.assertEqual(recorder.spans, [])
        self.assertIsNone(agent.store.get("primary_account"))
        # Padding is trimmed so " s1 " and "s1" are one conversation.
        correction = agent.correct("account", "new@example.test", " s1 ")
        self.assertEqual(correction.session_id, "s1")
        self.assertEqual(recorder.spans[-1]["conversation_id"], "s1")
        spans_before = len(recorder.spans)
        for bad, error in ((None, TypeError), (123, TypeError), ("  ", ValueError)):
            with self.assertRaises(error):
                agent.answer("account", bad)
        self.assertEqual(len(recorder.spans), spans_before)
        result = agent.answer("account", " s2 ")
        self.assertEqual(result["value"], "new@example.test")
        self.assertEqual(recorder.spans[-1]["conversation_id"], "s2")
        # Invisible edge debris is padding too: same conversation.
        result = agent.answer("account", "\u200b s2 \ufeff")
        self.assertEqual(result["value"], "new@example.test")
        self.assertEqual(recorder.spans[-1]["conversation_id"], "s2")

    def test_unknown_mode_rejected(self):
        with self.assertRaises(ValueError):
            MemoryAgent("sideways", {}, SpanRecorder())

    def test_non_cf_invisible_debris_neither_misses_nor_masquerades(self):
        # VS16, CGJ, NUL, BEL, ESC, Hangul filler: none are Cf, all used
        # to resurrect the miss in an alias and pass alone as a value.
        for ch in ("\ufe0f", "\u034f", "\x00", "\x07", "\x1b", "\u3164"):
            agent = MemoryAgent("after", {"primary_account": "old@example.test"},
                                SpanRecorder())
            agent.correct("account", "new@example.test", "s1")
            result = agent.answer("acc" + ch + "ount", "s2")
            self.assertEqual(result["value"], "new@example.test", repr(ch))
            self.assertFalse(result["refused"], repr(ch))
            with self.assertRaises(ValueError, msg=repr(ch)):
                agent.correct("name", ch, "s1")
            with self.assertRaises(ValueError, msg=repr(ch)):
                agent.correct(ch, "someone", "s1")
        # Tab stays a word separator, not debris glued into one token.
        agent = MemoryAgent("after", {"primary_account": "old@example.test"},
                            SpanRecorder())
        agent.correct("primary\taccount", "new@example.test", "s1")
        self.assertEqual(agent.answer("account", "s2")["value"],
                         "new@example.test")



class TestAblation(unittest.TestCase):
    def test_ablation_full_only_variant_clean(self):
        from src.ablation import run_ablation
        result = run_ablation()
        self.assertEqual(result["before"]["benchmark_repeats"], "8/10")
        self.assertEqual(result["alias_only"]["benchmark_repeats"], "0/10")
        self.assertEqual(result["alias_only"]["adversarial_bad"], "4/4")
        self.assertEqual(result["full"]["benchmark_repeats"], "0/10")
        self.assertEqual(result["full"]["adversarial_bad"], "0/4")
        self.assertEqual(result["full"]["adversarial_refusals"], 4)


if __name__ == "__main__":
    unittest.main()
