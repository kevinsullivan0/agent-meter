# Agent Meter

How much of a run went to the main thread, and how much went to its helpers?

Agent Meter reads local Codex session logs, follows spawned agents, and counts the tokens added by each thread. A companion script compares that activity with recorded changes in weekly allowance. Both run on **Python 3.11+** with the standard library. An optional Gemini balance check uses the Antigravity CLI.

## Try it without any accounts

From the repository root, run the synthetic example.

```sh
scripts=skills/agent-meter/scripts
python3 -B "$scripts/meter.py" --demo --scope forks
python3 -B "$scripts/calibrate.py" --demo
```

The example has a parent, a worker, and a separate fork. The worker starts with counters inherited from the parent. Only its new calls count.

| Scope | Included | Fresh input | Cached input | Output | Total |
| --- | --- | ---: | ---: | ---: | ---: |
| `self` | Parent | 3,600 | 2,400 | 820 | 6,820 |
| `children` (default) | Parent + worker | 8,600 | 6,400 | 1,320 | 16,320 |
| `forks` | Parent + worker + fork | 8,800 | 6,800 | 1,420 | 17,020 |

## Measure a run

In a Codex shell, the meter can use `CODEX_THREAD_ID`. Otherwise, pass one or more full thread UUIDs. Overlapping trees count each local session once. Supply independent CLI sessions as separate roots.

```sh
python3 -B "$scripts/meter.py"
python3 -B "$scripts/meter.py" "$THREAD_ID" --scope self --json
python3 -B "$scripts/meter.py" "$THREAD_ID" "$OTHER_ID" --scope forks
```

For a time window, both scripts accept `--since` and `--until`. Both endpoints are exclusive. Use ISO 8601 timestamps with a time zone. For a reproducible example, try the following.

```sh
python3 -B "$scripts/meter.py" --demo \
  --since 2030-01-01T12:00:00Z --until 2030-01-01T12:20:00Z
```

The meter reports fresh input, cached input, output, and their sum. `--json` also gives models, reasoning efforts, duplicates, and timestamps. Thread labels are aliases within one report. Use `--show-ids` only when you need the actual UUIDs.

### Optional weights

By default the tool makes no pricing assumptions. Pass `--rates rates.json` to either script to estimate units using your own rates per million **fresh input, cached input, output** tokens, in that order. Here is a fictional table for the demo.

```json
{
  "example": [1, 0.25, 5]
}
```

With these weights the parent and worker together use 0.0168 units. For real runs, use the model names from the JSON report. A `"*"` entry provides an optional fallback. Missing rates leave the affected total unpriced. Units are an estimate and do not determine subscription usage.

### Calibration

```sh
python3 -B "$scripts/calibrate.py" "$THREAD_ID" --scope children
```

Calibration groups the selected logs' account readings by weekly reset, allowing up to three seconds of reset-time jitter. Within each group it counts calls **after the first reading through the last reading**, inclusive of the latter. This keeps the baseline call out of the measured change.

In the demo, the account goes from 93% to 80% left. The selected calls between those observations total 15,300 tokens. That works out to 1,176.92 tokens per percentage point over that interval. The initial 1,020 tokens were already counted at the baseline.

- `account_drop_pp` is the difference in percentage points. `remaining_increases` counts upward ticks.
- Ratios are withheld for drops below five points, absent calls, or incomplete counters. With rates, `units_per_point` adds a weighted comparison.
- For drops of at least 12 points, `split_check` compares two portions of the interval when an interior reading is available.

**The account is shared.** Other activity, rounding, delayed readings, and changes in model mix can all move these ratios. They describe the observed interval. Never use them to decide how much allowance remains or when to stop a job.

### Gemini

```sh
python3 -B "$scripts/meter.py" --gemini
python3 -B "$scripts/meter.py" "$THREAD_ID" --gemini --json
```

This explicitly calls `agy usage --json` using your existing CLI session. It reports the Gemini account's weekly and available five-hour percentages left, with reset times. Add explicit Codex IDs to include local Codex counts. Scope and time filters apply only to Codex. The Codex balance is the **last logged** weekly observation.

## Use as an agent skill

The [agent-meter skill](skills/agent-meter/SKILL.md) includes its own scripts. Copy the folder into your agent's skills directory. For Codex, the following example leaves an existing installation alone.

```sh
dest="${CODEX_HOME:-$HOME/.codex}/skills/agent-meter"
mkdir -p "$(dirname "$dest")"
mkdir "$dest" && cp -R skills/agent-meter/. "$dest/" && cp LICENSE "$dest/"
```

Try asking your agent, “Use $agent-meter to compare this thread's usage with its spawned agents. How much was cached, and when was the latest weekly balance recorded?”

## Privacy and limitations

- The Codex scripts use `$CODEX_HOME/sessions` or `~/.codex/sessions`. Override with `--sessions PATH` pointing at the year/month/day directory tree. Finding descendants reads headers of candidate sessions. Counting scans selected local files. The scripts do not upload them or print conversation text.
- The demo uses temporary synthetic logs. The Gemini option is the only mode that invokes a service CLI. Reports can contain model names, usage patterns and timestamps. Review them before sharing.
- Only locally present sessions with recognized metadata are visible. Missing, archived, remote or unlinked workers may go uncounted. The tool counts the first observed call using its last-call counters, skips repeated totals, ignores an unfinished final line, and rejects inconsistent deltas. Truncated logs can omit earlier calls.
- A selected session without counters before the end of the interval produces an incomplete report and a nonzero exit code. Missing IDs and invalid input also produce a nonzero exit code. Log and provider formats may change.

Run the offline tests from the repository root with `python3 -B -m unittest discover -s tests`. Gemini responses are simulated. Licensed under [MIT](LICENSE).
