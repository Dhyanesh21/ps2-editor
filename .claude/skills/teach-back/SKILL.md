---
name: teach-back
description: Quiz me on a file or module so I can explain it in the live session
disable-model-invocation: true
---
Read $ARGUMENTS. Ask me 5 questions about it, ONE at a time, waiting for my answer each time:
1. What does it do, in one sentence?
2. Trace one concrete input through it (give me the input).
3. Why is it designed this way instead of the obvious alternative?
4. What breaks if a specific line changes (pick the most important line)?
5. How would I add one realistic new feature here, and which test would I write first?
After each answer: say what was right, correct what was wrong with file:line references, then ask the next question.
Use simple words. Finish with my 2 weakest spots and one drill for each. Do not edit any file.
