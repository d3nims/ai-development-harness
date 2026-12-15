"""Focused regressions for the Core-only embedded harness uninstall lifecycle.

Every test operates on isolated synthetic temporary Git repositories built
by the installer's own fixture. No test touches a real target project and
none performs network access.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import install_embedded_harness as installer  # noqa: E402
import uninstall_embedded_harness as uninstaller  # noqa: E402

from tests.test_install_embedded_harness import ApplyAndRollbackTests  # noqa: E402


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


class UninstallFixture(unittest.TestCase):
    """Install the harness and commit it -- the normal post-install state."""

    def setUp(self) -> None:
        self.fixture = ApplyAndRollbackTests("test_successful_apply_makes_the_target_ready")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.paths = self.fixture.build_all()
        report = self.fixture.run_installer(self.paths, apply_mode=True)
        self.assertEqual(report["result"], "installed")
        self.report = report
        self.report_path = self.fixture.base / "installation-report.json"
        self.report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "adopt harness")

    def run_uninstall(self, apply: bool = False, report_path: pathlib.Path | None = None):
        return uninstaller.uninstall(self.fixture.target_root, report_path or self.report_path, apply)

    def rewrite_previous_report(self, mutate) -> pathlib.Path:
        document = json.loads(self.report_path.read_text(encoding="utf-8"))
        mutate(document)
        path = self.fixture.base / "mutated-report.json"
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def snapshot_paths(self) -> set:
        return {
            path.name for path in self.fixture.target_root.iterdir()
            if path.is_file() or path.is_symlink()
        }

    def git_status(self) -> str:
        return _git(self.fixture.target_root, "status", "--porcelain")


class UninstallPlanningTests(UninstallFixture):
    def test_preview_reports_every_artifact_as_removable(self) -> None:
        output, status = self.run_uninstall()
        self.assertEqual((output["result"], status), ("uninstall-planned", 0))
        self.assertFalse(output["writes_attempted"])
        classifications = {entry["classification"] for entry in output["artifacts"]}
        self.assertEqual(classifications, {"removable"})
        planned = {a["target_path"] for a in self.report["planned_artifacts"]}
        self.assertTrue(planned.issubset(self.snapshot_paths()))

    def test_preview_never_writes(self) -> None:
        before = self.snapshot_paths()
        self.run_uninstall()
        self.assertEqual(self.snapshot_paths(), before)


class UninstallApplyTests(UninstallFixture):
    def test_apply_removes_exactly_the_installed_artifacts(self) -> None:
        planned = sorted(a["target_path"] for a in self.report["planned_artifacts"])
        output, status = self.run_uninstall(apply=True)
        self.assertEqual((output["result"], status), ("uninstalled", 0))
        self.assertTrue(output["writes_completed"])
        self.assertEqual(sorted(output["removed_artifacts"]), planned)
        for leaf in planned:
            self.assertFalse((self.fixture.target_root / leaf).exists())

    def test_apply_makes_no_target_commit(self) -> None:
        before_head = _git(self.fixture.target_root, "rev-parse", "HEAD").strip()
        self.run_uninstall(apply=True)
        after_head = _git(self.fixture.target_root, "rev-parse", "HEAD").strip()
        self.assertEqual(before_head, after_head)

    def test_apply_leaves_worktree_status_as_exact_deletions_only(self) -> None:
        planned = sorted(a["target_path"] for a in self.report["planned_artifacts"])
        self.run_uninstall(apply=True)
        lines = [line for line in self.git_status().splitlines() if line.strip()]
        self.assertEqual(len(lines), len(planned))
        for line in lines:
            self.assertTrue(line.startswith(" D "), line)
        self.assertEqual(sorted(line[3:] for line in lines), planned)

    def test_uninstalling_an_already_uninstalled_target_is_a_no_op(self) -> None:
        self.run_uninstall(apply=True)
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "remove harness")
        output, status = self.run_uninstall(apply=True)
        self.assertEqual((output["result"], status), ("already-uninstalled", 0))
        self.assertFalse(output["writes_attempted"])

    def test_already_absent_artifact_does_not_block_the_rest(self) -> None:
        one = self.report["planned_artifacts"][0]["target_path"]
        (self.fixture.target_root / one).unlink()
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "user removed one file")
        output, status = self.run_uninstall(apply=True)
        self.assertEqual((output["result"], status), ("uninstalled", 0))
        expected = sorted(a["target_path"] for a in self.report["planned_artifacts"] if a["target_path"] != one)
        self.assertEqual(sorted(output["removed_artifacts"]), expected)

    def test_all_already_absent_yields_already_uninstalled(self) -> None:
        for artifact in self.report["planned_artifacts"]:
            (self.fixture.target_root / artifact["target_path"]).unlink()
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "user removed everything")
        output, status = self.run_uninstall(apply=True)
        self.assertEqual((output["result"], status), ("already-uninstalled", 0))
        self.assertFalse(output["writes_attempted"])


class UninstallFromSynchronizationReportTests(UninstallFixture):
    """A completed synchronization report must be a valid
    `--installation-report` too, the same way an installation, update, or
    baseline-attestation report already is."""

    def synchronization_shaped_report(self) -> pathlib.Path:
        # Shaped exactly as `synchronize_embedded_harness.py` builds its own
        # output, reusing the fixture's real installed digests so the
        # resulting report matches the target's actual current bytes.
        document = {
            "mode": uninstaller.SYNCHRONIZATION_MODE,
            "result": "synchronized",
            "writes_completed": True,
            "target_project": self.report["target_project"],
            "target_task_branch": self.report["target_task_branch"],
            "planned_artifacts": self.report["planned_artifacts"],
        }
        path = self.fixture.base / "synchronization-report.json"
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def test_synchronization_report_is_accepted_as_a_previous_report(self) -> None:
        output, status = self.run_uninstall(apply=False, report_path=self.synchronization_shaped_report())
        self.assertEqual((output["result"], status), ("uninstall-planned", 0))

    def test_incomplete_synchronization_report_is_rejected(self) -> None:
        path = self.synchronization_shaped_report()
        document = json.loads(path.read_text(encoding="utf-8"))
        document["writes_completed"] = False
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        with self.assertRaisesRegex(uninstaller.UninstallError, "completed synchronization"):
            self.run_uninstall(apply=False, report_path=path)


class UninstallBlockingTests(UninstallFixture):
    UNINSTALL_LEAF = ".ai-harness-FAILURE.md"

    def test_locally_modified_artifact_blocks_the_whole_operation(self) -> None:
        (self.fixture.target_root / self.UNINSTALL_LEAF).write_text("사용자 수정\n", encoding="utf-8")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "local edit")
        before = self.snapshot_paths()
        output, status = self.run_uninstall(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertIn("uninstall-artifact-locally-modified", {c["code"] for c in output["conflicts"]})
        self.assertFalse(output["writes_attempted"])
        self.assertEqual(self.snapshot_paths(), before)

    def test_symlinked_artifact_is_blocked_and_never_followed(self) -> None:
        outside = self.fixture.base / "outside-the-target.md"
        outside.write_bytes("target root 밖의 파일\n".encode("utf-8"))
        artifact = self.fixture.target_root / self.UNINSTALL_LEAF
        artifact.unlink()
        artifact.symlink_to(outside)
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "symlink swap")
        output, status = self.run_uninstall(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertIn("uninstall-artifact-unsafe", {c["code"] for c in output["conflicts"]})
        self.assertFalse(output["writes_attempted"])
        self.assertEqual(outside.read_bytes(), "target root 밖의 파일\n".encode("utf-8"))

    def test_hard_linked_artifact_is_blocked(self) -> None:
        (self.fixture.target_root / "extra-hard-link.md").hardlink_to(
            self.fixture.target_root / self.UNINSTALL_LEAF
        )
        output, status = self.run_uninstall(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertIn("uninstall-artifact-unsafe", {c["code"] for c in output["conflicts"]})
        self.assertFalse(output["writes_attempted"])

    def test_dirty_target_worktree_blocks_apply(self) -> None:
        (self.fixture.target_root / "unrelated-user-change.md").write_text("작업 중\n", encoding="utf-8")
        before = self.snapshot_paths()
        output, status = self.run_uninstall(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertIn("target-worktree-dirty", {c["code"] for c in output["conflicts"]})
        self.assertFalse(output["target_worktree_clean"])
        self.assertFalse(output["writes_attempted"])
        self.assertEqual(self.snapshot_paths(), before)

    def test_dirty_target_worktree_still_allows_preview(self) -> None:
        (self.fixture.target_root / "unrelated-user-change.md").write_text("작업 중\n", encoding="utf-8")
        output, status = self.run_uninstall()
        self.assertEqual((output["result"], status), ("uninstall-planned", 0))
        self.assertFalse(output["writes_attempted"])


class UninstallRollbackTests(UninstallFixture):
    def test_partial_failure_restores_every_removed_artifact(self) -> None:
        real_delete_one = uninstaller._delete_one
        call_count = {"n": 0}

        def flaky_delete_one(root_fd, leaf, expected_sha256):
            call_count["n"] += 1
            if call_count["n"] == 3:
                raise uninstaller.UninstallError("simulated mid-run failure")
            return real_delete_one(root_fd, leaf, expected_sha256)

        before = self.snapshot_paths()
        with mock.patch.object(uninstaller, "_delete_one", side_effect=flaky_delete_one):
            output, status = self.run_uninstall(apply=True)
        self.assertEqual((output["result"], status), ("rolled-back", 2))
        self.assertTrue(output["rollback_attempted"])
        self.assertTrue(output["rollback_completed"])
        self.assertFalse(output["writes_completed"])
        self.assertEqual(self.snapshot_paths(), before)
        self.assertEqual(self.git_status().strip(), "")
        for artifact in self.report["planned_artifacts"]:
            path = self.fixture.target_root / artifact["target_path"]
            self.assertEqual(installer.sha256_hex(path.read_bytes()), artifact["sha256"])

    def test_incomplete_rollback_is_reported_truthfully(self) -> None:
        with mock.patch.object(
            uninstaller, "_delete_one",
            side_effect=uninstaller.UninstallError("simulated failure on the very first artifact"),
        ):
            with mock.patch.object(
                uninstaller, "_restore_deleted",
                return_value=(False, ["injected restore failure"]),
            ):
                with self.assertRaises(uninstaller.UninstallRollbackError) as caught:
                    self.run_uninstall(apply=True)
        report = caught.exception.report
        self.assertEqual(report["result"], "rolled-back")
        self.assertTrue(report["rollback_attempted"])
        self.assertFalse(report["rollback_completed"])
        self.assertFalse(report["writes_completed"])


class UninstallInputContractTests(UninstallFixture):
    def test_previous_report_must_record_a_completed_installation(self) -> None:
        report_path = self.rewrite_previous_report(lambda d: d.__setitem__("writes_completed", False))
        with self.assertRaises(uninstaller.UninstallError):
            self.run_uninstall(apply=False, report_path=report_path)

    def test_previous_report_mode_must_be_supported(self) -> None:
        report_path = self.rewrite_previous_report(lambda d: d.__setitem__("mode", "embedded-harness-repair"))
        with self.assertRaises(uninstaller.UninstallError):
            self.run_uninstall(apply=False, report_path=report_path)

    def test_previous_report_artifact_path_must_be_a_flat_leaf(self) -> None:
        report_path = self.rewrite_previous_report(
            lambda d: d["planned_artifacts"].__setitem__(0, {**d["planned_artifacts"][0], "target_path": "nested/path.md"})
        )
        with self.assertRaises(installer.InstallerInputError):
            self.run_uninstall(apply=False, report_path=report_path)

    def test_previous_report_duplicate_artifact_path_rejected(self) -> None:
        report_path = self.rewrite_previous_report(
            lambda d: d["planned_artifacts"].append(dict(d["planned_artifacts"][0]))
        )
        with self.assertRaises(uninstaller.UninstallError):
            self.run_uninstall(apply=False, report_path=report_path)

    def test_previous_report_invalid_digest_rejected(self) -> None:
        report_path = self.rewrite_previous_report(
            lambda d: d["planned_artifacts"].__setitem__(0, {**d["planned_artifacts"][0], "sha256": "not-hex"})
        )
        with self.assertRaises(uninstaller.UninstallError):
            self.run_uninstall(apply=False, report_path=report_path)

    def test_malformed_json_report_rejected(self) -> None:
        broken = self.fixture.base / "broken-report.json"
        broken.write_text("{ not json\n", encoding="utf-8")
        with self.assertRaises(installer.InstallerInputError):
            self.run_uninstall(apply=False, report_path=broken)

    def test_target_not_on_the_approved_task_branch_is_rejected(self) -> None:
        default_branch = json.loads(self.report_path.read_text(encoding="utf-8"))["target_project"]["default_branch"]
        _git(self.fixture.target_root, "checkout", "-q", default_branch)
        with self.assertRaises(uninstaller.UninstallError):
            self.run_uninstall(apply=False)

    def test_target_origin_mismatch_is_rejected(self) -> None:
        _git(self.fixture.target_root, "remote", "set-url", "origin", "https://example.invalid/different/repo.git")
        with self.assertRaises(uninstaller.UninstallError):
            self.run_uninstall(apply=False)


class UninstallCliTests(UninstallFixture):
    def _run_cli(self, *extra: str, report_path: pathlib.Path | None = None):
        return subprocess.run(
            [
                sys.executable, str(ROOT / "scripts" / "uninstall_embedded_harness.py"),
                "--target-root", str(self.fixture.target_root),
                "--installation-report", str(report_path or self.report_path),
                *extra,
            ],
            capture_output=True, text=True,
            env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(self.fixture.base),
                 "PYTHONDONTWRITEBYTECODE": "1"},
        )

    def test_cli_preview_exits_zero_without_writing(self) -> None:
        before = self.snapshot_paths()
        completed = self._run_cli()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["result"], "uninstall-planned")
        self.assertEqual(self.snapshot_paths(), before)

    def test_cli_apply_exits_zero(self) -> None:
        completed = self._run_cli("--apply")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["result"], "uninstalled")

    def test_cli_blocked_exits_two(self) -> None:
        (self.fixture.target_root / ".ai-harness-FAILURE.md").write_text("사용자 수정\n", encoding="utf-8")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "local edit")
        completed = self._run_cli("--apply")
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(json.loads(completed.stdout)["result"], "blocked")

    def test_cli_invalid_input_exits_one_without_a_report(self) -> None:
        broken = self.fixture.base / "broken-report.json"
        broken.write_text("{ not json\n", encoding="utf-8")
        completed = self._run_cli(report_path=broken)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(completed.stdout, "")
        self.assertNotIn("Traceback", completed.stderr)

    def test_cli_default_is_preview(self) -> None:
        before = self.snapshot_paths()
        self._run_cli()
        self.assertEqual(self.snapshot_paths(), before)

    def test_cli_missing_required_argument_exits_one(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "uninstall_embedded_harness.py"),
             "--target-root", str(self.fixture.target_root)],
            capture_output=True, text=True,
            env={"PATH": "/usr/bin:/bin:/usr/local/bin", "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(completed.stdout, "")


class UninstallStaticBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = (ROOT / "scripts" / "uninstall_embedded_harness.py").read_text(encoding="utf-8")

    def test_no_shell_subprocess(self) -> None:
        import ast

        for node in ast.walk(ast.parse(self.text)):
            if isinstance(node, ast.Call):
                for keyword in node.keywords:
                    if keyword.arg == "shell":
                        self.assertFalse(
                            isinstance(keyword.value, ast.Constant) and keyword.value.value
                        )

    def test_no_network_import(self) -> None:
        import ast

        forbidden = {"socket", "urllib", "http", "requests", "ftplib", "smtplib", "ssl"}
        for node in ast.walk(ast.parse(self.text)):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".")[0], forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split(".")[0], forbidden)

    def test_no_cross_lifecycle_import(self) -> None:
        """This script imports only the installer, matching every sibling
        lifecycle script's convention of never importing another lifecycle
        script's logic."""
        import ast

        imported = set()
        for node in ast.walk(ast.parse(self.text)):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        self.assertEqual(imported & {"update_embedded_harness", "repair_embedded_harness", "inspect_harness_lifecycle"}, set())

    def test_every_blocking_classification_has_a_reason(self) -> None:
        self.assertEqual(
            set(uninstaller._BLOCKING_CLASSIFICATIONS), set(uninstaller._CLASSIFICATION_REASONS)
        )


if __name__ == "__main__":
    unittest.main()
