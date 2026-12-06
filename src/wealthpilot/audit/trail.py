"""Append-only, hash-chained audit trail.

Every event stores the SHA-256 hash of the event before it. Changing,
deleting or reordering any past event breaks the chain, and ``verify()``
reports where. This is the same idea a blockchain uses, without the
distributed part.

The API has ``append`` but no update or delete. Events are immutable, and
``events`` returns a tuple copy.

Timestamps are *simulation* days plus a sequence number, never wall-clock
time, so the same run with the same seed produces a byte-identical log.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Iterable

GENESIS_HASH = "0" * 64


def _encode(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    if hasattr(value, "__dataclass_fields__"):
        return {k: getattr(value, k) for k in value.__dataclass_fields__}
    if hasattr(value, "items"):
        return dict(value.items())
    return repr(value)


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, default=_encode, sort_keys=True, separators=(",", ":"))


def _hash(seq: int, day: int, kind: str, payload_json: str, prev_hash: str) -> str:
    material = f"{seq}|{day}|{kind}|{payload_json}|{prev_hash}"
    return hashlib.sha256(material.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class AuditEvent:
    seq: int
    day: int
    kind: str
    payload_json: str  # canonical JSON, stored as text so the hash input is unambiguous
    prev_hash: str
    hash: str

    @property
    def payload(self) -> dict:
        return json.loads(self.payload_json)


class AuditIntegrityError(Exception):
    pass


class AuditTrail:
    def __init__(self) -> None:
        self._events: list[AuditEvent] = []

    def append(self, kind: str, payload: Any, day: int = 0) -> AuditEvent:
        seq = len(self._events)
        prev = self._events[-1].hash if self._events else GENESIS_HASH
        payload_json = canonical_json(payload)
        event = AuditEvent(seq, day, kind, payload_json, prev, _hash(seq, day, kind, payload_json, prev))
        self._events.append(event)
        return event

    @property
    def events(self) -> tuple[AuditEvent, ...]:
        return tuple(self._events)

    def __len__(self) -> int:
        return len(self._events)

    def of_kind(self, kind: str) -> list[AuditEvent]:
        return [e for e in self._events if e.kind == kind]

    @property
    def head(self) -> str:
        return self._events[-1].hash if self._events else GENESIS_HASH

    # --------------------------------------------------------------- integrity

    @staticmethod
    def verify_events(events: Iterable[AuditEvent]) -> None:
        """Raise AuditIntegrityError at the first broken link."""
        prev = GENESIS_HASH
        for i, e in enumerate(events):
            if e.seq != i:
                raise AuditIntegrityError(f"event {i}: sequence {e.seq} out of order")
            if e.prev_hash != prev:
                raise AuditIntegrityError(f"event {i}: prev_hash does not match previous event")
            if _hash(e.seq, e.day, e.kind, e.payload_json, e.prev_hash) != e.hash:
                raise AuditIntegrityError(f"event {i}: content does not match its hash (tampered)")
            prev = e.hash

    def verify(self) -> bool:
        self.verify_events(self._events)
        return True

    # ------------------------------------------------------------- persistence

    def to_jsonl(self, path: str | Path) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            for e in self._events:
                fh.write(json.dumps({"seq": e.seq, "day": e.day, "kind": e.kind, "payload": e.payload_json,
                                     "prev_hash": e.prev_hash, "hash": e.hash}, sort_keys=True) + "\n")

    @classmethod
    def from_jsonl(cls, path: str | Path) -> "AuditTrail":
        """Load and verify a persisted trail. Raises AuditIntegrityError if tampered."""
        events = []
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    r = json.loads(line)
                    events.append(AuditEvent(r["seq"], r["day"], r["kind"], r["payload"], r["prev_hash"], r["hash"]))
        cls.verify_events(events)
        trail = cls()
        trail._events = events
        return trail
