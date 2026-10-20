"""Read-only report on the intake of samples/two_voice_synthetic.mp4, checked against its truth file.

Runs INSIDE the compose network (it reads the transcript from Postgres), after intake has run:

    docker compose run --rm -v "$PWD/samples:/samples:ro" -v "$PWD/prototypes:/proto:ro" \
        -v "$PWD/tests/fixtures:/fixtures:ro" api python /proto/two_voice_report.py \
        /samples/two_voice_synthetic.mp4 --truth /samples/two_voice_synthetic.truth.json \
        --raw /fixtures/deepgram_two_voice.json

Prints: the sentences with their speaker labels (and who really spoke, from the truth file), the
POSSIBLE_LABEL_SWAP and OVERLAPPING_SPEECH findings, every pair of words from different speakers
whose times overlap in the raw Deepgram answer (before our trim, any distance apart), and every
"thanks". It changes nothing.
"""

import argparse
import hashlib
import json
import re
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.db import TranscriptRecord, get_session_factory
from app.jobs.intake import video_id_for
from app.media.config import MediaSettings
from app.media.data_warnings import OVERLAPPING_SPEECH, POSSIBLE_LABEL_SWAP, _at, scan
from app.media.sentences import segment_sentences, sentence_text
from app.media.stt import _ms, _raw_words, _speaker
from app.media.transcript import Transcript, Word


def load(video: Path) -> Transcript:
    video_id = video_id_for(hashlib.sha256(video.read_bytes()).hexdigest())
    with get_session_factory()() as session:
        record = session.get(TranscriptRecord, video_id)
        if record is None:
            raise SystemExit(f"no transcript for {video_id}: run intake on {video.name} first")
        doc = record.json
    words = tuple(
        Word(w["id"], w["text"], w["start_ms"], w["end_ms"], w["confidence"], w["speaker"])
        for w in doc["words"]
    )
    print(f"video {video_id}: {len(words)} words, stt={doc.get('stt')}")
    return Transcript(words, overlaps=tuple((a, b, ms) for a, b, ms in doc.get("overlaps", [])))


def truth_at(lines: list[dict[str, Any]], start: int, end: int) -> str:
    """Who really speaks during [start, end): every truth line that overlaps it."""
    hits = sorted({x["speaker"] for x in lines if x["start_ms"] < end and start < x["end_ms"]})
    return "+".join(hits) or "-"


def label_map(words: tuple[Word, ...], lines: list[dict[str, Any]]) -> dict[str | None, str]:
    """Each STT label -> the truth speaker most of its words fall in (single-speaker spans only)."""
    votes: dict[str | None, Counter[str]] = {}
    for w in words:
        who = truth_at(lines, w.start_ms, w.end_ms)
        if "+" not in who and who != "-":
            votes.setdefault(w.speaker, Counter())[who] += 1
    return {label: c.most_common(1)[0][0] for label, c in votes.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--truth", type=Path, required=True)
    parser.add_argument("--raw", type=Path, help="the raw Deepgram capture of the same audio")
    args = parser.parse_args()

    transcript = load(args.video)
    lines = json.loads(args.truth.read_text())["lines"]
    words = transcript.words
    names = label_map(words, lines)
    print(f"STT label -> truth speaker (by majority of words): {names}")

    def who(label: str | None) -> str:
        return f"{label} ({names.get(label, '?')})"

    settings = MediaSettings()
    index = segment_sentences(words, settings.sentence_rules())
    print(f"\n== sentences ({len(index.sentences)})")
    wrong = 0
    for s in index.sentences:
        real = truth_at(lines, s.start_ms, s.end_ms)
        ok = names.get(s.speaker) in real.split("+")
        wrong += not ok
        mark = "  " if ok else "!!"
        print(f"{mark} {s.id:<6} {_at(s.start_ms)}-{_at(s.end_ms)}  {who(s.speaker):<14} "
              f"truth {real:<10} {sentence_text(transcript, s)}")  # fmt: skip
    print(f"   {wrong} sentence(s) whose label does not match anyone speaking then")

    findings = scan(transcript, settings.data_rules())
    for code in (POSSIBLE_LABEL_SWAP, OVERLAPPING_SPEECH):
        hits = [f for f in findings if f.code == code]
        print(f"\n== {code} ({len(hits)})")
        for f in hits:
            print(f"   {', '.join(f.word_ids)}: {f.message}")

    if args.raw:
        raw = [
            (
                str(e.get("punctuated_word") or e["word"]),
                _ms(e["start"]),
                _ms(e["end"]),
                _speaker(e),
            )
            for e in _raw_words(json.loads(args.raw.read_text(), parse_float=Decimal))
        ]
        pairs = [
            (i, j)
            for i in range(len(raw))
            for j in range(i + 1, len(raw))
            if raw[j][1] < raw[i][2] and raw[i][3] != raw[j][3]
        ]
        print(f"\n== different speakers, overlapping times in the raw answer ({len(pairs)})")
        for i, j in pairs:
            (t1, s1, e1, p1), (t2, s2, e2, p2) = raw[i], raw[j]
            print(f"   w_{i + 1:04d} '{t1}' {who(p1)} {s1}-{e1} ms  /  w_{j + 1:04d} '{t2}' "
                  f"{who(p2)} {s2}-{e2} ms  ({min(e1, e2) - s2} ms)")  # fmt: skip
        same = [(w.text, w.start_ms, w.speaker) for w in words] == [(t, s, p) for t, s, _, p in raw]
        print(
            f"   raw capture has the same words, starts and labels as the stored transcript: {same}"
        )

    thanks = [w for w in words if re.sub(r"[^\w']", "", w.text.lower()) in ("thanks", "thank")]
    print(f"\n== 'thanks' ({len(thanks)})")
    for w in thanks:
        print(f"   {w.id} '{w.text}' at {_at(w.start_ms)} ({w.start_ms} ms)  {who(w.speaker):<14} "
              f"truth {truth_at(lines, w.start_ms, w.end_ms)}")  # fmt: skip


if __name__ == "__main__":
    main()
