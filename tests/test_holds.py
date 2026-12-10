"""Holds, analyst capacity and analyst verdicts.

Problem Statement §10.3 (how many holds the analysts can take per hour) and
§10.4 (what an analyst verdict does to a hold).
"""

from __future__ import annotations

import asyncio

from tests.conftest import customer, session_start, transfer


HOLD_RULES = {
    "version": "R-HOLD",
    "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [
        {
            "id": "R-HOLD-1",
            "priority": 10,
            "enabled": True,
            "text": (
                "If the amount is 5000 Taka or more, then hold it for the "
                "analysts as mule activity."
            ),
        }
    ],
}


def start(client, session_id="S-014", balance=80000, capacity=5, rules=None, accounts=None):
    if accounts is None:
        accounts = [
            {"account_id": "A-113", "customer_id": "C-113", "balance": balance}
        ]
    return client.post(
        "/decide",
        json=session_start(
            session_id=session_id,
            accounts=accounts,
            rules=rules if rules is not None else HOLD_RULES,
            hold_capacity_per_hour=capacity,
        ),
    )


def verdict(seq, ref_seq, value, session_id="S-014", ts="2026-12-10T23:40:00+06:00"):
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "ANALYST_VERDICT",
        "ts": ts,
        "received_at": ts,
        "ref_seq": ref_seq,
        "verdict": value,
    }


def balance_of(client, session_id="S-014", account_id="A-113"):
    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get(session_id))
    return session.balances.get(account_id)


# ---------------------------------------------------------------------------
# §10.3 -- hold capacity
# ---------------------------------------------------------------------------


def test_a_hold_reserves_the_amount(client):
    start(client)
    response = client.post(
        "/decide", json=transfer(seq=2, amount=5000, ts="2026-12-10T23:00:00+06:00")
    )
    body = response.json()
    assert body["decision"] == "HOLD"
    assert body["reason_codes"] == ["MULE_ACTIVITY"]
    assert body["balance_after"] == 75000


def test_the_capacity_is_used_up_after_hold_capacity_holds(client):
    start(client, capacity=2)
    for seq in (2, 3):
        response = client.post(
            "/decide",
            json=transfer(
                seq=seq, amount=5000, ts=f"2026-12-10T23:0{seq - 1}:00+06:00"
            ),
        )
    assert response.json()["decision"] == "HOLD"

    # The third hold in that hour has no capacity left.
    response = client.post(
        "/decide", json=transfer(seq=4, amount=5000, ts="2026-12-10T23:05:00+06:00")
    )
    body = response.json()
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    # The matched rules do not change (Problem Statement §10.2, step 5).
    assert body["matched_rules"] == ["R-HOLD-1"]


def test_the_capacity_comes_back_in_the_next_hour(client):
    start(client, capacity=1)
    client.post(
        "/decide", json=transfer(seq=2, amount=5000, ts="2026-12-10T23:00:00+06:00")
    )
    # 00:00 is a different hour, so the analysts have their capacity back.
    response = client.post(
        "/decide", json=transfer(seq=3, amount=5000, ts="2026-12-11T00:00:00+06:00")
    )
    assert response.json()["decision"] == "HOLD"


def test_the_capacity_is_counted_per_date_and_hour(client):
    """The same hour of the day on another date is another hour.

    A night runs from late evening to early morning, so it can cross
    midnight. The 23:00 hour of one date and the 23:00 hour of the next
    are two different hours, and each gets its own capacity.
    """
    start(client, capacity=1)
    client.post(
        "/decide", json=transfer(seq=2, amount=5000, ts="2026-12-10T23:00:00+06:00")
    )
    # 23:30 on the same date is the same hour.
    response = client.post(
        "/decide", json=transfer(seq=3, amount=5000, ts="2026-12-10T23:30:00+06:00")
    )
    assert response.json()["decision"] == "APPROVE"
    assert response.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]

    # 23:30 on the next date is a different hour.
    response = client.post(
        "/decide", json=transfer(seq=4, amount=5000, ts="2026-12-11T23:30:00+06:00")
    )
    assert response.json()["decision"] == "HOLD"


