"""TranscriptViews built from the saved Deepgram answers, the way app/jobs/sessions.py builds
them at session start (map_deepgram, then segment_sentences with the default rules).

Close to what intake stored for the same clip, not equal to it: Clip A's stored words differ
by a few ms (7.4 lesson), so session lengths are worked out from the STORED words, never these.
"""

import json
from functools import cache
from pathlib import Path

from app.engine.models import SentenceView, TranscriptView, WordView
from app.media.config import MediaSettings
from app.media.sentences import segment_sentences, sentence_text
from app.media.stt import map_deepgram

FIXTURES = Path(__file__).parent


@cache
def view_from_deepgram(name: str) -> TranscriptView:
    transcript = map_deepgram(json.loads((FIXTURES / name).read_text()))
    index = segment_sentences(transcript.words, MediaSettings().sentence_rules())
    return TranscriptView(
        sha256=transcript.sha256(),
        words=tuple(
            WordView(
                word_id=w.id, text=w.text, start_ms=w.start_ms, end_ms=w.end_ms, speaker=w.speaker
            )
            for w in transcript.words
        ),
        sentences=tuple(
            SentenceView(
                sentence_id=s.id,
                first_word=s.first_word,
                last_word=s.last_word,
                start_ms=s.start_ms,
                end_ms=s.end_ms,
                text=sentence_text(transcript, s),
            )
            for s in index.sentences
        ),
    )
