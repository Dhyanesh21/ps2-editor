"""The two formats of the PS2 language engine, ported from prototypes/formats.py.

INTENT    = what the user MEANT, in human terms. Produced by the LLM (or our fast-path rules).
            Targets are UNRESOLVED: "the part about pricing", "the first 30 seconds".
OPERATION = what the engine DOES, in machine terms. Produced only by our own code (resolver).
            Targets are RESOLVED to original-time ms or word IDs. This is what the history stores.

The LLM never sees or produces an Operation. That is the boundary must-have M4 asks for.
"""

from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------- INTENT side (LLM output) ----------------
class TimeTarget(Strict):
    kind: Literal["time"] = "time"
    time_text: str = Field(
        description="The exact time phrase copied from the user's words, "
        "e.g. 'the first 30 seconds'. Never convert it."
    )


class WordsTarget(Strict):
    kind: Literal["words"] = "words"
    quote: str = Field(
        description="Spoken words the user refers to, e.g. 'welcome to the channel'."
    )
    extent: Literal["after", "before"] | None = Field(
        None, description="'everything after I say thanks' = after; null = only those words"
    )


SpeakerId = Literal[
    "speaker_1", "speaker_2", "speaker_3", "speaker_4", "speaker_5", "speaker_6", "speaker_7",
    "speaker_8", "speaker_9",
]  # fmt: skip
Role = Literal["host", "guest"]
# who a topic is about, as ONE enum: Groq strict mode refuses a union of two string enums
# (duplicate_primitive_types), so Role | SpeakerId cannot be the field's type
TopicSpeaker = Literal[
    "host", "guest", "speaker_1", "speaker_2", "speaker_3", "speaker_4", "speaker_5", "speaker_6",
    "speaker_7", "speaker_8", "speaker_9",
]  # fmt: skip


class TopicTarget(Strict):
    kind: Literal["topic"] = "topic"
    query: str = Field(description="Short topic, e.g. 'pricing'.")
    speaker: TopicSpeaker | None = Field(
        None, description="whose lines: 'the guest' = guest, 'speaker 2' = speaker_2; null = anyone"
    )
    # two values, never one: Groq strict mode fails its own check of a nullable one-value enum
    scope: Literal["all", "one"] | None = Field(
        None, description="'everything the guest says about X' = all; one part = one (or null)"
    )


class CaptionRef(Strict):
    kind: Literal["caption_ref"] = "caption_ref"
    hint: str = Field(description="How the user referred to it: 'that caption'.")


GroupType = Literal[
    "cut", "speed", "reorder", "mute", "bleep", "caption", "style_caption", "protect_pause", "music",
    "assign_role",
]  # fmt: skip


class EditRef(Strict):
    """A past edit. Position and kind come from `ordinal` / `group_type`, never from the hint's
    words; the hint is read for content words ('the intro') only when `ordinal` is null."""

    kind: Literal["edit_ref"] = "edit_ref"
    hint: str = Field(description="How the user referred to a past edit: 'the intro'.")
    # default= by keyword: mypy (no pydantic plugin) then knows EditRef(hint=...) is complete
    ordinal: int | None = Field(
        default=None,
        description="1 = first, 2 = second, -1 = last, -2 = second-to-last; null if none",
    )
    group_type: GroupType | None = Field(
        default=None,
        description="the kind of edit meant: 'the cut', 'what I removed' = cut; null if any",
    )


class MusicRef(Strict):
    """The background music, found by its op (OpMusic), never by the words of an instruction."""

    kind: Literal["music_ref"] = "music_ref"
    hint: str = Field(description="How the user referred to it: 'the music'.")


class WholeVideo(Strict):
    kind: Literal["whole_video"] = "whole_video"


class VagueTarget(Strict):
    kind: Literal["vague"] = "vague"
    hint: str = Field(description="The vague phrase: 'the boring part', 'make it shorter'.")


Target = Annotated[
    TimeTarget
    | WordsTarget
    | TopicTarget
    | CaptionRef
    | EditRef
    | MusicRef
    | WholeVideo
    | VagueTarget,
    Field(discriminator="kind"),
]


