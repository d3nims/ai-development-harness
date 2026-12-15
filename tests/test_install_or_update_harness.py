# harness-ci-platforms: macos windows
"""Focused tests for the fast path (`scripts/install_or_update_harness.py`).

Every test uses isolated synthetic Git repositories built by the installer's
own fixture. No test touches a real target project or the network.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import install_embedded_harness as installer  # noqa: E402
import install_or_update_harness as fast  # noqa: E402

from tests.test_install_embedded_harness import (  # noqa: E402
    BOTH_MANAGED_ARTIFACTS,
    DEFAULT_BRANCH,
    InstallerFixtureMixin,
    _git,
    requires_symlinks,
)

AUTHORITY = "docs/PROJECT_LOCAL_AUTHORITY.md"
CHANGED_TEMPLATE = "templates/embedded-core/policy/FAILURE.md.tmpl"
CHANGED_LEAF = ".ai-harness-FAILURE.md"
linux_only = unittest.skipUnless(sys.platform.startswith("linux"), "replacing files needs Linux openat2")


class FastPathFixture(InstallerFixtureMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.build_harness()
        self.build_target({AUTHORITY: "# Project rules\n\nLocal rules live here.\n"})

    def run_fast(self, apply: bool = False, **kwargs):
        kwargs.setdefault("project_local_authority", AUTHORITY)
        return fast.run(self.target_root, self.harness_root, apply=apply, **kwargs)

    def commit_target(self, message: str = "fast path result") -> None:
        _git(self.target_root, "add", "-A")
        _git(self.target_root, "commit", "-q", "-m", message)

    def publish_harness_change(self) -> None:
        path = self.harness_root / CHANGED_TEMPLATE
        path.write_text(path.read_text(encoding="utf-8") + "\nA newer harness line.\n", encoding="utf-8", newline="\n")
        _git(self.harness_root, "add", "--", CHANGED_TEMPLATE)
        _git(self.harness_root, "commit", "-q", "-m", "newer harness")

    def installed(self) -> None:
        output, status = self.run_fast(apply=True)
        self.assertEqual((output["result"], status), ("installed", 0), output)
        self.commit_target()

    def actions(self, output: dict) -> dict:
        return {entry["path"]: entry["action"] for entry in output["files"]}

    def snapshot(self) -> dict:
        return {
            str(path.relative_to(self.target_root)): path.read_bytes()
            for path in self.target_root.rglob("*") if path.is_file() and ".git" not in path.parts
        }


class FreshInstallTests(FastPathFixture):
    def test_preview_writes_nothing_and_plans_every_artifact(self) -> None:
        before = self.snapshot()
        output, status = self.run_fast()
        self.assertEqual((output["kind"], output["result"], status), ("fresh-install", "would-change", 0))
        self.assertEqual(set(self.actions(output)), BOTH_MANAGED_ARTIFACTS)
        self.assertEqual(set(self.actions(output).values()), {"add"})
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(output["writes_attempted"])

    def test_fresh_install_requires_the_project_local_authority(self) -> None:
        with self.assertRaises(fast.FastPathError):
            self.run_fast(project_local_authority=None)
        with self.assertRaises(fast.FastPathError):
            self.run_fast(project_local_authority="docs/missing.md")

    def test_apply_installs_with_records_and_rerun_is_current(self) -> None:
        output, status = self.run_fast(apply=True)
        self.assertEqual((output["result"], status), ("installed", 0))
        self.assertEqual(output["readiness"]["result"], "READY")
        record = json.loads((self.target_root / ".ai-harness-installation.json").read_text(encoding="utf-8"))
        self.assertEqual(record["lifecycle_baseline"]["mode"], "durable-core-only-installation-baseline")
        self.assertEqual(record["project_local_authority_path"], AUTHORITY)
        self.assertEqual(
            {b["procedure_path"] for b in record["policy_bindings"]["bindings"]}, {"PROJECT_RULES.md"}
        )
        self.assertFalse(record["automatic_upgrade_performed"])
        self.commit_target()
        output, status = self.run_fast()
        self.assertEqual((output["kind"], output["result"], status), ("update", "already-current", 0))

    def test_existing_target_file_blocks_and_is_never_overwritten(self) -> None:
        (self.target_root / "CLAUDE.md").write_text("# our own\n", encoding="utf-8", newline="\n")
        self.commit_target("target-owned CLAUDE.md")
        before = self.snapshot()
        output, status = self.run_fast(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertEqual(self.actions(output)["CLAUDE.md"], "blocked-occupied")
        self.assertEqual(self.snapshot(), before)

    def test_default_branch_and_dirty_worktree_block(self) -> None:
        _git(self.target_root, "checkout", "-q", DEFAULT_BRANCH)
        output, status = self.run_fast(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertTrue(any("default branch" in item for item in output["blockers"]))
        _git(self.target_root, "checkout", "-q", "-")
        (self.target_root / "scratch.txt").write_text("x\n", encoding="utf-8")
        output, status = self.run_fast(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertFalse((self.target_root / "PROJECT_RULES.md").exists())

    @requires_symlinks
    def test_symlink_at_a_planned_path_is_refused(self) -> None:
        (self.target_root / "AGENTS.md").symlink_to(self.target_root / "README.md")
        self.commit_target("symlink")
        output, status = self.run_fast(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertEqual(self.actions(output)["AGENTS.md"], "blocked-unsafe")

    def test_failed_readiness_rolls_back_every_created_file(self) -> None:
        before = self.snapshot()
        with mock.patch.object(installer, "run_readiness_check", return_value={"result": "NOT_READY"}):
            output, status = self.run_fast(apply=True)
        self.assertEqual((output["result"], status), ("rolled-back", 2))
        self.assertTrue(output["rollback_completed"])
        self.assertEqual(self.snapshot(), before)

    def test_cli_prints_text_and_json(self) -> None:
        import contextlib
        import io

        def cli(*extra: str) -> tuple:
            stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
            with mock.patch.object(sys, "stdout", stream), contextlib.redirect_stderr(io.StringIO()):
                status = fast.main([
                    "--target-root", str(self.target_root), "--harness-root", str(self.harness_root),
                    "--project-local-authority", AUTHORITY, *extra,
                ])
            return status, stream.buffer.getvalue().decode("utf-8")

        status, text = cli()
        self.assertEqual(status, 0)
        self.assertIn("Run again with --apply", text)
        status, text = cli("--json")
        self.assertEqual((status, json.loads(text)["mode"]), (0, fast.MODE))


@linux_only
class UpdateTests(FastPathFixture):
    def test_update_replaces_only_unchanged_files(self) -> None:
        self.installed()
        self.publish_harness_change()
        before = self.snapshot()
        output, status = self.run_fast()
        self.assertEqual((output["kind"], output["result"], status), ("update", "would-change", 0))
        actions = self.actions(output)
        self.assertEqual(actions[CHANGED_LEAF], "update")
        self.assertEqual(actions["AGENTS.md"], "current")
        self.assertEqual(self.snapshot(), before)
        output, status = self.run_fast(apply=True)
        self.assertEqual((output["result"], status), ("updated", 0))
        self.assertIn("A newer harness line.", (self.target_root / CHANGED_LEAF).read_text(encoding="utf-8"))
        self.commit_target()
        self.assertEqual(self.run_fast()[0]["result"], "already-current")

    def test_locally_modified_file_blocks_or_is_kept(self) -> None:
        self.installed()
        self.publish_harness_change()
        delivery = self.target_root / ".ai-harness-DELIVERY.md"
        modified = delivery.read_bytes() + b"\nProject-specific delivery addition.\n"
        delivery.write_bytes(modified)
        self.commit_target("local edit")
        before = self.snapshot()
        output, status = self.run_fast(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertEqual(self.actions(output)[".ai-harness-DELIVERY.md"], "blocked-modified")
        self.assertEqual(self.snapshot(), before)
        output, status = self.run_fast(apply=True, keep_modified=True)
        self.assertEqual((output["result"], status), ("updated", 0))
        self.assertEqual((self.target_root / ".ai-harness-DELIVERY.md").read_bytes(), modified)
        self.assertIn("A newer harness line.", (self.target_root / CHANGED_LEAF).read_text(encoding="utf-8"))
        self.commit_target()
        # The kept file stays "modified" on the next run; it is never silently adopted.
        self.assertEqual(self.actions(self.run_fast()[0])[".ai-harness-DELIVERY.md"], "blocked-modified")

    def test_crlf_only_difference_counts_as_unchanged(self) -> None:
        self.installed()
        self.publish_harness_change()
        path = self.target_root / CHANGED_LEAF
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        self.commit_target("windows line endings")
        output, status = self.run_fast(apply=True)
        self.assertEqual((output["result"], status), ("updated", 0))
        self.assertNotIn(b"\r\n", path.read_bytes())

    def test_failed_readiness_restores_replaced_files(self) -> None:
        self.installed()
        self.publish_harness_change()
        before = self.snapshot()
        with mock.patch.object(installer, "run_readiness_check", return_value={"result": "NOT_READY"}):
            output, status = self.run_fast(apply=True)
        self.assertEqual((output["result"], status), ("rolled-back", 2))
        self.assertTrue(output["rollback_completed"])
        self.assertEqual(self.snapshot(), before)

    def test_legacy_record_without_baseline_or_new_artifacts(self) -> None:
        """A target installed by an old version: no lifecycle_baseline, no
        policy_bindings, and one artifact that version did not have yet."""
        self.installed()
        record_path = self.target_root / ".ai-harness-installation.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        old_leaf = ".ai-harness-OBSERVABILITY.md"
        del record["lifecycle_baseline"], record["policy_bindings"]
        record["artifacts"] = [a for a in record["artifacts"] if a["target_path"] != old_leaf]
        record_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
        (self.target_root / old_leaf).unlink()
        self.commit_target("simulate an old installation")
        self.publish_harness_change()

        output, status = self.run_fast()
        self.assertEqual((output["kind"], output["result"], status), ("legacy-update", "would-change", 0))
        actions = self.actions(output)
        self.assertEqual(actions[old_leaf], "add")
        self.assertEqual(actions[CHANGED_LEAF], "update")
        self.assertGreater(output["previous"]["history_check"]["matched"], 0)
        self.assertEqual(output["previous"]["history_check"]["differed"], 0)
        output, status = self.run_fast(apply=True)
        self.assertEqual((output["result"], status), ("updated", 0))
        record = json.loads(record_path.read_text(encoding="utf-8"))
        self.assertIn("lifecycle_baseline", record)
        self.assertEqual(len(record["policy_bindings"]["bindings"]), len(installer.POLICY_BEARING_ROLES))

    def test_history_witness_accepts_untouched_file_when_record_digest_is_wrong(self) -> None:
        self.installed()
        record_path = self.target_root / ".ai-harness-installation.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        del record["lifecycle_baseline"]
        for entry in record["artifacts"]:
            if entry["target_path"] == CHANGED_LEAF:
                entry["sha256"] = hashlib.sha256(b"not what was installed").hexdigest()
        record_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
        self.commit_target("record digest drift")
        self.publish_harness_change()
        output, _status = self.run_fast()
        self.assertEqual(output["previous"]["history_check"]["differed"], 1)
        self.assertEqual(self.actions(output)[CHANGED_LEAF], "update")

    def test_record_for_another_repository_is_rejected(self) -> None:
        self.installed()
        record_path = self.target_root / ".ai-harness-installation.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["target_project"]["repository"] = "someone/else"
        record_path.write_text(json.dumps(record) + "\n", encoding="utf-8", newline="\n")
        self.commit_target("foreign record")
        with self.assertRaises(fast.FastPathError):
            self.run_fast()


if __name__ == "__main__":
    unittest.main()
