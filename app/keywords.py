"""The keyword table of Rule Language §2.

Every fact and feature a rule may read, as data. The table answers one question:
**which keyword does this English phrase mean?**

Three kinds of keyword (Rule Language §1.5):

1. ``event.<path>`` -- a field of the current event, read by its dotted path.
2. Built-in facts -- ``account.balance``, ``txn.hour``, ``counterparty.is_new`` and the
   rest, computed by the service for the current event.
3. ``f.<name>`` -- features: counts, sums, maxima and "minutes since", computed from the
   night's history.

Why this is a separate module
-----------------------------
The table is large and full of near-duplicates that differ by one qualifier
(``f.payers_60m`` vs ``f.senders_to_cp_60m`` differ only in whether the current event
counts; ``f.card_30m`` vs ``f.card_max_30m`` differ only in "largest"). Keeping the
vocabulary and the parser apart lets each be tested on its own, and lets the resolver
stay honest: when two keywords stay plausible, the fact is **missing** rather than
guessed (Rule Language §1.6 item 5).

A fact that is missing is not an error. It simply makes the leaf false.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Final

# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------

#: The three JSON types a fact can hold (Rule Language §1.4).
TYPE_INT: Final[str] = "int"
TYPE_STR: Final[str] = "str"
TYPE_BOOL: Final[str] = "bool"


@dataclass(frozen=True)
class Keyword:
    """One row of the keyword table.

    ``patterns`` are regexes that match the *English phrase* the desk uses for this
    keyword. They are tried most-specific first; every one must be satisfied for the
    keyword to match.
    """

    keyword: str
    type: str
    patterns: tuple[str, ...]
    #: Set for the templated features (``f.out_count_{N}m`` and friends): the windows
    #: this keyword family allows. A window outside the set is a missing fact.
    windows: tuple[int, ...] = ()
    #: Extra guards a pattern cannot express: the qualifier words that must be present
    #: ("largest", "at most 100", "including this one", ...).
    requires: tuple[str, ...] = ()
    #: Words that must NOT be present, for the near-duplicate traps.
    excludes: tuple[str, ...] = ()

    @property
    def is_feature(self) -> bool:
        return self.keyword.startswith("f.")

    @property
    def is_event_field(self) -> bool:
        return self.keyword.startswith("event.")

    @property
    def is_builtin(self) -> bool:
        return not self.is_feature and not self.is_event_field


# ---------------------------------------------------------------------------
# Built-in facts (Rule Language §1.5, item 2)
# ---------------------------------------------------------------------------

BUILTIN_FACTS: Final[tuple[Keyword, ...]] = (
    Keyword(
        "account.balance",
        TYPE_INT,
        (
            r"the available balance of the account",
            r"the available balance",
            r"what the customer could still spend",
            r"the balance of the account",
            r"the account's available balance",
        ),
    ),
    Keyword(
        "txn.hour",
        TYPE_INT,
        (
            r"the hour of the day",
            r"the hour a clock in dhaka showed",
            r"the hour of the transaction",
            r"the hour it happened",
            r"the dhaka hour",
        ),
    ),
    Keyword(
        "txn.geo_is_home",
        TYPE_BOOL,
        (
            r"the geo is the customer's home geo",
            r"the geo is exactly the customer's home geo",
            r"the event was made in the customer's home geo",
            r"it happened in the customer's home area",
            r"the geo is home",
            r"the location is the customer's home geo",
        ),
    ),
    Keyword(
        "txn.amount_pct_of_monthly_avg",
        TYPE_INT,
        (
            r"the amount as a percentage of the customer's average monthly outgoing",
            r"the amount as a percentage of the monthly average",
            r"the percentage of the customer's average monthly outgoing amount",
            r"the amount in percent of the average monthly outgoing amount",
            r"the percentage of the average monthly outgoing",
        ),
    ),
    Keyword(
        "counterparty.is_new",
        TYPE_BOOL,
        (
            r"it's a transfer to a payee (?:this )?customer has never paid before",
            r"it's a transfer to a payee they have never paid before",
            r"it is a transfer to a payee this customer has never paid before",
            r"it's a transfer to a payee (?:that )?the customer has never paid before",
            r"the payee is new to this customer",
            r"the payee is one the customer has never paid",
            r"the payee has never been paid by this customer",
            r"the payee is a new payee for this customer",
            r"the customer has never paid this payee",
            r"the payee is a payee they have never paid before",
            r"this customer has never paid this payee",
            r"the payee is new to the customer",
            r"it is a transfer to a payee the customer has never paid before",
            r"it's a transfer to a payee that the customer has never paid before",
            # The short forms.
            r"the payee is new",
            r"the payee is not new",
            r"the counterparty is new",
            r"the counterparty is not new",
            r"the payee is an unknown payee",
        ),
    ),
    Keyword(
        "counterparty.first_seen_days",
        TYPE_INT,
        (
            r"how many days ago the customer first paid this payee",
            r"the number of days since the customer first paid this payee",
            r"the days since the customer first paid this payee",
            r"how many days ago the payee was first paid",
            r"the number of days ago the customer first paid the payee",
        ),
    ),
    Keyword(
        "counterparty.confirmed_fraud",
        TYPE_BOOL,
        (
            r"the payee is a confirmed fraudster",
            r"the payee has been confirmed as a fraudster",
            r"the analysts have confirmed this payee as a fraudster",
            r"the bank has confirmed this payee as a fraudster",
            r"the payee is a known fraudster",
            r"the payee is confirmed fraud",
        ),
    ),
    Keyword(
        "counterparty.mins_since_beneficiary_add",
        TYPE_INT,
        (
            r"how many minutes since the customer last added this payee as a beneficiary",
            r"the minutes since the customer last added this payee as a beneficiary",
            r"the number of minutes since the payee was last added as a beneficiary",
            r"minutes since the customer last added this payee",
            r"the minutes since this payee was added as a beneficiary",
        ),
    ),
)


# ---------------------------------------------------------------------------
# Event fields (Rule Language §2, "Event fields")
# ---------------------------------------------------------------------------

EVENT_FIELDS: Final[tuple[Keyword, ...]] = (
    Keyword(
        "event.type",
        TYPE_STR,
        (
            r"the type of the event",
            r"the event type",
            r"the kind of event",
            r"this event's type",
        ),
    ),
    Keyword(
        "event.amount",
        TYPE_INT,
        (
            r"the amount",
            r"the transfer amount",
            r"the amount of the transfer",
            r"the amount of the payment",
            r"the transaction amount",
        ),
    ),
    Keyword(
        "event.account_id",
        TYPE_STR,
        (
            r"the customer's own account",
            r"the customer's account at the bank",
            r"the account the money came from",
            r"the sending account",
            r"the account of the customer",
            r"the source account",
            r"the account id of the customer",
            # The short forms.
            r"the account id",
            r"the sending account id",
            r"the account identifier",
        ),
    ),
    Keyword(
        "event.customer.id",
        TYPE_STR,
        (r"the customer id", r"the customer's id", r"the id of the customer"),
    ),
    Keyword(
        "event.customer.segment",
        TYPE_STR,
        (
            r"the customer's segment",
            r"the segment of the customer",
            r"the customer's customer segment",
        ),
    ),
    Keyword(
        "event.customer.age_band",
        TYPE_STR,
        (
            r"the customer's age band",
            r"the age band of the customer",
            r"the customer's age group",
        ),
    ),
    Keyword(
        "event.customer.account_age_days",
        TYPE_INT,
        (
            r"the number of days since the account was opened",
            r"the account's age in days",
            r"how many days ago the account was opened",
            r"the age of the account in days",
        ),
    ),
    Keyword(
        "event.customer.last_active_days",
        TYPE_INT,
        (
            r"the number of days since the customer was last active",
            r"how many days ago the customer was last active",
            r"the days since the customer was last active",
        ),
    ),
    Keyword(
        "event.customer.avg_monthly_out",
        TYPE_INT,
        (
            r"the customer's average monthly outgoing amount",
            r"the average monthly outgoing amount of the customer",
            r"the customer's average monthly spend",
            r"the customer's monthly average outgoing amount",
        ),
    ),
    Keyword(
        "event.customer.home_geo",
        TYPE_STR,
        (
            r"the customer's home geo",
            r"the customer's usual city",
            r"the customer's home city",
            r"the customer's home location",
            r"the home geo of the customer",
        ),
    ),
    Keyword(
        "event.geo",
        TYPE_STR,
        (
            r"the geo of the event",
            r"the place the event was made",
            r"where the event was made",
            r"the geo where it happened",
            r"the location of the event",
        ),
    ),
    Keyword(
        "event.device_id",
        TYPE_STR,
        (
            r"the device used",
            r"the device id",
            r"the device of the event",
        ),
    ),
    Keyword(
        "event.rail",
        TYPE_STR,
        (
            r"the transfer rail",
            r"the rail of the transfer",
            r"the rail",
        ),
    ),
    Keyword(
        "event.memo",
        TYPE_STR,
        (
            r"the memo",
            r"the memo the customer wrote",
            r"the transfer memo",
            r"the note the customer wrote",
        ),
    ),
    Keyword(
        "event.counterparty.account_id",
        TYPE_STR,
        (
            r"the payee's account",
            r"the payee account",
            r"the account of the payee",
            r"the counterparty's account",
            r"the recipient's account",
        ),
    ),
    Keyword(
        "event.counterparty.bank",
        TYPE_STR,
        (
            r"the payee's bank",
            r"the bank of the payee",
            r"the payee bank",
            r"the counterparty's bank",
        ),
    ),
    Keyword(
        "event.counterparty.name",
        TYPE_STR,
        (
            r"the payee's name",
            r"the name of the payee",
            r"the payee name",
            r"the counterparty's name",
        ),
    ),
    Keyword(
        "event.counterparty.first_seen",
        TYPE_STR,
        (
            r"the date the customer first paid this payee",
            r"the first time the customer paid this payee",
            r"the payee's first seen date",
            r"when the customer first paid this payee",
        ),
    ),
    Keyword(
        "event.agent_id",
        TYPE_STR,
        (
            r"the mfs agent",
            r"the agent who paid the cash out",
            r"the agent id",
            r"the cash out agent",
        ),
    ),
    Keyword(
        "event.card_id",
        TYPE_STR,
        (r"the card used", r"the card id", r"the card of the customer"),
    ),
    Keyword(
        "event.merchant.id",
        TYPE_STR,
        (
            # The bare phrase must not swallow "the merchant's category" or
            # "the merchant country" -- those are other fields.
            r"the merchant(?!['’]s?\s+(?:category|country|id))(?!['’]s?\b)",
            r"the merchant id",
            r"the merchant's id",
        ),
    ),
    Keyword(
        "event.merchant.category",
        TYPE_STR,
        (
            r"the merchant's category",
            r"the merchant category",
            r"what the merchant sells",
            r"the category of the merchant",
        ),
    ),
    Keyword(
        "event.merchant.country",
        TYPE_STR,
        (
            r"the merchant's country",
            r"the merchant country",
            r"the country of the merchant",
        ),
    ),
    Keyword(
        "event.entry_mode",
        TYPE_STR,
        (
            r"how the card was used",
            r"the entry mode",
            r"whether it was online or at a point of sale",
        ),
    ),
    Keyword(
        "event.biller_category",
        TYPE_STR,
        (
            r"the biller category",
            r"the kind of bill",
            r"what kind of bill",
            r"the category of the bill",
        ),
    ),
    Keyword(
        "event.source",
        TYPE_STR,
        (r"who paid the salary", r"the source of the salary", r"the payer of the salary"),
    ),
    Keyword(
        "event.source_country",
        TYPE_STR,
        (
            r"where the remittance came from",
            r"the country the remittance came from",
            r"the source country of the remittance",
            r"the remittance's source country",
        ),
    ),
    Keyword(
        "event.success",
        TYPE_BOOL,
        (
            r"the login worked",
            r"whether the login worked",
            r"whether it worked",
            r"the login succeeded",
            r"the success of the login",
        ),
    ),
    Keyword(
        "event.old_device_id",
        TYPE_STR,
        (r"the device before the change", r"the old device", r"the previous device"),
    ),
    Keyword(
        "event.new_device_id",
        TYPE_STR,
        (r"the device after the change", r"the new device"),
    ),
    Keyword(
        "event.method",
        TYPE_STR,
        (
            r"how the password was reset",
            r"the reset method",
            r"the password reset method",
            r"the method of the reset",
        ),
    ),
    Keyword(
        "event.beneficiary.account_id",
        TYPE_STR,
        (
            r"the account saved as a payee",
            r"the saved payee's account",
            r"the beneficiary's account",
            r"the account of the saved payee",
        ),
    ),
    Keyword(
        "event.beneficiary.bank",
        TYPE_STR,
        (r"the saved payee's bank", r"the beneficiary's bank"),
    ),
    Keyword(
        "event.beneficiary.name",
        TYPE_STR,
        (r"the saved payee's name", r"the beneficiary's name"),
    ),
    Keyword(
        "event.ref_seq",
        TYPE_INT,
        (
            r"the seq of the earlier event",
            r"the seq of the event the verdict is about",
            r"the referenced seq",
        ),
    ),
    Keyword(
        "event.verdict",
        TYPE_STR,
        (
            r"the analysts' verdict",
            r"the analyst verdict",
            r"whether the analysts said fraud or legit",
        ),
    ),
)


# ---------------------------------------------------------------------------
# Features (Rule Language §2, "Features")
# ---------------------------------------------------------------------------

#: Allowed windows of the templated feature families. A window outside the set is a
#: missing fact (Rule Language §1.6 item 5).
OUT_COUNT_WINDOWS: Final[tuple[int, ...]] = (10, 15, 20, 25, 30)
OUT_SUM_WINDOWS: Final[tuple[int, ...]] = (15, 30, 60, 90)
FAILED_LOGIN_WINDOWS: Final[tuple[int, ...]] = (20, 30, 45, 60)

#: The four outgoing payment kinds. The desk always says all four (Rule Language §1.7).
OUTGOING_KINDS: Final[str] = (
    r"(?:transfers?|mfs cash-?outs?|card payments?|bill payments?)"
)


def _window_features() -> tuple[Keyword, ...]:
    """The templated feature families, expanded over their allowed windows.

    ``f.out_count_{N}m`` with N = 10 is the keyword ``f.out_count_10m``; the same holds
    for ``f.out_sum_{N}m`` and ``f.failed_logins_{N}m``.

    The patterns are written against the text that is left after the operator phrase
    has been taken out, so they never mention the comparison itself.
    """
    out: list[Keyword] = []

    for n in OUT_COUNT_WINDOWS:
        out.append(
            Keyword(
                f"f.out_count_{n}m",
                TYPE_INT,
                (
                    rf"outgoing payments? .* in the {n} minutes before this (?:one|event)",
                    rf"outgoing payments? .* in the last {n} minutes",
                    rf"outgoing payments? .* in the past {n} minutes",
                ),
                windows=(n,),
                excludes=("including this one", "including the current one", "counting this one"),
            )
        )

    for n in OUT_SUM_WINDOWS:
        out.append(
            Keyword(
                f"f.out_sum_{n}m",
                TYPE_INT,
                (
                    rf"(?:sum|total).* outgoing payments? .* in the {n} minutes before this (?:one|event)",
                    rf"outgoing amounts? .* in the {n} minutes before this (?:one|event)",
                    rf"(?:sum|total).* outgoing payments? .* in the last {n} minutes",
                ),
                windows=(n,),
                excludes=("including this one", "including the current one", "counting this one"),
            )
        )

    for n in FAILED_LOGIN_WINDOWS:
        out.append(
            Keyword(
                f"f.failed_logins_{n}m",
                TYPE_INT,
                (
                    rf"(?:failed logins?|failed to log in|logins? that failed) .* in the {n} minutes before this (?:one|event)",
                    rf"(?:failed logins?|failed to log in|logins? that failed) .* in the last {n} minutes",
                ),
                windows=(n,),
            )
        )

    return tuple(out)


FEATURES: Final[tuple[Keyword, ...]] = _window_features() + (
    # --- counts ---------------------------------------------------------
    Keyword(
        "f.agents_90m",
        TYPE_INT,
        (
            r"(?:different|distinct) (?:mfs )?(?:cash-?out )?agents? .* in the 90 minutes before this (?:one|event)",
        ),
    ),
    Keyword(
        "f.bills_20m",
        TYPE_INT,
        (
            r"bill payments? .* in the 20 minutes before this (?:one|event)",
        ),
    ),
    Keyword(
        "f.card_30m",
        TYPE_INT,
        (
            r"card payments? .* in the 30 minutes before this (?:one|event)",
        ),
        excludes=("largest", "maximum", "highest", "biggest"),
    ),
    Keyword(
        "f.card_cnt_5m",
        TYPE_INT,
        (
            r"card payments? .* in the 5 minutes before this (?:one|event)",
        ),
    ),
    Keyword(
        "f.card_count_10m",
        TYPE_INT,
        (
            r"card payments? .* in the 10 minutes before this (?:one|event)",
        ),
        excludes=("at most 100", "100 or less", "no more than 100"),
    ),
    Keyword(
        "f.card_txn_15m",
        TYPE_INT,
        (
            r"card payments? .* in the 15 minutes before this (?:one|event)",
            r"card transactions? .* in the 15 minutes before this (?:one|event)",
        ),
    ),
    Keyword(
        "f.cash_count_60m",
        TYPE_INT,
        (
            r"(?:mfs )?cash-?outs? .* in the 60 minutes before this (?:one|event)",
        ),
    ),
    Keyword(
        "f.cashouts_10m",
        TYPE_INT,
        (
            r"(?:mfs )?cash-?outs? .* in the 10 minutes before this (?:one|event)",
        ),
    ),
    Keyword(
        "f.out_cnt_60m",
        TYPE_INT,
        (
            r"outgoing payments? .* in the 60 minutes before this (?:one|event)",
            r"outgoing payments? .* in the last 60 minutes",
        ),
    ),
    Keyword(
        "f.dev_big_60m",
        TYPE_INT,
        (
            r"outgoing payments? .* in the 60 minutes before this (?:one|event)",
        ),
        requires=("10000",),
    ),
    Keyword(
        "f.dev_fail_30m",
        TYPE_INT,
        (
            r"failed logins? .* in the 30 minutes before this (?:one|event)",
        ),
        requires=("device",),
    ),
    Keyword(
        "f.dev_people_60m",
        TYPE_INT,
        (
            r"(?:different|distinct) (?:customers?|people|persons?) .* in the 60 minutes before this (?:one|event)",
        ),
    ),
    Keyword(
        "f.devices_60m",
        TYPE_INT,
        (
            r"(?:different|distinct) devices? .* in the 60 minutes before this (?:one|event)",
        ),
    ),
    Keyword(
        "f.failed_25m",
        TYPE_INT,
        (
            r"(?:failed logins?|failed to log in) .* in the 25 minutes before this (?:one|event)",
        ),
    ),
    # --- maxima ---------------------------------------------------------
    Keyword(
        "f.card_max_120m",
        TYPE_INT,
        (
            r"card payments? .* in the 120 minutes before this (?:one|event)",
        ),
        requires=("largest", "maximum", "highest", "biggest"),
    ),
    Keyword(
        "f.card_max_30m",
        TYPE_INT,
        (
            r"card payments? .* in the 30 minutes before this (?:one|event)",
        ),
        requires=("largest", "maximum", "highest", "biggest"),
    ),
    Keyword(
        "f.cash_max_45m",
        TYPE_INT,
        (
            r"(?:mfs )?cash-?outs? .* in the 45 minutes before this (?:one|event)",
        ),
        requires=("largest", "maximum", "highest", "biggest"),
    ),
    Keyword(
        "f.tr_max_60m",
        TYPE_INT,
        (
            r"transfers? .* in the 60 minutes before this (?:one|event)",
        ),
        requires=("largest", "maximum", "highest", "biggest"),
    ),
    # --- sums -----------------------------------------------------------
    Keyword(
        "f.cust_amt_60m",
        TYPE_INT,
        (
            r"transfers? or logins? .* in the 60 minutes before this (?:one|event)",
        ),
    ),
    Keyword(
        "f.out_new_sum_90m",
        TYPE_INT,
        (
            r"(?:transfers? .* new payees?|transfers? .* never paid before) .* in the 90 minutes before this (?:one|event)",
        ),
    ),
    Keyword(
        "f.out_sum_30m_inc",
        TYPE_INT,
        (
            r"(?:sum|total).* outgoing payments? .* in the 30 minutes before this (?:one|event)",
        ),
        requires=("including this one", "including the current one", "counting this one"),
    ),
    # --- distinct counts -------------------------------------------------
    Keyword(
        "f.cp_senders_30m",
        TYPE_INT,
        (
            r"(?:different|distinct) accounts? .* in the 30 minutes before this (?:one|event)",
        ),
        requires=("payee",),
    ),
    Keyword(
        "f.payers_60m",
        TYPE_INT,
        (
            r"(?:different|distinct) accounts? .* in the 60 minutes before this (?:one|event)",
        ),
        requires=("payee",),
        excludes=("including this one", "including the current one", "counting this one"),
    ),
    Keyword(
        "f.senders_15m",
        TYPE_INT,
        (
            r"(?:different|distinct) accounts? .* in the 15 minutes before this (?:one|event)",
        ),
        requires=("payee",),
    ),
    Keyword(
        "f.senders_to_cp_60m",
        TYPE_INT,
        (
            r"(?:different|distinct) accounts? .* in the 60 minutes before this (?:one|event)",
        ),
        requires=("payee", "including this one"),
    ),
    # --- "minutes since" --------------------------------------------------
    Keyword(
        "f.mins_since_sim_swap",
        TYPE_INT,
        (
            r"sim swap",
            r"sim was swapped",
            r"sim card was replaced",
        ),
    ),
    Keyword(
        "f.mins_since_device_change",
        TYPE_INT,
        (
            # The bare heads must not swallow the longer phrases that name a
            # *different* feature ("the new device of the last device change ...").
            r"device was changed",
            r"device change(?! of the (?:last|latest))",
            r"changed device",
            r"moved to a new device",
        ),
    ),
    Keyword(
        "f.mins_since_reset",
        TYPE_INT,
        (
            r"password was reset",
            r"password reset(?! of the (?:last|most recent))",
            r"reset the password",
        ),
    ),
    Keyword(
        "f.mins_since_login",
        TYPE_INT,
        (
            r"last logged in successfully",
            r"last successful login",
            r"latest successful login",
            r"logged in successfully",
        ),
    ),
    Keyword(
        "f.mins_since_fail",
        TYPE_INT,
        (
            r"last failed to log in",
            r"last failed login",
            r"latest failed login",
            r"failed to log in",
        ),
    ),
    Keyword(
        "f.mins_since_out",
        TYPE_INT,
        (
            r"last sent money out",
            # The bare head must not swallow "the memo of the last outgoing
            # payment of this account" -- that is the memo, not the minutes.
            r"last outgoing payment(?! of)",
            r"latest outgoing payment(?! of)",
        ),
    ),
    # --- strings ----------------------------------------------------------
    Keyword(
        "f.last_memo",
        TYPE_STR,
        (
            r"the memo of the last transfer of this account",
            r"the last memo on a transfer of this account",
            r"the memo of the latest transfer of the account",
            r"the most recent memo of a transfer from this account",
        ),
    ),
    Keyword(
        "f.last_out_memo",
        TYPE_STR,
        (
            r"the memo of the last outgoing payment of this account",
            r"the last memo on an outgoing payment of this account",
            r"the memo of the latest outgoing payment of the account",
        ),
    ),
    Keyword(
        "f.last_reset_method",
        TYPE_STR,
        (
            r"the method of the last password reset of this customer",
            r"the last reset method of this customer",
            r"the method of the most recent password reset",
        ),
    ),
    Keyword(
        "f.new_device",
        TYPE_STR,
        (
            r"the new device of the last device change of this customer",
            r"the new device from the latest device change of the customer",
        ),
    ),
    # --- filtered counts ---------------------------------------------------
    Keyword(
        "f.small_card_10m",
        TYPE_INT,
        (
            r"the number of card payments .* of at most 100 .* in the 10 minutes before this one",
            r"the number of card payments .* of 100 or less .* in the 10 minutes before this one",
            r"the number of card payments .* of no more than 100 .* in the 10 minutes before this one",
        ),
        requires=("at most 100", "100 or less", "no more than 100"),
    ),
)


#: Every keyword of the table, in one list.
ALL_KEYWORDS: Final[tuple[Keyword, ...]] = BUILTIN_FACTS + EVENT_FIELDS + FEATURES

#: The set of every keyword name in the table.
KEYWORD_NAMES: Final[frozenset[str]] = frozenset(k.keyword for k in ALL_KEYWORDS)

#: Keywords the service computes for the event (built-ins and features). The ``event.*``
#: fields are read from the event itself and are never part of this set.
COMPUTED_KEYWORDS: Final[frozenset[str]] = frozenset(
    k.keyword for k in ALL_KEYWORDS if not k.is_event_field
)


# ---------------------------------------------------------------------------
# Outcome vocabulary (Rule Language §2, "Outcome words")
# ---------------------------------------------------------------------------

#: Decision keyword -> the words the desk uses for it.
DECISION_WORDS: Final[dict[str, tuple[str, ...]]] = {
    "APPROVE": (r"approve it", r"approve the transaction", r"approve"),
    "HOLD": (
        r"hold it for the analysts",
        r"hold it",
        r"hold the transaction for the analysts",
        r"hold",
    ),
    "DECLINE": (r"decline it", r"decline the transaction", r"decline"),
}

#: Reason code -> the words the desk uses for it. The articles are part of the phrase
#: ("as an account takeover", but "as mule activity").
REASON_WORDS: Final[dict[str, tuple[str, ...]]] = {
    "ACCOUNT_TAKEOVER": (
        r"as an account takeover",
        r"as account takeover",
    ),
    "MULE_ACTIVITY": (
        r"as mule activity",
        r"as a mule activity",
    ),
    "SOCIAL_ENGINEERING_SCAM": (
        r"as a social engineering scam",
        r"as social engineering scam",
    ),
    "CARD_TESTING": (
        r"as card testing",
        r"as a card testing",
    ),
    "DORMANT_REACTIVATION": (
        r"as a dormant reactivation",
        r"as dormant reactivation",
    ),
    "NONE": (
        r"with no fraud reason",
        r"with no fraud reasons",
        r"and no fraud reason",
    ),
}

#: The phrase that says the account is frozen.
FREEZE_WORDS: Final[tuple[str, ...]] = (
    r"freeze the account",
    r"freezes the account",
    r"freezing the account",
)

#: The two ways the desk says whether later rules are still checked.
STOP_TRUE_WORDS: Final[tuple[str, ...]] = (
    r"don't check any further rules",
    r"do not check any further rules",
    r"don't check further rules",
    r"do not check further rules",
    r"not check any further rules",
)
STOP_FALSE_WORDS: Final[tuple[str, ...]] = (
    r"keep checking the rest",
    r"keep checking the remaining rules",
    r"continue checking the rest",
)


# ---------------------------------------------------------------------------
# Published enum values (Rule Language §1.7)
# ---------------------------------------------------------------------------

#: Rails, and the plain words the desk uses for them.
RAIL_WORDS: Final[dict[str, str]] = {
    "NPSB": "sent by NPSB",
    "BEFTN": "sent by BEFTN",
    "RTGS": "sent by RTGS",
    "INTERNAL": "sent internally",
}

#: Segments, and the plain words the desk uses for them.
SEGMENT_WORDS: Final[dict[str, str]] = {
    "STUDENT": "a student",
    "SALARIED": "a salaried customer",
    "BUSINESS": "a business customer",
    "ELDERLY": "an elderly customer",
    "EXPAT_FAMILY": "an expatriate family customer",
    "GENERAL": "a general customer",
}

#: Age bands, and the plain words the desk uses for them.
AGE_BAND_WORDS: Final[dict[str, str]] = {
    "18-25": "aged 18 to 25",
    "26-35": "aged 26 to 35",
    "36-45": "aged 36 to 45",
    "46-59": "aged 46 to 59",
    "60+": "aged 60 or more",
}

ENTRY_MODE_WORDS: Final[dict[str, str]] = {
    "ONLINE": "made online",
    "POS": "made at a point of sale",
}

VERDICT_WORDS: Final[dict[str, str]] = {
    "FRAUD": "the analysts said fraud",
    "LEGIT": "the analysts said legit",
}


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


@dataclass
class Resolution:
    """The outcome of resolving an English phrase to a keyword."""

    keyword: str
    type: str
    #: The part of the phrase that carried the value, when the keyword's value is
    #: embedded in the phrase (a window in minutes, for instance).
    window: int | None = None


def _matches(kw: Keyword, text: str) -> bool:
    """Does ``text`` match this keyword's patterns, and its extra guards?"""
    return _match_length(kw, text) is not None


