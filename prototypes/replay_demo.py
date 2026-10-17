"""Tiny prototype of the PS2 timeline replay, used to check the worked example.

Pure functions only: original video + list of edit groups (with on/off flags) -> timeline.
Times are whole milliseconds in ORIGINAL (source) time; frames are whole numbers.
"""
from fractions import Fraction
import hashlib, json, sys

FPS = Fraction(30, 1)          # use Fraction(30000, 1001) for 29.97
SOURCE_MS = 300_000            # a 5:00 test video

# Transcript (only the words this demo needs). Word IDs never change.
WORDS = {
    "w_0118": (42010, 42390, "welcome"),
    "w_0119": (42390, 42600, "to"),
    "w_0120": (42600, 42800, "the"),
    "w_0121": (42800, 44390, "channel"),
}
WORD_ORDER = list(WORDS)


def ms_to_frame(ms):
    """Original-time ms -> nearest frame, rounding .5 up (never banker's rounding)."""
    x = Fraction(ms) * FPS / 1000
    return int(x + Fraction(1, 2))


def replay(groups):
    """Apply every enabled group, in order, to the untouched original."""
    segs = [{"src_in": 0, "src_out": SOURCE_MS, "speed": Fraction(1)}]
    captions = {}
    for g in groups:
        if not g["enabled"]:
            continue
        for op in g["ops"]:
            kind = op["op"]
            if kind == "cut":
                a, b = op["src"]
                out = []
                for s in segs:
                    if s["src_out"] <= a or s["src_in"] >= b:
                        out.append(s); continue
                    if s["src_in"] < a:
                        out.append({**s, "src_out": a})
                    if s["src_out"] > b:
                        out.append({**s, "src_in": b})
                segs = out
            elif kind == "speed":
                a, b = op["src"]; f = Fraction(op["factor"])
                out = []
                for s in segs:
                    if s["src_out"] <= a or s["src_in"] >= b:
                        out.append(s); continue
                    if s["src_in"] < a:
                        out.append({**s, "src_out": a})
                    out.append({**s, "src_in": max(a, s["src_in"]), "src_out": min(b, s["src_out"]), "speed": f})  # later rule wins
                    if s["src_out"] > b:
                        out.append({**s, "src_in": b})
                segs = out
            elif kind == "caption":
                captions[op["caption_id"]] = {"group_id": g["group_id"], "first": op["first"], "last": op["last"],
                                              "text": op["text"], "style": {"color": "white", "size": "m"}}
            elif kind == "style":
                captions[op["caption_id"]]["style"] = {**captions[op["caption_id"]]["style"], **op["style"]}
    return build(segs, captions)


def build(segs, captions):
    # 1. Turn every segment into whole frames ONCE; output frames add up as integers (no drift).
    out_cursor = 0
    timeline_segs = []
    for i, s in enumerate(segs):
        fi, fo = ms_to_frame(s["src_in"]), ms_to_frame(s["src_out"])
        n_out = int(Fraction(fo - fi) / s["speed"] + Fraction(1, 2))
        timeline_segs.append({"seg_id": f"s{i+1:03d}", "src_in_ms": s["src_in"], "src_out_ms": s["src_out"],
                              "src_in_frame": fi, "src_out_frame": fo,
                              "speed": {"num": s["speed"].numerator, "den": s["speed"].denominator},
                              "out_in_frame": out_cursor, "out_out_frame": out_cursor + n_out})
        out_cursor += n_out

    def src_to_out(ms):
        f = ms_to_frame(ms)
        for t in timeline_segs:
            if t["src_in_frame"] <= f < t["src_out_frame"] or (f == t["src_out_frame"] and f > t["src_in_frame"]):
                sp = Fraction(t["speed"]["num"], t["speed"]["den"])
                return t["out_in_frame"] + int(Fraction(f - t["src_in_frame"]) / sp + Fraction(1, 2))
        return None  # this moment was cut

    # 2. Place captions from their WORDS, never from a stored output time.
    cap_out = []
    for cid, c in sorted(captions.items()):
        i0, i1 = WORD_ORDER.index(c["first"]), WORD_ORDER.index(c["last"])
        alive = [w for w in WORD_ORDER[i0:i1 + 1] if src_to_out(WORDS[w][0]) is not None]
        if not alive:
            status, oin, oout = "hidden", None, None
        else:
            status = "shown" if len(alive) == i1 - i0 + 1 else "partial"
            oin, oout = src_to_out(WORDS[alive[0]][0]), src_to_out(WORDS[alive[-1]][1])
        cap_out.append({"caption_id": cid, "group_id": c["group_id"],
                        "anchor": {"first_word": c["first"], "last_word": c["last"]},
                        "text": c["text"], "style": c["style"], "status": status,
                        "out_in_frame": oin, "out_out_frame": oout})
    return timeline_segs, cap_out, out_cursor


