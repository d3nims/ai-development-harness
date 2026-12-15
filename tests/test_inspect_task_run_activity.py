"""Focused synthetic tests for the read-only task-run activity signal."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import inspect_task_run_activity as activity  # noqa: E402
import record_task_run as recorder  # noqa: E402


def git(root: pathlib.Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def write_record(root: pathlib.Path, task_id: str, timing: dict | None) -> None:
    directory = pathlib.Path(recorder.storage_directory(str(root)))
    directory.mkdir(parents=True, exist_ok=True)
    data = {"task_id": task_id}
    if timing is not None:
        data["timing"] = timing
    (directory / f"{task_id}.json").write_text(json.dumps(data), encoding="utf-8")


class TaskRunActivityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = pathlib.Path(self.tmp.name) / "target"
        self.target.mkdir()
        git(self.target, "init", "-q")
        git(self.target, "config", "user.email", "fixture@example.invalid")
        git(self.target, "config", "user.name", "Fixture")
        git(self.target, "commit", "-q", "--allow-empty", "-m", "seed")

    def test_missing_target_root_argument_is_invalid_input(self) -> None:
        self.assertEqual(activity.main([]), 1)

    def test_nonexistent_target_root_is_invalid_input(self) -> None:
        self.assertEqual(activity.main(["--target-root", str(self.target / "missing")]), 1)

    def test_non_git_target_root_is_invalid_input(self) -> None:
        plain = pathlib.Path(self.tmp.name) / "plain"
        plain.mkdir()
        self.assertEqual(activity.main(["--target-root", str(plain)]), 1)

    def test_default_state_is_off_with_no_records(self) -> None:
        report = activity.inspect(self.target)
        self.assertEqual(report["recording_mode"], "off")
        self.assertEqual(report["record_count"], 0)
        self.assertIsNone(report["most_recent_recorded_at"])
        self.assertTrue(report["read_only"])
        self.assertFalse(report["writes_performed"])

    def test_enabled_with_no_records_yet(self) -> None:
        git(self.target, "config", "--local", "ai-harness.observability.mode", "local-summary")
        report = activity.inspect(self.target)
        self.assertEqual(report["recording_mode"], "local-summary")
        self.assertEqual(report["record_count"], 0)

    def test_counts_records_and_finds_most_recent(self) -> None:
        write_record(self.target, "task-a", {"finished_at": "2026-01-01T00:00:00Z"})
        write_record(self.target, "task-b", {"finished_at": "2026-06-01T00:00:00Z"})
        write_record(self.target, "task-c", {"finished_at": "2026-03-01T00:00:00Z"})
        report = activity.inspect(self.target)
        self.assertEqual(report["record_count"], 3)
        self.assertEqual(report["most_recent_recorded_at"], "2026-06-01T00:00:00Z")

    def test_variable_fraction_width_does_not_break_ordering(self) -> None:
        # 0.095s is chronologically later than 0.09s, but "...09Z" sorts
        # lexicographically *after* "...095Z" as a plain string ('Z' > '5'),
        # so a naive string-max would pick the wrong one.
        write_record(self.target, "earlier", {"finished_at": "2026-01-01T00:00:00.09Z"})
        write_record(self.target, "later", {"finished_at": "2026-01-01T00:00:00.095Z"})
        report = activity.inspect(self.target)
        self.assertEqual(report["most_recent_recorded_at"], "2026-01-01T00:00:00.095Z")

    def test_falls_back_to_started_at_when_finished_at_absent(self) -> None:
        write_record(self.target, "task-a", {"started_at": "2026-01-01T00:00:00Z"})
        report = activity.inspect(self.target)
        self.assertEqual(report["most_recent_recorded_at"], "2026-01-01T00:00:00Z")

    def test_malformed_record_is_counted_but_ignored_for_timestamp(self) -> None:
        directory = pathlib.Path(recorder.storage_directory(str(self.target)))
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "broken.json").write_text("not valid json{{{", encoding="utf-8")
        write_record(self.target, "good", {"finished_at": "2026-01-01T00:00:00Z"})
        report = activity.inspect(self.target)
        self.assertEqual(report["record_count"], 2)
        self.assertEqual(report["most_recent_recorded_at"], "2026-01-01T00:00:00Z")

    def test_record_without_timing_is_counted_but_contributes_no_timestamp(self) -> None:
        write_record(self.target, "task-a", None)
        report = activity.inspect(self.target)
        self.assertEqual(report["record_count"], 1)
        self.assertIsNone(report["most_recent_recorded_at"])

    def test_non_json_files_in_storage_directory_are_ignored(self) -> None:
        directory = pathlib.Path(recorder.storage_directory(str(self.target)))
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "README.txt").write_text("not a record", encoding="utf-8")
        report = activity.inspect(self.target)
        self.assertEqual(report["record_count"], 0)

    def test_render_report_is_valid_utf8_json(self) -> None:
        report = activity.inspect(self.target)
        rendered = activity.render_report(report)
        json.loads(rendered)
        rendered.encode("utf-8")

    def test_main_exits_zero_regardless_of_record_count(self) -> None:
        # This tool never fails on what it observes -- only on invalid
        # input or an unusable environment. Zero records is a fact, not a
        # failure.
        self.assertEqual(activity.main(["--target-root", str(self.target)]), 0)


if __name__ == "__main__":
    unittest.main()
