"""Focused synthetic tests for read-only lifecycle inspection."""
from __future__ import annotations

import hashlib
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import inspect_harness_lifecycle as lifecycle  # noqa: E402


def git(root: pathlib.Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


class LifecycleInspectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name); self.target = self.root / "target"; self.target.mkdir()
        git(self.target, "init", "-q"); git(self.target, "config", "user.email", "fixture@example.invalid"); git(self.target, "config", "user.name", "Fixture")
        git(self.target, "checkout", "-qb", "main"); git(self.target, "remote", "add", "origin", "https://example.invalid/example/target.git")
        (self.target / "seed").write_text("seed", encoding="utf-8"); git(self.target, "add", "seed"); git(self.target, "commit", "-qm", "seed")
        self.artifact = self.target / ".ai-harness-record.json"; self.artifact.write_text("installed", encoding="utf-8")
        git(self.target, "add", ".ai-harness-record.json"); git(self.target, "commit", "-qm", "installed")

    def report_path(self, mode: str = "embedded-harness-installation") -> pathlib.Path:
        raw = self.artifact.read_bytes(); data = {"mode": "embedded-harness-installation", "result": "installed", "writes_completed": True, "target_project": {"repository": "example/target"}, "planned_artifacts": [{"role": "installation-record", "target_path": ".ai-harness-record.json", "sha256": hashlib.sha256(raw).hexdigest()}]}
        if mode == "embedded-harness-update":
            data.update({
                "mode": mode,
                "result": "updated",
                "from_harness_source": {"repository": "example/harness", "version": "0.1.0", "commit": "a" * 40},
                "to_harness_source": {"repository": "example/harness", "version": "0.1.1", "commit": "b" * 40},
            })
        path = self.root / "report.json"; path.write_text(json.dumps(data), encoding="utf-8"); return path

    def test_healthy_recorded_artifact_is_read_only(self) -> None:
        result = lifecycle.inspect(self.target, self.report_path())
        self.assertEqual(result["result"], "healthy"); self.assertEqual(result["repair_plan"], []); self.assertFalse(result["writes_performed"])

    def test_successful_update_report_is_a_valid_next_refresh_baseline(self) -> None:
        result = lifecycle.inspect(self.target, self.report_path("embedded-harness-update"))
        self.assertEqual(result["result"], "healthy")
        self.assertEqual(result["source_installation_mode"], "embedded-harness-update")

    def test_incomplete_or_malformed_update_report_fails_closed(self) -> None:
        report = self.report_path("embedded-harness-update")
        data = json.loads(report.read_text(encoding="utf-8"))
        data["writes_completed"] = False
        report.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(lifecycle.LifecycleInputError): lifecycle.inspect(self.target, report)
        data["writes_completed"] = True; data["to_harness_source"]["commit"] = "short"
        report.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(lifecycle.LifecycleInputError): lifecycle.inspect(self.target, report)

    def test_digest_drift_has_plan_but_no_repair(self) -> None:
        report = self.report_path(); self.artifact.write_text("changed", encoding="utf-8")
        result = lifecycle.inspect(self.target, report)
        self.assertEqual(result["result"], "drifted"); self.assertEqual(result["issues"][0]["code"], "managed-artifact-digest-drift"); self.assertTrue(result["repair_plan"]); self.assertFalse(result["writes_performed"])

    def test_missing_artifact_is_drift(self) -> None:
        report = self.report_path(); self.artifact.unlink()
        result = lifecycle.inspect(self.target, report)
        self.assertEqual(result["issues"][0]["code"], "managed-artifact-missing")

    def test_wrong_origin_fails_closed(self) -> None:
        report = self.report_path(); git(self.target, "remote", "set-url", "origin", "https://example.invalid/other/target.git")
        with self.assertRaises(lifecycle.LifecycleInputError): lifecycle.inspect(self.target, report)

    def test_parent_symlink_is_drift_without_following_it(self) -> None:
        nested = self.target / "managed"; nested.mkdir()
        artifact = nested / "record"; artifact.write_text("installed", encoding="utf-8")
        git(self.target, "add", "managed/record"); git(self.target, "commit", "-qm", "nested artifact")
        report = {"mode": "python-profile-installation", "result": "installed", "writes_completed": True, "target_project": {"repository": "example/target"}, "planned_artifacts": [{"category": "artifact", "target_path": "managed/record", "sha256": hashlib.sha256(b"installed").hexdigest()}]}
        report_path = self.root / "nested-report.json"; report_path.write_text(json.dumps(report), encoding="utf-8")
        (self.target / "managed").rename(self.target / "moved"); (self.target / "managed").symlink_to(self.root)
        result = lifecycle.inspect(self.target, report_path)
        self.assertTrue(any(item["code"] == "managed-artifact-parent-unsafe" for item in result["issues"]))

    def test_supplied_report_records_which_baseline_was_used(self) -> None:
        result = lifecycle.inspect(self.target, self.report_path())
        self.assertEqual(result["baseline_source"], "supplied-report")
        self.assertEqual(result["self_asserted_artifacts"], [])