class Style(Strict):
    color: str | None = None
    size: Literal["s", "m", "l", "xl", "bigger", "smaller"] | None = None
    position: Literal["bottom", "middle", "top"] | None = None


class Intent(Strict):
    op: Literal[
        "cut",
        "keep_only",
        "reorder",
        "speed",
        "mute",
        "bleep",
        "caption",
        "style_caption",
        "auto_caption",
        "remove_fillers",
        "remove_silences",
        "music",
        "protect_pause",
        "assign_role",
        "restore",
        "undo",
        "redo",
        "render",
        "not_an_edit",
    ]
    target: Target | None = None
    after: Target | None = Field(
        None, description="reorder only: where the block goes ('the start', 'the end', a quote)"
    )
    keep: MusicRef | None = Field(
        None, description="undo/redo/restore only: what must stay, 'but keep the music'"
    )
    factor: float | None = Field(None, description="speed only, e.g. 2 for 2x, 0.5 for half speed")
    factor_mode: Literal["absolute", "relative"] | None = Field(
        None, description="'at 3x' = absolute; '3x faster/more' = relative"
    )
    text: str | None = Field(None, description="caption text exactly as the user typed it")
    style: Style | None = None
    min_silence_s: float | None = None
    preset: Literal["social", "podcast"] | None = None
    music_source: Literal["generated", "uploaded"] | None = None
    reason: str | None = Field(None, description="not_an_edit only: why")
    role_speaker: SpeakerId | None = Field(
        None, description="assign_role only: 'speaker 2 is the host' = speaker_2"
    )
    role: Role | None = Field(None, description="assign_role only: host or guest")


class ParseResult(Strict):
    intents: list[Intent] = Field(
        min_length=1,
        max_length=5,
        description="One per part of a multi-part instruction, in order.",
    )


# ---------------- OPERATION side (stored in history, made by our code only) ----------------
class Anchor(Strict):
    source_ref: str = "main"
    first_word: str
    last_word: str


class Provenance(Strict):
    """Why this operation exists: the audit trail the brief's 'say what it did' needs."""

    instruction: str
    matched: str | None = None  # the text span or transcript sentence it resolved to
    time_policy: Literal["current_output", "original"] = "current_output"
    decided_by: str | None = None  # e.g. "decider.pick_one=llm:0.95" or "rule:filler_list"
    snapped_ms: int | None = None  # how far a cut edge moved to land on a frame boundary


class OpCut(Strict):
    op: Literal["cut"] = "cut"
    src_ms: tuple[int, int]
    why: Provenance


class OpSpeed(Strict):
    op: Literal["speed"] = "speed"
    src_ms: tuple[int, int]
    num: int = Field(ge=1)
    den: int = Field(ge=1)
    why: Provenance


class OpReorder(Strict):
    op: Literal["reorder"] = "reorder"
    block: Anchor
    after_word: str | None  # None = move to start
    why: Provenance


class OpMute(Strict):
    op: Literal["mute", "bleep"]
    anchor: Anchor
    why: Provenance


class OpCaption(Strict):
    op: Literal["caption"] = "caption"
    caption_id: str
    anchor: Anchor
    text: str
    style: Style
    kind: Literal["caption", "auto_caption"] = "caption"
    why: Provenance


class OpStyle(Strict):
    op: Literal["style_caption"] = "style_caption"
    caption_id: str
    style: Style
    why: Provenance


class OpProtect(Strict):
    op: Literal["protect_pause"] = "protect_pause"
    src_ms: tuple[int, int]
    why: Provenance


class OpRole(Strict):
    """'speaker 2 is the host': who a role names from now on. Changes no frame (replay skips it);
    it is a group of its own so undo and restore switch it like any edit (A4)."""

    op: Literal["assign_role"] = "assign_role"
    speaker: SpeakerId
    role: Role
    why: Provenance


class OpMusic(Strict):
    op: Literal["music"] = "music"
    asset_sha256: str
    generated_seed: int | None
    placement: Literal["whole_video"] | Anchor
    gain_db: float
    duck_db: float
    why: Provenance


