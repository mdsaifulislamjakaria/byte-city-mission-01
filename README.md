# Night Watch

A real-time fraud rule engine for **Byte City Bank**, built for the
**RUET CSE Fest 2K27 AI Hackathon — Mission 01**.

The grader streams simulated banking *nights* at the service. Each event of a
night arrives exactly once (or twice, or out of order, or not at all) and must
get exactly one correct response: a decision, the rules that matched, the
reason codes, the actions to take, and the money.

The rules are not code. The bank's analysts speak them in English, and the
service compiles that English into an exact condition tree at the moment the
ruleset arrives.

```text
"If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer
 to a payee they have never paid before, ... then decline it as an account
 takeover, freeze the account, and don't check any further rules."
```

That one sentence becomes a decidable rule with no human in the loop and no
external service — just Python's standard library.

---

## Run it

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# One worker -- see the note below.
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

> **Run exactly one worker.** A night's state lives in the process's memory,
> so `--workers 2` sends the second event of a night to a different worker,
> which has never heard of the session and answers `UNKNOWN_SESSION`. Nights
> are isolated by `session_id`, not by process. If you need more than one
> process, put a sticky-session router in front of it.

Two endpoints, and only two (Problem Statement §5):

| Endpoint | Purpose |
|---|---|
| `GET /health` | `{"status": "ok"}`. The grader waits up to 90 s for this. |
| `POST /decide` | One event in, one response out. |

### Deploy

The service is stateless between restarts — a night's state is created by its
`SESSION_START` and thrown away when the night ends — so a night can be served
by any process, as long as **all of its events reach that same process**. The
sticky session is the router's job, not the app's.

