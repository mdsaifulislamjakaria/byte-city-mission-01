"""The evaluator: strict conditions against a set of facts.

Rule Language §1.3-§1.4 is the contract. The one rule that decides most cases:
for every operator except ``is_missing``, a leaf is **false** when the fact is
missing, null, or of a type the operator does not accept -- **including** ``neq``
and ``not_in``. A surrounding ``not`` then turns that false into true, and that
is intended.
"""

from __future__ import annotations

import pytest

from app.evaluator import evaluate_condition, evaluate_rules


def leaf(fact, op, value):
    return {"fact": fact, "op": op, "value": value}


# ---------------------------------------------------------------------------
# The strict leaf rule
# ---------------------------------------------------------------------------

ALL_OPERATORS = [
    ("eq", 1),
    ("neq", 1),
    ("gt", 1),
    ("gte", 1),
    ("lt", 1),
    ("lte", 1),
    ("in", [1]),
    ("not_in", [1]),
]


@pytest.mark.parametrize("op,value", ALL_OPERATORS)
def test_every_operator_is_false_on_a_missing_fact(op, value):
    assert evaluate_condition(leaf("x", op, value), {}) is False


@pytest.mark.parametrize("op,value", ALL_OPERATORS)
def test_every_operator_is_false_on_a_null_fact(op, value):
    assert evaluate_condition(leaf("x", op, value), {"x": None}) is False


@pytest.mark.parametrize("op,value", ALL_OPERATORS)
def test_every_operator_is_false_on_a_type_mismatch(op, value):
    """A string is not a number, a number is not a list."""
    assert evaluate_condition(leaf("x", op, value), {"x": "a string"}) is False


@pytest.mark.parametrize("op", ["gt", "gte", "lt", "lte"])
def test_a_comparison_is_false_against_a_string_fact(op):
    """The comparison wants a number; a string is not one."""
    assert evaluate_condition(leaf("x", op, 5), {"x": "10"}) is False


def test_contains_any_is_false_on_a_non_string_fact():
    """``contains_any`` wants a string; a number is not one."""
    assert evaluate_condition(leaf("x", "contains_any", ["a"]), {"x": 5}) is False


def test_neq_is_false_on_a_missing_fact():
    """The one that surprises people: ``neq`` is false, not true."""
    assert evaluate_condition(leaf("x", "neq", 1), {}) is False


def test_not_in_is_false_on_a_missing_fact():
    assert evaluate_condition(leaf("x", "not_in", [1]), {}) is False


def test_not_turns_a_missing_fact_into_true():
    assert evaluate_condition({"not": leaf("x", "neq", 1)}, {}) is True


def test_not_turns_a_null_fact_into_true():
    assert evaluate_condition({"not": leaf("x", "not_in", [1])}, {"x": None}) is True


def test_not_turns_a_type_mismatch_into_true():
    assert evaluate_condition({"not": leaf("x", "eq", 1)}, {"x": "text"}) is True


# ---------------------------------------------------------------------------
# is_missing
# ---------------------------------------------------------------------------


def test_is_missing_is_true_when_the_fact_is_absent():
    assert evaluate_condition(leaf("x", "is_missing", None), {}) is True


def test_is_missing_is_true_when_the_fact_is_null():
    assert evaluate_condition(leaf("x", "is_missing", None), {"x": None}) is True


def test_is_missing_is_false_when_the_fact_is_present():
    assert evaluate_condition(leaf("x", "is_missing", None), {"x": 0}) is False


def test_is_missing_ignores_its_value():
    assert evaluate_condition(leaf("x", "is_missing", "anything"), {}) is True


def test_an_empty_string_is_present():
    """An empty string is a value, not a missing fact."""
    assert evaluate_condition(leaf("x", "is_missing", None), {"x": ""}) is False
    assert evaluate_condition(leaf("x", "eq", ""), {"x": ""}) is True


# ---------------------------------------------------------------------------
# eq / neq
# ---------------------------------------------------------------------------


def test_eq_on_the_same_type():
    assert evaluate_condition(leaf("x", "eq", 5), {"x": 5}) is True
    assert evaluate_condition(leaf("x", "eq", 5), {"x": 6}) is False


