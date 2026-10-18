"""Read-only report: how the sentence rules (version 1) behave on the real Deepgram captures.

Run from anywhere:  .venv/bin/python prototypes/sentence_report.py
It never changes a rule. A failed check means "investigate and bump the rule version", not
"tune until it passes". Boundary causes are inferred from the finished sentences.
"""

import json
import re
import statistics
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.media.sentences import SentenceRules, segment_sentences  # noqa: E402
from app.media.stt import map_deepgram  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
NAMES = [
    "deepgram_sample.json", "deepgram_long.json", "deepgram_third.json",
    "deepgram_nova3_sample.json", "deepgram_nova3_long.json", "deepgram_nova3_third.json",
]  # fmt: skip
TERMINAL = re.compile(r"[.?!…][\"')\]]*$")
RULES = SentenceRules()


def size(sentence) -> int:  # type: ignore[no-untyped-def]
    return int(sentence.last_word[2:]) - int(sentence.first_word[2:]) + 1


print(f"rule version 1, bounds: {RULES.max_words} words / {RULES.max_ms} ms / min {RULES.min_words}")
print(f"{'capture':<28}{'words':>6}{'sent':>6}{'median':>7}{'mean':>6}{'max':>5}"
      f"{'over':>5}{'by punct':>9}{'speaker':>8}{'len cap':>8}  checks")  # fmt: skip
failed = False
for name in NAMES:
    with open(FIXTURES / name) as f:
        transcript = map_deepgram(json.load(f, parse_float=Decimal))
    words = {w.id: w for w in transcript.words}
    sentences = segment_sentences(transcript.words, RULES).sentences
    sizes = [size(s) for s in sentences]
    over = sum(
        size(s) > RULES.max_words or s.end_ms - s.start_ms > RULES.max_ms for s in sentences
    )
    causes = {"punct": 0, "speaker": 0, "cap": 0}
    for a, b in zip(sentences, sentences[1:], strict=False):
        if a.speaker and b.speaker and a.speaker != b.speaker:
            causes["speaker"] += 1
        elif TERMINAL.search(words[a.last_word].text.strip()):
            causes["punct"] += 1
        else:
            causes["cap"] += 1
    boundaries = max(len(sentences) - 1, 1)
    cap_share = causes["cap"] / boundaries
    notes = []
    if over:
        notes.append("FAIL: a sentence is over the bounds")
        failed = True
    if cap_share >= 0.05:
        notes.append(f"FAIL: {cap_share:.0%} of splits are length-cap")
        failed = True
    if not 8 <= statistics.median(sizes) <= 25:
        notes.append("note: median outside 8-25 (short sentences, not a rule fault)")
    print(f"{name:<28}{len(transcript.words):>6}{len(sentences):>6}{statistics.median(sizes):>7.1f}"
          f"{statistics.mean(sizes):>6.1f}{max(sizes):>5}{over:>5}{causes['punct']:>9}"
          f"{causes['speaker']:>8}{causes['cap']:>8}  {'ok' if not notes else '; '.join(notes)}")  # fmt: skip
print("\nRESULT:", "FAIL, investigate (do not tune silently)" if failed else "all hard checks pass")
sys.exit(1 if failed else 0)