Operation = Annotated[
    OpCut | OpSpeed | OpReorder | OpMute | OpCaption | OpStyle | OpProtect | OpMusic | OpRole,
    Field(discriminator="op"),
]


class EditGroup(Strict):
    """One instruction = one group = one undo step."""

    group_id: str
    seq: int
    instruction: str
    enabled: bool = True
    ops: list[Operation]


class HistoryAction(Strict):
    """What undo/redo reverse. Restore is an action too, so it can be undone."""

    action: Literal["add_group", "toggle_off", "toggle_on"]
    group_id: str


# ---------------- TIMELINE side (derived by replay; matches schemas/timeline.schema.json) ----------------
Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
GroupId = Annotated[str, Field(pattern=r"^g_[0-9]{4,}$")]
WordId = Annotated[str, Field(pattern=r"^w_[0-9]{4,}$")]


def _is_none(value: object) -> bool:
    return value is None


def _optional() -> Any:
    """An optional schema property: absent from the JSON when None, so dumps stay schema-valid."""
    return Field(None, exclude_if=_is_none)


class Rational(Strict):
    num: int = Field(ge=1)
    den: int = Field(ge=1)


class Source(Strict):
    source_id: str
    sha256: Sha256
    duration_ms: int = Field(ge=1)
    fps: Rational
    width: int = Field(ge=1)
    height: int = Field(ge=1)
    has_audio: bool
    vfr_normalised: bool


class SrcRange(Strict):
    src_in_ms: int = Field(ge=0)
    src_out_ms: int = Field(ge=0)


class WordAnchor(Strict):
    first_word: WordId
    last_word: WordId


class OutSpan(Strict):
    out_in_frame: int = Field(ge=0)
    out_out_frame: int = Field(ge=0)


class Segment(Strict):
    seg_id: str
    src_in_ms: int = Field(ge=0)
    src_out_ms: int = Field(ge=1)
    src_in_frame: int = Field(ge=0)
    src_out_frame: int = Field(ge=1)
    speed: Rational
    out_in_frame: int = Field(ge=0)
    out_out_frame: int = Field(ge=1)


class CaptionStyle(Strict):
    color: str | None = _optional()
    size: Literal["s", "m", "l", "xl"] | None = _optional()
    position: Literal["bottom", "middle", "top"] | None = _optional()
    font: str | None = _optional()


class TimelineCaption(Strict):
    caption_id: str = Field(pattern=r"^cap_[0-9]{4,}$")
    group_id: GroupId
    kind: Literal["caption", "auto_caption", "text_overlay"] = "caption"
    anchor: WordAnchor
    text: str = Field(min_length=1)
    style: CaptionStyle
    status: Literal["shown", "partial", "hidden"]
    out_in_frame: int | None = Field(ge=0)  # required, null while hidden
    out_out_frame: int | None = Field(ge=0)
    min_display_extended: bool = False


class AudioEffect(Strict):
    effect_id: str
    group_id: GroupId
    kind: Literal["mute", "bleep"]
    anchor: WordAnchor
    out_spans: list[OutSpan]  # empty when the words were cut
    low_confidence: bool = False


class MusicAsset(Strict):
    uri: str
    sha256: Sha256
    licence: str
    ai_generated: bool = False


class WholeVideoPlacement(Strict):
    whole_video: Literal[True]


class AnchorPlacement(Strict):
    anchor: WordAnchor


class Duck(Strict):
    enabled: bool
    depth_db: float = Field(le=0)
    attack_ms: int | None = Field(None, ge=0, exclude_if=_is_none)
    release_ms: int | None = Field(None, ge=0, exclude_if=_is_none)


class Music(Strict):
    music_id: str
    group_id: GroupId
    asset: MusicAsset
    placement: WholeVideoPlacement | AnchorPlacement
    gain_db: float = Field(le=0)
    duck: Duck


class Duration(Strict):
    out_frames: int = Field(ge=0)
    ms: int = Field(ge=0)


