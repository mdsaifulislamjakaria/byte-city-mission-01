"""Fact computation (Rule Language §1.5-§1.6).

A *fact* is a named value about the current event: a built-in fact
(``account.balance``, ``counterparty.is_new``, ...) or a feature
(``f.out_count_10m``, ...). The rule engine reads facts; this module works
them out.

The built-in facts are cheap -- they are read straight off the event and the
session. The features are windows over the night's history.

How a feature is computed (Rule Language §1.6)
----------------------------------------------
1. *History* is every valid, non-duplicate event already processed in this
   night, in seq order, whatever decision it got. Events that never reached
   the rule engine are not in it.
2. A feature sees everything that already happened tonight, including events
   from before a ``RULES_UPDATE``.
3. A past event counts only if it has the same value as the current event at
   the feature's *key* (account, customer, card, device or payee account). If
   the current event has no value there, the feature is missing. A past event
   with no value there never counts.
4. "In the W minutes before this event (both ends of the window included)"
   means its ts lies in ``[t - W, t]``, where ``t`` is this event's ts.
   Minutes "since" are whole minutes, rounded down.
5. A rule that mentions something the table does not define reads a missing
   fact.
6. Features are only computed for events that reach the rule engine.

The table below is the §2 keyword table turned into code: one row per feature
keyword, saying what is counted, the key it shares with the current event, the
window, whether the current event counts, and what the value is when nothing
counts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Final

from . import keywords
from .session import Session

#: Bangladesh Standard Time -- the clock the analysts' capacity is counted by
#: (Problem Statement §10.3). Bangladesh has no daylight saving, so a fixed
#: offset is exact.
DHAKA: Final[timezone] = timezone(timedelta(hours=6), name="Asia/Dhaka")

# ---------------------------------------------------------------------------
# Event groups used by the table
# ---------------------------------------------------------------------------

#: The four kinds of outgoing payment (Rule Language §1.7: "Outgoing payments
#: are always said with their four kinds").
OUTGOING: Final[tuple[str, ...]] = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")

#: The money-out event types (Problem Statement §10.1). The built-in facts
#: that say "Money-out events only" are missing on every other event.
MONEY_OUT: Final[frozenset[str]] = frozenset(OUTGOING)


# ---------------------------------------------------------------------------
# A feature row
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Feature:
    """One row of the feature table (Rule Language §2, "Features").

    ``key`` is the field the current event and the past events are matched on:
    ``account_id``, ``customer_id``, ``card_id``, ``device_id`` or
    ``counterparty_account_id``.
    """

    #: The event types that are counted.
    types: tuple[str, ...]
    #: The key shared with the current event.
    key: str
    #: The window in minutes, or ``None`` for the "latest earlier event" rows.
    window: int | None
    #: Whether the current event counts too (it must also qualify).
    include_current: bool
    #: How the counted events are reduced: ``count``, ``sum``, ``max``,
    #: ``distinct``, ``latest`` or ``minutes_since``.
    kind: str
    #: An extra filter on the counted events, if the row has one.
    filter: Callable[[dict[str, Any]], bool] | None = None
    #: The field a ``latest`` row reads off the winning event.
    field: str | None = None

    @property
    def counts_current(self) -> bool:
        return self.include_current


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------

#: How a key name maps onto the fields of an event. Each path is split on
#: dots, so ``customer.id`` means ``payload["customer"]["id"]``.
_KEY_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    "account_id": ("account_id",),
    "customer_id": ("customer", "id"),
    "card_id": ("card_id",),
    "device_id": ("device_id",),
    "counterparty_account_id": ("counterparty", "account_id"),
}


def _key_value(payload: dict[str, Any], key: str) -> Any:
    """The value of an event at a feature's key, or ``None``."""
    current: Any = payload
    for part in _KEY_FIELDS[key]:
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _same_kind(value: Any, other: Any) -> bool:
    """Two values are the same key value only if they have the same JSON type."""
    if isinstance(value, bool) != isinstance(other, bool):
        return False
    if isinstance(value, str) != isinstance(other, str):
        return False
    return value == other


