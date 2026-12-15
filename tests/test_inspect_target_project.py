"""Focused tests for scripts/inspect_target_project.py.

Pure-function tests run the executor's functions directly against synthetic
local Git repositories built under a temporary directory. CLI-level tests
invoke the executor through a local Python subprocess to observe exit
status, stdout, and stderr. No test accesses a real network remote, a real
target project, or any host outside the temporary fixture.
"""

from __future__ import annotations

import ast
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import inspect_target_project as inspector  # noqa: E402

SCRIPT_PATH = REPO_ROOT / "scripts" / "inspect_target_project.py"


def _git(repo: pathlib.Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


class InspectionFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = pathlib.Path(self._tmp.name) / "target"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Test")
        _git(self.repo, "remote", "add", "origin", "https://github.com/example/target-project.git")
        (self.repo / "README.md").write_text("hello\n", encoding="utf-8")
        (self.repo / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "initial")


class SnapshotGenerationTests(InspectionFixture):
    def test_valid_snapshot_has_required_top_level_shape(self) -> None:
        snapshot = inspector.generate_snapshot(self.repo, "service", "main")
        self.assertEqual(
            set(snapshot.keys()),
            {"$schema", "schema_version", "target_project", "inspection_evidence", "observed_paths"},
        )
        self.assertEqual(snapshot["schema_version"], 1)

    def test_repository_parsed_from_https_origin(self) -> None:
        snapshot = inspector.generate_snapshot(self.repo, "service", "main")
        self.assertEqual(snapshot["target_project"]["repository"], "example/target-project")

    def test_repository_parsed_from_ssh_origin(self) -> None:
        _git(self.repo, "remote", "set-url", "origin", "git@github.com:example/other-project.git")
        snapshot = inspector.generate_snapshot(self.repo, "service", "main")
        self.assertEqual(snapshot["target_project"]["repository"], "example/other-project")

    def test_observed_commit_matches_head(self) -> None:
        snapshot = inspector.generate_snapshot(self.repo, "service", "main")
        head = subprocess.run(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
        ).stdout.strip()
        self.assertEqual(snapshot["target_project"]["observed_commit"], head)
        self.assertRegex(snapshot["target_project"]["observed_commit"], r"^[0-9a-f]{40}$")

    def test_project_kind_and_default_branch_are_echoed_verbatim(self) -> None:
        snapshot = inspector.generate_snapshot(self.repo, "library", "trunk")
        self.assertEqual(snapshot["target_project"]["project_kind"], "library")
        self.assertEqual(snapshot["target_project"]["default_branch"], "trunk")

    def test_observed_paths_matches_tracked_files_sorted_unique(self) -> None:
        snapshot = inspector.generate_snapshot(self.repo, "service", "main")
        self.assertEqual(snapshot["observed_paths"], sorted({"README.md", "pyproject.toml"}))

    def test_evidence_includes_repository_commit_and_marker_paths(self) -> None:
        snapshot = inspector.generate_snapshot(self.repo, "service", "main")
        evidence = snapshot["inspection_evidence"]
        self.assertIn("target repository resolved from git remote 'origin': example/target-project", evidence)
        self.assertIn("path present: README.md", evidence)
        self.assertIn("path present: pyproject.toml", evidence)
        self.assertIn("target worktree is clean", evidence)
        self.assertIn("tracked file count: 2", evidence)

    def test_evidence_excludes_absent_markers(self) -> None:
        snapshot = inspector.generate_snapshot(self.repo, "service", "main")
        evidence = snapshot["inspection_evidence"]
        self.assertNotIn("path present: package.json", evidence)
        self.assertNotIn("path present: go.mod", evidence)

    def test_evidence_reports_dirty_worktree(self) -> None:
        (self.repo / "README.md").write_text("changed\n", encoding="utf-8")
        snapshot = inspector.generate_snapshot(self.repo, "service", "main")
        self.assertIn("target worktree has uncommitted changes", snapshot["inspection_evidence"])
        self.assertNotIn("target worktree is clean", snapshot["inspection_evidence"])

    def test_evidence_is_unique_and_non_empty(self) -> None:
        snapshot = inspector.generate_snapshot(self.repo, "service", "main")
        evidence = snapshot["inspection_evidence"]
        self.assertGreaterEqual(len(evidence), 1)
        self.assertEqual(len(evidence), len(set(evidence)))

    def test_never_reads_tracked_file_content(self) -> None:
        (self.repo / "README.md").write_text("SECRET-VALUE-should-never-appear\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "secretish content")
        snapshot = inspector.generate_snapshot(self.repo, "service", "main")
        rendered = inspector.render_snapshot(snapshot)
        self.assertNotIn("SECRET-VALUE-should-never-appear", rendered)

    def test_output_is_deterministic_across_repeated_runs(self) -> None:
        first = inspector.render_snapshot(inspector.generate_snapshot(self.repo, "service", "main"))
        second = inspector.render_snapshot(inspector.generate_snapshot(self.repo, "service", "main"))
        self.assertEqual(first, second)

    def test_directory_marker_prefix_detected(self) -> None:
        (self.repo / ".github" / "workflows").mkdir(parents=True)
        (self.repo / ".github" / "workflows" / "ci.yml").write_text("name: ci\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "add workflow")
        snapshot = inspector.generate_snapshot(self.repo, "service", "main")
        self.assertIn("path present: .github/workflows/*", snapshot["inspection_evidence"])


class SnapshotInputContractTests(InspectionFixture):
    def test_rejects_unknown_project_kind(self) -> None:
        with self.assertRaises(inspector.InspectionInputError):
            inspector.generate_snapshot(self.repo, "not-a-kind", "main")

    def test_rejects_empty_default_branch(self) -> None:
        with self.assertRaises(inspector.InspectionInputError):
            inspector.generate_snapshot(self.repo, "service", "")

    def test_rejects_nonexistent_target_root(self) -> None:
        with self.assertRaises(inspector.InspectionInputError):
            inspector.generate_snapshot(self.repo / "does-not-exist", "service", "main")

    def test_rejects_non_git_directory(self) -> None:
        plain = self.repo.parent / "plain"
        plain.mkdir()
        with self.assertRaises(inspector.InspectionInputError):
            inspector.generate_snapshot(plain, "service", "main")

    def test_rejects_missing_origin_remote(self) -> None:
        _git(self.repo, "remote", "remove", "origin")
        with self.assertRaises(inspector.InspectionInputError):
            inspector.generate_snapshot(self.repo, "service", "main")

    def test_rejects_unparseable_origin_url(self) -> None:
        _git(self.repo, "remote", "set-url", "origin", "not-a-usable-url")
        with self.assertRaises(inspector.InspectionInputError):
            inspector.generate_snapshot(self.repo, "service", "main")


class SnapshotCliTests(InspectionFixture):
    def _run_cli(self, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--target-root", str(self.repo), *extra],
            capture_output=True,
            text=True,
        )

    def test_valid_invocation_exits_zero_with_json_on_stdout(self) -> None:
        result = self._run_cli("--project-kind", "service", "--default-branch", "main")
        self.assertEqual(result.returncode, 0)
        snapshot = json.loads(result.stdout)
        self.assertEqual(snapshot["target_project"]["project_kind"], "service")

    def test_missing_required_argument_exits_one_with_empty_stdout(self) -> None:
        result = self._run_cli("--project-kind", "service")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)

    def test_invalid_project_kind_choice_exits_one(self) -> None:
        result = self._run_cli("--project-kind", "not-a-kind", "--default-branch", "main")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")

    def test_non_git_target_root_exits_one_with_no_traceback(self) -> None:
        plain = self.repo.parent / "plain-cli"
        plain.mkdir()
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--target-root",
                str(plain),
                "--project-kind",
                "service",
                "--default-branch",
                "main",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)


class StaticBoundaryTests(unittest.TestCase):
    def test_never_uses_shell_true(self) -> None:
        tree = ast.parse(SCRIPT_PATH.read_text(encoding="utf-8"), filename=str(SCRIPT_PATH))
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "shell":
                self.assertFalse(
                    isinstance(node.value, ast.Constant) and node.value.value is True,
                    "must never invoke subprocess with shell=True",
                )

    def test_never_invokes_network_git_subcommands(self) -> None:
        source = SCRIPT_PATH.read_text(encoding="utf-8")
        for forbidden in ("fetch", "pull", "clone", "ls-remote", "push"):
            self.assertNotIn(f'"{forbidden}"', source)
            self.assertNotIn(f"'{forbidden}'", source)

    def test_unsafe_path_pattern_rejects_traversal_and_absolute_paths(self) -> None:
        for unsafe in ("../escape", "a/../b", "/absolute", "C:/drive", "a//b", "a\\b"):
            self.assertRegex(unsafe, inspector.UNSAFE_PATH_PATTERN)

    def test_unsafe_path_pattern_accepts_normal_relative_paths(self) -> None:
        for safe in ("README.md", "src/main.py", "a/b/c.txt"):
            self.assertNotRegex(safe, inspector.UNSAFE_PATH_PATTERN)


if __name__ == "__main__":
    unittest.main()
