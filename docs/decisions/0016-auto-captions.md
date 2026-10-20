# 0016. Auto captions: word-anchored chunks of each sentence, one group

Status: accepted
Date: 2026-10-20

## Context
The brief lists "auto-caption the whole video" as an operation, and M6 needs every listed operation.
Until now the validator answered `auto_caption` with UNSUPPORTED. The model already allowed it:
`OpCaption.kind`, `TimelineCaption.kind` and `timeline.schema.json` accept `"auto_caption"`, and
replay carries `kind` through. Captions must still follow their words (M2), one instruction must be
one undo step (M6), and a cut that hides captions must say so (A1b).

## Decision
- "Auto-caption the video" makes **one EditGroup** with one `OpCaption(kind="auto_caption")` per
  **chunk** of every transcript sentence, anchored to the chunk's first and last word ID. The
  text is the transcript's words. The style is the default.
- **Chunk rule** (`resolver._chunks`): a chunk grows while its text is at most **84 characters**
  (two 42-character subtitle lines) and its first word's start to its last word's end is at
  most **6,000 ms of original time**. A word too long on its own is a chunk of its own.
- Sentences that are already cut still get a caption. Replay hides it, and restoring the cut
  shows it. The answer counts the shown ones and says how many wait hidden.
- **Repeat:** while an enabled group has auto captions, another auto-caption is rejected with
  `ALREADY_AUTO_CAPTIONED` and nothing changes. After undo, it is allowed again with new IDs.
- **Telling the user:** captions are counted ("Added 12 captions from the transcript"; "3 auto
  captions removed: their words were cut."), never one line per caption. Manual captions keep
  their own lines.
- **Minimum display:** an auto caption's 0.7 s stretch stops at the next auto caption's first
  frame, so two auto captions are never on screen together.
- A manual caption and an auto caption at the same moment are both shown. The ASS events use
  `\an` alignment with no `\pos`, so libass stacks them instead of drawing one over the other.
- The router answers the common phrasings with no LLM call. The prompt has an `auto_caption`
  rule for the rest.

## Alternatives considered
- One caption per sentence, no splitting: simplest, but a 20-second sentence becomes an
  unreadable block of text.
- Skip sentences already cut: fewer captions, but restoring the cut would bring back speech
  with no caption on it.
- Ask "Add them again?" on a repeat: a second set would duplicate every line, so there is
  nothing useful to say yes to.
- Store auto captions as one timeline-level setting: they would no longer follow their words
  through reorders and partial cuts, which is the rule the whole design rests on.

## Consequences
- Every edit rule for captions (follow words, partial, hidden, restore) applies with no new
  replay code beyond the stretch limit.
- A long video makes many OpCaptions in one group: about one per 3-6 s of speech.
- "Make the captions bigger" still asks which caption and lists each one. A style for all auto
  captions at once is not built.
- The limits are constants in the engine, like the 0.7 s minimum, not settings.
