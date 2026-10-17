"""Brief examples copied from prototypes/examples.py (which writes a file on import, so tests
must not import it). Each entry: (instruction, parse-result JSON, stored EditGroup JSON or None)."""

from typing import Any


def _why(instr: str, **kw: Any) -> dict[str, Any]:
    return {"instruction": instr, **kw}


def _t(text: str) -> dict[str, str]:
    return {"kind": "time", "time_text": text}


EXAMPLES: list[tuple[str, dict[str, Any], dict[str, Any] | None]] = [
    (
        "Cut the first 30 seconds",
        {"intents": [{"op": "cut", "target": _t("the first 30 seconds")}]},
        {
            "group_id": "g_0002",
            "seq": 2,
            "instruction": "Cut the first 30 seconds",
            "ops": [
                {
                    "op": "cut",
                    "src_ms": [0, 29960],
                    "why": _why(
                        "Cut the first 30 seconds",
                        matched="current 0:00–0:30 = original 0–30000",
                        snapped_ms=-40,
                    ),
                }
            ],
        },
    ),
    (
        "Remove the part about pricing (answer: the second one)",
        {"intents": [{"op": "cut", "target": {"kind": "topic", "query": "pricing"}}]},
        {
            "group_id": "g_0003",
            "seq": 3,
            "instruction": "Remove the part about pricing",
            "ops": [
                {
                    "op": "cut",
                    "src_ms": [160000, 178000],
                    "why": _why(
                        "Remove the part about pricing",
                        matched="s_31 'so the cost model changed…'",
                        decided_by="clarification q_17 → option 2 (decider.pick_one=llm:0.95)",
                    ),
                }
            ],
        },
    ),
    (
        "Add a caption 'Welcome!' when I say welcome to the channel",
        {
            "intents": [
                {
                    "op": "caption",
                    "target": {"kind": "words", "quote": "welcome to the channel"},
                    "text": "Welcome!",
                }
            ]
        },
        {
            "group_id": "g_0001",
            "seq": 1,
            "instruction": "Add a caption 'Welcome!' when I say welcome to the channel",
            "ops": [
                {
                    "op": "caption",
                    "caption_id": "cap_0001",
                    "anchor": {"first_word": "w_0118", "last_word": "w_0121"},
                    "text": "Welcome!",
                    "style": {"color": "white", "size": "m"},
                    "why": _why(
                        "Add a caption…",
                        matched="w_0118–w_0121 'welcome to the channel' (exact match, 1 occurrence)",
                    ),
                }
            ],
        },
    ),
    (
        "Speed up from 1:00 to 1:30 by 2x",
        {
            "intents": [
                {
                    "op": "speed",
                    "target": _t("from 1:00 to 1:30"),
                    "factor": 2,
                    "factor_mode": "absolute",
                }
            ]
        },
        {
            "group_id": "g_0004",
            "seq": 4,
            "instruction": "Speed up from 1:00 to 1:30 by 2x",
            "ops": [
                {
                    "op": "speed",
                    "src_ms": [90000, 120000],
                    "num": 2,
                    "den": 1,
                    "why": _why(
                        "Speed up from 1:00 to 1:30 by 2x",
                        matched="current 1:00–1:30 = original 1:30–2:00",
                    ),
                }
            ],
        },
    ),
    (
        "Bleep the word 'damn' at 2:14",
        {"intents": [{"op": "bleep", "target": {"kind": "words", "quote": "damn"}}]},
        {
            "group_id": "g_0005",
            "seq": 5,
            "instruction": "Bleep the word 'damn' at 2:14",
            "ops": [
                {
                    "op": "bleep",
                    "anchor": {"first_word": "w_0402", "last_word": "w_0402"},
                    "why": _why(
                        "Bleep the word 'damn' at 2:14",
                        matched="w_0402 'damn' conf 0.93 (the occurrence nearest 2:14)",
                    ),
                }
            ],
        },
    ),
    (
        "Remove the filler words",
        {"intents": [{"op": "remove_fillers"}]},
        {
            "group_id": "g_0006",
            "seq": 6,
            "instruction": "Remove the filler words",
            "ops": [
                {
                    "op": "cut",
                    "src_ms": [43080, 43340],
                    "why": _why(
                        "Remove the filler words",
                        matched="w_0124 'um'",
                        decided_by="rule:filler_list",
                    ),
                },
                {
                    "op": "cut",
                    "src_ms": [61210, 61470],
                    "why": _why(
                        "Remove the filler words",
                        matched="w_0177 'like'",
                        decided_by="decider.yes_no=llm:0.91 (filler)",
                    ),
                },
            ],
        },
    ),
    (
        "Remove silences longer than 2 seconds",
        {"intents": [{"op": "remove_silences", "min_silence_s": 2}]},
        {
            "group_id": "g_0007",
            "seq": 7,
            "instruction": "Remove silences longer than 2 seconds",
            "ops": [
                {
                    "op": "cut",
                    "src_ms": [101250, 103650],
                    "why": _why(
                        "Remove silences longer than 2 seconds",
                        matched="silence 101000–103900, shortened to 250 ms (D11)",
                    ),
                }
            ],
        },
    ),
    (
        "Move the part about my old job to the start",
        {
            "intents": [
                {
                    "op": "reorder",
                    "target": {"kind": "topic", "query": "my old job"},
                    "after": _t("the start"),
                }
            ]
        },
        {
            "group_id": "g_0008",
            "seq": 8,
            "instruction": "Move the part about my old job to the start",
            "ops": [
                {
                    "op": "reorder",
                    "block": {"first_word": "w_0610", "last_word": "w_0688"},
                    "after_word": None,
                    "why": _why(
                        "Move the part about my old job…", matched="sentences s_48–s_51 (one match)"
                    ),
                }
            ],
        },
    ),
    (
        "Actually, put the intro back",
        {"intents": [{"op": "restore", "target": {"kind": "edit_ref", "hint": "the intro"}}]},
        None,
    ),
    ("Undo", {"intents": [{"op": "undo"}]}, None),
    ("Redo", {"intents": [{"op": "redo"}]}, None),
    (
        "Make that caption red",
        {
            "intents": [
                {
                    "op": "style_caption",
                    "target": {"kind": "caption_ref", "hint": "that caption"},
                    "style": {"color": "red"},
                }
            ]
        },
        {
            "group_id": "g_0009",
            "seq": 9,
            "instruction": "Make that caption red",
            "ops": [
                {
                    "op": "style_caption",
                    "caption_id": "cap_0001",
                    "style": {"color": "red"},
                    "why": _why(
                        "Make that caption red", matched="cap_0001 'Welcome!' (only caption)"
                    ),
                }
            ],
        },
    ),
    (
        "Make it 3x faster",
        {
            "intents": [
                {
                    "op": "speed",
                    "target": {"kind": "edit_ref", "hint": "it"},
                    "factor": 3,
                    "factor_mode": "relative",
                }
            ]
        },
        None,
    ),
    (
        "Cut 0:30-0:40, add a caption 'Hi' at 1:00 and speed up 10x",
        {
            "intents": [
                {"op": "cut", "target": _t("0:30-0:40")},
                {"op": "caption", "target": _t("at 1:00"), "text": "Hi"},
                {
                    "op": "speed",
                    "target": {"kind": "whole_video"},
                    "factor": 10,
                    "factor_mode": "absolute",
                },
            ]
        },
        None,
    ),
    (
        "Remove the boring part",
        {"intents": [{"op": "cut", "target": {"kind": "vague", "hint": "the boring part"}}]},
        None,
    ),
    (
        "Write me a poem",
        {"intents": [{"op": "not_an_edit", "reason": "not a video editing request"}]},
        None,
    ),
]
