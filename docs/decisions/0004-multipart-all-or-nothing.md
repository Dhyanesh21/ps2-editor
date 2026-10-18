# 0004. A multi-part instruction is all or nothing

Status: accepted
Date: 2026-10-18

## Context
"Cut 0:30-0:40, speed up 1:00-1:30 by 2x and add a caption at 2:00" is one instruction with three
parts. The brief says one instruction is one undo step, so the parts cannot be applied one by one:
if part 3 failed after parts 1 and 2 were applied, undo would have to undo a half-done edit.
Parts can also need a question ("pricing" is said three times), and every time in the instruction
means the video BEFORE the instruction, not the video after part 1.

## Decision
All parts are resolved and validated against the same timeline, the one before the instruction.
If any part fails, nothing is applied, the answer is `rejected`, and `parts` lists every part as
ok or failed with its code. If a part needs a question, the whole instruction pauses and nothing
is applied. The answers given so far are kept in `PendingQuestion.choices` (part index -> option
id), and after each answer the instruction is resolved again from the start with those choices.
When every part is ok, ALL their operations go into ONE EditGroup.

## Alternatives considered
- Apply the parts that work and report the rest: leaves an edit the user did not ask for as a
  whole, and undo cannot restore the "before" without also undoing the good parts.
- Apply part by part with a rollback on failure: the pure engine has nothing to roll back to, and
  later parts would see the timeline AFTER earlier parts, so "0:30" would mean something else.
- Keep half-resolved parts inside the pending question: stores derived times, which the
  architecture rules forbid, and goes stale when the timeline changes.

## Consequences
The pipeline stays stateless: a pending question holds the Intents, the choices and the timeline
hash, never operations or output times. One failing part blocks the others, so the user must fix
or drop that part; the answer names which one. Resolving again after each answer repeats some
work, which is cheap because the parse is saved and resolving is plain arithmetic. Revisit if
users routinely write instructions with many independent parts.
