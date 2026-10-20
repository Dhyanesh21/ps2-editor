"""A SYNTHETIC 2-speaker interview for the speaker-aware tests (A4). Written by hand: it uses the
brief's own "old job" wording on purpose, to prove the mechanism on the brief's example. The
real-content proof is sessions/7_6_two_speakers.yaml on AMI.

speaker_1 is the interviewer, speaker_2 the interviewee; nothing here says who is host or guest,
the tests assign that. Every word lasts 300 ms with 100 ms between words of a sentence, and 700 ms
between sentences, so a cut sentence never touches a word of the next one.

  s_0001 speaker_1  Welcome back to the show everyone.
  s_0002 speaker_2  Thanks for having me here.
  s_0003 speaker_1  So what did you do at your old job?          (the lead-in question)
  s_0004 speaker_2  At my old job I fixed printers all day.      ('old job' said)
  s_0005 speaker_2  Back at my previous employer I ran the support desk.   (meaning only)
  s_0006 speaker_1  Great job on the demo by the way.           (host, says 'job', unrelated)
  s_0007 speaker_2  My dog loves the park on sundays.           (guest, unrelated)
  s_0008 speaker_1  Thanks for joining us today.
"""

from fractions import Fraction

from app.engine.history import History, enabled_groups
from app.engine.models import SentenceView, Timeline, TranscriptView, WordView
from app.engine.replay import replay
from tests.fixtures.fake_transcript import source

LINES = [
    ("speaker_1", "Welcome back to the show everyone."),
    ("speaker_2", "Thanks for having me here."),
    ("speaker_1", "So what did you do at your old job?"),
    ("speaker_2", "At my old job I fixed printers all day."),
    ("speaker_2", "Back at my previous employer I ran the support desk."),
    ("speaker_1", "Great job on the demo by the way."),
    ("speaker_2", "My dog loves the park on sundays."),
    ("speaker_1", "Thanks for joining us today."),
]
WORD_MS, WORD_GAP_MS, SENTENCE_GAP_MS = 300, 100, 700


def _build() -> TranscriptView:
    words: list[WordView] = []
    sentences: list[SentenceView] = []
    at = 0
    for s_index, (speaker, text) in enumerate(LINES):
        first = len(words) + 1
        for token in text.split():
            words.append(
                WordView(
                    word_id=f"w_{len(words) + 1:04d}",
                    text=token,
                    start_ms=at,
                    end_ms=at + WORD_MS,
                    speaker=speaker,
                )
            )
            at += WORD_MS + WORD_GAP_MS
        at += SENTENCE_GAP_MS - WORD_GAP_MS
        sentences.append(
            SentenceView(
                sentence_id=f"s_{s_index + 1:04d}",
                first_word=f"w_{first:04d}",
                last_word=f"w_{len(words):04d}",
                start_ms=words[first - 1].start_ms,
                end_ms=words[-1].end_ms,
                text=text,
            )
        )
    return TranscriptView(sha256="ef" * 32, words=tuple(words), sentences=tuple(sentences))


VIEW2 = _build()


def sentence(n: int) -> SentenceView:
    return VIEW2.sentences[n - 1]


def words_of(n: int) -> list[WordView]:
    s = sentence(n)
    ids = [w.word_id for w in VIEW2.words]
    return list(VIEW2.words[ids.index(s.first_word) : ids.index(s.last_word) + 1])


def timeline2(history: History, fps: Fraction = Fraction(30)) -> Timeline:
    words = {w.word_id: (w.start_ms, w.end_ms) for w in VIEW2.words}
    order = [w.word_id for w in VIEW2.words]
    return replay(source(fps), VIEW2.sha256, words, order, enabled_groups(history))
