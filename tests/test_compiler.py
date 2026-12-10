"""The compiler: English in, condition tree out.

Rule Language §1.7 ("How the desk speaks") is the contract. These tests walk
it phrase by phrase.
"""

from __future__ import annotations

import pytest

from app import compiler, keywords
from app.compiler import CompilationError, compile_rule


def compile_text(text: str):
    """Compile one rule and return it."""
    return compile_rule("R-T", 1, True, text)


def when_of(text: str):
    """Compile one rule and return its condition tree."""
    return compile_text(text).when


# ---------------------------------------------------------------------------
# Outcome extraction -- both sentence orders
# ---------------------------------------------------------------------------


def test_outcome_at_the_end():
    rule = compile_text(
        "If the amount is 50000 Taka or more, then decline it as an account "
        "takeover, freeze the account, and don't check any further rules."
    )
    assert rule.then == {
        "decision": "DECLINE",
        "reason": "ACCOUNT_TAKEOVER",
        "freeze": True,
    }
    assert rule.stop is True


def test_outcome_at_the_start():
    rule = compile_text(
        "Decline it as an account takeover and freeze the account when the "
        "amount is 50000 Taka or more."
    )
    assert rule.then == {
        "decision": "DECLINE",
        "reason": "ACCOUNT_TAKEOVER",
        "freeze": True,
    }
    assert rule.stop is False


def test_outcome_at_the_start_and_stop_phrase_at_the_end():
    rule = compile_text(
        "Decline it as an account takeover and freeze the account when the "
        "amount is 50000 Taka or more. Once that matches, don't check any "
        "further rules."
    )
    assert rule.then["decision"] == "DECLINE"
    assert rule.stop is True


def test_outcome_at_the_end_and_stop_phrase_at_the_end():
    rule = compile_text(
        "If the amount is 50000 Taka or more, then decline it as an account "
        "takeover. Once that matches, don't check any further rules."
    )
    assert rule.then["decision"] == "DECLINE"
    assert rule.stop is True


def test_hold_outcome():
    rule = compile_text(
        "If the amount is 50000 Taka or more, then hold it for the analysts as "
        "an account takeover."
    )
    assert rule.then["decision"] == "HOLD"
    assert rule.then["reason"] == "ACCOUNT_TAKEOVER"


def test_approve_with_no_fraud_reason():
    rule = compile_text(
        "If the amount is 50000 Taka or more, then approve it with no fraud reason."
    )
    assert rule.then["decision"] == "APPROVE"
    assert rule.then["reason"] == "NONE"


def test_freeze_is_omitted_when_not_said():
    rule = compile_text(
        "If the amount is 50000 Taka or more, then decline it as an account takeover."
    )
    assert "freeze" not in rule.then


