"""Static description of the request schema (Problem Statement §7).

Kept as plain data so validation and the (future) rule engine share one
definition of what a valid event looks like.
"""

from __future__ import annotations

from typing import Final

# ---------------------------------------------------------------------------
# Enums (Problem Statement §7.3, §7.4)
# ---------------------------------------------------------------------------

EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "ANALYST_VERDICT",
        "BENEFICIARY_ADD",
        "BILL_PAY",
        "CARD_TXN",
        "DEVICE_CHANGE",
        "LOGIN",
        "MFS_CASHOUT",
        "PASSWORD_RESET",
        "REMITTANCE_IN",
        "RULES_UPDATE",
        "SALARY_CREDIT",
        "SESSION_END",
        "SESSION_START",
        "SIM_SWAP",
        "TRANSFER",
    }
)

RAILS: Final[frozenset[str]] = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
ENTRY_MODES: Final[frozenset[str]] = frozenset({"ONLINE", "POS"})
SEGMENTS: Final[frozenset[str]] = frozenset(
    {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
)
AGE_BANDS: Final[frozenset[str]] = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})
VERDICTS: Final[frozenset[str]] = frozenset({"FRAUD", "LEGIT"})

# ---------------------------------------------------------------------------
# Event classification
# ---------------------------------------------------------------------------

#: Only these two bring money *into* an account (Problem Statement §10.1).
MONEY_IN_TYPES: Final[frozenset[str]] = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})

#: Every other amount-carrying event type takes money *out*.
MONEY_OUT_TYPES: Final[frozenset[str]] = frozenset(
    {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
)

#: Money events = both kinds together.
MONEY_EVENT_TYPES: Final[frozenset[str]] = MONEY_IN_TYPES | MONEY_OUT_TYPES

#: Event types that carry an ``account_id``.
ACCOUNT_TYPES: Final[frozenset[str]] = MONEY_EVENT_TYPES

# ---------------------------------------------------------------------------
# Required fields per event type (Problem Statement §7.3)
#
# ``memo`` is the single optional field: it may be absent or null.
# ``counterparty.first_seen`` is different -- the *key* is required, but its
# value may legitimately be null (the payee has never been paid before).
# ---------------------------------------------------------------------------

REQUIRED_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    "SESSION_START": (),
    "SESSION_END": (),
    "RULES_UPDATE": ("rules",),
    "TRANSFER": (
        "customer",
        "account_id",
        "amount",
        "rail",
        "device_id",
        "geo",
        "counterparty",
    ),
    "MFS_CASHOUT": (
        "customer",
        "account_id",
        "amount",
        "agent_id",
        "geo",
    ),
    "CARD_TXN": (
        "customer",
        "account_id",
        "amount",
        "card_id",
        "merchant",
        "entry_mode",
    ),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "SIM_SWAP": ("customer",),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
}

#: Optional fields: present-or-absent, value may be null.
OPTIONAL_FIELDS: Final[frozenset[str]] = frozenset({"memo"})

#: Nested blocks whose *keys* must exist even when a value may be null.
#: Maps block name -> required keys inside it.
REQUIRED_BLOCK_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "counterparty": ("account_id", "bank", "name", "first_seen"),
    "beneficiary": ("account_id", "bank", "name"),
    "merchant": ("id", "category", "country"),
    "customer": (
        "id",
        "segment",
        "age_band",
        "account_age_days",
        "last_active_days",
        "avg_monthly_out",
        "home_geo",
    ),
}

#: Keys inside a block whose value may be null even though the key is required.
#: ``counterparty.first_seen`` is null when the payee has never been paid.
NULLABLE_BLOCK_KEYS: Final[dict[str, frozenset[str]]] = {
    "counterparty": frozenset({"first_seen"}),
    "beneficiary": frozenset(),
    "merchant": frozenset(),
    "customer": frozenset(),
}

# ---------------------------------------------------------------------------
# Session config (Problem Statement §7.7)
# ---------------------------------------------------------------------------

REQUIRED_CONFIG_FIELDS: Final[tuple[str, ...]] = (
    "night_start",
    "night_end",
    "hold_capacity_per_hour",
    "gap_timeout_ms",
    "accounts",
    "rules",
)

REQUIRED_ACCOUNT_FIELDS: Final[tuple[str, ...]] = ("account_id", "customer_id", "balance")
