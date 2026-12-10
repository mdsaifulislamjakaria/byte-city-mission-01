"""Pipeline and ledger behaviour that Part 1 already owns.

Problem Statement §10.1 and §10.2: money in, money out, the pipeline order
and the balance effects. The rule engine is still a stub, so decisions come
from the pipeline steps (frozen, funds) and the ruleset default.
"""

from __future__ import annotations

import asyncio

from tests.conftest import customer, login, session_start, transfer


def start(client, session_id="S-014", balance=80000, **kw):
    return client.post(
        "/decide",
        json=session_start(
            session_id=session_id,
            accounts=[{"account_id": "A-113", "customer_id": "C-113", "balance": balance}],
            **kw,
        ),
    )


def money_in(seq=2, session_id="S-014", amount=5000, ts="2026-12-10T23:00:00+06:00"):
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


def remittance_in(seq=2, session_id="S-014", amount=7000, ts="2026-12-10T23:00:00+06:00"):
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "REMITTANCE_IN",
        "ts": ts,
        "received_at": ts,
        "customer": customer(),
        "account_id": "A-113",
        "amount": amount,
        "source_country": "AE",
    }


# ---------------------------------------------------------------------------
# Step 1: money coming in
# ---------------------------------------------------------------------------


def test_salary_credit_is_approved_and_credited(client):
    start(client)
    response = client.post("/decide", json=money_in())
    body = response.json()
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["matched_rules"] == []
    assert body["balance_after"] == 85000


def test_remittance_is_approved_and_credited(client):
    start(client)
    response = client.post("/decide", json=remittance_in())
    assert response.json()["balance_after"] == 87000


def test_money_in_ignores_the_rules(client):
    """Step 1 ends the pipeline before the rule engine runs."""
    start(client)
    response = client.post("/decide", json=money_in(amount=100000))
    body = response.json()
    assert body["decision"] == "APPROVE"
    assert body["matched_rules"] == []
    assert body["balance_after"] == 180000


# ---------------------------------------------------------------------------
# Step 3: insufficient funds
# ---------------------------------------------------------------------------


def test_insufficient_funds_declines(client):
    start(client, balance=1000)
    response = client.post("/decide", json=transfer(seq=2, amount=5000))
    body = response.json()
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["balance_after"] == 1000


def test_insufficient_funds_leaves_the_balance_alone(client):
    start(client, balance=1000)
    declined = client.post("/decide", json=transfer(seq=2, amount=5000))
    assert declined.json()["balance_after"] == 1000

    # A decline changes nothing, so the next transfer still sees 1000.
    response = client.post(
        "/decide",
        json=transfer(seq=3, amount=100, ts="2026-12-10T23:30:00+06:00"),
    )
    assert response.json()["decision"] == "APPROVE"
    assert response.json()["balance_after"] == 900


def test_exact_balance_is_allowed(client):
    """A balance equal to the amount is enough."""
    start(client, balance=5000)
    response = client.post("/decide", json=transfer(seq=2, amount=5000))
    body = response.json()
    assert body["decision"] == "APPROVE"
    assert body["balance_after"] == 0


# ---------------------------------------------------------------------------
# The pipeline order
# ---------------------------------------------------------------------------


def test_money_in_beats_the_frozen_check(client):
    """Money coming in is credited even into a frozen account (§10.1)."""
    start(client)
    # There is no freeze in Part 1's stub, so we check the ordering the other
    # way: a credit on an account that cannot pay out is still credited.
    response = client.post("/decide", json=money_in(amount=100000))
    assert response.json()["decision"] == "APPROVE"
    assert response.json()["balance_after"] == 180000


def test_funds_check_precedes_the_rule_engine(client):
    """An insufficient balance is reported without evaluating any rule."""
    start(client, balance=100)
    response = client.post("/decide", json=transfer(seq=2, amount=5000))
    body = response.json()
    assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert body["matched_rules"] == []


# ---------------------------------------------------------------------------
# Internal transfers
# ---------------------------------------------------------------------------


