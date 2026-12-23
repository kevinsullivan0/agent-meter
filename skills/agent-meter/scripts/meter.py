#!/usr/bin/env python3
"""Count observed Codex usage in a local thread tree, optionally with Gemini balances."""

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from uuid import UUID

UTC = timezone.utc
KEYS = ("input_tokens", "cached_input_tokens", "output_tokens")


def timestamp(value):
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("Expected an ISO 8601 timestamp.") from None
    if t.tzinfo is None:
        raise ValueError("Include a time zone in every timestamp.")
    return t.astimezone(UTC)


def valid_number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def load_rates(path):
    if not path:
        return {}
    rates = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rates, dict) or not rates:
        raise ValueError("Expected a JSON object keyed by model.")
    for prices in rates.values():
        if not isinstance(prices, list) or len(prices) != 3 or not all(map(valid_number, prices)):
            raise ValueError("Each model needs three nonnegative rates per million tokens.")
    return rates


def select(root, ids, scope):
    """Read headers to find descendants. Multiple overlapping roots count once."""
    try:
        roots = [str(UUID(i)) for i in ids]
    except ValueError:
        raise ValueError("Supply a full Codex thread UUID.") from None
    return select_paths(root.glob("????/??/??/*-*.jsonl"), roots, scope)


def select_paths(paths, roots, scope):
    """Resolve a tree from an explicit set of candidate paths and normalized root IDs."""
    paths = sorted(paths)
    roots = list(dict.fromkeys(roots))
    first = min((p.parent for p in paths if p.stem[-36:] in roots), default=None)
    found = {}
    children = {}
    for path in paths:
        tid = path.stem[-36:]
        if tid not in roots and (scope == "self" or not first or path.parent < first):
            continue
        with path.open("rb") as f:
            line = f.readline()
        if not line.endswith(b"\n"):
            continue
        record = json.loads(line)
        meta = record.get("payload", {})
        if record.get("type") != "session_meta" or meta.get("id") != tid:
            continue
        if tid in found:
            raise ValueError("Found duplicate session files. Check the sessions directory.")
        found[tid] = path
        if scope == "self":
            continue
        src = meta.get("source")
        sub = src.get("subagent") if isinstance(src, dict) else None
        sub = sub if isinstance(sub, dict) else {}
        spawn = sub.get("thread_spawn") or {}
        parent = spawn.get("parent_thread_id")
        if not parent and not sub.get("other"):
            parent = meta.get("parent_thread_id")
        if not parent and scope == "forks":
            parent = meta.get("forked_from_id")
        if parent:
            children.setdefault(parent, []).append(tid)
    if not roots or not all(i in found for i in roots):
        raise ValueError("Missing local session. Check the ID and sessions directory.")
    selected = dict.fromkeys(roots)
    queue = list(roots)
    for tid in queue:
        for child in children.get(tid, []):
            if child not in selected:
                selected[child] = None
                queue.append(child)
    return {tid: found[tid] for tid in selected}


def weekly_sample(payload, t):
    limits = payload.get("rate_limits") or {}
    if limits.get("limit_id") not in (None, "codex"):
        return None
    for key in ("primary", "secondary"):
        window = limits.get(key) or {}
        used, reset = window.get("used_percent"), window.get("resets_at")
        if (window.get("window_minutes") == 10080 and valid_number(used) and used <= 100
                and valid_number(reset) and reset - 604860 <= t.timestamp() < reset):
            return t, 100 - used, reset
    return None


@dataclass
class Session:
    calls: list = field(default_factory=list)
    weekly: list = field(default_factory=list)
    duplicates: int = 0
    observed_counters: bool = False
    last_counter_stamp: Optional[str] = None  # Original timestamp, including a pre-window baseline.


def counters(obj):
    values = tuple(obj[k] for k in KEYS)
    if not all(type(n) is int and n >= 0 for n in values) or values[1] > values[0]:
        raise ValueError("Invalid token counters.")
    return values


