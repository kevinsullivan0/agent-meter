#!/usr/bin/env python3
"""Compare selected Codex calls with account-wide changes in weekly percentage left."""

import json
import sys
from datetime import datetime

if __package__:
    from . import meter
else:
    import meter


def windows(data):
    """Keep resets separate, allowing up to three seconds of deadline jitter."""
    groups = {}
    for session in data.values():
        for t, left, reset in session.weekly:
            groups.setdefault(reset, []).append((t, left))
    merged = {}
    key = None
    for reset in sorted(groups):
        if key is None or reset - key > 3:
            key = reset
            merged[key] = []
        merged[key].extend(groups[reset])
    return merged


def report(samples, data, rates):
    t0, start = samples[0]
    t1, end = samples[-1]
    drop = start - end
    active = 0
    calls = []
    for session in data.values():
        selected = [c for c in session.calls if t0 < c[0] <= t1]
        if selected:
            active += 1
            calls.extend(selected)
    usage = meter.summarize(calls, rates)
    complete = all(s.observed_counters for s in data.values())
    enough = complete and drop >= 5 and usage["calls"] > 0
    units = usage["units"]
    return dict(start_time=t0.isoformat(), end_time=t1.isoformat(),
                start_remaining_pct=start, end_remaining_pct=end,
                account_drop_pp=drop, readings=len(samples),
                remaining_increases=sum(b[1] > a[1] for a, b in zip(samples, samples[1:])),
                threads_with_calls=active, selected=usage,
                tokens_per_point=round(usage["total"] / drop, 2) if enough else None,
                units_per_point=units / drop if enough and units is not None else None)


def split_samples(samples):
    """Split an ordered window at the first reading past half the drop, sharing the boundary."""
    start, end = samples[0][1], samples[-1][1]
    if start - end < 12:
        return None
    middle = (start + end) / 2
    cut = next(i for i, (_, value) in enumerate(samples) if value <= middle)
    return samples[:cut + 1], samples[cut:]


def calibrate(data, rates):
    results = []
    for reset, samples in windows(data).items():
        samples = sorted(dict.fromkeys(samples), key=lambda pair: pair[0])
        row = report(samples, data, rates)
        row["reset_utc"] = datetime.fromtimestamp(reset, meter.UTC).isoformat()
        parts = split_samples(samples)
        if parts and samples[0][0] < parts[0][-1][0] < samples[-1][0]:
            row["split_check"] = [report(part, data, rates) for part in parts]
        results.append(row)
    if not results:
        raise ValueError("No weekly account readings found in the selected interval.")
    return dict(windows=results, incomplete=any(not s.observed_counters for s in data.values()),
                warning="Account readings may be rounded or delayed and include other activity. "
                        "Ratios are descriptive only. Withheld below five percentage points.")


def main():
    args = meter.options(__doc__, calibration=True)
    result = calibrate(meter.sessions(args), meter.load_rates(args.rates))
    if args.demo:
        result["demo"] = True
    print(json.dumps(result, indent=2))
    return int(result["incomplete"])


if __name__ == "__main__":
    sys.exit(meter.cli(main))
