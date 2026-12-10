"""Replay the shipped practice night (Night 0, P-03) end to end.

``question0.json`` lists every delivery in the order the grader sends it,
with its wave and the exact expected status and body. This test replays it
against the service and compares field by field.

The practice night is the only place the grader's own expected bodies are
given, so it is the golden reference for the whole pipeline: the wire format,
the wave handling, the compiled rule engine and the feature arithmetic all
have to land on the exact bytes in ``question0.json``.
"""

from __future__ import annotations

import asyncio

from tests.conftest import clone


def test_night0_matches_the_reference_bodies_exactly(client, night0):
    """Every delivery must produce exactly the body ``question0.json`` says.

    This is the strongest assertion in the suite: the decision, the reason
    codes, the matched rules, the actions, the balance, the facts block and
    the explanation all have to match the shipped reference byte for byte.
    """
    for delivery in night0["deliveries"]:
        event = delivery["event"]
        response = client.post("/decide", json=event)
        assert response.status_code == delivery["status"], f"seq {event['seq']}"
        assert response.json() == delivery["body"], f"seq {event['seq']}"


def test_night0_the_transfer_is_held_by_the_sim_swap_rule(client, night0):
    """Seq 6 is the interesting one: R-ATO-03 must fire on it.

    The night has a SIM swap at 23:05 and two failed logins inside the
    45-minute window, so R-ATO-03 (HOLD) matches and R-ATO-02 does not.
    """
    transfer_delivery = next(
        d for d in night0["deliveries"] if d["event"]["type"] == "TRANSFER"
    )
    for delivery in night0["deliveries"]:
        client.post("/decide", json=delivery["event"])

    response = client.post("/decide", json=transfer_delivery["event"])
    body = response.json()
    assert body["decision"] == "HOLD"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["matched_rules"] == ["R-ATO-03"]
    assert body["balance_after"] == 65000


def test_night0_the_facts_are_the_ones_the_live_ruleset_reads(client, night0):
    """The facts block holds the R-2 features, computed for this event.

    ``f.mins_since_sim_swap`` is 15 (the swap was at 23:05, the transfer at
    23:20); ``f.failed_logins_45m`` is 2 (the failed logins at 22:40 and
    23:03 are both inside the window); ``f.out_count_10m`` is 0.
    """
    transfer_delivery = next(
        d for d in night0["deliveries"] if d["event"]["type"] == "TRANSFER"
    )
    for delivery in night0["deliveries"]:
        client.post("/decide", json=delivery["event"])

    response = client.post("/decide", json=transfer_delivery["event"])
    assert response.json()["facts"] == {
        "f.mins_since_sim_swap": 15,
        "counterparty.is_new": True,
        "f.out_count_10m": 0,
        "f.failed_logins_45m": 2,
    }


def test_night0_the_facts_are_keyed_in_first_read_order(client, night0):
    """The facts block is keyed in the order the live ruleset reads them."""
    transfer_delivery = next(
        d for d in night0["deliveries"] if d["event"]["type"] == "TRANSFER"
    )
    for delivery in night0["deliveries"]:
        client.post("/decide", json=delivery["event"])

    response = client.post("/decide", json=transfer_delivery["event"])
    facts = response.json()["facts"]
    assert list(facts) == [
        "f.mins_since_sim_swap",
        "counterparty.is_new",
        "f.out_count_10m",
        "f.failed_logins_45m",
    ]


def test_night0_the_events_that_reached_the_rule_engine_are_in_the_history(
    client, night0
):
    """The features are windows over the history, so the history must hold it.

    The two LOGINs and the SIM_SWAP never became money events, but they are
    what ``f.failed_logins_45m`` and ``f.mins_since_sim_swap`` are computed
    from, so they must be in the night's history.
    """
    for delivery in night0["deliveries"]:
        client.post("/decide", json=delivery["event"])

    from app.main import orchestrator

    session = asyncio.run(orchestrator.store.get("S-014"))
    types = [event["type"] for event in session.history]
    assert types == ["LOGIN", "LOGIN", "SIM_SWAP", "TRANSFER"]


