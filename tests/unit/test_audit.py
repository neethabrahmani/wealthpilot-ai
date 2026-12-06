from dataclasses import replace
from decimal import Decimal

import pytest

from wealthpilot.audit import AuditIntegrityError, AuditTrail
from wealthpilot.domain import Side


def sample_trail() -> AuditTrail:
    t = AuditTrail()
    t.append("A", {"x": Decimal("1.10"), "side": Side.BUY}, day=0)
    t.append("B", {"tags": frozenset({"b", "a"})}, day=1)
    t.append("C", {"n": 3}, day=1)
    return t


def test_chain_verifies_and_links():
    t = sample_trail()
    assert t.verify()
    ev = t.events
    assert ev[0].prev_hash == "0" * 64
    assert all(ev[i].prev_hash == ev[i - 1].hash for i in range(1, len(ev)))
    assert ev[0].payload == {"x": "1.10", "side": "buy"}


def test_deterministic_hashes():
    assert sample_trail().head == sample_trail().head


def test_no_mutation_api():
    t = sample_trail()
    assert not hasattr(t, "delete") and not hasattr(t, "update")
    events = t.events
    assert isinstance(events, tuple)
    with pytest.raises(AttributeError):
        events[0].kind = "X"  # type: ignore[misc]


@pytest.mark.parametrize("mutate", [
    lambda ev: ev.__setitem__(1, replace(ev[1], payload_json='{"tags":["hacked"]}')),
    lambda ev: ev.__setitem__(1, replace(ev[1], day=99)),
    lambda ev: ev.pop(1),                       # deletion
    lambda ev: ev.reverse(),                    # reordering
])
def test_tampering_detected(mutate):
    t = sample_trail()
    t._events = list(t._events)  # simulate an attacker with memory access
    mutate(t._events)
    with pytest.raises(AuditIntegrityError):
        t.verify()


def test_jsonl_roundtrip_and_file_tamper(tmp_path):
    t = sample_trail()
    path = tmp_path / "audit.jsonl"
    t.to_jsonl(path)
    loaded = AuditTrail.from_jsonl(path)
    assert loaded.head == t.head
    text = path.read_text().replace('\\"n\\":3', '\\"n\\":4')
    assert text != path.read_text()
    path.write_text(text)
    with pytest.raises(AuditIntegrityError):
        AuditTrail.from_jsonl(path)
