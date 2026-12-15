# harness-ci-platforms: windows
"""Focused synthetic tests for the self-healing loop gate."""
from __future__ import annotations

import io
import os
import json
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import self_healing_gate as gate  # noqa: E402

SESSION = "session-1"


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


class _Validator:
    """Stands in for run_validation and records how often it ran."""

    def __init__(self, *results: gate.ValidationResult) -> None:
        self.results = list(results)
        self.calls = 0

    def __call__(self, target_root, command, timeout) -> gate.ValidationResult:
        self.calls += 1
        return self.results.pop(0)


PASS = gate.ValidationResult("passed", 0, "all good\n")
FAIL = gate.ValidationResult("failed", 1, "FAILED test_x - AssertionError\n")


class GateTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = pathlib.Path(self.tmp.name) / "target"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "test@example.invalid")
        _git(self.repo, "config", "user.name", "Test")
        (self.repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        (self.repo / ".gitignore").write_text("build/\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "initial")

    def start(self, session: str = SESSION) -> None:
        gate.handle_session_start({"hook_event_name": "SessionStart", "session_id": session}, self.repo)

    def stop(self, validator, session: str = SESSION, max_failures: int = 5, command: str = "make test", **payload):
        body = {"hook_event_name": "Stop", "session_id": session, **payload}
        return gate.handle_stop(body, self.repo, command, 30, max_failures, validate=validator)

    def edit(self, text: str) -> None:
        (self.repo / "app.py").write_text(text, encoding="utf-8")

    def state(self) -> dict:
        return json.loads((self.repo / ".git" / gate.STATE_LEAF).read_text(encoding="utf-8"))


class FingerprintTests(GateTestCase):
    def test_unchanged_tree_has_a_stable_fingerprint(self) -> None:
        self.assertEqual(gate.worktree_fingerprint(self.repo), gate.worktree_fingerprint(self.repo))

    def test_tracked_edit_changes_it(self) -> None:
        before = gate.worktree_fingerprint(self.repo)
        self.edit("x = 2\n")
        self.assertNotEqual(before, gate.worktree_fingerprint(self.repo))

    def test_editing_an_already_modified_file_again_changes_it(self) -> None:
        """`git status` alone would not see this: the file stays " M"."""
        self.edit("x = 2\n")
        first = gate.worktree_fingerprint(self.repo)
        self.edit("x = 3\n")
        self.assertNotEqual(first, gate.worktree_fingerprint(self.repo))

    def test_untracked_file_content_changes_it(self) -> None:
        (self.repo / "new.py").write_text("a\n", encoding="utf-8")
        first = gate.worktree_fingerprint(self.repo)
        (self.repo / "new.py").write_text("b\n", encoding="utf-8")
        self.assertNotEqual(first, gate.worktree_fingerprint(self.repo))

    def test_ignored_files_do_not_change_it(self) -> None:
        before = gate.worktree_fingerprint(self.repo)
        (self.repo / "build").mkdir()
        (self.repo / "build" / "out.bin").write_bytes(b"\0\1")
        self.assertEqual(before, gate.worktree_fingerprint(self.repo))

    def test_a_commit_changes_it_even_though_the_tree_is_clean_again(self) -> None:
        before = gate.worktree_fingerprint(self.repo)
        self.edit("x = 2\n")
        _git(self.repo, "commit", "-q", "-am", "change")
        self.assertNotEqual(before, gate.worktree_fingerprint(self.repo))

    def test_unborn_repository_still_fingerprints(self) -> None:
        empty = pathlib.Path(self.tmp.name) / "empty"
        empty.mkdir()
        _git(empty, "init", "-q")
        self.assertIsNotNone(gate.worktree_fingerprint(empty))

    def test_unborn_repository_sees_unstaged_edits_to_staged_files(self) -> None:
        """Before the first commit the staged diff alone misses this, and the
        untracked scan never lists a file that is already in the index."""
        empty = pathlib.Path(self.tmp.name) / "unborn"
        empty.mkdir()
        _git(empty, "init", "-q")
        (empty / "app.py").write_text("x = 1\n", encoding="utf-8")
        _git(empty, "add", "app.py")
        staged = gate.worktree_fingerprint(empty)
        (empty / "app.py").write_text("x = (\n", encoding="utf-8")
        self.assertNotEqual(staged, gate.worktree_fingerprint(empty))

    def _add_submodule(self) -> pathlib.Path:
        source = pathlib.Path(self.tmp.name) / "lib-source"
        source.mkdir()
        _git(source, "init", "-q")
        _git(source, "config", "user.email", "test@example.invalid")
        _git(source, "config", "user.name", "Test")
        (source / "lib.py").write_text("y = 1\n", encoding="utf-8")
        _git(source, "add", "-A")
        _git(source, "commit", "-q", "-m", "lib")
        _git(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "lib")
        _git(self.repo, "commit", "-q", "-m", "add submodule")
        return self.repo / "lib"

    def test_edits_inside_an_already_dirty_submodule_change_it(self) -> None:
        """Git's default submodule diff is just "<commit>-dirty" for both."""
        submodule = self._add_submodule()
        (submodule / "lib.py").write_text("y = 2\n", encoding="utf-8")
        first = gate.worktree_fingerprint(self.repo)
        (submodule / "lib.py").write_text("y = 3\n", encoding="utf-8")
        self.assertNotEqual(first, gate.worktree_fingerprint(self.repo))

    def test_untracked_files_inside_a_submodule_change_it(self) -> None:
        submodule = self._add_submodule()
        before = gate.worktree_fingerprint(self.repo)
        (submodule / "new.py").write_text("z = 1\n", encoding="utf-8")
        self.assertNotEqual(before, gate.worktree_fingerprint(self.repo))

    def test_uninitialized_submodule_still_fingerprints(self) -> None:
        self._add_submodule()
        _git(self.repo, "submodule", "deinit", "-q", "-f", "lib")
        self.assertIsNotNone(gate.worktree_fingerprint(self.repo))

    def test_edits_inside_an_unregistered_nested_repository_change_it(self) -> None:
        """Git lists such a repository as one directory entry, not its files."""
        nested = self.repo / "nested"
        nested.mkdir()
        _git(nested, "init", "-q")
        (nested / "app.py").write_text("ok = 1\n", encoding="utf-8")
        first = gate.worktree_fingerprint(self.repo)
        (nested / "app.py").write_text("ok = (\n", encoding="utf-8")
        self.assertIsNotNone(first)
        self.assertNotEqual(first, gate.worktree_fingerprint(self.repo))

    def test_not_a_repository_yields_none(self) -> None:
        plain = pathlib.Path(self.tmp.name) / "plain"
        plain.mkdir()
        self.assertIsNone(gate.worktree_fingerprint(plain))

    def test_state_file_lives_in_the_git_directory_and_never_counts_as_a_change(self) -> None:
        self.start()
        before = gate.worktree_fingerprint(self.repo)
        self.edit("x = 2\n")
        self.stop(_Validator(PASS))
        self.edit("x = 1\n")
        self.assertTrue((self.repo / ".git" / gate.STATE_LEAF).is_file())
        self.assertEqual(before, gate.worktree_fingerprint(self.repo))


class StopDecisionTests(GateTestCase):
    def test_no_change_in_the_session_does_not_validate(self) -> None:
        self.start()
        validator = _Validator()
        self.assertIsNone(self.stop(validator))
        self.assertEqual(validator.calls, 0)

    def test_pre_existing_work_in_progress_does_not_validate_on_its_own(self) -> None:
        self.edit("x = 'operator wip'\n")
        self.start()
        validator = _Validator()
        self.assertIsNone(self.stop(validator))
        self.assertEqual(validator.calls, 0)

    def test_change_that_passes_lets_the_turn_end(self) -> None:
        self.start()
        self.edit("x = 2\n")
        validator = _Validator(PASS)
        self.assertIsNone(self.stop(validator))
        self.assertEqual(validator.calls, 1)
        # A passing tree is not validated again on the next stop.
        self.assertIsNone(self.stop(validator))
        self.assertEqual(validator.calls, 1)

    def test_failure_blocks_with_the_output_tail_and_a_no_weakening_rule(self) -> None:
        self.start()
        self.edit("x = 2\n")
        output = self.stop(_Validator(FAIL))
        self.assertEqual(output["decision"], "block")
        self.assertIn("FAILED test_x", output["reason"])
        self.assertIn("Do not weaken", output["reason"])

    def test_fixing_after_a_failure_is_validated_again_and_can_pass(self) -> None:
        self.start()
        self.edit("x = 2\n")
        validator = _Validator(FAIL, PASS)
        self.assertEqual(self.stop(validator)["decision"], "block")
        self.edit("x = 3\n")
        self.assertIsNone(self.stop(validator))
        self.assertEqual(validator.calls, 2)

    def test_stopping_again_without_any_change_asks_for_a_blocker_report_once(self) -> None:
        self.start()
        self.edit("x = 2\n")
        validator = _Validator(FAIL)
        self.stop(validator)
        report = self.stop(validator)
        self.assertEqual(report["decision"], "block")
        self.assertIn("no new evidence", report["reason"])
        self.assertIn("Do not describe the work as done", report["reason"])
        # After that report the turn is allowed to end, and stays allowed
        # while nothing changes.
        self.assertIsNone(self.stop(validator))
        self.assertIsNone(self.stop(validator))
        self.assertEqual(validator.calls, 1)

    def test_runaway_backstop_switches_to_a_blocker_report(self) -> None:
        self.start()
        validator = _Validator(FAIL, FAIL, FAIL)
        for attempt in range(1, 3):
            self.edit(f"x = {attempt + 1}\n")
            self.assertIn("attempt", self.stop(validator, max_failures=3)["reason"])
        self.edit("x = 9\n")
        report = self.stop(validator, max_failures=3)
        self.assertIn("3 times in a row", report["reason"])
        self.assertIn("FAILED test_x", report["reason"])
        self.assertIsNone(self.stop(validator, max_failures=3))

    def test_resuming_work_after_a_blocker_report_starts_a_fresh_loop(self) -> None:
        self.start()
        validator = _Validator(FAIL, FAIL)
        self.edit("x = 2\n")
        self.stop(validator, max_failures=1)  # immediately a blocker report
        self.assertIsNone(self.stop(validator, max_failures=1))
        self.edit("x = 3\n")  # the user asked to keep going
        self.assertIn("1 times in a row", self.stop(validator, max_failures=1)["reason"])
        self.assertEqual(self.state()["sessions"][SESSION]["consecutive_failures"], 1)

    def test_reverting_to_the_baseline_lets_the_turn_end(self) -> None:
        self.start()
        self.edit("x = 2\n")
        validator = _Validator(FAIL)
        self.stop(validator)
        self.edit("x = 1\n")
        self.assertIsNone(self.stop(validator))

    def test_timeout_never_blocks_and_says_not_verified(self) -> None:
        self.start()
        self.edit("x = 2\n")
        output = self.stop(_Validator(gate.ValidationResult("timed-out", None, "")))
        self.assertNotIn("decision", output)
        self.assertIn("NOT verified", output["systemMessage"])

    def test_command_that_cannot_run_never_blocks(self) -> None:
        self.start()
        self.edit("x = 2\n")
        output = self.stop(_Validator(gate.ValidationResult("did-not-run", 127, "sh: make: not found")))
        self.assertNotIn("decision", output)
        self.assertIn("exit 127", output["systemMessage"])

    def test_plan_mode_is_never_gated(self) -> None:
        self.start()
        self.edit("x = 2\n")
        validator = _Validator()
        self.assertIsNone(self.stop(validator, permission_mode="plan"))
        self.assertEqual(validator.calls, 0)

    def test_session_without_a_recorded_baseline_adopts_the_current_tree(self) -> None:
        self.edit("x = 2\n")
        validator = _Validator()
        self.assertIsNone(self.stop(validator))
        self.assertIsNone(self.stop(validator))
        self.assertEqual(validator.calls, 0)

    def test_a_resumed_session_keeps_its_original_baseline(self) -> None:
        self.start()
        self.edit("x = 2\n")
        self.start()  # SessionStart fires again on resume/compact
        self.assertEqual(self.stop(_Validator(FAIL))["decision"], "block")

    def test_a_pass_under_one_command_is_not_reused_for_another(self) -> None:
        """The command can change without the tree changing (for example in
        a Git-ignored .claude/settings.json)."""
        self.start()
        self.edit("x = 2\n")
        validator = _Validator(PASS, FAIL)
        self.assertIsNone(self.stop(validator, command="true"))
        output = self.stop(validator, command="python3 -m py_compile app.py")
        self.assertEqual(output["decision"], "block")
        self.assertEqual(validator.calls, 2)

    def test_a_blocker_report_under_one_command_does_not_silence_another(self) -> None:
        self.start()
        self.edit("x = 2\n")
        validator = _Validator(FAIL, FAIL)
        self.stop(validator, max_failures=1, command="old")  # blocker report
        self.assertIsNone(self.stop(validator, max_failures=1, command="old"))
        output = self.stop(validator, max_failures=1, command="new")
        self.assertIn("FAILED test_x", output["reason"])
        self.assertEqual(validator.calls, 2)

    def test_sessions_are_tracked_separately_but_share_the_last_green_tree(self) -> None:
        self.start("a")
        self.start("b")
        self.edit("x = 2\n")
        self.assertIsNone(self.stop(_Validator(PASS), session="a"))
        validator = _Validator()
        self.assertIsNone(self.stop(validator, session="b"))
        self.assertEqual(validator.calls, 0)

    def test_missing_session_id_or_repository_never_blocks(self) -> None:
        validator = _Validator()
        self.assertIsNone(gate.handle_stop({"hook_event_name": "Stop"}, self.repo, "x", 30, 5, validate=validator))
        plain = pathlib.Path(self.tmp.name) / "plain"
        plain.mkdir()
        self.assertIsNone(
            gate.handle_stop({"hook_event_name": "Stop", "session_id": SESSION}, plain, "x", 30, 5, validate=validator)
        )
        self.assertEqual(validator.calls, 0)

    def test_corrupt_state_is_replaced_rather_than_trusted(self) -> None:
        (self.repo / ".git" / gate.STATE_LEAF).write_text("{not json", encoding="utf-8")
        self.start()
        self.assertIsNotNone(self.state()["sessions"][SESSION]["baseline"])

    def test_only_recent_sessions_are_kept(self) -> None:
        for index in range(gate.MAX_TRACKED_SESSIONS + 5):
            self.start(f"s{index}")
        self.assertEqual(len(self.state()["sessions"]), gate.MAX_TRACKED_SESSIONS)


class RunValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)

    def test_pass(self) -> None:
        self.assertEqual(gate.run_validation(self.root, "echo ok", 30).outcome, "passed")

    def test_failure_keeps_exit_code_and_merged_output(self) -> None:
        command = "echo out & echo err 1>&2 & exit 3" if os.name == "nt" else "echo out; echo err >&2; exit 3"
        result = gate.run_validation(self.root, command, 30)
        self.assertEqual((result.outcome, result.exit_code), ("failed", 3))
        self.assertIn("out", result.output)
        self.assertIn("err", result.output)

    @unittest.skipIf(os.name == "nt", "cmd.exe exits 1 for an unrecognized command, like any failure")
    def test_command_not_found_did_not_run(self) -> None:
        result = gate.run_validation(self.root, "definitely-not-a-command-xyz", 30)
        self.assertEqual((result.outcome, result.exit_code), ("did-not-run", 127))

    def test_runs_in_the_target_root(self) -> None:
        (self.root / "marker").write_text("", encoding="utf-8")
        command = "if exist marker (exit 0) else (exit 1)" if os.name == "nt" else "test -f marker"
        self.assertEqual(gate.run_validation(self.root, command, 30).outcome, "passed")

    @unittest.skipIf(sys.platform == "win32", "process-group kill is POSIX-only")
    def test_timeout_kills_the_whole_process_group(self) -> None:
        result = gate.run_validation(self.root, "sleep 30 & sleep 30; wait", 1)
        self.assertEqual(result.outcome, "timed-out")

    def test_timeout_does_not_wait_for_a_grandchild_holding_the_output_pipe(self) -> None:
        """Killing only the shell would leave the grandchild holding the
        output pipe, so collecting output would wait the full 60 seconds.
        Runs on every platform; on Windows it exercises `taskkill /T`."""
        code = "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);time.sleep(60)"
        started = time.monotonic()
        result = gate.run_validation(self.root, f'"{sys.executable}" -c "{code}"', 2)
        self.assertEqual(result.outcome, "timed-out")
        self.assertLess(time.monotonic() - started, 30)


class OutputTailTests(unittest.TestCase):
    def test_keeps_the_last_lines(self) -> None:
        text = "\n".join(f"line {i}" for i in range(200))
        tail = gate.output_tail(text)
        self.assertTrue(tail.endswith("line 199"))
        self.assertNotIn("line 100\n", tail)
        self.assertEqual(len(tail.split("\n")), gate.OUTPUT_TAIL_LINES)

    def test_strips_terminal_escapes_and_control_characters(self) -> None:
        self.assertEqual(gate.output_tail("\x1b[31mFAIL\x1b[0m\x07 done\r\n"), "FAIL done")

    def test_bounds_characters(self) -> None:
        self.assertLessEqual(len(gate.output_tail("x" * 50000)), gate.OUTPUT_TAIL_CHARS)


class CliTests(GateTestCase):
    def run_main(self, argv, stdin: str) -> tuple:
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(stdin)), mock.patch.object(sys, "stdout", out):
            code = gate.main(argv)
        text = out.getvalue().strip()
        return code, (json.loads(text) if text else None)

    def args(self, command: str = "exit 1") -> list:
        return ["--target-root", str(self.repo), "--validation-command", command]

    def test_failure_is_a_json_block_with_exit_zero(self) -> None:
        self.run_main(self.args(), json.dumps({"hook_event_name": "SessionStart", "session_id": SESSION}))
        self.edit("x = 2\n")
        code, output = self.run_main(self.args(), json.dumps({"hook_event_name": "Stop", "session_id": SESSION}))
        self.assertEqual(code, 0)
        self.assertEqual(output["decision"], "block")

    def test_bad_arguments_never_exit_two(self) -> None:
        """Exit 2 from a Stop hook means "block"; a misconfigured hook must
        not trap every turn."""
        code, output = self.run_main(["--target-root", str(self.repo)], "{}")
        self.assertEqual(code, 0)
        self.assertIn("configuration error", output["systemMessage"])

    def test_invalid_command_values_are_configuration_errors(self) -> None:
        for bad in ("", "   ", "a\nb", "x" * (gate.MAX_VALIDATION_COMMAND_LENGTH + 1)):
            code, output = self.run_main(self.args(bad), "{}")
            self.assertEqual(code, 0)
            self.assertIn("configuration error", output["systemMessage"])

    def test_out_of_range_numbers_are_configuration_errors(self) -> None:
        for flag in (["--validation-timeout", "0"], ["--max-consecutive-failures", "0"]):
            code, output = self.run_main(self.args() + flag, "{}")
            self.assertEqual(code, 0)
            self.assertIn("configuration error", output["systemMessage"])

    def test_malformed_hook_input_is_silent(self) -> None:
        self.assertEqual(self.run_main(self.args(), "not json"), (0, None))
        self.assertEqual(self.run_main(self.args(), "[]"), (0, None))

    def test_other_events_are_ignored(self) -> None:
        payload = json.dumps({"hook_event_name": "PreToolUse", "session_id": SESSION})
        self.assertEqual(self.run_main(self.args(), payload), (0, None))

    def test_internal_errors_never_block(self) -> None:
        with mock.patch.object(gate, "handle_stop", side_effect=RuntimeError("boom")):
            code, output = self.run_main(self.args(), json.dumps({"hook_event_name": "Stop", "session_id": SESSION}))
        self.assertEqual(code, 0)
        self.assertNotIn("decision", output)
        self.assertIn("internal error", output["systemMessage"])


if __name__ == "__main__":
    unittest.main()
