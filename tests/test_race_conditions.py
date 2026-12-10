"""Race conditions under true concurrency.

``TestClient`` runs the app on its own event loop and serialises requests, so
the tests in ``test_concurrency.py`` cannot expose a real race. These tests
drive the :class:`Orchestrator` directly with genuinely interleaved tasks and
an ``await`` inside the pipeline, which is where a double-spend would show.

The bugs covered here were found by an adversarial review of the ordering
logic:

* a seq was not claimed atomically with the "process" decision, so two
  concurrent deliveries of the same event both processed it;
* a buffered event was processed by both the direct path and the background
  sweeper;
* PAYLOAD_MISMATCH was not detected while the first copy was still in flight.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app import ordering
from app.orchestrator import Orchestrator
from app.session import SessionStore
from tests.conftest import clone, config, customer, login, session_start, transfer


def make_event(seq: int, **overrides) -> dict:
    event = session_start(
        session_id="S-014",
        accounts=[{"account_id": "A-113", "customer_id": "C-113", "balance": 80000}],
        gap_timeout_ms=300,
    )
    del event["config"]["rules"]
    event["config"]["rules"] = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [],
    }
    start = {"session_id": "S-014", "seq": seq, "type": "TRANSFER",
             "ts": f"2026-12-10T23:{10 + seq:02d}:00+06:00",
             "received_at": f"2026-12-10T23:{10 + seq:02d}:00+06:00",
             "customer": customer(), "account_id": "A-113", "amount": 1000,
             "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
             "counterparty": {"account_id": "X-1", "bank": "E", "name": "N",
                              "first_seen": None}}
    start.update(overrides)
    return start


def start_event() -> dict:
    return session_start(
        session_id="S-014",
        accounts=[{"account_id": "A-113", "customer_id": "C-113", "balance": 80000}],
        gap_timeout_ms=300,
    )


class SlowOrchestrator(Orchestrator):
    """An orchestrator that yields inside the pipeline.

    It makes the window between "the seq is due" and "the response is
    stored" wide enough for a competing request to slip in -- exactly the
    race the real rush hour would produce.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.process_calls: list[int] = []

    async def _process(self, session, payload, event_type):
        self.process_calls.append(payload["seq"])
        await asyncio.sleep(0.05)
        return await super()._process(session, payload, event_type)


# ---------------------------------------------------------------------------
# The same seq delivered many times at once
# ---------------------------------------------------------------------------


async def test_concurrent_duplicates_process_once():
    """30 concurrent deliveries of one seq must apply the money effect once."""
    orch = SlowOrchestrator(SessionStore())
    await orch.decide(json.dumps(start_event()).encode())

    results = await asyncio.gather(
        *[
            orch.decide(json.dumps(make_event(2)).encode())
            for _ in range(30)
        ]
    )

    assert orch.process_calls.count(2) == 1, (
        f"the event was processed {orch.process_calls.count(2)} times"
    )
    balances = {body["balance_after"] for _, body in results}
    assert balances == {79000}, f"expected one debit, got balances {balances}"
    assert all(status == 200 for status, _ in results)


async def test_concurrent_duplicates_all_get_the_same_answer():
    orch = SlowOrchestrator(SessionStore())
    await orch.decide(json.dumps(start_event()).encode())

    results = await asyncio.gather(
        *[
            orch.decide(json.dumps(make_event(2)).encode())
            for _ in range(10)
        ]
    )

    bodies = {json.dumps(body, sort_keys=True) for _, body in results}
    assert len(bodies) == 1, "duplicates must all get the identical response"


# ---------------------------------------------------------------------------
# PAYLOAD_MISMATCH while the first copy is in flight
# ---------------------------------------------------------------------------


