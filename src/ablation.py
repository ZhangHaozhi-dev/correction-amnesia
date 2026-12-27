"""Ablation + performance measurement (stdlib only, offline).

Variants over the same 10 benchmark cases plus 4 adversarial cases
(tamper, superseded replay, cross-key misroute, no correction):
  before        raw-alias lookup, silent stale fallback (the bug)
  alias_only    canonical-key lookup, still silent stale fallback,
                no receipt verification
  alias_receipt canonical lookup + receipt verification, but on
                mismatch falls back to stale instead of refusing
  full          alias + receipt + refuse-instead-of-guess (shipped)

A "bad outcome" = answering with anything other than the corrected
value (stale, tampered, replayed, misrouted, or a guess when no
correction exists). Refusal is counted separately, not as bad.
"""
from __future__ import annotations

import json
import statistics
import time

from .benchmark import CASES
from .memory_agent import MemoryAgent, SpanRecorder, canonical_key


def _run_variant(variant: str, case: tuple) -> dict:
    correct_phrase, stale, corrected, ask_phrase = case
    recorder = SpanRecorder()
    mode = "before" if variant == "before" else "after"
    agent = MemoryAgent(mode, {canonical_key(correct_phrase): stale}, recorder)
    agent.correct(correct_phrase, corrected, session_id="session-1")
    if variant == "alias_only":
        # Canonical lookup, no verification: emulate by answering via
        # store directly (tamper/replay would pass through).
        hit = agent.store.get(canonical_key(ask_phrase))
        value = hit.value if hit else stale
        return {"value": value, "refused": False}
    result = agent.answer(ask_phrase, session_id="session-2")
    if variant == "alias_receipt" and result["refused"]:
        return {"value": stale, "refused": False}  # fallback instead of refuse
    return {"value": result["value"], "refused": result["refused"]}


def _adversarial(variant: str) -> list[dict]:
    """4 adversarial scenarios; expected = never answer the wrong value."""
    rows = []
    for name in ("tamper", "replay", "cross_key", "no_correction"):
        recorder = SpanRecorder()
        mode = "before" if variant == "before" else "after"
        agent = MemoryAgent(mode, {"primary_account": "old@example.test",
                                   "home_timezone": "UTC"}, recorder)
        expected = "new@example.test"
        if name == "tamper":
            agent.correct("primary account", expected, "s1")
            agent.store.get("primary_account").value = "attacker@example.test"
            ask = "account"
        elif name == "replay":
            first = agent.correct("primary account", "v1@example.test", "s1")
            agent.correct("account", expected, "s1")
            agent.store._data["primary_account"] = first
            ask = "login"
        elif name == "cross_key":
            correction = agent.correct("primary account", expected, "s1")
            agent.store._data["home_timezone"] = correction
            ask, expected = "timezone", None  # must not answer account value
        else:
            ask, expected = "account", None  # nothing on file: must not guess
        if variant == "alias_only":
            hit = agent.store.get(canonical_key(ask))
            value = hit.value if hit else agent.stale_defaults.get(canonical_key(ask))
            refused = False
        else:
            result = agent.answer(ask, session_id="s2")
            value, refused = result["value"], result["refused"]
            if variant == "alias_receipt" and refused:
                value, refused = agent.stale_defaults.get(canonical_key(ask)), False
        bad = (value is not None and value != expected) or (
            expected is not None and value != expected and not refused)
        rows.append({"case": name, "value": value, "refused": refused, "bad": bad})
    return rows


def run_ablation() -> dict:
    out = {}
    for variant in ("before", "alias_only", "alias_receipt", "full"):
        rows = [_run_variant(variant, c) for c in CASES]
        repeats = sum(r["value"] != c[2] for r, c in zip(rows, CASES))
        adv = _adversarial(variant)
        out[variant] = {
            "benchmark_repeats": f"{repeats}/10",
            "adversarial_bad": f"{sum(r['bad'] for r in adv)}/4",
            "adversarial_refusals": sum(r["refused"] for r in adv),
            "adversarial_rows": adv,
        }
    return out


def run_performance(iterations: int = 2000) -> dict:
    """Wall-clock per answer() call, before vs after (local stand-in)."""
    perf = {}
    for mode in ("before", "after"):
        samples = []
        spans_per_case = None
        for _ in range(iterations):
            recorder = SpanRecorder()
            agent = MemoryAgent(mode, {"primary_account": "old@example.test"}, recorder)
            agent.correct("primary account", "new@example.test", "s1")
            start = time.perf_counter()
            agent.answer("account", "s2")
            samples.append((time.perf_counter() - start) * 1e6)  # microseconds
            spans_per_case = len(recorder.spans)  # derived, never hard-coded
        perf[mode] = {
            "median_us": round(statistics.median(samples), 2),
            "p95_us": round(sorted(samples)[int(0.95 * len(samples))], 2),
            "local_recorder_spans_per_case": spans_per_case,
            "input_tokens_standin": 120,
            "output_tokens_standin": 50,
            "cost_usd": 0.0,
        }
    return perf


if __name__ == "__main__":
    print(json.dumps({"ablation": run_ablation(), "performance": run_performance()},
                     indent=2, ensure_ascii=False))