@pytest.mark.parametrize(
    "phrase,reason",
    [
        ("as an account takeover", "ACCOUNT_TAKEOVER"),
        ("as mule activity", "MULE_ACTIVITY"),
        ("as a social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
        ("as card testing", "CARD_TESTING"),
        ("as a dormant reactivation", "DORMANT_REACTIVATION"),
        ("with no fraud reason", "NONE"),
    ],
)
def test_every_reason_phrase(phrase, reason):
    rule = compile_text(
        f"If the amount is 50000 Taka or more, then hold it for the analysts {phrase}."
    )
    assert rule.then["reason"] == reason


@pytest.mark.parametrize("word", ["stop", "block", "reject", "flag", "allow"])
def test_those_words_are_never_decisions(word):
    """Rule Language §1.7: only the three decision words are outcomes.

    A text that says none of them is not a rule the desk would write, so it does
    not compile -- but it never compiles *into* one of those words either.
    """
    with pytest.raises(CompilationError):
        compile_text(f"If the amount is 50000 Taka or more, then {word} it.")


def test_a_text_with_no_decision_is_a_compilation_error():
    """The outcome is always said; a text that says none is not a rule."""
    with pytest.raises(CompilationError):
        compile_text("If the amount is 50000 Taka or more.")


def test_keep_checking_the_rest_means_stop_is_false():
    rule = compile_text(
        "If the amount is 50000 Taka or more, then hold it for the analysts as "
        "an account takeover, and keep checking the rest."
    )
    assert rule.stop is False


def test_dont_check_any_further_rules_means_stop_is_true():
    rule = compile_text(
        "If the amount is 50000 Taka or more, then hold it for the analysts as "
        "an account takeover, and don't check any further rules."
    )
    assert rule.stop is True


# ---------------------------------------------------------------------------
# Grouping
# ---------------------------------------------------------------------------


def test_both_and():
    when = when_of(
        "If both the amount is 50000 Taka or more and the payee is new, then "
        "decline it as an account takeover."
    )
    assert when["all"] == [
        {"fact": "event.amount", "op": "gte", "value": 50000},
        {"fact": "counterparty.is_new", "op": "eq", "value": True},
    ]


def test_either_or():
    when = when_of(
        "If either the amount is 50000 Taka or more or the payee is new, then "
        "decline it as an account takeover."
    )
    assert "any" in when
    assert len(when["any"]) == 2


def test_all_of_these():
    when = when_of(
        "If all of these hold: the amount is 50000 Taka or more, the payee is "
        "new, then decline it as an account takeover."
    )
    assert len(when["all"]) == 2


def test_any_one_of_these():
    when = when_of(
        "If any one of these hold: the amount is 50000 Taka or more, the payee "
        "is new, then decline it as an account takeover."
    )
    assert len(when["any"]) == 2


def test_three_things_come_together():
    when = when_of(
        "Decline it as an account takeover when three things come together: the "
        "amount is 50000 Taka or more, the payee is new, the rail is sent by RTGS."
    )
    assert len(when["all"]) == 3


def test_it_is_not_the_case_that():
    when = when_of(
        "If it is not the case that the payee is new, then decline it as an "
        "account takeover."
    )
    assert when["not"] == {"fact": "counterparty.is_new", "op": "eq", "value": True}


def test_not_covers_the_whole_group_it_is_said_over():
    """Rule Language §1.7: "it is not the case that" is said once over the group."""
    when = when_of(
        "If it is not the case that both the amount is 50000 Taka or more and "
        "the payee is new, then decline it as an account takeover."
    )
    assert "not" in when
    assert "all" in when["not"]
    assert len(when["not"]["all"]) == 2


def test_an_empty_all_is_true():
    when = when_of(
        "If all of an empty list of conditions are met, which is always true, "
        "then approve it with no fraud reason."
    )
    assert when == {"all": []}


def test_an_empty_value_list_is_never_true():
    when = when_of(
        "If the rail is one of an empty list of values, which is never true, "
        "then decline it as an account takeover."
    )
    assert when["op"] == "in"
    assert when["value"] == []


def test_a_bare_comma_separated_list_joins_with_all():
    when = when_of(
        "If the amount is 50000 Taka or more, the payee is new, then decline "
        "it as an account takeover."
    )
    assert "all" in when
    assert len(when["all"]) == 2


def test_nested_groups():
    when = when_of(
        "If either the amount is 50000 Taka or more or the payee is new, and "
        "the rail is sent by RTGS, then decline it as an account takeover."
    )
    assert "all" in when
    assert "any" in when["all"][0]


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "phrase,op,value",
    [
        ("the amount is at least 50000", "gte", 50000),
        ("the amount is 50000 or more", "gte", 50000),
        ("the amount is no more than 50000", "lte", 50000),
        ("the amount is 50000 or less", "lte", 50000),
        ("the amount is more than 50000", "gt", 50000),
        ("the amount is less than 50000", "lt", 50000),
    ],
)
def test_the_boundary_wordings(phrase, op, value):
    when = when_of(f"If {phrase}, then decline it as an account takeover.")
    assert when == {"fact": "event.amount", "op": op, "value": value}


def test_is_not_equal_to():
    when = when_of(
        "If the account id is not equal to \"A-113\", then decline it as an "
        "account takeover."
    )
    assert when == {"fact": "event.account_id", "op": "neq", "value": "A-113"}


