"""End-to-end tests against a real uvicorn server.

Everything else in this suite drives the app through ``TestClient``, which
runs the ASGI app in-process. These tests go over real HTTP against a real
``uvicorn --workers 1`` server, because that is how the grader sees the
service: separate connections, real concurrency, real sockets.

They cover the three areas that are hardest to get right and easiest to get
wrong:

* **Analyst verdicts** (Problem Statement §10.4) -- including the two
  subtle ones: a ``FRAUD`` verdict marks the payee as a fraudster on *any*
  TRANSFER whatever the transfer's decision was, and a ``LEGIT`` verdict on
  an INTERNAL transfer credits the receiving account.
* **Hold capacity** (Problem Statement §10.3) -- counted per hour on the
  Dhaka clock, by the hour the held event happened in.
* **Out-of-order waves** (Problem Statement §6) -- Night 0's ``ooo`` wave is
  replayed exactly as the grader sends it, with its 100 ms stagger.

The server is started once per module, on a free port, with one worker.
"""

from __future__ import annotations

import copy
import json
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# A real uvicorn server
# ---------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class LiveServer:
    """A uvicorn server running the app, spoken to over real HTTP."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url

    def post(self, payload: dict[str, Any], timeout: float = 20.0) -> tuple[int, dict[str, Any]]:
        """Deliver one event and return ``(status, body)``."""
        request = urllib.request.Request(
            f"{self.base_url}/decide",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def get(self, path: str = "/health") -> tuple[int, dict[str, Any]]:
        with urllib.request.urlopen(f"{self.base_url}{path}", timeout=10) as response:
            return response.status, json.loads(response.read())


@pytest.fixture(scope="module")
def server() -> LiveServer:
    """A real uvicorn server with one worker, for the whole module."""
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--workers",
            "1",
        ],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )

    # Wait for the server to answer /health.
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            output = process.stdout.read().decode("utf-8", "replace") if process.stdout else ""
            raise RuntimeError(f"the server died on startup:\n{output}")
        try:
            with urllib.request.urlopen(f"{base_url}/health", timeout=1) as response:
                if response.status == 200:
                    break
        except Exception:
            time.sleep(0.1)
    else:  # pragma: no cover - the server never came up
        process.kill()
        raise RuntimeError("the server did not start in time")

    try:
        yield LiveServer(base_url)
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover
            process.kill()


# ---------------------------------------------------------------------------
# Event builders
# ---------------------------------------------------------------------------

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


def session_start(
    session_id: str,
    accounts: list[dict[str, Any]] | None = None,
    rules: dict[str, Any] | None = None,
    capacity: int = 5,
    seq: int = 1,
) -> dict[str, Any]:
    if accounts is None:
        accounts = [{"account_id": "A-113", "customer_id": "C-113", "balance": 80000}]
    if rules is None:
        rules = {
            "version": "R-1",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        }
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SESSION_START",
        "ts": TS0,
        "received_at": TS0,
        "config": {
            "night_start": TS0,
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": capacity,
            "gap_timeout_ms": 1500,
            "accounts": accounts,
            "rules": rules,
        },
    }


def transfer(
    session_id: str,
    seq: int,
    amount: int,
    ts: str,
    rail: str = "NPSB",
    account_id: str = "A-113",
    customer_id: str = "C-113",
    cp_account_id: str = "X-771",
    first_seen: Any = None,
    memo: Any = "invest",
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": customer(customer_id),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-ff02",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": cp_account_id,
            "bank": "Eastern Bank",
            "name": "Rakib Traders",
            "first_seen": first_seen,
        },
    }
    if memo is not None:
        event["memo"] = memo
    return event


def verdict(
    session_id: str,
    seq: int,
    ref_seq: int,
    value: str,
    ts: str = "2026-12-10T23:40:00+06:00",
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "ANALYST_VERDICT",
        "ts": ts,
        "received_at": ts,
        "ref_seq": ref_seq,
        "verdict": value,
    }


def salary_credit(
    session_id: str, seq: int, amount: int, ts: str
) -> dict[str, Any]:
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


# ---------------------------------------------------------------------------
# The server itself
# ---------------------------------------------------------------------------


def test_the_server_is_healthy(server: LiveServer):
    status, body = server.get("/health")
    assert status == 200
    assert body == {"status": "ok"}


# ---------------------------------------------------------------------------
# Analyst verdicts (Problem Statement §10.4)
# ---------------------------------------------------------------------------


def test_a_fraud_verdict_releases_the_reserved_amount(server: LiveServer):
    """A held transfer's money goes back to the sender."""
    session_id = "S-LIVE-VERDICT-FRAUD"
    server.post(session_start(session_id, rules=HOLD_RULES))
    server.post(transfer(session_id, 2, 5000, "2026-12-10T23:00:00+06:00"))

    status, body = server.post(verdict(session_id, 3, 2, "FRAUD"))
    assert status == 200
    assert body == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }

    # The next transfer shows the released balance: 80000 minus the 100
    # Taka this very transfer spends.
    _, body = server.post(transfer(session_id, 4, 100, "2026-12-10T23:50:00+06:00"))
    assert body["balance_after"] == 79900


