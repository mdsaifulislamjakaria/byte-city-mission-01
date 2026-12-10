"""The 422 path: a ruleset that cannot be compiled.

Rule Language §1.8: a ruleset that does not compile answers ``422
COMPILATION_FAILED``. The 422 **takes its seq's turn** -- unlike a 400 -- and:

* a failed ``SESSION_START`` leaves the night with its config, accounts and
  balances but **no rules**, so every later event gets the ruleset's default;
* a failed ``RULES_UPDATE`` leaves the **previous ruleset in force**.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.conftest import clone, config, customer, login, session_start, transfer


def post(client, event):
    return client.post("/decide", json=event)


def broken_ruleset():
    """A ruleset in which no rule compiles."""
    return {
        "version": "R-BAD",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R-A", "priority": 10, "enabled": True, "text": ""},
            {"id": "R-B", "priority": 20, "enabled": True, "text": "   "},
        ],
    }


def good_ruleset():
    return {
        "version": "R-GOOD",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-GOOD-1",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the amount is 50000 Taka or more, then decline it as an "
                    "account takeover."
                ),
            }
        ],
    }


def rules_update(rules, seq=2, session_id="S-014"):
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "RULES_UPDATE",
        "ts": "2026-12-10T23:00:00+06:00",
        "received_at": "2026-12-10T23:00:00+06:00",
        "rules": rules,
    }


# ---------------------------------------------------------------------------
# A failed SESSION_START
# ---------------------------------------------------------------------------


def test_a_failed_session_start_answers_422(client):
    response = post(client, session_start(rules=broken_ruleset()))
    assert response.status_code == 422
    assert response.json() == {"error": "COMPILATION_FAILED"}


def test_a_failed_session_start_keeps_the_config_and_accounts(client):
    post(client, session_start(rules=broken_ruleset()))

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert session.config is not None
    assert session.balances == {"A-113": 80000}
    assert session.hold_capacity_per_hour == 5
    assert session.gap_timeout_ms == 1500


def test_a_failed_session_start_leaves_the_night_with_no_rules(client):
    post(client, session_start(rules=broken_ruleset()))

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert session.compiled_rules is None
    assert session.rules_compiled is False
    assert session.compile_error is not None


def test_a_failed_session_start_consumes_its_seq(client):
    """The 422 takes seq 1's turn, so seq 2 is the next one due."""
    post(client, session_start(rules=broken_ruleset()))

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert session.next_expected_seq == 2


def test_a_failed_session_start_lets_the_night_carry_on(client):
    """Every later event gets the ruleset's default."""
    post(client, session_start(rules=broken_ruleset()))
    response = post(client, transfer(seq=2))
    assert response.status_code == 200
    body = response.json()
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["matched_rules"] == []


def test_a_duplicate_of_a_failed_session_start_replays_the_422(client):
    post(client, session_start(rules=broken_ruleset()))
    response = post(client, session_start(rules=broken_ruleset()))
    assert response.status_code == 422
    assert response.json() == {"error": "COMPILATION_FAILED"}


def test_a_failed_session_start_still_starts_the_sweeper(client):
    """The night must not stall waiting for an event that will never come."""
    post(client, session_start(rules=broken_ruleset()))

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert session.next_expected_seq == 2


# ---------------------------------------------------------------------------
# A failed RULES_UPDATE
# ---------------------------------------------------------------------------


def test_a_failed_rules_update_answers_422(client):
    post(client, session_start())
    response = post(client, rules_update(broken_ruleset(), seq=2))
    assert response.status_code == 422
    assert response.json() == {"error": "COMPILATION_FAILED"}


def test_a_failed_rules_update_keeps_the_previous_ruleset(client):
    post(client, session_start(rules=good_ruleset()))
    post(client, rules_update(broken_ruleset(), seq=2))

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert session.live_ruleset["version"] == "R-GOOD"
    assert session.compiled_rules is not None
    assert session.rules_compiled is True


def test_the_previous_ruleset_is_still_in_force(client):
    """The old rule still fires after the failed update."""
    post(client, session_start(rules=good_ruleset()))
    post(client, rules_update(broken_ruleset(), seq=2))

    response = post(client, transfer(seq=3, amount=60000))
    assert response.status_code == 200
    body = response.json()
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["matched_rules"] == ["R-GOOD-1"]


def test_a_failed_rules_update_consumes_its_seq(client):
    post(client, session_start())
    post(client, rules_update(broken_ruleset(), seq=2))

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert session.next_expected_seq == 3


def test_a_duplicate_of_a_failed_rules_update_replays_the_422(client):
    post(client, session_start())
    post(client, rules_update(broken_ruleset(), seq=2))
    response = post(client, rules_update(broken_ruleset(), seq=2))
    assert response.status_code == 422
    assert response.json() == {"error": "COMPILATION_FAILED"}


def test_a_successful_rules_update_replaces_the_ruleset(client):
    post(client, session_start())
    response = post(client, rules_update(good_ruleset(), seq=2))
    assert response.status_code == 200
    assert response.json() == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert session.live_ruleset["version"] == "R-GOOD"
    assert session.compile_error is None


# ---------------------------------------------------------------------------
# A ruleset that compiles
# ---------------------------------------------------------------------------


def test_a_session_start_with_a_good_ruleset_answers_the_ack(client):
    response = post(client, session_start(rules=good_ruleset()))
    assert response.status_code == 200
    assert response.json() == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def test_a_ruleset_where_one_rule_fails_still_works(client):
    """A rule the desk never wrote does not stop the ruleset."""
    rules = good_ruleset()
    rules["rules"].append(
        {"id": "R-EMPTY", "priority": 20, "enabled": True, "text": ""}
    )
    response = post(client, session_start(rules=rules))
    assert response.status_code == 200

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    assert session.rules_compiled is True
