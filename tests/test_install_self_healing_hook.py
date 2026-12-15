# harness-ci-platforms: windows
"""Focused synthetic tests for the self-healing loop hook add-on installer."""
from __future__ import annotations

import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import install_self_healing_hook as hook  # noqa: E402
import install_version_notification_hook as version_hook  # noqa: E402

REPOSITORY = "example-owner/example-harness"
# Both quote characters: a single quote exercises shlex round-tripping on
# POSIX, and embedded double quotes are what PowerShell 5.1 would drop on
# Windows if the hook went through a shell there.
COMMAND = "python3 -m pytest -q 'tests/it''s here' -k \"not slow\""


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


def _init_repo(repo: pathlib.Path) -> None:
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")


class HookInstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)

        # The real gate is committed into the fixture harness so the
        # end-to-end test below runs exactly what an install would copy.
        self.harness_root = self.root / "harness"
        (self.harness_root / "scripts").mkdir(parents=True)
        self.gate_bytes = (ROOT / hook.GATE_SOURCE).read_bytes()
        (self.harness_root / hook.GATE_SOURCE).write_bytes(self.gate_bytes)
        _init_repo(self.harness_root)
        _git(self.harness_root, "remote", "add", "origin", f"https://github.com/{REPOSITORY}.git")
        _git(self.harness_root, "add", "-A")
        _git(self.harness_root, "commit", "-q", "-m", "fixture commit")
        self.harness_root_commit = _git(self.harness_root, "rev-parse", "HEAD").strip()

        self.target = self.root / "target"
        self.target.mkdir()
        _init_repo(self.target)
        record = {
            "record": "installation",
            "lifecycle_baseline": {
                "harness_source": {"repository": REPOSITORY, "version": "0.1.0-dev.9", "commit": "a" * 40}
            },
        }
        (self.target / version_hook.INSTALLATION_RECORD_LEAF).write_text(json.dumps(record), encoding="utf-8")
        self.config_dir = self.target / ".claude"
        self.config_dir.mkdir()
        self.config = self.config_dir / "settings.json"

    def install(self, apply_mode: bool = True, command: str = COMMAND, **kwargs) -> dict:
        return hook.install(self.harness_root, self.target, command, apply_mode=apply_mode, **kwargs)

    def write_config(self, document: object) -> None:
        self.config.write_text(json.dumps(document, indent=2), encoding="utf-8")

    def read_config(self) -> dict:
        return json.loads(self.config.read_text(encoding="utf-8"))

    def gate_target(self) -> pathlib.Path:
        return self.target / hook.GATE_LEAF

    # -- input contract ---------------------------------------------------

    def test_required_arguments(self) -> None:
        base = ["--harness-root", str(self.harness_root), "--target-root", str(self.target),
                "--validation-command", COMMAND]
        for index in (0, 2, 4):
            argv = base[:index] + base[index + 2:]
            self.assertEqual(hook.main(argv), 1)

    def test_invalid_validation_settings_are_refused(self) -> None:
        for kwargs in ({"command": ""}, {"command": "a\nb"}, {"validation_timeout": 0}, {"max_failures": 0}):
            with self.assertRaises(hook.SelfHealingHookInstallError):
                self.install(**kwargs)
        self.assertFalse(self.gate_target().exists())

    def test_target_that_is_not_a_git_work_tree_is_refused(self) -> None:
        plain = self.root / "plain"
        (plain / ".claude").mkdir(parents=True)
        with self.assertRaisesRegex(hook.SelfHealingHookInstallError, "not a Git work tree"):
            hook.install(self.harness_root, plain, COMMAND, apply_mode=True)

    def test_target_without_a_core_installation_is_refused(self) -> None:
        (self.target / version_hook.INSTALLATION_RECORD_LEAF).unlink()
        with self.assertRaisesRegex(version_hook.VersionHookInstallError, "precondition"):
            self.install()

    def test_harness_root_with_a_different_identity_is_refused(self) -> None:
        _git(self.harness_root, "remote", "set-url", "origin", "https://github.com/someone/else.git")
        with self.assertRaisesRegex(version_hook.VersionHookInstallError, "identity"):
            self.install()
        self.assertFalse(self.gate_target().exists())

    def test_never_creates_the_agent_configuration_directory(self) -> None:
        self.config_dir.rmdir()
        with self.assertRaisesRegex(hook.SelfHealingHookInstallError, "never creates"):
            self.install()
        self.assertFalse(self.config_dir.exists())

    def test_unparseable_configuration_is_left_alone(self) -> None:
        self.config.write_text("{broken", encoding="utf-8")
        with self.assertRaisesRegex(hook.SelfHealingHookInstallError, "not readable JSON"):
            self.install()
        self.assertEqual(self.config.read_text(encoding="utf-8"), "{broken")

    def test_wrongly_shaped_event_value_is_refused(self) -> None:
        self.write_config({"hooks": {"Stop": {"not": "a list"}}})
        with self.assertRaisesRegex(hook.SelfHealingHookInstallError, "not an array"):
            self.install()

    @unittest.skipIf(sys.platform == "win32", "symlink creation needs privileges on Windows")
    def test_symlinked_configuration_directory_is_refused(self) -> None:
        self.config_dir.rmdir()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        os.symlink(elsewhere, self.config_dir)
        with self.assertRaises(Exception):
            self.install()
        self.assertEqual(list(elsewhere.iterdir()), [])

    # -- dry run ------------------------------------------------------------

    def test_dry_run_writes_nothing(self) -> None:
        self.write_config({"model": "x"})
        before = self.config.read_bytes()
        report = self.install(apply_mode=False)
        self.assertEqual(report["result"], "hook-planned")
        self.assertFalse(report["writes_performed"])
        self.assertEqual(report["harness_root_commit"], self.harness_root_commit)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse(self.gate_target().exists())

    # -- apply --------------------------------------------------------------

    def test_apply_copies_the_committed_gate_and_adds_both_hooks(self) -> None:
        report = self.install()
        self.assertEqual(report["result"], "hook-installed")
        self.assertEqual(self.gate_target().read_bytes(), self.gate_bytes)
        config = self.read_config()
        for event in hook.HOOK_EVENTS:
            handler = config["hooks"][event][0]["hooks"][0]
            self.assertEqual(handler["command"], report["hook_command"])
            self.assertEqual(handler.get("args"), report.get("hook_args"))
            self.assertEqual("args" in handler, os.name == "nt")
            self.assertEqual(handler["timeout"], 300 + hook.HOOK_TIMEOUT_HEADROOM_SECONDS)

    def test_validation_command_survives_shell_quoting_exactly(self) -> None:
        command = hook.hook_command(COMMAND, 120, 4)
        argv = shlex.split(command)
        self.assertEqual(argv[argv.index("--validation-command") + 1], COMMAND)
        self.assertEqual(argv[argv.index("--validation-timeout") + 1], "120")
        self.assertEqual(argv[argv.index("--max-consecutive-failures") + 1], "4")

    def test_windows_handler_passes_the_command_verbatim_without_a_shell(self) -> None:
        """No shell quoting at all on Windows: the validation command is one
        exec-form argument, whatever quotes it holds."""
        with mock.patch.object(hook.policy_hook, "_is_windows", return_value=True):
            handler = hook.hook_handler(COMMAND, 120, 4, "py -3")
        self.assertEqual(handler["command"], "py")
        args = handler["args"]
        self.assertEqual(args[0], "-3")
        self.assertEqual(args[1:], hook.hook_arguments(COMMAND, 120, 4))
        self.assertEqual(args[args.index("--validation-command") + 1], COMMAND)

    def test_gate_installed_in_exec_form_is_a_duplicate(self) -> None:
        self.write_config({"hooks": {"Stop": [{"hooks": [
            {"type": "command", "command": "python", "args": hook.hook_arguments("make check", 60, 3)}
        ]}]}})
        with self.assertRaisesRegex(hook.SelfHealingHookInstallError, "already configured"):
            self.install()
        self.assertFalse(self.gate_target().exists())

    def test_apply_creates_the_configuration_file_when_absent(self) -> None:
        self.assertFalse(self.config.exists())
        self.install()
        self.assertEqual(sorted(self.read_config()["hooks"]), sorted(hook.HOOK_EVENTS))

    def test_existing_keys_and_hooks_are_preserved_in_order(self) -> None:
        existing = {
            "model": "opus",
            "hooks": {
                "SessionStart": [{"hooks": [{"type": "command", "command": "echo start"}]}],
                "Stop": [{"hooks": [{"type": "command", "command": "echo stop"}]}],
                "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo pre"}]}],
            },
        }
        self.write_config(existing)
        report = self.install()
        config = self.read_config()
        self.assertEqual(config["model"], "opus")
        self.assertEqual(config["hooks"]["PreToolUse"], existing["hooks"]["PreToolUse"])
        for event in hook.HOOK_EVENTS:
            self.assertEqual(config["hooks"][event][0], existing["hooks"][event][0])
            self.assertEqual(len(config["hooks"][event]), 2)
        self.assertEqual(report["existing_groups_preserved"], {"SessionStart": 1, "Stop": 1})

    def test_null_hooks_value_is_treated_as_empty(self) -> None:
        self.write_config({"hooks": None})
        self.assertEqual(self.install()["result"], "hook-installed")

    def test_second_install_is_refused_even_with_a_different_command(self) -> None:
        self.install()
        self.gate_target().unlink()  # only the hook entries remain
        with self.assertRaisesRegex(hook.SelfHealingHookInstallError, "already configured"):
            self.install(command="make check")

    def test_existing_gate_script_is_refused(self) -> None:
        self.gate_target().write_text("# someone else's file\n", encoding="utf-8")
        with self.assertRaisesRegex(hook.SelfHealingHookInstallError, "already exists"):
            self.install()
        self.assertEqual(self.gate_target().read_text(encoding="utf-8"), "# someone else's file\n")

    def test_failed_verification_rolls_back_both_artifacts(self) -> None:
        self.write_config({"model": "x"})
        before = self.config.read_bytes()
        # Seeing no handlers at all makes the post-write check fail after
        # both artifacts were written.
        with mock.patch.object(hook, "_handlers", return_value=[]):
            with self.assertRaisesRegex(version_hook.VersionHookInstallError, "rolled back"):
                self.install()
        self.assertFalse(self.gate_target().exists())
        self.assertEqual(self.config.read_bytes(), before)

    # -- end to end -----------------------------------------------------------

    def test_installed_hook_gates_a_real_stop(self) -> None:
        """Run the installed handler the way the platform would, against the
        installed copy: the POSIX command string through a shell, or the
        Windows exec-form arguments spawned directly with the placeholder
        substituted. The validation command holds both quote characters."""
        (self.target / "app.py").write_text("ok = True\n", encoding="utf-8")
        _git(self.target, "add", "-A")
        _git(self.target, "commit", "-q", "-m", "initial")
        validation = f'"{sys.executable}" -c "import app, sys; sys.exit(0 if app.ok else 1)  # it\'s app.ok"'
        report = self.install(command=validation)
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.target)}
        if "hook_args" in report:
            args = report["hook_args"]
            gate_args = args[next(i for i, arg in enumerate(args) if arg.endswith(hook.GATE_LEAF)):]
            argv = [sys.executable] + [arg.replace("${CLAUDE_PROJECT_DIR}", str(self.target)) for arg in gate_args]
        else:
            argv = ["/bin/sh", "-c", report["hook_command"].replace("python3", shlex.quote(sys.executable), 1)]

        def fire(event: str) -> str:
            payload = json.dumps({"hook_event_name": event, "session_id": "e2e"})
            completed = subprocess.run(argv, input=payload, capture_output=True, text=True, env=env, check=False)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            return completed.stdout.strip()

        self.assertEqual(fire("SessionStart"), "")
        (self.target / "app.py").write_text("ok = False\n", encoding="utf-8")
        self.assertEqual(json.loads(fire("Stop"))["decision"], "block")
        (self.target / "app.py").write_text("ok = True  # fixed\n", encoding="utf-8")
        self.assertEqual(fire("Stop"), "")


if __name__ == "__main__":
    unittest.main()
