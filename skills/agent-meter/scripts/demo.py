"""Small artificial event logs. No account access or persistent files."""

import json
from datetime import datetime, timezone
from uuid import UUID

ROOT, CHILD, FORK = (str(UUID(int=n)) for n in (1, 2, 3))
KEYS = ("input_tokens", "cached_input_tokens", "output_tokens")


def call(minute, total, last, left=None, reset="2030-01-08"):
    payload = {"type": "token_count", "info": {
        "total_token_usage": dict(zip(KEYS, total)), "last_token_usage": dict(zip(KEYS, last))
    }}
    if left is not None:
        epoch = datetime.fromisoformat(reset).replace(tzinfo=timezone.utc).timestamp()
        payload["rate_limits"] = {"secondary": {
            "window_minutes": 10080, "used_percent": 100 - left, "resets_at": int(epoch)
        }}
    return {"timestamp": f"2030-01-01T12:{minute:02}:00Z", "type": "event_msg", "payload": payload}


def write_log(root, tid, events, **metadata):
    day = root / "2030" / "01" / "01"
    day.mkdir(parents=True, exist_ok=True)
    path = day / f"rollout-example-{tid}.jsonl"
    header = {"type": "session_meta", "payload": {"id": tid, **metadata}}
    context = {"type": "turn_context", "payload": {"model": "example", "effort": "high"}}
    path.write_text("".join(json.dumps(r) + "\n" for r in [header, context, *events]), encoding="utf-8")
    return path


def populate(root):
    first = call(0, (1000, 200, 20), (1000, 200, 20), 93)
    write_log(root, ROOT, [
        first, first,  # Repeated observation of the same counters.
        call(10, (2500, 1200, 320), (1500, 1000, 300), 86),
        call(20, (6000, 2400, 820), (3500, 1200, 500), 80),
    ])
    write_log(root, CHILD, [call(5, (10000, 4200, 520), (9000, 4000, 500))],
              source={"subagent": {"thread_spawn": {"parent_thread_id": ROOT}}})
    write_log(root, FORK, [call(15, (3100, 1600, 420), (600, 400, 100))], forked_from_id=ROOT)
