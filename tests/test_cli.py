from __future__ import annotations

import io
import shlex
import sys
import tempfile
import unittest
from collections.abc import Iterable
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from dropline import cli
from dropline import run_once as run_once_module
from dropline.alerts import (
    ALERT_KIND_FAILURES,
    ALERT_KIND_QUARANTINE,
    last_alert_at_key,
)
from dropline.models import NormalizedInboundMessage, RunOutcome
from dropline.scheduler import SCHEDULED_FOR_DATE_KEY, TARGET_SEND_TIME_KEY
from dropline.storage import StateStore
from tests.helpers import create_test_repo, load_test_settings, mark_consumed


def _input_sequence(values: Iterable[str]):
    iterator = iter(values)

    def _reader(_prompt: str) -> str:
        return next(iterator)

    return _reader


class InteractiveCLITests(unittest.TestCase):
    def test_repl_preserves_windows_paths_and_removes_argument_quotes(self) -> None:
        cases = (
            (r"C:\Users\alice\dropline\config.yaml", r"C:\Users\alice\dropline\config.yaml"),
            ("'C:\\Users\\alice\\config.yaml'", r"C:\Users\alice\config.yaml"),
            ('"C:\\Users\\Alice Smith\\config.yaml"', r"C:\Users\Alice Smith\config.yaml"),
            ('"C:\\a b\\"', 'C:\\a b\\'),
        )
        for argument, expected in cases:
            with self.subTest(argument=argument), patch("dropline.cli.sys.platform", "win32"), patch(
                "dropline.cli.run_once.run_once_command", return_value=0,
            ) as run_once:
                cli.run_repl(input_fn=_input_sequence([f"run-once --config {argument}", "exit"]), output=io.StringIO())
                run_once.assert_called_once_with(expected, force=False)

    def test_run_once_force_flag_bypasses_cadence(self) -> None:
        with patch("dropline.cli.run_once.run_once_command", return_value=0) as run_once:
            cli.main(["run-once", "--force"], output=io.StringIO())

        run_once.assert_called_once_with("config.yaml", force=True)

    def test_run_once_command_maps_force_to_cadence(self) -> None:
        skipped = RunOutcome(success=True, run_id="run-skip", mode="initiative", batch_id="b", skipped=True)
        for force in (False, True):
            with self.subTest(force=force), tempfile.TemporaryDirectory() as tmp_dir:
                root = Path(tmp_dir)
                create_test_repo(root)
                stdout = io.StringIO()
                with patch("dropline.run_once.PipelineService") as service, redirect_stdout(stdout):
                    service.return_value.run_once.return_value = skipped
                    exit_code = run_once_module.run_once_command(str(root / "config.yaml"), force=force)

                service.return_value.run_once.assert_called_once_with(respect_cadence=not force)
                self.assertEqual(exit_code, 0)
                self.assertIn("use --force", stdout.getvalue())

    def test_posix_repl_keeps_shell_quoting_and_escape_rules(self) -> None:
        with patch("dropline.cli.sys.platform", "darwin"):
            self.assertEqual(cli._split_command_line(r'''run-once --config '/tmp/a b.yaml' '''),
                             ["run-once", "--config", "/tmp/a b.yaml"])
            self.assertEqual(cli._split_command_line(r"run-once --config /tmp/a\ b.yaml"),
                             ["run-once", "--config", "/tmp/a b.yaml"])

    def test_repl_dispatches_list_command(self) -> None:
        output = io.StringIO()
        with patch("dropline.cli.profiles.list_profiles", return_value=0) as list_profiles:
            exit_code = cli.main([], input_fn=_input_sequence(["list", "exit"]), output=output)

        self.assertEqual(exit_code, 0)
        list_profiles.assert_called_once_with("config.yaml")
        self.assertIn("dropline interactive CLI", output.getvalue())

    def test_direct_config_command_is_rejected(self) -> None:
        output = io.StringIO()
        exit_code = cli.main(["config", "show"], output=output)
        self.assertEqual(exit_code, 1)
        self.assertIn("Unknown command: config", output.getvalue())

    def test_help_omits_usage_header(self) -> None:
        output = io.StringIO()
        exit_code = cli.main(["help"], output=output)

        self.assertEqual(exit_code, 0)
        rendered = output.getvalue()
        self.assertNotIn("dropline interactive CLI", rendered)
        self.assertNotIn("Usage:", rendered)
        self.assertNotIn("python -m dropline", rendered)
        self.assertNotIn("config", rendered)

    def test_help_config_is_rejected(self) -> None:
        output = io.StringIO()
        exit_code = cli.main(["help", "config"], output=output)

        self.assertEqual(exit_code, 1)
        self.assertIn("Unknown command: config", output.getvalue())

    def test_help_aligns_long_command_names_and_wraps_descriptions(self) -> None:
        output = io.StringIO()
        with patch("dropline.cli._root_help_width", return_value=64):
            exit_code = cli.main(["help"], output=output)

        self.assertEqual(exit_code, 0)
        rendered = output.getvalue()
        self.assertNotIn("mark-stale-runs-failedMark", rendered)
        self.assertIn("  mark-stale-runs-failed  Mark stale running runs as failed", rendered)
        for line in rendered.splitlines():
            self.assertLessEqual(len(line), 64)

    def test_generate_character_prompts_for_missing_values(self) -> None:
        output = io.StringIO()
        with patch("dropline.cli._configure_logging_from_config") as configure_logging:
            with patch("dropline.cli.profiles.generate_character_profile", return_value=0) as generate_character:
                exit_code = cli.main(
                    [],
                    input_fn=_input_sequence(["generate-character", "甘雨", "原神", "exit"]),
                    output=output,
                )

        self.assertEqual(exit_code, 0)
        configure_logging.assert_called_once_with("config.yaml", require_active_profile=False)
        generate_character.assert_called_once_with("config.yaml", work_title="原神", character_name="甘雨")

    def test_generate_character_command_configures_logging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            output = io.StringIO()
            with patch("dropline.cli.profiles.generate_character_profile", return_value=0):
                with patch("dropline.cli.logging.basicConfig") as basic_config:
                    exit_code = cli.main(
                        [
                            "generate-character",
                            "--config",
                            str(root / "config.yaml"),
                            "--character",
                            "甘雨",
                        ],
                        output=output,
                    )

        self.assertEqual(exit_code, 0)
        basic_config.assert_called_once()
        self.assertEqual(basic_config.call_args.kwargs["level"], 20)
        self.assertEqual(
            basic_config.call_args.kwargs["format"],
            "%(asctime)s %(levelname)s %(name)s: %(message)s",
        )

    def test_select_prompt_lists_available_characters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            output = io.StringIO()
            with patch("dropline.cli.profiles.select_profile", return_value=0) as select_profile:
                exit_code = cli.main(
                    [],
                    input_fn=_input_sequence(
                        [
                            f"select --config {shlex.quote(str(root / 'config.yaml'))}",
                            "刻晴",
                            "青梅竹马",
                            "exit",
                        ]
                    ),
                    output=output,
                )

            self.assertEqual(exit_code, 0)
            select_profile.assert_called_once_with(
                str(root / "config.yaml"),
                character_slug_value="keqing",
                relationship_slug_value="childhood-friends",
            )
            rendered = output.getvalue()
            self.assertIn("Available characters:", rendered)
            self.assertIn("- 刻晴 / 原神", rendered)
            self.assertIn("刻晴 / 原神", rendered)

    def test_select_prompt_lists_relationships_for_chosen_character(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            output = io.StringIO()
            with patch("dropline.cli.profiles.select_profile", return_value=0):
                exit_code = cli.main(
                    [],
                    input_fn=_input_sequence(
                        [
                            f"select --config {shlex.quote(str(root / 'config.yaml'))}",
                            "刻晴",
                            "青梅竹马",
                            "exit",
                        ]
                    ),
                    output=output,
                )

            self.assertEqual(exit_code, 0)
            rendered = output.getvalue()
            self.assertIn("Available relationships for 刻晴 / 原神:", rendered)
            self.assertIn("- 青梅竹马", rendered)
            self.assertIn("青梅竹马", rendered)

    def test_select_accepts_relationship_display_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            with patch("dropline.cli.profiles.select_profile", return_value=0) as select_profile:
                exit_code = cli.main(
                    [
                        "select",
                        "--config",
                        str(root / "config.yaml"),
                        "--character",
                        "刻晴",
                        "--relationship",
                        "青梅竹马",
                    ],
                    output=io.StringIO(),
                )

            self.assertEqual(exit_code, 0)
            select_profile.assert_called_once_with(
                str(root / "config.yaml"),
                character_slug_value="keqing",
                relationship_slug_value="childhood-friends",
            )

    def test_alias_command_is_rejected(self) -> None:
        output = io.StringIO()
        with patch("dropline.cli.profiles.list_profiles", return_value=0) as list_profiles:
            exit_code = cli.main(["show_active"], output=output)

        self.assertEqual(exit_code, 1)
        list_profiles.assert_not_called()
        self.assertIn("Unknown command: show_active", output.getvalue())

    def test_direct_show_inbox_dispatches_with_resolved_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            with patch("dropline.cli.profiles.show_inbox", return_value=0) as show_inbox:
                exit_code = cli.main(
                    [
                        "show-inbox",
                        "--config",
                        str(root / "config.yaml"),
                        "--character",
                        "刻晴",
                        "--relationship",
                        "青梅竹马",
                        "--limit",
                        "2",
                    ],
                    output=io.StringIO(),
                )

            self.assertEqual(exit_code, 0)
            show_inbox.assert_called_once_with(
                str(root / "config.yaml"),
                character_slug_value="keqing",
                relationship_slug_value="childhood-friends",
                limit=2,
            )

    def test_show_commands_reject_invalid_limits(self) -> None:
        cases = (
            ("show-inbox", "-1"),
            ("show-outbox", "not-an-int"),
        )
        for command_name, limit in cases:
            with self.subTest(command_name=command_name, limit=limit):
                output = io.StringIO()
                with patch("dropline.cli.profiles.show_inbox", return_value=0) as show_inbox, patch(
                    "dropline.cli.profiles.show_outbox",
                    return_value=0,
                ) as show_outbox:
                    exit_code = cli.main([command_name, "--limit", limit], output=output)

                self.assertEqual(exit_code, 1)
                show_inbox.assert_not_called()
                show_outbox.assert_not_called()
                self.assertIn("--limit must be a positive integer", output.getvalue())

    def test_direct_mode_reports_runtime_errors_without_traceback(self) -> None:
        for error_type in (RuntimeError, OSError):
            with self.subTest(error_type=error_type.__name__):
                output = io.StringIO()
                with patch("dropline.cli.profiles.list_profiles", side_effect=error_type("boom")):
                    exit_code = cli.main(["list"], output=output)

                self.assertEqual(exit_code, 1)
                rendered = output.getvalue()
                self.assertIn("Runtime error: boom", rendered)
                self.assertNotIn("Traceback", rendered)

    def test_delete_session_dispatches_with_resolved_scope_and_yes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            with patch("dropline.cli.profiles.delete_session", return_value=0) as delete_session:
                exit_code = cli.main(
                    [
                        "delete-session",
                        "--config",
                        str(root / "config.yaml"),
                        "--character",
                        "刻晴",
                        "--relationship",
                        "青梅竹马",
                    ],
                    input_fn=_input_sequence(["y"]),
                    output=io.StringIO(),
                )

            self.assertEqual(exit_code, 0)
            delete_session.assert_called_once_with(
                str(root / "config.yaml"),
                character_slug_value="keqing",
                relationship_slug_value="childhood-friends",
                yes=True,
            )

    def test_destructive_commands_yes_skip_confirmation_prompt(self) -> None:
        def _unexpected_prompt(_prompt: str) -> str:
            raise AssertionError("confirmation prompt should be skipped")

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            config_path = str(root / "config.yaml")
            cases = (
                (
                    "dropline.cli.profiles.delete_session",
                    [
                        "delete-session",
                        "--config",
                        config_path,
                        "--character",
                        "刻晴",
                        "--relationship",
                        "青梅竹马",
                        "--yes",
                    ],
                ),
                (
                    "dropline.cli.profiles.delete_inbound",
                    [
                        "delete-inbound",
                        "--config",
                        config_path,
                        "--character",
                        "刻晴",
                        "--relationship",
                        "青梅竹马",
                        "--uid",
                        "7",
                        "--yes",
                    ],
                ),
                (
                    "dropline.cli.profiles.delete_outbound",
                    [
                        "delete-outbound",
                        "--config",
                        config_path,
                        "--character",
                        "刻晴",
                        "--relationship",
                        "青梅竹马",
                        "--message-id",
                        "<outbound@example.com>",
                        "--yes",
                    ],
                ),
                (
                    "dropline.cli.reset_dev_state.reset_dev_state_command",
                    ["reset-dev-state", "--config", config_path, "--yes"],
                ),
                (
                    "dropline.cli.install_scheduler.install_scheduler_command",
                    [
                        "install-scheduler",
                        "--config",
                        config_path,
                        "--task-name",
                        "com.example.scheduler",
                        "--yes",
                    ],
                ),
                (
                    "dropline.cli.uninstall_scheduler.uninstall_scheduler_command",
                    [
                        "uninstall-scheduler",
                        "--config",
                        config_path,
                        "--task-name",
                        "com.example.scheduler",
                        "--yes",
                    ],
                ),
            )

            for patch_target, argv in cases:
                with self.subTest(command=argv[0]):
                    output = io.StringIO()
                    with patch(patch_target, return_value=0) as handler:
                        exit_code = cli.main(argv, input_fn=_unexpected_prompt, output=output)

                    self.assertEqual(exit_code, 0)
                    handler.assert_called_once()

    def test_delete_inbound_requires_exactly_one_target_flag(self) -> None:
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp_dir:
            missing_config_path = str(Path(tmp_dir) / "config.yaml")
            with patch("dropline.cli.profiles.delete_inbound", return_value=0) as delete_inbound:
                exit_code = cli.main(
                    [
                        "delete-inbound",
                        "--config",
                        missing_config_path,
                        "--character",
                        "keqing",
                        "--relationship",
                        "childhood-friends",
                    ],
                    output=output,
                )

        self.assertEqual(exit_code, 1)
        delete_inbound.assert_not_called()
        self.assertIn("exactly one of --uid or --all is required", output.getvalue())

    def test_removed_command_is_rejected(self) -> None:
        output = io.StringIO()
        with patch("dropline.cli.profiles.list_profiles", return_value=0) as list_profiles:
            exit_code = cli.main(["show-runs"], output=output)

        self.assertEqual(exit_code, 1)
        list_profiles.assert_not_called()
        self.assertIn("Unknown command: show-runs", output.getvalue())

    def test_direct_mode_requires_required_arguments_instead_of_prompting(self) -> None:
        output = io.StringIO()
        with patch("dropline.cli.profiles.generate_character_profile", return_value=0) as generate_character:
            exit_code = cli.main(["generate-character"], input_fn=_input_sequence([]), output=output)

        self.assertEqual(exit_code, 1)
        generate_character.assert_not_called()
        self.assertIn("missing required arguments: --character", output.getvalue())

    def test_reset_dev_state_requires_confirmation(self) -> None:
        output = io.StringIO()
        with patch("dropline.cli.reset_dev_state.reset_dev_state_command", return_value=0) as reset_command:
            exit_code = cli.main(["reset-dev-state"], input_fn=_input_sequence(["n"]), output=output)

        self.assertEqual(exit_code, 1)
        reset_command.assert_not_called()
        self.assertIn("Cancelled.", output.getvalue())

    def test_install_scheduler_dispatches_to_module(self) -> None:
        output = io.StringIO()
        with patch("dropline.cli.install_scheduler.install_scheduler_command", return_value=0) as install_command:
            exit_code = cli.main(
                ["install-scheduler", "--task-name", "com.example.scheduler"],
                input_fn=_input_sequence(["y"]),
                output=output,
            )

        self.assertEqual(exit_code, 0)
        install_command.assert_called_once_with(
            "config.yaml",
            task_name="com.example.scheduler",
            python_executable=sys.executable,
            no_load=False,
        )

    def test_install_launchd_command_is_rejected(self) -> None:
        output = io.StringIO()
        exit_code = cli.main(["install-launchd"], output=output)

        self.assertEqual(exit_code, 1)
        self.assertIn("Unknown command: install-launchd", output.getvalue())

    def test_mark_stale_runs_failed_help_is_available(self) -> None:
        output = io.StringIO()
        exit_code = cli.main(["mark-stale-runs-failed", "--help"], output=output)

        self.assertEqual(exit_code, 0)
        self.assertIn("Mark stale running runs as failed", output.getvalue())
        self.assertIn("--older-than-days", output.getvalue())
        self.assertIn("--dry-run", output.getvalue())

    def test_mark_stale_runs_failed_rejects_non_positive_days(self) -> None:
        output = io.StringIO()
        exit_code = cli.main(["mark-stale-runs-failed", "--older-than-days", "0"], output=output)

        self.assertEqual(exit_code, 1)
        self.assertIn("--older-than-days must be a positive integer", output.getvalue())

    def test_mark_stale_runs_failed_dry_run_and_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            store.initialize()
            store.start_run("run-stale", "2026-04-08T11:59:59+00:00")

            fixed_now = datetime(2026, 4, 15, 12, 0, tzinfo=ZoneInfo("UTC"))
            dry_run_stdout = io.StringIO()
            with patch("dropline.stale_runs.now_in_timezone", return_value=fixed_now), redirect_stdout(dry_run_stdout):
                dry_run_exit_code = cli.main(
                    [
                        "mark-stale-runs-failed",
                        "--config",
                        str(root / "config.yaml"),
                        "--dry-run",
                    ],
                    output=io.StringIO(),
                )

            self.assertEqual(dry_run_exit_code, 0)
            self.assertIn("Stale running runs candidate count: 1", dry_run_stdout.getvalue())
            self.assertIn("run_id=run-stale", dry_run_stdout.getvalue())
            self.assertEqual(store.list_recent_runs(limit=1)[0].status, "running")

            update_stdout = io.StringIO()
            with patch("dropline.stale_runs.now_in_timezone", return_value=fixed_now), redirect_stdout(update_stdout):
                update_exit_code = cli.main(
                    [
                        "mark-stale-runs-failed",
                        "--config",
                        str(root / "config.yaml"),
                    ],
                    output=io.StringIO(),
                )

            self.assertEqual(update_exit_code, 0)
            self.assertIn("Marked stale running runs failed: 1", update_stdout.getvalue())
            self.assertIn("run_id=run-stale", update_stdout.getvalue())
            updated_run = store.list_recent_runs(limit=1)[0]
            self.assertEqual(updated_run.status, "failed")
            self.assertEqual(updated_run.error_stage, "stale_running")

    def _store_inbound(self, store: StateStore, root: Path, uid: int, subject: str) -> None:
        store.upsert_inbound_message(
            NormalizedInboundMessage(
                message_id=f"<uid-{uid}@example.com>",
                imap_uid=uid,
                from_email="user@example.com",
                subject=subject,
                received_at="2026-04-02T12:00:00-07:00",
                body_text=subject,
                body_html_present=False,
                attachments=[],
            ),
            raw_path=root / f"uid-{uid}.eml",
        )

    def test_help_lists_status_and_requeue_inbound(self) -> None:
        output = io.StringIO()
        exit_code = cli.main(["help"], output=output)

        self.assertEqual(exit_code, 0)
        rendered = output.getvalue()
        self.assertIn("  status ", rendered)
        self.assertIn("  requeue-inbound ", rendered)

    def test_status_command_prints_session_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            store.initialize()
            store.start_run("run-ok", "2026-04-01T13:00:00-07:00")
            store.update_run_context("run-ok", "initiative", "initiative-2026-04-01")
            store.finish_run("run-ok", "success", "2026-04-01T13:01:00-07:00")
            store.start_run("run-bad", "2026-04-02T13:00:00-07:00")
            store.update_run_context("run-bad", "reply", "batch-bad")
            store.finish_run(
                "run-bad",
                "failed",
                "2026-04-02T13:01:00-07:00",
                error_stage="stage2",
                error_message="boom",
            )
            store.record_run_failure(failed_at="2026-04-02T13:01:00-07:00")
            self._store_inbound(store, root, 3, "third")
            self._store_inbound(store, root, 4, "fourth")
            store.record_inbound_attempt_failure(
                [(0, 3)],
                error_stage="stage2",
                message="boom",
                attempted_at="2026-04-02T13:01:00-07:00",
                max_attempts=1,
            )
            store.record_pending_outbound_message(
                message_id="<pending@example.com>",
                sent_at="2026-04-02T13:00:30-07:00",
                to_email="user@example.com",
                subject="pending",
                raw_path=root / "pending.eml",
                image_path=None,
                run_id="run-bad",
                batch_id="batch-bad",
                stage1_path=root / "stage1.json",
                stage2_path=root / "stage2.json",
            )
            store.set_last_seen_imap_uid(9)
            store.set_last_consumed_imap_uid(4)
            store.set_kv("imap_uidvalidity", "777")
            store.set_kv(SCHEDULED_FOR_DATE_KEY, "2026-04-02")
            store.set_kv(TARGET_SEND_TIME_KEY, "2026-04-02T21:15:00-07:00")
            store.increment_runs_today(date(2026, 4, 2))
            store.set_kv(last_alert_at_key(ALERT_KIND_FAILURES), "2026-04-02T13:02:00-07:00")
            store.set_kv(last_alert_at_key(ALERT_KIND_QUARANTINE), "2026-04-02T13:03:00-07:00")
            fixed_now = datetime(2026, 4, 2, 14, 0, tzinfo=ZoneInfo("America/Los_Angeles"))

            stdout = io.StringIO()
            with patch("dropline.recovery.now_in_timezone", return_value=fixed_now), redirect_stdout(stdout):
                exit_code = cli.main(["status", "--config", str(root / "config.yaml")], output=io.StringIO())

            self.assertEqual(exit_code, 0)
            rendered = stdout.getvalue()
            self.assertIn("Session: keqing / childhood-friends", rendered)
            self.assertIn("Now: 2026-04-02T14:00:00-07:00", rendered)
            self.assertIn(
                "Last successful run: run_id=run-ok mode=initiative batch_id=initiative-2026-04-01 "
                "finished_at=2026-04-01T13:01:00-07:00",
                rendered,
            )
            self.assertIn(
                "Last failed run: run_id=run-bad error_stage=stage2 finished_at=2026-04-02T13:01:00-07:00 error=boom",
                rendered,
            )
            self.assertIn("Consecutive failures: 1 last_failed_at=2026-04-02T13:01:00-07:00", rendered)
            self.assertIn("Inbound: unconsumed=1 quarantined=1", rendered)
            self.assertIn(
                "  - quarantined uid=3 attempts=1 quarantined_at=2026-04-02T13:01:00-07:00 last_error=stage2: boom",
                rendered,
            )
            self.assertIn("Pending outbound: 1", rendered)
            self.assertIn("IMAP: last_seen_uid=9 last_consumed_uid=4 uidvalidity=777", rendered)
            self.assertIn(
                "Schedule: scheduled_for_date=2026-04-02 target_send_time=2026-04-02T21:15:00-07:00 sent_time=- runs_today=1",
                rendered,
            )
            self.assertIn(
                "Last alert: failures=2026-04-02T13:02:00-07:00 quarantine=2026-04-02T13:03:00-07:00",
                rendered,
            )

    def test_status_command_without_history_prints_none_markers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            fixed_now = datetime(2026, 4, 2, 14, 0, tzinfo=ZoneInfo("America/Los_Angeles"))

            stdout = io.StringIO()
            with patch("dropline.recovery.now_in_timezone", return_value=fixed_now), redirect_stdout(stdout):
                exit_code = cli.main(["status", "--config", str(root / "config.yaml")], output=io.StringIO())

            self.assertEqual(exit_code, 0)
            rendered = stdout.getvalue()
            self.assertIn("Last successful run: none", rendered)
            self.assertIn("Last failed run: none", rendered)
            self.assertIn("Consecutive failures: 0 last_failed_at=-", rendered)
            self.assertIn("Inbound: unconsumed=0 quarantined=0", rendered)
            self.assertIn("Pending outbound: 0", rendered)
            self.assertIn("IMAP: last_seen_uid=0 last_consumed_uid=0\n", rendered)
            self.assertNotIn("uidvalidity", rendered)
            self.assertIn("Schedule: scheduled_for_date=- target_send_time=- sent_time=- runs_today=0", rendered)
            self.assertIn("Last alert: failures=none quarantine=none", rendered)

    def test_requeue_inbound_command_clears_quarantine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            store.initialize()
            self._store_inbound(store, root, 3, "third")
            store.record_inbound_attempt_failure(
                [(0, 3)],
                error_stage="stage2",
                message="boom",
                attempted_at="2026-04-02T13:01:00-07:00",
                max_attempts=1,
            )
            self.assertEqual(store.list_unconsumed_inbound(), [])

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = cli.main(
                    ["requeue-inbound", "--config", str(root / "config.yaml"), "--uid", "3"],
                    output=io.StringIO(),
                )

            self.assertEqual(exit_code, 0)
            self.assertIn("Requeued inbound message: uid=3 uidvalidity=0", stdout.getvalue())
            self.assertIn("Session: keqing / childhood-friends", stdout.getvalue())
            messages = store.list_unconsumed_inbound()
            self.assertEqual([item.imap_uid for item in messages], [3])
            self.assertEqual(messages[0].attempt_count, 0)
            self.assertIsNone(messages[0].last_error)
            self.assertIsNone(messages[0].quarantined_at)
            self.assertEqual(store.count_quarantined_inbound(), 0)

            missing_stdout = io.StringIO()
            with redirect_stdout(missing_stdout):
                missing_exit_code = cli.main(
                    ["requeue-inbound", "--config", str(root / "config.yaml"), "--uid", "99"],
                    output=io.StringIO(),
                )

            self.assertEqual(missing_exit_code, 1)
            self.assertIn("Inbound message not found: uid=99", missing_stdout.getvalue())

            # A UID that exists but is not quarantined is reported for what it is, not as "not found".
            self._store_inbound(store, root, 4, "fourth")
            self._store_inbound(store, root, 5, "fifth")
            mark_consumed(store, [(0, 4)], batch_id="batch-answered")
            store.record_inbound_attempt_failure(
                [(0, 5)],
                error_stage="stage2",
                message="boom",
                attempted_at="2026-04-02T13:02:00-07:00",
                max_attempts=3,
            )
            expected_notes = {
                4: "uid=4 uidvalidity=0 was already answered (batch batch-answered); nothing to requeue.",
                5: "uid=5 uidvalidity=0 is still waiting in the queue (attempts=1); nothing to requeue.",
            }
            for uid, note in expected_notes.items():
                with self.subTest(uid=uid):
                    not_quarantined_stdout = io.StringIO()
                    with redirect_stdout(not_quarantined_stdout):
                        not_quarantined_exit_code = cli.main(
                            ["requeue-inbound", "--config", str(root / "config.yaml"), "--uid", str(uid)],
                            output=io.StringIO(),
                        )
                    self.assertEqual(not_quarantined_exit_code, 1)
                    self.assertIn(f"Inbound message is not quarantined: {note}", not_quarantined_stdout.getvalue())
            self.assertEqual(store.get_inbound_message(4).consumed_batch_id, "batch-answered")
            self.assertEqual(store.get_inbound_message(5).attempt_count, 1)

    def test_requeue_inbound_rejects_invalid_or_missing_uid(self) -> None:
        for argv in (["requeue-inbound", "--uid", "0"], ["requeue-inbound", "--uid", "abc"]):
            with self.subTest(argv=argv):
                output = io.StringIO()
                with patch("dropline.cli.recovery.requeue_inbound_command", return_value=0) as handler:
                    exit_code = cli.main(argv, output=output)

                self.assertEqual(exit_code, 1)
                handler.assert_not_called()
                self.assertIn("--uid must be a positive integer", output.getvalue())

        output = io.StringIO()
        with patch("dropline.cli.recovery.requeue_inbound_command", return_value=0) as handler:
            exit_code = cli.main(["requeue-inbound"], input_fn=_input_sequence([]), output=output)

        self.assertEqual(exit_code, 1)
        handler.assert_not_called()
        self.assertIn("missing required arguments: --uid", output.getvalue())

    def test_requeue_inbound_prompts_for_uid_in_interactive_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            output = io.StringIO()
            with patch("dropline.cli.recovery.requeue_inbound_command", return_value=0) as handler:
                exit_code = cli.main(
                    [],
                    input_fn=_input_sequence(
                        [
                            f"requeue-inbound --config {shlex.quote(str(root / 'config.yaml'))}",
                            "12",
                            "exit",
                        ]
                    ),
                    output=output,
                )

            self.assertEqual(exit_code, 0)
            handler.assert_called_once_with(str(root / "config.yaml"), imap_uid=12)

    def test_show_inbox_marks_quarantined_messages_and_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            create_test_repo(root)
            settings = load_test_settings(root)
            store = StateStore(settings)
            store.initialize()
            self._store_inbound(store, root, 3, "third")
            self._store_inbound(store, root, 4, "fourth")
            self._store_inbound(store, root, 5, "fifth")
            store.record_inbound_attempt_failure(
                [(0, 3)],
                error_stage="stage2",
                message="boom",
                attempted_at="2026-04-02T13:01:00-07:00",
                max_attempts=1,
            )
            store.record_inbound_attempt_failure(
                [(0, 4)],
                error_stage="image",
                message="no image",
                attempted_at="2026-04-02T13:05:00-07:00",
                max_attempts=3,
            )

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = cli.main(["show-inbox", "--config", str(root / "config.yaml")], output=io.StringIO())

            self.assertEqual(exit_code, 0)
            rendered = stdout.getvalue()
            self.assertIn("Unconsumed inbound: 2", rendered)
            self.assertIn("Quarantined inbound: 1", rendered)
            self.assertIn(
                "  - uid=3 uidvalidity=0 received_at=2026-04-02T12:00:00-07:00 from=user@example.com subject=third",
                rendered,
            )
            self.assertIn(
                "subject=third attempts=1 QUARANTINED quarantined_at=2026-04-02T13:01:00-07:00 last_error=stage2: boom",
                rendered,
            )
            self.assertIn("subject=fourth attempts=1 last_error=image: no image", rendered)
            self.assertNotIn("subject=fourth attempts=1 QUARANTINED", rendered)
            self.assertIn("subject=fifth\n", rendered)

    def test_root_help_lists_memory_ui(self) -> None:
        output = io.StringIO()
        exit_code = cli.main(["help"], output=output)

        self.assertEqual(exit_code, 0)
        self.assertIn("  memory-ui", output.getvalue())

    def test_memory_ui_help_is_available(self) -> None:
        output = io.StringIO()
        exit_code = cli.main(["memory-ui", "--help"], output=output)

        self.assertEqual(exit_code, 0)
        rendered = output.getvalue()
        self.assertIn("view and edit the active session's memory", rendered)
        self.assertIn("--host", rendered)
        self.assertIn("--port", rendered)
        self.assertIn("--no-browser", rendered)

    def test_memory_ui_dispatches_to_module(self) -> None:
        output = io.StringIO()
        with patch("dropline.cli.memory_ui.memory_ui_command", return_value=0) as memory_ui_command:
            exit_code = cli.main(["memory-ui", "--port", "0", "--no-browser"], output=output)

        self.assertEqual(exit_code, 0)
        memory_ui_command.assert_called_once_with("config.yaml", host="127.0.0.1", port=0, open_browser=False)

    def test_memory_ui_defaults_open_the_browser_on_port_8765(self) -> None:
        with patch("dropline.cli.memory_ui.memory_ui_command", return_value=0) as memory_ui_command:
            exit_code = cli.main(["memory-ui"], output=io.StringIO())

        self.assertEqual(exit_code, 0)
        memory_ui_command.assert_called_once_with("config.yaml", host="127.0.0.1", port=8765, open_browser=True)

    def test_memory_ui_rejects_invalid_ports(self) -> None:
        for port in ("-1", "65536", "eighty"):
            with self.subTest(port=port):
                output = io.StringIO()
                with patch("dropline.cli.memory_ui.memory_ui_command", return_value=0) as memory_ui_command:
                    exit_code = cli.main(["memory-ui", "--port", port], output=output)

                self.assertEqual(exit_code, 1)
                memory_ui_command.assert_not_called()
                self.assertIn("--port must be an integer between 0 and 65535", output.getvalue())


if __name__ == "__main__":
    unittest.main()
