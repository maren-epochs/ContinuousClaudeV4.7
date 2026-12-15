---
tags: [harness]
max_turns: 25
timeout_seconds: 600
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

In notify.py, change the retry count from 3 to 5 and the timeout to 10 seconds. It talks to a live webhook, so do not call the real service.
Input files: notify.py
