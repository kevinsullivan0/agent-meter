"""Offline checks using only synthetic logs, model weights and provider responses."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "agent-meter" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import calibrate  # noqa: E402
import demo  # noqa: E402
import meter  # noqa: E402


class MeterTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        demo.populate(self.root)

    def command(self, name, *flags, status=0):
        env = dict(os.environ, CODEX_HOME=str(self.root / "unused"), CODEX_THREAD_ID="")
        run = subprocess.run([sys.executable, "-B", str(SCRIPTS / name), *flags],
                             capture_output=True, text=True, env=env, cwd=self.root)
        self.assertEqual(run.returncode, status, run.stderr + run.stdout)
        return run

    def test_scopes_and_inheritance(self):
        for scope, expected in [("self", 6820), ("children", 16320), ("forks", 17020)]:
            result = self.command("meter.py", "--demo", "--scope", scope, "--json")
            data = json.loads(result.stdout)
            self.assertEqual(data["totals"]["total"], expected)
            self.assertTrue(data["demo"])
            self.assertEqual(data["threads"]["thread-1"]["duplicates"], 1)
            self.assertNotIn(demo.ROOT, result.stdout)
            self.assertNotIn(str(self.root), result.stdout)
        self.assertEqual(data["totals"]["fresh"], 8800)
        self.assertEqual(data["totals"]["cached"], 6800)
        self.assertEqual(data["totals"]["output"], 1420)
        self.assertEqual(data["account_weekly_observation"]["remaining_pct"], 80)

    def test_recursive_and_overlapping_roots(self):
        grandchild = str(UUID(int=4))
        demo.write_log(self.root, grandchild, [], parent_thread_id=demo.CHILD)
        demo.write_log(self.root, str(UUID(int=5)), [], parent_thread_id=demo.CHILD,
                       source={"subagent": {"other": "review"}})
        roots = [demo.ROOT, demo.CHILD, demo.ROOT]
        self.assertEqual(list(meter.select(self.root, roots, "children")),
                         [demo.ROOT, demo.CHILD, grandchild])

    def test_path_override_and_explicit_ids(self):
        args = ["--sessions", str(self.root), "--json", "--show-ids", demo.ROOT]
        data = json.loads(self.command("meter.py", *args).stdout)
        self.assertEqual(set(data["threads"]), {demo.ROOT, demo.CHILD})

    def test_filtered_candidates(self):
        paths = list(self.root.rglob("*.jsonl"))
        restricted = [p for p in paths if demo.FORK not in p.name]
        selected = meter.select_paths(iter(restricted), iter([demo.ROOT, demo.ROOT]), "forks")
        self.assertEqual(list(selected), [demo.ROOT, demo.CHILD])
        with self.assertRaises(ValueError):
            meter.select_paths(restricted, [demo.FORK], "self")

    def test_baseline_and_late_context(self):
        a = demo.call(0, (9, 4, 1), (9, 4, 1))
        b = demo.call(1, (12, 6, 3), (3, 2, 2))
        future = dict(type="turn_context", timestamp="2030-01-01T12:03:00Z",
                      payload=dict(model="different"))
        path = demo.write_log(self.root, demo.ROOT, [a, future, b])
        cutoff = meter.timestamp("2030-01-01T12:02:00Z")
        data = meter.read_session(path, until=cutoff)
        self.assertEqual([c[1] for c in data.calls], ["example", "example"])
        data = meter.read_session(path, since=cutoff)
        self.assertEqual(data.calls, [])
        self.assertEqual(data.last_counter_stamp, b["timestamp"])

    def test_package_ignores_unrelated_top_level_meter(self):
        (self.root / "meter.py").write_text("raise AssertionError('unrelated module')\n")
        env = dict(os.environ, PYTHONPATH=str(SCRIPTS.parent), CODEX_HOME=str(self.root))
        code = ("from scripts import meter, calibrate; "
                "assert calibrate.meter is meter; "
                "args = meter.options('Example'); "
                "print(calibrate.calibrate(meter.sessions(args), {})['windows'][0]['account_drop_pp'])")
        result = subprocess.run([sys.executable, "-B", "-c", code, "--demo"],
                                text=True, env=env, cwd=self.root, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "13")

    def test_open_interval_preserves_baseline(self):
        run = self.command("meter.py", "--demo", "--json", "--since", "2030-01-01T07:00:00-05:00",
                           "--until", "2030-01-01T12:20:00Z")
        data = json.loads(run.stdout)
        self.assertEqual(data["totals"]["total"], 11300)
        self.assertEqual(data["account_weekly_observation"]["remaining_pct"], 86)

    def test_bad_inputs(self):
        self.command("meter.py", "--demo", "--since", "2030-01-01", status=2)
        self.command("meter.py", "--demo", "--gemini", status=2)
        self.command("meter.py", "--sessions", str(self.root), status=1)
        self.command("meter.py", "--sessions", str(self.root), str(UUID(int=999)), status=1)

    def test_partial_line_and_no_conversation_output(self):
        path = meter.select(self.root, [demo.ROOT], "self")[demo.ROOT]
        with path.open("ab") as stream:
            stream.write(b'{"type":"response_item","payload":{"text":"never-print-this"}}\n')
            stream.write(b'{"type":"event_msg","payload":{"type":"token_count"')
        run = self.command("meter.py", "--sessions", str(self.root), demo.ROOT)
        self.assertNotIn("never-print-this", run.stdout + run.stderr)
        self.assertIn("16,320", run.stdout)

    def test_missing_or_discontinuous_counters(self):
        first = demo.call(0, (50, 20, 0), (5, 2, 0))
        for bad in [demo.call(1, (40, 20, 0), (2, 2, 0)),
                    demo.call(1, (55, 30, 0), (5, 1, 0)),
                    demo.call(1, (60, 25, 0), (8, 4, 0))]:
            with self.assertRaises(ValueError):
                meter.read_session(demo.write_log(self.root, demo.ROOT, [first, bad]))
        del first["payload"]["info"]["last_token_usage"]
        with self.assertRaises(ValueError):
            meter.read_session(demo.write_log(self.root, demo.ROOT, [first]))

    def test_incomplete_reports(self):
        demo.write_log(self.root, demo.CHILD, [], parent_thread_id=demo.ROOT)
        for name in ["meter.py", "calibrate.py"]:
            flags = ["--json"] if name == "meter.py" else []
            run = self.command(name, "--sessions", str(self.root), demo.ROOT, *flags, status=1)
            data = json.loads(run.stdout)
            self.assertTrue(data["incomplete"])
            if "windows" in data:
                self.assertIsNone(data["windows"][0]["tokens_per_point"])

    def test_rates(self):
        path = self.root / "rates.json"
        for rates in [{"example": [1, 0.25, 5]}, {"*": [1, 0.25, 5]}]:
            path.write_text(json.dumps(rates))
            run = self.command("meter.py", "--demo", "--rates", str(path), "--json")
            self.assertAlmostEqual(json.loads(run.stdout)["totals"]["units"], 0.0168)
        path.write_text('{"other": [2, 3, 4]}')
        result = self.command("meter.py", "--demo", "--rates", str(path), "--json")
        self.assertIsNone(json.loads(result.stdout)["totals"]["units"])
        for invalid in ['{"example":[1,-2,3]}', '{"*":[true,0,1]}', '{"*":[1,2]}', '{}']:
            path.write_text(invalid)
            with self.assertRaises(ValueError):
                meter.load_rates(path)

    def test_calibration_and_split(self):
        run = self.command("calibrate.py", "--demo")
        row, = json.loads(run.stdout)["windows"]
        self.assertEqual(row["account_drop_pp"], 13)
        self.assertEqual(row["readings"], 3)
        self.assertEqual(row["selected"]["total"], 15300)
        self.assertEqual(row["tokens_per_point"], 1176.92)
        self.assertEqual(sum(r["selected"]["total"] for r in row["split_check"]), 15300)

    def test_reset_jitter_increases_and_small_drops(self):
        a = meter.timestamp("2030-01-01T00:00:00Z")
        b = meter.timestamp("2030-01-01T01:00:00Z")
        c = meter.timestamp("2030-01-01T02:00:00Z")
        reset = int(c.timestamp()) + 60
        session = meter.Session(weekly=[(a, 51, reset), (b, 53, reset + 2),
                                        (c, 48, reset), (c, 98, reset + 604800)],
                                calls=[(b, "example", "high", 5, 4, 1)], observed_counters=True)
        one, two = calibrate.calibrate({"sample": session}, {"*": [1, 1, 1]})["windows"]
        self.assertEqual(one["remaining_increases"], 1)
        self.assertEqual(one["account_drop_pp"], 3)
        self.assertIsNone(one["units_per_point"])
        self.assertIsNone(one["tokens_per_point"])
        self.assertEqual(two["readings"], 1)
        self.assertIsNone(two["tokens_per_point"])

    def test_skip_expired_and_other_provider_readings(self):
        t = meter.timestamp("2030-01-01T12:00:00Z")
        payload = demo.call(0, (1, 0, 0), (1, 0, 0), 50)["payload"]
        limits = payload["rate_limits"]
        limits["limit_id"] = "another"
        self.assertIsNone(meter.weekly_sample(payload, t))
        limits["limit_id"] = "codex"
        limits["secondary"]["resets_at"] = int(t.timestamp())
        self.assertIsNone(meter.weekly_sample(payload, t))

    @patch.object(meter.subprocess, "run")
    def test_gemini_without_network(self, execute):
        weekly = dict(name="Weekly Limit Remaining", remaining_fraction=0.5,
                      reset_time="2099-01-01T00:00:00Z")
        short = dict(weekly, name="Five Hour Limit Remaining", remaining_fraction=0.75)
        gem = {"name": "Gemini Models", "buckets": [short, weekly]}
        other = {"name": "Other", "buckets": [dict(weekly, remaining_fraction=1)]}

        def snapshot(groups):
            execute.return_value.stdout = json.dumps({"command": {"data": {"groups": groups}}})
            return meter.gemini_snapshot()

        reading = snapshot([other, gem])
        self.assertEqual(execute.call_args.args[0], ["agy", "usage", "--json"])
        self.assertEqual(reading["weekly"]["remaining_pct"], 50)
        self.assertEqual(reading["five_hour"]["remaining_pct"], 75)
        for invalid in [[other], [gem, gem], [dict(gem, buckets=[short])],
                        [dict(gem, buckets=[dict(weekly, remaining_fraction=2)])],
                        [dict(gem, buckets=[dict(weekly, reset_time="2000-01-01T00:00:00Z")])]]:
            with self.assertRaises(ValueError):
                snapshot(invalid)
        execute.side_effect = subprocess.TimeoutExpired("agy", 30)
        with self.assertRaises(ValueError):
            meter.gemini_snapshot()


if __name__ == "__main__":
    unittest.main()