class TimelineWarning(Strict):
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    message: str
    group_id: GroupId | None = _optional()
    word_ids: list[WordId] | None = _optional()


class Timeline(Strict):
    """Derived by replaying enabled groups on the untouched original. No ids, clocks or randomness."""

    schema_version: Literal["1.0"]
    source: Source
    transcript_sha256: Sha256
    time_policy: Literal["current_output"]
    segments: list[Segment]
    captions: list[TimelineCaption]
    audio_effects: list[AudioEffect]
    music: list[Music]
    protected_ranges: list[SrcRange] = Field(default_factory=list)
    applied_groups: list[GroupId]
    duration: Duration
    warnings: list[TimelineWarning]


# ---------------- LANGUAGE side (time phrases, questions, answers) ----------------
@dataclass(frozen=True)
class Span:
    """One time phrase, parsed (app/parser/timeexpr.py builds it; the resolver reads it).

    kind    "point" (at 5:00) or "range"
    anchor  "start": numbers count from the beginning; "end": back from the end ("the last 10 seconds")
    basis   "current" (default) or "original" (only when the user says so)
    end_ms  -1 on a range means "to the end"
    """

    kind: str
    start_ms: int
    end_ms: int
    anchor: str = "start"
    basis: str = "current"


class Option(Strict):
    """One answer to a question. The id is what gets stored, never the label."""

    option_id: str
    label: str


class ContextCaption(Strict):
    caption_id: str
    text: str


class ContextGroup(Strict):
    group_id: str
    instruction: str
    enabled: bool


class ParseContext(Strict):
    """Exactly what the LLM may see besides the instruction. No times of any kind except the
    length, so there is nothing for it to convert. Its canonical JSON hash is the cache version."""

    duration_ms: int
    captions: list[ContextCaption]
    groups: list[ContextGroup]
    speakers: list[str]


class WordView(Strict):
    """A transcript word as the engine sees it: ids and original-time ms only."""

    word_id: str
    text: str
    start_ms: int
    end_ms: int
    speaker: str | None = None


class SentenceView(Strict):
    sentence_id: str
    first_word: str
    last_word: str
    start_ms: int
    end_ms: int
    text: str


class TranscriptView(Strict):
    """Words and sentences, built outside the engine from media.Transcript + SentenceIndex."""

    sha256: str
    words: tuple[WordView, ...]
    sentences: tuple[SentenceView, ...]
    # Findings about the transcript's own data (O1b, O1d), made outside the engine when the
    # session starts. An answer repeats the ones its edit touches; they never change a timeline.
    data_warnings: tuple[TimelineWarning, ...] = ()


class Clarification(Strict):
    """A question instead of an edit. Options carry ids; the answer is stored as an id."""

    question: str
    options: list[Option]
    part_index: int


class PendingQuestion(Strict):
    """A question waiting for the user's next message. Holds everything needed to resolve the
    same instruction again from the start once the answer is known (nothing is half applied)."""

    question: str
    options: list[Option]
    instruction: str
    parse: ParseResult  # the saved reading, so the LLM is not asked again
    choices: dict[int, str]  # part index -> option id, answers already given
    part_index: int  # the part this question is about
    asked: int  # 1 the first time, 2 after one re-ask
    timeline_hash: str  # the question is dropped if the timeline moved on
    kind: Literal["pick_one", "yes_no"]


class PartResult(Strict):
    """How one part of a multi-part instruction went. `asking` = it needs an answer first."""

    index: int
    status: Literal["ok", "failed", "asking"]
    code: str | None = None
    message: str | None = None


class Answer(Strict):
    """What the user is told. Every answer states its time_policy (must-have M7)."""

    status: Literal["applied", "needs_clarification", "rejected"]
    action: Literal["edit", "undo", "redo", "restore", "render"]
    summary: str  # from templates only, never the LLM
    timeline_hash: str
    ops: list[Operation]
    time_policy: Literal["current_output", "original"]
    warnings: list[TimelineWarning]
    code: str | None = None  # the README error code, when rejected
    question: Clarification | None = None
    parts: list[PartResult]
