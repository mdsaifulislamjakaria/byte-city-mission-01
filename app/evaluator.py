"""The rule evaluator (Rule Language §1.3-§1.4).

Runs a compiled condition against the facts of the current event.

The one rule that decides most cases
------------------------------------
For every operator except ``is_missing``, a leaf is **false** when the fact is
missing, null, or of a type the operator does not accept. **This includes ``neq`` and
``not_in``.** A surrounding ``not`` then turns that false into true, and that is
intended (Rule Language §1.4, "WANTED | MISSING FACTS AND TYPE MISMATCHES").

Types are strict: JSON has strings, numbers and booleans, and **booleans are not
numbers**. So a rule that says "whether the payee is new equals the number 1" never
matches, even when the payee is new.

Every number is a whole number and may exceed 32 bits, so Python's ``int`` is used
as-is.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any

from . import keywords


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _is_int(value: Any) -> bool:
    """An integer that is not a boolean."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_str(value: Any) -> bool:
    return isinstance(value, str)


def _same_json_type(left: Any, right: Any) -> bool:
    """Do two values have the same JSON type?

    Booleans are not numbers, so ``True`` and ``1`` are different types.
    """
    if _is_bool(left) or _is_bool(right):
        return _is_bool(left) and _is_bool(right)
    if _is_int(left) or _is_int(right):
        return _is_int(left) and _is_int(right)
    if _is_str(left) or _is_str(right):
        return _is_str(left) and _is_str(right)
    return type(left) is type(right)


def _normalise_text(value: str) -> str:
    """NFC-normalise and lower-case a string for ``contains_any``."""
    return unicodedata.normalize("NFC", value).lower()


# ---------------------------------------------------------------------------
# Leaves
# ---------------------------------------------------------------------------


def _lookup(facts: dict[str, Any], name: str) -> tuple[bool, Any]:
    """The value of a fact, and whether it is there at all.

    A fact that is absent, or present with the value ``null``, is **missing**.
    """
    if not name:
        return False, None
    if name not in facts:
        return False, None
    value = facts[name]
    if value is None:
        return False, None
    return True, value


def _evaluate_leaf(fact_name: str, op: str, value: Any, facts: dict[str, Any]) -> bool:
    """Evaluate one leaf of a condition."""
    present, fact = _lookup(facts, fact_name)

    if op == "is_missing":
        # The only operator that wants a missing fact.
        return not present

    if not present:
        # Every other operator is false on a missing fact -- including neq and
        # not_in. A surrounding "not" turns this into true.
        return False

    if op == "eq":
        if not _same_json_type(fact, value):
            return False
        if _is_str(fact):
            # Strings are compared exactly: case-sensitive, no trimming.
            return fact == value
        return fact == value

    if op == "neq":
        if not _same_json_type(fact, value):
            return False
        return fact != value

    if op in ("gt", "gte", "lt", "lte"):
        if not _is_int(fact) or not _is_int(value):
            return False
        if op == "gt":
            return fact > value
        if op == "gte":
            return fact >= value
        if op == "lt":
            return fact < value
        return fact <= value

    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        # The fact must be of a type the list can hold. A list of strings cannot
        # hold a number, so a number against a list of strings is a type
        # mismatch -- and a type mismatch is false, for ``not_in`` too.
        if value and not any(_same_json_type(fact, element) for element in value):
            return False
        # An element of a different type never equals the fact.
        hit = any(_same_json_type(fact, element) and fact == element for element in value)
        return hit if op == "in" else not hit

    if op == "contains_any":
        if not isinstance(value, list) or not _is_str(fact):
            return False
        haystack = _normalise_text(fact)
        for element in value:
            if not _is_str(element):
                continue
            # An empty-string element matches any present string.
            if _normalise_text(element) in haystack:
                return True
        return False

    # An operator the language does not define is false; nothing ever raises.
    return False


# ---------------------------------------------------------------------------
# Conditions
# ---------------------------------------------------------------------------


def evaluate_condition(condition: dict[str, Any], facts: dict[str, Any]) -> bool:
    """Evaluate a condition against a set of facts.

    Every condition is exactly true or false. There is no third value and nothing
    ever raises an error (Rule Language §1.3).
    """
    if not condition:
        return False

    if "fact" in condition:
        return _evaluate_leaf(
            condition.get("fact", ""),
            condition.get("op", "eq"),
            condition.get("value"),
            facts,
        )

    if "all" in condition:
        # An empty all is true.
        return all(evaluate_condition(child, facts) for child in condition["all"])

    if "any" in condition:
        # An empty any is false.
        return any(evaluate_condition(child, facts) for child in condition["any"])

    if "not" in condition:
        return not evaluate_condition(condition["not"], facts)

    return False


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


@dataclass
class Verdict:
    """What the rule engine decided."""

    decision: str
    #: The reason codes of the matched rules, in evaluation order, without repeats.
    reason_codes: list[str] = field(default_factory=list)
    #: The ids of the matched rules, in evaluation order.
    matched_rules: list[str] = field(default_factory=list)
    #: True when a matched DECLINE rule said to freeze the account.
    freeze: bool = False

    @property
    def reason(self) -> str:
        """The single reason code of the last matched rule (the old stub's shape)."""
        return self.reason_codes[-1] if self.reason_codes else "NONE"


def evaluate_rules(
    rules: list[Any],
    facts: dict[str, Any],
    default: dict[str, Any] | None = None,
) -> Verdict:
    """Evaluate the live ruleset against an event.

    The enabled rules are tried in order: ``priority`` ascending, ties broken by
    ``id`` in ascending codepoint order (Rule Language §1.2). A matching rule with
    ``stop`` set ends the evaluation -- no later rule is looked at.

    The **last** matching rule sets the decision: the rules are read as a ladder,
    and a later rule says more about the event than an earlier one. The reason codes
    of every matched rule are reported, in evaluation order, without repeats.
    """
    default = default or {"decision": "APPROVE", "reason": "NONE"}

    enabled = [r for r in rules if getattr(r, "enabled", True)]
    ordered = sorted(enabled, key=lambda r: (r.priority, r.id))

    matched: list[Any] = []
    for rule in ordered:
        if not evaluate_condition(rule.when, facts):
            continue
        matched.append(rule)
        if rule.stop:
            break

    if not matched:
        return Verdict(
            decision=default.get("decision", "APPROVE"),
            reason_codes=[default.get("reason", "NONE")],
            matched_rules=[],
            freeze=False,
        )

    reason_codes: list[str] = []
    for rule in matched:
        reason = rule.then.get("reason", "NONE")
        if reason not in reason_codes:
            reason_codes.append(reason)

    last = matched[-1]
    freeze = any(
        rule.then.get("decision") == "DECLINE" and rule.then.get("freeze") is True
        for rule in matched
    )

    return Verdict(
        decision=last.then.get("decision", "APPROVE"),
        reason_codes=reason_codes,
        matched_rules=[rule.id for rule in matched],
        freeze=freeze,
    )
