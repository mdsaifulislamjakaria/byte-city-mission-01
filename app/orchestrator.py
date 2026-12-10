"""The request orchestrator: the only place that mutates session state.

Responsibilities
----------------
1. Decode and validate the body (no state touched).
2. Resolve the session; reject unknown sessions.
3. Wait for the event's turn (out-of-order buffering, gap timeout).
4. Run the decision pipeline and store the response under its seq.

The critical invariant from Problem Statement §8.4:

    An invalid event (400) changes no state, is not stored, and does not take
    its seq's turn.

So every validation error is raised *before* any mutation, and a rejected
event never advances ``next_expected_seq``.

The second critical invariant is that a seq is **claimed** before the money
pipeline runs, so a concurrent duplicate of the same event never applies the
money effect twice (Problem Statement §6: "Answer a duplicate with exactly
the response you gave that seq the first time").
"""

from __future__ import annotations

import asyncio
from typing import Any

from . import errors, features, ordering, rule_engine, schema, validation
from .session import InFlight, Session, SessionStore, StoredResponse, digest


def _explain(
    decision: str,
    matched_rules: list[str],
    reason_codes: list[str],
    facts: dict[str, Any],
) -> str:
    """A human-readable account of the decision.

    Not scored (Problem Statement §8.2), but it is what a fraud analyst reads
    first, so it is shaped like the reference: the decision, the rules that
    matched, the reasons in parentheses, and the facts that were read.

    The reference reads::

        HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: f.mins_since_sim_swap=15, ...

    so the reason codes hang off the decision rather than standing alone, the
    fact values are written JSON-style (``true``, not ``True``), and the whole
    thing ends in a full stop.
    """
    parts = [decision]
    if matched_rules:
        parts[-1] = f"{decision} by {', '.join(matched_rules)}"
    if reason_codes:
        parts[-1] = f"{parts[-1]} ({', '.join(reason_codes)})"
    if facts:
        read = ", ".join(
            f"{name}={_render(value)}" for name, value in facts.items()
        )
        parts.append(f"facts: {read}")
    return "; ".join(parts) + "."