def test_the_capacity_is_counted_on_the_dhaka_clock(client):
    """The hour is the Dhaka hour of the held event.

    Every timestamp is sent as Bangladesh time (Problem Statement §7.2), so
    the hour of the event is the hour the analysts count.
    """
    start(client, capacity=1)
    client.post(
        "/decide", json=transfer(seq=2, amount=5000, ts="2026-12-10T23:00:00+06:00")
    )
    # 23:30 is the same hour, so the capacity is still used up.
    response = client.post(
        "/decide", json=transfer(seq=3, amount=5000, ts="2026-12-10T23:30:00+06:00")
    )
    assert response.json()["decision"] == "APPROVE"
    assert response.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]


def test_a_hold_turned_into_an_approve_does_not_use_capacity(client):
    """Only final HOLDs use capacity (Problem Statement §10.3)."""
    start(client, capacity=1)
    # The first hold uses the one slot of the hour.
    client.post(
        "/decide", json=transfer(seq=2, amount=5000, ts="2026-12-10T23:00:00+06:00")
    )
    # The second becomes an APPROVE (no capacity left), so it uses none.
    response = client.post(
        "/decide", json=transfer(seq=3, amount=5000, ts="2026-12-10T23:10:00+06:00")
    )
    assert response.json()["decision"] == "APPROVE"

    # In the next hour there is one slot again -- the APPROVE took none.
    response = client.post(
        "/decide", json=transfer(seq=4, amount=5000, ts="2026-12-11T00:00:00+06:00")
    )
    assert response.json()["decision"] == "HOLD"


def test_the_capacity_never_comes_back_when_a_hold_is_resolved(client):
    """Resolving a hold does not free the slot (Problem Statement §10.3)."""
    start(client, capacity=1)
    client.post(
        "/decide", json=transfer(seq=2, amount=5000, ts="2026-12-10T23:00:00+06:00")
    )
    client.post("/decide", json=verdict(seq=3, ref_seq=2, value="LEGIT"))

    response = client.post(
        "/decide", json=transfer(seq=4, amount=5000, ts="2026-12-10T23:30:00+06:00")
    )
    assert response.json()["decision"] == "APPROVE"
    assert response.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]


# ---------------------------------------------------------------------------
# §10.4 -- analyst verdicts
# ---------------------------------------------------------------------------


def test_a_fraud_verdict_releases_the_reserved_amount(client):
    start(client)
    client.post(
        "/decide", json=transfer(seq=2, amount=5000, ts="2026-12-10T23:00:00+06:00")
    )
    assert balance_of(client) == 75000

    response = client.post("/decide", json=verdict(seq=3, ref_seq=2, value="FRAUD"))
    assert response.status_code == 200
    # The money is back with the sender.
    assert balance_of(client) == 80000


def test_a_legit_verdict_keeps_the_money_debited(client):
    start(client)
    client.post(
        "/decide", json=transfer(seq=2, amount=5000, ts="2026-12-10T23:00:00+06:00")
    )
    response = client.post("/decide", json=verdict(seq=3, ref_seq=2, value="LEGIT"))
    assert response.status_code == 200
    # The reservation becomes a final debit.
    assert balance_of(client) == 75000


def test_a_legit_verdict_on_an_internal_transfer_credits_the_payee(client):
    start(
        client,
        accounts=[
            {"account_id": "A-113", "customer_id": "C-113", "balance": 80000},
            {"account_id": "A-200", "customer_id": "C-200", "balance": 0},
        ],
    )
    client.post(
        "/decide",
        json=transfer(
            seq=2,
            amount=5000,
            ts="2026-12-10T23:00:00+06:00",
            rail="INTERNAL",
            cp={
                "account_id": "A-200",
                "bank": "Byte City",
                "name": "Payee",
                "first_seen": None,
            },
        ),
    )
    # The held INTERNAL transfer has not credited the payee yet.
    assert balance_of(client) == 75000

    client.post("/decide", json=verdict(seq=3, ref_seq=2, value="LEGIT"))
    # The reservation becomes a final debit and the payee is credited.
    assert balance_of(client) == 75000
    assert balance_of(client, account_id="A-200") == 5000


