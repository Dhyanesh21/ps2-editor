"""Deterministic time-expression parser for the PS2 editing engine (decision D27).

Turns phrases like "80 seconds", "a minute twenty", "the last 10 seconds",
"from 1:00 to 1:30", "at 5:00 in the original" into structured spans.
No LLM, no clock, no randomness: same text in, same answer out.

A span is (start, end) in milliseconds plus:
  anchor  "start" -> numbers count from the beginning of the video
          "end"   -> numbers count back from the end ("the last 10 seconds")
  basis   "current" (default, D01) or "original" (only if the user says so)
  kind    "point" (at 5:00) or "range"
Turning "end"-anchored spans into real times needs the current length,
which the engine supplies later; this module never needs to know it.
"""

from __future__ import annotations

import re
from decimal import Decimal
from fractions import Fraction

from app.engine.models import Span

ONES = {
    "zero": 0,
    "one": 1,
    "a": 1,
    "an": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}
TENS = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
UNIT_MS = {"h": 3_600_000, "m": 60_000, "s": 1_000}
UNIT_WORDS = {
    "hour": "h",
    "hours": "h",
    "hr": "h",
    "hrs": "h",
    "h": "h",
    "minute": "m",
    "minutes": "m",
    "min": "m",
    "mins": "m",
    "m": "m",
    "second": "s",
    "seconds": "s",
    "sec": "s",
    "secs": "s",
    "s": "s",
}


class TimeParseError(ValueError):
    pass


def _plus_half(number: str) -> str:
    """'1' -> '1.5', '2.5' -> '3.0'. Decimal, so no float noise."""
    return f"{Decimal(number) + Decimal('0.5'):f}"


def _half_up(value: Fraction) -> int:
    """floor(value + 1/2) with integers only (Python's round() would go to the even neighbour)."""
    return (2 * value.numerator + value.denominator) // (2 * value.denominator)


def _words_to_numbers(text: str) -> str:
    """'a minute and a half' -> '1 minute and 0.5'; 'one hundred twenty' -> '120'."""
    # clock times like 1:00 or 1:01:05 stay one token
    tokens = re.findall(r"\d+(?::\d{2}){1,2}(?:\.\d+)?|\d+(?:\.\d+)?|[a-z]+|[^\sa-z\d]", text)
    out, i = [], 0
    while i < len(tokens):
        t = tokens[i]
        if t in TENS or t in ONES:
            # "a"/"an" only mean 1 when directly followed by a unit word ("a minute")
            if t in ("a", "an") and (i + 1 >= len(tokens) or tokens[i + 1] not in UNIT_WORDS):
                out.append(t)
                i += 1
                continue
            val = TENS.get(t, ONES.get(t))
            j = i + 1
            if (
                t in TENS
                and j < len(tokens)
                and tokens[j] in ONES
                and tokens[j] not in ("a", "an", "zero")
            ):
                val += ONES[tokens[j]]
                j += 1  # "twenty five"
            if j < len(tokens) and tokens[j] == "hundred":
                val *= 100
                j += 1  # "one hundred"
                if j < len(tokens) and tokens[j] in TENS:
                    val += TENS[tokens[j]]
                    j += 1
                if j < len(tokens) and tokens[j] in ONES and tokens[j] not in ("a", "an"):
                    val += ONES[tokens[j]]
                    j += 1
            out.append(str(val))
            i = j
            continue
        out.append("0.5" if t == "half" else t)
        i += 1
    text = " ".join(out)
    # "1 minute and a 0.5" -> "1.5 minutes";  "2 and a 0.5 minutes" -> "2.5 minutes"
    text = re.sub(
        r"(\d+(?:\.\d+)?) (hours?|minutes?|seconds?) and a 0\.5\b",
        lambda m: f"{_plus_half(m.group(1))} {m.group(2)}",
        text,
    )
    text = re.sub(
        r"(\d+(?:\.\d+)?) and a 0\.5 (hours?|minutes?|seconds?)\b",
        lambda m: f"{_plus_half(m.group(1))} {m.group(2)}",
        text,
    )
    text = re.sub(
        r"\b(?:a|an) 0\.5 (hours?|minutes?|seconds?)\b|\b0\.5 an? (hour|minute)\b",
        lambda m: f"0.5 {m.group(1) or m.group(2)}",
        text,
    )
    return text


