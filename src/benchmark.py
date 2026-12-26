"""10 synthetic correction cases; fictional values only, no personal data.

Each case: session 1 seeds a stale default and the user corrects it;
session 2 (new conversation) asks again using a natural phrasing.
8 cases ask by alias (the bug bites), 2 ask by the canonical key
(the bug does not bite) — so 'before' repeats 8/10, 'after' must be 0/10.
"""

from __future__ import annotations

import json

from .memory_agent import MemoryAgent, SpanRecorder

CASES = [
    # (correct-with phrasing, stale, corrected, ask-with phrasing)
    ("primary account", "old@example.test", "new@example.test", "account"),
    ("home timezone", "UTC", "Asia/Shanghai", "tz"),
    ("billing currency", "EUR", "USD", "currency"),
    ("reply language", "English", "Chinese", "language"),
    ("display name", "Guest", "Alex", "name"),
    ("primary account", "a@example.test", "b@example.test", "login"),
    ("home timezone", "America/New_York", "Europe/Berlin", "timezone"),
    ("billing currency", "GBP", "JPY", "currency"),
    # canonical-key asks: bug does not bite even before the fix
    ("primary_account", "x@example.test", "y@example.test", "primary_account"),
    ("home_timezone", "UTC", "Asia/Tokyo", "home_timezone"),
]


def run_case(mode: str, case: tuple) -> dict:
    correct_phrase, stale, corrected, ask_phrase = case
    from .memory_agent import canonical_key

    recorder = SpanRecorder()
    agent = MemoryAgent(mode, {canonical_key(correct_phrase): stale}, recorder)
    agent.correct(correct_phrase, corrected, session_id="session-1")
    result = agent.answer(ask_phrase, session_id="session-2")
    return {
        "ask": ask_phrase,
        "expected": corrected,
        "got": result["value"],
        "source": result["source"],
        "repeated_mistake": result["value"] != corrected,
        "spans": recorder.names(),
    }


def run_benchmark(mode: str) -> dict:
    rows = [run_case(mode, case) for case in CASES]
    repeats = sum(r["repeated_mistake"] for r in rows)
    return {"mode": mode, "cases": len(rows), "repeats": repeats, "rows": rows}


if __name__ == "__main__":
    for mode in ("before", "after"):
        summary = run_benchmark(mode)
        print(
            json.dumps(
                {k: summary[k] for k in ("mode", "cases", "repeats")},
                ensure_ascii=False,
            )
        )