async def test_payload_mismatch_while_in_flight():
    """A different payload for an in-flight seq is a mismatch, not a second debit."""
    orch = SlowOrchestrator(SessionStore())
    await orch.decide(json.dumps(start_event()).encode())

    results = await asyncio.gather(
        orch.decide(json.dumps(make_event(2, amount=1000)).encode()),
        orch.decide(json.dumps(make_event(2, amount=9999)).encode()),
        return_exceptions=True,
    )

    statuses = []
    for result in results:
        if isinstance(result, Exception):
            statuses.append(("error", str(result)))
        else:
            statuses.append(("ok", result[0]))

    assert orch.process_calls.count(2) == 1, "the seq was processed twice"

    # At least one of them must be the mismatch.
    errors = [s for s in statuses if s[0] == "error"]
    assert errors, f"expected a PAYLOAD_MISMATCH, got {statuses}"
    assert "PAYLOAD_MISMATCH" in errors[0][1]

    session = await orch.store.get("S-014")
    assert session.balances["A-113"] == 79000, "the balance was debited twice"


# ---------------------------------------------------------------------------
# The sweeper and the direct path must not both process a buffered event
# ---------------------------------------------------------------------------


async def test_sweeper_and_direct_path_do_not_double_process():
    """A buffered event must not be processed by both the sweeper and a caller."""
    orch = SlowOrchestrator(SessionStore())
    await orch.decide(json.dumps(start_event()).encode())

    # seq 3 arrives first and waits for the missing seq 2.
    waiter = asyncio.create_task(orch.decide(json.dumps(make_event(3)).encode()))
    await asyncio.sleep(0.05)

    # Now seq 2 arrives, which unblocks seq 3.
    await orch.decide(json.dumps(make_event(2)).encode())
    await asyncio.wait_for(waiter, timeout=5)

    assert orch.process_calls.count(3) == 1, (
        f"seq 3 was processed {orch.process_calls.count(3)} times"
    )

    session = await orch.store.get("S-014")
    # 80000 - 1000 (seq 2) - 1000 (seq 3) = 78000
    assert session.balances["A-113"] == 78000


async def test_no_duplicate_processing_under_a_burst():
    """A burst of mixed events and duplicates must process each seq once."""
    orch = SlowOrchestrator(SessionStore())
    await orch.decide(json.dumps(start_event()).encode())

    events = []
    for seq in range(2, 12):
        events.append(make_event(seq))
        events.append(make_event(seq))  # a duplicate for every event

    results = await asyncio.gather(
        *[orch.decide(json.dumps(e).encode()) for e in events]
    )

    processed = [s for s in orch.process_calls]
    assert len(processed) == len(set(processed)), (
        f"some seq was processed twice: {processed}"
    )
    assert set(processed) == set(range(2, 12))

    session = await orch.store.get("S-014")
    assert session.balances["A-113"] == 80000 - 10 * 1000
    assert all(status == 200 for status, _ in results)


# ---------------------------------------------------------------------------
# The due seq never moves backwards
# ---------------------------------------------------------------------------


async def test_next_expected_seq_never_moves_backwards():
    orch = SlowOrchestrator(SessionStore())
    await orch.decide(json.dumps(start_event()).encode())

    await asyncio.gather(
        *[
            orch.decide(json.dumps(make_event(seq)).encode())
            for seq in range(2, 8)
        ]
    )

    session = await orch.store.get("S-014")
    assert session.next_expected_seq >= 8


async def test_pending_buffer_is_drained():
    """A buffered event must not stay in the pending map forever."""
    orch = SlowOrchestrator(SessionStore())
    await orch.decide(json.dumps(start_event()).encode())

    waiter = asyncio.create_task(orch.decide(json.dumps(make_event(3)).encode()))
    await asyncio.sleep(0.05)
    await orch.decide(json.dumps(make_event(2)).encode())
    await asyncio.wait_for(waiter, timeout=5)

    session = await orch.store.get("S-014")
    assert session.pending == {}, f"pending still holds {session.pending}"
    assert session.in_flight == {}, f"in_flight still holds {session.in_flight}"
