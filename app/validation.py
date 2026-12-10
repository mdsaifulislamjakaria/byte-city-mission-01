"""Strict request validation (Problem Statement §7 and §8.4).

The checks run in the exact order the grader expects, so the *first* problem
found is the one reported. Every invalid event has exactly one problem
(Problem Statement §8.4), so validation stops at the first failure.

Order:
    1. MALFORMED_JSON  -- body is not valid JSON, or not a JSON object
    2. MISSING_FIELD   -- a required field is absent, or present with value null
    3. INVALID_FIELD   -- wrong type or impossible value
    4. UNKNOWN_TYPE    -- type is not one of the event types
    5. UNKNOWN_SESSION -- the session_id has had no SESSION_START
    6. UNKNOWN_ACCOUNT -- account_id (or INTERNAL counterparty) not in config.accounts

Note on ordering: UNKNOWN_TYPE is checked *after* the field-shape checks in
the list above because the set of required fields depends on the type. In
practice the type is resolved first internally (so we know which fields to
require) but the reported error for a bad type is always UNKNOWN_TYPE, and a
missing/invalid field on a *known* type is reported as such.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from . import errors, schema

# ---------------------------------------------------------------------------
# Primitive helpers
# ---------------------------------------------------------------------------

#: Problem Statement §7.2 -- timestamps are always YYYY-MM-DDTHH:MM:SS+06:00.
TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$"
)

#: Problem Statement §7.6 -- first_seen is a YYYY-MM-DD date or null.
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _is_int(value: Any) -> bool:
    """True for a JSON integer.

    Booleans are not numbers in JSON, and ``True`` is an ``int`` subclass in
    Python, so they are excluded explicitly (Rule Language §1.4: "booleans
    are not numbers").
    """
    return isinstance(value, int) and not isinstance(value, bool)


def _is_str(value: Any) -> bool:
    return isinstance(value, str)


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _is_obj(value: Any) -> bool:
    return isinstance(value, dict)


def _require_present(payload: dict[str, Any], key: str) -> Any:
    """Fetch a required field, raising MISSING_FIELD if absent or null."""
    if key not in payload:
        raise errors.missing_field(f"missing field: {key}")
    value = payload[key]
    if value is None:
        raise errors.missing_field(f"null field: {key}")
    return value


def _require_str(payload: dict[str, Any], key: str) -> str:
    value = _require_present(payload, key)
    if not _is_str(value):
        raise errors.invalid_field(f"{key} must be a string")
    return value


def _require_int(payload: dict[str, Any], key: str) -> int:
    value = _require_present(payload, key)
    if not _is_int(value):
        raise errors.invalid_field(f"{key} must be an integer")
    return value


def _require_bool(payload: dict[str, Any], key: str) -> bool:
    value = _require_present(payload, key)
    if not _is_bool(value):
        raise errors.invalid_field(f"{key} must be a boolean")
    return value


def _require_enum(payload: dict[str, Any], key: str, allowed: frozenset[str]) -> str:
    value = _require_str(payload, key)
    if value not in allowed:
        raise errors.invalid_field(f"{key} has unknown value: {value!r}")
    return value


def _require_timestamp(payload: dict[str, Any], key: str) -> datetime:
    value = _require_str(payload, key)
    if not TIMESTAMP_RE.match(value):
        raise errors.invalid_field(f"{key} is not a valid timestamp")
    try:
        return datetime.fromisoformat(value)
    except ValueError:  # pragma: no cover - regex already constrains this
        raise errors.invalid_field(f"{key} is not a valid timestamp") from None


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def parse_body(raw: bytes | str) -> dict[str, Any]:
    """Decode the request body into a JSON object.

    Raises MALFORMED_JSON when the body is not valid JSON or not an object.
    """
    import json

    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise errors.malformed_json("body is not valid UTF-8") from None

    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        raise errors.malformed_json("body is not valid JSON") from None

    if not _is_obj(parsed):
        raise errors.malformed_json("body is not a JSON object")
    return parsed


def validate_event(payload: dict[str, Any]) -> str:
    """Validate an event's envelope and type-specific fields.

    Returns the event type on success. Raises ``ApiError`` on the first
    problem found, in the graded order.

    This function is pure: it never touches session state.
    """
    # --- envelope -------------------------------------------------------
    session_id = _require_str(payload, "session_id")
    if not session_id:
        raise errors.invalid_field("session_id must not be empty")

    seq = _require_int(payload, "seq")
    if seq < 1:
        raise errors.invalid_field("seq must be >= 1")

    _require_timestamp(payload, "ts")
    _require_timestamp(payload, "received_at")

    # --- type ------------------------------------------------------------
    event_type = _require_str(payload, "type")
    if event_type not in schema.EVENT_TYPES:
        raise errors.unknown_type(f"unknown type: {event_type}")

    # --- type-specific required fields -----------------------------------
    for key in schema.REQUIRED_FIELDS[event_type]:
        _require_present(payload, key)

    # --- type-specific field shapes --------------------------------------
    _validate_by_type(payload, event_type)

    return event_type


def _validate_by_type(payload: dict[str, Any], event_type: str) -> None:
    """Validate the fields that belong to a specific event type."""
    # Every event type except SESSION_START, RULES_UPDATE, SESSION_END and
    # ANALYST_VERDICT carries a customer block, so validate it once, up front.
    # ANALYST_VERDICT names an event by ref_seq and has no customer of its own.
    if event_type not in (
        "SESSION_START",
        "RULES_UPDATE",
        "SESSION_END",
        "ANALYST_VERDICT",
    ):
        _validate_customer(payload["customer"])

    if event_type in schema.MONEY_EVENT_TYPES:
        amount = _require_int(payload, "amount")
        if amount <= 0:
            raise errors.invalid_field("amount must be a positive integer")
        _require_str(payload, "account_id")

    if event_type == "TRANSFER":
        _require_enum(payload, "rail", schema.RAILS)
        _require_str(payload, "device_id")
        _require_str(payload, "geo")
        _validate_counterparty(payload["counterparty"])

    elif event_type == "MFS_CASHOUT":
        _require_str(payload, "agent_id")
        _require_str(payload, "geo")

    elif event_type == "CARD_TXN":
        _require_str(payload, "card_id")
        _require_enum(payload, "entry_mode", schema.ENTRY_MODES)
        _validate_merchant(payload["merchant"])

    elif event_type == "BILL_PAY":
        _require_str(payload, "biller_category")

    elif event_type == "SALARY_CREDIT":
        _require_str(payload, "source")

    elif event_type == "REMITTANCE_IN":
        _require_str(payload, "source_country")

    elif event_type == "LOGIN":
        _require_str(payload, "device_id")
        _require_str(payload, "geo")
        _require_bool(payload, "success")

    elif event_type == "SIM_SWAP":
        pass  # the customer block was validated above

    elif event_type == "DEVICE_CHANGE":
        _require_str(payload, "old_device_id")
        _require_str(payload, "new_device_id")

    elif event_type == "PASSWORD_RESET":
        _require_str(payload, "device_id")
        _require_str(payload, "method")

    elif event_type == "BENEFICIARY_ADD":
        _validate_beneficiary(payload["beneficiary"])

    elif event_type == "ANALYST_VERDICT":
        ref_seq = _require_int(payload, "ref_seq")
        if ref_seq < 1:
            raise errors.invalid_field("ref_seq must be >= 1")
        _require_enum(payload, "verdict", schema.VERDICTS)

    elif event_type == "SESSION_START":
        _validate_config(payload["config"])

    elif event_type == "RULES_UPDATE":
        _validate_ruleset(payload["rules"])


def _validate_customer(block: Any) -> None:
    """Validate the customer block (Problem Statement §7.5)."""
    if not _is_obj(block):
        raise errors.invalid_field("customer must be an object")
    for key in schema.REQUIRED_BLOCK_KEYS["customer"]:
        if key not in block:
            raise errors.missing_field(f"missing field: customer.{key}")
        if block[key] is None:
            raise errors.missing_field(f"null field: customer.{key}")

    if not _is_str(block["id"]):
        raise errors.invalid_field("customer.id must be a string")
    if block["segment"] not in schema.SEGMENTS:
        raise errors.invalid_field("customer.segment has unknown value")
    if block["age_band"] not in schema.AGE_BANDS:
        raise errors.invalid_field("customer.age_band has unknown value")
    for key in ("account_age_days", "last_active_days", "avg_monthly_out"):
        if not _is_int(block[key]):
            raise errors.invalid_field(f"customer.{key} must be an integer")
        if block[key] < 0:
            raise errors.invalid_field(f"customer.{key} must be >= 0")
    if not _is_str(block["home_geo"]):
        raise errors.invalid_field("customer.home_geo must be a string")


def _validate_counterparty(block: Any) -> None:
    """Validate the counterparty block (Problem Statement §7.6).

    ``first_seen`` must be present as a key, but its value may be null.
    """
    if not _is_obj(block):
        raise errors.invalid_field("counterparty must be an object")
    for key in schema.REQUIRED_BLOCK_KEYS["counterparty"]:
        if key not in block:
            raise errors.missing_field(f"missing field: counterparty.{key}")

    if block["first_seen"] is not None:
        value = block["first_seen"]
        if not _is_str(value) or not DATE_RE.match(value):
            raise errors.invalid_field(
                "counterparty.first_seen must be YYYY-MM-DD or null"
            )

    for key in ("account_id", "bank", "name"):
        if not _is_str(block[key]):
            raise errors.invalid_field(f"counterparty.{key} must be a string")


def _validate_beneficiary(block: Any) -> None:
    if not _is_obj(block):
        raise errors.invalid_field("beneficiary must be an object")
    for key in schema.REQUIRED_BLOCK_KEYS["beneficiary"]:
        if key not in block:
            raise errors.missing_field(f"missing field: beneficiary.{key}")
        if block[key] is None:
            raise errors.missing_field(f"null field: beneficiary.{key}")
        if not _is_str(block[key]):
            raise errors.invalid_field(f"beneficiary.{key} must be a string")


def _validate_merchant(block: Any) -> None:
    if not _is_obj(block):
        raise errors.invalid_field("merchant must be an object")
    for key in schema.REQUIRED_BLOCK_KEYS["merchant"]:
        if key not in block:
            raise errors.missing_field(f"missing field: merchant.{key}")
        if block[key] is None:
            raise errors.missing_field(f"null field: merchant.{key}")
        if not _is_str(block[key]):
            raise errors.invalid_field(f"merchant.{key} must be a string")


def _validate_config(config: Any) -> None:
    """Validate the SESSION_START config block (Problem Statement §7.7)."""
    if not _is_obj(config):
        raise errors.invalid_field("config must be an object")

    for key in schema.REQUIRED_CONFIG_FIELDS:
        if key not in config:
            raise errors.missing_field(f"missing field: config.{key}")
        if config[key] is None:
            raise errors.missing_field(f"null field: config.{key}")

    _require_timestamp(config, "night_start")
    _require_timestamp(config, "night_end")

    for key in ("hold_capacity_per_hour", "gap_timeout_ms"):
        value = config[key]
        if not _is_int(value):
            raise errors.invalid_field(f"config.{key} must be an integer")
        if value < 0:
            raise errors.invalid_field(f"config.{key} must be >= 0")

    accounts = config["accounts"]
    if not isinstance(accounts, list):
        raise errors.invalid_field("config.accounts must be an array")
    for account in accounts:
        if not _is_obj(account):
            raise errors.invalid_field("config.accounts entries must be objects")
        for key in schema.REQUIRED_ACCOUNT_FIELDS:
            if key not in account:
                raise errors.missing_field(f"missing field: config.accounts[].{key}")
            if account[key] is None:
                raise errors.missing_field(f"null field: config.accounts[].{key}")
        if not _is_str(account["account_id"]):
            raise errors.invalid_field("config.accounts[].account_id must be a string")
        if not _is_str(account["customer_id"]):
            raise errors.invalid_field("config.accounts[].customer_id must be a string")
        if not _is_int(account["balance"]):
            raise errors.invalid_field("config.accounts[].balance must be an integer")
        if account["balance"] < 0:
            raise errors.invalid_field("config.accounts[].balance must be >= 0")

    _validate_ruleset(config["rules"])


def _validate_ruleset(ruleset: Any) -> None:
    """Validate the shape of a ruleset.

    Problem Statement §9 / Rule Language §1.1: rulesets from the grader are
    always well-formed, so this only guards against outright garbage. The
    *English* inside each rule's ``text`` is not validated here -- that is the
    rule compiler's job (Part 2).
    """
    if not _is_obj(ruleset):
        raise errors.invalid_field("rules must be an object")
    for key in ("version", "default", "rules"):
        if key not in ruleset:
            raise errors.missing_field(f"missing field: rules.{key}")
        if ruleset[key] is None:
            raise errors.missing_field(f"null field: rules.{key}")

    default = ruleset["default"]
    if not _is_obj(default):
        raise errors.invalid_field("rules.default must be an object")
    if default.get("decision") not in ("APPROVE", "HOLD", "DECLINE"):
        raise errors.invalid_field("rules.default.decision has unknown value")
    if not _is_str(default.get("reason")):
        raise errors.invalid_field("rules.default.reason must be a string")

    rules = ruleset["rules"]
    if not isinstance(rules, list):
        raise errors.invalid_field("rules.rules must be an array")
    for rule in rules:
        if not _is_obj(rule):
            raise errors.invalid_field("rules.rules entries must be objects")
        for key in ("id", "priority", "enabled", "text"):
            if key not in rule:
                raise errors.missing_field(f"missing field: rules.rules[].{key}")
            if rule[key] is None:
                raise errors.missing_field(f"null field: rules.rules[].{key}")
        if not _is_str(rule["id"]):
            raise errors.invalid_field("rules.rules[].id must be a string")
        if not _is_int(rule["priority"]):
            raise errors.invalid_field("rules.rules[].priority must be an integer")
        if not _is_bool(rule["enabled"]):
            raise errors.invalid_field("rules.rules[].enabled must be a boolean")
        if not _is_str(rule["text"]):
            raise errors.invalid_field("rules.rules[].text must be a string")


def check_accounts_known(
    payload: dict[str, Any], event_type: str, known_accounts: frozenset[str]
) -> None:
    """Raise UNKNOWN_ACCOUNT for accounts not listed in ``config.accounts``.

    Covers a money event's ``account_id`` and, for an INTERNAL transfer, the
    ``counterparty.account_id`` (Problem Statement §8.4). The counterparty of
    a non-INTERNAL transfer may live at another bank (``X-...``) and is not
    checked.
    """
    if event_type not in schema.ACCOUNT_TYPES:
        return

    account_id = payload.get("account_id")
    if isinstance(account_id, str) and account_id not in known_accounts:
        raise errors.unknown_account(f"unknown account: {account_id}")

    if event_type == "TRANSFER" and payload.get("rail") == "INTERNAL":
        counterparty = payload.get("counterparty")
        if isinstance(counterparty, dict):
            cp_account = counterparty.get("account_id")
            if isinstance(cp_account, str) and cp_account not in known_accounts:
                raise errors.unknown_account(f"unknown counterparty account: {cp_account}")
