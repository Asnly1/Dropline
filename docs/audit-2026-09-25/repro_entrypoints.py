"""Offline audit evidence for b3b9840; asserts reproduce known defects.

Run on macOS/POSIX from the repository root with PYTHONPATH=.
Creates temporary state and a venv, but does not register any OS scheduler task.
"""

import subprocess
import venv
from dataclasses import replace
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

from dropline.cli import run_repl
from dropline.models import RunOutcome
from dropline.scheduler import (
    TARGET_SEND_TIME_KEY,
    pick_target_send_time,
    run_scheduler_tick,
)
from dropline.scheduler_support import resolve_python_executable
from dropline.storage import StateStore
from tests.helpers import create_test_repo, load_test_settings
from tests.test_scheduler import _FakePipeline


def repro_venv():
    with TemporaryDirectory(prefix="dropline-review-") as tmp:
        env = Path(tmp) / "venv"
        venv.EnvBuilder(with_pip=False, symlinks=True).create(env)
        executable = env / "bin" / "python"
        resolved = resolve_python_executable(str(executable))
        inspect = "import sys; print(sys.prefix)"
        direct_prefix = subprocess.check_output(
            [str(executable), "-c", inspect], text=True
        ).strip()
        scheduled_prefix = subprocess.check_output(
            [resolved, "-c", inspect], text=True
        ).strip()
        print("venv requested:", executable)
        print("venv scheduler executable:", resolved)
        print("direct prefix:", direct_prefix, "scheduled prefix:", scheduled_prefix)
        assert Path(direct_prefix).resolve() == env.resolve()
        assert Path(scheduled_prefix).resolve() != env.resolve()


def repro_scheduler():
    with TemporaryDirectory(prefix="dropline-review-") as tmp:
        root = Path(tmp)
        create_test_repo(root)
        s = load_test_settings(root)
        s = replace(
            s,
            schedule=replace(
                s.schedule,
                window_start="22:00",
                window_end="01:00",
                check_every_minutes=30,
            ),
        )
        d = datetime(2026, 4, 1, 12, tzinfo=ZoneInfo(s.project.timezone))
        for n in range(31):
            now = d + timedelta(days=n)
            target = pick_target_send_time(s, now)
            if target.date() > now.date() and target.hour == 0 and target.minute > 45:
                break
        else:
            raise AssertionError("fixture search failed")
        p = _FakePipeline(
            StateStore(s),
            RunOutcome(
                success=True, run_id="offline", mode="initiative", batch_id="offline"
            ),
        )
        run_scheduler_tick(s, p, now=now)
        print(
            "scheduler picked:", p.dependencies.state_store.get_kv(TARGET_SEND_TIME_KEY)
        )
        current = now.replace(hour=22, minute=15)
        while current <= (now + timedelta(days=1)).replace(hour=1, minute=15):
            run_scheduler_tick(s, p, now=current)
            print("tick:", current.isoformat(), "run count:", p.run_count)
            current += timedelta(minutes=30)
        print("next target:", p.dependencies.state_store.get_kv(TARGET_SEND_TIME_KEY))
        assert p.run_count == 0
        assert (
            datetime.fromisoformat(
                p.dependencies.state_store.get_kv(TARGET_SEND_TIME_KEY)
            )
            > target
        )


def repro_repl():
    # Patch only the handler; run the real interactive argument parser.
    commands = iter([r"run-once --config C:\Users\alice\dropline\config.yaml", "exit"])
    with patch("dropline.cli.run_once.run_once_command", return_value=0) as handler:
        run_repl(input_fn=lambda _: next(commands), output=StringIO())
        parsed = handler.call_args.args[0]
        print("Windows REPL config parsed:", parsed)
        assert parsed == "C:Usersalicedroplineconfig.yaml"


if __name__ == "__main__":
    repro_venv()
    repro_scheduler()
    repro_repl()