def test_is_something_other_than():
    when = when_of(
        "If the account id is something other than \"A-113\", then decline it "
        "as an account takeover."
    )
    assert when["op"] == "neq"


def test_equals():
    when = when_of(
        "If the account id equals \"A-113\", then decline it as an account takeover."
    )
    assert when == {"fact": "event.account_id", "op": "eq", "value": "A-113"}


def test_is_one_of():
    when = when_of(
        "If the rail is one of these, \"NPSB\", \"RTGS\", then decline it as an "
        "account takeover."
    )
    assert when["op"] == "in"
    assert when["value"] == ["NPSB", "RTGS"]


def test_is_none_of():
    when = when_of(
        "If the rail is none of these, \"NPSB\", \"RTGS\", then decline it as an "
        "account takeover."
    )
    assert when["op"] == "not_in"
    assert when["value"] == ["NPSB", "RTGS"]


def test_a_list_of_one():
    when = when_of(
        "If the rail is one of these, \"NPSB\", then decline it as an account takeover."
    )
    assert when["value"] == ["NPSB"]


def test_contains_any_of_these_ignoring_case():
    when = when_of(
        "If the memo contains any of these, ignoring case: \"urgent\", \"wire\", "
        "then decline it as an account takeover."
    )
    assert when["op"] == "contains_any"
    assert when["value"] == ["urgent", "wire"]


def test_is_missing_or_null():
    when = when_of(
        "If the memo is missing or null, then decline it as an account takeover."
    )
    assert when["op"] == "is_missing"
    assert when["fact"] == "event.memo"


def test_a_bool_fact_implies_eq_true():
    when = when_of(
        "If it's a transfer to a payee they have never paid before, then "
        "decline it as an account takeover."
    )
    assert when == {"fact": "counterparty.is_new", "op": "eq", "value": True}


def test_a_negated_bool_fact():
    when = when_of(
        "If the payee is not new, then decline it as an account takeover."
    )
    assert when == {"fact": "counterparty.is_new", "op": "eq", "value": False}


def test_never_does_not_invert_a_positive_fact():
    """"never paid before" describes the fact, it does not negate it."""
    when = when_of(
        "If it's a transfer to a payee they have never paid before, then "
        "decline it as an account takeover."
    )
    assert when["value"] is True


# ---------------------------------------------------------------------------
# Type overrides
# ---------------------------------------------------------------------------


def test_the_number_1_is_an_int():
    when = when_of(
        "If the payee is new equals the number 1, then decline it as an "
        "account takeover."
    )
    assert when["value"] == 1
    assert isinstance(when["value"], int) and not isinstance(when["value"], bool)


def test_the_string_7000_is_a_str():
    when = when_of(
        "If the account id equals the string \"7000\", then decline it as an "
        "account takeover."
    )
    assert when["value"] == "7000"
    assert isinstance(when["value"], str)


def test_a_quoted_value_keeps_its_case_and_spacing():
    when = when_of(
        "If the memo equals \"  Hello  World \", then decline it as an account takeover."
    )
    assert when["value"] == "  Hello  World "


def test_a_quoted_value_keeps_its_bangla():
    when = when_of(
        "If the memo equals \"জরুরি\", then decline it as an account takeover."
    )
    assert when["value"] == "জরুরি"


# ---------------------------------------------------------------------------
# Robustness
# ---------------------------------------------------------------------------


def test_a_quoted_memo_is_not_structure():
    """A memo that says "and or more than" must not open a group."""
    when = when_of(
        'If the memo equals "and or more than", then decline it as an account takeover.'
    )
    assert when == {"fact": "event.memo", "op": "eq", "value": "and or more than"}


def test_a_parenthetical_list_is_not_a_group():
    """The "or" inside a parenthetical does not split the condition."""
    when = when_of(
        "If the account has already sent 1 or more outgoing payments "
        "(transfers, MFS cash-outs, card payments or bill payments) in the 10 "
        "minutes before this one, then decline it as an account takeover."
    )
    assert when["fact"] == "f.out_count_10m"
    assert when["op"] == "gte"
    assert when["value"] == 1


