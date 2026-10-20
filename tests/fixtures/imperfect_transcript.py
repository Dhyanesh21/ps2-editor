"""A CRAFTED Deepgram-shaped answer with imperfect data, for the O1b/O1d warning tests.

Written by hand. Times and confidences are varied on purpose; the tests read the threshold from
the rules and find words by text, so nothing depends on one exact number below.
Deepgram speaker 0/1/2 -> speaker_1/2/3 (A, B, C).

  A  Welcome back to the show.                 clean
  B  Thanks for having me.                     a normal A -> B transition (310 ms gap)
  A  So tell us about the budget for next year?
                                               'budget' under the default threshold,
                                               'for' exactly at it
  B  Sure.                                     starts exactly where 'year?' ends: touching, not
                                               an overlap. A backchannel between finished
                                               sentences: not a swap. Confidence above the default.
  A  Take your time.
  B  We spent most of it on [A: hardware] and travel.
                                               1 word labelled A in the middle of B's sentence,
                                               40 ms either side: a possible label swap
  A  Really?                                   starts 180 ms before 'travel.' ends: overlapping
                                               speech across speakers. Not a swap (both joins
                                               end a sentence).
  B  Yes, really.                              'Yes,' runs 100 ms into 'really.': same speaker,
                                               trimmed only, never reported
  B  The rest went to [A: salaries and rent] mostly.
                                               a 3-word island: over the default word limit
  B  I guess [A: so] anyway.                   a 1-word island with 900 ms gaps: over the
                                               default gap limit
  A  Thanks for coming.
  C  Can I add [B: one] more thing?            a swap between B and C, not involving A
"""

from typing import Any

A, B, C = 0, 1, 2

# (speaker, punctuated word, start s, end s, confidence)
WORDS: list[tuple[int, str, float, float, float]] = [
    (A, "Welcome", 0.00, 0.42, 0.98),
    (A, "back", 0.48, 0.80, 0.95),
    (A, "to", 0.86, 0.98, 0.99),
    (A, "the", 1.02, 1.14, 0.97),
    (A, "show.", 1.18, 1.80, 0.96),
    (B, "Thanks", 2.11, 2.50, 0.93),
    (B, "for", 2.55, 2.71, 0.88),
    (B, "having", 2.76, 3.10, 0.91),
    (B, "me.", 3.15, 3.52, 0.94),
    (A, "So", 4.05, 4.20, 0.90),
    (A, "tell", 4.26, 4.47, 0.92),
    (A, "us", 4.52, 4.66, 0.89),
    (A, "about", 4.71, 5.02, 0.95),
    (A, "the", 5.06, 5.15, 0.97),
    (A, "budget", 5.20, 5.71, 0.47),
    (A, "for", 5.76, 5.90, 0.50),
    (A, "next", 5.95, 6.22, 0.93),
    (A, "year?", 6.27, 6.80, 0.96),
    (B, "Sure.", 6.80, 7.21, 0.53),
    (A, "Take", 7.66, 7.90, 0.91),
    (A, "your", 7.94, 8.10, 0.90),
    (A, "time.", 8.14, 8.62, 0.95),
    (B, "We", 9.30, 9.44, 0.96),
    (B, "spent", 9.48, 9.80, 0.94),
    (B, "most", 9.85, 10.12, 0.90),
    (B, "of", 10.16, 10.25, 0.97),
    (B, "it", 10.29, 10.38, 0.96),
    (B, "on", 10.42, 10.58, 0.95),
    (A, "hardware", 10.62, 11.20, 0.88),
    (B, "and", 11.24, 11.36, 0.93),
    (B, "travel.", 11.40, 12.10, 0.92),
    (A, "Really?", 11.92, 12.40, 0.85),
    (B, "Yes,", 12.70, 13.10, 0.90),
    (B, "really.", 13.00, 13.50, 0.94),
    (B, "The", 14.20, 14.32, 0.96),
    (B, "rest", 14.36, 14.66, 0.93),
    (B, "went", 14.70, 14.92, 0.95),
    (B, "to", 14.96, 15.06, 0.97),
    (A, "salaries", 15.10, 15.62, 0.91),
    (A, "and", 15.66, 15.78, 0.96),
    (A, "rent", 15.82, 16.10, 0.92),
    (B, "mostly.", 16.14, 16.70, 0.90),
    (B, "I", 17.40, 17.50, 0.97),
    (B, "guess", 17.54, 17.80, 0.94),
    (A, "so", 18.70, 18.90, 0.86),
    (B, "anyway.", 19.80, 20.30, 0.92),
    (A, "Thanks", 21.00, 21.30, 0.95),
    (A, "for", 21.34, 21.50, 0.96),
    (A, "coming.", 21.54, 22.00, 0.97),
    (C, "Can", 22.60, 22.80, 0.93),
    (C, "I", 22.84, 22.92, 0.98),
    (C, "add", 22.96, 23.20, 0.94),
    (B, "one", 23.24, 23.40, 0.87),
    (C, "more", 23.44, 23.70, 0.95),
    (C, "thing?", 23.74, 24.20, 0.96),
]


def response() -> dict[str, Any]:
    """The answer as Deepgram's pre-recorded API shapes it (only the fields we read)."""
    words = [
        {
            "word": text.strip(".,?!").lower(),
            "punctuated_word": text,
            "start": start,
            "end": end,
            "confidence": confidence,
            "speaker": speaker,
        }
        for speaker, text, start, end, confidence in WORDS
    ]
    return {"results": {"channels": [{"alternatives": [{"words": words}]}]}}
