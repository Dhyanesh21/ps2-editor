# 0013. Speaker roles are an edit; "everything X says" asks about the lead-in; cuts snap to silence

Status: accepted
Date: 2026-10-20

## Context
A4 (playbook 7.6): "remove everything the guest says about their old job" must remove only the
guest's lines and **ask** about the host's question just before them. Before 7.6, `TopicTarget`
allowed only speaker_1/2, and the resolver refused host/guest outright: nothing in the transcript
says who the host is. A topic also removed ONE sentence the user picked.

O1a: a cut edge should snap to the nearest quiet point within 150 ms, and the move is recorded in
`why.snapped_ms`. Until 7.6 only the frame snap existed (at most half a frame, about 20 ms).

## Decision
**Roles.**
- "speaker 2 is the host" becomes Intent `assign_role` (`role_speaker`, `role`). The router reads
  "speaker N is the host|guest [and speaker M is the …]" with no LLM. The LLM schema has the op
  for other wordings.
- It is stored as `OpRole` in its own EditGroup. Replay skips it, as it skips OpProtect.
  `resolver.speaker_roles(history)` reads the switched-on role ops, oldest first. A later one wins,
  and a speaker given a new role loses the old one. Undo and restore switch roles like any edit.
- "the guest" with no guest named stays UNSUPPORTED, now with the hint "say 'speaker 1 is the
  guest' first". An unknown speaker is NOTHING_TO_TARGET and lists the speakers present.

**Speaker-scoped topics.**
- The topic search is 7.1's: word hits, plus the embed/decider scores over the floor. The
  speaker is only a filter; no topic string is written in the code.
- `TopicTarget.scope = "all"` ("everything / whatever the guest says about X") takes every match
  that is still playing, with no "which one". Sentences in a row become one piece, so the pause
  between them goes too. Mute and bleep get one effect per run, so the other speaker's words in
  between are never muted.
- **Lead-in**, for a cut only. For each run of matches:
  - Step back over the speaker's own unmatched sentences ("Okay. So, this one here.").
  - The turn before must belong to the OTHER role and must ASK about the topic: it needs a sentence
    about the topic (by word hit or score, whoever says it) at or before its last "?". The lead-in
    runs from the last such sentence to the end of the turn.
  - The first rule (the last topic sentence, else the last question) found 3 lead-ins on AMI, and
    only one was real. The other two were the host's own dog story ("He looks more like a pig,
    actually. Oh, well. I", which asks nothing) and her reply "Do you?" (a question, but not about
    the topic). The user chose the stricter rule after seeing that.
  - If there is any lead-in, ONE question is asked: `o_guest_only` "Only the guest's lines" /
    `o_with_lead_in` "Also the host's lead-in '…' at m:ss". It is never decided for the user.
- Without scope, several matches still ask "which one", as before. With a role and a single
  match, the lead-in question is asked.
- `why.decided_by` names the speaker, how each sentence was found (`s_0012=word`,
  `s_0013=embed.score=0.41`), any lead-in sentences and the answer. The summary adds "Those are
  N of the guest's (speaker_1) sentences about 'X'." from a template.
- A speaker-only cut's frame edge never reaches into a word outside its piece. If the nearest frame
  falls inside a neighbouring word, the edge takes the frame on the inner side. On AMI at 378.48 s
  this cuts 25 ms of the guest's own "see" instead of 15 ms of the host-labelled "I". That "I" is
  really Andrew's word with the wrong label (a 7.7 label swap). Other cuts keep the nearest frame.
- The session scorer now scores every sentence, not a top 10. A top 10 full of the host's
  sentences would hide the guest's. The resolver still applies the floor and the 10-option cap.

**Quiet snap (O1a).**
- Only the two OUTER edges of a TIME-target cut or keep_only. Word and topic targets are already on
  word edges, and speed edits don't snap.
- An edge strictly inside a word moves to the nearest silence, if it is ≤ `QUIET_SNAP_MS = 150`
  away. Silence is a gap between words, or before the first or after the last word.
- Words that touch have no silence between them, so a run of touching words is crossed as one
  block. A tie goes to the earlier point.
- The edge stays inside the segment that plays it (never into a cut part or another speed).
  keep_only's `rest` moves with it.
- The frame snap runs after. `snapped_ms` is the whole move from the asked edge, and
  `decided_by = "rule:quiet_snap"`.

## Alternatives considered
- **Roles in the session, outside history.** Undo couldn't take them back, and a timeline couldn't
  be rebuilt from history alone (CLAUDE.md: everything is an EditGroup).
- **Guess the host (who speaks first, who asks most questions).** On AMI that guess holds, but it is
  still a guess about who people are. One sentence from the user is cheap and exact.
- **Cut the lead-in automatically when it's a question.** The brief says ask. The host's question
  can also introduce more than the topic.
- **Treat the boundary between touching words as quiet.** On Clip A, "advice" (29.79–30.11 s)
  touches "at": 30.11 s is a word edge with no silence. Snapping there would move the worked
  example's 0:30 edge 110 ms for no audible gain.

## Consequences
- Two Groq strict-mode rules were learned live on 2026-10-20, and each now has a schema test:
  - A union of two string enums is refused with HTTP 400 `duplicate_primitive_types`, so
    `TopicTarget.speaker` is ONE enum (`TopicSpeaker`).
  - A nullable one-value enum is accepted, but then Groq fails its own check of a correct answer
    (400 `json_validate_failed` on every topic parse, even "Remove the part about pricing"), so
    `scope` is `"all" | "one" | null`, where "one" means the same as null.
  - Both showed up as PROVIDER_UNAVAILABLE, because a 400 is reported that way.
- An existing time cut can now move. On Clip A, 7_5's "Remove 0:10-0:20" starts 80 ms earlier,
  and 7_4's "Remove 0:30-0:40" ends 17 ms later. Their session lengths were worked out again on the
  stored words. The worked example's 0:30 edge doesn't move: its hash d17facb0 holds.
- Roles add a group and change the timeline hash (the timeline lists enabled groups), but no frame.
- Diarization errors pass straight through. On AMI, Andrew's "Yes. I / think it will." is split
  across two speakers at 538–539 s. Label-swap and overlap warnings are 7.7 (O1d).
- "everything" ignores TOPIC_OPTIONS_MAX on purpose: it asks nothing about which sentences, so there
  is no list to cap. `why.decided_by` lists every sentence it took.
