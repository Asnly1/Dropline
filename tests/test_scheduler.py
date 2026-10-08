from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from dropline.launchd import build_launchd_paths, build_launchd_plist
from dropline.models import RunOutcome
from dropline.power import PowerContext
from dropline.scheduler import (
    SCHEDULED_FOR_DATE_KEY,
    SENT_TIME_KEY,
    TARGET_PICKED_AT_KEY,
    TARGET_SEND_TIME_KEY,
    pick_target_send_time,
    run_scheduler_tick,
)
from dropline.scheduler_tick import SCHEDULE_STATE_KEYS, _classify_tick_event, scheduler_tick_command
from dropline.storage import StateStore

from tests.helpers import create_test_repo, load_test_settings


class _FakePipeline:
    def __init__(self, store: StateStore, outcome: RunOutcome) -> None:
        self.dependencies = SimpleNamespace(state_store=store)
        self._outcome = outcome
        self.run_count = 0

    def run_once(self) -> RunOutcome:
        self.run_count += 1
        return self._outcome


def _write_schedule_window(root: Path, *, window_start: str, window_end: str) -> None:
    config_path = root / "config.yaml"
    payload = config_path.read_text(encoding="utf-8")
    payload = payload.replace('  window_start: "19:00"', f'  window_start: "{window_start}"')
    payload = payload.replace('  window_end: "23:59"', f'  window_end: "{window_end}"')
    config_path.write_text(payload, encoding="utf-8")