def test_a_legit_verdict_keeps_the_money_debited(server: LiveServer):
    session_id = "S-LIVE-VERDICT-LEGIT"
    server.post(session_start(session_id, rules=HOLD_RULES))
    server.post(transfer(session_id, 2, 5000, "2026-12-10T23:00:00+06:00"))

    status, _ = server.post(verdict(session_id, 3, 2, "LEGIT"))
    assert status == 200

    _, body = server.post(transfer(session_id, 4, 100, "2026-12-10T23:50:00+06:00"))
    assert body["balance_after"] == 74900


def test_a_legit_verdict_on_an_internal_transfer_credits_the_payee(
    server: LiveServer,
):
    """The receiving account is credited when the analysts say LEGIT."""
    session_id = "S-LIVE-VERDICT-INTERNAL"
    server.post(
        session_start(
            session_id,
            accounts=[
                {"account_id": "A-113", "customer_id": "C-113", "balance": 80000},
                {"account_id": "A-200", "customer_id": "C-200", "balance": 0},
            ],
            rules=HOLD_RULES,
        )
    )
    server.post(
        transfer(
            session_id,
            2,
            5000,
            "2026-12-10T23:00:00+06:00",
            rail="INTERNAL",
            cp_account_id="A-200",
        )
    )

    status, _ = server.post(verdict(session_id, 3, 2, "LEGIT"))
    assert status == 200

    # The sender's debit stands: 80000 minus the 5000 the hold reserved.
    _, body = server.post(
        transfer(session_id, 4, 100, "2026-12-10T23:50:00+06:00")
    )
    assert body["balance_after"] == 74900

    # The receiving account is credited: a transfer out of it proves it.
    _, body = server.post(
        transfer(
            session_id,
            5,
            100,
            "2026-12-10T23:55:00+06:00",
            account_id="A-200",
            customer_id="C-200",
            cp_account_id="X-999",
        )
    )
    assert body["balance_after"] == 4900


def test_a_fraud_verdict_marks_the_payee_on_an_approved_transfer(
    server: LiveServer,
):
    """``counterparty.confirmed_fraud`` is true from then on.

    The verdict marks the payee whatever the transfer's decision was, so an
    APPROVED transfer counts too (Problem Statement §10.4).
    """
    session_id = "S-LIVE-VERDICT-FRAUD-APPROVED"
    server.post(session_start(session_id))
    # No hold rule, so this transfer is approved.
    _, body = server.post(
        transfer(session_id, 2, 100, "2026-12-10T23:00:00+06:00")
    )
    assert body["decision"] == "APPROVE"

    status, _ = server.post(verdict(session_id, 3, 2, "FRAUD"))
    assert status == 200

    # The next transfer to the same payee sees confirmed_fraud.
    rules = {
        "version": "R-FRAUD",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-FRAUD-1",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the payee has been confirmed as a fraudster, then "
                    "decline it as an account takeover."
                ),
            }
        ],
    }
    server.post(
        {
            "session_id": session_id,
            "seq": 4,
            "type": "RULES_UPDATE",
            "ts": "2026-12-10T23:45:00+06:00",
            "received_at": "2026-12-10T23:45:00+06:00",
            "rules": rules,
        }
    )
    _, body = server.post(
        transfer(session_id, 5, 100, "2026-12-10T23:50:00+06:00")
    )
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]


