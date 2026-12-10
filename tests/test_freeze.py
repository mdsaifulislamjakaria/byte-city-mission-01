"""The freeze flow (Problem Statement §10.5).

A rule that declines *and* says "freeze the account" produces a FREEZE
action and freezes the account for the rest of the night. Every later
money-out event from that account is then declined at step 2; money coming in
is not affected, and the freeze cannot be undone.
"""

from __future__ import annotations

import asyncio

from tests.conftest import customer, session_start, transfer


FREEZE_RULES = {
    "version": "R-FREEZE",
    "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [
        {
            "id": "R-ATO-02",
            "priority": 10,
            "enabled": True,
            "text": (
                "If the amount is 50000 Taka or more, then decline it as an "
                "account takeover, freeze the account, and don't check any "
                "further rules."
            ),
        }
    ],
}


def start(client, session_id="S-014", balance=80000, rules=None):
    return client.post(
        "/decide",
        json=session_start(
            session_id=session_id,
            accounts=[
                {"account_id": "A-113", "customer_id": "C-113", "balance": balance}
            ],
            rules=rules if rules is not None else FREEZE_RULES,
        ),
    )


def money_in(seq=3, session_id="S-014", amount=5000, ts="2026-12-10T23:10:00+06:00"):
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SALARY_CREDIT",
        "ts": ts,
        "received_at": ts,
        "customer": customer(),
        "account_id": "A-113",
        "amount": amount,
        "source": "ACME LTD",
    }


def frozen_accounts(session_id="S-014"):
    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get(session_id))
    return session.frozen_accounts


# ---------------------------------------------------------------------------
# The freeze itself
# ---------------------------------------------------------------------------


def test_a_freezing_decline_carries_the_freeze_action(client):
    start(client)
    response = client.post(
        "/decide", json=transfer(seq=2, amount=60000, ts="2026-12-10T23:00:00+06:00")
    )
    body = response.json()
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["actions"] == [{"type": "FREEZE", "account_id": "A-113"}]


def test_a_freezing_decline_changes_no_money(client):
    """A DECLINE changes nothing."""
    start(client)
    response = client.post(
        "/decide", json=transfer(seq=2, amount=60000, ts="2026-12-10T23:00:00+06:00")
    )
    assert response.json()["balance_after"] == 80000


def test_the_account_is_frozen_afterwards(client):
    start(client)
    client.post(
        "/decide", json=transfer(seq=2, amount=60000, ts="2026-12-10T23:00:00+06:00")
    )
    assert frozen_accounts() == {"A-113"}


def test_a_decline_without_a_freeze_does_not_freeze_the_account(client):
    rules = {
        "version": "R-NOFREEZE",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-1",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the amount is 50000 Taka or more, then decline it as an "
                    "account takeover."
                ),
            }
        ],
    }
    start(client, rules=rules)
    response = client.post(
        "/decide", json=transfer(seq=2, amount=60000, ts="2026-12-10T23:00:00+06:00")
    )
    assert response.json()["decision"] == "DECLINE"
    assert response.json()["actions"] == []
    assert frozen_accounts() == set()


# ---------------------------------------------------------------------------
# §10.5 -- what the freeze does afterwards
# ---------------------------------------------------------------------------


def test_a_later_money_out_from_a_frozen_account_is_declined(client):
    start(client)
    client.post(
        "/decide", json=transfer(seq=2, amount=60000, ts="2026-12-10T23:00:00+06:00")
    )
    response = client.post(
        "/decide", json=transfer(seq=3, amount=100, ts="2026-12-10T23:10:00+06:00")
    )
    body = response.json()
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert body["matched_rules"] == []
    assert body["actions"] == []


def test_a_frozen_account_keeps_its_balance(client):
    start(client)
    client.post(
        "/decide", json=transfer(seq=2, amount=60000, ts="2026-12-10T23:00:00+06:00")
    )
    client.post(
        "/decide", json=transfer(seq=3, amount=100, ts="2026-12-10T23:10:00+06:00")
    )
    response = client.post(
        "/decide", json=transfer(seq=4, amount=100, ts="2026-12-10T23:20:00+06:00")
    )
    assert response.json()["balance_after"] == 80000


def test_money_coming_in_is_not_affected_by_the_freeze(client):
    start(client)
    client.post(
        "/decide", json=transfer(seq=2, amount=60000, ts="2026-12-10T23:00:00+06:00")
    )
    response = client.post("/decide", json=money_in(seq=3))
    body = response.json()
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["balance_after"] == 85000


def test_the_freeze_cannot_be_undone(client):
    """Nothing in the night lifts the freeze."""
    start(client)
    client.post(
        "/decide", json=transfer(seq=2, amount=60000, ts="2026-12-10T23:00:00+06:00")
    )
    client.post("/decide", json=money_in(seq=3))

    response = client.post(
        "/decide", json=transfer(seq=4, amount=100, ts="2026-12-10T23:20:00+06:00")
    )
    assert response.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert frozen_accounts() == {"A-113"}


def test_the_freeze_is_per_night(client):
    """A freeze in one night does not touch another night."""
    start(client, session_id="S-014")
    start(client, session_id="S-015")
    client.post(
        "/decide",
        json=transfer(
            seq=2, amount=60000, ts="2026-12-10T23:00:00+06:00", session_id="S-014"
        ),
    )
    assert frozen_accounts("S-014") == {"A-113"}
    assert frozen_accounts("S-015") == set()
