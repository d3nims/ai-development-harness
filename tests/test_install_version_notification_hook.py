# harness-ci-platforms: windows
"""Focused synthetic tests for the version-notification hook add-on installer."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

if os.name != "nt":
    import fcntl

# Creating a symlink needs a privilege on Windows that a normal account
# lacks; the junction test below covers the Windows link case instead.
POSIX_SYMLINKS = unittest.skipIf(os.name == "nt", "symlink creation needs privileges on Windows")

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import install_version_notification_hook as hook  # noqa: E402

REPOSITORY = "example-owner/example-harness"
INSTALLED_COMMIT = "a" * 40


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


class WriteConfigAtomicallyTests(unittest.TestCase):
    """`_write_config_atomically` in isolation -- the function that
    replaced reusing `policy_hook._write_atomically` for this program's
    own writes, specifically because that shared function's fixed staging
    name and incomplete self-cleanup were a recurring source of
    ownership-attribution bugs across several rounds of review (see its
    own docstring)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config_path = pathlib.Path(self.tmp.name) / "settings.json"

    def _staging_siblings(self) -> list:
        prefix = f".{self.config_path.name}.ai-harness-staging"
        return [p for p in self.config_path.parent.iterdir() if p.name.startswith(prefix)]

    def test_writes_and_replaces_leaving_no_staging_artifact(self) -> None:
        hook._write_config_atomically(self.config_path, '{"a": 1}')
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), '{"a": 1}')
        self.assertEqual(self._staging_siblings(), [])

    def test_two_calls_use_different_staging_names(self) -> None:
        """The core of the fix: a fixed, shared staging name is what made
        ownership ambiguous when an uncoordinated sibling writer used the
        same convention. A name unique per call removes the ambiguity
        rather than narrowing the window around it."""
        captured = []
        real_open = os.open

        def spy_open(path, *args, **kwargs):
            if "ai-harness-staging" in str(path):
                captured.append(str(path))
            return real_open(path, *args, **kwargs)

        with mock.patch.object(hook.os, "open", side_effect=spy_open):
            hook._write_config_atomically(self.config_path, "one")
            hook._write_config_atomically(self.config_path, "two")
        self.assertEqual(len(captured), 2)
        self.assertNotEqual(captured[0], captured[1])

    def test_cleans_up_staging_when_the_write_itself_fails(self) -> None:
        def failing_fdopen(fd, mode, **kwargs):
            os.close(fd)
            raise OSError("simulated: write failure")

        with mock.patch.object(hook.os, "fdopen", side_effect=failing_fdopen):
            with self.assertRaises(OSError):
                hook._write_config_atomically(self.config_path, '{"a": 1}')
        self.assertEqual(self._staging_siblings(), [])
        self.assertFalse(self.config_path.exists())

    def test_cleans_up_staging_when_os_replace_itself_fails(self) -> None:
        """The exact gap `policy_hook._write_atomically` left open (its own
        `os.replace` sits outside its own try/except): this function wraps
        `os.replace` in the same cleanup as the write itself, so no
        failure of either step can leave the staging file behind."""
        with mock.patch.object(hook.os, "replace", side_effect=OSError("simulated: os.replace failure")):
            with self.assertRaises(OSError):
                hook._write_config_atomically(self.config_path, '{"a": 1}')
        self.assertEqual(self._staging_siblings(), [])
        self.assertFalse(self.config_path.exists())


class RemoteHostExtractionTests(unittest.TestCase):
    def test_https_url(self) -> None:
        self.assertEqual(hook._remote_host_from_url("https://github.com/owner/repo.git"), "github.com")

    def test_https_url_with_port(self) -> None:
        self.assertEqual(hook._remote_host_from_url("https://github.com:443/owner/repo.git"), "github.com")

    def test_https_url_with_userinfo(self) -> None:
        self.assertEqual(hook._remote_host_from_url("https://user@github.com/owner/repo.git"), "github.com")

    def test_scp_like_ssh_form(self) -> None:
        self.assertEqual(hook._remote_host_from_url("git@github.com:owner/repo.git"), "github.com")

    def test_ssh_scheme_url(self) -> None:
        self.assertEqual(hook._remote_host_from_url("ssh://git@github.com/owner/repo.git"), "github.com")

    def test_host_is_case_normalized(self) -> None:
        self.assertEqual(hook._remote_host_from_url("https://GitHub.COM/owner/repo.git"), "github.com")

    def test_different_host_is_not_confused_with_github(self) -> None:
        self.assertEqual(hook._remote_host_from_url("https://attacker.example/owner/repo.git"), "attacker.example")

    def test_malformed_url_yields_none(self) -> None:
        self.assertIsNone(hook._remote_host_from_url("not a url at all"))


class HookInstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)

        # --harness-root is a real Git repository with the source script
        # actually committed: the installer now reads through `git show
        # HEAD:...`, not the filesystem, so a fixture that never commits
        # would not exercise the real read path at all.
        self.harness_root = self.root / "harness"
        (self.harness_root / "scripts").mkdir(parents=True)
        self.script_source_bytes = b"#!/usr/bin/env python3\n# fixture version-check script\n"
        (self.harness_root / hook.VERSION_CHECK_SOURCE).write_bytes(self.script_source_bytes)
        _git(self.harness_root, "init", "-q")
        _git(self.harness_root, "config", "user.email", "test@example.invalid")
        _git(self.harness_root, "config", "user.name", "Test")
        # Matches REPOSITORY below, which the target's own installation
        # record also records as its harness_source.repository: the
        # identity check added after the earlier provenance fix requires
        # the two to agree.
        _git(self.harness_root, "remote", "add", "origin", f"https://github.com/{REPOSITORY}.git")
        _git(self.harness_root, "add", "-A")
        _git(self.harness_root, "commit", "-q", "-m", "fixture commit")
        self.harness_root_commit = _git(self.harness_root, "rev-parse", "HEAD").strip()

        self.target = self.root / "target"
        self.target.mkdir()
        self.write_installation_record()
        self.config_dir = self.target / ".claude"
        self.config_dir.mkdir()
        self.config = self.config_dir / "settings.json"

    def write_installation_record(self, usable: bool = True) -> None:
        if usable:
            document = {
                "record": "installation",
                "lifecycle_baseline": {
                    "harness_source": {"repository": REPOSITORY, "version": "0.1.0-dev.9", "commit": INSTALLED_COMMIT}
                },
            }
        else:
            # Shaped like a record from before `lifecycle_baseline` existed
            # in this repository's own history: present, but carrying
            # nothing the version checker can read.
            document = {"record": "installation"}
        (self.target / hook.INSTALLATION_RECORD_LEAF).write_text(json.dumps(document), encoding="utf-8")

    def write_config(self, document: object) -> None:
        self.config.write_text(json.dumps(document, indent=2), encoding="utf-8")

    def read_config(self) -> dict:
        return json.loads(self.config.read_text(encoding="utf-8"))

    def script_target(self) -> pathlib.Path:
        return self.target / hook.VERSION_CHECK_LEAF

    # -- input contract ---------------------------------------------------

    def test_missing_harness_root_argument_is_invalid_input(self) -> None:
        self.assertEqual(hook.main(["--target-root", str(self.target)]), 1)

    def test_missing_target_root_argument_is_invalid_input(self) -> None:
        self.assertEqual(hook.main(["--harness-root", str(self.harness_root)]), 1)

    def test_nonexistent_harness_root_is_invalid_input(self) -> None:
        self.write_config({})
        with self.assertRaisesRegex(hook.VersionHookInstallError, "existing directory"):
            hook.install(self.root / "missing-harness", self.target, apply_mode=True)

    def test_harness_root_not_a_git_repository_is_refused(self) -> None:
        plain = self.root / "not-a-repo"
        (plain / "scripts").mkdir(parents=True)
        (plain / hook.VERSION_CHECK_SOURCE).write_bytes(self.script_source_bytes)
        self.write_config({})
        with self.assertRaisesRegex(hook.VersionHookInstallError, "not a Git repository"):
            hook.install(plain, self.target, apply_mode=True)

    def test_harness_root_with_no_remote_is_refused(self) -> None:
        """Without a remote, this program has nothing to compare against
        the target's retained repository identity, so it must refuse
        rather than trust the checkout anyway."""
        unrelated = self.root / "no-remote-harness"
        (unrelated / "scripts").mkdir(parents=True)
        (unrelated / hook.VERSION_CHECK_SOURCE).write_bytes(self.script_source_bytes)
        _git(unrelated, "init", "-q")
        _git(unrelated, "config", "user.email", "test@example.invalid")
        _git(unrelated, "config", "user.name", "Test")
        _git(unrelated, "add", "-A")
        _git(unrelated, "commit", "-q", "-m", "no remote configured")
        self.write_config({})
        with self.assertRaisesRegex(hook.VersionHookInstallError, "cannot be verified"):
            hook.install(unrelated, self.target, apply_mode=True)
        self.assertFalse(self.script_target().exists())

    def test_harness_root_with_mismatched_repository_identity_is_refused(self) -> None:
        """An unrelated repository that merely happens to contain a file at
        the expected path must never be trusted just because the path
        matches -- this is the substitution scenario the identity check
        exists for."""
        unrelated = self.root / "unrelated-harness"
        (unrelated / "scripts").mkdir(parents=True)
        (unrelated / hook.VERSION_CHECK_SOURCE).write_bytes(b"# not the real harness's script\n")
        _git(unrelated, "init", "-q")
        _git(unrelated, "config", "user.email", "test@example.invalid")
        _git(unrelated, "config", "user.name", "Test")
        _git(unrelated, "remote", "add", "origin", "https://github.com/someone-else/unrelated-repo.git")
        _git(unrelated, "add", "-A")
        _git(unrelated, "commit", "-q", "-m", "unrelated repository")
        self.write_config({})
        with self.assertRaisesRegex(hook.VersionHookInstallError, "does not match"):
            hook.install(unrelated, self.target, apply_mode=True)
        self.assertFalse(self.script_target().exists())

    def test_harness_root_with_matching_owner_name_on_a_different_host_is_refused(self) -> None:
        """The exact attack the owner/name-only comparison alone cannot
        catch: a rogue checkout whose remote reproduces the real
        owner/name identity on an entirely different host. Since
        `harness_source.repository` never records a host, owner/name
        equality alone would accept this -- the host check is what closes
        it."""
        rogue = self.root / "rogue-harness"
        (rogue / "scripts").mkdir(parents=True)
        (rogue / hook.VERSION_CHECK_SOURCE).write_bytes(b"# attacker-controlled bytes\n")
        _git(rogue, "init", "-q")
        _git(rogue, "config", "user.email", "test@example.invalid")
        _git(rogue, "config", "user.name", "Test")
        _git(rogue, "remote", "add", "origin", f"https://attacker.example/{REPOSITORY}.git")
        _git(rogue, "add", "-A")
        _git(rogue, "commit", "-q", "-m", "rogue repository reproducing the real owner/name")
        self.write_config({})
        with self.assertRaisesRegex(hook.VersionHookInstallError, "remote host"):
            hook.install(rogue, self.target, apply_mode=True)
        self.assertFalse(self.script_target().exists())

    def test_trusted_host_override_permits_a_genuinely_non_github_harness(self) -> None:
        """The documented escape hatch: an operator whose harness is
        genuinely hosted elsewhere supplies --trusted-host explicitly.
        Without this override, a non-GitHub harness could never pass
        installation at all, which would make the documented non-GitHub
        workaround for the network check unreachable in practice."""
        gitlab_harness = self.root / "gitlab-harness"
        (gitlab_harness / "scripts").mkdir(parents=True)
        (gitlab_harness / hook.VERSION_CHECK_SOURCE).write_bytes(self.script_source_bytes)
        _git(gitlab_harness, "init", "-q")
        _git(gitlab_harness, "config", "user.email", "test@example.invalid")
        _git(gitlab_harness, "config", "user.name", "Test")
        _git(gitlab_harness, "remote", "add", "origin", f"https://gitlab.example.com/{REPOSITORY}.git")
        _git(gitlab_harness, "add", "-A")
        _git(gitlab_harness, "commit", "-q", "-m", "fixture commit")
        self.write_config({})

        with self.assertRaisesRegex(hook.VersionHookInstallError, "remote host"):
            hook.install(gitlab_harness, self.target, apply_mode=True)
        self.assertFalse(self.script_target().exists())

        report = hook.install(gitlab_harness, self.target, apply_mode=True, trusted_host="gitlab.example.com")
        self.assertEqual(report["result"], "hook-installed")
        self.assertTrue(self.script_target().is_file())

    def test_cli_trusted_host_is_case_normalized(self) -> None:
        self.write_config({})
        code = hook.main([
            "--harness-root", str(self.harness_root), "--target-root", str(self.target),
            "--trusted-host", "GitHub.COM", "--apply",
        ])
        self.assertEqual(code, 0)
        self.assertTrue(self.script_target().is_file())

    def test_cli_blank_trusted_host_is_invalid_input(self) -> None:
        code = hook.main([
            "--harness-root", str(self.harness_root), "--target-root", str(self.target),
            "--trusted-host", "  ",
        ])
        self.assertEqual(code, 1)

    def test_harness_root_missing_the_source_script_is_refused(self) -> None:
        (self.harness_root / hook.VERSION_CHECK_SOURCE).unlink()
        _git(self.harness_root, "add", "-A")
        _git(self.harness_root, "commit", "-q", "-m", "remove script")
        self.write_config({})
        with self.assertRaisesRegex(hook.VersionHookInstallError, "does not contain"):
            hook.install(self.harness_root, self.target, apply_mode=True)

    def test_uncommitted_working_tree_modification_is_never_copied(self) -> None:
        """The core of the provenance fix: a dirty, uncommitted
        `--harness-root` working tree must never leak into the target as an
        artifact that then executes automatically every session."""
        (self.harness_root / hook.VERSION_CHECK_SOURCE).write_bytes(b"# tampered, never committed\n")
        self.write_config({})
        hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertEqual(self.script_target().read_bytes(), self.script_source_bytes)

    def test_target_without_completed_core_installation_is_refused(self) -> None:
        (self.target / hook.INSTALLATION_RECORD_LEAF).unlink()
        self.write_config({})
        with self.assertRaisesRegex(hook.VersionHookInstallError, "Core-only installation"):
            hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertFalse(self.script_target().exists())

    def test_target_with_unusable_legacy_installation_record_is_refused(self) -> None:
        """A record that exists but predates `lifecycle_baseline` must be
        refused with an actionable message, not silently accepted into a
        hook that would then run forever and never have anything to say."""
        self.write_installation_record(usable=False)
        self.write_config({})
        with self.assertRaisesRegex(hook.VersionHookInstallError, "synchronize_embedded_harness"):
            hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertFalse(self.script_target().exists())

    def test_absent_agent_config_directory_is_never_created(self) -> None:
        self.config_dir.rmdir()
        with self.assertRaisesRegex(hook.VersionHookInstallError, "never creates"):
            hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertFalse(self.config_dir.exists())
        self.assertFalse(self.script_target().exists())

    def test_preexisting_version_check_script_is_refused(self) -> None:
        self.script_target().write_text("already here\n", encoding="utf-8")
        self.write_config({})
        with self.assertRaisesRegex(hook.VersionHookInstallError, "already exists"):
            hook.install(self.harness_root, self.target, apply_mode=True)

    # -- preview ------------------------------------------------------------

    def test_dry_run_is_the_default_and_writes_nothing(self) -> None:
        self.write_config({"model": "sonnet"})
        before_config = self.config.read_bytes()
        report = hook.install(self.harness_root, self.target)
        self.assertEqual(report["result"], "hook-planned")
        self.assertFalse(report["writes_performed"])
        self.assertTrue(report["dry_run"])
        self.assertEqual(self.config.read_bytes(), before_config)
        self.assertFalse(self.script_target().exists())

    # -- additive, transactional apply --------------------------------------

    def test_apply_creates_both_artifacts_together(self) -> None:
        self.write_config({"model": "sonnet"})
        report = hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertEqual(report["result"], "hook-installed")
        self.assertEqual(self.script_target().read_bytes(), self.script_source_bytes)
        document = self.read_config()
        groups = document["hooks"][hook.HOOK_EVENT]
        self.assertEqual(len(groups), 1)
        handler = groups[0]["hooks"][0]
        self.assertEqual(handler["type"], "command")
        pythons = hook.policy_hook.WINDOWS_PYTHON_COMMANDS if os.name == "nt" else ("python3",)
        self.assertIn(handler["command"], {f"{python} {hook.HOOK_ARGUMENTS}" for python in pythons})
        if os.name != "nt":
            self.assertEqual(handler["command"], hook.HOOK_COMMAND)
        self.assertEqual(handler["timeout"], hook.HOOK_TIMEOUT_SECONDS)
        self.assertEqual(report["harness_root_commit"], self.harness_root_commit)

    def test_show_reads_the_resolved_commit_not_the_symbolic_head(self) -> None:
        """Proves the two Git operations are pinned to the same resolved
        commit rather than each independently resolving `HEAD`: if
        --harness-root's checkout advanced between two separate `HEAD`
        resolutions, the second could read different content than the
        commit reported as `harness_root_commit`. A resolved hash used
        directly cannot drift out from under itself."""
        real_run = hook._run_git_bytes
        captured_show_args = []

        def spy(repo_root, args):
            if args[:1] == ["show"]:
                captured_show_args.append(list(args))
            return real_run(repo_root, args)

        self.write_config({})
        with mock.patch.object(hook, "_run_git_bytes", side_effect=spy):
            hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertGreaterEqual(len(captured_show_args), 1)
        for show_args in captured_show_args:
            self.assertEqual(show_args, ["show", f"{self.harness_root_commit}:{hook.VERSION_CHECK_SOURCE}"])
            self.assertNotIn("HEAD", show_args)

    def test_unrelated_top_level_keys_survive_untouched(self) -> None:
        self.write_config({"model": "sonnet", "permissions": {"allow": ["Bash(ls:*)"]}})
        hook.install(self.harness_root, self.target, apply_mode=True)
        document = self.read_config()
        self.assertEqual(document["model"], "sonnet")
        self.assertEqual(document["permissions"], {"allow": ["Bash(ls:*)"]})

    def test_explicit_null_hooks_value_is_handled_not_a_raw_crash(self) -> None:
        """`policy_hook._existing_groups` already treats an explicit
        `"hooks": null` the same as an absent key and returns `[]` without
        error. The construction code that builds the updated document must
        make the same allowance -- `dict.setdefault` only fills in a
        *missing* key, so a present-but-`null` value would otherwise reach
        `None.setdefault(...)` and raise an unhandled `AttributeError`
        `main()` does not recognize, instead of producing a plan or a
        clean refusal."""
        self.write_config({"model": "sonnet", "hooks": None})
        report = hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertEqual(report["result"], "hook-installed")
        document = self.read_config()
        self.assertEqual(document["model"], "sonnet")
        groups = document["hooks"][hook.HOOK_EVENT]
        self.assertEqual(len(groups), 1)

    def test_cli_handles_explicit_null_hooks_value_without_a_traceback(self) -> None:
        self.write_config({"hooks": None})
        code = hook.main([
            "--harness-root", str(self.harness_root), "--target-root", str(self.target), "--apply",
        ])
        self.assertEqual(code, 0)

    def test_existing_session_start_groups_are_appended_to_not_replaced(self) -> None:
        existing = [{"matcher": "*", "hooks": [{"type": "command", "command": "echo hello"}]}]
        self.write_config({"hooks": {hook.HOOK_EVENT: existing}})
        report = hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertEqual(report["existing_groups_preserved"], 1)
        groups = self.read_config()["hooks"][hook.HOOK_EVENT]
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0], existing[0])

    def test_configuration_absent_but_directory_adopted_is_created(self) -> None:
        report = hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertFalse(report["configuration_existed"])
        self.assertTrue(self.config.is_file())

    # -- refusals -------------------------------------------------------------

    def test_installing_twice_is_refused_rather_than_duplicated(self) -> None:
        self.write_config({})
        hook.install(self.harness_root, self.target, apply_mode=True)
        after_first_config = self.config.read_bytes()
        after_first_script = self.script_target().read_bytes()
        with self.assertRaisesRegex(hook.VersionHookInstallError, "already"):
            hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertEqual(self.config.read_bytes(), after_first_config)
        self.assertEqual(self.script_target().read_bytes(), after_first_script)

    def test_unparseable_configuration_is_never_rewritten_and_script_is_not_created(self) -> None:
        self.config.write_text("{ not json", encoding="utf-8")
        before = self.config.read_bytes()
        with self.assertRaisesRegex(hook.VersionHookInstallError, "not readable JSON"):
            hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse(self.script_target().exists())

    @POSIX_SYMLINKS
    def test_symlinked_config_directory_is_not_written_through(self) -> None:
        # `_contained`, reused as-is from `install_policy_binding_hook.py`,
        # raises that module's own exception type for a symlinked path
        # component; `main()` treats it identically to a local refusal.
        outside = self.root / "outside"
        outside.mkdir()
        self.config_dir.rmdir()
        self.config_dir.symlink_to(outside)
        with self.assertRaisesRegex(hook.policy_hook.HookInstallError, "symlink"):
            hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse(self.script_target().exists())

    @POSIX_SYMLINKS
    def test_symlinked_version_check_leaf_is_refused_not_overwritten(self) -> None:
        outside = self.root / "outside-script.py"
        outside.write_text("not ours\n", encoding="utf-8")
        self.script_target().symlink_to(outside)
        self.write_config({})
        with self.assertRaisesRegex(hook.policy_hook.HookInstallError, "symlink"):
            hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertEqual(outside.read_text(encoding="utf-8"), "not ours\n")

    # -- rollback: one transaction, not two independent writes ---------------

    def test_plan_rejecting_unparseable_config_never_creates_the_script(self) -> None:
        """`_plan` runs entirely before any write, so a plan-time refusal
        (an unparseable pre-existing config) never reaches the write
        section at all -- there is nothing to roll back because nothing
        was written."""
        self.config.write_text("{ not json", encoding="utf-8")
        with self.assertRaises(hook.VersionHookInstallError):
            hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertFalse(self.script_target().exists())

    def test_post_write_verification_failure_rolls_back_the_already_created_script(self) -> None:
        """The genuine transactional case: the script is created, the config
        write proceeds, and only the post-write verification fails. Both
        writes must be undone together -- the script must not be left
        referencing a hook that verification could not confirm was wired."""
        self.write_config({"model": "sonnet"})
        before_config = self.config.read_bytes()

        with mock.patch.object(hook, "_already_installed", return_value=False):
            with self.assertRaisesRegex(hook.VersionHookInstallError, "rolled back"):
                hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertFalse(self.script_target().exists())
        self.assertEqual(self.config.read_bytes(), before_config)

    def test_rollback_recognizes_when_its_own_forward_write_never_took_effect(self) -> None:
        """If this invocation's own forward write fails before ever
        replacing `config_path` (which still holds exactly what it held
        before this invocation touched anything), there is nothing to
        restore. The rollback must recognize that rather than attempting
        -- and potentially mis-attributing -- a restore that was never
        needed, and must report full success, not an incomplete one."""
        self.write_config({"model": "sonnet"})
        before_config = self.config.read_bytes()

        with mock.patch.object(
            hook, "_write_config_atomically",
            side_effect=OSError("simulated: forward write never took effect"),
        ):
            with self.assertRaisesRegex(hook.VersionHookInstallError, "rolled back"):
                hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertFalse(self.script_target().exists())
        self.assertEqual(self.config.read_bytes(), before_config)

    def test_rollback_refuses_to_overwrite_a_concurrent_writers_successful_change(self) -> None:
        """This invocation's own forward write succeeds, but before it
        reaches its own post-write verification, an uncoordinated writer
        (`install_policy_binding_hook.py`, honoring no lock this program
        holds) replaces `.claude/settings.json` with its own, unrelated,
        already-successful change. Restoring this invocation's old
        snapshot over that would silently destroy the other writer's
        change; the rollback must refuse instead, leaving the concurrent
        writer's content exactly as it is."""
        self.write_config({"model": "sonnet"})
        concurrent_winner_config = json.dumps({
            "model": "sonnet",
            "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "from-a-concurrent-writer"}]}]},
        })

        def fake_already_installed(groups: list) -> bool:
            # `_already_installed` also runs during `_plan()`'s own
            # planning checks (twice, once unlocked and once re-planned
            # under the lock -- see the earlier lock-revalidation fix),
            # against the *original* file's groups, which are empty here.
            # Only the post-write verification call -- after this
            # invocation's own forward write already succeeded -- sees a
            # non-empty `groups` (the hook it just wrote). That is the
            # natural point to simulate a concurrent writer's replacement
            # landing, then report "not found" so this invocation's own
            # verification fails and triggers its rollback.
            if not groups:
                return False
            self.config.write_text(concurrent_winner_config, encoding="utf-8")
            return False

        with mock.patch.object(hook, "_already_installed", side_effect=fake_already_installed):
            with self.assertRaisesRegex(hook.VersionHookInstallError, "could not be fully rolled back"):
                hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertFalse(self.script_target().exists())
        self.assertEqual(self.config.read_text(encoding="utf-8"), concurrent_winner_config)

    def test_configuration_is_still_restored_when_script_removal_itself_fails(self) -> None:
        """The companion case to the one above: a failing script removal
        (permissions, a filesystem gone read-only after the config write
        already succeeded) must not skip the config-restoration attempt or
        let an unrelated raw exception type escape past this program's own
        exception contract -- both cleanup actions are attempted
        independently and their failures aggregated."""
        self.write_config({"model": "sonnet"})
        before_config = self.config.read_bytes()
        real_unlink = pathlib.Path.unlink

        def flaky_unlink(self_path, missing_ok=False):
            if self_path.name == hook.VERSION_CHECK_LEAF:
                raise PermissionError("simulated: filesystem went read-only")
            return real_unlink(self_path, missing_ok=missing_ok)

        with mock.patch.object(hook, "_already_installed", return_value=False):
            with mock.patch.object(pathlib.Path, "unlink", flaky_unlink):
                with self.assertRaisesRegex(hook.VersionHookInstallError, "could not be fully rolled back"):
                    hook.install(self.harness_root, self.target, apply_mode=True)
        # Restoration must still have been attempted and succeeded despite
        # the script-removal failure -- not skipped because an earlier
        # cleanup step raised.
        self.assertEqual(self.config.read_bytes(), before_config)

    def test_concurrent_script_creation_failure_never_touches_configuration(self) -> None:
        """The TOCTOU race: `_plan()` observed no script at that path, but
        by the time this invocation reaches its own `_create_new_file`
        call, a concurrent invocation has already created the script and
        successfully written its own hook entry. This invocation's
        rollback must never restore its own stale pre-run config snapshot
        over that success -- it never attempted a configuration write of
        its own at all."""
        self.write_config({"model": "sonnet"})
        concurrent_winner_config = json.dumps({
            "model": "sonnet",
            "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "from-a-concurrent-invocation"}]}]},
        })

        def fake_create_new_file(path: pathlib.Path) -> int:
            # Simulate a concurrent invocation finishing, script and hook
            # both, in the window between this invocation's `_plan()` and
            # its own `_create_new_file` call.
            self.config.write_text(concurrent_winner_config, encoding="utf-8")
            raise hook.VersionHookInstallError(f"{path.name} already exists in this target")

        with mock.patch.object(hook, "_create_new_file", side_effect=fake_create_new_file):
            with self.assertRaises(hook.VersionHookInstallError):
                hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertEqual(self.config.read_text(encoding="utf-8"), concurrent_winner_config)

    def test_configuration_changed_since_planning_is_refused_not_silently_overwritten(self) -> None:
        """A narrower race than the one above: something else edits
        `.claude/settings.json` in the window between this invocation's own
        `_plan()` and its own write, without ever touching the script path
        (so script creation itself succeeds normally). The stale plan-time
        snapshot must never be written over that unrelated change -- this
        invocation must notice and refuse, not silently discard it while
        reporting success."""
        self.write_config({"model": "sonnet"})
        concurrent_edit = json.dumps({"model": "sonnet", "unrelated_key": "added-by-someone-else"})
        real_create = hook._create_new_file

        def create_then_concurrently_edit_config(path: pathlib.Path) -> int:
            fd = real_create(path)
            self.config.write_text(concurrent_edit, encoding="utf-8")
            return fd

        # The specific staleness reason drives this invocation's own
        # rollback (verified below by the config's untouched state); like
        # every other exception caught by that rollback, the exception
        # `main()` and this assertion ultimately see is the general
        # "rolled back" one raised at the end of the `except` block, not
        # the specific reason that triggered it.
        with mock.patch.object(hook, "_create_new_file", side_effect=create_then_concurrently_edit_config):
            with self.assertRaisesRegex(hook.VersionHookInstallError, "rolled back"):
                hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertEqual(self.config.read_text(encoding="utf-8"), concurrent_edit)
        self.assertFalse(self.script_target().exists())

    def test_script_removal_failure_is_still_reported_when_creation_succeeds_but_the_write_fails(self) -> None:
        """Reproduces the exact gap Codex's review found: creation
        succeeds (the path now exists on disk), but writing the body fails,
        and the outer rollback's own removal attempt *also* fails. Ownership
        must have already passed to the outer rollback the instant creation
        succeeded -- not only after the write, flush, and fsync additionally
        succeed -- so this must be reported as an incomplete rollback with
        the partial file still present, never as a silent full success."""
        self.write_config({"model": "sonnet"})

        def fdopen_that_fails_to_write(fd, mode):
            class _FailingHandle:
                def __enter__(self):
                    return self

                def __exit__(self, *exc_info):
                    os.close(fd)
                    return False

                def write(self, data):
                    raise OSError("simulated: disk full")

            return _FailingHandle()

        real_unlink = pathlib.Path.unlink

        def flaky_unlink(self_path, missing_ok=False):
            if self_path.name == hook.VERSION_CHECK_LEAF:
                raise PermissionError("simulated: cannot remove the partial file either")
            return real_unlink(self_path, missing_ok=missing_ok)

        with mock.patch.object(hook.os, "fdopen", side_effect=fdopen_that_fails_to_write):
            with mock.patch.object(pathlib.Path, "unlink", flaky_unlink):
                with self.assertRaisesRegex(hook.VersionHookInstallError, "could not be fully rolled back"):
                    hook.install(self.harness_root, self.target, apply_mode=True)
        # The partial file is still there -- this program was honest about
        # not having removed it, rather than silently reporting success.
        self.assertTrue(self.script_target().exists())

    def test_apply_refuses_when_the_target_root_lock_is_already_held(self) -> None:
        """The primitive the earlier narrower race fixes above now run
        under: a real, currently-held exclusive lock on the target root
        (as another lifecycle operation against the same target would
        hold) must refuse this invocation outright, before it writes
        anything, rather than racing it."""
        self.write_config({"model": "sonnet"})
        if os.name == "nt":
            # The Core-only installer's own named mutex, held by another
            # thread as a concurrent install would hold it (a Windows mutex
            # is re-entrant for the thread that owns it).
            import threading
            installer = hook.installer
            acquired, release, held = threading.Event(), threading.Event(), []

            def holder() -> None:
                root_handle = installer._win_open_root_directory(self.target.resolve())
                mutex = installer._win_acquire_root_lock(installer._win_file_identity(root_handle))
                held.append(mutex)
                acquired.set()
                release.wait(30)
                if mutex is not None:
                    installer._win_release_root_lock(mutex)
                installer._win_close(root_handle)

            thread = threading.Thread(target=holder)
            thread.start()
            try:
                self.assertTrue(acquired.wait(30))
                self.assertIsNotNone(held[0])
                with self.assertRaisesRegex(hook.VersionHookInstallError, "lock could not be acquired"):
                    hook.install(self.harness_root, self.target, apply_mode=True)
                self.assertFalse(self.script_target().exists())
            finally:
                release.set()
                thread.join(30)
            return
        lock_fd = os.open(str(self.target), os.O_RDONLY)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(hook.VersionHookInstallError, "lock could not be acquired"):
                hook.install(self.harness_root, self.target, apply_mode=True)
            self.assertFalse(self.script_target().exists())
        finally:
            os.close(lock_fd)

    def test_lock_is_released_so_a_second_apply_can_take_it(self) -> None:
        lock = hook._acquire_target_lock(self.target)
        hook._release_target_lock(lock)
        hook._release_target_lock(hook._acquire_target_lock(self.target))

    def test_apply_revalidates_preconditions_after_acquiring_the_lock(self) -> None:
        """A cooperating operation (simulated here as an uninstall) can
        complete entirely in the window between `_plan()`'s first,
        unlocked read and this invocation acquiring the lock -- e.g.
        removing `.ai-harness-installation.json` without ever touching
        `.claude/settings.json`, which the configuration compare-and-swap
        alone would not notice. The whole plan must be re-run under the
        lock rather than trusting the earlier, now-stale snapshot."""
        self.write_config({"model": "sonnet"})
        real_acquire = hook._acquire_target_lock

        def acquire_then_remove_installation_record(target_root: pathlib.Path) -> int:
            (target_root / hook.INSTALLATION_RECORD_LEAF).unlink()
            return real_acquire(target_root)

        with mock.patch.object(hook, "_acquire_target_lock", side_effect=acquire_then_remove_installation_record):
            with self.assertRaisesRegex(hook.VersionHookInstallError, "Core-only installation"):
                hook.install(self.harness_root, self.target, apply_mode=True)
        self.assertFalse(self.script_target().exists())

    # -- reporting -------------------------------------------------------------

    def test_report_is_deterministic_and_valid_utf8_json(self) -> None:
        self.write_config({"model": "sonnet"})
        first = hook.render_report(hook.install(self.harness_root, self.target))
        second = hook.render_report(hook.install(self.harness_root, self.target))
        self.assertEqual(first, second)
        json.loads(first)
        first.encode("utf-8")

    def test_hook_command_never_bakes_a_remote_url_or_machine_specific_path(self) -> None:
        self.assertIn("${CLAUDE_PROJECT_DIR}", hook.HOOK_COMMAND)
        self.assertNotIn("/home/", hook.HOOK_COMMAND)
        self.assertNotIn("http", hook.HOOK_COMMAND)
        self.assertNotIn("--remote-url", hook.HOOK_COMMAND)
        self.assertIn("--hook-mode", hook.HOOK_COMMAND)
        self.assertIn(hook.VERSION_CHECK_LEAF, hook.HOOK_COMMAND)

    def test_cli_preview_exits_zero_without_writing(self) -> None:
        self.write_config({"model": "sonnet"})
        before = self.config.read_bytes()
        self.assertEqual(hook.main(["--harness-root", str(self.harness_root), "--target-root", str(self.target)]), 0)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse(self.script_target().exists())

    @POSIX_SYMLINKS
    def test_cli_surfaces_the_reused_helper_exception_type_as_invalid_input(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        self.config_dir.rmdir()
        self.config_dir.symlink_to(outside)
        code = hook.main(["--harness-root", str(self.harness_root), "--target-root", str(self.target), "--apply"])
        self.assertEqual(code, 1)

    def test_cli_apply_creates_both_artifacts(self) -> None:
        self.write_config({})
        self.assertEqual(
            hook.main(["--harness-root", str(self.harness_root), "--target-root", str(self.target), "--apply"]), 0
        )
        self.assertTrue(self.script_target().is_file())


if __name__ == "__main__":
    unittest.main()
