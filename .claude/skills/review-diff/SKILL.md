---
name: review-diff
description: Fresh-eyes review of the current diff against this project's rules
disable-model-invocation: true
---
Use a subagent to review `git diff` (staged and unstaged) against CLAUDE.md. Report only:
- broken architecture rules (I/O in engine/, floats or round() in time maths, output times stored in history, LLM outside parser/)
- missing or weakened tests, and any test edited to pass
- requirement IDs the change claims but doesn't prove
- secrets or keys anywhere
Report correctness gaps only, with file:line. No style nitpicks. Do not edit files.
