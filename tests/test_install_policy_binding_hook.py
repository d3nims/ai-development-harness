# harness-ci-platforms: windows
"""Focused synthetic tests for the session-start readiness hook installer."""
from __future__ import annotations

import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import install_policy_binding_hook as hook  # noqa: E402


def expected_commands(arguments: str) -> set:
    """The hook commands acceptable on this platform: exactly `python3` on
    POSIX; on Windows whichever of `python` / `py -3` the probe found."""
    pythons = hook.WINDOWS_PYTHON_COMMANDS if os.name == "nt" else (hook.POSIX_PYTHON_COMMAND,)
    return {f"{python} {arguments}" for python in pythons}


class HookInstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.target = self.root / "target"
        self.target.mkdir()
        (self.target / hook.READINESS_LEAF).write_text("# readiness checker\n", encoding="utf-8")
        self.config_dir = self.target / ".claude"
        self.config_dir.mkdir()
        self.config = self.config_dir / "settings.json"

    def write_config(self, document: object) -> None:
        self.config.write_text(json.dumps(document, indent=2), encoding="utf-8")

    def read_config(self) -> dict:
        return json.loads(self.config.read_text(encoding="utf-8"))

    # -- input contract ---------------------------------------------------

    def test_missing_target_root_argument_is_invalid_input(self) -> None:
        self.assertEqual(hook.main([]), 1)

    def test_nonexistent_target_root_is_invalid_input(self) -> None:
        self.assertEqual(hook.main(["--target-root", str(self.root / "missing")]), 1)

    def test_target_without_the_installed_checker_is_refused(self) -> None:
        (self.target / hook.READINESS_LEAF).unlink()
        self.write_config({})
        with self.assertRaisesRegex(hook.HookInstallError, "not installed"):
            hook.install(self.target, apply_mode=True)

    def test_absent_agent_config_directory_is_never_created(self) -> None:
        self.config_dir.rmdir()
        with self.assertRaisesRegex(hook.HookInstallError, "never creates"):
            hook.install(self.target, apply_mode=True)
        self.assertFalse(self.config_dir.exists())

    # -- preview ----------------------------------------------------------

    def test_dry_run_is_the_default_and_writes_nothing(self) -> None:
        self.write_config({"model": "sonnet"})
        before = self.config.read_bytes()
        report = hook.install(self.target)
        self.assertEqual(report["result"], "hook-planned")
        self.assertFalse(report["writes_performed"])
        self.assertTrue(report["dry_run"])
        self.assertEqual(self.config.read_bytes(), before)

    # -- additive behaviour ----------------------------------------------

    def test_apply_adds_the_hook_in_the_documented_nesting(self) -> None:
        self.write_config({"model": "sonnet"})
        report = hook.install(self.target, apply_mode=True)
        self.assertEqual(report["result"], "hook-installed")
        document = self.read_config()
        groups = document["hooks"][hook.HOOK_EVENT]
        self.assertEqual(len(groups), 1)
        handlers = groups[0]["hooks"]
        self.assertEqual(handlers[0]["type"], "command")
        self.assertIn(handlers[0]["command"], expected_commands(hook.HOOK_ARGUMENTS))
        self.assertEqual(report["hook_command"], handlers[0]["command"])
        if os.name != "nt":
            self.assertEqual(handlers[0]["command"], hook.HOOK_COMMAND)

    def test_unrelated_top_level_keys_survive_untouched(self) -> None:
        self.write_config({
            "model": "sonnet",
            "permissions": {"allow": ["Bash(ls:*)"]},
            "env": {"FOO": "bar"},
        })
        hook.install(self.target, apply_mode=True)
        document = self.read_config()
        self.assertEqual(document["model"], "sonnet")
        self.assertEqual(document["permissions"], {"allow": ["Bash(ls:*)"]})
        self.assertEqual(document["env"], {"FOO": "bar"})

    def test_hooks_for_other_events_survive_untouched(self) -> None:
        stop = [{"hooks": [{"type": "command", "command": "echo bye"}]}]
        self.write_config({"hooks": {"Stop": stop}})
        hook.install(self.target, apply_mode=True)
        document = self.read_config()
        self.assertEqual(document["hooks"]["Stop"], stop)
        self.assertIn(hook.HOOK_EVENT, document["hooks"])

    def test_existing_session_start_groups_are_appended_to_not_replaced(self) -> None:
        existing = [{"matcher": "*", "hooks": [{"type": "command", "command": "echo hello"}]}]
        self.write_config({"hooks": {hook.HOOK_EVENT: existing}})
        report = hook.install(self.target, apply_mode=True)
        self.assertEqual(report["existing_groups_preserved"], 1)
        groups = self.read_config()["hooks"][hook.HOOK_EVENT]
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0], existing[0])

    def test_configuration_absent_but_directory_adopted_is_created(self) -> None:
        report = hook.install(self.target, apply_mode=True)
        self.assertFalse(report["configuration_existed"])
        self.assertTrue(self.config.is_file())
        self.assertEqual(list(self.read_config()), ["hooks"])

    # -- refusals ---------------------------------------------------------

    def test_installing_twice_is_refused_rather_than_duplicated(self) -> None:
        self.write_config({})
        hook.install(self.target, apply_mode=True)
        after_first = self.config.read_bytes()
        with self.assertRaisesRegex(hook.HookInstallError, "already configured"):
            hook.install(self.target, apply_mode=True)
        self.assertEqual(self.config.read_bytes(), after_first)

    def test_unparseable_configuration_is_never_rewritten(self) -> None:
        self.config.write_text("{ not json", encoding="utf-8")
        before = self.config.read_bytes()
        with self.assertRaisesRegex(hook.HookInstallError, "not readable JSON"):
            hook.install(self.target, apply_mode=True)
        self.assertEqual(self.config.read_bytes(), before)

    def test_configuration_that_is_not_an_object_is_refused(self) -> None:
        self.write_config([1, 2, 3])
        with self.assertRaises(hook.HookInstallError):
            hook.install(self.target, apply_mode=True)

    def test_non_object_hooks_value_is_refused(self) -> None:
        self.write_config({"hooks": "surprise"})
        with self.assertRaises(hook.HookInstallError):
            hook.install(self.target, apply_mode=True)

    def test_non_array_event_value_is_refused(self) -> None:
        self.write_config({"hooks": {hook.HOOK_EVENT: "surprise"}})
        with self.assertRaises(hook.HookInstallError):
            hook.install(self.target, apply_mode=True)

    def _symlink_or_skip(self, link: pathlib.Path, target: pathlib.Path) -> None:
        try:
            link.symlink_to(target)
        except OSError as exc:  # Windows without Developer Mode or elevation
            self.skipTest(f"symlinks unavailable here: {exc}")

    def test_symlinked_config_directory_is_not_written_through(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        self.config_dir.rmdir()
        self._symlink_or_skip(self.config_dir, outside)
        with self.assertRaisesRegex(hook.HookInstallError, "symlink"):
            hook.install(self.target, apply_mode=True)
        self.assertEqual(list(outside.iterdir()), [])

    def test_symlinked_configuration_file_is_not_written_through(self) -> None:
        outside = self.root / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        self._symlink_or_skip(self.config, outside)
        with self.assertRaisesRegex(hook.HookInstallError, "symlink"):
            hook.install(self.target, apply_mode=True)
        self.assertEqual(outside.read_text(encoding="utf-8"), "{}")

    # -- reporting --------------------------------------------------------

    def test_report_is_deterministic_and_valid_utf8_json(self) -> None:
        self.write_config({"model": "sonnet"})
        first = hook.render_report(hook.install(self.target))
        second = hook.render_report(hook.install(self.target))
        self.assertEqual(first, second)
        json.loads(first)
        first.encode("utf-8")

    def test_hook_command_uses_no_machine_specific_absolute_path(self) -> None:
        """The command must survive the target being moved or cloned, so it
        references the project directory variable rather than a path that was
        true only on the machine that installed it."""
        self.assertIn("${CLAUDE_PROJECT_DIR}", hook.HOOK_COMMAND)
        self.assertNotIn("/home/", hook.HOOK_COMMAND)
        self.assertIn(hook.READINESS_LEAF, hook.HOOK_COMMAND)

    def test_hook_installed_under_another_platform_interpreter_is_a_duplicate(self) -> None:
        """A repository shared between a Windows and a POSIX machine must not
        collect one hook per interpreter spelling."""
        for python in hook.KNOWN_PYTHON_COMMANDS:
            self.write_config({"hooks": {hook.HOOK_EVENT: [
                {"hooks": [{"type": "command", "command": f"{python} {hook.HOOK_ARGUMENTS}"}]}
            ]}})
            with self.assertRaisesRegex(hook.HookInstallError, "already configured"):
                hook.install(self.target, apply_mode=True)

    def test_configuration_bytes_use_lf_line_endings(self) -> None:
        """Later compare-and-swap steps compare the file's bytes with the
        rendered text, so Windows newline translation must not apply."""
        self.write_config({"model": "sonnet"})
        hook.install(self.target, apply_mode=True)
        self.assertNotIn(b"\r\n", self.config.read_bytes())

    @unittest.skipUnless(os.name == "nt", "junctions are a Windows reparse point")
    def test_junctioned_configuration_directory_is_refused(self) -> None:
        """A junction needs no privilege and `Path.is_symlink()` misses it."""
        outside = self.root / "outside"
        outside.mkdir()
        self.config_dir.rmdir()
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.config_dir), str(outside)], check=True, capture_output=True)
        with self.assertRaisesRegex(hook.HookInstallError, "symlink"):
            hook.install(self.target, apply_mode=True)
        self.assertEqual(list(outside.iterdir()), [])

    def test_cli_preview_exits_zero_without_writing(self) -> None:
        self.write_config({"model": "sonnet"})
        before = self.config.read_bytes()
        self.assertEqual(hook.main(["--target-root", str(self.target)]), 0)
        self.assertEqual(self.config.read_bytes(), before)