def test_on_top_of_both_of_those_is_filler():
    when = when_of(
        "If the amount is 50000 Taka or more, and on top of both of those the "
        "payee is new, then decline it as an account takeover."
    )
    assert len(when["all"]) == 2


def test_once_that_matches_is_filler():
    when = when_of(
        "If the amount is 50000 Taka or more, then decline it as an account "
        "takeover. Once that matches, don't check any further rules."
    )
    assert when == {"fact": "event.amount", "op": "gte", "value": 50000}


def test_an_unknown_concept_is_a_missing_fact_not_a_failure():
    """Something outside the keyword table must not raise."""
    when = when_of(
        "If the customer's blood type is a rare one, then decline it as an "
        "account takeover."
    )
    assert when["fact"] == ""


def test_a_window_with_no_defined_n_is_a_missing_fact():
    """35 minutes is not a window the table has."""
    when = when_of(
        "If the account has already sent 1 or more outgoing payments in the 35 "
        "minutes before this one, then decline it as an account takeover."
    )
    assert when["fact"] == ""


def test_an_empty_text_is_a_compilation_error():
    with pytest.raises(CompilationError):
        compile_rule("R-T", 1, True, "")


def test_a_whitespace_only_text_is_a_compilation_error():
    with pytest.raises(CompilationError):
        compile_rule("R-T", 1, True, "   \n  ")


# ---------------------------------------------------------------------------
# Caching and determinism
# ---------------------------------------------------------------------------


def test_the_same_text_compiles_to_the_same_tree():
    first = compile_text("If the amount is 50000 Taka or more, then decline it.")
    second = compile_text("If the amount is 50000 Taka or more, then decline it.")
    assert first.when == second.when


def test_compilation_is_deterministic_across_a_cache_clear():
    text = "If the amount is 50000 Taka or more, then decline it as an account takeover."
    first = compile_text(text)
    compiler.clear_cache()
    second = compile_text(text)
    assert first.when == second.when
    assert first.then == second.then
    assert first.stop == second.stop


def test_the_cache_does_not_leak_between_different_texts():
    a = compile_text("If the amount is 50000 Taka or more, then decline it.")
    b = compile_text("If the amount is 100 Taka or more, then decline it.")
    assert a.when["value"] == 50000
    assert b.when["value"] == 100


# ---------------------------------------------------------------------------
# The keyword table itself
# ---------------------------------------------------------------------------


def test_every_keyword_has_at_least_one_pattern():
    """A keyword with no pattern can never be reached."""
    for kw in keywords.ALL_KEYWORDS:
        assert kw.patterns, f"{kw.keyword} has no pattern"


