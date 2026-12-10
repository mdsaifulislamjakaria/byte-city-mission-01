"""Validation tests: every error code, in the exact graded order."""

from __future__ import annotations

import pytest

from tests.conftest import clone, config, customer, login, session_start, transfer


def post(client, event):
    return client.post("/decide", json=event)


def start(client, session_id="S-014", **overrides):
    return post(client, session_start(session_id=session_id, **overrides))


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


def test_health_returns_ok(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# ---------------------------------------------------------------------------
# MALFORMED_JSON
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not json",
        b"{",
        b"[1,2,3]",
        b'"a string"',
        b"123",
        b"null",
        b"true",
    ],
)
def test_malformed_json(client, raw):
    response = client.post("/decide", content=raw)
    assert response.status_code == 400
    assert response.json() == {"error": "MALFORMED_JSON"}


# ---------------------------------------------------------------------------
# MISSING_FIELD
# ---------------------------------------------------------------------------


def test_missing_envelope_field(client):
    start(client)
    event = login()
    del event["device_id"]
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "MISSING_FIELD"}


def test_null_required_field_is_missing(client):
    start(client)
    event = login()
    event["geo"] = None
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "MISSING_FIELD"}


def test_missing_amount(client):
    start(client)
    event = transfer()
    del event["amount"]
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "MISSING_FIELD"}


def test_missing_type(client):
    start(client)
    event = login()
    del event["type"]
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "MISSING_FIELD"}


def test_missing_nested_block_key(client):
    start(client)
    event = transfer()
    del event["customer"]["segment"]
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "MISSING_FIELD"}


def test_missing_config_key(client):
    event = session_start()
    del event["config"]["gap_timeout_ms"]
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "MISSING_FIELD"}


def _config_without(key):
    cfg = config()
    del cfg[key]
    return cfg


# ---------------------------------------------------------------------------
# memo is optional; counterparty.first_seen key required but may be null
# ---------------------------------------------------------------------------


def test_memo_may_be_absent(client):
    start(client)
    response = post(client, transfer(seq=2, memo=None))
    assert response.status_code == 200


def test_memo_may_be_null(client):
    start(client)
    response = post(client, transfer(seq=2, memo=None))
    assert response.status_code == 200


def test_counterparty_first_seen_key_required(client):
    start(client)
    event = transfer()
    del event["counterparty"]["first_seen"]
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "MISSING_FIELD"}


def test_counterparty_first_seen_may_be_null(client):
    start(client)
    event = transfer(seq=2)
    event["counterparty"]["first_seen"] = None
    response = post(client, event)
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# INVALID_FIELD
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("amount", [0, -1, -5000])
def test_amount_must_be_positive(client, amount):
    start(client)
    response = post(client, transfer(amount=amount))
    assert response.status_code == 400
    assert response.json() == {"error": "INVALID_FIELD"}


@pytest.mark.parametrize("amount", [100.5, "1000", True, None])
def test_amount_must_be_integer(client, amount):
    start(client)
    response = post(client, transfer(amount=amount))
    # None is MISSING_FIELD (null), the rest are INVALID_FIELD.
    expected = "MISSING_FIELD" if amount is None else "INVALID_FIELD"
    assert response.status_code == 400
    assert response.json() == {"error": expected}


def test_unknown_rail(client):
    start(client)
    response = post(client, transfer(rail="SOMETHING"))
    assert response.status_code == 400
    assert response.json() == {"error": "INVALID_FIELD"}


def test_unknown_entry_mode(client):
    start(client)
    event = login()
    event["type"] = "CARD_TXN"
    event.update(
        {
            "account_id": "A-113",
            "amount": 500,
            "card_id": "CARD-1",
            "merchant": {"id": "M1", "category": "GROCERY", "country": "BD"},
            "entry_mode": "MAGIC",
        }
    )
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "INVALID_FIELD"}


def test_unknown_segment(client):
    start(client)
    event = login()
    event["customer"]["segment"] = "ROCKET"
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "INVALID_FIELD"}


def test_unknown_age_band(client):
    start(client)
    event = login()
    event["customer"]["age_band"] = "70-80"
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "INVALID_FIELD"}


def test_unknown_verdict(client):
    start(client)
    event = {
        "session_id": "S-014",
        "seq": 2,
        "type": "ANALYST_VERDICT",
        "ts": "2026-12-10T23:00:00+06:00",
        "received_at": "2026-12-10T23:00:00+06:00",
        "ref_seq": 1,
        "verdict": "MAYBE",
    }
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "INVALID_FIELD"}