# ---------------------------------------------------------------------------
# Filters used by the rows
# ---------------------------------------------------------------------------


def _amount_at_least(threshold: int) -> Callable[[dict[str, Any]], bool]:
    def check(payload: dict[str, Any]) -> bool:
        amount = payload.get("amount")
        return isinstance(amount, int) and not isinstance(amount, bool) and amount >= threshold

    return check


def _amount_at_most(threshold: int) -> Callable[[dict[str, Any]], bool]:
    def check(payload: dict[str, Any]) -> bool:
        amount = payload.get("amount")
        return isinstance(amount, int) and not isinstance(amount, bool) and amount <= threshold

    return check


def _success_is(expected: bool) -> Callable[[dict[str, Any]], bool]:
    def check(payload: dict[str, Any]) -> bool:
        return payload.get("success") is expected

    return check


def _counterparty_first_seen_missing() -> Callable[[dict[str, Any]], bool]:
    def check(payload: dict[str, Any]) -> bool:
        counterparty = payload.get("counterparty")
        if not isinstance(counterparty, dict):
            return False
        return counterparty.get("first_seen") is None

    return check


# ---------------------------------------------------------------------------
# The feature table (Rule Language §2, "Features")
#
# One row per keyword. The templated families are expanded over their windows.
# ---------------------------------------------------------------------------