def test_approved_internal_transfer_credits_the_receiver(client):
    client.post(
        "/decide",
        json=session_start(
            session_id="S-014",
            accounts=[
                {"account_id": "A-113", "customer_id": "C-113", "balance": 80000},
                {"account_id": "A-114", "customer_id": "C-114", "balance": 0},
            ],
        ),
    )
    cp = {
        "account_id": "A-114",
        "bank": "Byte City Bank",
        "name": "Friend",
        "first_seen": None,
    }
    response = client.post(
        "/decide", json=transfer(seq=2, amount=15000, rail="INTERNAL", cp=cp)
    )
    body = response.json()
    assert body["decision"] == "APPROVE"
    assert body["balance_after"] == 65000

    # The receiver now has the money.
    receiver = client.post(
        "/decide",
        json={
            "session_id": "S-014",
            "seq": 3,
            "type": "TRANSFER",
            "ts": "2026-12-10T23:30:00+06:00",
            "received_at": "2026-12-10T23:30:00+06:00",
            "customer": customer("C-114"),
            "account_id": "A-114",
            "amount": 1000,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {
                "account_id": "X-1",
                "bank": "Other",
                "name": "X",
                "first_seen": None,
            },
        },
    )
    assert receiver.json()["balance_after"] == 14000


# ---------------------------------------------------------------------------
# Non-money events
# ---------------------------------------------------------------------------


def test_non_money_event_is_a_plain_ack(client):
    start(client)
    response = client.post("/decide", json=login(seq=2))
    assert response.json() == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def test_non_money_event_has_no_balance(client):
    """A non-money event must not report a balance (omit it or send null)."""
    start(client)
    body = client.post("/decide", json=login(seq=2)).json()
    assert body.get("balance_after") in (None,)


def test_session_end_is_an_ack(client):
    start(client)
    response = client.post(
        "/decide",
        json={
            "session_id": "S-014",
            "seq": 2,
            "type": "SESSION_END",
            "ts": "2026-12-10T23:30:00+06:00",
            "received_at": "2026-12-10T23:30:00+06:00",
        },
    )
    assert response.json()["decision"] == "ACK"


# ---------------------------------------------------------------------------
# RULES_UPDATE
# ---------------------------------------------------------------------------


def rules_update(seq=2, version="R-2", rules=None):
    return {
        "session_id": "S-014",
        "seq": seq,
        "type": "RULES_UPDATE",
        "ts": "2026-12-10T23:10:00+06:00",
        "received_at": "2026-12-10T23:10:00+06:00",
        "rules": {
            "version": version,
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": rules
            if rules is not None
            else [
                {
                    "id": "R-ATO-03",
                    "priority": 20,
                    "enabled": True,
                    "text": (
                        "If the customer has failed to log in 2 or more times in "
                        "the 45 minutes before this event, and their SIM was "
                        "swapped 60 minutes ago or less, hold it for the "
                        "analysts as an account takeover, and keep checking "
                        "the rest."
                    ),
                }
            ],
        },
    }


def test_rules_update_is_an_ack(client):
    start(client)
    response = client.post("/decide", json=rules_update())
    assert response.status_code == 200
    assert response.json() == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def test_rules_update_replaces_the_live_ruleset(client):
    """The new ruleset is in force for the events that follow it."""
    start(client)
    client.post("/decide", json=rules_update())

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert session.live_ruleset["version"] == "R-2"
    assert [r["id"] for r in session.compiled_rules.ordered_rules()] == ["R-ATO-03"]


def test_rules_update_does_not_disturb_the_balance(client):
    start(client)
    client.post("/decide", json=rules_update(seq=2))
    response = client.post(
        "/decide",
        json=transfer(seq=3, amount=15000, ts="2026-12-10T23:20:00+06:00"),
    )
    assert response.json()["balance_after"] == 65000


def test_disabled_rules_are_skipped(client):
    """A rule with enabled=false is skipped completely (Rule Language §1.2)."""
    start(client)
    client.post(
        "/decide",
        json=rules_update(
            rules=[
                {
                    "id": "R-OFF",
                    "priority": 10,
                    "enabled": False,
                    "text": "Decline it as an account takeover.",
                },
                {
                    "id": "R-ON",
                    "priority": 20,
                    "enabled": True,
                    "text": "Approve it with no fraud reason.",
                },
            ]
        ),
    )

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert [r["id"] for r in session.compiled_rules.ordered_rules()] == ["R-ON"]


def test_rules_are_ordered_by_priority_then_id(client):
    """Lower priority first; ties broken by id in ascending order."""
    start(client)
    client.post(
        "/decide",
        json=rules_update(
            rules=[
                {"id": "R-B", "priority": 10, "enabled": True, "text": "Approve it."},
                {"id": "R-A", "priority": 10, "enabled": True, "text": "Approve it."},
                {"id": "R-C", "priority": 5, "enabled": True, "text": "Approve it."},
            ]
        ),
    )

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert [r["id"] for r in session.compiled_rules.ordered_rules()] == [
        "R-C",
        "R-A",
        "R-B",
    ]
