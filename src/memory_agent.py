"""Correction Amnesia — multi-session memory agent.

A multi-session memory agent that repeats a corrected mistake in a new
session. Local deterministic stand-in model, zero network, zero cost.
Spans are recorded as plain dicts behind a tiny recorder interface;
`src/sentry_exporter.py` maps them onto real Sentry Agent Tracing
spans (gen_ai.chat / memory.write / memory.retrieval, grouped by
gen_ai.conversation.id) when SENTRY_DSN is set. Offline runs send
nothing.

Bug (mode="before"): the correction is written under a canonical key and
the write span succeeds, but the next session looks the fact up by the raw
alias the user happened to say. The lookup misses, no retrieval span is
emitted for the miss, and the stand-in model silently falls back to the
stale default it was seeded with — the correction is "remembered" in
storage and forgotten in behaviour.

Fix (mode="after"): alias resolution to the canonical key, a write-through
receipt (hash-chained) returned at correction time, and a mandatory
retrieval receipt checked before answering. If the receipt is missing, its
hash does not match the stored correction, or it is not the latest receipt
issued for that key (a superseded correction replayed by a stale replica),
the agent refuses to answer from memory instead of guessing with the stale
value. Blank keys/values are rejected at write time so an empty correction
can never masquerade as a remembered fact. The receipt must also belong to
the key being asked about, so a correction misrouted under another key by a
stale replica cannot answer a different question. Keys are NFKC-normalised
(full-width IME input resolves to the same alias) and values are stripped
before hashing, so accidental padding is not part of the remembered fact.
Invisible characters (zero-width space, BOM, variation selectors,
control chars, Hangul fillers — copy-paste/IME debris)
are dropped from keys and from value edges, so they neither resurrect the
amnesia miss nor let an invisible-only key/value masquerade as a fact;
format characters inside a value (e.g. ZWJ in a name) are preserved.
Session ids must be non-blank strings (surrounding padding is trimmed):
a missing or mistyped conversation id would emit spans that can never be
correlated back to the session that wrote or asked, silently breaking the
trace the diagnosis depends on, so it is rejected before any store write
or span is emitted. Invisible-only session ids are blank for the same
reason, and invisible edge debris is trimmed like padding. Stale-default
keys are canonicalised at construction (an alias-keyed default must still
be found by the canonical lookup), conflicting duplicates are rejected,
and a blank or non-string asked key fails before any span in both modes.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from dataclasses import dataclass, field

# Raw phrasings a user might use -> canonical memory key.
ALIASES = {
    "account": "primary_account",
    "primary account": "primary_account",
    "login": "primary_account",
    "timezone": "home_timezone",
    "home timezone": "home_timezone",
    "tz": "home_timezone",
    "currency": "billing_currency",
    "billing currency": "billing_currency",
    "language": "reply_language",
    "reply language": "reply_language",
    "name": "display_name",
    "display name": "display_name",
}


# Invisible debris beyond Cf: variation selectors (Mn), combining
# grapheme joiner (Mn), control chars (Cc), Hangul fillers (Lo). Any of
# these pasted into an alias used to resurrect the amnesia miss, and
# alone as a value masqueraded as a remembered fact.
_EXTRA_INVISIBLE = frozenset(
    [chr(c) for c in range(0xFE00, 0xFE10)]          # variation selectors
    + [chr(c) for c in range(0xE0100, 0xE01F0)]      # supplementary VS
    + ["\u034f", "\u115f", "\u1160", "\u3164", "\uffa0"]
)


def _is_format_char(char: str) -> bool:
    if char.isspace():
        return False  # tab/newline are word separators, handled by split()
    return (
        unicodedata.category(char) in ("Cf", "Cc")
        or char in _EXTRA_INVISIBLE
    )


def canonical_key(raw: str) -> str:
    if not isinstance(raw, str):
        raise TypeError("correction key must be a string")
    normalised = unicodedata.normalize("NFKC", raw)
    visible = "".join(c for c in normalised if not _is_format_char(c))
    key = " ".join(visible.strip().casefold().replace("_", " ").split())
    return ALIASES.get(key, key.replace(" ", "_"))


def _clean_value(value: str) -> str:
    # Strip whitespace and invisible format chars at the edges only;
    # interior format chars (ZWJ etc.) are part of the fact.
    cleaned = value.strip()
    while cleaned and (_is_format_char(cleaned[0]) or _is_format_char(cleaned[-1])):
        cleaned = cleaned.strip(
            "".join(c for c in cleaned if _is_format_char(c))
        ).strip()
    return cleaned


def _clean_session_id(session_id: str) -> str:
    if not isinstance(session_id, str):
        raise TypeError("session id must be a string")
    # Same edge cleaning as values: whitespace and invisible format
    # debris are padding, so an invisible-only id is blank.
    cleaned = _clean_value(session_id)
    if not cleaned:
        raise ValueError("session id must not be blank")
    return cleaned


def _hash(payload: dict) -> str:
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(blob).hexdigest()[:16]


@dataclass
class SpanRecorder:
    """Local span sink; see sentry_exporter.py for the Sentry mapping."""

    spans: list = field(default_factory=list)

    def emit(self, name: str, conversation_id: str, **attributes) -> dict:
        # conversation.id last: caller attributes must not override it.
        attributes = {**attributes, "gen_ai.conversation.id": conversation_id}
        span = {
            "name": name,
            "conversation_id": conversation_id,
            "attributes": attributes,
        }
        self.spans.append(span)
        return span

    def names(self) -> list:
        return [s["name"] for s in self.spans]


@dataclass
class Correction:
    key: str
    value: str
    session_id: str
    prev_receipt: str
    receipt: str  # hash of (key, value, session_id, previous receipt)


class MemoryStore:
    def __init__(self) -> None:
        self._data: dict[str, Correction] = {}
        self._last_receipt = "genesis"
        # Latest receipt issued per key, kept apart from _data so a stale
        # replica replaying a superseded (but internally consistent)
        # correction into _data is still detected at answer time.
        self._latest_receipt_by_key: dict[str, str] = {}

    def write_correction(self, raw_key: str, value: str, session_id: str) -> Correction:
        session_id = _clean_session_id(session_id)
        key = canonical_key(raw_key)
        if not key:
            raise ValueError("correction key must not be blank")
        if not isinstance(value, str):
            raise TypeError("correction value must be a string")
        value = _clean_value(value)
        if not value:
            raise ValueError("correction value must not be blank")
        receipt = _hash(
            {
                "key": key,
                "value": value,
                "session_id": session_id,
                "prev": self._last_receipt,
            }
        )
        correction = Correction(key, value, session_id, self._last_receipt, receipt)
        self._data[key] = correction
        self._last_receipt = receipt
        self._latest_receipt_by_key[key] = receipt
        return correction

    def get(self, key: str) -> Correction | None:
        return self._data.get(key)

    def is_latest(self, correction: Correction) -> bool:
        return self._latest_receipt_by_key.get(correction.key) == correction.receipt


class MemoryAgent:
    """mode: 'before' (buggy) or 'after' (fixed)."""

    def __init__(self, mode: str, stale_defaults: dict, recorder: SpanRecorder):
        if mode not in ("before", "after"):
            raise ValueError(f"unknown mode: {mode!r}")
        self.mode = mode
        # Canonicalise default keys: answer() looks defaults up by
        # canonical key, so an alias-keyed default ("account") would
        # otherwise be silently missed and answer None as stale_default.
        self.stale_defaults = {}
        for raw_key, value in dict(stale_defaults).items():
            key = canonical_key(raw_key)
            if not key:
                raise ValueError("stale default key must not be blank")
            if key in self.stale_defaults and self.stale_defaults[key] != value:
                raise ValueError(f"conflicting stale defaults for {key!r}")
            self.stale_defaults[key] = value
        self.store = MemoryStore()
        self.recorder = recorder

    def correct(self, raw_key: str, value: str, session_id: str) -> Correction:
        correction = self.store.write_correction(raw_key, value, session_id)
        self.recorder.emit(
            "memory.write",
            correction.session_id,
            key=correction.key,
            receipt=correction.receipt,
            status="ok",
        )
        return correction

    def answer(self, raw_key: str, session_id: str) -> dict:
        session_id = _clean_session_id(session_id)
        # Validate the asked key before any span in both modes: a
        # non-string used to AttributeError in before mode, and a blank
        # key answered None/refused instead of failing like a blank write.
        asked_key = canonical_key(raw_key)
        if not asked_key:
            raise ValueError("correction key must not be blank")
        if self.mode == "before":
            # BUG: raw alias used as the storage key; a miss emits no
            # retrieval span and falls back to the stale default.
            hit = self.store.get(raw_key.strip().lower())
            if hit is not None:
                self.recorder.emit(
                    "memory.retrieval", session_id, key=hit.key, status="hit"
                )
                value, source = hit.value, "correction"
            else:
                value = self.stale_defaults.get(asked_key)
                source = "stale_default"
        else:
            key = asked_key
            hit = self.store.get(key)
            if hit is None:
                self.recorder.emit(
                    "memory.retrieval", session_id, key=key, status="miss"
                )
                return self._refuse(session_id, key, "no_correction_on_file")
            receipt_ok = self._verify(hit, key)
            self.recorder.emit(
                "memory.retrieval",
                session_id,
                key=key,
                status="hit" if receipt_ok else "receipt_mismatch",
                receipt=hit.receipt,
            )
            if not receipt_ok:
                return self._refuse(session_id, key, "receipt_mismatch")
            value, source = hit.value, "correction"

        self.recorder.emit(
            "gen_ai.chat",
            session_id,
            model="local-stand-in",
            input_tokens=120,
            output_tokens=50,
            source=source,
        )
        return {"value": value, "source": source, "refused": False}

    def _verify(self, correction: Correction, expected_key: str) -> bool:
        if correction.key != expected_key:
            return False
        expected = _hash(
            {
                "key": correction.key,
                "value": correction.value,
                "session_id": correction.session_id,
                "prev": correction.prev_receipt,
            }
        )
        return expected == correction.receipt and self.store.is_latest(correction)

    def _refuse(self, session_id: str, key: str, reason: str) -> dict:
        self.recorder.emit(
            "gen_ai.chat",
            session_id,
            model="local-stand-in",
            input_tokens=120,
            output_tokens=0,
            source="refused",
            reason=reason,
        )
        return {"value": None, "source": "refused", "refused": True, "reason": reason}