class RetainedBaselineInspectionTests(unittest.TestCase):
    """Inspection without a retained stdout report, using the durable
    baseline every successful operation leaves inside the target."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name); self.target = self.root / "target"; self.target.mkdir()
        git(self.target, "init", "-q")
        git(self.target, "config", "user.email", "fixture@example.invalid")
        git(self.target, "config", "user.name", "Fixture")
        git(self.target, "checkout", "-qb", "main")
        git(self.target, "remote", "add", "origin", "https://example.invalid/example/target.git")
        self.artifact = self.target / ".ai-harness-VALIDATION.md"
        self.artifact.write_text("validation policy\n", encoding="utf-8")
        self.record = self.target / ".ai-harness-installation.json"
        self.write_record(self.retained_artifacts())
        git(self.target, "add", "-A"); git(self.target, "commit", "-qm", "installed")

    def retained_artifacts(self) -> list:
        digest = hashlib.sha256(self.artifact.read_bytes()).hexdigest()
        return [{"role": "validation-policy", "target_path": ".ai-harness-VALIDATION.md", "sha256": digest}]

    def write_record(self, artifacts: list, *, baseline: bool = True, record_kind: str = "installation") -> None:
        document = {"schema_version": 1, "record": record_kind, "installation_scope": "core-only"}
        if baseline:
            document["lifecycle_baseline"] = {
                "schema_version": 1,
                "mode": "durable-core-only-installation-baseline",
                "result": "installed",
                "harness_source": {"repository": "example/harness", "version": "0.1.0", "commit": "a" * 40},
                "target_project": {"repository": "example/target"},
                "selected_agents": ["claude"],
                "artifacts": artifacts,
            }
        self.record.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def test_inspection_runs_with_neither_report_nor_harness_checkout(self) -> None:
        result = lifecycle.inspect(self.target)
        self.assertEqual(result["result"], "healthy")
        self.assertEqual(result["baseline_source"], "retained-installation-record")
        self.assertEqual(result["source_installation_mode"], "durable-core-only-installation-baseline")
        self.assertFalse(result["writes_performed"])

    def test_the_record_carrying_the_baseline_is_reported_as_self_asserted(self) -> None:
        """No file can contain its own hash, so this baseline covers every
        artifact except the record holding it. That gap must be named rather
        than left to read as a fully verified result."""
        result = lifecycle.inspect(self.target)
        self.assertEqual(result["self_asserted_artifacts"], [".ai-harness-installation.json"])
        self.assertNotIn(
            ".ai-harness-installation.json",
            [artifact["target_path"] for artifact in result["managed_artifacts"]],
        )

    def test_drift_is_still_caught_from_the_retained_baseline(self) -> None:
        self.artifact.write_text("locally edited\n", encoding="utf-8")
        result = lifecycle.inspect(self.target)
        self.assertEqual(result["result"], "drifted")
        self.assertTrue(any(item["code"] == "managed-artifact-digest-drift" for item in result["issues"]))

    def test_missing_artifact_is_still_caught_from_the_retained_baseline(self) -> None:
        self.artifact.unlink()
        result = lifecycle.inspect(self.target)
        self.assertTrue(any(item["code"] == "managed-artifact-missing" for item in result["issues"]))

    def test_wrong_origin_still_fails_closed(self) -> None:
        git(self.target, "remote", "set-url", "origin", "https://example.invalid/other/target.git")
        with self.assertRaises(lifecycle.LifecycleInputError):
            lifecycle.inspect(self.target)

    def test_absent_installation_record_asks_for_a_report(self) -> None:
        self.record.unlink()
        with self.assertRaisesRegex(lifecycle.LifecycleInputError, "installation-report"):
            lifecycle.inspect(self.target)

    def test_record_predating_the_durable_baseline_fails_closed(self) -> None:
        self.write_record(self.retained_artifacts(), baseline=False)
        with self.assertRaisesRegex(lifecycle.LifecycleInputError, "durable lifecycle baseline"):
            lifecycle.inspect(self.target)

    def test_document_that_is_not_an_installation_record_fails_closed(self) -> None:
        self.write_record(self.retained_artifacts(), record_kind="provenance")
        with self.assertRaises(lifecycle.LifecycleInputError):
            lifecycle.inspect(self.target)

    def test_symlinked_installation_record_is_not_followed(self) -> None:
        outside = self.root / "outside.json"
        outside.write_text(self.record.read_text(encoding="utf-8"), encoding="utf-8")
        self.record.unlink(); self.record.symlink_to(outside)
        with self.assertRaises(lifecycle.LifecycleInputError):
            lifecycle.inspect(self.target)

    def test_baseline_claiming_an_incomplete_installation_fails_closed(self) -> None:
        document = json.loads(self.record.read_text(encoding="utf-8"))
        document["lifecycle_baseline"]["result"] = "rolled-back"
        self.record.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaises(lifecycle.LifecycleInputError):
            lifecycle.inspect(self.target)

    def test_supplied_report_still_wins_when_both_are_available(self) -> None:
        raw = self.artifact.read_bytes()
        report = {
            "mode": "embedded-harness-installation", "result": "installed", "writes_completed": True,
            "target_project": {"repository": "example/target"},
            "planned_artifacts": [
                {"role": "validation-policy", "target_path": ".ai-harness-VALIDATION.md",
                 "sha256": hashlib.sha256(raw).hexdigest()},
                {"role": "installation-record", "target_path": ".ai-harness-installation.json",
                 "sha256": hashlib.sha256(self.record.read_bytes()).hexdigest()},
            ],
        }
        path = self.root / "report.json"; path.write_text(json.dumps(report), encoding="utf-8")
        result = lifecycle.inspect(self.target, path)
        self.assertEqual(result["baseline_source"], "supplied-report")
        # The supplied report covers the record too, so nothing is self-asserted.
        self.assertEqual(result["self_asserted_artifacts"], [])
        self.assertEqual(len(result["managed_artifacts"]), 2)


if __name__ == "__main__": unittest.main()
