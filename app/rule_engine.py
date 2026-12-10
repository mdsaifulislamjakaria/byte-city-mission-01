"""The rule engine: the façade over the compiler and the evaluator.

This module is what the orchestrator talks to. It owns three things:

* the **compiled** form of the live ruleset (one :class:`compiler.CompiledRule`
  per enabled or disabled rule), and
* the **evaluation order** of those rules, and
* the **verdict** shape the pipeline reads.

The heavy lifting lives in two modules:

* :mod:`app.compiler` turns a rule's English ``text`` into a condition tree
  (Rule Language §1.1-§1.8).
* :mod:`app.evaluator` runs that tree against the facts of an event, with the
  strict missing/null/type-mismatch semantics of §1.4.

Money-in events are credited and answered APPROVE with ``["NONE"]`` and no rules
(Problem Statement §10.2, step 1). Non-money events answer the plain ACK.
"""

from __future__ import annotations

from typing import Any

from . import compiler, schema
from .compiler import CompilationError
from .evaluator import Verdict, evaluate_rules

#: The response for every non-money event (Problem Statement §8.2).
ACK_BODY: dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


def ack_body() -> dict[str, Any]:
    """A fresh copy of the plain ACK body."""
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


class CompiledRules:
    """The compiled form of a ruleset (Rule Language §1.1).

    The rules are compiled once, at ``RULES_UPDATE`` or ``SESSION_START``, and
    kept for the rest of the night. Compilation is cached by the rule's text
    inside :mod:`app.compiler`, so a ruleset that repeats itself compiles fast.
    """

    def __init__(self, ruleset: dict[str, Any] | None) -> None:
        self.ruleset = ruleset or {}
        self.version = self.ruleset.get("version")
        self.default = self.ruleset.get("default") or {
            "decision": "APPROVE",
            "reason": "NONE",
        }
        self.rules = list(self.ruleset.get("rules") or [])
        self.compiled = self._compile_all(self.rules)

    @staticmethod
    def _compile_all(rules: list[dict[str, Any]]) -> list[compiler.CompiledRule]:
        """Compile every rule of a ruleset.

        A rule that cannot be compiled at all (no text) is skipped rather than
        poisoning the whole ruleset -- but if *every* rule fails, the ruleset is
        unusable and :class:`CompilationError` is raised, which the orchestrator
        turns into a 422.
        """
        compiled: list[compiler.CompiledRule] = []
        failures: list[str] = []
        for rule in rules:
            try:
                compiled.append(
                    compiler.compile_rule(
                        rule_id=rule.get("id", ""),
                        priority=int(rule.get("priority", 0)),
                        enabled=bool(rule.get("enabled", False)),
                        text=rule.get("text", "") or "",
                    )
                )
            except CompilationError as exc:
                failures.append(str(exc))

        if rules and not compiled:
            raise CompilationError(
                "no rule in the ruleset could be compiled: " + "; ".join(failures)
            )
        return compiled

    # ------------------------------------------------------------------
    # Evaluation order
    # ------------------------------------------------------------------

    def ordered_rules(self) -> list[compiler.CompiledRule]:
        """Enabled rules in evaluation order: priority ascending, then id.

        Ties are broken by the rule id in ascending codepoint order (Rule
        Language §1.2).
        """
        enabled = [r for r in self.compiled if r.enabled]
        return sorted(enabled, key=lambda r: (r.priority, r.id))

    def required_facts(self) -> list[str]:
        """The built-in facts and features the enabled rules read, in read order.

        The response's ``facts`` block holds exactly these: every built-in fact
        and ``f.*`` feature an *enabled* rule of the live ruleset reads, and
        nothing else (Problem Statement §8.2). ``event.*`` fields are read from
        the event itself and are never reported.
        """
        ordered: list[str] = []
        seen: set[str] = set()
        for rule in self.ordered_rules():
            for fact in _read_order(rule.when):
                if fact not in seen:
                    seen.add(fact)
                    ordered.append(fact)
        return ordered

    def required_event_fields(self) -> list[str]:
        """The ``event.*`` fields the enabled rules read, in read order.

        These are not reported in the response's ``facts`` block, but the
        evaluator still needs them: a rule that says "the amount is 50000 Taka
        or more" reads ``event.amount`` off the event.
        """
        ordered: list[str] = []
        seen: set[str] = set()
        for rule in self.ordered_rules():
            for fact in _read_order(rule.when, include_event_fields=True):
                if fact not in seen:
                    seen.add(fact)
                    ordered.append(fact)
        return ordered

    # ------------------------------------------------------------------
    # Evaluation
    # ------------------------------------------------------------------

    def evaluate(self, event: dict[str, Any], facts: dict[str, Any]) -> Verdict:
        """Evaluate the live ruleset against an event."""
        return evaluate_rules(
            self.ordered_rules(), facts, default=self.default
        )


def _read_order(
    condition: dict[str, Any], include_event_fields: bool = False
) -> list[str]:
    """The facts a condition reads, in the order it reads them.

    The order matters: the response's ``facts`` block is keyed in first-read
    order, which is what the reference answer looks like.

    ``event.*`` fields are left out unless they are asked for: they are read off
    the event, not computed, so they are never reported.
    """
    if not isinstance(condition, dict):
        return []
    if "fact" in condition:
        name = condition.get("fact") or ""
        if not name:
            return []
        if name.startswith("event.") and not include_event_fields:
            return []
        return [name]
    for key in ("all", "any"):
        if key in condition:
            out: list[str] = []
            for child in condition[key] or []:
                out.extend(_read_order(child, include_event_fields))
            return out
    if "not" in condition:
        return _read_order(condition["not"], include_event_fields)
    return []


def compile_ruleset(ruleset: dict[str, Any] | None) -> CompiledRules:
    """Compile a ruleset.

    Raises :class:`app.compiler.CompilationError` when the ruleset is
    structurally unusable -- concretely, when *every* rule in it fails to
    compile. The orchestrator turns that into a 422 ``COMPILATION_FAILED``.
    """
    return CompiledRules(ruleset)


def is_money_event(event_type: str) -> bool:
    return event_type in schema.MONEY_EVENT_TYPES


def is_money_in(event_type: str) -> bool:
    return event_type in schema.MONEY_IN_TYPES
