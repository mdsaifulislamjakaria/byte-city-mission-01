"""The features: windows over the night's history (Rule Language §1.6).

The §2 keyword table says, for every feature, *what* is counted, the *key* it
shares with the current event, the *window*, whether the current event counts,
and what the value is when nothing counts. These tests pin each of those five
down, one feature at a time, plus the six rules of §1.6 that apply to all of
them.
"""

from __future__ import annotations

import pytest

from app import features, keywords
from app.session import Session


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def session_with(*events: dict) -> Session:
    """A session whose history holds the given events, in order."""
    session = Session(session_id="S-T")
    session.history.extend(events)
    return session


def event(
    type: str,
    ts: str,
    seq: int = 1,
    account_id: str | None = "A-1",
    customer_id: str | None = "C-1",
    card_id: str | None = None,
    device_id: str | None = None,
    agent_id: str | None = None,
    counterparty_id: str | None = None,
    amount: int | None = None,
    success: bool | None = None,
    memo: str | None = None,
    method: str | None = None,
    new_device_id: str | None = None,
    first_seen: str | None = None,
) -> dict:
    """A minimal event with only the fields a feature may look at."""
    payload: dict = {"type": type, "ts": ts, "seq": seq}
    if customer_id is not None:
        payload["customer"] = {"id": customer_id}
    if account_id is not None:
        payload["account_id"] = account_id
    if card_id is not None:
        payload["card_id"] = card_id
    if device_id is not None:
        payload["device_id"] = device_id
    if agent_id is not None:
        payload["agent_id"] = agent_id
    if amount is not None:
        payload["amount"] = amount
    if success is not None:
        payload["success"] = success
    if memo is not None:
        payload["memo"] = memo
    if method is not None:
        payload["method"] = method
    if new_device_id is not None:
        payload["new_device_id"] = new_device_id
    if counterparty_id is not None:
        payload["counterparty"] = {"account_id": counterparty_id}
        if first_seen is not None:
            payload["counterparty"]["first_seen"] = first_seen
    return payload


def fact(session: Session, payload: dict, name: str):
    return features.compute_fact(session, payload, name)


# ---------------------------------------------------------------------------
# The table itself
# ---------------------------------------------------------------------------


def test_every_feature_keyword_has_an_implementation():
    """No feature in the keyword table may be left unimplemented."""
    table = set(features.FEATURE_TABLE)
    declared = {kw.keyword for kw in keywords.FEATURES}
    assert table == declared


def test_every_feature_keyword_has_a_resolvable_phrase():
    """Every feature must be reachable from the English the desk uses."""
    for keyword in features.FEATURE_TABLE:
        assert keywords.resolve_fact(keyword) is not None or keyword.startswith(
            "f."
        ), keyword


# ---------------------------------------------------------------------------
# §1.6 item 3 -- the key
# ---------------------------------------------------------------------------


def test_a_past_event_of_another_account_does_not_count():
    session = session_with(
        event("TRANSFER", "2026-12-10T23:00:00+06:00", account_id="A-OTHER", amount=100)
    )
    now = event("TRANSFER", "2026-12-10T23:05:00+06:00", account_id="A-1", amount=50)
    assert fact(session, now, "f.out_count_10m") == 0


def test_a_past_event_of_another_customer_does_not_count():
    session = session_with(
        event("LOGIN", "2026-12-10T23:00:00+06:00", customer_id="C-OTHER", success=False)
    )
    now = event("LOGIN", "2026-12-10T23:05:00+06:00", customer_id="C-1", success=False)
    assert fact(session, now, "f.failed_logins_45m") == 0


def test_a_past_event_without_the_key_never_counts():
    """A past event with no value at the key never counts (§1.6 item 3)."""
    session = session_with(
        event("CARD_TXN", "2026-12-10T23:00:00+06:00", card_id=None, amount=100)
    )
    now = event(
        "CARD_TXN", "2026-12-10T23:05:00+06:00", card_id="CARD-1", amount=50
    )
    assert fact(session, now, "f.card_30m") == 0


def test_the_feature_is_missing_when_the_current_event_has_no_key():
    """If the current event has no value at the key, the feature is missing."""
    session = session_with(
        event("CARD_TXN", "2026-12-10T23:00:00+06:00", card_id="CARD-1", amount=100)
    )
    now = event("CARD_TXN", "2026-12-10T23:05:00+06:00", card_id=None, amount=50)
    assert fact(session, now, "f.card_30m") is None


def test_keys_of_different_types_do_not_match():
    """``"1"`` is not ``1``: the key values must have the same JSON type.

    The key is present on the current event, so the feature is not missing --
    it simply counted nothing, because the past event is on another card.
    """
    session = session_with(
        event("CARD_TXN", "2026-12-10T23:00:00+06:00", card_id="1", amount=100)
    )
    now = event("CARD_TXN", "2026-12-10T23:05:00+06:00", card_id=1, amount=50)
    assert fact(session, now, "f.card_30m") == 0


# ---------------------------------------------------------------------------
# §1.6 item 4 -- the window
# ---------------------------------------------------------------------------


def test_the_window_includes_both_ends():
    """The window is ``[t - W, t]``, both ends included."""
    session = session_with(
        event("TRANSFER", "2026-12-10T23:00:00+06:00", amount=100),
        event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=100),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    # 23:00 is exactly 10 minutes before 23:10, so both count.
    assert fact(session, now, "f.out_count_10m") == 2