def test_a_verdict_on_an_event_that_was_not_a_hold_does_nothing(client):
    start(client)
    # A transfer under the threshold is approved, not held.
    client.post(
        "/decide", json=transfer(seq=2, amount=100, ts="2026-12-10T23:00:00+06:00")
    )
    assert balance_of(client) == 79900

    response = client.post("/decide", json=verdict(seq=3, ref_seq=2, value="FRAUD"))
    assert response.status_code == 200
    assert balance_of(client) == 79900


def test_a_verdict_on_an_unknown_seq_does_nothing(client):
    start(client)
    response = client.post("/decide", json=verdict(seq=2, ref_seq=99, value="FRAUD"))
    assert response.status_code == 200
    assert balance_of(client) == 80000


def test_a_verdict_on_a_future_seq_does_nothing(client):
    start(client)
    response = client.post("/decide", json=verdict(seq=2, ref_seq=50, value="FRAUD"))
    assert response.status_code == 200
    assert balance_of(client) == 80000


def test_a_repeated_verdict_changes_nothing_more(client):
    """A second verdict on a resolved hold has no money effect."""
    start(client)
    client.post(
        "/decide", json=transfer(seq=2, amount=5000, ts="2026-12-10T23:00:00+06:00")
    )
    client.post("/decide", json=verdict(seq=3, ref_seq=2, value="FRAUD"))
    assert balance_of(client) == 80000

    client.post("/decide", json=verdict(seq=4, ref_seq=2, value="FRAUD"))
    assert balance_of(client) == 80000


def test_a_fraud_verdict_marks_the_payee_as_a_fraudster(client):
    """``counterparty.confirmed_fraud`` is true from then on."""
    start(client)
    client.post(
        "/decide", json=transfer(seq=2, amount=5000, ts="2026-12-10T23:00:00+06:00")
    )
    client.post("/decide", json=verdict(seq=3, ref_seq=2, value="FRAUD"))

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert "X-771" in session.confirmed_fraud_payees


def test_a_legit_verdict_does_not_mark_the_payee_as_a_fraudster(client):
    start(client)
    client.post(
        "/decide", json=transfer(seq=2, amount=5000, ts="2026-12-10T23:00:00+06:00")
    )
    client.post("/decide", json=verdict(seq=3, ref_seq=2, value="LEGIT"))

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert "X-771" not in session.confirmed_fraud_payees


def test_a_fraud_verdict_marks_the_payee_even_for_an_approved_transfer(client):
    """The payee is a fraudster whatever the decision for the transfer was."""
    start(client)
    client.post(
        "/decide", json=transfer(seq=2, amount=100, ts="2026-12-10T23:00:00+06:00")
    )
    client.post("/decide", json=verdict(seq=3, ref_seq=2, value="FRAUD"))

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert "X-771" in session.confirmed_fraud_payees


def test_the_verdict_answers_the_plain_ack(client):
    start(client)
    client.post(
        "/decide", json=transfer(seq=2, amount=5000, ts="2026-12-10T23:00:00+06:00")
    )
    response = client.post("/decide", json=verdict(seq=3, ref_seq=2, value="FRAUD"))
    assert response.json() == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def test_the_verdict_is_replayed_when_it_is_duplicated(client):
    start(client)
    client.post(
        "/decide", json=transfer(seq=2, amount=5000, ts="2026-12-10T23:00:00+06:00")
    )
    client.post("/decide", json=verdict(seq=3, ref_seq=2, value="FRAUD"))
    assert balance_of(client) == 80000

    # The duplicate of the verdict must not release the money a second time.
    client.post("/decide", json=verdict(seq=3, ref_seq=2, value="FRAUD"))
    assert balance_of(client) == 80000
