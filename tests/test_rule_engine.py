"""The rule engine façade: the compiled ruleset, its order, and its verdict."""

from __future__ import annotations

import pytest

from app import rule_engine
from app.compiler import CompilationError


def ruleset(*rules, version="R-T", default=None):
    return {
        "version": version,
        "default": default or {"decision": "APPROVE", "reason": "NONE"},
        "rules": list(rules),
    }


def rule(id, priority=10, enabled=True, text="Approve it with no fraud reason."):
    return {"id": id, "priority": priority, "enabled": enabled, "text": text}


# ---------------------------------------------------------------------------
# Compiling
# ---------------------------------------------------------------------------


def test_a_ruleset_compiles():
    compiled = rule_engine.compile_ruleset(ruleset(rule("R-A")))
    assert compiled.version == "R-T"
    assert compiled.default == {"decision": "APPROVE", "reason": "NONE"}
    assert len(compiled.compiled) == 1


def test_a_ruleset_with_no_rules_compiles():
    compiled = rule_engine.compile_ruleset(ruleset())
    assert compiled.compiled == []
    assert compiled.ordered_rules() == []


def test_a_ruleset_where_every_rule_fails_is_a_compilation_error():
    with pytest.raises(CompilationError):
        rule_engine.compile_ruleset(ruleset(rule("R-A", text=""), rule("R-B", text="   ")))


def test_a_ruleset_where_one_rule_fails_still_compiles():
    """A partially-parseable ruleset compiles with the rules that worked."""
    compiled = rule_engine.compile_ruleset(ruleset(rule("R-A"), rule("R-B", text="")))
    assert [r.id for r in compiled.compiled] == ["R-A"]


def test_an_empty_ruleset_has_the_default_verdict():
    compiled = rule_engine.compile_ruleset(ruleset())
    verdict = compiled.evaluate({}, {})
    assert verdict.decision == "APPROVE"
    assert verdict.reason_codes == ["NONE"]


# ---------------------------------------------------------------------------
# The evaluation order
# ---------------------------------------------------------------------------


def test_the_rules_are_ordered_by_priority_then_id():
    compiled = rule_engine.compile_ruleset(
        ruleset(
            rule("R-B", priority=10),
            rule("R-A", priority=10),
            rule("R-C", priority=5),
        )
    )
    assert [r.id for r in compiled.ordered_rules()] == ["R-C", "R-A", "R-B"]


def test_the_id_tie_break_is_codepoint_order():
    compiled = rule_engine.compile_ruleset(
        ruleset(rule("R-a", priority=1), rule("R-B", priority=1), rule("R-Z", priority=1))
    )
    # Upper case letters come before lower case ones in codepoint order.
    assert [r.id for r in compiled.ordered_rules()] == ["R-B", "R-Z", "R-a"]


def test_a_disabled_rule_is_skipped_entirely():
    compiled = rule_engine.compile_ruleset(
        ruleset(rule("R-A", enabled=False), rule("R-B", enabled=True))
    )
    assert [r.id for r in compiled.ordered_rules()] == ["R-B"]


# ---------------------------------------------------------------------------
# The verdict
# ---------------------------------------------------------------------------


def test_the_default_verdict_when_nothing_matches():
    compiled = rule_engine.compile_ruleset(
        ruleset(rule("R-A", text="If the amount is 50000 Taka or more, then decline it as an account takeover."))
    )
    verdict = compiled.evaluate({}, {})
    assert verdict.decision == "APPROVE"
    assert verdict.reason_codes == ["NONE"]
    assert verdict.matched_rules == []


def test_a_matching_rule_sets_the_decision_and_the_reason():
    compiled = rule_engine.compile_ruleset(
        ruleset(rule("R-A", text="If the amount is 50000 Taka or more, then decline it as an account takeover, freeze the account, and don't check any further rules."))
    )
    verdict = compiled.evaluate({}, {"event.amount": 50000})
    assert verdict.decision == "DECLINE"
    assert verdict.reason_codes == ["ACCOUNT_TAKEOVER"]
    assert verdict.matched_rules == ["R-A"]
    assert verdict.freeze is True


