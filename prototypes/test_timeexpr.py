from timeexpr import parse, resolve, Span

CASES = [
    # brief hard cases (p.4)
    ("Remove 0:30-0:40", [Span("range", 30000, 40000)]),
    ("add a caption at 5:00", [Span("point", 300000, 300000)]),
    ("cut 80 seconds", None),  # bare duration with no position: not a time span by itself
    ("caption at 80 seconds", [Span("point", 80000, 80000)]),
    ("caption at a minute twenty", [Span("point", 80000, 80000)]),
    ("remove the last 10 seconds", [Span("range", 10000, 0, "end")]),
    # worked example (p.3)
    ("Cut the first 30 seconds", [Span("range", 0, 30000)]),
    ("Speed up from 1:00 to 1:30 by 2x", [Span("range", 60000, 90000)]),
    # more phrasings
    ("cut between 2 minutes and 2 minutes 30 seconds", [Span("range", 120000, 150000)]),
    ("cut from one minute to one minute and a half", [Span("range", 60000, 90000)]),
    ("mute 1:05 to 1:07", [Span("range", 65000, 67000)]),
    ("keep only the first two and a half minutes", [Span("range", 0, 150000)]),
    ("remove everything after 3:10", [Span("range", 190000, -1)]),
    ("cut the final 15 sec", [Span("range", 15000, 0, "end")]),
    ("put a caption at 1:20 in the original", [Span("point", 80000, 80000, "start", "original")]),
    ("trim the first 1m20s", [Span("range", 0, 80000)]),
    ("make it red", []),
    ("speed up the last 10 seconds by 2x", [Span("range", 10000, 0, "end")]),
    ("cut 0:30-0:40 and add a caption at 1:00", [Span("range", 30000, 40000), Span("point", 60000, 60000)]),
    ("remove everything after 90 sec", [Span("range", 90000, -1)]),
    ("cut from twenty five seconds to forty", [Span("range", 25000, 40000)]),
    ("cut from 1:01:05 to 1:02:00", [Span("range", 3665000, 3720000)]),
]

fails = 0
for text, want in CASES:
    got = parse(text)
    if want is None:
        ok = all(s.kind == "point" for s in got) is False or got == []
        want_show = "[] (no position given)"
        ok = got == []
    else:
        ok = got == want
        want_show = want
    print(("PASS " if ok else "FAIL ") + f"{text!r:55} -> {got}")
    if not ok:
        print("      expected", want_show); fails += 1

# resolving end-anchored and open-ended spans needs the current length
assert resolve(Span("range", 10000, 0, "end"), 237000) == (227000, 237000)
assert resolve(Span("range", 190000, -1), 237000) == (190000, 237000)
print("\nresolve() checks passed")

# determinism: parsing the same text 1000 times gives one answer
assert len({tuple(parse("from a minute twenty to 1:45")) for _ in range(1000)}) == 1
print("determinism check passed")
print(f"\n{len(CASES) - fails}/{len(CASES)} cases passed")