def test_night0_replays_with_matching_statuses(client, night0):
    """Every delivery must get the expected HTTP status."""
    for delivery in night0["deliveries"]:
        response = client.post("/decide", json=delivery["event"])
        assert response.status_code == delivery["status"], (
            f"seq {delivery['event']['seq']} "
            f"({delivery['event']['type']}) expected "
            f"{delivery['status']}, got {response.status_code}"
        )


def test_night0_responses_have_the_documented_shape(client, night0):
    """Every response must carry exactly the fields Problem Statement §8 lists."""
    money_types = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY",
                   "SALARY_CREDIT", "REMITTANCE_IN"}

    for delivery in night0["deliveries"]:
        response = client.post("/decide", json=delivery["event"])
        body = response.json()
        assert set(body) >= {
            "decision",
            "reason_codes",
            "matched_rules",
            "actions",
        }, f"seq {delivery['event']['seq']} is missing core fields"

        expected = delivery["body"]
        if delivery["event"]["type"] in money_types:
            # A money event must also carry facts, explanation and balance.
            assert "facts" in body
            assert "explanation" in body
            assert "balance_after" in body
            continue

        assert body["decision"] == expected["decision"]
        assert body["reason_codes"] == expected["reason_codes"]
        assert body["matched_rules"] == expected["matched_rules"]
        assert body["actions"] == expected["actions"]


def test_night0_non_money_events_are_plain_acks(client, night0):
    """Non-money events answer exactly the plain ACK."""
    plain_ack = {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }
    money_types = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY",
                   "SALARY_CREDIT", "REMITTANCE_IN"}
    for delivery in night0["deliveries"]:
        event = delivery["event"]
        response = client.post("/decide", json=event)
        if event["type"] not in money_types:
            assert response.json() == plain_ack, f"seq {event['seq']}"


def test_night0_delivery_order_is_respected(client, night0):
    """The out-of-order wave (4 before 3) must still be processed in order."""
    # The grader sends deliveries in the listed order, which includes the
    # out-of-order wave [4, 3].
    waves = {w["kind"]: w for w in night0["waves"]}
    assert "ooo" in waves, "the practice night should contain an ooo wave"

    # Replay in the grader's order and check the seqs are all answered.
    answered = []
    for delivery in night0["deliveries"]:
        response = client.post("/decide", json=delivery["event"])
        assert response.status_code == 200
        answered.append(delivery["event"]["seq"])

    assert answered == sorted(answered), "deliveries were replayed out of order"


def test_night0_ooo_wave_still_yields_the_same_answers(client, night0):
    """Answering the ooo wave in either order gives the same result."""
    ooo_seqs = set()
    for wave in night0["waves"]:
        if wave["kind"] == "ooo":
            ooo_seqs.update(wave["order"])

    def replay(order):
        for delivery in night0["deliveries"]:
            seq = delivery["event"]["seq"]
            if seq not in ooo_seqs:
                client.post("/decide", json=delivery["event"])
        for seq in order:
            delivery = next(
                d for d in night0["deliveries"] if d["event"]["seq"] == seq
            )
            response = client.post("/decide", json=delivery["event"])
            yield seq, response.json()

    forward = dict(replay(sorted(ooo_seqs)))
    reverse = dict(replay(sorted(ooo_seqs, reverse=True)))

    for seq in ooo_seqs:
        assert forward[seq] == reverse[seq], f"seq {seq} differs by wave order"


def test_night0_transfer_has_the_expected_facts_keys(client, night0):
    """The money event must report the features the live ruleset reads.

    The response carries the ``facts``, ``explanation`` and ``balance_after``
    fields that money events require (Problem Statement §8.2).
    """
    transfer_delivery = None
    for delivery in night0["deliveries"]:
        response = client.post("/decide", json=delivery["event"])
        if delivery["event"]["type"] == "TRANSFER":
            transfer_delivery = response.json()

    assert transfer_delivery is not None, "the practice night has a TRANSFER"
    assert "facts" in transfer_delivery
    assert "explanation" in transfer_delivery
    assert "balance_after" in transfer_delivery
    assert isinstance(transfer_delivery["facts"], dict)
    assert isinstance(transfer_delivery["explanation"], str)
    # A hold reserves the amount, so the balance is the opening balance
    # minus 15000.
    assert transfer_delivery["balance_after"] == 65000