def test_a_legit_verdict_does_not_mark_the_payee(server: LiveServer):
    session_id = "S-LIVE-VERDICT-LEGIT-NO-FLAG"
    server.post(session_start(session_id, rules=HOLD_RULES))
    server.post(transfer(session_id, 2, 5000, "2026-12-10T23:00:00+06:00"))
    server.post(verdict(session_id, 3, 2, "LEGIT"))

    rules = {
        "version": "R-FRAUD",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-FRAUD-1",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If the payee has been confirmed as a fraudster, then "
                    "decline it as an account takeover."
                ),
            }
        ],
    }
    server.post(
        {
            "session_id": session_id,
            "seq": 4,
            "type": "RULES_UPDATE",
            "ts": "2026-12-10T23:45:00+06:00",
            "received_at": "2026-12-10T23:45:00+06:00",
            "rules": rules,
        }
    )
    _, body = server.post(
        transfer(session_id, 5, 100, "2026-12-10T23:50:00+06:00")
    )
    assert body["decision"] == "APPROVE"


def test_a_verdict_on_an_event_that_was_not_a_hold_does_nothing(
    server: LiveServer,
):
    session_id = "S-LIVE-VERDICT-NOT-A-HOLD"
    server.post(session_start(session_id))
    server.post(transfer(session_id, 2, 100, "2026-12-10T23:00:00+06:00"))

    status, body = server.post(verdict(session_id, 3, 2, "FRAUD"))
    assert status == 200
    assert body["decision"] == "ACK"

    # Both transfers stand: the verdict changed nothing.
    _, body = server.post(transfer(session_id, 4, 100, "2026-12-10T23:50:00+06:00"))
    assert body["balance_after"] == 79800


def test_a_verdict_on_an_unknown_seq_does_nothing(server: LiveServer):
    session_id = "S-LIVE-VERDICT-UNKNOWN"
    server.post(session_start(session_id))

    status, body = server.post(verdict(session_id, 2, 99, "FRAUD"))
    assert status == 200
    assert body["decision"] == "ACK"

    _, body = server.post(transfer(session_id, 3, 100, "2026-12-10T23:50:00+06:00"))
    assert body["balance_after"] == 79900


def test_a_repeated_verdict_changes_nothing_more(server: LiveServer):
    session_id = "S-LIVE-VERDICT-REPEATED"
    server.post(session_start(session_id, rules=HOLD_RULES))
    server.post(transfer(session_id, 2, 5000, "2026-12-10T23:00:00+06:00"))
    server.post(verdict(session_id, 3, 2, "FRAUD"))

    # A second verdict must not release the money a second time.
    status, _ = server.post(verdict(session_id, 4, 2, "FRAUD"))
    assert status == 200

    _, body = server.post(transfer(session_id, 5, 100, "2026-12-10T23:50:00+06:00"))
    assert body["balance_after"] == 79900


def test_a_duplicate_verdict_is_replayed(server: LiveServer):
    """The same seq twice answers the same way both times."""
    session_id = "S-LIVE-VERDICT-DUPLICATE"
    server.post(session_start(session_id, rules=HOLD_RULES))
    server.post(transfer(session_id, 2, 5000, "2026-12-10T23:00:00+06:00"))

    first_status, first_body = server.post(verdict(session_id, 3, 2, "FRAUD"))
    second_status, second_body = server.post(verdict(session_id, 3, 2, "FRAUD"))
    assert first_status == second_status == 200
    assert first_body == second_body


# ---------------------------------------------------------------------------
# Hold capacity (Problem Statement §10.3)
# ---------------------------------------------------------------------------


