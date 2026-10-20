"""apply_instruction (M3, M4, M7): one typed instruction in, one Answer and the next state out.

The pipeline, in order:
  1. pending-question check   is this message the ANSWER to a question we asked?
  2. router (rules)           undo / redo / render / "cut 0:30-0:40" need no LLM
  3. parser (LLM)             Intents only, never times
  4. resolver                 each Intent -> Operations in ORIGINAL ms / word ids, or a question
  5. validator                limits, conflicts, "would remove everything"
  6. decide the outcome       rejected / needs a question / applied
  7. apply as ONE EditGroup, then a summary built from the templates below

Multi-part instructions are all or nothing (ADR-0004). Every part is resolved against the SAME
timeline, the one before the instruction; if any part fails nothing is applied; if one needs an
answer the whole instruction waits, and after the answer it is resolved again from the start.

Pure: no I/O, clock or randomness. The parser, decider and time-phrase reader are passed in
(`Deps`) because the engine may not import app.parser or app.decider. This function never raises
for a bad instruction: every LanguageError and HistoryError becomes a `rejected` Answer.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction
from typing import Literal, Protocol

from app.engine.clarify import (
    NO,
    AnswerDecider,
    check_repeat,
    is_stale,
    match_answer,
    reask,
    start_question,
    with_choice,
)
from app.engine.hashing import timeline_hash
from app.engine.history import (
    History,
    HistoryError,
    add_group,
    enabled_groups,
    redo,
    restore,
    undo,
)
from app.engine.models import (
    Anchor,
    Answer,
    Clarification,
    ContextCaption,
    ContextGroup,
    EditRef,
    Intent,
    MusicRef,
    OpCaption,
    OpCut,
    Operation,
    OpMusic,
    OpMute,
    OpProtect,
    OpReorder,
    OpRole,
    OpSpeed,
    OpStyle,
    ParseContext,
    ParseResult,
    PartResult,
    PendingQuestion,
    Source,
    Span,
    Timeline,
    TimelineWarning,
    TopicTarget,
    TranscriptView,
    VagueTarget,
)
from app.engine.replay import replay
from app.engine.resolver import (
    FILLER_NEXT_TO_BLEEP,
    FILLER_QUESTION,
    FILLER_TOO_SHORT,
    PAUSE_ALREADY_SHORTENED,
    PAUSE_PROTECTED,
    SILENCE_RULE,
    clip,
    filler_items,
    filler_scan,
    format_time,
    music_groups,
    protected_pauses,
    resolve_edit_ref,
    resolve_intent,
    resolve_music_ref,
)
from app.engine.timemap import frame_to_ms, source_to_output
from app.engine.validator import LanguageError, validate_intent, validate_ops

Piece = tuple[int, int]
_ACTIONS = {"undo", "redo", "restore", "render"}

# ---------------- summary templates: the ONLY source of summary text ----------------
CUT_ONE = "Cut {a}-{b} ({basis}). "
CUT_MANY = "Cut {n} parts ({basis}). "
SPEED_ONE = "Sped up {a}-{b} to {x}x ({basis}). "
SPEED_MANY = "Sped up {n} parts to {x}x ({basis}). "
MUTE_ONE = "Muted {a}-{b} ({basis}). "
MUTE_MANY = "Muted {n} parts ({basis}). "
BLEEP_ONE = "Bleeped {a}-{b} ({basis}). "
BLEEP_MANY = "Bleeped {n} parts ({basis}). "
MOVED = "Moved '{text}' to {where}. "
FILLERS_ONE = "Removed 1 filler word ({words}). "
FILLERS_MANY = "Removed {n} filler words ({words}). "
FILLER_SKIPPED = {
    FILLER_NEXT_TO_BLEEP: "Kept '{text}' at {at}: it touches a bleeped word.",
    FILLER_TOO_SHORT: "Kept '{text}' at {at}: it is shorter than one frame.",
}
SILENCE_ONE = "Shortened {what} to 250 ms. "
SILENCE_MANY = "Shortened {n} pauses to 250 ms. "
PROTECTED_ONE = "Protected {what}. "
PROTECTED_MANY = "Protected {n} pauses. "
PAUSE_KEPT = "Kept {what}: it is protected."
ALREADY_SHORTENED = (
    "{what} was already shortened by '{instruction}'. It is protected from now on; restore that "
    "edit to get the full pause back."
)
MUSIC_ADDED = "Added generated background music (seed {seed}). "
CAPTION_ADDED = "Added caption '{text}'{where} ({basis}). "
STYLE_CHANGED = "Changed the style of caption '{text}'. "
NEW_LENGTH = "New length {length}. "
ROLE_SET = "{speaker} is now the {role}. "
WHOSE_LINES = "Those are {what}. "  # 'everything the guest says about X': what was found
CAPTION_HIDDEN = "Caption '{text}' removed: its words were cut."
# ADR-0016: auto captions are told as counts, never one line per caption
AUTO_CAPTIONED_ONE = "Added 1 caption from the transcript ({basis}). "
AUTO_CAPTIONED_MANY = "Added {n} captions from the transcript ({basis}). "
AUTO_WAITING_ONE = "1 more is on words that are cut and stays hidden until they are restored. "
AUTO_WAITING_MANY = "{n} more are on words that are cut and stay hidden until they are restored. "
AUTO_HIDDEN_ONE = "1 auto caption removed: its words were cut."
AUTO_HIDDEN_MANY = "{n} auto captions removed: their words were cut."
BASIS_SHARED = "'original' applies to all {n} times in this instruction."  # ADR-0009
# O1b/O1d (ADR-0014): one line, whatever the count; each finding is in Answer.warnings
DATA_CHECK = "Transcript check: {found} here (see warnings)."
LOW_CONFIDENCE_WORD = "LOW_CONFIDENCE_WORD"
OVERLAPPING_SPEECH = "OVERLAPPING_SPEECH"
POSSIBLE_LABEL_SWAP = "POSSIBLE_LABEL_SWAP"
DATA_FOUND = {  # code -> (one, many), in the order the summary names them
    LOW_CONFIDENCE_WORD: ("1 low-confidence word", "{n} low-confidence words"),
    OVERLAPPING_SPEECH: ("1 overlap of two speakers", "{n} overlaps of two speakers"),
    POSSIBLE_LABEL_SWAP: ("1 possible speaker-label swap", "{n} possible speaker-label swaps"),
}
UNDID, REDID, RESTORED = (
    "Undid: {instruction}.",
    "Redid: {instruction}.",
    "Restored: {instruction}.",
)
KEPT_MUSIC = "The music stays."
MUSIC_NOT_KEPT = (
    "That edit also added the music: undoing it would remove the music you want to keep"
)
RENDER_REQUESTED = "Render requested."
REJECTED_PARTS = "Nothing was applied. {failed} of {total} parts could not be done: {reasons}"


# ---------------- what the caller provides ----------------
class IntentParser(Protocol):
    def parse(self, instruction: str, context: ParseContext) -> ParseResult: ...


class Decider(AnswerDecider, Protocol):
    def score(self, query: str, candidates: Sequence[tuple[str, str]]) -> dict[str, float]: ...

    def yes_no_many(
        self, question: str, items: Sequence[tuple[str, str]]
    ) -> dict[str, bool | None]: ...


@dataclass(frozen=True)
class SessionState:
    """Everything that carries from one instruction to the next."""

    source: Source
    transcript_sha256: str
    view: TranscriptView
    history: History
    pending: PendingQuestion | None


@dataclass(frozen=True)
class Deps:
    route: Callable[[str], ParseResult | None]
    parser: IntentParser
    decider: Decider
    parse_time: Callable[[str], list[Span]]
    # query -> sentence_id -> similarity, from vectors made at intake (A2c); None: ask the decider
    topic_scores: Callable[[str], Mapping[str, float]] | None = None


Outcome = tuple[Answer, SessionState]


def build_context(state: SessionState, timeline: Timeline) -> ParseContext:
    """What the LLM may see besides the instruction: ids, text, the length. No other times."""
    return ParseContext(
        duration_ms=timeline.duration.ms,
        captions=[ContextCaption(caption_id=c.caption_id, text=c.text) for c in timeline.captions],
        groups=[
            ContextGroup(group_id=g.group_id, instruction=g.instruction, enabled=g.enabled)
            for g in state.history.groups
        ],
        speakers=sorted({w.speaker for w in state.view.words if w.speaker}),
    )


def _replay(state: SessionState, history: History) -> Timeline:
    words = {w.word_id: (w.start_ms, w.end_ms) for w in state.view.words}
    order = [w.word_id for w in state.view.words]
    return replay(state.source, state.transcript_sha256, words, order, enabled_groups(history))


# ---------------- the entry point ----------------
def apply_instruction(state: SessionState, instruction: str, deps: Deps) -> Outcome:
    timeline = _replay(state, state.history)
    now = timeline_hash(timeline)
    pending = state.pending
    if pending is not None and is_stale(pending, now):
        pending = None  # the timeline moved on since we asked: read this as a new instruction
    state = replace(state, pending=None)  # kept only if we ask again
    policy = _policy(instruction, deps)
    try:
        return _handle(state, instruction, deps, timeline, now, pending)
    except HistoryError as error:
        return _rejected(state, now, policy, error.code, _history_message(error.code))
    except LanguageError as error:
        return _rejected(state, now, policy, error.code, error.message)


def _handle(
    state: SessionState,
    instruction: str,
    deps: Deps,
    timeline: Timeline,
    now: str,
    pending: PendingQuestion | None,
) -> Outcome:
    choices: dict[int, str] = {}
    confirmed = False
    routed = deps.route(instruction)
    if pending is not None and routed is None:
        choice = match_answer(instruction, pending, deps.decider, deps.parse_time)
        if choice is None:  # ask once more, or raise ANSWER_NOT_UNDERSTOOD
            return _ask(state, reask(pending), timeline, now, deps)
        instruction, parse = pending.instruction, pending.parse
        if pending.kind == "yes_no":
            if choice == NO:
                raise LanguageError("CANCELLED", "OK, nothing was changed")
            choices, confirmed = pending.choices, True
        else:
            choices = with_choice(pending, choice)
    else:
        # a command typed while a question waits (undo, render...) drops the question
        parse = routed or deps.parser.parse(instruction, build_context(state, timeline))
    if any(intent.op in _ACTIONS for intent in parse.intents):
        if len(parse.intents) > 1:
            raise LanguageError("UNSUPPORTED", "Say undo, redo, restore or render on its own")
        return _action(state, instruction, parse, deps, timeline, now, choices)
    return _edit(state, instruction, parse, deps, timeline, now, choices, confirmed)


# ---------------- undo / redo / restore / render ----------------
def _action(
    state: SessionState,
    instruction: str,
    parse: ParseResult,
    deps: Deps,
    timeline: Timeline,
    now: str,
    choices: dict[int, str],
) -> Outcome:
    intent, history = parse.intents[0], state.history
    policy = _policy(instruction, deps)
    if intent.op == "render":
        return _applied(state, history, timeline, now, "render", RENDER_REQUESTED, [], policy)
    kept = _music_to_keep(intent.keep, history)
    if intent.op == "undo" and intent.target is None:
        new = undo(history)
        group_id, template, action = history.done[-1].group_id, UNDID, "undo"
    elif intent.op == "redo":
        new = redo(history)
        group_id, template, action = history.undone[-1].group_id, REDID, "redo"
    else:  # restore, or an undo that names its edit ("undo the second-to-last cut"): one group off
        target = intent.target if intent.target is not None else EditRef(hint="that edit")
        if isinstance(target, VagueTarget):  # only past edits can be put back: the hint names one
            target = EditRef(hint=target.hint)
        found: str | Clarification
        if isinstance(target, MusicRef):  # "remove the music": switch its group off
            found = resolve_music_ref(
                target,
                instruction=instruction,
                part_index=0,
                history=history,
                choice=choices.get(0),
            )
        elif isinstance(target, EditRef):
            found = resolve_edit_ref(
                target,
                instruction=instruction,
                part_index=0,
                history=history,
                choice=choices.get(0),
            )
        else:
            raise LanguageError(
                "UNSUPPORTED", "Say which edit to put back, for example 'that edit'"
            )
        if isinstance(found, Clarification):
            question = start_question(
                found, instruction=instruction, parse=parse, choices=choices, timeline_hash=now
            )
            return _ask(state, question, timeline, now, deps)
        template = UNDID if intent.op == "undo" else RESTORED
        new, group_id, action = restore(history, found), found, "restore"
    if any(not g.enabled for g in new.groups if g.group_id in kept):
        raise LanguageError("CONFLICTS_WITH_EDIT", MUSIC_NOT_KEPT)
    said = next(g.instruction for g in history.groups if g.group_id == group_id)
    summary = template.format(instruction=said) + (f" {KEPT_MUSIC}" if kept else "")
    return _applied(
        state,
        new,
        timeline,
        now,
        action,
        summary,
        [],
        policy,
        group_id,
    )


def _music_to_keep(keep: MusicRef | None, history: History) -> set[str]:
    """'... but keep the music': the music groups that must still be on afterwards.

    Undo, redo and restore switch one whole group, so the music is only lost when that group
    is itself a music group; the caller compares before and after and refuses that case.
    """
    if keep is None:
        return set()
    groups = music_groups(history)
    if not groups:
        raise LanguageError("NOTHING_TO_TARGET", f"There is no music to keep ('{keep.hint}')")
    return {g.group_id for g in groups}


def _history_message(code: str) -> str:
    return {
        "NOTHING_TO_UNDO": "There is nothing to undo",
        "NOTHING_TO_REDO": "There is nothing to redo",
        "GROUP_STATE_UNCHANGED": "That edit is already switched off",
        "UNKNOWN_GROUP": "I could not find that edit",
    }.get(code, "That cannot be done")


# ---------------- an edit: resolve every part, then decide ----------------
def _edit(
    state: SessionState,
    instruction: str,
    parse: ParseResult,
    deps: Deps,
    timeline: Timeline,
    now: str,
    choices: dict[int, str],
    confirmed: bool,
) -> Outcome:
    policy = _policy(instruction, deps)
    carried: list[Operation] = []  # ops of the parts done so far
    failures: dict[int, LanguageError] = {}
    questions: dict[int, Clarification] = {}
    for index, intent in enumerate(parse.intents):
        offsets = (
            sum(1 for op in carried if isinstance(op, OpCaption)),
            sum(1 for op in carried if isinstance(op, OpMusic)),
        )
        try:
            validate_intent(intent)
            found = _resolve(state, instruction, index, intent, deps, timeline, choices, offsets)
            if isinstance(found, Clarification):
                questions[index] = found
            else:
                validate_ops(found, timeline=timeline, view=state.view, siblings=carried)
                carried.extend(found)
        except LanguageError as error:
            failures[index] = error

    parts = [_part(i, failures, questions) for i in range(len(parse.intents))]
    if failures:
        first = failures[min(failures)]
        message = first.message if len(parts) == 1 else _rejected_summary(failures, len(parts))
        return _rejected(state, now, policy, first.code, message, parts)
    if questions:
        question = start_question(
            questions[min(questions)],
            instruction=instruction,
            parse=parse,
            choices=choices,
            timeline_hash=now,
        )
        return _ask(state, question, timeline, now, deps, parts)
    if not confirmed:
        repeat = check_repeat(instruction, state.history, carried)  # may raise CONFLICTS_WITH_EDIT
        if repeat is not None:
            question = start_question(
                repeat, instruction=instruction, parse=parse, choices=choices, timeline_hash=now
            )
            return _ask(state, question, timeline, now, deps, parts)
    history = add_group(state.history, instruction, carried)
    group_id = history.groups[-1].group_id
    notes = _basis_notes(instruction, deps, policy, group_id)
    notes += _skip_notes(parse, timeline, state.view, group_id)
    notes += _pause_notes(parse, carried, timeline, state, group_id)
    return _applied(
        state,
        history,
        timeline,
        now,
        "edit",
        None,
        carried,
        policy,
        group_id,
        parts,
        instruction,
        notes,
        _data_notes(carried, state.view, group_id),
    )


def _resolve(
    state: SessionState,
    instruction: str,
    index: int,
    intent: Intent,
    deps: Deps,
    timeline: Timeline,
    choices: dict[int, str],
    offsets: tuple[int, int],
) -> list[Operation] | Clarification:
    def resolve(
        scores: Mapping[str, float] | None,
        scored_by: Literal["decider", "embed"] = "decider",
        flagged: Sequence[str] = (),
    ) -> list[Operation] | Clarification:
        return resolve_intent(
            intent,
            instruction=instruction,
            part_index=index,
            timeline=timeline,
            view=state.view,
            history=state.history,
            parse_time=deps.parse_time,
            choice=choices.get(index),
            scores=scores,
            scored_by=scored_by,
            caption_offset=offsets[0],
            music_offset=offsets[1],
            flagged=flagged,
        )

    if intent.op == "remove_fillers" and choices.get(index) is None:
        # every ambiguous 'like' / 'you know' in ONE decider call; after the user's answer the
        # choice itself names the phrases, so the decider is not asked again
        items = filler_items(intent, timeline, state.view)
        said = deps.decider.yes_no_many(FILLER_QUESTION, items) if items else {}
        return resolve(None, flagged=[i for i, _ in items if said.get(i) is not False])
    if isinstance(intent.target, TopicTarget) and deps.topic_scores is not None:
        # sentences were embedded at intake: word hits and meaning hits are shown together
        return resolve(deps.topic_scores(intent.target.query), "embed")
    try:
        return resolve(None)
    except LanguageError as error:
        target = intent.target
        if error.code != "NOTHING_TO_TARGET" or not isinstance(target, TopicTarget):
            raise
    # no sentence uses the topic word: let the decider rank them by meaning ("price" -> "cost")
    sentences = [(s.sentence_id, s.text) for s in state.view.sentences]
    return resolve(deps.decider.score(target.query, sentences))


def _part(
    index: int, failures: dict[int, LanguageError], questions: dict[int, Clarification]
) -> PartResult:
    if index in failures:
        return PartResult(
            index=index, status="failed", code=failures[index].code, message=failures[index].message
        )
    return PartResult(index=index, status="asking" if index in questions else "ok")


def _rejected_summary(failures: dict[int, LanguageError], total: int) -> str:
    reasons = "; ".join(f"part {i + 1}: {e.message}" for i, e in sorted(failures.items()))
    return REJECTED_PARTS.format(failed=len(failures), total=total, reasons=reasons)


# ---------------- building the Answers ----------------
def _policy(instruction: str, deps: Deps) -> str:
    """'original' only when the user says so ("in the original"); otherwise current time."""
    try:
        said = any(span.basis == "original" for span in deps.parse_time(instruction))
    except ValueError:
        said = False
    return "original" if said else "current_output"


def _basis_notes(instruction: str, deps: Deps, policy: str, group_id: str) -> list[TimelineWarning]:
    """One basis per instruction (ADR-0009): when 'original' was said and there are several
    times, every one of them was read as original time, and the user is told so."""
    if policy != "original":
        return []
    try:
        count = len(deps.parse_time(instruction))
    except ValueError:
        return []
    if count < 2:
        return []
    message = BASIS_SHARED.format(n=count)
    return [TimelineWarning(code="TIME_BASIS_SHARED", message=message, group_id=group_id)]


def _skip_notes(
    parse: ParseResult, timeline: Timeline, view: TranscriptView, group_id: str
) -> list[TimelineWarning]:
    """Fillers kept on purpose (next to a bleep, under a frame): the user is told each one."""
    if not any(intent.op == "remove_fillers" for intent in parse.intents):
        return []
    return [
        TimelineWarning(
            code=code,
            message=FILLER_SKIPPED[code].format(text=f.text, at=format_time(f.played)),
            group_id=group_id,
            word_ids=list(f.word_ids),
        )
        for f, code in filler_scan(timeline, view).skipped
    ]


def _pause_notes(
    parse: ParseResult,
    ops: Sequence[Operation],
    timeline: Timeline,
    state: SessionState,
    group_id: str,
) -> list[TimelineWarning]:
    """Pauses shortening skipped because they are protected, and pauses protected only after an
    earlier edit shortened them (protection never un-cuts: the user is told how to get it back)."""
    notes = [
        TimelineWarning(
            code=PAUSE_PROTECTED, message=PAUSE_KEPT.format(what=what), group_id=group_id
        )
        for intent in parse.intents
        if intent.op == "remove_silences"
        for what in protected_pauses(intent, timeline, state.view, state.history)
    ]
    shortening = [
        (group.instruction, op.src_ms)
        for group in enabled_groups(state.history)
        for op in group.ops
        if isinstance(op, OpCut) and (op.why.decided_by or "").startswith(SILENCE_RULE)
    ]
    for op in ops:
        if not isinstance(op, OpProtect):
            continue
        hit = [said for said, (a, b) in shortening if a < op.src_ms[1] and op.src_ms[0] < b]
        if hit:
            what = op.why.matched or "That pause"
            message = ALREADY_SHORTENED.format(what=what[0].upper() + what[1:], instruction=hit[-1])
            notes.append(
                TimelineWarning(code=PAUSE_ALREADY_SHORTENED, message=message, group_id=group_id)
            )
    return notes


def _rejected(
    state: SessionState,
    now: str,
    policy: str,
    code: str,
    message: str,
    parts: list[PartResult] | None = None,
) -> Outcome:
    answer = Answer(
        status="rejected",
        action="edit",
        summary=message,
        timeline_hash=now,
        ops=[],
        time_policy=policy,  # type: ignore[arg-type]
        warnings=[],
        code=code,
        parts=parts or [],
    )
    return answer, replace(state, pending=None)


def _ask(
    state: SessionState,
    pending: PendingQuestion,
    timeline: Timeline,
    now: str,
    deps: Deps,
    parts: list[PartResult] | None = None,
) -> Outcome:
    question = Clarification(
        question=pending.question, options=pending.options, part_index=pending.part_index
    )
    answer = Answer(
        status="needs_clarification",
        action="edit",
        summary=pending.question,
        timeline_hash=now,
        ops=[],
        time_policy=_policy(pending.instruction, deps),  # type: ignore[arg-type]
        warnings=[],
        question=question,
        parts=parts or [],
    )
    return answer, replace(state, pending=pending)


def _applied(
    state: SessionState,
    history: History,
    before: Timeline,
    now: str,
    action: str,
    summary: str | None,
    ops: list[Operation],
    policy: str,
    group_id: str | None = None,
    parts: list[PartResult] | None = None,
    instruction: str = "",
    notes: list[TimelineWarning] | None = None,
    data: list[TimelineWarning] | None = None,
) -> Outcome:
    after = _replay(state, history)
    hidden = _hidden_captions(before, after, group_id)
    told = [*hidden, *(notes or [])]  # warnings the summary also says in words
    data = data or []  # transcript findings: counted in one line, never spelt out
    new_warnings = [w for w in after.warnings if w not in before.warnings]
    if summary is None:
        summary = _summarise(ops, before, after, state.view, policy == "original")
    text = " ".join([summary.strip(), *(w.message for w in told), *_data_line(data)])
    answer = Answer(
        status="applied",
        action=action,  # type: ignore[arg-type]
        summary=text,
        timeline_hash=timeline_hash(after),
        ops=ops,
        time_policy=policy,  # type: ignore[arg-type]
        warnings=[*new_warnings, *told, *data],
        parts=parts or [],
    )
    return answer, replace(state, history=history, pending=None)


def _data_notes(
    ops: Sequence[Operation], view: TranscriptView, group_id: str
) -> list[TimelineWarning]:
    """The session's transcript findings (O1b, O1d) that this edit touches, and no others.

    An op touches a finding when its original range meets one of the finding's words. Roles
    move no frame: they touch the label swaps their speaker is part of (the island's label or
    the label around it), so naming a speaker says where its labels look wrong."""
    if not view.data_warnings:
        return []
    position = {w.word_id: i for i, w in enumerate(view.words)}
    ranges: list[tuple[int, int]] = []
    speakers: set[str] = set()
    for op in ops:
        if isinstance(op, OpCut | OpSpeed):
            ranges.append(op.src_ms)
        elif isinstance(op, OpMute | OpCaption):
            ranges.append(_anchor_ms(view, position, op.anchor))
        elif isinstance(op, OpReorder):
            ranges.append(_anchor_ms(view, position, op.block))
        elif isinstance(op, OpRole):
            speakers.add(op.speaker)

    def touched(warning: TimelineWarning) -> bool:
        words = [view.words[position[i]] for i in warning.word_ids or [] if i in position]
        if any(a < w.end_ms and w.start_ms < b for w in words for a, b in ranges):
            return True
        if warning.code != POSSIBLE_LABEL_SWAP or not words or not speakers:
            return False
        first = position[words[0].word_id]
        around = view.words[first - 1].speaker if first > 0 else None
        return bool({words[0].speaker, around} & speakers)

    return [w.model_copy(update={"group_id": group_id}) for w in view.data_warnings if touched(w)]


def _anchor_ms(view: TranscriptView, position: dict[str, int], anchor: Anchor) -> tuple[int, int]:
    first, last = position[anchor.first_word], position[anchor.last_word]
    return view.words[first].start_ms, view.words[last].end_ms


def _data_line(data: Sequence[TimelineWarning]) -> list[str]:
    counts = [(code, sum(w.code == code for w in data)) for code in DATA_FOUND]
    found = [
        DATA_FOUND[code][0] if n == 1 else DATA_FOUND[code][1].format(n=n)
        for code, n in counts
        if n
    ]
    return [DATA_CHECK.format(found=", ".join(found))] if found else []


def _hidden_captions(
    before: Timeline, after: Timeline, group_id: str | None
) -> list[TimelineWarning]:
    """Captions that were showing and are now hidden because their words were cut. Auto
    captions are counted in one warning: a cut can hide dozens of them."""
    was = {c.caption_id: c.status for c in before.captions}
    gone = [
        c
        for c in after.captions
        if c.status == "hidden" and was.get(c.caption_id, "hidden") != "hidden"
    ]
    warnings = [
        TimelineWarning(
            code="CAPTION_HIDDEN", message=CAPTION_HIDDEN.format(text=c.text), group_id=group_id
        )
        for c in gone
        if c.kind != "auto_caption"
    ]
    autos = sum(1 for c in gone if c.kind == "auto_caption")
    if autos:
        message = AUTO_HIDDEN_ONE if autos == 1 else AUTO_HIDDEN_MANY.format(n=autos)
        warnings.append(TimelineWarning(code="CAPTION_HIDDEN", message=message, group_id=group_id))
    return warnings


# ---------------- summaries ----------------
def _summarise(
    ops: Sequence[Operation],
    before: Timeline,
    after: Timeline,
    view: TranscriptView,
    original: bool,
) -> str:
    """Templated text. Ranges are printed in the time the user spoke in: CURRENT time, i.e. the
    timeline before this instruction, unless they said 'original'."""
    basis = "original time" if original else "current time"
    fps = Fraction(before.source.fps.num, before.source.fps.den)
    words = {w.word_id: (w.start_ms, w.end_ms) for w in view.words}
    said = {w.word_id: w.text for w in view.words}

    def spans(pieces: Sequence[Piece]) -> list[Piece]:
        return _merge(list(pieces)) if original else _current_spans(before, pieces, fps)

    text = ""
    all_cuts = [op for op in ops if isinstance(op, OpCut)]
    fillers = [op for op in all_cuts if _is_filler(op)]
    pauses = [op for op in all_cuts if (op.why.decided_by or "").startswith(SILENCE_RULE)]
    cuts = [op.src_ms for op in all_cuts if op not in fillers and op not in pauses]
    if cuts:
        text += _range_sentence(spans(cuts), CUT_ONE, CUT_MANY, basis)
        text += _whose_lines([op for op in all_cuts if op not in fillers and op not in pauses])
    if fillers:
        removed = ", ".join(sorted({_plain(op.why.matched or "") for op in fillers}))
        template = FILLERS_MANY if len(fillers) > 1 else FILLERS_ONE
        text += template.format(n=len(fillers), words=removed)
    text += _counted(pauses, SILENCE_ONE, SILENCE_MANY)
    text += _counted([op for op in ops if isinstance(op, OpProtect)], PROTECTED_ONE, PROTECTED_MANY)
    by_factor: dict[Fraction, list[Piece]] = {}
    for op in ops:
        if isinstance(op, OpSpeed):
            by_factor.setdefault(Fraction(op.num, op.den), []).append(op.src_ms)
    for factor, pieces in by_factor.items():
        text += _range_sentence(spans(pieces), SPEED_ONE, SPEED_MANY, basis, x=_times(factor))
    for kind, one, many in (("mute", MUTE_ONE, MUTE_MANY), ("bleep", BLEEP_ONE, BLEEP_MANY)):
        hit = [
            (words[op.anchor.first_word][0], words[op.anchor.last_word][1])
            for op in ops
            if isinstance(op, OpMute) and op.op == kind
        ]
        if hit:
            text += _range_sentence(spans(hit), one, many, basis)
            text += _whose_lines([op for op in ops if isinstance(op, OpMute) and op.op == kind])
    shown = {c.caption_id: c for c in after.captions}
    autos = [op for op in ops if isinstance(op, OpCaption) and op.kind == "auto_caption"]
    if autos:
        on = sum(1 for op in autos if shown[op.caption_id].status != "hidden")
        one, many = AUTO_CAPTIONED_ONE, AUTO_CAPTIONED_MANY
        text += (one if on == 1 else many).format(n=on, basis=basis)
        if len(autos) > on:
            waiting = len(autos) - on
            text += AUTO_WAITING_ONE if waiting == 1 else AUTO_WAITING_MANY.format(n=waiting)
    for op in ops:
        if isinstance(op, OpCaption) and op.kind == "auto_caption":
            continue
        if isinstance(op, OpCaption):
            cap = shown.get(op.caption_id)
            start = cap.out_in_frame if cap is not None else None
            where = f" at {format_time(frame_to_ms(start, fps))}" if start is not None else ""
            text += CAPTION_ADDED.format(text=op.text, where=where, basis=basis)
        elif isinstance(op, OpStyle):
            known = {c.caption_id: c.text for c in before.captions}
            text += STYLE_CHANGED.format(text=known.get(op.caption_id, op.caption_id))
        elif isinstance(op, OpReorder):
            where = "the start" if op.after_word is None else f"after '{said[op.after_word]}'"
            text += MOVED.format(text=_words_text(view, op.block), where=where)
        elif isinstance(op, OpMusic):
            text += MUSIC_ADDED.format(seed=op.generated_seed)
        elif isinstance(op, OpRole):
            text += ROLE_SET.format(
                speaker=op.speaker.replace("speaker_", "Speaker "), role=op.role
            )
    if all_cuts or by_factor:
        text += NEW_LENGTH.format(length=format_time(after.duration.ms))
    return text.strip()


def _whose_lines(ops: Sequence[OpCut | OpMute]) -> str:
    """The resolver's own count of the sentences a speaker or 'everything' topic edit took."""
    named = {
        op.why.matched or ""
        for op in ops
        if (op.why.decided_by or "").startswith(("speaker:", "topic:all"))
    }
    return "".join(WHOSE_LINES.format(what=what) for what in sorted(named))


