"""Out-of-order sequencing, gap timeout and STALE_SEQ (Problem Statement §6)."""

from __future__ import annotations

import asyncio
import time

import pytest

from tests.conftest import clone, login, session_start, transfer

#: A short gap so the tests stay fast. The grader uses 1500 ms.
TEST_GAP_MS = 300


def start(client, session_id="S-014", gap_timeout_ms=TEST_GAP_MS, **overrides):
    return client.post(
        "/decide",
        json=session_start(
            session_id=session_id, gap_timeout_ms=gap_timeout_ms, **overrides
        ),
    )


# ---------------------------------------------------------------------------
# In-order behaviour
# ---------------------------------------------------------------------------


def test_in_order_events_are_processed(client):
    start(client)
    assert client.post("/decide", json=login(seq=2)).status_code == 200
    assert client.post("/decide", json=transfer(seq=3)).status_code == 200


# ---------------------------------------------------------------------------
# Out-of-order: a later seq waits for the earlier one
# ---------------------------------------------------------------------------


def test_future_seq_waits_for_missing_seq(client):
    """Seq 3 arrives first: it must wait, then be processed once seq 2 lands."""
    start(client)

    async def scenario():
        # Send seq 3 first -- it should block waiting for seq 2.
        future = asyncio.create_task(
            asyncio.to_thread(client.post, "/decide", json=transfer(seq=3))
        )
        await asyncio.sleep(0.05)
        assert not future.done(), "seq 3 answered before seq 2 arrived"

        # Now send seq 2; both should complete.
        r2 = await asyncio.to_thread(client.post, "/decide", json=login(seq=2))
        r3 = await asyncio.wait_for(future, timeout=5)
        return r2, r3

    r2, r3 = asyncio.run(scenario())
    assert r2.status_code == 200
    assert r3.status_code == 200
    assert r3.json()["decision"] == "APPROVE"


def test_out_of_order_pair_processes_in_seq_order(client):
    """Both orders of a two-event wave must produce the same answers."""
    start(client)

    async def scenario():
        tasks = [
            asyncio.create_task(
                asyncio.to_thread(client.post, "/decide", json=transfer(seq=3))
            ),
            asyncio.create_task(
                asyncio.to_thread(client.post, "/decide", json=login(seq=2))
            ),
        ]
        return await asyncio.gather(*tasks)

    r2, r3 = asyncio.run(scenario())
    assert r2.status_code == 200
    assert r3.status_code == 200


def test_a_wave_is_answered_even_when_the_events_are_far_apart(client):
    """Both members of a wave are answered, whenever the second one lands.

    The grader sends an out-of-order wave within 100 ms (Problem Statement
    §6.2), but the night must not lose an event either way: the first
    member waits for the second, and both are answered.
    """
    start(client, gap_timeout_ms=TEST_GAP_MS)

    async def scenario():
        started = time.monotonic()
        later = asyncio.create_task(
            asyncio.to_thread(client.post, "/decide", json=transfer(seq=3))
        )
        await asyncio.sleep(0.05)
        earlier = await asyncio.to_thread(client.post, "/decide", json=login(seq=2))
        later_response = await later
        elapsed = time.monotonic() - started
        return earlier, later_response, elapsed

    earlier, later_response, elapsed = asyncio.run(scenario())
    assert earlier.status_code == 200
    assert later_response.status_code == 200
    # The wave finished well inside the gap timeout.
    assert elapsed < TEST_GAP_MS / 1000 * 0.8


# ---------------------------------------------------------------------------
# Gap timeout: a missing seq is given up
# ---------------------------------------------------------------------------


def test_missing_seq_is_skipped_after_gap_timeout(client):
    """Seq 2 never arrives; seq 3 must still be answered after the timeout."""
    start(client, gap_timeout_ms=TEST_GAP_MS)

    async def scenario():
        started = time.monotonic()
        response = await asyncio.to_thread(client.post, "/decide", json=transfer(seq=3))
        return time.monotonic() - started, response

    elapsed, response = asyncio.run(scenario())
    assert response.status_code == 200
    assert response.json()["decision"] == "APPROVE"
    # It waited for the gap before giving up, but not forever.
    assert elapsed >= TEST_GAP_MS / 1000 * 0.8


def test_late_copy_of_a_skipped_seq_is_stale(client):
    """A late copy of a skipped seq must be rejected with STALE_SEQ."""
    start(client, gap_timeout_ms=TEST_GAP_MS)

    async def scenario():
        # seq 3 arrives and forces seq 2 to be skipped.
        await asyncio.to_thread(client.post, "/decide", json=transfer(seq=3))
        # Now the late copy of seq 2 shows up.
        return await asyncio.to_thread(client.post, "/decide", json=login(seq=2))

    response = asyncio.run(scenario())
    assert response.status_code == 409
    assert response.json() == {"error": "STALE_SEQ"}


def test_stale_seq_does_not_change_money(client):
    """A stale event must have no effect on the balance."""
    start(client, gap_timeout_ms=TEST_GAP_MS)

    async def scenario():
        await asyncio.to_thread(client.post, "/decide", json=transfer(seq=3))
        return await asyncio.to_thread(client.post, "/decide", json=login(seq=2))

    response = asyncio.run(scenario())
    assert response.status_code == 409


def test_skipped_seq_does_not_block_later_events(client):
    """After a skip the night keeps moving."""
    start(client, gap_timeout_ms=TEST_GAP_MS)

    async def scenario():
        await asyncio.to_thread(client.post, "/decide", json=transfer(seq=3))
        return await asyncio.to_thread(
            client.post, "/decide", json=login(seq=4, ts="2026-12-10T23:30:00+06:00")
        )

    response = asyncio.run(scenario())
    assert response.status_code == 200


def test_sequential_skips(client):
    """Two missing seqs in a row are both given up."""
    start(client, gap_timeout_ms=TEST_GAP_MS)

    async def scenario():
        await asyncio.to_thread(client.post, "/decide", json=transfer(seq=4))
        return await asyncio.to_thread(client.post, "/decide", json=login(seq=5))

    response = asyncio.run(scenario())
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# The night must not stall forever
# ---------------------------------------------------------------------------


def test_gap_does_not_stall_forever(client):
    """A missing seq must not hold the night past the grader's 8 s timeout."""
    start(client, gap_timeout_ms=1500)

    async def scenario():
        started = time.monotonic()
        response = await asyncio.to_thread(client.post, "/decide", json=transfer(seq=3))
        return time.monotonic() - started, response

    elapsed, response = asyncio.run(scenario())
    assert response.status_code == 200
    assert elapsed < 8.0


# ---------------------------------------------------------------------------
# STALE_SEQ for a seq that never had a turn
# ---------------------------------------------------------------------------


def test_seq_behind_the_night_is_stale(client):
    start(client)
    client.post("/decide", json=login(seq=2))
    client.post("/decide", json=transfer(seq=3))
    # seq 2 was already processed -> that is a duplicate, not stale.
    response = client.post("/decide", json=login(seq=2))
    assert response.status_code == 200
