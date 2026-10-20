# 0014. Transcript data warnings: found once, shown in context, never acted on

Status: accepted
Date: 2026-10-20

## Context
O1b/O1d (playbook 7.7): the transcript can be wrong. A word can be unsure, two people can talk at
once, or a word can carry the wrong speaker label. The user must be told, and nothing may change.
The code had three constraints:
- `Transcript` refuses overlapping words, and `map_deepgram` trims an overlap to the next word's
  start (WORD_TIMING_CLAMPED). After the trim, an overlap looks like two words that only touch.
  AMI ES2002a has 43 such touching speaker changes and 0 real overlaps.
- Sentences split at every speaker change, so "one sentence, two labels" never happens.
- The timeline hash covers `Timeline.warnings` and `AudioEffect.low_confidence`.

## Decision
- **Detection is in `app/media/data_warnings.scan`**: pure, data only (confidence, times, labels).
  - `LOW_CONFIDENCE_WORD`: confidence < `LOW_CONFIDENCE_THRESHOLD` (0.5). A word exactly at the threshold is not flagged.
  - `OVERLAPPING_SPEECH`: the adapter records cross-speaker overlaps **before** its trim
    (`Transcript.overlaps`, not part of identity). The overlap must be strict: `end > next start` in integer ms.
  - `POSSIBLE_LABEL_SWAP`: a run of ≤ `LABEL_SWAP_MAX_WORDS` (2) words between two runs of another
    speaker, where at least one join goes into a real turn (a run longer than that limit). The join
    must also be mid-sentence: no sentence end (sentences.py's rule) and a gap ≤ `LABEL_SWAP_MAX_GAP_MS` (250).
    On AMI it flags 4 of 24 short islands, and the result is the same anywhere from 150 to 250 ms.
- **The scan runs when a session starts** (`sessions.view_of`), under the settings at that moment.
  It is stored in `TranscriptView.data_warnings` and returned once in `POST /sessions` → `data_warnings`.
- **Answers show only what they touch** (`apply._data_notes`): a finding whose words meet an op's
  original range. For a role assignment: the swaps where that speaker is the island's label or the label around it.
  The summary gets one counted line, and the details go in `Answer.warnings`.
- **Warnings only.** There is no question and no change to words, labels, times or audio.
  `AudioEffect.low_confidence` stays False, so no timeline hash moves.

## Alternatives considered
- Ask yes/no before editing a low-confidence word (the 7.4-era plan): the user chose warnings only.
- Detect overlaps after the trim: they can't be told apart from touching words.
- Keep the provider's untrimmed ends in `Word`: that changes the transcript's identity and breaks
  the ordering every consumer relies on.
- Show every finding on every answer: AMI alone has 56 low-confidence words. The full list is shown
  once and each edit shows only its own.
- Set `AudioEffect.low_confidence`: it changes the timeline hash of every bleep on such a word.

## Consequences
- A threshold change applies to new sessions. An existing session keeps the findings it started with.
- Records ingested before 7.7 have no `overlaps`, so they report none. Uploading the file again fills them in.
- The swap rule is a heuristic. It misses a swap that falls exactly at a sentence end or after a long pause,
  and it ignores longer mislabelled runs. Both are documented as limits.