CLOCK = r"(?:\d+:\d{2}(?::\d{2})?(?:\.\d+)?)"
UNIT_GROUP = r"(?:\d+(?:\.\d+)?\s*(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b(?:\s*(?:and\s*)?\d+(?:\.\d+)?(?:\s*(?:seconds?|secs?|s)\b)?)*)"
DUR = rf"(?:{CLOCK}|{UNIT_GROUP}|\d+(?:\.\d+)?)"


def _dur_ms(expr: str, bare_unit: str = "s") -> int:
    expr = expr.strip()
    if re.fullmatch(CLOCK, expr):
        parts = [Fraction(p) for p in expr.split(":")]
        secs = parts[-1] + parts[-2] * 60 + (parts[-3] * 3600 if len(parts) == 3 else 0)
        return _half_up(secs * 1000)
    pieces = re.findall(r"(\d+(?:\.\d+)?)\s*([a-z]*)", expr)
    total, last_unit = Fraction(0), None
    for num, unit in pieces:
        u = UNIT_WORDS.get(unit)
        if u is None:
            # bare number after "minute" means seconds ("a minute twenty"); otherwise default unit
            u = "s" if last_unit in ("m", "h") else (last_unit or bare_unit)
        total += Fraction(num) * UNIT_MS[u]
        last_unit = u
    if not pieces:
        raise TimeParseError(f"not a duration: {expr!r}")
    return _half_up(total)


def parse(text: str) -> list[Span]:
    """Return every time span mentioned in an instruction, in reading order."""
    t = text.lower().replace("–", "-").replace("—", "-")
    basis = (
        "original"
        if re.search(r"\b(in|of|from) the original\b|\boriginal (time|video|recording)\b", t)
        else "current"
    )
    t = _words_to_numbers(t)
    spans: list[tuple[int, Span]] = []
    taken: list[tuple[int, int]] = []

    def free(a, b):
        return all(b <= x or a >= y for x, y in taken)

    patterns = [
        ("range", rf"\b(?:from|between)\s+({DUR})\s+(?:to|and|until|till|-)\s+({DUR})"),
        ("range", rf"\b({CLOCK})\s*(?:-|to)\s*({CLOCK})\b"),
        ("first", rf"\b(?:the\s+)?first\s+({DUR})"),
        ("last", rf"\b(?:the\s+)?(?:last|final)\s+({DUR})"),
        ("after", rf"\b(?:after|from)\s+({DUR})(?!\s*(?:to|and|until|-))"),
        ("before", rf"\b(?:before|until|till|up to)\s+({DUR})"),
        ("point", rf"\b(?:at|around)\s+({DUR})"),
    ]
    for kind, pat in patterns:
        for m in re.finditer(pat, t):
            if not free(m.start(), m.end()):
                continue
            if kind == "range":
                a, b = _dur_ms(m.group(1)), _dur_ms(m.group(2))
                if b <= a:
                    raise TimeParseError(f"end before start in {m.group(0)!r}")
                sp = Span("range", a, b, "start", basis)
            elif kind == "first":
                sp = Span("range", 0, _dur_ms(m.group(1)), "start", basis)
            elif kind == "last":
                sp = Span("range", _dur_ms(m.group(1)), 0, "end", basis)  # counts back from the end
            elif kind == "after":
                sp = Span("range", _dur_ms(m.group(1)), -1, "start", basis)  # -1 = to the end
            elif kind == "before":
                sp = Span("range", 0, _dur_ms(m.group(1)), "start", basis)
            else:
                v = _dur_ms(m.group(1))
                sp = Span("point", v, v, "start", basis)
            spans.append((m.start(), sp))
            taken.append((m.start(), m.end()))
    # a lone clock time with no keyword ("caption 1:20") is a point
    for m in re.finditer(CLOCK, t):
        if free(m.start(), m.end()):
            v = _dur_ms(m.group(0))
            spans.append((m.start(), Span("point", v, v, "start", basis)))
            taken.append((m.start(), m.end()))
    return [s for _, s in sorted(spans, key=lambda x: x[0])]


def resolve(span: Span, current_len_ms: int) -> tuple[int, int]:
    """Turn a parsed span into concrete [start, end) ms on the chosen basis.
    end_ms == -1 means 'to the end'. 'end'-anchored spans count back from the end."""
    if span.anchor == "end":
        return max(0, current_len_ms - span.start_ms), current_len_ms
    end = current_len_ms if span.end_ms == -1 else span.end_ms
    return span.start_ms, end