#: A phrase for each keyword, and the keyword it must resolve to. This is the
#: round-trip check: the table must be able to reach every one of its own
#: keywords, and must not reach one keyword through another keyword's phrase.
CANONICAL_PHRASES = {
    "account.balance": "the balance of the account",
    "txn.hour": "the hour of the day",
    "txn.geo_is_home": "the geo is the customer's home geo",
    "txn.amount_pct_of_monthly_avg": "the amount as a percentage of the monthly average",
    "counterparty.is_new": "the payee is new",
    "counterparty.first_seen_days": "how many days ago the customer first paid this payee",
    "counterparty.confirmed_fraud": "the payee is a confirmed fraudster",
    "counterparty.mins_since_beneficiary_add": "how many minutes since the customer last added this payee as a beneficiary",
    "event.type": "the type of the event",
    "event.amount": "the amount",
    "event.account_id": "the account id",
    "event.customer.id": "the customer id",
    "event.customer.segment": "the customer's segment",
    "event.customer.age_band": "the customer's age band",
    "event.customer.account_age_days": "how many days ago the account was opened",
    "event.customer.last_active_days": "how many days ago the customer was last active",
    "event.customer.avg_monthly_out": "the customer's average monthly outgoing amount",
    "event.customer.home_geo": "the customer's home geo",
    "event.geo": "the geo of the event",
    "event.device_id": "the device id",
    "event.rail": "the rail",
    "event.memo": "the memo",
    "event.counterparty.account_id": "the counterparty's account id",
    "event.counterparty.bank": "the counterparty's bank",
    "event.counterparty.name": "the counterparty's name",
    "event.counterparty.first_seen": "the payee's first seen date",
    "event.agent_id": "the agent id",
    "event.card_id": "the card id",
    "event.merchant.id": "the merchant id",
    "event.merchant.category": "the merchant category",
    "event.merchant.country": "the merchant country",
    "event.entry_mode": "the entry mode",
    "event.biller_category": "the biller category",
    "event.source": "the source of the salary",
    "event.source_country": "the source country of the remittance",
    "event.success": "the login worked",
    "event.old_device_id": "the old device",
    "event.new_device_id": "the new device",
    "event.method": "the password reset method",
    "event.beneficiary.account_id": "the beneficiary's account",
    "event.beneficiary.bank": "the beneficiary's bank",
    "event.beneficiary.name": "the beneficiary's name",
    "event.ref_seq": "the referenced seq",
    "event.verdict": "the analysts' verdict",
    "f.mins_since_sim_swap": "the customer's latest SIM swap was 60 minutes ago",
    "f.mins_since_device_change": "device was changed",
    "f.mins_since_reset": "the password was reset",
    "f.mins_since_login": "the customer last logged in successfully",
    "f.mins_since_out": "the customer last sent money out",
    "f.mins_since_fail": "the customer last failed to log in",
    "f.last_memo": "the memo of the last transfer of this account",
    "f.last_out_memo": "the memo of the last outgoing payment of this account",
    "f.last_reset_method": "the method of the last password reset of this customer",
    "f.new_device": "the new device of the last device change of this customer",
}


@pytest.mark.parametrize("keyword,phrase", sorted(CANONICAL_PHRASES.items()))
def test_a_phrase_resolves_to_its_own_keyword(keyword, phrase):
    """The round-trip check: a phrase must not resolve to a different keyword."""
    resolution = keywords.resolve_fact(phrase)
    assert resolution is not None, f"{keyword}: {phrase!r} resolves to nothing"
    assert resolution.keyword == keyword, (
        f"{keyword}: {phrase!r} resolves to {resolution.keyword}"
    )


def test_the_near_duplicate_traps_are_separated():
    """The pairs that differ by one qualifier must not be confused."""
    traps = [
        ("the merchant category", "event.merchant.category"),
        ("the merchant country", "event.merchant.country"),
        ("the merchant id", "event.merchant.id"),
        ("the merchant", "event.merchant.id"),
        ("the password reset method", "event.method"),
        ("the method of the last password reset of this customer", "f.last_reset_method"),
        ("the new device of the last device change of this customer", "f.new_device"),
        ("the memo of the last outgoing payment of this account", "f.last_out_memo"),
        (
            "the customer has failed to log in 2 or more times in the 45 minutes before this event",
            "f.failed_logins_45m",
        ),
        (
            "the customer has failed to log in 2 or more times in the 25 minutes before this event",
            "f.failed_25m",
        ),
    ]
    for phrase, keyword in traps:
        resolution = keywords.resolve_fact(phrase)
        assert resolution is not None, f"{phrase!r} resolves to nothing"
        assert resolution.keyword == keyword, (
            f"{phrase!r} resolves to {resolution.keyword}, not {keyword}"
        )


def test_the_window_families_are_exact():
    assert keywords.OUT_COUNT_WINDOWS == (10, 15, 20, 25, 30)
    assert keywords.OUT_SUM_WINDOWS == (15, 30, 60, 90)
    assert keywords.FAILED_LOGIN_WINDOWS == (20, 30, 45, 60)


def test_the_built_in_facts_are_the_eight_the_spec_lists():
    assert {kw.keyword for kw in keywords.BUILTIN_FACTS} == {
        "account.balance",
        "txn.hour",
        "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.is_new",
        "counterparty.first_seen_days",
        "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    }


def test_the_event_fields_do_not_include_ts_or_seq():
    """``event.ts`` and ``event.seq`` are not in the table -- they are missing facts."""
    names = {kw.keyword for kw in keywords.EVENT_FIELDS}
    assert "event.ts" not in names
    assert "event.seq" not in names
