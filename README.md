# Correction Amnesia

A multi-session memory agent that kept repeating a mistake the user had
already corrected — and the Sentry Agent Tracing evidence that showed why.

Built for the Sentry Agent Tracing Challenge (DEV/MLH × Sentry,
deadline 2026-12-28 15:59 CST). Stdlib-only Python, zero network,
zero cost. The model is a deterministic local stand-in (disclosed);
the Sentry traces sent from the free Developer plan are real events.

## The bug

Session 1: the user corrects a fact. The agent writes the correction
down, the `memory.write` span succeeds, and it replies "got it".

Session 2: asked again, the lookup runs and quietly misses, and the
model answers with the old value. Nothing errors. In Sentry's
Conversations/Agent Runs view the two runs sit side by side with the
same four spans each; the only difference is one boolean on the
`memory.retrieval` span: `memory.hit=false` in the before run,
`memory.hit=true` in the after run (`memory.key=user-correction`,
`status=ok` in both). The write was never broken — the read path was
failing silently until traced, and only the hit flag showed it.

| Span | Before (buggy) | After (fixed) |
|---|---|---|
| `gen_ai.invoke_agent` | present | present |
| `memory.write` | present (150ms) | present (150ms) |
| `memory.retrieval` | `memory.hit=false`, `memory.key=user-correction`, `status=ok` (150ms) | `memory.hit=true`, `memory.key=user-correction`, `status=ok` (150ms) |
| `gen_ai.chat` | old uncorrected answer | answer uses stored correction |
| **Total** | **4 spans** | **4 spans (8 across both runs)** |

The Sentry screenshots (both waterfalls and both conversations) are in
the DEV post. `python3 -m src.span_table` regenerates this span
comparison from `span_plan()` in code.

## The fix

The local agent harness demonstrates the fix in three layers:

1. **Alias resolution before lookup** — NFKC normalisation, invisible
   character stripping, alias → canonical key.
2. **Hash-chained write-through receipt** — every correction returns a
   receipt chained to the previous one; tampered, superseded/replayed,
   or cross-key-misrouted values fail verification.
3. **Mandatory retrieval receipt before answering** — no valid receipt,
   no answer. The agent refuses instead of guessing with a stale value.

## Results (reproduce offline)

    python3 -I -m unittest discover -s tests -v   # 27 tests
    python3 -m src.benchmark                      # before 8/10 -> after 0/10
    python3 -m src.ablation                       # ablation + performance

| Variant | Repeated mistakes (10 cases) | Bad answers (4 adversarial) |
|---|---|---|
| before (bug) | 8/10 | 4/4 |
| alias resolution only | 0/10 | 4/4 |
| alias + receipt, stale fallback | 0/10 | 4/4 |
| **full (alias + receipt + refuse)** | **0/10** | **0/4 (4 refusals)** |

Alias resolution alone fixes the repeats; the receipt + refuse layer is
what stops tampered, replayed, misrouted, or missing corrections from
being answered as fact.

Performance (local stand-in, 2,000 runs per variant, per `answer()` call;
absolute values vary by machine, re-run `python3 -m src.ablation`):
both medians are on the order of ten microseconds; the fix costs a few
microseconds per answer. Token fields are stand-in values: each
exported run shows Tokens 170 in the Sentry UI (120 in / 50 out) and
an estimated cost of <$0.01 (actual $0, free plan).

## Layout

- `src/memory_agent.py` — agent, store, receipts, span recorder
  (`SpanRecorder.emit` is the seam where the Sentry exporter attaches:
  `gen_ai.chat`, `memory.write`, `memory.retrieval` spans grouped by
  `gen_ai.conversation.id`)
- `src/benchmark.py` — 10 correction cases, fictional values only
- `src/sentry_exporter.py` — before/after Agent Runs exporter (DSN via
  env); `span_plan()` reproduces the shape and attributes of the two
  sent runs (4 spans each, `memory.hit` false → true)
- `src/span_table.py` — regenerates the span comparison table above
  from `span_plan()` (offline)
- `src/ablation.py` — variant ablation + performance measurement
- `tests/` — 27 tests incl. mutation/adversarial cases