```bash
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Behind nginx or a platform router, forward `POST /decide` to the service and
expose `GET /health` as the readiness probe.

---

## Test it

```bash
.venv/bin/python -m pytest
```

```
556 passed in 9.5s
```

The suite has two kinds of test:

- **In-process** — the app driven through `fastapi.testclient`. Fast, and
  fine for most things.
- **Live HTTP** (`tests/test_live_server.py`) — a real `uvicorn --workers 1`
  server on a free port, spoken to over real sockets with real concurrency.
  This is how the grader sees the service, so the areas where concurrency
  bites — analyst verdicts, hold capacity, out-of-order waves — are checked
  there too.

The practice night (`question0.json`, released with the problem statement) is
replayed byte-for-byte: every delivery's status and body must match exactly.
It is not in this repository, so a checkout without it skips those tests
rather than failing.

---

## How it works

### The shape of a request

Every event is one JSON object: an envelope plus the fields of its type. The
service validates strictly, in the order the problem statement grades errors
in, so the *first* thing wrong with a request is the thing that is reported.

### The pipeline

A money event runs through seven steps (Problem Statement §10.2). The order
matters, and each step can end the pipeline early:

| Step | What it does |
|---|---|
| 1 | Money coming in (`SALARY_CREDIT`, `REMITTANCE_IN`) — credited, no rules. |
| 2 | A frozen account — declined (`ACCOUNT_FROZEN`). |
| 3 | Not enough funds — declined (`INSUFFICIENT_FUNDS`). |
| 4 | The rule engine — the rules decide. |
| 5 | Hold capacity — a HOLD with no analyst capacity becomes an APPROVE (`HOLD_CAPACITY_EXCEEDED`). |
| 6 | A freezing decline — the account is frozen for the rest of the night. |
| 7 | Apply the money and store the response. |

### Out-of-order nights

A night's events do not arrive in order. The service keeps `next_expected_seq`
— the seq that is due right now — and:

- an event **ahead** of it is buffered and waits;
- the **due** event is processed at once;
- a missing seq is given up after `gap_timeout_ms` (1500 ms), so a lost event
  never stalls the night;
- a seq that was already processed is a **duplicate**: the first response is
  replayed exactly. A duplicate with a *different* payload is `409
  PAYLOAD_MISMATCH`.

A background sweeper gives up expired gaps and drains buffered events, so a
night keeps moving even when the grader stops sending.

### The rule language

The analysts' English is compiled, not interpreted at request time. The
compiler:

1. **masks quoted strings** first, so a memo like `"and or more than"` is one
   value and not a structure;
2. **extracts the outcome** wherever it sits — at the end of the sentence
   ("…, then decline it as an account takeover"), at the start ("Decline it …
   when …") or in a trailing sentence;
3. **parses groups** recursively — "both … and …", "either … or …", "all of
   these: …", "it is not the case that …";
4. **parses leaves** — a fact, an operator and a value, with the fact phrase
   on either side of the operator ("the amount is 50000 Taka or more",
   "60 minutes ago or less");
5. **assembles** the rule, with `freeze` present only when the sentence says
   to freeze and `stop` always present.

A concept the keyword table does not define reads a **missing fact** — the
rule simply does not match. It is never an error. Only a rule that cannot be
parsed at all is a `422 COMPILATION_FAILED`.

### Facts and features

A fact is a named value about the current event. There are three kinds:

- **Built-in facts** — `account.balance`, `txn.hour`, `counterparty.is_new`,
  … Each carries a qualifier saying which events it applies to ("Money-out
  events only", "TRANSFER only"); on any other event it is missing.
- **Event fields** — `event.amount`, `event.rail`, `event.customer.segment`, …
- **Features** — `f.out_count_10m`, `f.mins_since_sim_swap`, … Windows over
  the night's history.

A feature is computed from the night's history: every valid, non-duplicate
event that already reached the rule engine, whatever decision it got. A past
event counts only if it shares the feature's key (account, customer, card,
device or payee account) with the current event; the window is
`[t - W, t]` with both ends included; minutes "since" are whole minutes
rounded down. If the current event has no value at the key, the feature is
**missing**, which is not the same as a feature that counted nothing.

### Evaluation

Rules are ordered by `priority` ascending, ties broken by `id`. The last
matching rule sets the decision; a matching rule with `stop: true`
short-circuits the rest.

Every operator except `is_missing` is **false** on a missing, null or
type-mismatched fact — including `neq` and `not_in`. A `not` around it flips
that false to true. Booleans are not numbers, and strings compare exactly.

### Money

Balances are real. A hold *reserves* its amount, an analyst verdict either
releases it (FRAUD) or captures it (LEGIT), and an INTERNAL transfer credits
the receiving account only once the money is actually captured. A freeze
locks out every later money-out from that account for the rest of the night,
and cannot be undone.

---

## Layout

| File | Responsibility |
|---|---|
| `app/main.py` | The FastAPI app: `GET /health`, `POST /decide`. |
| `app/orchestrator.py` | The request flow and the decision pipeline; the only place that mutates session state. |
| `app/validation.py` | Strict validation, in the graded error order. |
| `app/ordering.py` | Out-of-order buffering, the gap timeout, seq claiming. |
| `app/session.py` | Per-night state and the session registry. |
| `app/schema.py` | The request schema: event types, required fields, enums. |
| `app/errors.py` | Error codes and their HTTP statuses. |
| `app/keywords.py` | The keyword table as data: every fact, every event field, every feature, with its English phrases. |
| `app/compiler.py` | English → condition tree. |
| `app/evaluator.py` | Strict condition evaluation. |
| `app/features.py` | Fact and feature computation over the night's history. |
| `app/rule_engine.py` | The façade the orchestrator talks to. |

## Tests

| File | Covers |
|---|---|
| `tests/test_live_server.py` | End-to-end over real HTTP against `uvicorn --workers 1`. |
| `tests/test_validation.py` | The request schema and the graded error order. |
| `tests/test_pipeline.py` | The seven pipeline steps. |
| `tests/test_ordering.py` | Out-of-order delivery and the gap timeout. |
| `tests/test_idempotency.py` | Duplicate delivery and payload mismatch. |
| `tests/test_concurrency.py`, `tests/test_race_conditions.py` | The rush hour. |
| `tests/test_compiler.py`, `tests/test_compiler_golden.py` | English → condition tree. |
| `tests/test_evaluator.py` | The strict leaf rules. |
| `tests/test_rule_engine.py` | Rule ordering and verdict accumulation. |
| `tests/test_features.py` | Every feature in the keyword table, and the built-in facts. |
| `tests/test_holds.py` | Hold capacity and analyst verdicts. |
| `tests/test_freeze.py` | The freeze flow. |
| `tests/test_night0.py` | The practice night, byte for byte. |
| `tests/test_compilation_failure.py` | The `422 COMPILATION_FAILED` path. |

---

## Design notes

**No external dependencies at runtime.** The rule compiler, the evaluator and
the feature engine are pure Python and the standard library. There is no API
key, no network call and no model in the decision path, so the service cannot
fail because a third party is slow or down. `requirements.txt` carries only
FastAPI, uvicorn and pydantic for the service itself; httpx and pytest are
for the tests.

**Compiled rules are cached by their text.** The same sentence appears across
rulesets, and compilation happens inside the grader's 8-second per-request
budget. The R-2 ruleset compiles in about 8 ms cold and in microseconds
cached.

**The session lock is never held while sleeping.** Every state change happens
under the night's lock, but waiting for a missing seq releases it first — a
slow event must never stall the rest of the night or blow the grader's
request timeout.

**A claim makes a seq exactly-once.** A seq is claimed under the lock before
the money pipeline runs. A concurrent duplicate finds the claim, waits for the
owner and replays its answer, so the money moves once even under a burst.

---

## AI coding assistants

This project was built with AI coding assistance:

- **Puku CLI** — the primary assistant: architecture, the rule compiler and
  evaluator, the feature engine, the test suite, and the end-to-end
  verification against a live uvicorn server.
- **Gemini** — used as a second pair of eyes for code review, refactoring
  suggestions, and cross-checking the implementation against the Problem
  Statement and the Rule Language.
