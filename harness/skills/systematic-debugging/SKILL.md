---
name: systematic-debugging
description: Root-cause debugging - use whenever something fails, errors, crashes, hangs, gives wrong numbers or behaves unexpectedly (tests, scripts, builds, services, trading jobs, gateways), and always before a second attempt at the same fix
---

Find the cause before changing anything. Guessing fixes costs more than reading.

1. **Read the whole error**: the first error, not the last; the full traceback or log around the failure time. Note the exact message, file and line.
2. **Reproduce** with the smallest command that shows it, and run it once to confirm it fails the same way. Cannot reproduce: gather evidence (logs, timestamps, inputs, what changed since it last worked: `git log`, config, data, time of day) instead of changing code.
3. **One hypothesis at a time**, stated in one sentence with what would confirm or refute it. Check it with a read, a print or a small probe, not with a fix.
4. **Fix the cause, one change**, then re-run the reproduction and the nearby tests. If it still fails, undo that change before trying the next idea; never stack guesses.
5. **After two failed attempts, stop and widen**: re-read the error and the code path from the start, question the assumption both attempts shared, or ask the `second-opinion` subagent with only the diff, the command and the error (the `stuck-check` hook prompts this on a command's third failure).
6. **Close the loop**: add or name the test that would have caught it when one is cheap, and record a non-obvious cause in the handoff's `findings` so the next session does not rediscover it.

Ops failures (services, gateways, scheduled jobs): check whether it is running, its last log lines, ports, credentials expiry and the clock or time zone before touching code. Never restart or change anything that touches live money or orders without the user's yes.