FEATURE_TABLE: Final[dict[str, Feature]] = {
    # --- counts ---------------------------------------------------------
    "f.agents_90m": Feature(
        types=("MFS_CASHOUT",),
        key="account_id",
        window=90,
        include_current=True,
        kind="distinct",
        field="agent_id",
    ),
    "f.bills_20m": Feature(
        types=("BILL_PAY",),
        key="account_id",
        window=20,
        include_current=False,
        kind="count",
    ),
    "f.card_30m": Feature(
        types=("CARD_TXN",),
        key="card_id",
        window=30,
        include_current=False,
        kind="count",
    ),
    "f.card_cnt_5m": Feature(
        types=("CARD_TXN",),
        key="card_id",
        window=5,
        include_current=False,
        kind="count",
    ),
    "f.card_count_10m": Feature(
        types=("CARD_TXN",),
        key="card_id",
        window=10,
        include_current=False,
        kind="count",
    ),
    "f.card_txn_15m": Feature(
        types=("CARD_TXN",),
        key="card_id",
        window=15,
        include_current=False,
        kind="count",
    ),
    "f.cash_count_60m": Feature(
        types=("MFS_CASHOUT",),
        key="customer_id",
        window=60,
        include_current=False,
        kind="count",
    ),
    "f.cashouts_10m": Feature(
        types=("MFS_CASHOUT",),
        key="account_id",
        window=10,
        include_current=False,
        kind="count",
    ),
    "f.cp_senders_30m": Feature(
        types=("TRANSFER",),
        key="counterparty_account_id",
        window=30,
        include_current=True,
        kind="distinct",
        field="account_id",
    ),
    "f.cust_amt_60m": Feature(
        types=("TRANSFER", "LOGIN"),
        key="customer_id",
        window=60,
        include_current=False,
        kind="sum",
    ),
    "f.dev_big_60m": Feature(
        types=("TRANSFER", "MFS_CASHOUT"),
        key="device_id",
        window=60,
        include_current=False,
        kind="count",
        filter=_amount_at_least(10000),
    ),
    "f.dev_fail_30m": Feature(
        types=("LOGIN",),
        key="device_id",
        window=30,
        include_current=False,
        kind="count",
        filter=_success_is(False),
    ),
    "f.dev_people_60m": Feature(
        types=("LOGIN", "TRANSFER"),
        key="device_id",
        window=60,
        include_current=False,
        kind="distinct",
        field="customer.id",
    ),
    "f.devices_60m": Feature(
        types=("LOGIN",),
        key="customer_id",
        window=60,
        include_current=False,
        kind="distinct",
        field="device_id",
    ),
    "f.failed_25m": Feature(
        types=("LOGIN",),
        key="customer_id",
        window=25,
        include_current=False,
        kind="count",
        filter=_success_is(False),
    ),
    "f.out_cnt_60m": Feature(
        types=OUTGOING,
        key="account_id",
        window=60,
        include_current=False,
        kind="count",
    ),
    "f.out_new_sum_90m": Feature(
        types=("TRANSFER",),
        key="account_id",
        window=90,
        include_current=False,
        kind="sum",
        filter=_counterparty_first_seen_missing(),
    ),
    "f.out_sum_30m_inc": Feature(
        types=OUTGOING,
        key="account_id",
        window=30,
        include_current=True,
        kind="sum",
    ),
    "f.payers_60m": Feature(
        types=("TRANSFER",),
        key="counterparty_account_id",
        window=60,
        include_current=False,
        kind="distinct",
        field="account_id",
    ),
    "f.senders_15m": Feature(
        types=("TRANSFER",),
        key="counterparty_account_id",
        window=15,
        include_current=True,
        kind="distinct",
        field="account_id",
    ),
    "f.senders_to_cp_60m": Feature(
        types=("TRANSFER",),
        key="counterparty_account_id",
        window=60,
        include_current=True,
        kind="distinct",
        field="account_id",
    ),
    "f.small_card_10m": Feature(
        types=("CARD_TXN",),
        key="card_id",
        window=10,
        include_current=False,
        kind="count",
        filter=_amount_at_most(100),
    ),
    # --- maxima ---------------------------------------------------------
    "f.card_max_120m": Feature(
        types=("CARD_TXN",),
        key="card_id",
        window=120,
        include_current=True,
        kind="max",
    ),
    "f.card_max_30m": Feature(
        types=("CARD_TXN",),
        key="card_id",
        window=30,
        include_current=False,
        kind="max",
    ),
    "f.cash_max_45m": Feature(
        types=("MFS_CASHOUT",),
        key="account_id",
        window=45,
        include_current=False,
        kind="max",
    ),
    "f.tr_max_60m": Feature(
        types=("TRANSFER",),
        key="account_id",
        window=60,
        include_current=False,
        kind="max",
    ),
    # --- "the latest earlier event" rows --------------------------------
    "f.last_memo": Feature(
        types=("TRANSFER",),
        key="account_id",
        window=None,
        include_current=False,
        kind="latest",
        field="memo",
    ),
    "f.last_out_memo": Feature(
        types=("TRANSFER", "MFS_CASHOUT"),
        key="account_id",
        window=None,
        include_current=False,
        kind="latest",
        field="memo",
    ),
    "f.last_reset_method": Feature(
        types=("PASSWORD_RESET",),
        key="customer_id",
        window=None,
        include_current=False,
        kind="latest",
        field="method",
    ),
    "f.new_device": Feature(
        types=("DEVICE_CHANGE",),
        key="customer_id",
        window=None,
        include_current=False,
        kind="latest",
        field="new_device_id",
    ),
    # --- minutes since ---------------------------------------------------
    "f.mins_since_device_change": Feature(
        types=("DEVICE_CHANGE",),
        key="customer_id",
        window=None,
        include_current=False,
        kind="minutes_since",
    ),
    "f.mins_since_fail": Feature(
        types=("LOGIN",),
        key="customer_id",
        window=None,
        include_current=False,
        kind="minutes_since",
        filter=_success_is(False),
    ),
    "f.mins_since_login": Feature(
        types=("LOGIN",),
        key="customer_id",
        window=None,
        include_current=False,
        kind="minutes_since",
        filter=_success_is(True),
    ),
    "f.mins_since_out": Feature(
        types=OUTGOING,
        key="account_id",
        window=None,
        include_current=False,
        kind="minutes_since",
    ),
    "f.mins_since_reset": Feature(
        types=("PASSWORD_RESET",),
        key="customer_id",
        window=None,
        include_current=False,
        kind="minutes_since",
    ),
    "f.mins_since_sim_swap": Feature(
        types=("SIM_SWAP",),
        key="customer_id",
        window=None,
        include_current=False,
        kind="minutes_since",
    ),
}