def read_session(path, since=None, until=None):
    """Keep only usage observations. Establish the baseline even before --since."""
    result = Session()
    previous = model = effort = None
    with path.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):  # The writer may still be appending.
                break
            if b'"token_count"' not in line and b'"turn_context"' not in line:
                continue
            record = json.loads(line)
            payload = record["payload"]
            if record["type"] == "turn_context":
                if until and record.get("timestamp") and timestamp(record["timestamp"]) >= until:
                    continue
                model, effort = payload.get("model"), payload.get("effort")
                continue
            if record["type"] != "event_msg" or payload.get("type") != "token_count":
                continue
            t = timestamp(record["timestamp"])
            if until and t >= until:
                continue
            include = since is None or t > since
            sample = weekly_sample(payload, t)
            if include and sample:
                result.weekly.append(sample)
            info = payload.get("info")
            if not info:
                continue
            result.observed_counters = True
            total = counters(info["total_token_usage"])
            if previous == total:
                result.duplicates += int(include)
                continue
            last = counters(info["last_token_usage"]) if info.get("last_token_usage") else None
            # A fork can start with a large inherited cumulative count.
            change = last if previous is None else tuple(x - y for x, y in zip(total, previous))
            if (change is None or min(change) < 0 or change[1] > change[0]
                    or any(x > y for x, y in zip(change, total)) or (last and change != last)):
                raise ValueError(f"Missing or discontinuous counters at {t.isoformat()}.")
            previous = total
            result.last_counter_stamp = record["timestamp"]
            if include:
                inputs, cached, output = change
                result.calls.append((t, model, effort, inputs - cached, cached, output))
    return result


def summarize(calls, rates):
    fresh = cached = output = count = 0
    models, efforts = set(), set()
    units = 0.0 if rates else None
    through = None
    for t, model, effort, i, c, o in calls:
        count += 1
        through = max(through, t) if through else t
        fresh += i
        cached += c
        output += o
        models.add(model or "unknown")
        efforts.add(effort or "unknown")
        prices = rates.get(model, rates.get("*"))
        if prices is None:
            units = None
        if units is not None:
            a, b, d = prices
            units += (i * a + c * b + o * d) / 1_000_000
    return dict(calls=count, fresh=fresh, cached=cached, output=output,
                total=fresh + cached + output, units=units if count else None,
                models=sorted(models), efforts=sorted(efforts),
                through=through.isoformat() if through else None)


def gemini_snapshot():
    """Only return quota fields from the requested provider group."""
    try:
        run = subprocess.run(["agy", "usage", "--json"], stdin=subprocess.DEVNULL,
                             capture_output=True, timeout=30, check=True)
        groups = json.loads(run.stdout)["command"]["data"]["groups"]
        group, = [g for g in groups if g["name"] == "Gemini Models"]
        now = datetime.now(UTC)
        names = {"Weekly Limit Remaining": "weekly", "Five Hour Limit Remaining": "five_hour"}
        windows = {}
        for bucket in group["buckets"]:
            key = names.get(bucket["name"])
            if not key:
                continue
            value = bucket["remaining_fraction"]
            reset = timestamp(bucket["reset_time"])
            if key in windows or not valid_number(value) or value > 1 or reset <= now:
                raise ValueError
            windows[key] = dict(remaining_pct=value * 100, reset_utc=reset.isoformat())
        if "weekly" not in windows:
            raise ValueError
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("Gemini reading unavailable. Check agy usage --json locally.") from None
    return dict(observed_utc=now.isoformat(timespec="seconds"), **windows)


def options(description, calibration=False):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("ids", nargs="*", help="Root UUIDs. Defaults to CODEX_THREAD_ID.")
    parser.add_argument("--sessions", type=Path, help="Override the Codex sessions directory.")
    parser.add_argument("--scope", choices=("self", "children", "forks"),
                        help="Root only, include spawned descendants (default), or include forks too.")
    parser.add_argument("--since", type=timestamp, help="Exclusive ISO 8601 start with time zone.")
    parser.add_argument("--until", type=timestamp, help="Exclusive ISO 8601 end with time zone.")
    parser.add_argument("--rates", type=Path, help="JSON model rates per million fresh, cached and output tokens.")
    parser.add_argument("--demo", action="store_true", help="Only use the synthetic example.")
    if not calibration:
        parser.add_argument("--gemini", action="store_true", help="Query agy. Add IDs to include Codex.")
        parser.add_argument("--json", action="store_true")
        parser.add_argument("--show-ids", action="store_true", help="Reveal thread UUIDs instead of aliases.")
    args = parser.parse_args()
    if args.since and args.until and args.since >= args.until:
        parser.error("Start must precede end.")
    if args.demo and (args.ids or args.sessions or getattr(args, "gemini", False)):
        parser.error("Use --demo separately from real sessions and Gemini.")
    return args