def test_a_missing_fact_makes_the_rule_false():
    compiled = rule_engine.compile_ruleset(
        ruleset(rule("R-A", text="If the amount is 50000 Taka or more, then decline it as an account takeover."))
    )
    verdict = compiled.evaluate({}, {})
    assert verdict.matched_rules == []
    assert verdict.decision == "APPROVE"


def test_the_last_matching_rule_sets_the_decision():
    compiled = rule_engine.compile_ruleset(
        ruleset(
            rule(
                "R-A",
                priority=10,
                text="If the amount is 50000 Taka or more, then decline it as an account takeover.",
            ),
            rule(
                "R-B",
                priority=20,
                text="If the amount is 50000 Taka or more, then hold it for the analysts as mule activity.",
            ),
        )
    )
    verdict = compiled.evaluate({}, {"event.amount": 60000})
    assert verdict.matched_rules == ["R-A", "R-B"]
    assert verdict.decision == "HOLD"
    assert verdict.reason_codes == ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"]


def test_stop_short_circuits_the_later_rules():
    compiled = rule_engine.compile_ruleset(
        ruleset(
            rule(
                "R-A",
                priority=10,
                text="If the amount is 50000 Taka or more, then decline it as an account takeover, and don't check any further rules.",
            ),
            rule(
                "R-B",
                priority=20,
                text="If the amount is 50000 Taka or more, then hold it for the analysts as mule activity.",
            ),
        )
    )
    verdict = compiled.evaluate({}, {"event.amount": 60000})
    assert verdict.matched_rules == ["R-A"]
    assert verdict.decision == "DECLINE"


# ---------------------------------------------------------------------------
# required_facts
# ---------------------------------------------------------------------------


def test_required_facts_holds_the_facts_of_the_enabled_rules():
    compiled = rule_engine.compile_ruleset(
        ruleset(
            rule(
                "R-A",
                text="If the customer's SIM was swapped 60 minutes ago or less, then decline it as an account takeover.",
            )
        )
    )
    assert compiled.required_facts() == ["f.mins_since_sim_swap"]


def test_required_facts_skips_a_disabled_rule():
    compiled = rule_engine.compile_ruleset(
        ruleset(
            rule(
                "R-A",
                enabled=False,
                text="If the customer's SIM was swapped 60 minutes ago or less, then decline it as an account takeover.",
            ),
            rule(
                "R-B",
                text="If the customer has failed to log in 2 or more times in the 45 minutes before this event, then decline it as an account takeover.",
            ),
        )
    )
    assert compiled.required_facts() == ["f.failed_logins_45m"]


def test_required_facts_never_holds_an_event_field():
    compiled = rule_engine.compile_ruleset(
        ruleset(rule("R-A", text="If the amount is 50000 Taka or more, then decline it as an account takeover."))
    )
    assert compiled.required_facts() == []


def test_required_facts_has_no_repeats():
    compiled = rule_engine.compile_ruleset(
        ruleset(
            rule(
                "R-A",
                text="If the customer's SIM was swapped 60 minutes ago or less, then decline it as an account takeover.",
            ),
            rule(
                "R-B",
                priority=20,
                text="If the customer's SIM was swapped 60 minutes ago or less, then hold it for the analysts as mule activity.",
            ),
        )
    )
    assert compiled.required_facts() == ["f.mins_since_sim_swap"]


# ---------------------------------------------------------------------------
# The helpers the orchestrator uses
# ---------------------------------------------------------------------------


def test_ack_body_is_a_fresh_copy():
    first = rule_engine.ack_body()
    first["decision"] = "HOLD"
    assert rule_engine.ack_body()["decision"] == "ACK"


def test_the_ack_body_is_the_plain_ack():
    assert rule_engine.ack_body() == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def test_is_money_in():
    assert rule_engine.is_money_in("REMITTANCE_IN") is True
    assert rule_engine.is_money_in("TRANSFER") is False


def test_is_money_event():
    assert rule_engine.is_money_event("TRANSFER") is True
    assert rule_engine.is_money_event("LOGIN") is False
