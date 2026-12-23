---
name: agent-meter
description: Measure Codex token use for a thread, its spawned agents, or forks. Compare runs with logged weekly allowance changes or check Gemini balances through agy when requested.
license: MIT
---

# Agent Meter

Use the bundled Python scripts from this skill folder. Resolve paths relative to this file, even when working in another repository. Python 3.11+ is sufficient for local reports.

## Choose the measurement

- For a Codex run, use `python3 -B scripts/meter.py --json`. It defaults to `CODEX_THREAD_ID` and includes spawned descendants. Use explicit root UUIDs for other runs. If the target is ambiguous, ask which run to measure.
- Use `--scope self` for just the specified thread or `--scope forks` when the user wants side conversations included. Children are already included by default. Independent CLI instances need explicit IDs.
- To compare two periods, use matching scopes and explicit `--since` and `--until` timestamps with offsets. Both boundaries are exclusive. Record the start before authorized work when asked to measure it. Use the same `--rates` file for weighted comparisons.
- For calibration, use `python3 -B scripts/calibrate.py` with the same roots, filters and rates. It emits JSON. Compare the selected tokens or units with the account change in each reset window separately. Check the split estimates, upward ticks and possible unrelated activity before drawing conclusions.
- For a requested live Gemini balance, use `python3 -B scripts/meter.py --gemini --json`. This invokes the local Antigravity CLI. It measures the shared account, with no per-agent token attribution.

## Report the evidence

Give the scope and time covered, fresh input, cached input and output. Name which result was achieved if the user asks about efficiency. State balances as **percent left**, including observation and reset times. A Codex balance is the last selected log reading and may be stale. Do not infer a live limit from weighted units or calibration.

Check the exit status and `incomplete` flag. If data is missing, say what was measurable and avoid claims of complete coverage. A null estimate means unavailable. For account questions, distinguish percentage points used from percentage remaining.

Keep identifiers, raw logs and personal paths out of the response unless needed and requested. Use `--demo` for examples. Measurement alone grants no authority to start, stop or extend other work.