def test_an_event_just_outside_the_window_does_not_count():
    session = session_with(
        event("TRANSFER", "2026-12-10T22:59:59+06:00", amount=100)
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.out_count_10m") == 0


def test_a_future_event_does_not_count():
    session = session_with(
        event("TRANSFER", "2026-12-10T23:20:00+06:00", amount=100)
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.out_count_10m") == 0


def test_each_window_feature_uses_its_own_window():
    session = session_with(
        event("TRANSFER", "2026-12-10T23:05:00+06:00", amount=100),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    # 23:05 is 5 minutes before 23:10.
    assert fact(session, now, "f.out_count_10m") == 1
    assert fact(session, now, "f.out_count_15m") == 1
    assert fact(session, now, "f.out_count_30m") == 1


def test_a_window_the_table_does_not_define_is_a_missing_fact():
    """``f.out_count_5m`` is not a keyword, so it reads as missing (§1.6 item 5)."""
    session = session_with(
        event("TRANSFER", "2026-12-10T23:09:00+06:00", amount=100),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.out_count_5m") is None


# ---------------------------------------------------------------------------
# §1.6 -- whether the current event counts
# ---------------------------------------------------------------------------


def test_the_current_event_does_not_count_for_a_plain_count():
    """``f.out_count_10m`` says "the current event does not count"."""
    session = session_with()
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.out_count_10m") == 0


def test_the_current_event_counts_for_the_rows_that_say_so():
    """``f.out_sum_30m_inc`` says "the current event also counts"."""
    session = session_with()
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.out_sum_30m_inc") == 50
    assert fact(session, now, "f.out_sum_30m") == 0


def test_the_current_event_counts_only_if_it_qualifies():
    """A current event that is not of the counted type does not count."""
    session = session_with()
    now = event("BILL_PAY", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.out_sum_30m_inc") == 50

    session = session_with()
    now = event("LOGIN", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.out_sum_30m_inc") == 0


def test_the_current_event_is_not_counted_twice():
    """The event is in the history when its own features are computed."""
    session = session_with()
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    session.history.append(now)
    assert fact(session, now, "f.out_sum_30m_inc") == 50
    assert fact(session, now, "f.out_count_10m") == 0


# ---------------------------------------------------------------------------
# The counts
# ---------------------------------------------------------------------------


def test_a_count_is_zero_when_nothing_counts():
    session = session_with()
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.out_count_10m") == 0


def test_a_count_only_counts_the_right_event_types():
    session = session_with(
        event("TRANSFER", "2026-12-10T23:05:00+06:00", amount=100),
        event("MFS_CASHOUT", "2026-12-10T23:05:00+06:00", amount=100),
        event("CARD_TXN", "2026-12-10T23:05:00+06:00", amount=100),
        event("BILL_PAY", "2026-12-10T23:05:00+06:00", amount=100),
        event("SALARY_CREDIT", "2026-12-10T23:05:00+06:00", amount=100),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.out_count_10m") == 4


def test_bill_payments_are_counted_by_their_own_window():
    session = session_with(
        event("BILL_PAY", "2026-12-10T23:05:00+06:00", amount=100),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.bills_20m") == 1
    # The card count is keyed by card_id, and a transfer has none, so that
    # feature is missing rather than zero.
    assert fact(session, now, "f.card_30m") is None


def test_card_payments_are_keyed_by_the_card():
    session = session_with(
        event("CARD_TXN", "2026-12-10T23:05:00+06:00", card_id="CARD-1", amount=100),
        event("CARD_TXN", "2026-12-10T23:05:00+06:00", card_id="CARD-2", amount=100),
    )
    now = event(
        "CARD_TXN", "2026-12-10T23:10:00+06:00", card_id="CARD-1", amount=50
    )
    assert fact(session, now, "f.card_30m") == 1


def test_cash_outs_are_keyed_by_the_customer_or_the_account():
    """``f.cash_count_60m`` is keyed by the customer; ``f.cashouts_10m`` by the account."""
    session = session_with(
        event(
            "MFS_CASHOUT",
            "2026-12-10T23:05:00+06:00",
            account_id="A-1",
            customer_id="C-1",
            amount=100,
        ),
        event(
            "MFS_CASHOUT",
            "2026-12-10T23:05:00+06:00",
            account_id="A-2",
            customer_id="C-1",
            amount=100,
        ),
    )
    now = event(
        "MFS_CASHOUT",
        "2026-12-10T23:10:00+06:00",
        account_id="A-1",
        customer_id="C-1",
        amount=50,
    )
    assert fact(session, now, "f.cash_count_60m") == 2
    assert fact(session, now, "f.cashouts_10m") == 1


def test_failed_logins_are_keyed_by_the_customer():
    session = session_with(
        event("LOGIN", "2026-12-10T23:05:00+06:00", success=False),
        event("LOGIN", "2026-12-10T23:05:00+06:00", success=True),
    )
    now = event("LOGIN", "2026-12-10T23:10:00+06:00", success=False)
    assert fact(session, now, "f.failed_logins_45m") == 1


def test_the_failed_login_windows_are_the_ones_the_table_defines():
    session = session_with(
        event("LOGIN", "2026-12-10T22:40:00+06:00", success=False),
        event("LOGIN", "2026-12-10T23:03:00+06:00", success=False),
    )
    now = event("LOGIN", "2026-12-10T23:20:00+06:00", success=False)
    assert fact(session, now, "f.failed_logins_20m") == 1
    assert fact(session, now, "f.failed_logins_30m") == 1
    assert fact(session, now, "f.failed_logins_45m") == 2
    assert fact(session, now, "f.failed_logins_60m") == 2


def test_the_failed_25m_window_is_its_own():
    session = session_with(
        event("LOGIN", "2026-12-10T22:50:00+06:00", success=False),
    )
    now = event("LOGIN", "2026-12-10T23:20:00+06:00", success=False)
    # 22:50 is 30 minutes before 23:20 -- inside 25? No: 30 > 25.
    assert fact(session, now, "f.failed_25m") == 0
    assert fact(session, now, "f.failed_logins_30m") == 1


def test_dev_fail_counts_failed_logins_of_the_same_device():
    session = session_with(
        event("LOGIN", "2026-12-10T23:05:00+06:00", device_id="D-1", success=False),
        event("LOGIN", "2026-12-10T23:05:00+06:00", device_id="D-2", success=False),
    )
    now = event("LOGIN", "2026-12-10T23:10:00+06:00", device_id="D-1", success=False)
    assert fact(session, now, "f.dev_fail_30m") == 1


def test_dev_big_counts_large_transfers_of_the_same_device():
    session = session_with(
        event("TRANSFER", "2026-12-10T23:05:00+06:00", device_id="D-1", amount=10000),
        event("TRANSFER", "2026-12-10T23:05:00+06:00", device_id="D-1", amount=9999),
        event("MFS_CASHOUT", "2026-12-10T23:05:00+06:00", device_id="D-1", amount=50000),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", device_id="D-1", amount=50)
    assert fact(session, now, "f.dev_big_60m") == 2


def test_small_card_counts_small_card_payments_of_the_same_card():
    session = session_with(
        event("CARD_TXN", "2026-12-10T23:05:00+06:00", card_id="K-1", amount=100),
        event("CARD_TXN", "2026-12-10T23:05:00+06:00", card_id="K-1", amount=101),
    )
    now = event("CARD_TXN", "2026-12-10T23:10:00+06:00", card_id="K-1", amount=50)
    assert fact(session, now, "f.small_card_10m") == 1


# ---------------------------------------------------------------------------
# The distinct counts
# ---------------------------------------------------------------------------


def test_distinct_counts_different_values():
    """``f.devices_60m`` counts the different device ids of earlier logins."""
    session = session_with(
        event("LOGIN", "2026-12-10T23:05:00+06:00", device_id="D-1", success=True),
        event("LOGIN", "2026-12-10T23:05:00+06:00", device_id="D-2", success=True),
        event("LOGIN", "2026-12-10T23:05:00+06:00", device_id="D-1", success=True),
    )
    now = event("LOGIN", "2026-12-10T23:10:00+06:00", device_id="D-3", success=True)
    assert fact(session, now, "f.devices_60m") == 2


def test_distinct_counts_values_of_different_types_as_different():
    session = session_with(
        event("LOGIN", "2026-12-10T23:05:00+06:00", device_id="1", success=True),
    )
    now = event("LOGIN", "2026-12-10T23:10:00+06:00", device_id="D-3", success=True)
    assert fact(session, now, "f.devices_60m") == 1


def test_agents_counts_the_different_agent_ids():
    session = session_with(
        event("MFS_CASHOUT", "2026-12-10T23:05:00+06:00", agent_id="AG-1", amount=100),
        event("MFS_CASHOUT", "2026-12-10T23:05:00+06:00", agent_id="AG-2", amount=100),
        event("MFS_CASHOUT", "2026-12-10T23:05:00+06:00", agent_id="AG-1", amount=100),
    )
    now = event("MFS_CASHOUT", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.agents_90m") == 2


def test_dev_people_counts_the_different_customers_of_one_device():
    session = session_with(
        event("LOGIN", "2026-12-10T23:05:00+06:00", customer_id="C-1", device_id="D-1"),
        event("LOGIN", "2026-12-10T23:05:00+06:00", customer_id="C-2", device_id="D-1"),
    )
    now = event("LOGIN", "2026-12-10T23:10:00+06:00", customer_id="C-3", device_id="D-1")
    assert fact(session, now, "f.dev_people_60m") == 2


def test_the_sender_rows_count_the_different_sending_accounts():
    """``f.payers_60m`` is keyed by the payee; the senders are the accounts."""
    session = session_with(
        event(
            "TRANSFER",
            "2026-12-10T23:05:00+06:00",
            account_id="A-1",
            counterparty_id="X-1",
            amount=100,
        ),
        event(
            "TRANSFER",
            "2026-12-10T23:05:00+06:00",
            account_id="A-2",
            counterparty_id="X-1",
            amount=100,
        ),
    )
    now = event(
        "TRANSFER",
        "2026-12-10T23:10:00+06:00",
        account_id="A-1",
        counterparty_id="X-1",
        amount=50,
    )
    assert fact(session, now, "f.payers_60m") == 2


def test_the_sender_rows_that_count_the_current_event():
    """``f.senders_15m`` and ``f.senders_to_cp_60m`` count the current event."""
    session = session_with()
    now = event(
        "TRANSFER",
        "2026-12-10T23:10:00+06:00",
        account_id="A-1",
        counterparty_id="X-1",
        amount=50,
    )
    assert fact(session, now, "f.senders_15m") == 1
    assert fact(session, now, "f.senders_to_cp_60m") == 1
    assert fact(session, now, "f.payers_60m") == 0
    assert fact(session, now, "f.cp_senders_30m") == 1


# ---------------------------------------------------------------------------
# The sums
# ---------------------------------------------------------------------------


def test_a_sum_adds_the_amounts():
    session = session_with(
        event("TRANSFER", "2026-12-10T23:05:00+06:00", amount=100),
        event("TRANSFER", "2026-12-10T23:05:00+06:00", amount=250),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.out_sum_30m") == 350


def test_a_sum_skips_events_without_an_amount():
    session = session_with(
        event("LOGIN", "2026-12-10T23:05:00+06:00", success=True),
        event("TRANSFER", "2026-12-10T23:05:00+06:00", amount=100),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.out_sum_30m") == 100


def test_a_sum_is_zero_when_nothing_counts():
    session = session_with()
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.out_sum_30m") == 0


def test_cust_amt_sums_transfers_and_logins_of_the_customer():
    session = session_with(
        event("TRANSFER", "2026-12-10T23:05:00+06:00", customer_id="C-1", amount=100),
        event("LOGIN", "2026-12-10T23:05:00+06:00", customer_id="C-1", success=True),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", customer_id="C-1", amount=50)
    assert fact(session, now, "f.cust_amt_60m") == 100


def test_out_new_sum_counts_transfers_to_a_payee_never_paid_before():
    """``f.out_new_sum_90m`` counts only transfers with a null first_seen."""
    session = session_with(
        event(
            "TRANSFER",
            "2026-12-10T23:05:00+06:00",
            amount=100,
            counterparty_id="X-1",
        ),
        event(
            "TRANSFER",
            "2026-12-10T23:05:00+06:00",
            amount=250,
            counterparty_id="X-2",
            first_seen="2026-01-01T00:00:00+06:00",
        ),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.out_new_sum_90m") == 100


# ---------------------------------------------------------------------------
# The maxima
# ---------------------------------------------------------------------------


def test_a_maximum_is_missing_when_nothing_counts():
    """The maxima say "Missing if none", not 0."""
    session = session_with()
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.tr_max_60m") is None
    assert fact(session, now, "f.card_max_30m") is None
    assert fact(session, now, "f.cash_max_45m") is None


def test_a_maximum_takes_the_largest_amount():
    session = session_with(
        event("TRANSFER", "2026-12-10T23:05:00+06:00", amount=100),
        event("TRANSFER", "2026-12-10T23:05:00+06:00", amount=250),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.tr_max_60m") == 250


def test_the_maximum_that_counts_the_current_event():
    """``f.card_max_120m`` says "the current event also counts"."""
    session = session_with()
    now = event("CARD_TXN", "2026-12-10T23:10:00+06:00", card_id="K-1", amount=500)
    assert fact(session, now, "f.card_max_120m") == 500
    assert fact(session, now, "f.card_max_30m") is None


# ---------------------------------------------------------------------------
# The "latest earlier event" rows
# ---------------------------------------------------------------------------


def test_the_last_memo_is_the_memo_of_the_latest_earlier_transfer():
    session = session_with(
        event("TRANSFER", "2026-12-10T23:05:00+06:00", memo="first"),
        event("TRANSFER", "2026-12-10T23:08:00+06:00", memo="second"),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00")
    assert fact(session, now, "f.last_memo") == "second"


def test_the_last_out_memo_also_covers_cash_outs():
    session = session_with(
        event("TRANSFER", "2026-12-10T23:05:00+06:00", memo="first"),
        event("MFS_CASHOUT", "2026-12-10T23:08:00+06:00", memo="second"),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00")
    assert fact(session, now, "f.last_out_memo") == "second"
    assert fact(session, now, "f.last_memo") == "first"


def test_the_last_memo_is_missing_when_the_latest_transfer_has_no_memo():
    session = session_with(
        event("TRANSFER", "2026-12-10T23:05:00+06:00", memo="first"),
        event("TRANSFER", "2026-12-10T23:08:00+06:00"),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00")
    assert fact(session, now, "f.last_memo") is None


def test_the_last_memo_is_missing_when_there_is_no_earlier_transfer():
    session = session_with()
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", memo="current")
    assert fact(session, now, "f.last_memo") is None


def test_the_last_reset_method_is_the_method_of_the_latest_reset():
    session = session_with(
        event("PASSWORD_RESET", "2026-12-10T23:05:00+06:00", method="SMS"),
        event("PASSWORD_RESET", "2026-12-10T23:08:00+06:00", method="EMAIL"),
    )
    now = event("LOGIN", "2026-12-10T23:10:00+06:00", success=True)
    assert fact(session, now, "f.last_reset_method") == "EMAIL"


def test_new_device_is_the_new_device_id_of_the_latest_device_change():
    session = session_with(
        event("DEVICE_CHANGE", "2026-12-10T23:05:00+06:00", new_device_id="D-1"),
        event("DEVICE_CHANGE", "2026-12-10T23:08:00+06:00", new_device_id="D-2"),
    )
    now = event("LOGIN", "2026-12-10T23:10:00+06:00", success=True)
    assert fact(session, now, "f.new_device") == "D-2"


def test_the_latest_earlier_event_ignores_an_event_that_happened_later():
    """These rows have no window, but "earlier" still bounds them."""
    session = session_with(
        event("TRANSFER", "2026-12-10T23:05:00+06:00", memo="earlier"),
        event("TRANSFER", "2026-12-10T23:30:00+06:00", memo="later"),
    )
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00")
    assert fact(session, now, "f.last_memo") == "earlier"


def test_minutes_since_ignores_an_event_that_happened_later():
    session = session_with(
        event("SIM_SWAP", "2026-12-10T23:05:00+06:00"),
        event("SIM_SWAP", "2026-12-10T23:30:00+06:00"),
    )
    now = event("TRANSFER", "2026-12-10T23:20:00+06:00")
    assert fact(session, now, "f.mins_since_sim_swap") == 15


def test_minutes_since_is_missing_when_only_later_events_exist():
    session = session_with(
        event("SIM_SWAP", "2026-12-10T23:30:00+06:00"),
    )
    now = event("TRANSFER", "2026-12-10T23:20:00+06:00")
    assert fact(session, now, "f.mins_since_sim_swap") is None


# ---------------------------------------------------------------------------
# The "minutes since" rows
# ---------------------------------------------------------------------------


def test_minutes_since_sim_swap_is_whole_minutes():
    session = session_with(
        event("SIM_SWAP", "2026-12-10T23:05:00+06:00"),
    )
    now = event("TRANSFER", "2026-12-10T23:20:00+06:00")
    assert fact(session, now, "f.mins_since_sim_swap") == 15


def test_minutes_since_rounds_down():
    session = session_with(
        event("SIM_SWAP", "2026-12-10T23:05:30+06:00"),
    )
    now = event("TRANSFER", "2026-12-10T23:20:00+06:00")
    assert fact(session, now, "f.mins_since_sim_swap") == 14


def test_minutes_since_is_missing_when_there_is_no_earlier_event():
    session = session_with()
    now = event("TRANSFER", "2026-12-10T23:20:00+06:00")
    assert fact(session, now, "f.mins_since_sim_swap") is None
    assert fact(session, now, "f.mins_since_login") is None
    assert fact(session, now, "f.mins_since_reset") is None
    assert fact(session, now, "f.mins_since_device_change") is None
    assert fact(session, now, "f.mins_since_out") is None


def test_minutes_since_login_only_counts_successful_logins():
    session = session_with(
        event("LOGIN", "2026-12-10T23:05:00+06:00", success=False),
        event("LOGIN", "2026-12-10T23:10:00+06:00", success=True),
    )
    now = event("LOGIN", "2026-12-10T23:20:00+06:00", success=True)
    assert fact(session, now, "f.mins_since_login") == 10
    assert fact(session, now, "f.mins_since_fail") == 15


def test_minutes_since_out_covers_the_four_outgoing_kinds():
    session = session_with(
        event("MFS_CASHOUT", "2026-12-10T23:00:00+06:00"),
    )
    now = event("TRANSFER", "2026-12-10T23:20:00+06:00")
    assert fact(session, now, "f.mins_since_out") == 20


def test_minutes_since_takes_the_latest_earlier_event():
    session = session_with(
        event("SIM_SWAP", "2026-12-10T22:00:00+06:00"),
        event("SIM_SWAP", "2026-12-10T23:05:00+06:00"),
    )
    now = event("TRANSFER", "2026-12-10T23:20:00+06:00")
    assert fact(session, now, "f.mins_since_sim_swap") == 15


def test_minutes_since_uses_the_customer_as_the_key():
    session = session_with(
        event("SIM_SWAP", "2026-12-10T23:05:00+06:00", customer_id="C-OTHER"),
    )
    now = event("TRANSFER", "2026-12-10T23:20:00+06:00", customer_id="C-1")
    assert fact(session, now, "f.mins_since_sim_swap") is None


# ---------------------------------------------------------------------------
# The other fact kinds
# ---------------------------------------------------------------------------


def test_an_event_field_is_read_by_its_path():
    session = session_with()
    payload = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, payload, "event.amount") == 50
    assert fact(session, payload, "event.type") == "TRANSFER"
    assert fact(session, payload, "event.customer.id") == "C-1"


def test_an_unknown_fact_is_missing():
    session = session_with()
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "f.not_a_feature") is None
    assert fact(session, now, "event.not_a_field") is None
    assert fact(session, now, "") is None


def test_a_builtin_fact_is_computed():
    session = session_with()
    session.balances["A-1"] = 80000
    now = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, now, "account.balance") == 80000
    assert fact(session, now, "txn.hour") == 23


def test_the_money_out_facts_are_missing_on_other_events():
    """``account.balance`` and the other money-out facts are missing."""
    session = session_with()
    session.balances["A-1"] = 80000
    login = event("LOGIN", "2026-12-10T23:10:00+06:00", success=True)
    assert fact(session, login, "account.balance") is None
    assert fact(session, login, "txn.hour") is None
    assert fact(session, login, "txn.geo_is_home") is None
    assert fact(session, login, "txn.amount_pct_of_monthly_avg") is None


def test_the_transfer_facts_are_missing_on_other_events():
    """The ``counterparty.*`` facts are TRANSFER only."""
    session = session_with()
    cashout = event("MFS_CASHOUT", "2026-12-10T23:10:00+06:00", amount=50)
    assert fact(session, cashout, "counterparty.is_new") is None
    assert fact(session, cashout, "counterparty.first_seen_days") is None
    assert fact(session, cashout, "counterparty.confirmed_fraud") is None
    assert fact(session, cashout, "counterparty.mins_since_beneficiary_add") is None


def test_counterparty_is_new_is_just_first_seen_being_null():
    """``counterparty.is_new`` is exactly "first_seen is null"."""
    session = session_with()
    payload = event(
        "TRANSFER",
        "2026-12-10T23:10:00+06:00",
        amount=50,
        counterparty_id="X-1",
        first_seen=None,
    )
    assert fact(session, payload, "counterparty.is_new") is True

    payload = event(
        "TRANSFER",
        "2026-12-10T23:10:00+06:00",
        amount=50,
        counterparty_id="X-1",
        first_seen="2026-12-09T00:00:00+06:00",
    )
    assert fact(session, payload, "counterparty.is_new") is False

    # Even a payee paid yesterday is not "new".
    payload = event(
        "TRANSFER",
        "2026-12-10T23:10:00+06:00",
        amount=50,
        counterparty_id="X-1",
        first_seen="2026-12-10T00:00:00+06:00",
    )
    assert fact(session, payload, "counterparty.is_new") is False


def test_first_seen_days_counts_calendar_days_in_dhaka():
    """``first_seen`` is a date, and the days are counted on a Dhaka calendar."""
    session = session_with()
    payload = event(
        "TRANSFER",
        "2026-12-10T23:10:00+06:00",
        amount=50,
        counterparty_id="X-1",
        first_seen="2026-12-08",
    )
    assert fact(session, payload, "counterparty.first_seen_days") == 2


def test_first_seen_days_is_missing_when_first_seen_is_null():
    session = session_with()
    payload = event(
        "TRANSFER",
        "2026-12-10T23:10:00+06:00",
        amount=50,
        counterparty_id="X-1",
        first_seen=None,
    )
    assert fact(session, payload, "counterparty.first_seen_days") is None


def test_amount_pct_of_monthly_avg_is_a_floored_percentage():
    """⌊amount x 100 / max(1, avg_monthly_out)⌋"""
    session = session_with()
    payload = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=15000)
    payload["customer"] = {"id": "C-1", "avg_monthly_out": 30000}
    assert fact(session, payload, "txn.amount_pct_of_monthly_avg") == 50

    payload = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=100)
    payload["customer"] = {"id": "C-1", "avg_monthly_out": 30000}
    # 100 * 100 / 30000 = 0.33..., floored to 0.
    assert fact(session, payload, "txn.amount_pct_of_monthly_avg") == 0


def test_amount_pct_of_monthly_avg_uses_at_least_one():
    """The divisor is ``max(1, avg_monthly_out)``, so a zero average is safe."""
    session = session_with()
    payload = event("TRANSFER", "2026-12-10T23:10:00+06:00", amount=500)
    payload["customer"] = {"id": "C-1", "avg_monthly_out": 0}
    assert fact(session, payload, "txn.amount_pct_of_monthly_avg") == 50000


def test_mins_since_beneficiary_add_is_read_from_the_history():
    """The minutes since the customer added this payee as a beneficiary."""
    added = {
        "type": "BENEFICIARY_ADD",
        "ts": "2026-12-10T22:00:00+06:00",
        "seq": 2,
        "customer": {"id": "C-1"},
        "beneficiary": {"account_id": "X-771", "bank": "Eastern", "name": "Payee"},
    }
    session = session_with(added)
    now = event(
        "TRANSFER",
        "2026-12-10T23:00:00+06:00",
        counterparty_id="X-771",
        amount=50,
    )
    assert fact(session, now, "counterparty.mins_since_beneficiary_add") == 60


def test_mins_since_beneficiary_add_is_missing_when_never_added():
    session = session_with()
    now = event(
        "TRANSFER",
        "2026-12-10T23:00:00+06:00",
        counterparty_id="X-771",
        amount=50,
    )
    assert fact(session, now, "counterparty.mins_since_beneficiary_add") is None


def test_mins_since_beneficiary_add_ignores_another_payee():
    added = {
        "type": "BENEFICIARY_ADD",
        "ts": "2026-12-10T22:00:00+06:00",
        "seq": 2,
        "customer": {"id": "C-1"},
        "beneficiary": {"account_id": "X-999", "bank": "Eastern", "name": "Other"},
    }
    session = session_with(added)
    now = event(
        "TRANSFER",
        "2026-12-10T23:00:00+06:00",
        counterparty_id="X-771",
        amount=50,
    )
    assert fact(session, now, "counterparty.mins_since_beneficiary_add") is None


def test_mins_since_beneficiary_add_takes_the_latest_add():
    session = session_with(
        {
            "type": "BENEFICIARY_ADD",
            "ts": "2026-12-10T21:00:00+06:00",
            "seq": 2,
            "customer": {"id": "C-1"},
            "beneficiary": {"account_id": "X-771", "bank": "Eastern", "name": "Payee"},
        },
        {
            "type": "BENEFICIARY_ADD",
            "ts": "2026-12-10T22:30:00+06:00",
            "seq": 3,
            "customer": {"id": "C-1"},
            "beneficiary": {"account_id": "X-771", "bank": "Eastern", "name": "Payee"},
        },
    )
    now = event(
        "TRANSFER",
        "2026-12-10T23:00:00+06:00",
        counterparty_id="X-771",
        amount=50,
    )
    assert fact(session, now, "counterparty.mins_since_beneficiary_add") == 30


def test_mins_since_beneficiary_add_ignores_another_customer():
    added = {
        "type": "BENEFICIARY_ADD",
        "ts": "2026-12-10T22:00:00+06:00",
        "seq": 2,
        "customer": {"id": "C-OTHER"},
        "beneficiary": {"account_id": "X-771", "bank": "Eastern", "name": "Payee"},
    }
    session = session_with(added)
    now = event(
        "TRANSFER",
        "2026-12-10T23:00:00+06:00",
        counterparty_id="X-771",
        amount=50,
    )
    assert fact(session, now, "counterparty.mins_since_beneficiary_add") is None


def test_a_feature_of_an_event_with_no_timestamp_is_missing():
    session = session_with()
    now = {"type": "TRANSFER", "seq": 1}
    assert fact(session, now, "f.out_count_10m") is None


# ---------------------------------------------------------------------------
# The table's contract, row by row
#
# The §2 table says, for each feature: what is counted, the key, the window,
# whether the current event counts, and the filter. This pins those five down
# for every row at once, so a row cannot drift from the table unnoticed.
# ---------------------------------------------------------------------------


#: (keyword, types, key, window, current event counts, kind, filter)
FEATURE_CONTRACT: list[tuple] = [
    # counts
    ("f.agents_90m", ("MFS_CASHOUT",), "account_id", 90, True, "distinct", None),
    ("f.bills_20m", ("BILL_PAY",), "account_id", 20, False, "count", None),
    ("f.card_30m", ("CARD_TXN",), "card_id", 30, False, "count", None),
    ("f.card_cnt_5m", ("CARD_TXN",), "card_id", 5, False, "count", None),
    ("f.card_count_10m", ("CARD_TXN",), "card_id", 10, False, "count", None),
    ("f.card_txn_15m", ("CARD_TXN",), "card_id", 15, False, "count", None),
    ("f.cash_count_60m", ("MFS_CASHOUT",), "customer_id", 60, False, "count", None),
    ("f.cashouts_10m", ("MFS_CASHOUT",), "account_id", 10, False, "count", None),
    (
        "f.cp_senders_30m",
        ("TRANSFER",),
        "counterparty_account_id",
        30,
        True,
        "distinct",
        None,
    ),
    ("f.cust_amt_60m", ("TRANSFER", "LOGIN"), "customer_id", 60, False, "sum", None),
    (
        "f.dev_big_60m",
        ("TRANSFER", "MFS_CASHOUT"),
        "device_id",
        60,
        False,
        "count",
        "amount>=10000",
    ),
    (
        "f.dev_fail_30m",
        ("LOGIN",),
        "device_id",
        30,
        False,
        "count",
        "success=false",
    ),
    (
        "f.dev_people_60m",
        ("LOGIN", "TRANSFER"),
        "device_id",
        60,
        False,
        "distinct",
        None,
    ),
    ("f.devices_60m", ("LOGIN",), "customer_id", 60, False, "distinct", None),
    (
        "f.failed_25m",
        ("LOGIN",),
        "customer_id",
        25,
        False,
        "count",
        "success=false",
    ),
    (
        "f.out_cnt_60m",
        features.OUTGOING,
        "account_id",
        60,
        False,
        "count",
        None,
    ),
    (
        "f.out_new_sum_90m",
        ("TRANSFER",),
        "account_id",
        90,
        False,
        "sum",
        "first_seen missing",
    ),
    (
        "f.out_sum_30m_inc",
        features.OUTGOING,
        "account_id",
        30,
        True,
        "sum",
        None,
    ),
    (
        "f.payers_60m",
        ("TRANSFER",),
        "counterparty_account_id",
        60,
        False,
        "distinct",
        None,
    ),
    (
        "f.senders_15m",
        ("TRANSFER",),
        "counterparty_account_id",
        15,
        True,
        "distinct",
        None,
    ),
    (
        "f.senders_to_cp_60m",
        ("TRANSFER",),
        "counterparty_account_id",
        60,
        True,
        "distinct",
        None,
    ),
    (
        "f.small_card_10m",
        ("CARD_TXN",),
        "card_id",
        10,
        False,
        "count",
        "amount<=100",
    ),
    # maxima
    ("f.card_max_120m", ("CARD_TXN",), "card_id", 120, True, "max", None),
    ("f.card_max_30m", ("CARD_TXN",), "card_id", 30, False, "max", None),
    ("f.cash_max_45m", ("MFS_CASHOUT",), "account_id", 45, False, "max", None),
    ("f.tr_max_60m", ("TRANSFER",), "account_id", 60, False, "max", None),
    # the latest earlier event
    ("f.last_memo", ("TRANSFER",), "account_id", None, False, "latest", None),
    (
        "f.last_out_memo",
        ("TRANSFER", "MFS_CASHOUT"),
        "account_id",
        None,
        False,
        "latest",
        None,
    ),
    (
        "f.last_reset_method",
        ("PASSWORD_RESET",),
        "customer_id",
        None,
        False,
        "latest",
        None,
    ),
    (
        "f.new_device",
        ("DEVICE_CHANGE",),
        "customer_id",
        None,
        False,
        "latest",
        None,
    ),
    # minutes since
    (
        "f.mins_since_device_change",
        ("DEVICE_CHANGE",),
        "customer_id",
        None,
        False,
        "minutes_since",
        None,
    ),
    (
        "f.mins_since_fail",
        ("LOGIN",),
        "customer_id",
        None,
        False,
        "minutes_since",
        "success=false",
    ),
    (
        "f.mins_since_login",
        ("LOGIN",),
        "customer_id",
        None,
        False,
        "minutes_since",
        "success=true",
    ),
    (
        "f.mins_since_out",
        features.OUTGOING,
        "account_id",
        None,
        False,
        "minutes_since",
        None,
    ),
    (
        "f.mins_since_reset",
        ("PASSWORD_RESET",),
        "customer_id",
        None,
        False,
        "minutes_since",
        None,
    ),
    (
        "f.mins_since_sim_swap",
        ("SIM_SWAP",),
        "customer_id",
        None,
        False,
        "minutes_since",
        None,
    ),
    # the templated families
    ("f.out_count_10m", features.OUTGOING, "account_id", 10, False, "count", None),
    ("f.out_count_15m", features.OUTGOING, "account_id", 15, False, "count", None),
    ("f.out_count_20m", features.OUTGOING, "account_id", 20, False, "count", None),
    ("f.out_count_25m", features.OUTGOING, "account_id", 25, False, "count", None),
    ("f.out_count_30m", features.OUTGOING, "account_id", 30, False, "count", None),
    ("f.out_sum_15m", features.OUTGOING, "account_id", 15, False, "sum", None),
    ("f.out_sum_30m", features.OUTGOING, "account_id", 30, False, "sum", None),
    ("f.out_sum_60m", features.OUTGOING, "account_id", 60, False, "sum", None),
    ("f.out_sum_90m", features.OUTGOING, "account_id", 90, False, "sum", None),
    (
        "f.failed_logins_20m",
        ("LOGIN",),
        "customer_id",
        20,
        False,
        "count",
        "success=false",
    ),
    (
        "f.failed_logins_30m",
        ("LOGIN",),
        "customer_id",
        30,
        False,
        "count",
        "success=false",
    ),
    (
        "f.failed_logins_45m",
        ("LOGIN",),
        "customer_id",
        45,
        False,
        "count",
        "success=false",
    ),
    (
        "f.failed_logins_60m",
        ("LOGIN",),
        "customer_id",
        60,
        False,
        "count",
        "success=false",
    ),
]


def _filter_name(feature: features.Feature) -> str | None:
    """The name of a row's filter, for comparison with the table."""
    if feature.filter is None:
        return None
    for name, make in (
        ("success=false", lambda: features._success_is(False)),
        ("success=true", lambda: features._success_is(True)),
        ("amount>=10000", lambda: features._amount_at_least(10000)),
        ("amount<=100", lambda: features._amount_at_most(100)),
        (
            "first_seen missing",
            features._counterparty_first_seen_missing,
        ),
    ):
        wanted = make()
        if feature.filter.__code__ is not wanted.__code__:
            continue
        # ``_success_is`` and friends close over their argument, so the code
        # object alone cannot tell them apart.
        if feature.filter.__closure__ == wanted.__closure__:
            return name
    return "<unknown>"


@pytest.mark.parametrize(
    "keyword,types,key,window,current,kind,filter_name",
    FEATURE_CONTRACT,
    ids=[row[0] for row in FEATURE_CONTRACT],
)
def test_the_feature_row_says_what_the_table_says(
    keyword, types, key, window, current, kind, filter_name
):
    feature = features.FEATURE_TABLE[keyword]
    assert feature.types == types
    assert feature.key == key
    assert feature.window == window
    assert feature.include_current is current
    assert feature.kind == kind
    assert _filter_name(feature) == filter_name


def test_the_contract_covers_every_feature_keyword():
    """Every feature keyword appears in the contract above, and vice versa."""
    assert {row[0] for row in FEATURE_CONTRACT} == set(features.FEATURE_TABLE)


def test_the_distinct_rows_count_different_values():
    """The "distinct" rows count different values, not events."""
    session = session_with(
        event("LOGIN", "2026-12-10T23:00:00+06:00", device_id="D-1", success=True),
        event("LOGIN", "2026-12-10T23:01:00+06:00", device_id="D-1", success=True),
        event("LOGIN", "2026-12-10T23:02:00+06:00", device_id="D-2", success=True),
    )
    now = event("LOGIN", "2026-12-10T23:10:00+06:00", device_id="D-3", success=True)
    # Three logins, but only two different devices.
    assert fact(session, now, "f.devices_60m") == 2


def test_a_distinct_row_skips_events_without_the_value():
    """An event with no value at the field is skipped, not counted as one."""
    session = session_with(
        event("LOGIN", "2026-12-10T23:00:00+06:00", device_id=None, success=True),
    )
    now = event("LOGIN", "2026-12-10T23:10:00+06:00", device_id="D-1", success=True)
    assert fact(session, now, "f.devices_60m") == 0