def _add_window_features() -> None:
    """Expand the templated feature families over their allowed windows."""
    for n in keywords.OUT_COUNT_WINDOWS:
        FEATURE_TABLE[f"f.out_count_{n}m"] = Feature(
            types=OUTGOING,
            key="account_id",
            window=n,
            include_current=False,
            kind="count",
        )
    for n in keywords.OUT_SUM_WINDOWS:
        FEATURE_TABLE[f"f.out_sum_{n}m"] = Feature(
            types=OUTGOING,
            key="account_id",
            window=n,
            include_current=False,
            kind="sum",
        )
    for n in keywords.FAILED_LOGIN_WINDOWS:
        FEATURE_TABLE[f"f.failed_logins_{n}m"] = Feature(
            types=("LOGIN",),
            key="customer_id",
            window=n,
            include_current=False,
            kind="count",
            filter=_success_is(False),
        )


_add_window_features()


# ---------------------------------------------------------------------------
# Built-in facts
# ---------------------------------------------------------------------------


#: The names of the built-in facts (the keyword table holds ``Keyword`` objects).
_BUILTIN_NAMES: Final[frozenset[str]] = frozenset(
    kw.keyword for kw in keywords.BUILTIN_FACTS
)


def _parse_ts(value: Any) -> datetime | None:
    """Parse an event timestamp into an aware datetime."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def dhaka_hour(value: Any) -> int | None:
    """The hour of a timestamp on the Dhaka clock (Problem Statement §10.3).

    The analysts' capacity is counted "by the Dhaka clock, in which the held
    events happened", so the hour is taken in Asia/Dhaka rather than in
    whatever offset the event happens to carry.
    """
    ts = _parse_ts(value)
    if ts is None:
        return None
    return ts.astimezone(DHAKA).hour


def dhaka_hour_bucket(value: Any) -> tuple[str, int] | None:
    """The Dhaka clock hour a timestamp falls in, as a (date, hour) pair.

    The analysts' capacity is counted "in each hour" (Problem Statement
    §10.3). A night runs from late evening to early morning, so it can
    cross midnight: the 23:00 hour of one date and the 23:00 hour of the
    next are two different hours and each gets its own capacity. The hour
    of the day alone would merge them.
    """
    ts = _parse_ts(value)
    if ts is None:
        return None
    dhaka = ts.astimezone(DHAKA)
    return dhaka.date().isoformat(), dhaka.hour


def _event_fact(payload: dict[str, Any], name: str) -> Any:
    """Read an ``event.*`` field out of the event, by dotted path."""
    current: Any = payload
    for part in name.split(".")[1:]:
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _parse_date(value: Any) -> datetime | None:
    """Parse a ``YYYY-MM-DD`` date into an aware datetime at midnight.

    ``counterparty.first_seen`` is a date, not a timestamp (Problem
    Statement §7.6).
    """
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _builtin(session: Session, payload: dict[str, Any], name: str) -> Any:
    """Compute one built-in fact, or ``None`` when it is not available.

    Every built-in fact carries a qualifier saying which events it applies
    to ("Money-out events only", "TRANSFER only"). On any other event the
    fact is **missing** (Rule Language §1.4), not a default value.
    """
    event_type = payload.get("type")
    is_money_out = event_type in MONEY_OUT
    is_transfer = event_type == "TRANSFER"

    if name == "account.balance":
        if not is_money_out:
            return None
        account_id = payload.get("account_id")
        if not isinstance(account_id, str):
            return None
        return session.balances.get(account_id)

    if name == "txn.hour":
        if not is_money_out:
            return None
        ts = _parse_ts(payload.get("ts"))
        if ts is None:
            return None
        # The hour a clock in Dhaka showed when the event happened.
        return ts.astimezone(DHAKA).hour

    if name == "txn.geo_is_home":
        if not is_money_out:
            return None
        home = (payload.get("customer") or {}).get("home_geo")
        geo = payload.get("geo")
        if not isinstance(home, str) or not isinstance(geo, str):
            return None
        return home == geo

    if name == "txn.amount_pct_of_monthly_avg":
        if not is_money_out:
            return None
        amount = payload.get("amount")
        average = (payload.get("customer") or {}).get("avg_monthly_out")
        if not isinstance(amount, int) or isinstance(amount, bool):
            return None
        if not isinstance(average, int) or isinstance(average, bool):
            return None
        # ⌊amount x 100 / max(1, avg_monthly_out)⌋
        return amount * 100 // max(1, average)

    if name == "counterparty.is_new":
        if not is_transfer:
            return None
        counterparty = payload.get("counterparty")
        if not isinstance(counterparty, dict):
            return None
        # "first_seen is null" -- nothing more.
        return counterparty.get("first_seen") is None

    if name == "counterparty.first_seen_days":
        if not is_transfer:
            return None
        counterparty = payload.get("counterparty")
        if not isinstance(counterparty, dict):
            return None
        seen = _parse_date(counterparty.get("first_seen"))
        ts = _parse_ts(payload.get("ts"))
        if seen is None or ts is None:
            return None
        # How many days ago, counted on a calendar in Dhaka.
        today = ts.astimezone(DHAKA).date()
        return (today - seen.date()).days

    if name == "counterparty.confirmed_fraud":
        if not is_transfer:
            return None
        counterparty = payload.get("counterparty")
        if not isinstance(counterparty, dict):
            return None
        account_id = counterparty.get("account_id")
        if not isinstance(account_id, str):
            return None
        return account_id in session.confirmed_fraud_payees

    if name == "counterparty.mins_since_beneficiary_add":
        if not is_transfer:
            return None
        # "Full minutes that had passed, when this event happened, since this
        # customer last added this payee as a beneficiary (beneficiary.account_id
        # equal to counterparty.account_id). Missing if never. TRANSFER only."
        counterparty = payload.get("counterparty")
        if not isinstance(counterparty, dict):
            return None
        payee = counterparty.get("account_id")
        if not isinstance(payee, str):
            return None
        customer = payload.get("customer")
        customer_id = customer.get("id") if isinstance(customer, dict) else None
        ts = _parse_ts(payload.get("ts"))
        if ts is None:
            return None

        latest: datetime | None = None
        for past in session.history:
            if past.get("type") != "BENEFICIARY_ADD":
                continue
            past_customer = past.get("customer")
            past_customer_id = (
                past_customer.get("id") if isinstance(past_customer, dict) else None
            )
            if past_customer_id != customer_id:
                continue
            beneficiary = past.get("beneficiary")
            if not isinstance(beneficiary, dict):
                continue
            if beneficiary.get("account_id") != payee:
                continue
            added = _parse_ts(past.get("ts"))
            if added is None:
                continue
            if latest is None or added >= latest:
                latest = added
        if latest is None:
            return None
        return int((ts - latest).total_seconds() // 60)

    return None


# ---------------------------------------------------------------------------
# The feature engine
# ---------------------------------------------------------------------------


def _in_window(
    event_ts: datetime, now: datetime, window: int
) -> bool:
    """Is the event's ts inside ``[t - W, t]``? (Rule Language §1.6 item 4.)"""
    delta = (now - event_ts).total_seconds() / 60.0
    return 0 <= delta <= window


