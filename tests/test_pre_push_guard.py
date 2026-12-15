"""Regression tests for .githooks/pre-push.

These tests create local temporary Git repositories only. They do not access
GitHub or any other network service, and they do not modify the real
repository's .git/config, refs, remotes, worktree, or hooks configuration.
"""

from __future__ import annotations

import os
import pathlib
import stat
import subprocess
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOK_PATH = REPO_ROOT / ".githooks" / "pre-push"

ZERO_SHA = "0" * 40

PASS_SCRIPT = (
    "#!/usr/bin/env bash\n"
    "set -e\n"
    'echo ran >> "$(dirname "$0")/../run_count.txt"\n'
    "exit 0\n"
)

FAIL_SCRIPT = (
    "#!/usr/bin/env bash\n"
    "set -e\n"
    'echo ran >> "$(dirname "$0")/../run_count.txt"\n'
    "exit 1\n"
)


def _git_env() -> dict:
    env = os.environ.copy()
    env["GIT_AUTHOR_NAME"] = "Harness Test"
    env["GIT_AUTHOR_EMAIL"] = "harness-test@example.invalid"
    env["GIT_COMMITTER_NAME"] = "Harness Test"
    env["GIT_COMMITTER_EMAIL"] = "harness-test@example.invalid"
    return env


def _run(cmd, cwd, env=None, input_text=None):
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        input=input_text.encode("utf-8") if input_text is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _git(args, cwd):
    result = _run(["git", *args], cwd=cwd, env=_git_env())
    if result.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed in {cwd}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"
        )
    return result


def _rev_parse(repo: pathlib.Path, ref: str) -> str:
    return _git(["rev-parse", ref], cwd=repo).stdout.decode("utf-8").strip()


