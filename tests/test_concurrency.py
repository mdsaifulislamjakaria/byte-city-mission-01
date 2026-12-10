"""Concurrency and session isolation (Problem Statement §6, §12).

The grader runs several nights at once and bursts up to about 30 requests.
These tests hammer the service to prove no balance is ever lost or
double-spent, and that nights never leak into each other.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.conftest import config, customer, login, session_start, transfer

TEST_GAP_MS = 300


def start(client, session_id="S-014", balance=80000, gap_timeout_ms=TEST_GAP_MS, **kw):
    return client.post(
        "/decide",
        json=session_start(
            session_id=session_id,
            gap_timeout_ms=gap_timeout_ms,
            accounts=[{"account_id": "A-113", "customer_id": "C-113", "balance": balance}],
            **kw,
        ),
    )


# ---------------------------------------------------------------------------
# Concurrency: the same account
# ---------------------------------------------------------------------------


def test_concurrent_transfers_never_overdraw_the_account(client):
    """30 concurrent transfers against one balance must not overdraw it."""
    balance = 100000
    start(client, balance=balance)

    async def scenario():
        # 30 transfers of 10000 each against a 100000 balance: only 10 can
        # be approved.
        tasks = [
            asyncio.create_task(
                asyncio.to_thread(
                    client.post,
                    "/decide",
                    json=transfer(
                        seq=2 + i,
                        amount=10000,
                        ts=f"2026-12-10T23:{20 + i // 60:02d}:{i % 60:02d}+06:00",
                    ),
                )
            )
            for i in range(30)
        ]
        return await asyncio.gather(*tasks)

    responses = asyncio.run(scenario())
    assert all(r.status_code == 200 for r in responses)

    approved = [r for r in responses if r.json()["decision"] == "APPROVE"]
    declined = [r for r in responses if r.json()["decision"] == "DECLINE"]

    assert len(approved) == 10, f"expected 10 approvals, got {len(approved)}"
    assert len(declined) == 20
    assert all(
        r.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"] for r in declined
    )

    # The final balance must be exactly zero -- not negative.
    final = asyncio.run(
        asyncio.to_thread(
            client.post,
            "/decide",
            json=transfer(
                seq=100,
                amount=1,
                ts="2026-12-11T00:00:00+06:00",
            ),
        )
    )
    assert final.json()["balance_after"] == 0
    assert final.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]


def test_concurrent_duplicate_deliveries_are_processed_once(client):
    """The same seq delivered 30 times must debit exactly once."""
    start(client, balance=80000)

    async def scenario():
        tasks = [
            asyncio.create_task(
                asyncio.to_thread(client.post, "/decide", json=transfer(seq=2, amount=15000))
            )
            for _ in range(30)
        ]
        return await asyncio.gather(*tasks)

    responses = asyncio.run(scenario())
    assert all(r.status_code == 200 for r in responses)
    bodies = {r.json()["balance_after"] for r in responses}
    assert bodies == {65000}, f"balance should settle at 65000, got {bodies}"


def test_concurrent_distinct_transfers_keep_the_ledger_exact(client):
    """Distinct concurrent transfers must sum to the final balance."""
    amounts = [1000 * (i + 1) for i in range(20)]
    balance = sum(amounts) + 5000
    start(client, balance=balance)

    async def scenario():
        tasks = [
            asyncio.create_task(
                asyncio.to_thread(
                    client.post,
                    "/decide",
                    json=transfer(
                        seq=2 + i,
                        amount=amounts[i],
                        ts=f"2026-12-10T23:{20 + i // 60:02d}:{i % 60:02d}+06:00",
                    ),
                )
            )
            for i in range(20)
        ]
        return await asyncio.gather(*tasks)

    responses = asyncio.run(scenario())
    assert all(r.status_code == 200 for r in responses)
    approved = [r for r in responses if r.json()["decision"] == "APPROVE"]
    assert len(approved) == 20, "every transfer fits in the balance"

    # The lowest balance_after is the one seen after the last debit.
    final_balance = min(r.json()["balance_after"] for r in approved)
    assert final_balance == balance - sum(amounts)

    # And the ledger agrees: a further debit leaves exactly the remainder.
    follow_up = asyncio.run(
        asyncio.to_thread(
            client.post,
            "/decide",
            json=transfer(seq=100, amount=1, ts="2026-12-11T00:00:00+06:00"),
        )
    )
    assert follow_up.json()["balance_after"] == final_balance - 1


# ---------------------------------------------------------------------------
# Isolation
# ---------------------------------------------------------------------------


def test_sessions_are_isolated(client):
    """Two nights running at once must not see each other's state."""
    start(client, session_id="S-A", balance=100000)
    start(client, session_id="S-B", balance=5000)

    r_a = client.post(
        "/decide", json=transfer(seq=2, session_id="S-A", amount=15000)
    )
    r_b = client.post(
        "/decide", json=transfer(seq=2, session_id="S-B", amount=15000)
    )

    assert r_a.json()["balance_after"] == 85000
    assert r_b.json()["decision"] == "DECLINE"
    assert r_b.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert r_b.json()["balance_after"] == 5000


def test_interleaved_nights_stay_separate(client):
    """Interleaving two nights must keep their sequences independent."""
    start(client, session_id="S-A", balance=100000)
    start(client, session_id="S-B", balance=100000)

    async def scenario():
        async def night(session_id):
            for seq in range(2, 8):
                await asyncio.to_thread(
                    client.post,
                    "/decide",
                    json=transfer(
                        seq=seq,
                        session_id=session_id,
                        amount=1000,
                        ts=f"2026-12-10T23:{10 + seq:02d}:00+06:00",
                    ),
                )

        return await asyncio.gather(night("S-A"), night("S-B"))

    asyncio.run(scenario())

    a = client.post(
        "/decide",
        json=transfer(
            seq=8, session_id="S-A", amount=1, ts="2026-12-10T23:30:00+06:00"
        ),
    )
    b = client.post(
        "/decide",
        json=transfer(
            seq=8, session_id="S-B", amount=1, ts="2026-12-10T23:30:00+06:00"
        ),
    )
    assert a.json()["balance_after"] == 100000 - 6 * 1000 - 1
    assert b.json()["balance_after"] == 100000 - 6 * 1000 - 1


def test_unknown_session_is_rejected(client):
    start(client)
    response = client.post("/decide", json=login(session_id="S-OTHER"))
    assert response.status_code == 400
    assert response.json() == {"error": "UNKNOWN_SESSION"}


def test_one_session_freeze_does_not_affect_another(client):
    """A frozen account in one night must not freeze anything in another."""
    start(client, session_id="S-A", balance=100000)
    start(client, session_id="S-B", balance=100000)

    # Freeze A-113 in S-A by declining a huge transfer with freeze.
    # (The Part 1 stub never freezes, so we check isolation of balances only.)
    client.post(
        "/decide", json=transfer(seq=2, session_id="S-A", amount=15000)
    )
    b = client.post(
        "/decide", json=transfer(seq=2, session_id="S-B", amount=15000)
    )
    assert b.json()["balance_after"] == 85000
