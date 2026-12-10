"""The English rule compiler (Rule Language §1).

Turns one piece of English -- a rule's ``text`` -- into the exact rule the language
defines::

    { "id": string,
      "when": condition,
      "then": { "decision": decision, "reason": reason, "freeze": boolean },
      "stop": boolean }

The pipeline
------------
1. **Mask the quoted strings.** A memo like ``"and or more than"`` must not be read
   as group structure, so every double-quoted span is replaced by a placeholder before
   anything else happens. The literal is restored only when it becomes a value, so its
   case, spacing and Bangla survive exactly.
2. **Normalise** for matching: lowercase, straight quotes, collapsed whitespace.
3. **Extract the outcome**, wherever it sits -- at the end ("If ..., then decline it
   as an account takeover"), at the start ("Decline it as an account takeover when
   ..."), or in a trailing sentence ("Once that matches, don't check any further
   rules.").
4. **Parse the condition** into a tree of ``all`` / ``any`` / ``not`` / leaves.
5. **Resolve each leaf's fact** to a keyword of the table (Rule Language §2).

Two rules the compiler never breaks:

* A concept the table does not define becomes a **missing fact**, not an error. The
  leaf is then false at evaluation time (Rule Language §1.6 item 5).
* The compiler is **deterministic** -- same text in, same tree out, every time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Final

from . import keywords

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class CompilationError(Exception):
    """A rule's English could not be turned into a rule (Rule Language §1.8).

    Raised only for a rule that genuinely has no condition and no outcome -- an
    empty text, say. A rule that merely mentions something outside the keyword
    table compiles fine; its unknown fact is simply missing.
    """


# ---------------------------------------------------------------------------
# Masking
# ---------------------------------------------------------------------------

#: The placeholder a masked quoted string becomes. It cannot occur in a rule text.
_MASK_PREFIX: Final[str] = "\x00q"
_MASK_SUFFIX: Final[str] = "\x00"


@dataclass
class Masked:
    """A rule text with its quoted strings masked out."""

    text: str
    #: Placeholder -> the literal that was there.
    literals: dict[str, str] = field(default_factory=dict)

    def restore(self, placeholder: str) -> str:
        """The literal a placeholder stands for."""
        return self.literals.get(placeholder, placeholder)


def mask_quoted(text: str) -> Masked:
    """Replace every double-quoted span with a placeholder.

    Both straight quotes (``"..."``) and the curly quotes the PDFs use (``"..."``)
    are handled. The masked text is what the parser sees, so a quoted ``"and"`` can
    never be mistaken for a conjunction.
    """
    literals: dict[str, str] = {}
    out: list[str] = []
    index = 0
    counter = 0

    while index < len(text):
        char = text[index]
        if char in ('"', "\u201c"):
            closing = '"' if char == '"' else "\u201d"
            end = text.find(closing, index + 1)
            if end == -1:
                # An unmatched quote is not a quoted span; keep it as-is.
                out.append(char)
                index += 1
                continue
            literal = text[index + 1 : end]
            placeholder = f"{_MASK_PREFIX}{counter}{_MASK_SUFFIX}"
            literals[placeholder] = literal
            out.append(placeholder)
            counter += 1
            index = end + 1
            continue
        out.append(char)
        index += 1

    return Masked(text="".join(out), literals=literals)


def normalise(text: str) -> str:
    """Normalise a rule text for matching.

    Lowercase, straight quotes, collapsed whitespace. The Bangla and the case of a
    *literal* are not touched here -- only the masked scaffolding around them is.
    """
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = text.lower()
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------------------
# Outcome extraction
# ---------------------------------------------------------------------------


@dataclass
class Outcome:
    """The outcome a rule text says: its decision, reason, freeze and stop."""

    decision: str
    reason: str
    freeze: bool = False
    stop: bool = False


def _find_first(text: str, patterns: tuple[str, ...]) -> tuple[int, int, str] | None:
    """The earliest match of any pattern, as (start, end, matched text)."""
    best: tuple[int, int, str] | None = None
    for pattern in patterns:
        match = re.search(pattern, text)
        if match is None:
            continue
        if best is None or match.start() < best[0]:
            best = (match.start(), match.end(), match.group(0))
    return best


def extract_outcome(text: str) -> tuple[Outcome, str]:
    """Split the outcome out of the rule text.

    Returns the outcome and the remaining text (the condition). The outcome may
    appear before the condition, after it, or in a trailing sentence.
    """
    found = _find_first(text, keywords.DECISION_WORDS["APPROVE"])
    decision: str | None = None
    spans: list[tuple[int, int]] = []

    # The decision verbs are looked up in a fixed order so the same text always
    # compiles the same way.
    for name in ("DECLINE", "HOLD", "APPROVE"):
        hit = _find_first(text, keywords.DECISION_WORDS[name])
        if hit is not None:
            decision = name
            spans.append((hit[0], hit[1]))
            break

    reason = "NONE"
    for name, patterns in keywords.REASON_WORDS.items():
        hit = _find_first(text, patterns)
        if hit is not None:
            reason = name
            spans.append((hit[0], hit[1]))
            break

    freeze = False
    hit = _find_first(text, keywords.FREEZE_WORDS)
    if hit is not None:
        freeze = True
        spans.append((hit[0], hit[1]))

    stop = False
    hit = _find_first(text, keywords.STOP_TRUE_WORDS)
    if hit is not None:
        stop = True
        spans.append((hit[0], hit[1]))
    else:
        hit = _find_first(text, keywords.STOP_FALSE_WORDS)
        if hit is not None:
            stop = False
            spans.append((hit[0], hit[1]))

    if decision is None:
        raise CompilationError("the text says no decision")

    # Cut the outcome phrases out of the text; what is left is the condition.
    spans.sort()
    remaining: list[str] = []
    cursor = 0
    for start, end in spans:
        if start < cursor:
            continue
        remaining.append(text[cursor:start])
        cursor = end
    remaining.append(text[cursor:])
    rest = " ".join(part.strip() for part in remaining if part.strip())

    # The connectives that introduce the outcome carry no meaning of their own
    # (Rule Language §1.7 "Nothing extra"): "then", "when", "and once that matches".
    rest = re.sub(r"\bonce that matches\b", " ", rest)
    rest = re.sub(r"\bthen\b", " ", rest)
    rest = re.sub(r"\bwhen\b", " ", rest)
    rest = re.sub(r"\bonce that\b", " ", rest)
    # The commas that surrounded the removed phrases are left behind; a run of them
    # is just the seams of the sentence.
    rest = re.sub(r"(?:,\s*){2,}", ", ", rest)
    rest = re.sub(r"\s*,\s*(?=[,.;])", " ", rest)
    rest = rest.strip(" ,.;:")

    outcome = Outcome(decision=decision, reason=reason, freeze=freeze, stop=stop)
    return outcome, rest


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------

#: The operator phrases the desk uses (Rule Language §1.7 "Boundaries", "Not and
#: missing", "Lists"). Each entry is (regex, operator, value-group-name).
OPERATOR_PATTERNS: Final[tuple[tuple[str, str], ...]] = (
    (r"contains any of these, ignoring case", "contains_any"),
    (r"is none of", "not_in"),
    (r"is one of", "in"),
    (r"is not equal to", "neq"),
    (r"is something other than", "neq"),
    (r"is equal to", "eq"),
    (r"equals", "eq"),
    (r"is missing or null", "is_missing"),
    (r"no more than", "lte"),
    (r"at least", "gte"),
    (r"or less", "lte"),
    (r"or more", "gte"),
    (r"more than", "gt"),
    (r"less than", "lt"),
)


@dataclass
class OperatorMatch:
    """An operator phrase found in a leaf."""

    op: str
    start: int
    end: int
    #: The numeric operand, when the operator carries one.
    number: int | None = None
    #: The list operand, for ``in`` / ``not_in`` / ``contains_any``.
    values: list[Any] = field(default_factory=list)


#: How far from an operator phrase we look for its number.
_NUMBER_WINDOW: Final[int] = 48


def _number_after(text: str, end: int) -> int | None:
    """The number that follows an operator phrase: "at least 50000"."""
    tail = text[end : end + _NUMBER_WINDOW]
    match = re.search(r"-?\d+", tail)
    if match is None:
        return None
    return int(match.group(0))


def _number_before(text: str, start: int) -> int | None:
    """The number that precedes an operator phrase: "60 minutes ago or less".

    The number may be separated from the phrase by unit words ("minutes ago", "Taka"),
    so the search walks back over the words that may sit between them. Only unit-ish
    words may sit in between, so the number found is the one that belongs to this
    phrase and not to an earlier part of the leaf.
    """
    head = text[max(0, start - _NUMBER_WINDOW) : start]
    # The number is the last one before the phrase, with only unit words between.
    match = re.search(
        r"(-?\d+)\s*(?:[a-z]+\s*){0,3}$",
        head,
    )
    if match is None:
        return None
    return int(match.group(1))


def _find_operator(text: str) -> OperatorMatch | None:
    """The operator phrase in ``text``, if there is one.

    The **earliest** match wins, so an operator phrase inside a fact phrase cannot
    steal the leaf's real operator.
    """
    best: OperatorMatch | None = None
    for pattern, op in OPERATOR_PATTERNS:
        match = re.search(pattern, text)
        if match is None:
            continue
        if best is not None and match.start() >= best.start:
            continue

        found = OperatorMatch(op=op, start=match.start(), end=match.end())

        if op in ("gte", "lte"):
            # "at least X" and "no more than X" carry the number after the phrase;
            # "X or more" and "X or less" carry it before.
            if match.group(0).strip() in ("or more", "or less"):
                number = _number_before(text, match.start())
            else:
                number = _number_after(text, match.end())
                if number is None:
                    number = _number_before(text, match.start())
            if number is None:
                continue
            found.number = number
        elif op in ("gt", "lt"):
            # "more than X" and "less than X" carry the number after the phrase.
            number = _number_after(text, match.end())
            if number is None:
                number = _number_before(text, match.start())
            if number is None:
                continue
            found.number = number
        elif op in ("in", "not_in", "contains_any"):
            values, end = _read_list(text, match.end())
            if values is None:
                continue
            found.values = values
            found.end = end

        best = found

    return best


def _read_list(text: str, start: int) -> tuple[list[Any] | None, int]:
    """Read a comma-separated list of values that starts at ``start``.

    The list holds quoted strings, numbers, or bare words that are known enum
    values. An empty list ("one of an empty list of values") reads as ``[]``.

    The list may be introduced by "these" and a colon ("is one of these: ..."),
    which carry no meaning of their own.
    """
    cursor = start

    # Skip the words that introduce the list. The desk says "is one of these: ...";
    # a comma may sit where the colon would.
    while True:
        rest = text[cursor:]
        stripped = rest.lstrip()
        cursor += len(rest) - len(stripped)
        if not stripped:
            break
        if stripped.startswith("an empty list"):
            return [], cursor
        match = re.match(r"(?:these|those)\b\s*[:;,]?", stripped)
        if match is None:
            break
        cursor += match.end()

    # A colon or a comma on its own.
    rest = text[cursor:]
    stripped = rest.lstrip()
    cursor += len(rest) - len(stripped)
    if stripped.startswith(":") or stripped.startswith(","):
        cursor += 1

    values: list[Any] = []
    while True:
        rest = text[cursor:]
        stripped = rest.lstrip()
        if not stripped:
            break
        lead = len(rest) - len(stripped)
        cursor += lead

        char = stripped[0]
        if char == "\x00":
            # A masked literal. The placeholder is "\x00q<n>\x00", so the closing
            # marker has to be looked for *after* the opening one.
            end_marker = stripped.find(_MASK_SUFFIX, len(_MASK_PREFIX))
            if end_marker == -1:
                break
            placeholder = stripped[: end_marker + len(_MASK_SUFFIX)]
            values.append(placeholder)
            cursor += len(placeholder)
        elif char in ('"', "\u201c"):
            closing = '"' if char == '"' else "\u201d"
            end = stripped.find(closing, 1)
            if end == -1:
                break
            values.append(stripped[1:end])
            cursor += end + 1
        elif char == "-" or char.isdigit():
            match = re.match(r"-?\d+", stripped)
            if match is None:
                break
            values.append(int(match.group(0)))
            cursor += len(match.group(0))
        elif char.isalpha():
            match = re.match(r"[a-z0-9+#-]+", stripped)
            if match is None:
                break
            word = match.group(0)
            if word not in _BARE_ENUM_VALUES:
                break
            values.append(word)
            cursor += len(word)
        else:
            break

        rest = text[cursor:]
        stripped = rest.lstrip()
        lead = len(rest) - len(stripped)
        cursor += lead
        if stripped.startswith(","):
            cursor += 1
            continue
        break

    if not values:
        return None, cursor
    return values, cursor


#: The bare words a value list may use without quotes (Rule Language §1.7 "Published
#: enum values").
_BARE_ENUM_VALUES: Final[frozenset[str]] = frozenset(
    list(keywords.RAIL_WORDS)
    + list(keywords.SEGMENT_WORDS)
    + list(keywords.AGE_BAND_WORDS)
    + list(keywords.ENTRY_MODE_WORDS)
    + list(keywords.VERDICT_WORDS)
)


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

_NUMBER_RE: Final[str] = r"-?\d+"


def _read_value(text: str, op: str, masked: Masked, values: list[Any]) -> Any:
    """The value a leaf compares against.

    ``values`` is the list an ``in`` / ``not_in`` / ``contains_any`` operator carries;
    for every other operator the value is read from the text.
    """
    if op in ("in", "not_in", "contains_any"):
        return [_unmask_value(v, masked) for v in values]

    if op == "is_missing":
        return None

    # "the number 1" -- an explicit type override.
    override = re.search(r"the number\s+(-?\d+)", text)
    if override is not None:
        return int(override.group(1))

    # "the string "7000"" -- an explicit type override. The literal is masked, so the
    # placeholder stands where the quoted text was.
    string_override = re.search(r"the string\s+(\x00q\d+\x00)", text)
    if string_override is not None:
        return masked.restore(string_override.group(1))

    if op == "eq":
        # A bare true / false.
        if re.search(r"\btrue\b", text):
            return True
        if re.search(r"\bfalse\b", text):
            return False
        if re.search(r"\bnull\b", text):
            return None

    # A quoted literal anywhere in the leaf.
    literal = re.search(r"(\x00q\d+\x00)", text)
    if literal is not None:
        return masked.restore(literal.group(1))

    # A published enum value said in plain words.
    for name, phrase in keywords.RAIL_WORDS.items():
        if phrase in text:
            return name
    for name, phrase in keywords.SEGMENT_WORDS.items():
        if phrase in text:
            return name
    for name, phrase in keywords.AGE_BAND_WORDS.items():
        if phrase in text:
            return name
    for name, phrase in keywords.ENTRY_MODE_WORDS.items():
        if phrase in text:
            return name
    for name, phrase in keywords.VERDICT_WORDS.items():
        if phrase in text:
            return name

    # A number.
    number = re.search(_NUMBER_RE, text)
    if number is not None:
        return int(number.group(0))

    return None


def _unmask_value(value: Any, masked: Masked) -> Any:
    """Restore a masked literal inside a value list."""
    if isinstance(value, str) and value.startswith(_MASK_PREFIX):
        return masked.restore(value)
    return value


# ---------------------------------------------------------------------------
# Group markers
# ---------------------------------------------------------------------------

#: The group markers the desk uses (Rule Language §1.7 "Grouping"), and the node each
#: one means.
#:
#: A marker that ends in a colon ("all of these: ...") introduces a **comma** list; a
#: marker that is a word ("both ... and ...", "either ... or ...") introduces a list
#: separated by that word.
_ALL_MARKERS: Final[tuple[tuple[str, str], ...]] = (
    # "both A and B" is a group; "on top of both of those" is filler, so the marker
    # must not be followed by "of those".
    (r"both (?!of those\b)", "and"),
    # The desk says "all of these: ..."; a short word may sit between "these" and
    # the colon ("all of these hold: ...").
    (r"all of these(?:\s+\w+)?:", ","),
    (r"all of an empty list of conditions are met, which is always true", ","),
    (r"the following are all true:", ","),
)
_ANY_MARKERS: Final[tuple[tuple[str, str], ...]] = (
    (r"either ", "or"),
    (r"any one of these(?:\s+\w+)?:", ","),
    (r"any of these(?:\s+\w+)?:", ","),
    (r"one of these is true:", ","),
    (r"at least one of these(?:\s+\w+)?:", ","),
)
_NOT_MARKERS: Final[tuple[str, ...]] = (
    r"it is not the case that",
    r"it's not the case that",
    r"it is not true that",
)

#: A spoken list ("three things come together:", "two things:").
_SPOKEN_LIST_RE: Final[str] = (
    r"(?:two|three|four|five|six|seven|eight|nine|ten) things(?: come together)?:"
)


@dataclass
class _Group:
    """A group marker found in the condition text."""

    kind: str  # "all" | "any" | "not"
    start: int
    end: int
    #: The separator that splits the group's children.
    separator: str  # "and" | "or" | ","


def _find_group_markers(text: str) -> list[_Group]:
    """Every group marker in the condition text, in order."""
    markers: list[_Group] = []

    for pattern, separator in _ALL_MARKERS:
        match = re.search(pattern, text)
        if match is not None:
            markers.append(
                _Group(
                    kind="all",
                    start=match.start(),
                    end=match.end(),
                    separator=separator,
                )
            )
            break

    for pattern, separator in _ANY_MARKERS:
        match = re.search(pattern, text)
        if match is not None:
            markers.append(
                _Group(
                    kind="any",
                    start=match.start(),
                    end=match.end(),
                    separator=separator,
                )
            )
            break

    for pattern in _NOT_MARKERS:
        match = re.search(pattern, text)
        if match is not None:
            markers.append(
                _Group(kind="not", start=match.start(), end=match.end(), separator="and")
            )
            break

    spoken = re.search(_SPOKEN_LIST_RE, text)
    if spoken is not None:
        markers.append(
            _Group(kind="all", start=spoken.start(), end=spoken.end(), separator=",")
        )

    markers.sort(key=lambda m: m.start)
    return markers


# ---------------------------------------------------------------------------
# Condition parsing
# ---------------------------------------------------------------------------


def _split_top_level(text: str, separator: str) -> list[str]:
    """Split ``text`` on ``separator`` at the top level only.

    Parentheses are tracked so the "or" inside "(a transfer, MFS cash-out, card
    payment or bill payment)" is not a split point -- that parenthetical names event
    types, it is not a group.

    A spoken list separates its items with **commas** ("three things come together:
    A, B, and C"), while "both A and B" and "either A or B" separate with a word.
    Splitting on commas as well is safe for the word separators, because the desk
    never puts a comma between "A" and "and B" without also listing more items.
    """
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    index = 0
    token = f" {separator} "

    while index < len(text):
        char = text[index]
        if char in "([":
            depth += 1
        elif char in ")]":
            depth = max(0, depth - 1)

        if depth == 0:
            if text.startswith(token, index):
                # "or more" and "or less" are comparison phrases, not the separator
                # of an "either ... or ..." group. Only the "or" that *begins* such
                # a phrase is skipped -- "50000 Taka or more or the account ..." has
                # two "or"s, and the second one is the real separator.
                following = text[index + len(token) :]
                is_boundary = True
                if separator == "or" and following.startswith(("more", "less")):
                    is_boundary = False
                if is_boundary:
                    parts.append("".join(current).strip())
                    current = []
                    index += len(token)
                    continue
            # A comma separates the items of a list. The "and" that may follow it
            # ("A, B, and C") belongs to the item that follows, so it is stripped
            # off rather than allowed to make the comma a non-split.
            if char == ",":
                parts.append("".join(current).strip())
                current = []
                index += 1
                continue

        current.append(char)
        index += 1

    parts.append("".join(current).strip())
    # A trailing separator with nothing after it ("..., and") is not an item.
    while parts and (not parts[-1] or parts[-1] in ("and", "or", ",")):
        parts.pop()
    parts = [part for part in parts if part]
    # The "and" that joins the last item of a list belongs to that item
    # ("A, B, and C" is a list of three, not of two plus a stray "and").
    if len(parts) > 1:
        parts = [parts[0]] + [
            re.sub(r"^(?:and|or|then)\s+", "", part, count=1) for part in parts[1:]
        ]
    return parts


def _strip_leading_filler(text: str) -> str:
    """Remove the connectives that introduce a condition.

    "if", "then", "when", "on top of both of those", "once that matches" and friends
    carry no meaning (Rule Language §1.7 "Nothing extra").
    """
    result = text.strip()
    fillers = (
        r"^if\s+",
        r"^then\s+",
        r"^when\s+",
        r"^on top of both of those,?\s*",
        r"^once that matches,?\s*",
        r"^that\s+",
        r"^which\s+",
        r"^and\s+",
        r"^or\s+",
        r"^,\s*",
    )
    changed = True
    while changed:
        changed = False
        for filler in fillers:
            new = re.sub(filler, "", result)
            if new != result:
                result = new.strip()
                changed = True
    return result


def _looks_like_condition(text: str) -> bool:
    """Does this fragment read as a condition of its own?

    Used to tell a genuine list of conditions ("A, and B") from a single condition
    that happens to contain the word "and" ("1 or more outgoing payments and the
    amount is ..."). A fragment is a condition when it names a fact of the table and
    carries a comparison, or when it names a fact and a group of its own.
    """
    text = text.strip()
    if not text:
        return False

    operator = _find_operator(text)
    residual = text
    if operator is not None:
        residual = (text[: operator.start] + " " + text[operator.end :]).strip()

    if _resolve_fact(residual) is not None:
        return True

    # A group of its own ("either A or B") is a condition too.
    return bool(_find_group_markers(text))


def _parse_condition(text: str, masked: Masked) -> dict[str, Any]:
    """Parse a condition into a tree.

    The structure is found from the outside in. A group marker that opens the text --
    "both ...", "either ...", "all of these:", "three things come together:" --
    makes that group the outermost node. A marker that sits *inside* the text belongs
    to one of the children, not to the whole condition.

    A text with no opening marker is a bare list of conditions, which is an "all".
    """
    text = _strip_leading_filler(text)
    marker = _opening_marker(text)

    if marker is None:
        # No group marker opens the text. A bare list of conditions is an "all" --
        # the desk never says a bare "A and B or C", so a list of conditions joined
        # by commas or "and" means all of them must hold.
        #
        # Commas separate list items; the word "and" only does so when it sits
        # between two conditions that each read on their own. "SIM was swapped 60
        # minutes ago or less, and it's a transfer to a payee ..." is a list of two;
        # "... 1 or more outgoing payments ... and the amount is ..." is one leaf
        # with two clauses.
        children = _split_top_level(text, "and")
        children = [c for c in children if c]
        if len(children) > 1 and all(_looks_like_condition(c) for c in children):
            return {"all": [_parse_condition(c, masked) for c in children]}
        return _parse_leaf(text, masked)

    body = text[marker.end :].strip()

    if marker.kind == "not":
        # "it is not the case that ..." covers the whole group it is said over.
        inner = _parse_condition(body, masked)
        return {"not": inner}

    # "both A and B" leaves a trailing "and" before the second child.
    if body.startswith("and "):
        body = body[4:].strip()
    elif body.startswith("or "):
        body = body[3:].strip()

    children = _split_top_level(body, marker.separator)
    if len(children) == 1:
        # The separator did not split anything -- a single child.
        return _parse_condition(children[0], masked)

    # "either A or B, and C" is really "(either A or B) and C": the group is one
    # item of a comma list, not the whole condition. That shows up as a child that
    # still holds a comma list of its own, so the comma list is the outer structure.
    #
    # The split is made on the text *including* the marker, so that each item is
    # parsed with its own marker still attached.
    if marker.separator != ",":
        outer = _split_top_level(text, ",")
        if len(outer) > 1 and all(_looks_like_condition(c) for c in outer):
            return {"all": [_parse_condition(c, masked) for c in outer]}

    parsed = [_parse_condition(child, masked) for child in children]
    node: dict[str, Any] = {marker.kind: parsed}
    return node


def _opening_marker(text: str) -> _Group | None:
    """The group marker that opens the text, if there is one.

    A marker counts as opening only when it comes before any of the text's content,
    which is what tells "either A or B" (opens the condition) from a bare list whose
    last item happens to contain "either A or B" (a child of the list).

    The filler that introduces a condition ("on top of both of those", "if", "then")
    is allowed in front of the marker, so it is stripped first.
    """
    prefix = _strip_leading_filler(text)
    offset = text.find(prefix) if prefix else 0
    if offset < 0:
        offset = 0

    for marker in _find_group_markers(text):
        if marker.start <= offset:
            return marker
    return None


def _parse_leaf(text: str, masked: Masked) -> dict[str, Any]:
    """Parse one leaf into ``{fact, op, value}``.

    The fact phrase may sit before or after the operator phrase, so the operator is
    found first, removed, and the fact is then matched against what is left. If the
    fact cannot be resolved it becomes a missing fact -- which is false at evaluation
    time, and never a compilation error.
    """
    text = text.strip()
    if not text:
        return {"fact": "", "op": "eq", "value": None}

    operator = _find_operator(text)

    if operator is None:
        # No operator phrase: the fact's own type implies "eq".
        fact = _resolve_fact(text)
        op = "eq"
        value = _read_value(text, op, masked, [])
        if fact is None:
            return {"fact": "", "op": op, "value": value}
        if fact.type == keywords.TYPE_BOOL and value is None:
            value = _read_bool(text)
        return {"fact": fact.keyword, "op": op, "value": value}

    residual = (text[: operator.start] + " " + text[operator.end :]).strip()
    fact = _resolve_fact(residual) or _resolve_fact(text)

    if fact is None:
        return {"fact": "", "op": operator.op, "value": _read_value(text, operator.op, masked, operator.values)}

    if operator.op == "eq" and fact.type == keywords.TYPE_BOOL and operator.number is None:
        # An explicit type override ("the number 1") says what the value is, so
        # it wins over the type the fact would otherwise imply.
        if _has_type_override(text):
            value: Any = _read_value(residual if residual else text, operator.op, masked, [])
        else:
            value = _read_bool(residual if residual else text)
    elif operator.op == "eq" and fact.type == keywords.TYPE_STR:
        value = _read_value(residual if residual else text, operator.op, masked, operator.values)
    elif operator.op in ("in", "not_in", "contains_any"):
        value = [_unmask_value(v, masked) for v in operator.values]
    elif operator.op == "is_missing":
        value = None
    elif operator.number is not None:
        value = operator.number
    else:
        value = _read_value(residual if residual else text, operator.op, masked, [])

    return {"fact": fact.keyword, "op": operator.op, "value": value}


def _has_type_override(text: str) -> bool:
    """Does the text name the type of its value outright?

    Rule Language §1.7 "Types": "the number 1" and "the string "7000"" say what
    the value is, so they win over the type the fact would otherwise imply.
    """
    return bool(
        re.search(r"\bthe number\s+-?\d+", text)
        or re.search(r"\bthe string\s+\x00q\d+\x00", text)
    )


def _read_bool(text: str) -> bool:
    """A boolean value said in words.

    Only a negation of the *fact itself* counts ("the payee is not new"). Words like
    "never" that belong to the fact's phrase ("a payee they have **never** paid
    before") describe the positive fact, so they are looked for next to the operator
    rather than anywhere in the leaf.
    """
    # The negation has to sit right before the verb ("is not", "was not", "does not").
    if re.search(r"\b(?:is|was|are|were|does|did|has|have)\s+not\b", text):
        return False
    if re.search(r"\bfalse\b", text):
        return False
    return True


def _resolve_fact(text: str) -> keywords.Resolution | None:
    """Resolve a fact phrase to a keyword of the table."""
    if not text.strip():
        return None
    return keywords.resolve_fact(text)


# ---------------------------------------------------------------------------
# Required facts
# ---------------------------------------------------------------------------


def collect_required_facts(condition: dict[str, Any]) -> set[str]:
    """The built-in facts and features a condition reads.

    ``event.*`` fields are **not** included: they are read from the event itself, not
    computed by the service (Rule Language §8.2: "Do not echo event.* fields").
    """
    found: set[str] = set()
    if "fact" in condition:
        name = condition["fact"]
        if name and not name.startswith("event."):
            found.add(name)
        return found
    if "all" in condition:
        for child in condition["all"]:
            found |= collect_required_facts(child)
    if "any" in condition:
        for child in condition["any"]:
            found |= collect_required_facts(child)
    if "not" in condition:
        found |= collect_required_facts(condition["not"])
    return found


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


@dataclass
class CompiledRule:
    """One compiled rule (Rule Language §1.1)."""

    id: str
    priority: int
    enabled: bool
    when: dict[str, Any]
    then: dict[str, Any]
    stop: bool
    #: The built-in facts and features this rule reads.
    required_facts: frozenset[str] = frozenset()

    def to_dict(self) -> dict[str, Any]:
        """The rule in the language of Rule Language §1.1."""
        return {
            "id": self.id,
            "when": self.when,
            "then": dict(self.then),
            "stop": self.stop,
        }

    def __getitem__(self, key: str) -> Any:
        """Read a field by name, so a compiled rule behaves like its dict form."""
        try:
            return getattr(self, key)
        except AttributeError:
            raise KeyError(key) from None

    def get(self, key: str, default: Any = None) -> Any:
        """Read a field by name, with a default."""
        return getattr(self, key, default)


#: Compiled rules are cached by their text: the same text always compiles to the
#: same rule, and the desk repeats rules across rulesets.
_CACHE: dict[str, tuple[dict[str, Any], frozenset[str], Outcome]] = {}


def compile_rule(
    rule_id: str,
    priority: int,
    enabled: bool,
    text: str,
) -> CompiledRule:
    """Compile one rule's English into a rule.

    Raises ``CompilationError`` when the text has no condition and no outcome -- an
    empty text, say. A text that merely mentions something outside the keyword table
    compiles fine; its unknown fact is missing.
    """
    if not text or not text.strip():
        raise CompilationError(f"rule {rule_id} has no text")

    cached = _CACHE.get(text)
    if cached is None:
        cached = _compile_text(text)
        _CACHE[text] = cached
    condition, required, outcome = cached

    then: dict[str, Any] = {"decision": outcome.decision, "reason": outcome.reason}
    if outcome.freeze:
        then["freeze"] = True

    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=condition,
        then=then,
        stop=outcome.stop,
        required_facts=required,
    )


def _compile_text(text: str) -> tuple[dict[str, Any], frozenset[str], Outcome]:
    """Compile a text into its condition tree, its required facts and its outcome."""
    masked = mask_quoted(text)
    normalised = normalise(masked.text)
    outcome, condition_text = extract_outcome(normalised)
    condition = _parse_condition(condition_text, masked)
    return condition, frozenset(collect_required_facts(condition)), outcome


def clear_cache() -> None:
    """Empty the compiled-rule cache (used by tests)."""
    _CACHE.clear()