#: Returned when the current event has no value at the feature's key. The
#: feature is then **missing** (Rule Language §1.6 item 3), which is not the
#: same as a feature that counted nothing (the table says "0 if none").
_NO_KEY: Final[object] = object()


def _counted_events(
    session: Session,
    payload: dict[str, Any],
    feature: Feature,
    now: datetime,
) -> list[dict[str, Any]] | object:
    """The past events a feature counts, oldest first.

    The current event is included only where the table says it counts, and
    then only if it qualifies on its own terms.

    Returns :data:`_NO_KEY` when the current event has no value at the key,
    because then the feature is missing rather than empty.
    """
    key_value = _key_value(payload, feature.key)
    if key_value is None:
        return _NO_KEY

    events: list[dict[str, Any]] = []
    for past in session.history:
        if past is payload:
            # The current event is in the history by now, but it is only ever
            # counted when the table says so ("the current event also counts
            # if it qualifies"), which ``include_current`` handles below.
            continue
        if past.get("type") not in feature.types:
            continue
        if feature.filter is not None and not feature.filter(past):
            continue
        past_key = _key_value(past, feature.key)
        if past_key is None or not _same_kind(key_value, past_key):
            continue
        past_ts = _parse_ts(past.get("ts"))
        if past_ts is None:
            continue
        if feature.window is not None and not _in_window(past_ts, now, feature.window):
            continue
        events.append(past)

    if feature.include_current:
        if payload.get("type") in feature.types:
            if feature.filter is None or feature.filter(payload):
                events.append(payload)

    return events