def _write_script(path: pathlib.Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


class PrePushGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = pathlib.Path(self._tmp.name)

        self.local = base / "local"
        self.local.mkdir()
        _git(["init", "-q", "-b", "main"], cwd=self.local)
        _git(["config", "user.name", "Harness Test"], cwd=self.local)
        _git(["config", "user.email", "harness-test@example.invalid"], cwd=self.local)

        remote = base / "remote.git"
        _run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], cwd=base, env=_git_env())
        _git(["remote", "add", "origin", str(remote)], cwd=self.local)

        (self.local / "README.md").write_text("fixture\n", encoding="utf-8")
        _git(["add", "README.md"], cwd=self.local)
        _git(["commit", "-q", "-m", "initial"], cwd=self.local)

        _write_script(self.local / "scripts" / "check_harness.sh", PASS_SCRIPT)

    def _run_hook(self, stdin_lines, env_overrides=None):
        env = os.environ.copy()
        env.update(env_overrides or {})
        return _run(
            ["bash", str(HOOK_PATH), "origin", str(self.local)],
            cwd=self.local,
            env=env,
            input_text="\n".join(stdin_lines) + "\n",
        )

    def _run_count(self) -> int:
        path = self.local / "run_count.txt"
        if not path.exists():
            return 0
        return len(path.read_text(encoding="utf-8").splitlines())

    # 1. normal task-branch creation passes when validation passes
    def test_task_branch_creation_passes(self) -> None:
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        (self.local / "file.txt").write_text("x\n", encoding="utf-8")
        _git(["add", "file.txt"], cwd=self.local)
        _git(["commit", "-q", "-m", "feature commit"], cwd=self.local)
        local_sha = _rev_parse(self.local, "feature")

        result = self._run_hook([f"refs/heads/feature {local_sha} refs/heads/feature {ZERO_SHA}"])
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(self._run_count(), 1)

    # 2. task-branch update passes when fast-forward and validation passes
    def test_task_branch_update_passes_when_ff_and_valid(self) -> None:
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        (self.local / "a.txt").write_text("a\n", encoding="utf-8")
        _git(["add", "a.txt"], cwd=self.local)
        _git(["commit", "-q", "-m", "first"], cwd=self.local)
        remote_sha = _rev_parse(self.local, "feature")

        (self.local / "b.txt").write_text("b\n", encoding="utf-8")
        _git(["add", "b.txt"], cwd=self.local)
        _git(["commit", "-q", "-m", "second"], cwd=self.local)
        local_sha = _rev_parse(self.local, "feature")

        result = self._run_hook([f"refs/heads/feature {local_sha} refs/heads/feature {remote_sha}"])
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    # 3. validation failure blocks the push
    def test_validation_failure_blocks_push(self) -> None:
        _write_script(self.local / "scripts" / "check_harness.sh", FAIL_SCRIPT)
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        local_sha = _rev_parse(self.local, "feature")

        result = self._run_hook([f"refs/heads/feature {local_sha} refs/heads/feature {ZERO_SHA}"])
        self.assertNotEqual(result.returncode, 0)

    # 4. protected default-branch push is blocked
    def test_protected_default_branch_push_blocked(self) -> None:
        local_sha = _rev_parse(self.local, "main")
        result = self._run_hook([f"refs/heads/main {local_sha} refs/heads/main {ZERO_SHA}"])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self._run_count(), 0)

    # 5. configured protected branch is blocked
    def test_configured_protected_branch_blocked(self) -> None:
        _git(["config", "--add", "harness.protectedBranch", "release"], cwd=self.local)
        _git(["checkout", "-q", "-b", "release"], cwd=self.local)
        local_sha = _rev_parse(self.local, "release")

        result = self._run_hook([f"refs/heads/release {local_sha} refs/heads/release {ZERO_SHA}"])
        self.assertNotEqual(result.returncode, 0)

    # 6. non-fast-forward update is blocked
    def test_non_fast_forward_update_blocked(self) -> None:
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        (self.local / "a.txt").write_text("a\n", encoding="utf-8")
        _git(["add", "a.txt"], cwd=self.local)
        _git(["commit", "-q", "-m", "first"], cwd=self.local)
        remote_sha = _rev_parse(self.local, "feature")

        _git(["checkout", "-q", "main"], cwd=self.local)
        _git(["checkout", "-q", "-b", "feature-rewrite"], cwd=self.local)
        (self.local / "c.txt").write_text("c\n", encoding="utf-8")
        _git(["add", "c.txt"], cwd=self.local)
        _git(["commit", "-q", "-m", "unrelated"], cwd=self.local)
        local_sha = _rev_parse(self.local, "feature-rewrite")

        result = self._run_hook([f"refs/heads/feature {local_sha} refs/heads/feature {remote_sha}"])
        self.assertNotEqual(result.returncode, 0)

    # 7. unverifiable remote ancestry fails closed
    def test_unverifiable_remote_ancestry_fails_closed(self) -> None:
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        local_sha = _rev_parse(self.local, "feature")
        unknown_sha = "1234567890abcdef1234567890abcdef12345678"

        result = self._run_hook([f"refs/heads/feature {local_sha} refs/heads/feature {unknown_sha}"])
        self.assertNotEqual(result.returncode, 0)

    # 8. tag operation is blocked by default
    def test_tag_operation_blocked_by_default(self) -> None:
        local_sha = _rev_parse(self.local, "main")
        result = self._run_hook([f"refs/tags/v1 {local_sha} refs/tags/v1 {ZERO_SHA}"])
        self.assertNotEqual(result.returncode, 0)

    # 9. tag operation passes only with HARNESS_ALLOW_TAG_PUSH=1
    def test_tag_operation_passes_with_acknowledgment(self) -> None:
        local_sha = _rev_parse(self.local, "main")
        result = self._run_hook(
            [f"refs/tags/v1 {local_sha} refs/tags/v1 {ZERO_SHA}"],
            env_overrides={"HARNESS_ALLOW_TAG_PUSH": "1"},
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    # 10. branch deletion is blocked by default
    def test_branch_deletion_blocked_by_default(self) -> None:
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        remote_sha = _rev_parse(self.local, "feature")
        result = self._run_hook([f"refs/heads/feature {ZERO_SHA} refs/heads/feature {remote_sha}"])
        self.assertNotEqual(result.returncode, 0)

    # 11. non-protected branch deletion passes only with HARNESS_ALLOW_BRANCH_DELETE=1
    def test_non_protected_branch_deletion_passes_with_acknowledgment(self) -> None:
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        remote_sha = _rev_parse(self.local, "feature")
        result = self._run_hook(
            [f"refs/heads/feature {ZERO_SHA} refs/heads/feature {remote_sha}"],
            env_overrides={"HARNESS_ALLOW_BRANCH_DELETE": "1"},
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())

    # 12. protected branch deletion remains blocked even with the acknowledgment
    def test_protected_branch_deletion_remains_blocked(self) -> None:
        remote_sha = _rev_parse(self.local, "main")
        result = self._run_hook(
            [f"refs/heads/main {ZERO_SHA} refs/heads/main {remote_sha}"],
            env_overrides={"HARNESS_ALLOW_BRANCH_DELETE": "1"},
        )
        self.assertNotEqual(result.returncode, 0)

    # 13. absolute validation script path is rejected
    def test_absolute_validation_script_path_rejected(self) -> None:
        _git(["config", "harness.validationScript", "/etc/passwd"], cwd=self.local)
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        local_sha = _rev_parse(self.local, "feature")

        result = self._run_hook([f"refs/heads/feature {local_sha} refs/heads/feature {ZERO_SHA}"])
        self.assertNotEqual(result.returncode, 0)

    # 14. traversal validation script path is rejected
    def test_traversal_validation_script_path_rejected(self) -> None:
        _git(["config", "harness.validationScript", "../outside.sh"], cwd=self.local)
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        local_sha = _rev_parse(self.local, "feature")

        result = self._run_hook([f"refs/heads/feature {local_sha} refs/heads/feature {ZERO_SHA}"])
        self.assertNotEqual(result.returncode, 0)

    # 15. missing or non-executable validation script is rejected
    def test_missing_validation_script_rejected(self) -> None:
        _git(["config", "harness.validationScript", "scripts/does_not_exist.sh"], cwd=self.local)
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        local_sha = _rev_parse(self.local, "feature")

        result = self._run_hook([f"refs/heads/feature {local_sha} refs/heads/feature {ZERO_SHA}"])
        self.assertNotEqual(result.returncode, 0)

    def test_non_executable_validation_script_rejected(self) -> None:
        script_path = self.local / "scripts" / "not_executable.sh"
        script_path.parent.mkdir(parents=True, exist_ok=True)
        script_path.write_text(PASS_SCRIPT, encoding="utf-8")
        script_path.chmod(0o644)
        _git(["config", "harness.validationScript", "scripts/not_executable.sh"], cwd=self.local)
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        local_sha = _rev_parse(self.local, "feature")

        result = self._run_hook([f"refs/heads/feature {local_sha} refs/heads/feature {ZERO_SHA}"])
        self.assertNotEqual(result.returncode, 0)

    # E. canonical validation-script containment rejects a symlink escape
    def test_symlink_validation_script_escape_rejected(self) -> None:
        outside_dir = pathlib.Path(self._tmp.name) / "outside"
        outside_dir.mkdir()
        external_marker = outside_dir / "external_ran.txt"
        external_script = outside_dir / "external.sh"
        _write_script(
            external_script,
            "#!/usr/bin/env bash\n"
            "set -e\n"
            f'echo ran >> "{external_marker}"\n'
            "exit 0\n",
        )

        symlink_path = self.local / "scripts" / "escape_link.sh"
        symlink_path.parent.mkdir(parents=True, exist_ok=True)
        symlink_path.symlink_to(external_script)

        _git(["config", "harness.validationScript", "scripts/escape_link.sh"], cwd=self.local)
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        local_sha = _rev_parse(self.local, "feature")

        result = self._run_hook([f"refs/heads/feature {local_sha} refs/heads/feature {ZERO_SHA}"])
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(external_marker.exists(), "external script outside the repository must not run")

    # F. configured protected branch: short name normalizes to refs/heads/<name>
    def test_configured_protected_branch_short_name_blocked(self) -> None:
        _git(["config", "--add", "harness.protectedBranch", "release"], cwd=self.local)
        _git(["checkout", "-q", "-b", "release"], cwd=self.local)
        local_sha = _rev_parse(self.local, "release")

        result = self._run_hook([f"refs/heads/release {local_sha} refs/heads/release {ZERO_SHA}"])
        self.assertNotEqual(result.returncode, 0)

    # F. configured protected branch: full ref normalizes to the same refs/heads/<name>
    def test_configured_protected_branch_full_ref_blocked(self) -> None:
        _git(["config", "--add", "harness.protectedBranch", "refs/heads/release"], cwd=self.local)
        _git(["checkout", "-q", "-b", "release"], cwd=self.local)
        local_sha = _rev_parse(self.local, "release")

        result = self._run_hook([f"refs/heads/release {local_sha} refs/heads/release {ZERO_SHA}"])
        self.assertNotEqual(result.returncode, 0)

    # G. unsupported ref namespaces are rejected for creation, update, and
    # deletion, even when both acknowledgment variables are set.
    def test_unsupported_ref_namespace_rejected(self) -> None:
        local_sha = _rev_parse(self.local, "main")
        scenarios = {
            "creation": (local_sha, ZERO_SHA),
            "update": (local_sha, local_sha),
            "deletion": (ZERO_SHA, local_sha),
        }
        for label, (local_value, remote_value) in scenarios.items():
            with self.subTest(scenario=label):
                result = self._run_hook(
                    [f"refs/notes/commits {local_value} refs/notes/commits {remote_value}"],
                    env_overrides={
                        "HARNESS_ALLOW_TAG_PUSH": "1",
                        "HARNESS_ALLOW_BRANCH_DELETE": "1",
                    },
                )
                self.assertNotEqual(result.returncode, 0)

    # H.1 protected-branch push remains blocked with both acknowledgments
    def test_protected_branch_push_blocked_with_both_acknowledgments(self) -> None:
        local_sha = _rev_parse(self.local, "main")
        result = self._run_hook(
            [f"refs/heads/main {local_sha} refs/heads/main {ZERO_SHA}"],
            env_overrides={"HARNESS_ALLOW_TAG_PUSH": "1", "HARNESS_ALLOW_BRANCH_DELETE": "1"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self._run_count(), 0)

    # H.2 protected-branch deletion remains blocked with both acknowledgments
    def test_protected_branch_deletion_blocked_with_both_acknowledgments(self) -> None:
        remote_sha = _rev_parse(self.local, "main")
        result = self._run_hook(
            [f"refs/heads/main {ZERO_SHA} refs/heads/main {remote_sha}"],
            env_overrides={"HARNESS_ALLOW_TAG_PUSH": "1", "HARNESS_ALLOW_BRANCH_DELETE": "1"},
        )
        self.assertNotEqual(result.returncode, 0)

    # H.3 non-fast-forward update remains blocked with both acknowledgments
    def test_non_fast_forward_blocked_with_both_acknowledgments(self) -> None:
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        (self.local / "a.txt").write_text("a\n", encoding="utf-8")
        _git(["add", "a.txt"], cwd=self.local)
        _git(["commit", "-q", "-m", "first"], cwd=self.local)
        remote_sha = _rev_parse(self.local, "feature")

        _git(["checkout", "-q", "main"], cwd=self.local)
        _git(["checkout", "-q", "-b", "feature-rewrite"], cwd=self.local)
        (self.local / "c.txt").write_text("c\n", encoding="utf-8")
        _git(["add", "c.txt"], cwd=self.local)
        _git(["commit", "-q", "-m", "unrelated"], cwd=self.local)
        local_sha = _rev_parse(self.local, "feature-rewrite")

        result = self._run_hook(
            [f"refs/heads/feature {local_sha} refs/heads/feature {remote_sha}"],
            env_overrides={"HARNESS_ALLOW_TAG_PUSH": "1", "HARNESS_ALLOW_BRANCH_DELETE": "1"},
        )
        self.assertNotEqual(result.returncode, 0)

    # H.4 validation failure blocks an acknowledged tag operation
    def test_validation_failure_blocks_acknowledged_tag_operation(self) -> None:
        _write_script(self.local / "scripts" / "check_harness.sh", FAIL_SCRIPT)
        local_sha = _rev_parse(self.local, "main")

        result = self._run_hook(
            [f"refs/tags/v1 {local_sha} refs/tags/v1 {ZERO_SHA}"],
            env_overrides={"HARNESS_ALLOW_TAG_PUSH": "1"},
        )
        self.assertNotEqual(result.returncode, 0)

    # H.5 validation failure blocks an acknowledged non-protected branch deletion
    def test_validation_failure_blocks_acknowledged_branch_deletion(self) -> None:
        _write_script(self.local / "scripts" / "check_harness.sh", FAIL_SCRIPT)
        _git(["checkout", "-q", "-b", "feature"], cwd=self.local)
        remote_sha = _rev_parse(self.local, "feature")

        result = self._run_hook(
            [f"refs/heads/feature {ZERO_SHA} refs/heads/feature {remote_sha}"],
            env_overrides={"HARNESS_ALLOW_BRANCH_DELETE": "1"},
        )
        self.assertNotEqual(result.returncode, 0)

    # H.6 / 16. validation executes exactly once for a permitted multi-ref push
    def test_validation_runs_exactly_once_for_multi_ref_push(self) -> None:
        _git(["checkout", "-q", "-b", "feature-a"], cwd=self.local)
        _git(["checkout", "-q", "main"], cwd=self.local)
        _git(["checkout", "-q", "-b", "feature-b"], cwd=self.local)
        sha_a = _rev_parse(self.local, "feature-a")
        sha_b = _rev_parse(self.local, "feature-b")

        result = self._run_hook(
            [
                f"refs/heads/feature-a {sha_a} refs/heads/feature-a {ZERO_SHA}",
                f"refs/heads/feature-b {sha_b} refs/heads/feature-b {ZERO_SHA}",
            ]
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(self._run_count(), 1)


if __name__ == "__main__":
    unittest.main()
