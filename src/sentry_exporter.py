"""Map local spans onto real Sentry Agent Tracing spans.

Usage (free Developer plan, DSN from your own Sentry project):

    SENTRY_DSN=https://... python3 -m src.sentry_exporter

Sends two Agent Runs — correction-amnesia-before (buggy) and
correction-amnesia-after (fixed) — each one conversation
(gen_ai.conversation.id) containing the correction session and the
follow-up ask, with memory.write / memory.retrieval / gen_ai.chat
spans. Without SENTRY_DSN (or sentry_sdk) it prints the span plan
as JSON and sends nothing. No DSN is hard-coded or logged.

Span accounting (pinned by tests/test_exporter_evidence.py):
  before: gen_ai.invoke_agent + memory.write + gen_ai.chat = 3
          (the retrieval miss emits NO memory.retrieval span —
          that absence is the diagnostic signature)
  after:  gen_ai.invoke_agent + memory.write + memory.retrieval
          + gen_ai.chat = 4
  total across both runs: 7 spans including the 2 transactions.
"""
from __future__ import annotations

import json
import os

from .memory_agent import MemoryAgent, SpanRecorder

# Local recorder attribute -> Sentry gen_ai semantic attribute.
# Original keys are kept alongside so nothing is lost in mapping.
_GEN_AI_ATTRIBUTE_MAP = {
    "model": "gen_ai.request.model",
    "input_tokens": "gen_ai.usage.input_tokens",
    "output_tokens": "gen_ai.usage.output_tokens",
}


def _scenario(mode: str) -> tuple[SpanRecorder, dict]:
    recorder = SpanRecorder()
    agent = MemoryAgent(mode, {"primary_account": "old@example.test"}, recorder)
    conversation = f"correction-amnesia-{mode}"
    agent.correct("primary account", "new@example.test", conversation)
    result = agent.answer("account", conversation)
    return recorder, result


def _mapped_attributes(span: dict) -> dict:
    attributes = dict(span["attributes"])
    for local_key, sentry_key in _GEN_AI_ATTRIBUTE_MAP.items():
        if local_key in attributes:
            attributes[sentry_key] = attributes[local_key]
    return attributes


def span_plan() -> dict:
    """Deterministic, offline description of exactly what would be sent.

    This is the single source of truth for span counts/names/statuses
    quoted anywhere else; regenerate evidence from it, never by hand.
    """
    runs = {}
    for mode in ("before", "after"):
        recorder, result = _scenario(mode)
        children = [
            {
                "name": span["name"],
                "status": span["attributes"].get("status"),
                "attributes": _mapped_attributes(span),
            }
            for span in recorder.spans
        ]
        runs[mode] = {
            "conversation_id": f"correction-amnesia-{mode}",
            "transaction": "gen_ai.invoke_agent",
            "child_spans": children,
            "span_count_including_transaction": 1 + len(children),
            "answer": {
                "value": result["value"],
                "source": result["source"],
                "refused": result["refused"],
            },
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
