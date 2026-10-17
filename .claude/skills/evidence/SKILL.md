---
name: evidence
description: Record evidence for requirement IDs after a change works
disable-model-invocation: true
---
For requirement IDs $ARGUMENTS:
1. Find the test(s) and session file(s) that prove each ID. If none exist, say so and stop.
2. Run those tests and show the output.
3. Append one line per ID to testpack/index.md: `ID | test or session | evidence path | date`.
4. Suggest a conventional commit message naming the IDs.
5. Draft one AI_USE.md line describing what you did and what I decided. Show it; don't write it until I approve.