class SchedulerTests(unittest.TestCase):
    def test_latest_cross_midnight_target_is_reached_with_different_tick_phases(self) -> None:
        for phase_minutes in (0, 15, 29):
            with self.subTest(phase_minutes=phase_minutes), tempfile.TemporaryDirectory() as tmp_dir:
                root = Path(tmp_dir)
                create_test_repo(root)
                settings = load_test_settings(root)
                settings = replace(settings, schedule=replace(settings.schedule,
                                   window_start="22:00", window_end="01:00", check_every_minutes=30))
                store = StateStore(settings)
                pipeline = _FakePipeline(store, RunOutcome(True, "run-phase", "initiative", "batch-phase"))
                picked_at = datetime(2026, 4, 19, 12, tzinfo=ZoneInfo(settings.project.timezone))
                window_end = datetime(2026, 4, 20, 1, tzinfo=picked_at.tzinfo)
                with patch("dropline.scheduler.random.Random") as random_class:
                    random_class.return_value.randint.side_effect = lambda lower, upper: upper
                    run_scheduler_tick(settings, pipeline, now=picked_at)
                target = datetime.fromisoformat(store.get_kv(TARGET_SEND_TIME_KEY))
                self.assertEqual(target, window_end - timedelta(minutes=30))
                tick = picked_at.replace(hour=22, minute=phase_minutes, second=30)
                while tick <= window_end:
                    run_scheduler_tick(settings, pipeline, now=tick)
                    tick += timedelta(minutes=30)
                self.assertEqual(pipeline.run_count, 1)
                self.assertLessEqual(datetime.fromisoformat(store.get_kv(SENT_TIME_KEY)), window_end)

    def test_scheduler_tick_command_logs_started_and_finished_for_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            pipeline = _FakePipeline(
                store,
                RunOutcome(success=True, run_id="run-skip", mode="initiative", batch_id="batch-skip"),
            )
            started_at = datetime(2026, 4, 5, 20, 8, tzinfo=ZoneInfo("America/Los_Angeles"))
            finished_at = started_at + timedelta(seconds=2)

            with patch(
                "dropline.scheduler_tick.load_settings",
                return_value=settings,
            ), patch(
                "dropline.scheduler_tick.PipelineService",
                return_value=pipeline,
            ), patch(
                "dropline.scheduler_tick.run_scheduler_tick",
                return_value=None,
            ), patch(
                "dropline.scheduler_tick.now_in_timezone",
                side_effect=[started_at, finished_at],
            ), patch(
                "dropline.scheduler_tick.time.perf_counter",
                side_effect=[10.0, 12.0],
            ), self.assertLogs("dropline.scheduler_tick", level="INFO") as captured:
                exit_code = scheduler_tick_command(str(root / "config.yaml"))

            self.assertEqual(exit_code, 0)
            output = "\n".join(captured.output)
            self.assertIn("tick_started", output)
            self.assertIn("tick_finished", output)
            self.assertIn("event=skipped", output)
            self.assertIn("duration_ms=2000", output)

    def test_scheduler_tick_command_logs_run_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            store.initialize()
            started_at = datetime(2026, 4, 5, 22, 31, tzinfo=ZoneInfo("America/Los_Angeles"))
            store.set_kv(SCHEDULED_FOR_DATE_KEY, started_at.date().isoformat())
            store.set_kv(TARGET_PICKED_AT_KEY, started_at.replace(hour=0, minute=5).isoformat())
            store.set_kv(TARGET_SEND_TIME_KEY, started_at.replace(hour=22, minute=30).isoformat())
            pipeline = _FakePipeline(
                store,
                RunOutcome(success=True, run_id="run-logged", mode="initiative", batch_id="batch-logged"),
            )

            def fake_tick(*args, **kwargs):
                store.set_kv(SENT_TIME_KEY, started_at.isoformat())
                return pipeline._outcome

            finished_at = started_at + timedelta(seconds=3)

            with patch(
                "dropline.scheduler_tick.load_settings",
                return_value=settings,
            ), patch(
                "dropline.scheduler_tick.PipelineService",
                return_value=pipeline,
            ), patch(
                "dropline.scheduler_tick.run_scheduler_tick",
                side_effect=fake_tick,
            ), patch(
                "dropline.scheduler_tick.now_in_timezone",
                side_effect=[started_at, finished_at],
            ), patch(
                "dropline.scheduler_tick.time.perf_counter",
                side_effect=[20.0, 23.0],
            ), self.assertLogs("dropline.scheduler_tick", level="INFO") as captured:
                exit_code = scheduler_tick_command(str(root / "config.yaml"))

            self.assertEqual(exit_code, 0)
            output = "\n".join(captured.output)
            self.assertIn("tick_started", output)
            self.assertIn("tick_finished", output)
            self.assertIn("event=run_succeeded", output)
            self.assertIn("run_id=run-logged", output)
            self.assertIn("mode=initiative", output)
            self.assertIn("batch_id=batch-logged", output)
            self.assertIn("duration_ms=3000", output)

    def test_scheduler_tick_command_skips_pipeline_during_darkwake(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            started_at = datetime(2026, 4, 5, 22, 31, tzinfo=ZoneInfo("America/Los_Angeles"))
            finished_at = started_at + timedelta(seconds=1)

            with patch(
                "dropline.scheduler_tick.load_settings",
                return_value=settings,
            ), patch(
                "dropline.scheduler_tick.read_power_context",
                return_value=PowerContext(
                    clamshell_closed=True,
                    user_is_active=False,
                    user_triggered_full_wake=False,
                    wake_type="Network",
                ),
            ), patch(
                "dropline.scheduler_tick.PipelineService",
            ) as pipeline_service, patch(
                "dropline.scheduler_tick.run_scheduler_tick",
            ) as run_tick, patch(
                "dropline.scheduler_tick.now_in_timezone",
                side_effect=[started_at, finished_at],
            ), patch(
                "dropline.scheduler_tick.time.perf_counter",
                side_effect=[30.0, 31.0],
            ), self.assertLogs("dropline.scheduler_tick", level="INFO") as captured:
                exit_code = scheduler_tick_command(str(root / "config.yaml"))

            self.assertEqual(exit_code, 0)
            self.assertFalse(run_tick.called)
            pipeline_service.assert_not_called()
            output = "\n".join(captured.output)
            self.assertIn("event=skipped_darkwake", output)
            self.assertIn("power_state=clamshell_closed=yes user_is_active=no", output)

    def test_run_scheduler_tick_skips_before_daily_pick_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            pipeline = _FakePipeline(
                store,
                RunOutcome(success=True, run_id="run-1", mode="initiative", batch_id="batch-1"),
            )
            now = datetime(2026, 4, 2, 0, 4, tzinfo=ZoneInfo("America/Los_Angeles"))

            with patch("dropline.scheduler.pick_target_send_time", return_value=now.replace(hour=22, minute=0)):
                outcome = run_scheduler_tick(settings, pipeline, now=now)

            self.assertIsNone(outcome)
            self.assertEqual(pipeline.run_count, 0)
            self.assertFalse(store.get_kv(SCHEDULED_FOR_DATE_KEY))
            self.assertFalse(store.get_kv(TARGET_PICKED_AT_KEY))
            self.assertFalse(store.get_kv(TARGET_SEND_TIME_KEY))

    def test_run_scheduler_tick_picks_today_and_skips_until_due(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            pipeline = _FakePipeline(
                store,
                RunOutcome(success=True, run_id="run-2", mode="reply", batch_id="batch-2"),
            )
            now = datetime(2026, 4, 2, 21, 0, tzinfo=ZoneInfo("America/Los_Angeles"))

            with patch("dropline.scheduler.pick_target_send_time", return_value=now.replace(hour=22, minute=30)):
                outcome = run_scheduler_tick(settings, pipeline, now=now)

            self.assertIsNone(outcome)
            self.assertEqual(pipeline.run_count, 0)
            self.assertEqual(store.get_kv(SCHEDULED_FOR_DATE_KEY), "2026-04-02")
            self.assertEqual(store.get_kv(TARGET_PICKED_AT_KEY), now.isoformat())
            self.assertEqual(store.get_kv(TARGET_SEND_TIME_KEY), now.replace(hour=22, minute=30).isoformat())
            self.assertFalse(store.get_kv(SENT_TIME_KEY))

    def test_run_scheduler_tick_runs_once_when_due(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            store.initialize()
            now = datetime(2026, 4, 2, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
            store.set_kv(SCHEDULED_FOR_DATE_KEY, now.date().isoformat())
            store.set_kv(TARGET_PICKED_AT_KEY, now.replace(hour=0, minute=5).isoformat())
            store.set_kv(TARGET_SEND_TIME_KEY, now.replace(hour=21, minute=15).isoformat())
            pipeline = _FakePipeline(
                store,
                RunOutcome(success=True, run_id="run-3", mode="initiative", batch_id="batch-3"),
            )

            outcome = run_scheduler_tick(settings, pipeline, now=now)

            self.assertEqual(outcome, pipeline._outcome)
            self.assertEqual(pipeline.run_count, 1)
            self.assertEqual(store.get_kv(SENT_TIME_KEY), now.isoformat())

    def test_cadence_skipped_run_counts_as_done_for_the_day(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            store.initialize()
            now = datetime(2026, 4, 2, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
            store.set_kv(SCHEDULED_FOR_DATE_KEY, now.date().isoformat())
            store.set_kv(TARGET_PICKED_AT_KEY, now.replace(hour=0, minute=5).isoformat())
            store.set_kv(TARGET_SEND_TIME_KEY, now.replace(hour=21, minute=15).isoformat())
            pipeline = _FakePipeline(
                store,
                RunOutcome(success=True, run_id="run-skip", mode="initiative", batch_id="batch-skip", skipped=True),
            )

            with self.assertLogs("dropline.scheduler", level="INFO") as captured:
                run_scheduler_tick(settings, pipeline, now=now)
            later = run_scheduler_tick(settings, pipeline, now=now + timedelta(minutes=10))

            self.assertIn("Scheduled run skipped by cadence: run-skip", "\n".join(captured.output))

            self.assertIsNone(later)
            self.assertEqual(pipeline.run_count, 1)
            self.assertEqual(store.get_kv(SENT_TIME_KEY), now.isoformat())

    def test_tick_event_marks_cadence_skipped_run(self) -> None:
        started_at = datetime(2026, 4, 2, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
        state = {key: "" for key in SCHEDULE_STATE_KEYS}
        skipped = RunOutcome(success=True, run_id="run-skip", mode="initiative", batch_id="b", skipped=True)

        event = _classify_tick_event(started_at=started_at, before_state=state, after_state=state, outcome=skipped)

        self.assertEqual(event, "run_skipped")

    def test_run_scheduler_tick_skips_after_send_time_if_already_sent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            store.initialize()
            now = datetime(2026, 4, 2, 22, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
            store.set_kv(SCHEDULED_FOR_DATE_KEY, now.date().isoformat())
            store.set_kv(TARGET_PICKED_AT_KEY, now.replace(hour=0, minute=5).isoformat())
            store.set_kv(TARGET_SEND_TIME_KEY, now.replace(hour=20, minute=0).isoformat())
            store.set_kv(SENT_TIME_KEY, now.replace(hour=21, minute=15).isoformat())
            pipeline = _FakePipeline(
                store,
                RunOutcome(success=True, run_id="run-4", mode="initiative", batch_id="batch-4"),
            )

            outcome = run_scheduler_tick(settings, pipeline, now=now)

            self.assertIsNone(outcome)
            self.assertEqual(pipeline.run_count, 0)

    def test_run_scheduler_tick_catches_up_yesterday_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            store.initialize()
            now = datetime(2026, 4, 5, 1, 3, tzinfo=ZoneInfo("America/Los_Angeles"))
            yesterday = now.date() - timedelta(days=1)
            store.set_kv(SCHEDULED_FOR_DATE_KEY, yesterday.isoformat())
            store.set_kv(TARGET_PICKED_AT_KEY, datetime(2026, 4, 4, 0, 28, tzinfo=now.tzinfo).isoformat())
            store.set_kv(TARGET_SEND_TIME_KEY, datetime(2026, 4, 4, 22, 32, tzinfo=now.tzinfo).isoformat())
            pipeline = _FakePipeline(
                store,
                RunOutcome(success=True, run_id="run-5", mode="initiative", batch_id="batch-5"),
            )

            outcome = run_scheduler_tick(settings, pipeline, now=now)

            self.assertEqual(outcome, pipeline._outcome)
            self.assertEqual(pipeline.run_count, 1)
            self.assertEqual(store.get_kv(SCHEDULED_FOR_DATE_KEY), yesterday.isoformat())
            self.assertEqual(store.get_kv(SENT_TIME_KEY), now.isoformat())

    def test_pick_target_send_time_supports_cross_midnight_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            _write_schedule_window(root, window_start="22:00", window_end="01:00")
            settings = load_test_settings(root)
            now = datetime(2026, 4, 2, 12, 0, tzinfo=ZoneInfo("America/Los_Angeles"))

            target = pick_target_send_time(settings, now)

        self.assertGreaterEqual(target, datetime(2026, 4, 2, 22, 0, tzinfo=now.tzinfo))
        self.assertLessEqual(target, datetime(2026, 4, 3, 1, 0, tzinfo=now.tzinfo))

    def test_run_scheduler_tick_runs_cross_midnight_previous_day_window_when_due(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            _write_schedule_window(root, window_start="22:00", window_end="01:00")
            settings = load_test_settings(root)
            store = StateStore(settings)
            store.initialize()
            now = datetime(2026, 4, 3, 0, 30, tzinfo=ZoneInfo("America/Los_Angeles"))
            scheduled_for_date = now.date() - timedelta(days=1)
            store.set_kv(SCHEDULED_FOR_DATE_KEY, scheduled_for_date.isoformat())
            store.set_kv(TARGET_PICKED_AT_KEY, datetime(2026, 4, 2, 0, 5, tzinfo=now.tzinfo).isoformat())
            store.set_kv(TARGET_SEND_TIME_KEY, now.isoformat())
            pipeline = _FakePipeline(
                store,
                RunOutcome(success=True, run_id="run-cross-midnight", mode="initiative", batch_id="batch-cross"),
            )

            outcome = run_scheduler_tick(settings, pipeline, now=now)

            self.assertEqual(outcome, pipeline._outcome)
            self.assertEqual(pipeline.run_count, 1)
            self.assertEqual(store.get_kv(SENT_TIME_KEY), now.isoformat())

    def test_run_scheduler_tick_skips_cross_midnight_previous_day_window_after_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            _write_schedule_window(root, window_start="22:00", window_end="01:00")
            settings = load_test_settings(root)
            store = StateStore(settings)
            store.initialize()
            now = datetime(2026, 4, 3, 1, 30, tzinfo=ZoneInfo("America/Los_Angeles"))
            scheduled_for_date = now.date() - timedelta(days=1)
            store.set_kv(SCHEDULED_FOR_DATE_KEY, scheduled_for_date.isoformat())
            store.set_kv(TARGET_PICKED_AT_KEY, datetime(2026, 4, 2, 0, 5, tzinfo=now.tzinfo).isoformat())
            store.set_kv(TARGET_SEND_TIME_KEY, datetime(2026, 4, 3, 0, 30, tzinfo=now.tzinfo).isoformat())
            pipeline = _FakePipeline(
                store,
                RunOutcome(success=True, run_id="run-too-late", mode="initiative", batch_id="batch-too-late"),
            )

            outcome = run_scheduler_tick(settings, pipeline, now=now)

            self.assertIsNone(outcome)
            self.assertEqual(pipeline.run_count, 0)
            self.assertFalse(store.get_kv(SENT_TIME_KEY))

    def test_run_scheduler_tick_picks_after_first_wakeup_past_pick_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            pipeline = _FakePipeline(
                store,
                RunOutcome(success=True, run_id="run-6", mode="initiative", batch_id="batch-6"),
            )
            now = datetime(2026, 4, 2, 21, 0, tzinfo=ZoneInfo("America/Los_Angeles"))

            with patch("dropline.scheduler.pick_target_send_time", return_value=now.replace(hour=22, minute=30)):
                outcome = run_scheduler_tick(settings, pipeline, now=now)

            self.assertIsNone(outcome)
            self.assertEqual(pipeline.run_count, 0)
            self.assertEqual(store.get_kv(SCHEDULED_FOR_DATE_KEY), now.date().isoformat())
            self.assertEqual(store.get_kv(TARGET_PICKED_AT_KEY), now.isoformat())
            self.assertEqual(store.get_kv(TARGET_SEND_TIME_KEY), now.replace(hour=22, minute=30).isoformat())

    def test_build_launchd_plist_uses_absolute_paths(self) -> None:
        repo_root = Path("/tmp/dropline")
        paths = build_launchd_paths(repo_root, "com.example.dropline")
        payload = build_launchd_plist(
            label="com.example.dropline",
            python_executable="/usr/bin/python3",
            repo_root=repo_root,
            config_path=repo_root / "config.yaml",
            interval_seconds=1800,
            stdout_log_path=paths.stdout_log_path,
            stderr_log_path=paths.stderr_log_path,
        )

        self.assertEqual(payload["Label"], "com.example.dropline")
        self.assertEqual(
            payload["ProgramArguments"],
            [
                "/usr/bin/python3",
                "-m",
                "dropline",
                "scheduler-tick",
                "--config",
                "/tmp/dropline/config.yaml",
            ],
        )
        self.assertEqual(payload["WorkingDirectory"], "/tmp/dropline")
        self.assertEqual(payload["StartInterval"], 1800)
        self.assertTrue(str(payload["StandardOutPath"]).endswith("runtime_logs/com.example.dropline.out.log"))
        self.assertTrue(str(payload["StandardErrorPath"]).endswith("runtime_logs/com.example.dropline.err.log"))