def fmt(frames):
    s = Fraction(frames) / FPS
    return f"{int(s // 60)}:{float(s % 60):05.2f}"


def canonical_hash(obj):
    blob = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(blob).hexdigest()


# ---- The worked example (brief p.3-4), as edit groups ----
G = []
def add(gid, text, ops):
    G.append({"group_id": gid, "seq": len(G) + 1, "instruction": text, "enabled": True, "ops": ops})

def show(step, label):
    segs, caps, total = replay(G)
    print(f"\nStep {step}: {label}")
    for s in segs:
        sp = s["speed"]["num"] / s["speed"]["den"]
        print(f"   source {s['src_in_ms']/1000:6.1f}-{s['src_out_ms']/1000:6.1f}s x{sp:g}  ->  output {fmt(s['out_in_frame'])}-{fmt(s['out_out_frame'])}")
    for c in caps:
        where = "hidden" if c["status"] == "hidden" else f"{fmt(c['out_in_frame'])}-{fmt(c['out_out_frame'])}"
        print(f"   caption '{c['text']}' ({c['status']}, {c['style']['color']}): {where}")
    print(f"   length {fmt(total)}")
    return segs, caps, total

add("g_0001", "Add a caption 'Welcome!' when I say welcome to the channel",
    [{"op": "caption", "caption_id": "cap_0001", "first": "w_0118", "last": "w_0121", "text": "Welcome!"}])
show(1, "caption on 'welcome to the channel'")

add("g_0002", "Cut the first 30 seconds", [{"op": "cut", "src": [0, 30000]}])
show(2, "cut the first 30 s")

# Pricing mentioned at original 1:35, 2:40, 3:45 -> current 1:05, 2:10, 3:15. User picks the second.
add("g_0003", "Remove the part about pricing (answer: the second one)", [{"op": "cut", "src": [160000, 178000]}])
show(3, "cut the 2nd pricing mention (original 2:40-2:58)")

# 'Speed up from 1:00 to 1:30' in CURRENT time = original 1:30-2:00 at this moment.
add("g_0004", "Speed up from 1:00 to 1:30 by 2x", [{"op": "speed", "src": [90000, 120000], "factor": 2}])
show(4, "2x on current 1:00-1:30 = original 1:30-2:00")

G[1]["enabled"] = False                       # restore = switch g_0002 off (an action, undoable)
show(5, "put the intro back (g_0002 switched off)")

G[1]["enabled"] = True                        # undo the restore = switch it back on
show(6, "undo (reverses step 5 only)")

add("g_0005", "Make that caption red", [{"op": "style", "caption_id": "cap_0001", "style": {"color": "red"}}])
segs, caps, total = show(7, "make that caption red")

timeline = {
    "schema_version": "1.0",
    "source": {"source_id": "src_9b1c", "sha256": "9b1c" + "0" * 60, "duration_ms": SOURCE_MS,
               "fps": {"num": FPS.numerator, "den": FPS.denominator}, "width": 1920, "height": 1080,
               "has_audio": True, "vfr_normalised": False},
    "transcript_sha256": "a7e2" + "0" * 60,
    "time_policy": "current_output",
    "segments": segs,
    "captions": caps,
    "audio_effects": [],
    "music": [],
    "applied_groups": [g["group_id"] for g in G if g["enabled"]],
    "duration": {"out_frames": total, "ms": int(Fraction(total) / FPS * 1000)},
    "warnings": [],
}
json.dump(timeline, open("example_timeline.json", "w"), indent=2, sort_keys=True)
print("\ntimeline_hash:", canonical_hash(timeline))
print("hash again   :", canonical_hash(json.loads(json.dumps(timeline))))
