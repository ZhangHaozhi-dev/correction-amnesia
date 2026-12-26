# Correction Amnesia

A multi-session memory agent that kept repeating a mistake the user had
already corrected — and the Sentry Agent Tracing evidence that showed why.

Built for the Sentry Agent Tracing Challenge (DEV/MLH × Sentry,
deadline 2026-12-28 15:59 CST). Stdlib-only Python, zero network,
zero cost. The model is a deterministic local stand-in (disclosed);
the Sentry traces sent from the free Developer plan are real events.

## The bug

Session 1: the user corrects a fact ("use the new account, not the old
one"). The agent writes the correction under a canonical key, the
`memory.write` span succeeds, and it replies "got it".

Session 2: asked again in natural phrasing, the agent looks the fact up
by the raw alias the user happened to say. The lookup misses, **no
retrieval span is emitted for the miss**, and the model silently falls
back to the stale default. The write was never broken — the read path
was failing silently until traced. In Sentry's Conversations/Agent Runs view
the two runs sit side by side: write span present in both, retrieval span
absent in the before run and present (status=hit) in the after run, answer
stale vs corrected.

| Span | Before (buggy) | After (fixed) |
|---|---|---|
| `gen_ai.invoke_agent` | present | present |
| `memory.write` | status=ok | status=ok |
| `memory.retrieval` | **absent — miss emitted no span** | status=hit |
| `gen_ai.chat` | source=stale_default | source=correction |
| **Total** | **3 spans** | **4 spans (7 across both runs)** |

![Before/after span plan: retrieval absent before, status=hit after](assets/span-comparison-local.svg)

*Local diagram generated from code (`python3 -m src.span_table`), not a
Sentry screenshot. The Sentry conversation screenshot is in the DEV post.*

## The fix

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
both medians are on the order of ten microseconds (before
2 spans, after 3 spans; after runs a few µs slower). Token fields are stand-in values (local harness
42 in / 8 out); the Sentry UI shows Tokens 170 and estimated cost
<$0.01 for the exported after run (actual $0, free plan). The fix costs a few microseconds and one extra span per answer.

## Layout

- `src/memory_agent.py` — agent, store, receipts, span recorder
  (`SpanRecorder.emit` is the seam where the Sentry exporter attaches:
  `gen_ai.chat`, `memory.write`, `memory.retrieval` spans grouped by
  `gen_ai.conversation.id`)
- `src/benchmark.py` — 10 correction cases, fictional values only
- `src/sentry_exporter.py` — before/after Agent Runs exporter (DSN via env)
- `src/span_table.py` — regenerates the span comparison table/diagram below
  from `span_plan()` (offline; `python3 -m src.span_table --svg assets/span-comparison-local.svg`)
- `src/ablation.py` — variant ablation + performance measurement
- `tests/` — 27 tests incl. mutation/adversarial cases
