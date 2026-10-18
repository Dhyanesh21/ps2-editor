# 0002. Deepgram model: nova-2 by default, configurable

Status: accepted
Date: 2026-10-18

## Context
The playbook (Task 2.3) specifies Deepgram nova-3 with `filler_words=true`. Filler removal and
accurate captions both need um/uh in the transcript.

We transcribed three of our own recordings (one speaker, one phone microphone) with both models,
same audio, same parameters (`filler_words=true`, `diarize=true`, `smart_format=false`,
`punctuate=true`). The captures are kept as fixtures: `tests/fixtures/deepgram_nova3_*.json` and
`tests/fixtures/deepgram_{sample,long,third}.json` (nova-2).

| | nova-3 | nova-2 |
|---|---|---|
| Filler words returned (3 clips, 790 words) | 0 | 18 |
| Words with timings overlapping the next word | 4 | 0 |
| Short clip: "pricing" (spoken) | heard as "raising", twice | "pricing" |
| Agreement on non-filler words (long, third clips) | | 97% |

The same fillers are audible in the audio. Turning punctuation off did not bring them back on
nova-3. Neither model fixed "bye" (heard as "boy"), and a `keyterm` hint for nova-3 changed
nothing on the short clip.

## Decision
`DeepgramSTT` takes its model from the `STT_MODEL` setting. The default is `nova-2`.
`nova-3` stays selectable. The mapper must handle both models' output (the nova-3 fixtures
carry the timing overlaps the mapper clamps).

## Alternatives considered
- nova-3 as the default, as the playbook says: it silently drops every filler on recordings like
  ours, which defeats filler removal.
- nova-3 with `keyterm=um&keyterm=uh`: not tested. It could be tried later if nova-3 becomes
  attractive again.
- A local Whisper-style adapter: already planned as a separate adapter behind the same interface,
  not needed to settle this.

## Consequences
- The evidence is one speaker and one microphone. It shows nova-3's filler handling is poor on our
  data, not that nova-2 is better in general. Re-run the comparison on a second speaker and when
  Deepgram changes either model.
- Fillers arrive as ordinary words (`uh`, written `Uh,` with a comma, 80 to 500 ms long), so the
  canonical transcript needs no special case for them.
- The loud gaps with no word in them (3, 9 and 8 per clip on nova-2) are mostly not fillers.
  They are probably breaths or other sounds, and nothing here handles them.
- Revisit when a second speaker is recorded, or if nova-2 is retired by Deepgram.
