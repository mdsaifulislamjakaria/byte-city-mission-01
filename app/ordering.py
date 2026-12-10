"""Out-of-order sequencing with a gap timeout (Problem Statement §6, §6.2).

The grader may deliver a night's events out of order, twice, late, or never.
A service must put the night back in order itself and never wait forever.

Model
-----
``session.next_expected_seq`` is the seq that is **due for processing right
now**. It starts at 1 (SESSION_START) and moves forward one step at a time.

* An event whose seq is **greater than** the due seq is **buffered** in
  ``session.pending`` and waits.
* An event whose seq **equals** the due seq is processed immediately.
* When the due seq does not arrive within ``config.gap_timeout_ms``
  (1500 ms in every night), the due seq is **skipped**: it moves to
  ``session.skipped_seqs`` and the due seq advances.
* If a skipped seq shows up later (the grader's late copy, which arrives at
  least 4 s after the slot was given up) the answer is ``409 STALE_SEQ``.
* A seq that was already processed is a **duplicate**: we replay the stored
  first response. If the payload differs it is ``409 PAYLOAD_MISMATCH``.

Claiming
--------
A seq is **claimed** under the session lock before the money pipeline runs.
The claim is what makes the whole thing safe under the grader's rush hour:

* A concurrent duplicate of the same seq finds the claim, waits for the
  owner to finish, and then replays the owner's response. Without this the
  same event would be processed twice and the money debited twice.
* A concurrent delivery of the same seq with a *different* payload is
  rejected with PAYLOAD_MISMATCH as soon as the claim is seen, even if the
  first response has not been stored yet.

Waiting for a gap never holds the session lock: the caller sleeps outside
the critical section (see ``app.orchestrator``), so a slow event cannot
stall the rest of the night.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

from . import errors
from .session import (
    GAP_POLL_INTERVAL_S,
    InFlight,
    PendingEvent,
    Session,
    StoredResponse,
    digest,
)


@dataclass
class SeqDecision:
    """What the orchestrator should do with an incoming event."""

    #: "process" -- this event is next in line and must be handled.
    #: "replay"  -- a duplicate; ``stored`` holds the original response.
    kind: str
    stored: StoredResponse | None = None
    #: Set when the caller claimed the seq and therefore owns it.
    claim: InFlight | None = None


async def await_turn(session: Session, seq: int, payload: dict[str, Any]) -> SeqDecision:
    """Wait until ``seq`` is due for processing, then report what to do.

    Raises ``ApiError`` for STALE_SEQ and PAYLOAD_MISMATCH.
    """
    payload_digest = digest(payload)

    while True:
        async with session.lock:
            # Already processed: a duplicate delivery.
            stored = session.responses.get(seq)
            if stored is not None:
                if stored.payload_digest != payload_digest:
                    raise errors.payload_mismatch(
                        f"seq {seq} already seen with a different payload"
                    )
                return SeqDecision(kind="replay", stored=stored)

            # Another request is processing this seq right now.
            flight = session.in_flight.get(seq)
            if flight is not None:
                if flight.payload_digest != payload_digest:
                    raise errors.payload_mismatch(
                        f"seq {seq} is in flight with a different payload"
                    )
                # A duplicate of the same payload: wait for the owner and
                # replay its answer.
                waiter = flight.done
            else:
                # We gave up on this seq: it is stale.
                if seq in session.skipped_seqs:
                    raise errors.stale_seq(f"seq {seq} was skipped after the gap timeout")

                # Ahead of the due seq: buffer and wait for the gap to close.
                if seq > session.next_expected_seq:
                    session.pending.setdefault(
                        seq,
                        PendingEvent(
                            seq=seq,
                            payload=payload,
                            payload_digest=payload_digest,
                            received_at=time.monotonic(),
                        ),
                    )
                    # Start the gap clock if it is not already running.
                    if session.gap_deadline is None:
                        session.gap_deadline = time.monotonic() + session.gap_timeout_s
                    deadline = session.gap_deadline
                    waiter = None
                elif seq < session.next_expected_seq:
                    # Behind the night and never processed: the seq was
                    # consumed by an event that no longer exists.
                    raise errors.stale_seq(f"seq {seq} is behind the night")
                else:
                    # seq == next_expected_seq: this event is due. Claim it
                    # atomically so no other request can process it too.
                    claim = InFlight(seq=seq, payload_digest=payload_digest)
                    session.in_flight[seq] = claim
                    # The event is no longer waiting in the buffer.
                    session.pending.pop(seq, None)
                    session.gap_deadline = None
                    return SeqDecision(kind="process", claim=claim)

        # --- wait for the owner (duplicate) or for the gap to close --------
        if waiter is not None:
            await waiter.wait()
            continue

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            # The gap expired while we waited; try to skip it and re-check.
            await skip_gap_if_expired(session)
            continue
        await asyncio.sleep(min(remaining, GAP_POLL_INTERVAL_S))


async def complete_claim(
    session: Session,
    seq: int,
    claim: InFlight,
    status: int,
    body: dict[str, Any],
    payload_digest: str,
) -> None:
    """Store the response for a claimed seq and release the claim."""
    async with session.lock:
        stored = StoredResponse(status=status, body=body, payload_digest=payload_digest)
        session.responses[seq] = stored
        session.in_flight.pop(seq, None)
        claim.result = stored
        claim.done.set()


async def release_claim(session: Session, seq: int, claim: InFlight) -> None:
    """Release a claim without storing a response.

    Used when the owner fails before it produced an answer, so the seq can
    be retried by the grader.
    """
    async with session.lock:
        session.in_flight.pop(seq, None)
        claim.result = None
        claim.done.set()


async def advance_after_processing(session: Session, seq: int) -> None:
    """Move the due seq forward after ``seq`` has been handled.

    The gap clock is only started when an event is *actually blocked* waiting
    for the due seq. A seq that is merely due (because the event that should
    fill it was rejected with a 400 and never consumed its turn) must not be
    skipped -- Problem Statement §8.4 says an invalid event "does not take
    its seq's turn", and the grader may resend a valid event with that seq.
    """
    async with session.lock:
        # Never move the due seq backwards.
        if seq + 1 > session.next_expected_seq:
            session.next_expected_seq = seq + 1
        session.gap_deadline = None

        # Only start waiting if something is actually blocked on a later seq.
        if any(
            pending_seq > session.next_expected_seq for pending_seq in session.pending
        ):
            session.gap_deadline = time.monotonic() + session.gap_timeout_s




async def skip_gap_if_expired(session: Session) -> bool:
    """Skip the due seq if the gap timeout has expired.

    Returns True when at least one seq was skipped. The skipped seqs are
    remembered so a late copy of one of them can be rejected with STALE_SEQ.

    A **run** of consecutive missing seqs is one gap, not many: the clock
    that was already running for the first missing seq has expired, so
    everything up to the next seq we actually have is missing too. Paying the
    gap timeout once per skipped seq would make a night crawl whenever the
    grader dropped a block of events.
    """
    async with session.lock:
        if session.gap_deadline is None:
            return False
        if time.monotonic() < session.gap_deadline:
            return False

        # Skip every seq up to the next one we actually hold. The seqs we
        # hold are in ``pending`` (buffered) or already processed.
        target = _next_held_seq(session)
        for missing in range(session.next_expected_seq, target):
            session.skipped_seqs.add(missing)
        session.next_expected_seq = target
        session.gap_deadline = None

        # Only keep waiting if something is still blocked on a later seq.
        if any(
            pending_seq > session.next_expected_seq for pending_seq in session.pending
        ):
            session.gap_deadline = time.monotonic() + session.gap_timeout_s

        return True


def _next_held_seq(session: Session) -> int:
    """The first seq at or after the due seq that we actually have.

    A seq is "held" if it is buffered in ``pending`` (it arrived early and is
    waiting for its turn) or already processed. Everything between the due
    seq and the first held seq is missing and can be skipped in one go.
    """
    candidates = [seq for seq in session.pending if seq >= session.next_expected_seq]
    for seq in session.responses:
        if seq >= session.next_expected_seq:
            candidates.append(seq)
    if not candidates:
        return session.next_expected_seq
    return min(candidates)


async def skip_expired_gaps(session: Session) -> int:
    """Skip any expired gap, repeatedly (a run of missing seqs).

    Used by the background gap sweeper so that a night keeps moving even
    when no further events arrive.
    """
    skipped = 0
    while await skip_gap_if_expired(session):
        skipped += 1
    return skipped
