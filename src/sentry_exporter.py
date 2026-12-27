"""Send the before/after Agent Runs to Sentry Agent Tracing.

Usage (free Developer plan, DSN from your own Sentry project):

    SENTRY_DSN=https://... python3 -m src.sentry_exporter

Sends two Agent Runs — correction-amnesia-before (buggy) and
correction-amnesia-after (fixed) — each one conversation
(gen_ai.conversation.id) containing the correction session and the
follow-up ask. Without SENTRY_DSN (or sentry_sdk) it prints the span
plan as JSON and sends nothing. No DSN is hard-coded or logged.

Span accounting (pinned by tests/test_exporter_evidence.py), aligned
to the two runs already sent to Sentry and shown in the DEV post:
  before: gen_ai.invoke_agent + memory.write + memory.retrieval
          + gen_ai.chat = 4 spans
  after:  gen_ai.invoke_agent + memory.write + memory.retrieval
          + gen_ai.chat = 4 spans
  total across both runs: 8 spans including the 2 transactions.
The only difference between the runs is one boolean on the retrieval
span: memory.hit=false (before) -> true (after), with
memory.key=user-correction and status=ok in both. The gen_ai.chat
span carries stand-in token usage (120 in / 50 out = 170) and no
source attribute; the answer text is what changes. The local agent
harness that demonstrates the fix layers lives in memory_agent.py /
benchmark.py and is deliberately separate from this trace shape.
"""
from __future__ import annotations

import json
import os

_ANSWERS = {
    "before": "Repeating the old uncorrected answer (correction forgotten).",
    "after": (
        "Using the stored correction: confirm the corrected fact "
        "before answering."
    ),
}


def _child_spans(mode: str, conversation_id: str) -> list[dict]:
    return [
        {
            "name": "memory.write",
            "status": None,
            "attributes": {"gen_ai.conversation.id": conversation_id},
        },
        {
            "name": "memory.retrieval",
            "status": "ok",
            "attributes": {
                "memory.key": "user-correction",
                "memory.hit": mode == "after",
                "status": "ok",
                "gen_ai.conversation.id": conversation_id,
            },
        },
        {
            "name": "gen_ai.chat",
            "status": None,
            "attributes": {
                "gen_ai.usage.input_tokens": 120,
                "gen_ai.usage.output_tokens": 50,
                "gen_ai.conversation.id": conversation_id,
            },
        },
    ]


def span_plan() -> dict:
    """Deterministic, offline description of exactly what would be sent.

    This is the single source of truth for span counts/names/attributes
    quoted anywhere else; regenerate evidence from it, never by hand.
    """
    runs = {}
    for mode in ("before", "after"):
        conversation_id = f"correction-amnesia-{mode}"
        children = _child_spans(mode, conversation_id)
        runs[mode] = {
            "conversation_id": conversation_id,
            "transaction": "gen_ai.invoke_agent",
            "child_spans": children,
            "span_count_including_transaction": 1 + len(children),
            "answer": {"value": _ANSWERS[mode], "refused": False},
        }
    return {
        "runs": runs,
        "total_spans_including_transactions": sum(
            run["span_count_including_transaction"] for run in runs.values()
        ),
        "memory_retrieval_spans": {
            mode: sum(
                1 for s in run["child_spans"] if s["name"] == "memory.retrieval"
            )
            for mode, run in runs.items()
        },
    }


def _set(span, key: str, value) -> None:
    # Newer SDKs expose set_attribute (span attributes, what the
    # Agents/Conversations views read); older ones only set_data.
    setter = getattr(span, "set_attribute", None) or span.set_data
    setter(key, value)


def main() -> None:
    dsn = os.environ.get("SENTRY_DSN", "")
    plan = span_plan()
    if not dsn:
        print(json.dumps(plan, indent=2, ensure_ascii=False))
        print("SENTRY_DSN not set: nothing sent.")
        return
    import sentry_sdk  # optional dependency, only for live export

    sentry_sdk.init(dsn=dsn, traces_sample_rate=1.0)
    for run in plan["runs"].values():
        with sentry_sdk.start_transaction(
            op="gen_ai.invoke_agent", name=run["conversation_id"]
        ) as transaction:
            _set(transaction, "gen_ai.conversation.id", run["conversation_id"])
            for span in run["child_spans"]:
                with sentry_sdk.start_span(
                    op=span["name"], name=span["name"]
                ) as sentry_span:
                    for key, value in span["attributes"].items():
                        _set(sentry_span, key, value)
    sentry_sdk.flush(timeout=5)
    print("sent 2 agent runs: correction-amnesia-before / -after")


if __name__ == "__main__":
    main()