def _match_length(kw: Keyword, text: str) -> int | None:
    """The length of the longest span of ``text`` this keyword's patterns match.

    ``None`` when the keyword does not match at all. The length is what tells a
    specific keyword from a general one: "the merchant category" covers more of
    the phrase than "the merchant" does, so it wins.
    """
    for guard in kw.requires:
        if guard not in text:
            return None
    for guard in kw.excludes:
        if guard in text:
            return None
    best: int | None = None
    for pattern in kw.patterns:
        match = re.search(pattern, text)
        if match is None:
            continue
        span = match.end() - match.start()
        if best is None or span > best:
            best = span
    return best


def _window_of(kw: Keyword, text: str) -> int | None:
    """The window in minutes this phrase mentions, for a templated keyword."""
    if not kw.windows:
        return None
    for n in kw.windows:
        if f"{n} minutes" in text:
            return n
    return None


def resolve_fact(text: str) -> Resolution | None:
    """Resolve an English fact phrase to a keyword.

    Returns ``None`` when the phrase names something the table does not define. The
    caller turns that into a **missing fact** -- never a compilation error (Rule
    Language §1.6 item 5).

    The keyword whose pattern matches the phrase **most specifically** wins -- the
    longest matching pattern. That is what keeps "the merchant category" from
    being read as "the merchant", and "the password reset method" from being read
    as "the password was reset".

    A keyword that carries a qualifier (``f.card_max_30m``, ``f.small_card_10m``)
    still outranks a plain one of the same length, so the qualifier is never
    ignored.
    """
    if not text.strip():
        return None

    # The patterns are written in lower case, so the phrase is matched that way.
    text = text.lower()

    best: tuple[tuple[int, int, int], Keyword] | None = None
    for order, kw in enumerate(_RESOLUTION_ORDER):
        length = _match_length(kw, text)
        if length is None:
            continue
        window = _window_of(kw, text)
        if kw.windows and window is None:
            # A templated keyword whose window this phrase does not give is not this
            # keyword. Keep looking -- and if nothing else matches, the fact is
            # missing, which is exactly right for an undefined window.
            continue
        # A qualified keyword beats a plain one of the same pattern length; within
        # the same qualification the earlier keyword wins.
        qualified = 1 if (kw.requires or kw.excludes or kw.windows) else 0
        score = (length, qualified, -order)
        if best is None or score > best[0]:
            best = (score, kw)

    if best is None:
        return None
    _, kw = best
    return Resolution(keyword=kw.keyword, type=kw.type, window=_window_of(kw, text))


def _resolution_order() -> tuple[Keyword, ...]:
    """The keywords in the order they are tried.

    Features with a qualifier come first, then the plain features, then the built-ins,
    then the event fields.
    """
    qualified = tuple(
        kw
        for kw in FEATURES
        if kw.requires or kw.excludes or kw.windows
    )
    plain = tuple(kw for kw in FEATURES if not (kw.requires or kw.excludes or kw.windows))
    return qualified + plain + BUILTIN_FACTS + EVENT_FIELDS


_RESOLUTION_ORDER: Final[tuple[Keyword, ...]] = _resolution_order()


def is_known_keyword(name: str) -> bool:
    """Is this a keyword of the table?"""
    return name in KEYWORD_NAMES
