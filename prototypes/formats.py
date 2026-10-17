"""The two formats of the PS2 language engine.

INTENT    = what the user MEANT, in human terms. Produced by the LLM (or our fast-path rules).
            Targets are UNRESOLVED: "the part about pricing", "the first 30 seconds", "that caption".
OPERATION = what the engine DOES, in machine terms. Produced only by our own code (resolver).
            Targets are RESOLVED to original-time ms or word IDs. This is what the history stores.

The LLM never sees or produces an Operation. That is the boundary must-have M4 asks for.
"""
from __future__ import annotations
from typing import Annotated, Literal, Optional, Union
from pydantic import BaseModel, Field, ConfigDict


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------- INTENT side (LLM output) ----------------
class TimeTarget(Strict):
    kind: Literal["time"] = "time"
    time_text: str = Field(description="The exact time phrase copied from the user's words, e.g. 'the first 30 seconds'. Never convert it.")

class WordsTarget(Strict):
    kind: Literal["words"] = "words"
    quote: str = Field(description="Spoken words the user refers to, e.g. 'welcome to the channel'.")

class TopicTarget(Strict):
    kind: Literal["topic"] = "topic"
    query: str = Field(description="Short topic, e.g. 'pricing'.")
    speaker: Optional[Literal["host", "guest", "speaker_1", "speaker_2"]] = None

class CaptionRef(Strict):
    kind: Literal["caption_ref"] = "caption_ref"
    hint: str = Field(description="How the user referred to it: 'that caption', 'the welcome caption'.")

class EditRef(Strict):
    kind: Literal["edit_ref"] = "edit_ref"
    hint: str = Field(description="How the user referred to a past edit: 'the intro', 'the second-to-last cut'.")

class WholeVideo(Strict):
    kind: Literal["whole_video"] = "whole_video"

class VagueTarget(Strict):
    kind: Literal["vague"] = "vague"
    hint: str = Field(description="The vague phrase: 'the boring part', 'make it shorter'.")

Target = Annotated[Union[TimeTarget, WordsTarget, TopicTarget, CaptionRef, EditRef, WholeVideo, VagueTarget],
                   Field(discriminator="kind")]

class Style(Strict):
    color: Optional[str] = None
    size: Optional[Literal["s", "m", "l", "xl", "bigger", "smaller"]] = None
    position: Optional[Literal["bottom", "middle", "top"]] = None

class Intent(Strict):
    op: Literal["cut", "keep_only", "reorder", "speed", "mute", "bleep", "caption", "style_caption",
                "auto_caption", "remove_fillers", "remove_silences", "music", "protect_pause",
                "restore", "undo", "redo", "render", "not_an_edit"]
    target: Optional[Target] = None
    after: Optional[Target] = Field(None, description="reorder only: where the block goes")
    factor: Optional[float] = Field(None, description="speed only, e.g. 2 for 2x, 0.5 for half speed")
    factor_mode: Optional[Literal["absolute", "relative"]] = Field(None, description="'at 3x' = absolute; '3x faster/more' = relative")
    text: Optional[str] = Field(None, description="caption text exactly as the user typed it")
    style: Optional[Style] = None
    min_silence_s: Optional[float] = None
    preset: Optional[Literal["social", "podcast"]] = None
    music_source: Optional[Literal["generated", "uploaded"]] = None
    reason: Optional[str] = Field(None, description="not_an_edit only: why")

class ParseResult(Strict):
    intents: list[Intent] = Field(min_length=1, max_length=5, description="One per part of a multi-part instruction, in order.")


# ---------------- OPERATION side (stored in history, made by our code only) ----------------
class Anchor(Strict):
    source_ref: str = "main"
    first_word: str
    last_word: str

class Provenance(Strict):
    """Why this operation exists: the audit trail the brief's 'say what it did' needs."""
    instruction: str
    matched: Optional[str] = None             # the text span or transcript sentence it resolved to
    time_policy: Literal["current_output", "original"] = "current_output"
    decided_by: Optional[str] = None          # e.g. "decider.pick_one=llm:0.95" or "rule:filler_list"
    snapped_ms: Optional[int] = None          # how far a cut edge moved to land in silence

class OpCut(Strict):
    op: Literal["cut"] = "cut"; src_ms: tuple[int, int]; why: Provenance
class OpSpeed(Strict):
    op: Literal["speed"] = "speed"; src_ms: tuple[int, int]; num: int; den: int; why: Provenance
class OpReorder(Strict):
    op: Literal["reorder"] = "reorder"; block: Anchor; after_word: Optional[str]; why: Provenance  # None = move to start
class OpMute(Strict):
    op: Literal["mute", "bleep"]; anchor: Anchor; why: Provenance
class OpCaption(Strict):
    op: Literal["caption"] = "caption"; caption_id: str; anchor: Anchor; text: str; style: Style; kind: Literal["caption", "auto_caption"] = "caption"; why: Provenance
class OpStyle(Strict):
    op: Literal["style_caption"] = "style_caption"; caption_id: str; style: Style; why: Provenance
class OpProtect(Strict):
    op: Literal["protect_pause"] = "protect_pause"; src_ms: tuple[int, int]; why: Provenance
class OpMusic(Strict):
    op: Literal["music"] = "music"; asset_sha256: str; generated_seed: Optional[int]; placement: Literal["whole_video"] | Anchor; gain_db: float; duck_db: float; why: Provenance

Operation = Annotated[Union[OpCut, OpSpeed, OpReorder, OpMute, OpCaption, OpStyle, OpProtect, OpMusic], Field(discriminator="op")]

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