def sessions(args):
    if args.demo:
        if __package__:
            from . import demo
        else:
            import demo
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            demo.populate(root)
            paths = select(root, [demo.ROOT], args.scope or "children")
            return {tid: read_session(p, args.since, args.until) for tid, p in paths.items()}
    root = args.sessions or Path(os.environ.get("CODEX_HOME") or "~/.codex") / "sessions"
    ids = args.ids or [os.environ.get("CODEX_THREAD_ID")]
    if not all(ids):
        raise ValueError("Supply a thread UUID or set CODEX_THREAD_ID.")
    paths = select(root.expanduser(), ids, args.scope or "children")
    return {tid: read_session(p, args.since, args.until) for tid, p in paths.items()}


def observation(sample):
    if sample is None:
        return None
    t, left, reset = sample
    return dict(remaining_pct=left, observed_utc=t.isoformat(),
                reset_utc=datetime.fromtimestamp(reset, UTC).isoformat())


def report(data, rates, show_ids=False):
    rows = {}
    samples = []
    for index, (tid, session) in enumerate(data.items(), 1):
        label = tid if show_ids else f"thread-{index}"
        rows[label] = dict(summarize(session.calls, rates), duplicates=session.duplicates,
                           observed_counters=session.observed_counters)
        samples.extend(session.weekly)
    totals = summarize((call for s in data.values() for call in s.calls), rates)
    last = observation(max(samples, key=lambda sample: sample[0], default=None))
    return dict(threads=rows, totals=totals, account_weekly_observation=last,
                incomplete=any(not s.observed_counters for s in data.values()))


def display(result):
    if result.get("demo"):
        print("Demo · synthetic data")
    if "gemini_account_observation" in result:
        gem = result["gemini_account_observation"]
        print("Gemini account at", gem["observed_utc"])
        for key, title in [("five_hour", "Five-hour"), ("weekly", "Weekly")]:
            if key in gem:
                print(f"  {title} {gem[key]['remaining_pct']:.2f}% left, resets {gem[key]['reset_utc']}")
    if "threads" not in result:
        return
    last = result["account_weekly_observation"]
    if last:
        print(f"Codex account at {last['observed_utc']} · {last['remaining_pct']:g}% weekly left"
              f" · resets {last['reset_utc']}")
    else:
        print("No logged weekly account reading in this interval.")
    width = max(10, max(map(len, result["threads"])))
    print(f"{'Thread':{width}}  Calls      Fresh     Cached     Output      Total       Units")
    for label, row in [*result["threads"].items(), ("TOTAL", result["totals"])]:
        units = "–" if row["units"] is None else f"{row['units']:.6f}"
        print(f"{label:{width}} {row['calls']:6} {row['fresh']:10,} {row['cached']:10,}"
              f" {row['output']:10,} {row['total']:10,} {units:>11}")
    print("Local counters through", result["totals"]["through"] or "no observations")
    if result["incomplete"]:
        print("Incomplete. At least one thread has no counters before the end.", file=sys.stderr)


def main():
    args = options(__doc__)
    result = {}
    if args.gemini and not args.ids and any((args.since, args.until, args.scope, args.sessions, args.rates)):
        raise ValueError("Gemini is live only. Supply explicit Codex IDs to use log options.")
    if not args.gemini or args.ids:
        result = report(sessions(args), load_rates(args.rates), args.show_ids)
    if args.gemini:
        result["gemini_account_observation"] = gemini_snapshot()
    if args.demo:
        result["demo"] = True
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        display(result)
    return int(result.get("incomplete", False))


def cli(main_function):
    try:
        return main_function()
    except (OSError, KeyError, TypeError, AttributeError, OverflowError, UnicodeError, json.JSONDecodeError):
        raise SystemExit("Could not read usage data. Check file formats and permissions.") from None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    sys.exit(cli(main))