def test_eq_on_strings_is_case_sensitive():
    assert evaluate_condition(leaf("x", "eq", "BD"), {"x": "bd"}) is False


def test_eq_on_strings_does_not_trim():
    assert evaluate_condition(leaf("x", "eq", "BD"), {"x": " BD "}) is False


def test_neq_on_the_same_type():
    assert evaluate_condition(leaf("x", "neq", 5), {"x": 6}) is True
    assert evaluate_condition(leaf("x", "neq", 5), {"x": 5}) is False


def test_a_boolean_is_not_a_number():
    """``counterparty.is_new`` equals 1 never matches."""
    assert evaluate_condition(leaf("x", "eq", 1), {"x": True}) is False


def test_a_number_is_not_a_boolean():
    assert evaluate_condition(leaf("x", "eq", True), {"x": 1}) is False


def test_a_boolean_equals_a_boolean():
    assert evaluate_condition(leaf("x", "eq", True), {"x": True}) is True
    assert evaluate_condition(leaf("x", "eq", False), {"x": True}) is False


def test_a_string_is_not_a_number():
    assert evaluate_condition(leaf("x", "eq", 1), {"x": "1"}) is False


# ---------------------------------------------------------------------------
# gt / gte / lt / lte
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "op,value,fact,expected",
    [
        ("gt", 10, 11, True),
        ("gt", 10, 10, False),
        ("gte", 10, 10, True),
        ("gte", 10, 9, False),
        ("lt", 10, 9, True),
        ("lt", 10, 10, False),
        ("lte", 10, 10, True),
        ("lte", 10, 11, False),
    ],
)
def test_the_comparisons(op, value, fact, expected):
    assert evaluate_condition(leaf("x", op, value), {"x": fact}) is expected


def test_a_comparison_against_a_string_is_false():
    assert evaluate_condition(leaf("x", "gte", 10), {"x": "20"}) is False


def test_a_comparison_against_a_boolean_is_false():
    assert evaluate_condition(leaf("x", "gte", 1), {"x": True}) is False


def test_a_comparison_against_a_float_is_false():
    """Every number is a whole number."""
    assert evaluate_condition(leaf("x", "gte", 10), {"x": 10.5}) is False


# ---------------------------------------------------------------------------
# in / not_in
# ---------------------------------------------------------------------------


def test_in_finds_the_element():
    assert evaluate_condition(leaf("x", "in", ["a", "b"]), {"x": "a"}) is True


def test_in_misses_when_absent():
    assert evaluate_condition(leaf("x", "in", ["a", "b"]), {"x": "c"}) is False


def test_in_ignores_an_element_of_another_type():
    assert evaluate_condition(leaf("x", "in", [1, 2]), {"x": "1"}) is False


def test_in_with_an_empty_list_is_false():
    assert evaluate_condition(leaf("x", "in", []), {"x": "a"}) is False


def test_not_in_with_an_empty_list_is_true():
    """An empty list contains nothing, so the fact is not in it."""
    assert evaluate_condition(leaf("x", "not_in", []), {"x": "a"}) is True


def test_not_in_finds_the_element():
    assert evaluate_condition(leaf("x", "not_in", ["a", "b"]), {"x": "a"}) is False


def test_not_in_misses_when_absent():
    assert evaluate_condition(leaf("x", "not_in", ["a", "b"]), {"x": "c"}) is True


def test_not_in_is_false_when_the_fact_is_of_another_type():
    """A list of numbers cannot hold a string -- that is a type mismatch."""
    assert evaluate_condition(leaf("x", "not_in", [1, 2]), {"x": "1"}) is False


# ---------------------------------------------------------------------------
# contains_any
# ---------------------------------------------------------------------------


def test_contains_any_finds_a_substring():
    assert evaluate_condition(leaf("x", "contains_any", ["urgent"]), {"x": "very urgent"}) is True


def test_contains_any_is_case_insensitive():
    assert evaluate_condition(leaf("x", "contains_any", ["URGENT"]), {"x": "very urgent"}) is True
    assert evaluate_condition(leaf("x", "contains_any", ["urgent"]), {"x": "VERY URGENT"}) is True