def test_analyst_verdict_needs_no_customer(client):
    """ANALYST_VERDICT carries only ref_seq and verdict (Problem Statement §7.3)."""
    start(client)
    event = {
        "session_id": "S-014",
        "seq": 2,
        "type": "ANALYST_VERDICT",
        "ts": "2026-12-10T23:00:00+06:00",
        "received_at": "2026-12-10T23:00:00+06:00",
        "ref_seq": 1,
        "verdict": "LEGIT",
    }
    response = post(client, event)
    assert response.status_code == 200
    assert response.json() == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


@pytest.mark.parametrize(
    "ts",
    [
        "2026-12-10 23:20:00+06:00",      # space instead of T
        "2026-12-10T23:20:00",            # no offset
        "2026-12-10T23:20:00Z",           # wrong offset
        "2026-12-10T23:20:00+05:00",      # wrong offset
        "2026-12-10T23:20:00.500+06:00",  # fractional seconds
        "2026-13-45T99:99:99+06:00",      # nonsense
        "not-a-timestamp",
    ],
)
def test_bad_timestamp(client, ts):
    start(client)
    event = login()
    event["ts"] = ts
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "INVALID_FIELD"}


def test_bad_received_at_timestamp(client):
    start(client)
    event = login()
    event["received_at"] = "nope"
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "INVALID_FIELD"}


def test_wrong_type_for_string_field(client):
    start(client)
    event = login()
    event["device_id"] = 12345
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "INVALID_FIELD"}


def test_bool_is_not_an_integer(client):
    start(client)
    event = login()
    event["customer"]["account_age_days"] = True
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "INVALID_FIELD"}


def test_first_seen_must_be_date_or_null(client):
    start(client)
    event = transfer()
    event["counterparty"]["first_seen"] = "10-12-2026"
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "INVALID_FIELD"}


def test_negative_account_age(client):
    start(client)
    event = login()
    event["customer"]["account_age_days"] = -5
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "INVALID_FIELD"}


# ---------------------------------------------------------------------------
# UNKNOWN_TYPE
# ---------------------------------------------------------------------------


def test_unknown_type(client):
    start(client)
    event = login()
    event["type"] = "TELEPORT"
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "UNKNOWN_TYPE"}


def test_unknown_type_beats_invalid_field(client):
    """A bad type is reported as UNKNOWN_TYPE, not INVALID_FIELD."""
    start(client)
    event = login()
    event["type"] = "TELEPORT"
    event["amount"] = -5
    response = post(client, event)
    assert response.status_code == 400
    assert response.json() == {"error": "UNKNOWN_TYPE"}


# ---------------------------------------------------------------------------
# UNKNOWN_SESSION
# ---------------------------------------------------------------------------


def test_unknown_session(client):
    response = post(client, login(session_id="S-NOPE"))
    assert response.status_code == 400
    assert response.json() == {"error": "UNKNOWN_SESSION"}


# ---------------------------------------------------------------------------
# UNKNOWN_ACCOUNT
# ---------------------------------------------------------------------------


def test_unknown_account_id(client):
    start(client)
    response = post(client, transfer(seq=2, account_id="A-999"))
    assert response.status_code == 400
    assert response.json() == {"error": "UNKNOWN_ACCOUNT"}


def test_unknown_internal_counterparty_account(client):
    start(
        client,
        accounts=[
            {"account_id": "A-113", "customer_id": "C-113", "balance": 80000},
            {"account_id": "A-114", "customer_id": "C-114", "balance": 5000},
        ],
    )
    cp = {
        "account_id": "A-777",
        "bank": "Byte City Bank",
        "name": "Nobody",
        "first_seen": None,
    }
    response = post(client, transfer(seq=2, rail="INTERNAL", cp=cp))
    assert response.status_code == 400
    assert response.json() == {"error": "UNKNOWN_ACCOUNT"}


def test_external_counterparty_account_is_allowed(client):
    """An X- counterparty lives at another bank and must not be checked."""
    start(client)
    cp = {
        "account_id": "X-771",
        "bank": "Eastern Bank",
        "name": "Rakib Traders",
        "first_seen": None,
    }
    response = post(client, transfer(seq=2, cp=cp))
    assert response.status_code == 200


def test_non_internal_counterparty_account_not_checked(client):
    start(client)
    cp = {
        "account_id": "A-999",
        "bank": "Byte City Bank",
        "name": "Nobody",
        "first_seen": None,
    }
    response = post(client, transfer(seq=2, rail="NPSB", cp=cp))
    assert response.status_code == 200
