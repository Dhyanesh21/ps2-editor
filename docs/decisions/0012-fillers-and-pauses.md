# 0012. Fillers are shown before an ambiguous cut; pauses are word gaps

Status: accepted
Date: 2026-10-19

## Context
M6 asks for filler removal, and the playbook (7.2, D09 D10) gives the rules: um/uh/er by a list,
a decider for an ambiguous "like" / "you know", and a stated rule for a filler next to a bleeped
word (H2). Groq's free tier allows only a few calls a minute, so one call per candidate is too
many: Clip A has 5 "like" and 1 "you know" still playing.

## Decision
**Fillers.**
- um, umm, uh, uhh, uhm, er, erm and hmm are always cut (`resolver.FILLER_WORDS`).
- Every "like" / "you know" still playing goes to ONE `decider.yes_no_many` call, as its
  sentence with the phrase in [brackets].
- If the decider flags any of them (yes or unclear), nothing is cut yet. The user gets a
  pick-one question, the same policy as the topic search in 7.1. Its options are
  `Remove all N` and `Only the M um/uh/er`.
- The "all" option's id carries the flagged phrases' word ids (`o_fillers_w_0415_w_0416`). So
  the answer re-resolves to exactly what was shown, with no second decider call and no change to
  the PendingQuestion schema.
- A cut takes the filler's own frames. Words never overlap and `ms_to_frame` never goes down, so
  that cut cannot clip a neighbouring word.
- A filler is kept and reported when its frames overlap or share an edge with a word under a
  bleep that is on (FILLER_NEXT_TO_BLEEP), or when it is under one frame (FILLER_TOO_SHORT).

## Alternatives considered
- One `yes_no` call per candidate: 6 calls for Clip A is over the free tier's per-minute limit.
- Letting the decider cut its "yes" ones straight away: the user never sees a judgement call
  that removes words, which goes against "show the user" (7.1).
- Cutting the sure ones and only listing the ambiguous ones: two instructions where one question
  does the job.
- Saving the decider's verdicts in PendingQuestion: a schema change. The option id already
  stores the answer as ids, the way 7.1's `o_w_..._w_...` does.
- Shaving a filler that touches a bleep down to the frames that do not touch it: the bleep's
  edge then butts against a cut, which is what the rule exists to avoid.

## Consequences
- A live run asks a question whenever the model flags something, so a session file answers
  "the second one" (only the um/uh) to stay deterministic.
- Mutes do not block a filler cut; only bleeps do (the brief's rule names bleeps).
- A sibling bleep in the SAME instruction ("bleep damn and remove the fillers") is not yet in
  the timeline, so it does not block. Revisit if it comes up.