def test_contains_any_normalises_both_sides_to_nfc():
    """A decomposed vowel and a composed one are the same letter."""
    composed = "café"
    decomposed = "café"
    assert evaluate_condition(leaf("x", "contains_any", [composed]), {"x": decomposed}) is True
    assert evaluate_condition(leaf("x", "contains_any", [decomposed]), {"x": composed}) is True


def test_contains_any_with_bangla():
    bangla = "জরুরি টাকা"
    assert evaluate_condition(leaf("x", "contains_any", ["জরুরি"]), {"x": bangla}) is True


def test_contains_any_an_empty_element_matches_any_string():
    assert evaluate_condition(leaf("x", "contains_any", [""]), {"x": "anything"}) is True


def test_contains_any_is_false_on_a_non_string_fact():
    assert evaluate_condition(leaf("x", "contains_any", ["a"]), {"x": 5}) is False


def test_contains_any_with_an_empty_list_is_false():
    assert evaluate_condition(leaf("x", "contains_any", []), {"x": "a"}) is False


def test_contains_any_skips_a_non_string_element():
    assert evaluate_condition(leaf("x", "contains_any", [5]), {"x": "a"}) is False


# ---------------------------------------------------------------------------
# Big numbers
# ---------------------------------------------------------------------------


def test_a_number_may_exceed_32_bits():
    big = 10**30
    assert evaluate_condition(leaf("x", "gte", 10**29), {"x": big}) is True
    assert evaluate_condition(leaf("x", "eq", big), {"x": big}) is True


def test_a_number_may_be_negative():
    assert evaluate_condition(leaf("x", "lt", 0), {"x": -1}) is True


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------


def test_an_empty_all_is_true():
    assert evaluate_condition({"all": []}, {}) is True


def test_an_empty_any_is_false():
    assert evaluate_condition({"any": []}, {}) is False


def test_all_needs_every_child():
    assert evaluate_condition({"all": [leaf("x", "eq", 1), leaf("y", "eq", 2)]}, {"x": 1, "y": 2}) is True
    assert evaluate_condition({"all": [leaf("x", "eq", 1), leaf("y", "eq", 2)]}, {"x": 1, "y": 3}) is False


def test_any_needs_one_child():
    assert evaluate_condition({"any": [leaf("x", "eq", 1), leaf("y", "eq", 2)]}, {"x": 9, "y": 2}) is True
    assert evaluate_condition({"any": [leaf("x", "eq", 1), leaf("y", "eq", 2)]}, {"x": 9, "y": 9}) is False


def test_not_flips():
    assert evaluate_condition({"not": leaf("x", "eq", 1)}, {"x": 2}) is True
    assert evaluate_condition({"not": leaf("x", "eq", 1)}, {"x": 1}) is False


def test_groups_nest():
    condition = {
        "all": [
            leaf("x", "eq", 1),
            {"any": [leaf("y", "eq", 2), leaf("z", "eq", 3)]},
        ]
    }
    assert evaluate_condition(condition, {"x": 1, "z": 3}) is True
    assert evaluate_condition(condition, {"x": 1, "z": 9}) is False


def test_an_unknown_shape_is_false_and_never_raises():
    assert evaluate_condition({}, {}) is False
    assert evaluate_condition({"whatever": 1}, {}) is False
    assert evaluate_condition({"fact": "x", "op": "nonsense", "value": 1}, {"x": 1}) is False


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------


class Rule:
    """A minimal stand-in for a compiled rule."""

    def __init__(self, id, priority, when, then, stop=False, enabled=True):
        self.id = id
        self.priority = priority
        self.when = when
        self.then = then
        self.stop = stop
        self.enabled = enabled

    def __getitem__(self, key):
        return getattr(self, key)

    def get(self, key, default=None):
        return getattr(self, key, default)


def rule(id, priority=10, when=None, decision="HOLD", reason="ACCOUNT_TAKEOVER", **kwargs):
    return Rule(
        id,
        priority,
        when if when is not None else leaf("x", "eq", 1),
        {"decision": decision, "reason": reason},
        **kwargs,
    )


def test_no_match_gives_the_default():
    verdict = evaluate_rules([rule("R-A")], {}, default={"decision": "APPROVE", "reason": "NONE"})
    assert verdict.decision == "APPROVE"
    assert verdict.reason_codes == ["NONE"]
    assert verdict.matched_rules == []