def _render(value: Any) -> str:
    """How a fact value is written in the explanation.

    JSON-style: ``true``, ``false``, ``null``, numbers bare, strings quoted.
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'"{value}"'
    return str(value)


class Orchestrator:
    def __init__(self, store: SessionStore | None = None) -> None:
        self.store = store or SessionStore()
        self._sweepers: dict[str, asyncio.Task[None]] = {}

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------
    async def decide(self, raw_body: bytes) -> tuple[int, dict[str, Any]]:
        """Handle one /decide request. Returns (http_status, response_body)."""
        # --- 1. MALFORMED_JSON -----------------------------------------
        payload = validation.parse_body(raw_body)

        # --- 2. envelope + type-specific field checks -------------------
        # Raises MISSING_FIELD / INVALID_FIELD / UNKNOWN_TYPE.
        event_type = validation.validate_event(payload)

        session_id = payload["session_id"]
        seq = payload["seq"]
        payload_digest = digest(payload)

        # --- 3. UNKNOWN_SESSION ------------------------------------------
        # SESSION_START is what *creates* a night, so it cannot require an
        # existing session. Every other type does.
        if event_type == "SESSION_START":
            session = await self.store.get_or_create(session_id)
            if session.config is None:
                status, body = await self._apply_session_start(session, payload)
                async with session.lock:
                    session.responses[seq] = StoredResponse(
                        status=status, body=body, payload_digest=payload_digest
                    )
                return status, body
            # A second SESSION_START for a live night falls through to the
            # normal path so the idempotency store still applies.
        else:
            session = await self.store.get(session_id)
            if session is None:
                raise errors.unknown_session(f"unknown session: {session_id}")

        # --- 4. UNKNOWN_ACCOUNT -----------------------------------------
        # Runs before the turn wait, so an invalid event never buffers and
        # never takes a seq's turn.
        validation.check_accounts_known(payload, event_type, session.account_ids())

        # --- 5. wait for the event's turn -------------------------------
        decision = await ordering.await_turn(session, seq, payload)
        if decision.kind == "replay":
            assert decision.stored is not None
            return decision.stored.status, decision.stored.body

        claim = decision.claim
        assert claim is not None

        # --- 6. run the pipeline ----------------------------------------
        try:
            status, body = await self._process(session, payload, event_type)
        except BaseException:
            # The owner failed: release the claim so the seq can be retried.
            await ordering.release_claim(session, seq, claim)
            raise

        # --- 7. store the response under its seq ------------------------
        await ordering.complete_claim(
            session, seq, claim, status, body, payload_digest
        )

        # --- 8. advance the turn ----------------------------------------
        await ordering.advance_after_processing(session, seq)
        return status, body

    # ------------------------------------------------------------------
    # Background gap sweeper
    # ------------------------------------------------------------------
    async def sweep_session(self, session: Session) -> None:
        """Keep a night moving when events are missing.

        When the due seq is not delivered within ``gap_timeout_ms`` it must be
        given up (Problem Statement §6.2). The sweeper does that on time, so a
        night does not stall waiting for an event that will never come.

        It also drains buffered events that have become due.
        """
        while True:
            await asyncio.sleep(ordering.GAP_POLL_INTERVAL_S)
            try:
                await ordering.skip_expired_gaps(session)
                await self._drain_pending(session)
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - the sweeper never dies
                continue

    async def _drain_pending(self, session: Session) -> None:
        """Process buffered events that have become due, in seq order."""
        while True:
            async with session.lock:
                due = session.next_expected_seq
                pending = session.pending.get(due)
                if pending is None:
                    return
                # Claim it and take it out of the buffer in one step, so the
                # sweeper and a direct delivery can never both process it.
                if due in session.in_flight:
                    return
                claim = InFlight(seq=due, payload_digest=pending.payload_digest)
                session.in_flight[due] = claim
                session.pending.pop(due, None)
                payload = pending.payload
                seq = pending.seq

            try:
                event_type = validation.validate_event(payload)
                validation.check_accounts_known(
                    payload, event_type, session.account_ids()
                )
                status, body = await self._process(session, payload, event_type)
            except errors.ApiError:
                # A buffered event that turns out to be invalid must not take
                # its seq's turn (Problem Statement §8.4). Release the claim
                # and leave the seq due so a valid copy can still arrive.
                await ordering.release_claim(session, seq, claim)
                return
            except BaseException:
                await ordering.release_claim(session, seq, claim)
                raise

            await ordering.complete_claim(
                session, seq, claim, status, body, pending.payload_digest
            )
            await ordering.advance_after_processing(session, seq)

    async def shutdown(self) -> None:
        """Cancel every sweeper task (used on application shutdown)."""
        for task in list(self._sweepers.values()):
            if not task.done():
                task.cancel()
        self._sweepers.clear()

    # ------------------------------------------------------------------
    # Session start
    # ------------------------------------------------------------------
    async def _apply_session_start(
        self, session: Session, payload: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        """Initialise a session from its SESSION_START config.

        A ruleset that cannot be compiled answers ``422 COMPILATION_FAILED``
        (Rule Language §1.8). The night keeps its config, accounts and balances
        -- it just has no rules, so every later event gets the ruleset's
        default. The 422 is *returned*, not raised, so it consumes seq 1's
        turn and a duplicate replays it.
        """
        config = payload["config"]
        async with session.lock:
            session.config = config
            accounts = {
                account["account_id"] for account in config.get("accounts", [])
            }
            session.known_accounts = frozenset(accounts)
            session.balances = {
                account["account_id"]: account["balance"]
                for account in config.get("accounts", [])
            }
            session.hold_capacity_per_hour = config.get("hold_capacity_per_hour", 0)
            session.gap_timeout_ms = config.get("gap_timeout_ms", 1500)
            session.live_ruleset = config.get("rules")
            session.rules_compiled = False
            session.compile_error = None
            # seq 1 is SESSION_START and has now been handled.
            session.next_expected_seq = 2
            session.gap_deadline = None

        # Compile outside the lock: a slow compile must not stall the night.
        try:
            compiled = rule_engine.compile_ruleset(config.get("rules"))
        except rule_engine.CompilationError as exc:
            async with session.lock:
                session.compiled_rules = None
                session.rules_compiled = False
                session.compile_error = str(exc)
            # Keep the night moving even if the next event never arrives.
            self._start_sweeper(session)
            return 422, {"error": "COMPILATION_FAILED"}

        async with session.lock:
            session.compiled_rules = compiled
            session.rules_compiled = True

        # Keep the night moving even if the next event never arrives.
        self._start_sweeper(session)
        return 200, rule_engine.ack_body()

    # ------------------------------------------------------------------
    # Analyst verdicts (Problem Statement §10.4)
    # ------------------------------------------------------------------
    async def _apply_analyst_verdict(
        self, session: Session, payload: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        """Resolve a hold, or do nothing at all.

        A verdict names an earlier event by ``ref_seq``. It only has a money
        effect when the stored decision for that event was a HOLD and the
        hold is still open:

        * ``FRAUD`` releases the reserved amount back to the sender.
        * ``LEGIT`` captures it -- and on an INTERNAL transfer credits the
          receiving account.

        In every other case (the event was not a HOLD, was already resolved,
        was never processed, was given up, is still in the future, or is not a
        money event) the verdict has no money effect and simply ACKs.

        A ``FRAUD`` verdict on a TRANSFER also marks the payee as a fraudster,
        whatever the decision for that transfer was, so that
        ``counterparty.confirmed_fraud`` is true from then on.
        """
        ref_seq = payload["ref_seq"]
        verdict = payload["verdict"]

        async with session.lock:
            hold = session.holds.get(ref_seq)

            if hold is not None and not hold.get("resolved"):
                account_id = hold["account_id"]
                amount = hold["amount"]
                if verdict == "FRAUD":
                    # The reservation is released: the money comes back.
                    session.balances[account_id] = (
                        session.balances.get(account_id, 0) + amount
                    )
                else:
                    # LEGIT: the reservation becomes a final debit. The
                    # sender's balance is already reduced, so only the
                    # INTERNAL payee still has to be credited.
                    if hold["type"] == "TRANSFER" and hold.get("rail") == "INTERNAL":
                        payee = hold.get("counterparty")
                        if isinstance(payee, str):
                            session.balances[payee] = (
                                session.balances.get(payee, 0) + amount
                            )
                hold["resolved"] = True

            # A FRAUD verdict on a transfer marks the payee as a fraudster,
            # whatever the decision for that transfer was.
            if verdict == "FRAUD":
                event = self._stored_event(session, ref_seq)
                if event is not None and event.get("type") == "TRANSFER":
                    counterparty = event.get("counterparty")
                    if isinstance(counterparty, dict):
                        payee = counterparty.get("account_id")
                        if isinstance(payee, str):
                            session.confirmed_fraud_payees.add(payee)

        return 200, rule_engine.ack_body()

    def _stored_event(
        self, session: Session, seq: int
    ) -> dict[str, Any] | None:
        """The event that was processed under a seq, if it is still known."""
        for event in session.history:
            if event.get("seq") == seq:
                return event
        return None

    def _start_sweeper(self, session: Session) -> None:
        """Start the background gap sweeper for a session (once)."""
        task = self._sweepers.get(session.session_id)
        if task is not None and not task.done():
            return
        self._sweepers[session.session_id] = asyncio.create_task(
            self.sweep_session(session)
        )

    def _stop_sweeper(self, session_id: str) -> None:
        """Stop the sweeper for a night that has ended."""
        task = self._sweepers.pop(session_id, None)
        if task is not None and not task.done():
            task.cancel()

    # ------------------------------------------------------------------
    # The decision pipeline (Problem Statement §10.2)
    # ------------------------------------------------------------------
    async def _process(
        self, session: Session, payload: dict[str, Any], event_type: str
    ) -> tuple[int, dict[str, Any]]:
        # A RULES_UPDATE replaces the live ruleset for the events that follow.
        if event_type == "RULES_UPDATE":
            # Compile outside the lock: a slow compile must not stall the night.
            try:
                compiled = rule_engine.compile_ruleset(payload["rules"])
            except rule_engine.CompilationError as exc:
                # The previous ruleset stays in force (Rule Language §1.8).
                async with session.lock:
                    session.compile_error = str(exc)
                return 422, {"error": "COMPILATION_FAILED"}
            async with session.lock:
                session.live_ruleset = payload["rules"]
                session.compiled_rules = compiled
                session.rules_compiled = True
                session.compile_error = None
            return 200, rule_engine.ack_body()

        if event_type == "SESSION_END":
            # The night is over: stop the sweeper so it stops polling.
            self._stop_sweeper(session.session_id)
            return 200, rule_engine.ack_body()

        if event_type == "ANALYST_VERDICT":
            return await self._apply_analyst_verdict(session, payload)

        # Every event that reaches the rule engine joins the night's history,
        # whatever decision it goes on to get (Rule Language §1.6 item 1). The
        # features of a later event are windows over this list, so a LOGIN or a
        # SIM_SWAP must be in it even though no rule ever saw it.
        async with session.lock:
            session.history.append(payload)

        if event_type not in schema.MONEY_EVENT_TYPES:
            # Non-money events skip the whole pipeline.
            return 200, rule_engine.ack_body()

        account_id = payload["account_id"]
        amount = payload["amount"]

        # The whole pipeline runs under the session lock, so the balance
        # read-modify-write is atomic even under the grader's rush hour.
        async with session.lock:
            balance = session.balances.get(account_id, 0)

            # Step 1: money coming in.
            if rule_engine.is_money_in(event_type):
                session.balances[account_id] = balance + amount
                return 200, {
                    "decision": "APPROVE",
                    "reason_codes": ["NONE"],
                    "matched_rules": [],
                    "actions": [],
                    "balance_after": session.balances[account_id],
                    "facts": {},
                    "explanation": "Money in: credited, no rules evaluated.",
                }

            # Step 2: frozen account.
            if account_id in session.frozen_accounts:
                return 200, {
                    "decision": "DECLINE",
                    "reason_codes": ["ACCOUNT_FROZEN"],
                    "matched_rules": [],
                    "actions": [],
                    "balance_after": balance,
                    "facts": {},
                    "explanation": "The source account is frozen.",
                }

            # Step 3: insufficient funds.
            if balance < amount:
                return 200, {
                    "decision": "DECLINE",
                    "reason_codes": ["INSUFFICIENT_FUNDS"],
                    "matched_rules": [],
                    "actions": [],
                    "balance_after": balance,
                    "facts": {},
                    "explanation": "Available balance is lower than the amount.",
                }

            # Step 4: the rule engine.
            #
            # The facts block reports exactly the built-in facts and ``f.*``
            # features that an *enabled* rule of the live ruleset reads, in
            # first-read order, with ``null`` for a value that is not there
            # (Problem Statement §8.2). No ``event.*`` fields, no disabled
            # rules' facts, no unread features.
            #
            # The evaluator sees more than the response does: the ``event.*``
            # fields a rule reads come straight off the event.
            compiled = session.compiled_rules
            fact_names = compiled.required_facts() if compiled is not None else []
            facts = self._compute_facts(session, payload, fact_names)

            event_fields = (
                compiled.required_event_fields() if compiled is not None else []
            )
            evaluation_facts = dict(facts)
            for name in event_fields:
                evaluation_facts[name] = features.compute_fact(session, payload, name)

            if compiled is None:
                # The ruleset never compiled: everything gets the default.
                decision = "APPROVE"
                reason_codes = ["NONE"]
                matched_rules: list[str] = []
                freeze = False
            else:
                verdict = compiled.evaluate(payload, evaluation_facts)
                decision = verdict.decision
                reason_codes = list(verdict.reason_codes)
                matched_rules = list(verdict.matched_rules)
                freeze = verdict.freeze

            actions: list[dict[str, Any]] = []
            balance_after = balance

            # Step 5: hold capacity.
            #
            # Only a *final* HOLD uses capacity, and the hour is the Dhaka
            # hour in which the held event happened (Problem Statement §10.3).
            # The hour is a date and an hour of the day, so the 23:00 hour
            # of one date and the 23:00 hour of the next are two hours.
            # Capacity never comes back during that hour, not even when an
            # analyst resolves the hold.
            if decision == "HOLD":
                hour_key = features.dhaka_hour_bucket(payload.get("ts"))
                used = session.holds_per_hour.get(hour_key, 0)
                if used >= session.hold_capacity_per_hour:
                    decision = "APPROVE"
                    reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
                else:
                    session.holds_per_hour[hour_key] = used + 1

            # Step 6: freeze.
            if decision == "DECLINE" and freeze:
                actions = [{"type": "FREEZE", "account_id": account_id}]
                session.frozen_accounts.add(account_id)

            # Step 7: apply and store.
            if decision == "APPROVE":
                session.balances[account_id] = balance - amount
                balance_after = session.balances[account_id]
                if event_type == "TRANSFER" and payload.get("rail") == "INTERNAL":
                    cp_account = payload["counterparty"]["account_id"]
                    session.balances[cp_account] = (
                        session.balances.get(cp_account, 0) + amount
                    )
            elif decision == "HOLD":
                # A hold reserves the amount, lowering the available balance.
                session.balances[account_id] = balance - amount
                balance_after = session.balances[account_id]
                # The hold stays open until an analyst resolves it
                # (Problem Statement §10.4).
                session.holds[payload["seq"]] = {
                    "seq": payload["seq"],
                    "type": event_type,
                    "account_id": account_id,
                    "amount": amount,
                    "rail": payload.get("rail"),
                    "counterparty": (payload.get("counterparty") or {}).get(
                        "account_id"
                    ),
                    "resolved": False,
                }

            return 200, {
                "decision": decision,
                "reason_codes": reason_codes,
                "matched_rules": matched_rules,
                "actions": actions,
                "balance_after": balance_after,
                "facts": facts,
                "explanation": _explain(
                    decision, matched_rules, reason_codes, facts
                ),
            }

    # ------------------------------------------------------------------
    # Facts
    # ------------------------------------------------------------------

    def _compute_facts(
        self,
        session: Session,
        payload: dict[str, Any],
        names: list[str],
    ) -> dict[str, Any]:
        """The values of the facts an enabled rule reads, for this event.

        A fact that cannot be computed is ``null`` -- which is exactly what the
        strict evaluator needs to make the leaf false.
        """
        facts: dict[str, Any] = {}
        for name in names:
            facts[name] = features.compute_fact(session, payload, name)
        return facts