class HookPythonCommandTests(unittest.TestCase):
    def test_posix_always_uses_python3_without_probing(self) -> None:
        with mock.patch.object(hook, "_is_windows", return_value=False), \
                mock.patch.object(hook, "_runs_python3") as probe:
            self.assertEqual(hook.hook_python_command(), "python3")
        probe.assert_not_called()

    def test_windows_takes_the_first_command_that_runs_python3(self) -> None:
        with mock.patch.object(hook, "_is_windows", return_value=True), \
                mock.patch.object(hook, "_runs_python3", side_effect=lambda command: command == "py -3"):
            self.assertEqual(hook.hook_python_command(), "py -3")
        with mock.patch.object(hook, "_is_windows", return_value=True), \
                mock.patch.object(hook, "_runs_python3", return_value=True):
            self.assertEqual(hook.hook_python_command(), "python")

    def test_windows_without_a_working_python_is_refused(self) -> None:
        with mock.patch.object(hook, "_is_windows", return_value=True), \
                mock.patch.object(hook, "_runs_python3", return_value=False):
            with self.assertRaisesRegex(hook.HookInstallError, "Microsoft Store"):
                hook.hook_python_command()


@unittest.skipIf(os.name == "nt", "stub interpreters here are POSIX shell scripts")
class RunsPython3Tests(unittest.TestCase):
    """`_runs_python3` against stand-in executables: a Microsoft Store style
    stub that exits 9009, a Python 2, and a real Python 3."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin = pathlib.Path(self.tmp.name)

    def stub(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def probe(self, command: str, path: str) -> bool:
        with mock.patch.dict(os.environ, {"PATH": path}):
            return hook._runs_python3(command)

    def test_store_stub_is_rejected(self) -> None:
        self.stub("python", "echo 'Python was not found' >&2; exit 9009")
        self.assertFalse(self.probe("python", str(self.bin)))

    def test_python2_is_rejected(self) -> None:
        self.stub("python", "printf 2")
        self.assertFalse(self.probe("python", str(self.bin)))

    def test_python3_is_accepted(self) -> None:
        self.stub("python", f'exec "{sys.executable}" "$@"')
        self.assertTrue(self.probe("python", str(self.bin)))

    def test_relative_path_entries_are_not_searched(self) -> None:
        self.stub("python", f'exec "{sys.executable}" "$@"')
        relative = os.path.relpath(self.bin)
        self.assertFalse(self.probe("python", relative))


if __name__ == "__main__":
    unittest.main()
