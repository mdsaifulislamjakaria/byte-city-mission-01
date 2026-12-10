"""Shared test fixtures and event builders."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.orchestrator import Orchestrator
from app.session import SessionStore

ROOT = Path(__file__).resolve().parent.parent

TS0 = "2026-12-10T22:30:00+06:00"


def customer(cid: str = "C-113") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 1460,
        "last_active_days": 1,
        "avg_monthly_out": 30000,
        "home_geo": "Rajshahi",
    }


def counterparty(account_id: str = "X-771", first_seen: Any = None) -> dict[str, Any]:
    return {
        "account_id": account_id,
        "bank": "Eastern Bank",
        "name": "Rakib Traders",
        "first_seen": first_seen,
    }


def ruleset(version: str = "R-1") -> dict[str, Any]:
    return {
        "version": version,
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-ATO-02",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the customer's SIM was swapped 60 minutes ago or less, and "
                    "it's a transfer to a payee they have never paid before, and on "
                    "top of both of those either the amount is 50000 Taka or more or "
                    "the account has already sent 1 or more outgoing payments "
                    "(transfers, MFS cash-outs, card payments or bill payments) in "
                    "the 10 minutes before this one, then decline it as an account "
                    "takeover, freeze the account, and don't check any further rules."
                ),
            }
        ],
    }


def config(accounts: list[dict[str, Any]] | None = None, **overrides: Any) -> dict[str, Any]:
    base = {
        "night_start": TS0,
        "night_end": "2026-12-11T04:00:00+06:00",
        "hold_capacity_per_hour": 5,
        "gap_timeout_ms": 1500,
        "accounts": accounts
        if accounts is not None
        else [{"account_id": "A-113", "customer_id": "C-113", "balance": 80000}],
        "rules": ruleset(),
    }
    base.update(overrides)
    return base


def session_start(
    session_id: str = "S-014", seq: int = 1, ts: str = TS0, **overrides: Any
) -> dict[str, Any]:
    event = {
        "session_id": session_id,
        "seq": seq,
        "type": "SESSION_START",
        "ts": ts,
        "received_at": ts,
        "config": config(**overrides),
    }
    return event


def login(
    session_id: str = "S-014",
    seq: int = 2,
    ts: str = "2026-12-10T22:40:00+06:00",
    success: bool = False,
    device_id: str = "D-ff02",
    geo: str = "Dhaka",
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "LOGIN",
        "ts": ts,
        "received_at": ts,
        "customer": customer(),
        "device_id": device_id,
        "geo": geo,
        "success": success,
    }


def transfer(
    session_id: str = "S-014",
    seq: int = 3,
    ts: str = "2026-12-10T23:20:00+06:00",
    amount: int = 15000,
    account_id: str = "A-113",
    rail: str = "NPSB",
    cp: dict[str, Any] | None = None,
    memo: Any = "invest bonus",
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": customer(),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-ff02",
        "geo": "Dhaka",
        "counterparty": counterparty() if cp is None else cp,
    }
    if memo is not None:
        event["memo"] = memo
    return event


@pytest.fixture
def client():
    """A TestClient with a fresh, isolated store for every test.

    The app object is module-level, so its session store has to be reset
    between tests or state leaks from one test into the next.
    """
    from app import main

    main.store = SessionStore()
    main.orchestrator = Orchestrator(main.store)
    with TestClient(main.app) as test_client:
        yield test_client
    main.store = SessionStore()
    main.orchestrator = Orchestrator(main.store)


@pytest.fixture
def night0() -> dict[str, Any]:
    """The practice night shipped with the problem statement.

    The file is not ours to publish, so a checkout without it skips the
    tests that need it rather than failing.
    """
    path = ROOT / "question0.json"
    if not path.exists():
        pytest.skip("question0.json is not in this checkout")
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def clone(event: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(event)