def test_a_match_sets_the_decision():
    verdict = evaluate_rules([rule("R-A", when=leaf("x", "eq", 1))], {"x": 1})
    assert verdict.decision == "HOLD"
    assert verdict.reason_codes == ["ACCOUNT_TAKEOVER"]
    assert verdict.matched_rules == ["R-A"]


def test_the_rules_are_ordered_by_priority_then_id():
    rules = [
        rule("R-B", priority=10, when=leaf("x", "eq", 1)),
        rule("R-A", priority=10, when=leaf("x", "eq", 1)),
        rule("R-C", priority=5, when=leaf("x", "eq", 1)),
    ]
    verdict = evaluate_rules(rules, {"x": 1})
    assert verdict.matched_rules == ["R-C", "R-A", "R-B"]


def test_a_disabled_rule_is_skipped():
    rules = [rule("R-A", when=leaf("x", "eq", 1), enabled=False)]
    verdict = evaluate_rules(rules, {"x": 1})
    assert verdict.matched_rules == []
    assert verdict.decision == "APPROVE"


def test_stop_short_circuits():
    rules = [
        rule("R-A", priority=10, when=leaf("x", "eq", 1), stop=True),
        rule("R-B", priority=20, when=leaf("x", "eq", 1)),
    ]
    verdict = evaluate_rules(rules, {"x": 1})
    assert verdict.matched_rules == ["R-A"]
    assert verdict.decision == "HOLD"


def test_without_stop_the_next_rule_is_read():
    rules = [
        rule("R-A", priority=10, when=leaf("x", "eq", 1), decision="DECLINE"),
        rule("R-B", priority=20, when=leaf("x", "eq", 1)),
    ]
    verdict = evaluate_rules(rules, {"x": 1})
    assert verdict.matched_rules == ["R-A", "R-B"]


def test_the_last_matching_rule_sets_the_decision():
    rules = [
        rule("R-A", priority=10, when=leaf("x", "eq", 1), decision="DECLINE"),
        rule("R-B", priority=20, when=leaf("x", "eq", 1), decision="HOLD"),
    ]
    verdict = evaluate_rules(rules, {"x": 1})
    assert verdict.decision == "HOLD"


def test_the_reason_codes_are_deduplicated_and_keep_their_order():
    rules = [
        rule("R-A", priority=10, when=leaf("x", "eq", 1), reason="ACCOUNT_TAKEOVER"),
        rule("R-B", priority=20, when=leaf("x", "eq", 1), reason="MULE_ACTIVITY"),
        rule("R-C", priority=30, when=leaf("x", "eq", 1), reason="ACCOUNT_TAKEOVER"),
    ]
    verdict = evaluate_rules(rules, {"x": 1})
    assert verdict.reason_codes == ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"]


def test_the_reason_property_is_the_last_reason_code():
    rules = [
        rule("R-A", priority=10, when=leaf("x", "eq", 1), reason="MULE_ACTIVITY"),
        rule("R-B", priority=20, when=leaf("x", "eq", 1), reason="ACCOUNT_TAKEOVER"),
    ]
    verdict = evaluate_rules(rules, {"x": 1})
    assert verdict.reason == "ACCOUNT_TAKEOVER"


def test_the_reason_is_none_when_nothing_matched():
    verdict = evaluate_rules([rule("R-A")], {}, default={"decision": "APPROVE", "reason": "NONE"})
    assert verdict.reason == "NONE"


def test_freeze_is_set_when_a_matched_decline_rule_says_so():
    rules = [
        Rule(
            "R-A",
            10,
            leaf("x", "eq", 1),
            {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True},
        )
    ]
    verdict = evaluate_rules(rules, {"x": 1})
    assert verdict.freeze is True


def test_freeze_is_not_set_without_the_word():
    rules = [Rule("R-A", 10, leaf("x", "eq", 1), {"decision": "DECLINE", "reason": "X"})]
    verdict = evaluate_rules(rules, {"x": 1})
    assert verdict.freeze is False


def test_a_hold_rule_does_not_freeze():
    rules = [
        Rule(
            "R-A",
            10,
            leaf("x", "eq", 1),
            {"decision": "HOLD", "reason": "X", "freeze": True},
        )
    ]
    verdict = evaluate_rules(rules, {"x": 1})
    assert verdict.freeze is False