def _latest(
    session: Session, payload: dict[str, Any], feature: Feature
) -> dict[str, Any] | None:
    """The latest earlier event the row counts, or ``None``.

    "Earlier" means an event that happened at or before this one. An event
    that happens later is not earlier, whatever order it arrived in.
    """
    key_value = _key_value(payload, feature.key)
    if key_value is None:
        return None

    now = _parse_ts(payload.get("ts"))
    best: dict[str, Any] | None = None
    best_ts: datetime | None = None
    for past in session.history:
        if past is payload:
            # These rows count the *latest earlier* event; the current event
            # is never earlier than itself.
            continue
        if past.get("type") not in feature.types:
            continue
        if feature.filter is not None and not feature.filter(past):
            continue
        past_key = _key_value(past, feature.key)
        if past_key is None or not _same_kind(key_value, past_key):
            continue
        past_ts = _parse_ts(past.get("ts"))
        if past_ts is None:
            continue
        if now is not None and past_ts > now:
            # Not earlier than this event.
            continue
        if best_ts is None or past_ts >= best_ts:
            best = past
            best_ts = past_ts
    return best


def _feature_value(
    session: Session, payload: dict[str, Any], feature: Feature
) -> Any:
    """The value of one feature, or ``None`` when it is missing."""
    now = _parse_ts(payload.get("ts"))
    if now is None:
        return None

    if feature.kind in ("latest", "minutes_since"):
        if feature.kind == "latest":
            latest = _latest(session, payload, feature)
            if latest is None:
                return None
            value = latest.get(feature.field or "")
            return value
        latest = _latest(session, payload, feature)
        if latest is None:
            return None
        latest_ts = _parse_ts(latest.get("ts"))
        if latest_ts is None:
            return None
        return int((now - latest_ts).total_seconds() // 60)

    events = _counted_events(session, payload, feature, now)
    if events is _NO_KEY:
        # The current event has no value at the key, so the feature is
        # missing (Rule Language §1.6 item 3).
        return None

    if feature.kind == "count":
        return len(events)

    if feature.kind == "sum":
        total = 0
        for event in events:
            amount = event.get("amount")
            if isinstance(amount, int) and not isinstance(amount, bool):
                total += amount
        return total

    if feature.kind == "max":
        amounts = [
            event["amount"]
            for event in events
            if isinstance(event.get("amount"), int)
            and not isinstance(event.get("amount"), bool)
        ]
        if not amounts:
            return None
        return max(amounts)

    if feature.kind == "distinct":
        values = []
        for event in events:
            value = _event_fact(event, f"event.{feature.field}")
            if value is None:
                continue
            if not any(_same_kind(value, seen) for seen in values):
                values.append(value)
        return len(values)

    return None


def compute_fact(session: Session, payload: dict[str, Any], name: str) -> Any:
    """The value of one fact for the current event, or ``None``.

    ``None`` means "not available" -- it is written as ``null`` in the
    response and makes the leaf that wants it false.
    """
    if not name:
        return None
    if name.startswith("event."):
        return _event_fact(payload, name)
    if name.startswith("f."):
        feature = FEATURE_TABLE.get(name)
        if feature is None:
            return None
        return _feature_value(session, payload, feature)
    if name in _BUILTIN_NAMES:
        return _builtin(session, payload, name)
    return None