def test_the_capacity_runs_out_and_comes_back_in_the_next_hour(
    server: LiveServer,
):
    session_id = "S-LIVE-CAPACITY"
    server.post(session_start(session_id, rules=HOLD_RULES, capacity=1))

    _, body = server.post(transfer(session_id, 2, 5000, "2026-12-10T23:00:00+06:00"))
    assert body["decision"] == "HOLD"

    # The same hour has no capacity left.
    _, body = server.post(transfer(session_id, 3, 5000, "2026-12-10T23:30:00+06:00"))
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert body["matched_rules"] == ["R-HOLD-1"]

    # The next hour has a slot again.
    _, body = server.post(transfer(session_id, 4, 5000, "2026-12-11T00:00:00+06:00"))
    assert body["decision"] == "HOLD"


def test_the_capacity_is_counted_per_dhaka_date_and_hour(server: LiveServer):
    """The hour is the Dhaka hour of the held event.

    Two holds an hour apart on the same Dhaka date share the capacity; the
    same clock hour on the next date does not.
    """
    session_id = "S-LIVE-CAPACITY-DATE"
    server.post(session_start(session_id, rules=HOLD_RULES, capacity=1))

    _, body = server.post(transfer(session_id, 2, 5000, "2026-12-10T23:00:00+06:00"))
    assert body["decision"] == "HOLD"

    # Still the 23:00 hour of 2026-12-10.
    _, body = server.post(transfer(session_id, 3, 5000, "2026-12-10T23:59:59+06:00"))
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]

    # The 00:00 hour of 2026-12-11 is a different bucket.
    _, body = server.post(transfer(session_id, 4, 5000, "2026-12-11T00:00:00+06:00"))
    assert body["decision"] == "HOLD"

    # And so is the 23:00 hour of 2026-12-11.
    _, body = server.post(transfer(session_id, 5, 5000, "2026-12-11T23:30:00+06:00"))
    assert body["decision"] == "HOLD"


def test_only_final_holds_use_the_capacity(server: LiveServer):
    """A hold turned into an APPROVE uses no slot."""
    session_id = "S-LIVE-CAPACITY-FINAL"
    server.post(session_start(session_id, rules=HOLD_RULES, capacity=1))

    _, body = server.post(transfer(session_id, 2, 5000, "2026-12-10T23:00:00+06:00"))
    assert body["decision"] == "HOLD"

    # This one has no capacity left, so it becomes an APPROVE.
    _, body = server.post(transfer(session_id, 3, 5000, "2026-12-10T23:10:00+06:00"))
    assert body["decision"] == "APPROVE"

    # The next hour still has its slot: the APPROVE used none.
    _, body = server.post(transfer(session_id, 4, 5000, "2026-12-11T00:00:00+06:00"))
    assert body["decision"] == "HOLD"


def test_resolving_a_hold_does_not_give_the_slot_back(server: LiveServer):
    session_id = "S-LIVE-CAPACITY-RESOLVED"
    server.post(session_start(session_id, rules=HOLD_RULES, capacity=1))

    server.post(transfer(session_id, 2, 5000, "2026-12-10T23:00:00+06:00"))
    server.post(verdict(session_id, 3, 2, "FRAUD"))

    _, body = server.post(transfer(session_id, 4, 5000, "2026-12-10T23:30:00+06:00"))
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]


def test_a_hold_reserves_the_amount(server: LiveServer):
    session_id = "S-LIVE-HOLD-RESERVES"
    server.post(session_start(session_id, rules=HOLD_RULES))

    _, body = server.post(transfer(session_id, 2, 5000, "2026-12-10T23:00:00+06:00"))
    assert body["decision"] == "HOLD"
    assert body["reason_codes"] == ["MULE_ACTIVITY"]
    assert body["balance_after"] == 75000


# ---------------------------------------------------------------------------
# Out-of-order waves (Problem Statement §6)
# ---------------------------------------------------------------------------


