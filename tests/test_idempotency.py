"""Idempotency: duplicates replay, payload changes are rejected (Problem Statement §6)."""

from __future__ import annotations

import asyncio

from tests.conftest import clone, login, session_start, transfer


def start(client, session_id="S-014", **overrides):
    return client.post(
        "/decide", json=session_start(session_id=session_id, **overrides)
    )


# ---------------------------------------------------------------------------
# Duplicate delivery
# ---------------------------------------------------------------------------


def test_duplicate_returns_the_exact_same_response(client):
    start(client)
    first = client.post("/decide", json=transfer(seq=2))
    second = client.post("/decide", json=transfer(seq=2))
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == first.json()


def test_duplicate_does_not_double_spend_the_money(client):
    """A duplicate must not debit the account twice."""
    start(client)
    first = client.post("/decide", json=transfer(seq=2, amount=15000))
    assert first.json()["balance_after"] == 65000

    duplicate = client.post("/decide", json=transfer(seq=2, amount=15000))
    assert duplicate.json()["balance_after"] == 65000

    # The balance must still be 65000: only one debit happened.
    follow_up = client.post(
        "/decide",
        json=transfer(
            seq=3,
            amount=1000,
            ts="2026-12-10T23:30:00+06:00",
        ),
    )
    assert follow_up.json()["balance_after"] == 64000


def test_duplicate_of_a_non_money_event(client):
    start(client)
    first = client.post("/decide", json=login(seq=2))
    second = client.post("/decide", json=login(seq=2))
    assert first.json() == second.json()
    assert first.json()["decision"] == "ACK"


def test_duplicate_of_session_start(client):
    start(client)
    first = client.post("/decide", json=session_start(seq=1))
    second = client.post("/decide", json=session_start(seq=1))
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == second.json()


def test_duplicate_replays_even_after_rules_change(client):
    """A duplicate must repeat the first answer even if the rules changed since."""
    start(client)
    first = client.post("/decide", json=transfer(seq=2))

    # A RULES_UPDATE lands between the two deliveries.
    rules_update = {
        "session_id": "S-014",
        "seq": 3,
        "type": "RULES_UPDATE",
        "ts": "2026-12-10T23:25:00+06:00",
        "received_at": "2026-12-10T23:25:00+06:00",
        "rules": {
            "version": "R-2",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        },
    }
    client.post("/decide", json=rules_update)

    duplicate = client.post("/decide", json=transfer(seq=2))
    assert duplicate.json() == first.json()


# ---------------------------------------------------------------------------
# PAYLOAD_MISMATCH
# ---------------------------------------------------------------------------


def test_same_seq_different_payload_is_a_mismatch(client):
    start(client)
    client.post("/decide", json=transfer(seq=2, amount=15000))
    response = client.post("/decide", json=transfer(seq=2, amount=25000))
    assert response.status_code == 409
    assert response.json() == {"error": "PAYLOAD_MISMATCH"}


def test_mismatch_does_not_change_the_stored_response(client):
    start(client)
    first = client.post("/decide", json=transfer(seq=2, amount=15000))
    client.post("/decide", json=transfer(seq=2, amount=25000))
    again = client.post("/decide", json=transfer(seq=2, amount=15000))
    assert again.json() == first.json()


def test_mismatch_on_a_non_money_event(client):
    start(client)
    client.post("/decide", json=login(seq=2, device_id="D-ff02"))
    response = client.post("/decide", json=login(seq=2, device_id="D-other"))
    assert response.status_code == 409
    assert response.json() == {"error": "PAYLOAD_MISMATCH"}


def test_a_mismatch_does_not_consume_a_new_seq(client):
    """A mismatched delivery is rejected; the seq keeps its first answer."""
    start(client)
    first = client.post("/decide", json=transfer(seq=2))
    client.post("/decide", json=transfer(seq=2, amount=1))
    replay = client.post("/decide", json=transfer(seq=2))
    assert replay.json() == first.json()


# ---------------------------------------------------------------------------
# An invalid delivery is not stored, so a later valid one with the same seq works
# ---------------------------------------------------------------------------


def test_invalid_event_is_not_stored(client):
    start(client)
    bad = transfer(seq=2, amount=-5)
    assert client.post("/decide", json=bad).status_code == 400

    # The same seq with a valid payload is accepted and processed normally.
    good = client.post("/decide", json=transfer(seq=2))
    assert good.status_code == 200
    assert good.json()["decision"] == "APPROVE"
    assert good.json()["balance_after"] == 65000


def test_invalid_event_does_not_advance_the_seq(client):
    """A 400 does not take its seq's turn (Problem Statement §8.4)."""
    start(client)
    assert client.post("/decide", json=transfer(seq=2, amount=-5)).status_code == 400
    # seq 2 is still due, so seq 2 can be delivered validly now.
    assert client.post("/decide", json=transfer(seq=2)).status_code == 200
    # And the night moved on to seq 3 correctly.
    assert client.post("/decide", json=login(seq=3)).status_code == 200


def test_invalid_event_leaves_no_trace(client):
    start(client)
    client.post("/decide", json=transfer(seq=2, amount=-5))
    # A valid event at seq 2 must be treated as new, not as a duplicate.
    response = client.post("/decide", json=transfer(seq=2, amount=1000))
    assert response.json()["balance_after"] == 79000
