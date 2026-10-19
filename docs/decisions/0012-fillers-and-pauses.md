# 0012. Fillers are shown before an ambiguous cut; pauses are word gaps

Status: accepted
Date: 2026-10-19

## Context
M6 asks for filler removal, and the playbook (7.2, D09 D10) gives the rules: um/uh/er by a list,
a decider for an ambiguous "like" / "you know", and a stated rule for a filler next to a bleeped
word (H2). Groq's free tier allows only a few calls a minute, so one call per candidate is too
many: Clip A has 5 "like" and 1 "you know" still playing.

A3b (7.3, D11 D12) asks for pauses over N seconds to be shortened to 250 ms, and for "keep the
pause after X" to survive that. Intake stores an ffmpeg silencedetect map (-30 dB, 300 ms), but
on Clip A it is not a reliable map of pauses. The 5.3 s pause after "...the one you actually
use." is stored as two silences split by a 21 ms blip ([187382, 189786] and [189807, 192944]),
so neither half is over 5 s. And the quiet "Um" at 9.9 s sits inside a "silence" [9189, 10355].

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

**Pauses.**
- A pause is a gap in the CURRENT edit between two words that still play, measured in output ms.
  A gap that a cut filler joined to another counts as one pause. Only gaps between words count:
  not before the first word or after the last.
- Shortening keeps 125 ms on each side: the output range [start + 125, end - 125] is cut, mapped
  back to original pieces and snapped to frames. 250 ms are left, to the nearest frame.
- N defaults to 1 s; N of 0.25 s or less is refused.
- "Keep the pause after X" stores the ORIGINAL word gap after X's last word, as OpProtect. Replay
  still ignores it. Shortening skips every pause that overlaps an enabled protect and reports it
  (PAUSE_PROTECTED).
- Protecting a pause that an earlier edit ALREADY shortened protects it from now on only: it
  never un-cuts. The answer names that edit (PAUSE_ALREADY_SHORTENED); restoring it brings the
  pause back, and shortening again then keeps it. Re-enabling the OLD shortening edit cuts the
  pause again, because groups are switched on and off, never recomputed.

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
- Pauses from the silencedetect map: wrong on Clip A for the reasons above. It could still
  serve to check a word gap later (O1a snaps cuts to silence).
- Detected silences clipped to the word gaps: the blip still splits the pause.
- Un-cutting a protected pause, either from the protect group or in replay: an edit cannot remove
  another group's op without breaking "toggle, never delete" (CLAUDE.md). Replay would also need
  to know which cuts are silence cuts, which puts the rule in replay instead of in shortening.
- Restoring the whole shortening group when a pause in it is protected: that would bring back
  every other pause the user wanted shortened.
- 250 ms kept on each side (the example in tests/fixtures/examples.py): that leaves 500 ms, not the
  250 ms CLAUDE.md fixes.

## Consequences
- A live run asks a question whenever the model flags something, so a session file answers
  "the second one" (only the um/uh) to stay deterministic.
- Mutes do not block a filler cut; only bleeps do (the brief's rule names bleeps).
- A pause is only as good as the word timings. Speech the transcript missed (a mumble) would
  count as pause. 250 ms +- one frame is left (each edge snaps by up to half a frame;
  Clip A's long pause keeps 225 ms).
- Pauses are found by walking every word against every segment: fine for minutes of talk, worth
  revisiting for a long meeting with many cuts.
- A sibling bleep in the SAME instruction ("bleep damn and remove the fillers") is not yet in
  the timeline, so it does not block. Revisit if it comes up.
