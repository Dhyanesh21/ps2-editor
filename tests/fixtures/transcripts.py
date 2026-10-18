"""Build synthetic transcripts for tests: no provider, no audio."""

from collections.abc import Sequence

from app.media.transcript import Word, word_id

Spec = str | tuple[str, str | None] | tuple[str, str | None, int]


def make_words(
    spec: Sequence[Spec],
    *,
    dur: int = 100,
    gap: int = 50,
    speaker: str | None = "speaker_1",
) -> list[Word]:
    """A bare string uses the default speaker and gap; a tuple sets (text, speaker[, gap_before])."""
    words: list[Word] = []
    cursor = 0
    for position, item in enumerate(spec, start=1):
        if isinstance(item, str):
            text, who, gap_before = item, speaker, gap
        elif len(item) == 2:
            (text, who), gap_before = item, gap
        else:
            text, who, gap_before = item
        start = cursor + (gap_before if position > 1 else 0)
        words.append(Word(word_id(position), text, start, start + dur, 0.9, who))
        cursor = start + dur
    return words


def words_from_text(text: str, **kwargs: object) -> list[Word]:
    return make_words(text.split(), **kwargs)  # type: ignore[arg-type]