def _counted(ops: Sequence[OpCut | OpProtect], one: str, many: str) -> str:
    """One sentence for pauses: one op per piece, so they are counted by what they matched."""
    named = list(dict.fromkeys(op.why.matched or "" for op in ops))
    if not named:
        return ""
    return one.format(what=named[0]) if len(named) == 1 else many.format(n=len(named))


def _is_filler(op: OpCut) -> bool:
    decided = op.why.decided_by or ""
    return decided == "rule:filler_list" or decided.startswith("decider.yes_no")


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9' ]", "", text.lower()).split())


def _words_text(view: TranscriptView, block: Anchor) -> str:
    ids = [w.word_id for w in view.words]
    first, last = ids.index(block.first_word), ids.index(block.last_word)
    return clip(" ".join(w.text for w in view.words[first : last + 1]))


def _range_sentence(found: Sequence[Piece], one: str, many: str, basis: str, x: str = "") -> str:
    if len(found) == 1:
        return one.format(a=format_time(found[0][0]), b=format_time(found[0][1]), x=x, basis=basis)
    return many.format(n=len(found), x=x, basis=basis)


def _times(factor: Fraction) -> str:
    """2 -> '2', 3/2 -> '1.5', 1/4 -> '0.25' (display only, never used as a number)."""
    shown = f"{Decimal(factor.numerator) / Decimal(factor.denominator):.2f}"
    return shown.rstrip("0").rstrip(".")


def _merge(pieces: list[Piece]) -> list[Piece]:
    merged: list[Piece] = []
    for start, end in sorted(pieces):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _current_spans(timeline: Timeline, pieces: Sequence[Piece], fps: Fraction) -> list[Piece]:
    """Original-time pieces -> the stretches of CURRENT time they were playing in, merged where
    they touch (a cut over an earlier cut is two pieces but one range to the user)."""
    found: list[Piece] = []
    for first, last in pieces:
        for seg in timeline.segments:
            low, high = max(first, seg.src_in_ms), min(last, seg.src_out_ms)
            if low >= high:
                continue
            seg_start = frame_to_ms(seg.out_in_frame, fps)
            seg_end = frame_to_ms(seg.out_out_frame, fps)
            start = (
                seg_start if low == seg.src_in_ms else _inside(low, timeline, seg_start, seg_end)
            )
            end = seg_end if high == seg.src_out_ms else _inside(high, timeline, seg_start, seg_end)
            if start is not None and end is not None:
                found.append((start, end))
    return _merge(found)


def _inside(src_ms: int, timeline: Timeline, low: int, high: int) -> int | None:
    return next((ms for ms in source_to_output(src_ms, timeline) if low <= ms <= high), None)