def _wave_order(night: dict[str, Any]) -> list[int]:
    """The seq order the grader sends, taking every ``ooo`` wave into account.

    The grader sends a night's events in seq order, except inside an
    out-of-order wave, where the wave's ``order`` says who goes first. The
    wave ``{"kind": "ooo", "order": [4, 3]}`` means seq 4 is sent before
    seq 3 -- but both still belong where their seq puts them, between
    seq 2 and seq 5.
    """
    by_wave: dict[str, list[int]] = {}
    for delivery in night["deliveries"]:
        by_wave.setdefault(delivery.get("wave", "seq"), []).append(
            delivery["event"]["seq"]
        )

    # The order inside each out-of-order wave.
    inside: dict[str, list[int]] = {}
    for wave in night["waves"]:
        if wave["kind"] == "ooo":
            inside["ooo"] = list(wave["order"])

    order: list[int] = []
    for delivery in night["deliveries"]:
        seq = delivery["event"]["seq"]
        wave = delivery.get("wave", "seq")
        if wave in inside:
            # The wave's members are emitted together, in the wave's order.
            if seq == inside[wave][0]:
                order.extend(inside[wave])
            continue
        order.append(seq)
    return order


def test_night0_replays_exactly_over_http(server: LiveServer, night0):
    """Night 0, delivered in seq order, answers exactly as shipped."""
    by_seq = {d["event"]["seq"]: d for d in night0["deliveries"]}

    session_id = "S-LIVE-NIGHT0"
    for seq in sorted(by_seq):
        event = copy.deepcopy(by_seq[seq]["event"])
        event["session_id"] = session_id
        status, body = server.post(event)
        assert status == by_seq[seq]["status"], f"seq {seq}"
        assert body == by_seq[seq]["body"], f"seq {seq}: {body}"


def test_night0_replays_when_its_wave_arrives_out_of_order(server: LiveServer, night0):
    """The ``ooo`` wave is a burst: seq 4 lands before seq 3, 100 ms apart.

    Both must still be answered, and the night must not lose seq 3 to the
    gap timeout while the wave is in flight.
    """
    by_seq = {d["event"]["seq"]: d for d in night0["deliveries"]}

    # The wave members, in the order the grader sends them.
    wave = night0["waves"][0]
    assert wave["kind"] == "ooo"
    wave_members = wave["order"]

    session_id = "S-LIVE-NIGHT0-WAVE"
    # Everything before the wave, in order.
    before = [seq for seq in sorted(by_seq) if seq < min(wave_members)]
    for seq in before:
        event = copy.deepcopy(by_seq[seq]["event"])
        event["session_id"] = session_id
        status, body = server.post(event)
        assert status == by_seq[seq]["status"], f"seq {seq}"
        assert body == by_seq[seq]["body"], f"seq {seq}: {body}"

    # Now the wave, concurrently, with the grader's 100 ms stagger.
    results: dict[int, tuple[int, dict[str, Any]]] = {}

    def deliver(seq: int) -> None:
        event = copy.deepcopy(by_seq[seq]["event"])
        event["session_id"] = session_id
        results[seq] = server.post(event)

    threads = []
    started = time.monotonic()
    for index, seq in enumerate(wave_members):
        thread = threading.Thread(target=deliver, args=(seq,))
        thread.start()
        threads.append(thread)
        if index < len(wave_members) - 1:
            time.sleep(0.1)

    for thread in threads:
        thread.join(timeout=20)
    elapsed = time.monotonic() - started

    for seq in wave_members:
        status, body = results[seq]
        assert status == by_seq[seq]["status"], f"seq {seq}"
        assert body == by_seq[seq]["body"], f"seq {seq}: {body}"

    # The wave must not have waited out the whole gap timeout.
    assert elapsed < 1.4

    # The rest of the night still goes through.
    for seq in sorted(by_seq):
        if seq <= max(wave_members):
            continue
        event = copy.deepcopy(by_seq[seq]["event"])
        event["session_id"] = session_id
        status, body = server.post(event)
        assert status == by_seq[seq]["status"], f"seq {seq}"
        assert body == by_seq[seq]["body"], f"seq {seq}: {body}"


def test_night0_answers_the_same_way_twice(server: LiveServer, night0):
    """A second night with the same events gives the same answers."""
    by_seq = {d["event"]["seq"]: d for d in night0["deliveries"]}

    session_id = "S-LIVE-NIGHT0-AGAIN"
    for seq in sorted(by_seq):
        event = copy.deepcopy(by_seq[seq]["event"])
        event["session_id"] = session_id
        status, body = server.post(event)
        assert status == by_seq[seq]["status"], f"seq {seq}"
        assert body == by_seq[seq]["body"], f"seq {seq}: {body}"
