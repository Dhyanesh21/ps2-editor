# 0009. Times are current edited time unless the user says "original"; one basis per instruction

Status: accepted
Date: 2026-10-19

## Context
The brief's M7 asks for a clear time policy, stated in every answer. After a cut, "0:40" can mean
two places: 0:40 of the video as it plays now, or 0:40 of the upload. The user looks at the edited
video, so they almost always mean what they see. The worked example depends on it: after "cut the
first 30 seconds", "speed up from 1:00 to 1:30" means the original 1:30-2:00. An instruction can
also hold several times ("cut 0:10-0:20 and 0:30-0:40"), and the second must not move because the
first was cut.

## Decision
A time is CURRENT edited time unless the instruction says "original" (`app/parser/timeexpr.py`
reads the word; `app/engine/apply.py::_policy` sets the basis). Every time in one instruction is
read against the timeline from before that instruction, and one basis applies to the whole
instruction: "original" anywhere covers every time in it. Every answer, including questions and
rejections, states `time_policy` ("current_output" or "original") and every summary says "(current
time)" or "(original time)". When "original" covers two or more times, the answer also carries the
warning `TIME_BASIS_SHARED` and says so in words. Positions are stored as original milliseconds or
word ids, never as current times, so later edits cannot move an earlier edit.

## Alternatives considered
- Original time by default: stable numbers, but not what the user sees after the first cut, and
  the worked example would be read wrongly.
- A basis per time phrase ("cut 0:10 of the original and 0:30"): the parser cannot tell reliably
  which phrase "original" belongs to, and a wrong guess edits the wrong place silently.
- Asking whenever "original" and several times appear together: safe, but it asks about the
  common case where the user meant all of them; a warning tells them without stopping them.

## Consequences
- Answers are predictable, and the summary repeats the basis, so a misread is visible at once.
- Mixing bases needs two instructions; the warning says so.
- Revisit if users mix bases often: a per-phrase basis would need the parser to attach "original"
  to its phrase, and tests for each sentence shape.
