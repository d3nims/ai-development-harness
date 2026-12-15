"""Focused regressions for the Core-only in-place update lifecycle.

Every test operates on isolated synthetic temporary Git repositories built
by the installer's own fixture. No test touches a real target project and
none performs network access.
"""
from __future__ import annotations

import copy
import json
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import install_embedded_harness as installer  # noqa: E402
import attest_embedded_harness_baseline as attester  # noqa: E402
import evaluate_target_project_pilot as pilot_evaluator  # noqa: E402
import execute_target_project_pilot as pilot_executor  # noqa: E402
import inspect_harness_lifecycle as lifecycle  # noqa: E402
import plan_core_only_adaptation as core_planner  # noqa: E402
import plan_target_project_bootstrap_adoption as bootstrap_planner  # noqa: E402
import update_embedded_harness as updater  # noqa: E402

from tests.test_install_embedded_harness import ApplyAndRollbackTests  # noqa: E402

UPDATED_LEAF = ".ai-harness-FAILURE.md"


def _json_example(name: str) -> dict:
    return json.loads((ROOT / "examples" / name).read_text(encoding="utf-8"))


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


class UpdateFixture(unittest.TestCase):
    """Install the harness, commit it, then publish a newer harness version."""

    def setUp(self) -> None:
        self.fixture = ApplyAndRollbackTests("test_successful_apply_makes_the_target_ready")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.paths = self.fixture.build_all()
        report = self.fixture.run_installer(self.paths, apply_mode=True)
        self.assertEqual(report["result"], "installed")
        self.report_path = self.fixture.base / "installation-report.json"
        self.report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        # The normal post-install state: the target has committed the harness.
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "adopt harness")

    def publish_new_harness_version(self) -> None:
        """Commit a real content change in the harness and repin the chain."""
        template = self.fixture.harness_root / "templates/embedded-core/policy/FAILURE.md.tmpl"
        template.write_text(template.read_text(encoding="utf-8") + "\n두 번째 버전 문단입니다.\n", encoding="utf-8")
        _git(self.fixture.harness_root, "add", "-A")
        _git(self.fixture.harness_root, "commit", "-q", "-m", "harness v2")
        self.paths = self.fixture.build_documents(
            _git(self.fixture.harness_root, "rev-parse", "HEAD").strip(),
            _git(self.fixture.target_root, "rev-parse", "HEAD").strip(),
        )

    def run_update(self, apply: bool = False, report_path: pathlib.Path | None = None):
        return updater.update(
            self.fixture.harness_root, self.fixture.target_root, self.paths["adaptation"],
            self.paths["bootstrap"], self.paths["pilot"], self.paths["request"],
            report_path or self.report_path, apply,
        )

    # -- observation ---------------------------------------------------------

    def snapshot(self) -> dict:
        return {
            path.name: path.read_bytes()
            for path in sorted(self.fixture.target_root.iterdir())
            if path.is_file() and not path.is_symlink()
        }

    def staging_leftovers(self) -> list:
        return sorted(
            path.name for path in self.fixture.target_root.iterdir()
            if path.name.startswith(updater.STAGING_LEAF_PREFIX)
        )

    def rewrite_previous_report(self, mutate) -> pathlib.Path:
        document = json.loads(self.report_path.read_text(encoding="utf-8"))
        mutate(document)
        path = self.fixture.base / "mutated-report.json"
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        return path


class LegacyBaselineAttestationTests(UpdateFixture):
    """Retained installation records can recover provenance without stdout."""

    def _legacy_attestation(self) -> dict:
        record = self.fixture.target_root / ".ai-harness-installation.json"
        document = json.loads(record.read_text(encoding="utf-8"))
        document.pop("lifecycle_baseline", None)
        record.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _git(self.fixture.target_root, "add", ".ai-harness-installation.json")
        _git(self.fixture.target_root, "commit", "-q", "-m", "legacy retained installation record")
        return attester.attest(self.fixture.harness_root, self.fixture.target_root)

    def test_legacy_retained_evidence_attests_and_inspects(self) -> None:
        report = self._legacy_attestation()
        self.assertEqual(report["mode"], attester.MODE)
        self.assertEqual(len(report["planned_artifacts"]), 19)
        path = self.fixture.base / "attestation.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        self.assertEqual(lifecycle.inspect(self.fixture.target_root, path)["result"], "healthy")

    def test_modified_or_missing_retained_artifact_fails_closed(self) -> None:
        self._legacy_attestation()
        (self.fixture.target_root / ".ai-harness-FAILURE.md").write_text("modified", encoding="utf-8")
        with self.assertRaises(attester.BaselineAttestationError):
            attester.attest(self.fixture.harness_root, self.fixture.target_root)

    def test_wrong_origin_or_unverifiable_commit_fails_closed(self) -> None:
        self._legacy_attestation()
        _git(self.fixture.target_root, "remote", "set-url", "origin", "https://example.invalid/other.git")
        with self.assertRaises(attester.BaselineAttestationError):
            attester.attest(self.fixture.harness_root, self.fixture.target_root)

    def test_symlink_or_hardlinked_installation_record_fails_closed(self) -> None:
        record = self.fixture.target_root / ".ai-harness-installation.json"
        raw = record.read_bytes(); record.unlink(); record.symlink_to(self.fixture.base / "outside-record")
        (self.fixture.base / "outside-record").write_bytes(raw)
        _git(self.fixture.target_root, "add", ".ai-harness-installation.json")
        _git(self.fixture.target_root, "commit", "-q", "-m", "unsafe record")
        with self.assertRaises(attester.BaselineAttestationError):
            attester.attest(self.fixture.harness_root, self.fixture.target_root)


class UpdatePlanningTests(UpdateFixture):
    def test_same_harness_version_is_already_current(self) -> None:
        before = self.snapshot()
        output, status = self.run_update()
        self.assertEqual((output["result"], status), ("already-current", 0))
        self.assertFalse(output["writes_attempted"])
        self.assertEqual(self.snapshot(), before)

    def test_new_version_preview_plans_without_writing(self) -> None:
        self.publish_new_harness_version()
        before = self.snapshot()
        output, status = self.run_update()
        self.assertEqual((output["result"], status), ("update-planned", 0))
        self.assertFalse(output["writes_attempted"])
        self.assertFalse(output["writes_completed"])
        self.assertTrue(output["dry_run"])
        updatable = [e["target_path"] for e in output["artifacts"] if e["classification"] == "updatable"]
        self.assertIn(UPDATED_LEAF, updatable)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.staging_leftovers(), [])

    def test_preview_reports_both_digests_for_each_artifact(self) -> None:
        self.publish_new_harness_version()
        output, _ = self.run_update()
        entry = next(e for e in output["artifacts"] if e["target_path"] == UPDATED_LEAF)
        self.assertEqual(entry["classification"], "updatable")
        self.assertNotEqual(entry["installed_sha256"], entry["planned_sha256"])
        current = installer.sha256_hex((self.fixture.target_root / UPDATED_LEAF).read_bytes())
        self.assertEqual(entry["installed_sha256"], current)

    def test_harness_provenance_is_recorded_from_and_to(self) -> None:
        self.publish_new_harness_version()
        output, _ = self.run_update()
        self.assertNotEqual(output["from_harness_source"]["commit"], output["to_harness_source"]["commit"])


class UpdateApplyTests(UpdateFixture):
    def _refresh_plan_and_bootstrap(self, report_path: pathlib.Path, harness_source: dict, name: str) -> tuple[dict, dict]:
        """Create the real Core-only refresh-plan -> bootstrap segment.

        The updater's synthetic fixture already owns the actual target bytes;
        this helper deliberately constructs only the read-only planner inputs
        from its retained completed report and lifecycle observation.
        """
        report = json.loads(report_path.read_text(encoding="utf-8"))
        source_plan = json.loads(self.paths["adaptation"].read_text(encoding="utf-8"))
        artifacts = report["planned_artifacts"]
        manifest = _json_example("target-project-core-only-adaptation.example.json")
        snapshot = _json_example("target-project-inspection.example.json")
        manifest["harness_source"] = copy.deepcopy(harness_source)
        manifest["target_project"] = {
            key: report["target_project"][key] for key in ("repository", "default_branch", "project_kind")
        }
        manifest["managed_paths"] = [entry["target_path"] for entry in artifacts]
        manifest["protected_resources"] = []
        # Update reports intentionally use the installation request's lean
        # target identity; the adaptation source plan retains the observed
        # commit required by the read-only planner input schema.
        snapshot["target_project"] = copy.deepcopy(source_plan["target_project"])
        snapshot["inspection_evidence"] = list(manifest["inspection_evidence"])
        snapshot["observed_paths"] = list(manifest["managed_paths"])

        lifecycle_output = lifecycle.inspect(self.fixture.target_root, report_path)
        manifest_path = self.fixture.base / f"{name}-manifest.json"
        snapshot_path = self.fixture.base / f"{name}-snapshot.json"
        lifecycle_path = self.fixture.base / f"{name}-lifecycle.json"
        for path, document in ((manifest_path, manifest), (snapshot_path, snapshot), (lifecycle_path, lifecycle_output)):
            path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        adaptation = core_planner.generate_plan(manifest_path, snapshot_path, report_path, lifecycle_path)
        self.assertFalse(adaptation["blocked"])
        self.assertEqual(adaptation["planned_actions"], [])

        adaptation_path = self.fixture.base / f"{name}-adaptation.json"
        adaptation_path.write_text(json.dumps(adaptation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        assurance = _json_example("project-adoption-assurance.example.json")
        assurance["target_project"] = copy.deepcopy(snapshot["target_project"])
        assurance["source"]["adaptation_plan_sha256"] = bootstrap_planner.sha256_hex(
            bootstrap_planner.canonical_json_bytes(adaptation)
        )
        assurance_path = self.fixture.base / f"{name}-assurance.json"
        assurance_path.write_text(json.dumps(assurance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        bootstrap = bootstrap_planner.generate_plan(adaptation_path, assurance_path)
        self.assertEqual(bootstrap["source_plan_mode"], "core-only")
        return adaptation, bootstrap

    def test_apply_replaces_only_the_changed_artifacts(self) -> None:
        self.publish_new_harness_version()
        preview, _ = self.run_update()
        updatable = {
            e["target_path"] for e in preview["artifacts"] if e["classification"] == "updatable"
        }
        unchanged = {
            e["target_path"] for e in preview["artifacts"] if e["classification"] == "already-current"
        }
        self.assertTrue(updatable)
        self.assertTrue(unchanged)
        before = self.snapshot()

        output, status = self.run_update(apply=True)
        self.assertEqual((output["result"], status), ("updated", 0))
        self.assertTrue(output["writes_completed"])
        self.assertFalse(output["rollback_attempted"])

        after = self.snapshot()
        for leaf in updatable:
            self.assertNotEqual(after[leaf], before[leaf], leaf)
        for leaf in unchanged:
            self.assertEqual(after[leaf], before[leaf], leaf)

    def test_apply_writes_the_exact_planned_content(self) -> None:
        self.publish_new_harness_version()
        output, _ = self.run_update(apply=True)
        self.assertEqual(output["result"], "updated")
        planned = {a["target_path"]: a["sha256"] for a in output["planned_artifacts"]}
        for leaf, digest in planned.items():
            actual = installer.sha256_hex((self.fixture.target_root / leaf).read_bytes())
            self.assertEqual(actual, digest, leaf)

    def test_apply_keeps_the_target_ready(self) -> None:
        self.publish_new_harness_version()
        output, _ = self.run_update(apply=True)
        self.assertEqual(output["readiness"], {"result": "READY", "claude_ready": True, "codex_ready": True})

    def test_apply_leaves_no_staging_file_behind(self) -> None:
        self.publish_new_harness_version()
        self.run_update(apply=True)
        self.assertEqual(self.staging_leftovers(), [])

    def test_apply_makes_no_target_commit(self) -> None:
        self.publish_new_harness_version()
        commits_before = _git(self.fixture.target_root, "rev-list", "--count", "HEAD").strip()
        head_before = _git(self.fixture.target_root, "rev-parse", "HEAD").strip()
        self.run_update(apply=True)
        self.assertEqual(_git(self.fixture.target_root, "rev-list", "--count", "HEAD").strip(), commits_before)
        self.assertEqual(_git(self.fixture.target_root, "rev-parse", "HEAD").strip(), head_before)
        self.assertEqual(_git(self.fixture.target_root, "diff", "--cached", "--name-only").strip(), "")

    def test_update_is_idempotent_when_its_own_report_is_retained(self) -> None:
        """The update output is the new installed record.

        Re-running the same update against the same harness version, using
        the previous run's own output as the retained record, must find
        nothing left to do. This is the operationally correct flow: an
        update report supersedes the installation report it was derived
        from.
        """
        self.publish_new_harness_version()
        first, _ = self.run_update(apply=True)
        self.assertEqual(first["result"], "updated")

        retained = self.fixture.base / "update-report.json"
        retained.write_text(json.dumps(first, ensure_ascii=False, indent=2), encoding="utf-8")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "adopt harness v2")

        output, status = self.run_update(apply=True, report_path=retained)
        self.assertEqual((output["result"], status), ("already-current", 0))
        self.assertFalse(output["writes_attempted"])

    def test_a_retained_update_report_is_accepted_as_the_previous_record(self) -> None:
        self.publish_new_harness_version()
        first, _ = self.run_update(apply=True)
        retained = self.fixture.base / "update-report.json"
        retained.write_text(json.dumps(first, ensure_ascii=False, indent=2), encoding="utf-8")
        _, installed = updater._load_previous_report(retained)
        for artifact in first["planned_artifacts"]:
            self.assertEqual(installed[artifact["target_path"]], artifact["sha256"])

    def test_second_update_uses_the_first_update_provenance_as_its_source(self) -> None:
        self.publish_new_harness_version()
        first, _ = self.run_update(apply=True)
        retained = self.fixture.base / "update-report.json"
        retained.write_text(json.dumps(first, ensure_ascii=False, indent=2), encoding="utf-8")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "adopt harness v2")

        self.publish_new_harness_version()
        second, status = self.run_update(apply=True, report_path=retained)
        self.assertEqual((second["result"], status), ("updated", 0))
        self.assertEqual(second["from_harness_source"], first["to_harness_source"])

    def test_completed_update_report_drives_the_next_refresh_planner_and_bootstrap_chain(self) -> None:
        """A -> B -> C uses B's update report, never the obsolete A report."""
        self.publish_new_harness_version()
        first, status = self.run_update(apply=True)
        self.assertEqual((first["result"], status), ("updated", 0))
        retained = self.fixture.base / "b-update-report.json"
        retained.write_text(json.dumps(first, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "adopt harness B")

        # B -> B is an inspectable, safe no-op with B's own completed report.
        same_version, same_status = self.run_update(apply=True, report_path=retained)
        self.assertEqual((same_version["result"], same_status), ("already-current", 0))

        self.publish_new_harness_version()
        c_source = json.loads(self.paths["adaptation"].read_text(encoding="utf-8"))["harness_source"]
        adaptation, _ = self._refresh_plan_and_bootstrap(retained, c_source, "b-to-c")
        self.assertEqual(
            adaptation["refresh_baseline"]["installation_report_sha256"],
            core_planner.sha256_hex(core_planner.canonical_json_bytes(first)),
        )

        # The actual B -> C updater also consumes B's report as its baseline.
        second, second_status = self.run_update(apply=True, report_path=retained)
        self.assertEqual((second["result"], second_status), ("updated", 0))
        self.assertEqual(second["from_harness_source"], first["to_harness_source"])

    def test_b_update_report_drift_and_broken_provenance_block_c_refresh(self) -> None:
        """No variant of a damaged B baseline may authorize B -> C."""
        self.publish_new_harness_version()
        b_report, status = self.run_update(apply=True)
        self.assertEqual((b_report["result"], status), ("updated", 0))
        retained = self.fixture.base / "b-update-report.json"
        retained.write_text(json.dumps(b_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "adopt harness B")

        # Actual local-byte drift is observable and therefore not a healthy
        # next-refresh baseline.
        original = (self.fixture.target_root / UPDATED_LEAF).read_bytes()
        (self.fixture.target_root / UPDATED_LEAF).write_text("target drift\n", encoding="utf-8")
        drift = lifecycle.inspect(self.fixture.target_root, retained)
        self.assertEqual(drift["result"], "drifted")
        self.assertTrue(any(item["code"] == "managed-artifact-digest-drift" for item in drift["issues"]))
        with self.assertRaises(core_planner.PlannerInputError):
            self._refresh_plan_and_bootstrap(retained, b_report["to_harness_source"], "drifted-b-to-c")
        (self.fixture.target_root / UPDATED_LEAF).write_bytes(original)

        # A report that does not record completed writes is not authoritative.
        broken = copy.deepcopy(b_report)
        broken["writes_completed"] = False
        retained.write_text(json.dumps(broken, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        with self.assertRaises(lifecycle.LifecycleInputError):
            lifecycle.inspect(self.fixture.target_root, retained)

        # Even a syntactically completed report fails closed if it claims a
        # digest different from the real B artifact bytes.
        mismatch = copy.deepcopy(b_report)
        mismatch["planned_artifacts"][0]["sha256"] = "f" * 64
        retained.write_text(json.dumps(mismatch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        digest_drift = lifecycle.inspect(self.fixture.target_root, retained)
        self.assertEqual(digest_drift["result"], "drifted")
        self.assertTrue(any(item["code"] == "managed-artifact-digest-drift" for item in digest_drift["issues"]))

    def test_full_synthetic_legacy_refresh_pilot_and_update_lifecycle(self) -> None:
        """Exercise the shared A -> B -> C lifecycle without widening ownership.

        This is intentionally synthetic, but each transition uses the same
        public planner, executor, evaluator, installer-request validator, and
        updater entry points used by the individual lifecycle stages.
        """
        # Legacy A has retained records but no saved stdout baseline.
        record = self.fixture.target_root / ".ai-harness-installation.json"
        legacy_record = json.loads(record.read_text(encoding="utf-8"))
        legacy_record.pop("lifecycle_baseline", None)
        record.write_text(json.dumps(legacy_record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _git(self.fixture.target_root, "add", ".ai-harness-installation.json")
        _git(self.fixture.target_root, "commit", "-q", "-m", "legacy A retained evidence")
        attestation = attester.attest(self.fixture.harness_root, self.fixture.target_root)
        attestation_path = self.fixture.base / "a-attestation.json"
        attestation_path.write_text(json.dumps(attestation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.assertEqual(lifecycle.inspect(self.fixture.target_root, attestation_path)["result"], "healthy")

        # A -> B uses the reconstructed baseline; B becomes durable and can
        # immediately drive both inspection and an already-current no-op.
        self.publish_new_harness_version()
        preview, preview_status = self.run_update(report_path=attestation_path)
        self.assertEqual((preview["result"], preview_status), ("update-planned", 0))
        b_report, b_status = self.run_update(apply=True, report_path=attestation_path)
        self.assertEqual((b_report["result"], b_status), ("updated", 0))
        b_path = self.fixture.base / "b-update.json"
        b_path.write_text(json.dumps(b_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "adopt harness B")
        self.assertEqual(lifecycle.inspect(self.fixture.target_root, b_path)["result"], "healthy")
        current, current_status = self.run_update(apply=True, report_path=b_path)
        self.assertEqual((current["result"], current_status), ("already-current", 0))

        # The B -> C planner produces a bootstrap plan whose target-owned
        # exact-file Pilot scope is distinct from harness artifact ownership.
        self.publish_new_harness_version()
        c_source = json.loads(self.paths["adaptation"].read_text(encoding="utf-8"))["harness_source"]
        adaptation, bootstrap = self._refresh_plan_and_bootstrap(b_path, c_source, "b-to-c-e2e")
        managed_paths = set(adaptation["managed_paths"])
        pilot_paths = set(bootstrap["pilot_write_paths"])
        self.assertEqual(len(b_report["planned_artifacts"]), 19)
        self.assertTrue(pilot_paths)
        self.assertFalse(managed_paths & pilot_paths)
        self.assertTrue(all(not path.endswith("/") for path in pilot_paths))

        bootstrap_path = self.fixture.base / "b-to-c-e2e-bootstrap.json"
        bootstrap_path.write_text(json.dumps(bootstrap, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        checked_bootstrap = pilot_evaluator.validate_bootstrap_plan(bootstrap)
        bootstrap_digest = pilot_evaluator.sha256_hex(pilot_evaluator.canonical_json_bytes(bootstrap))
        writes = [
            {"role": role, "target_path": path, "content": f"# {role}\n\nsynthetic Pilot evidence\n"}
            for role, path in zip(checked_bootstrap["required_roles"], checked_bootstrap["pilot_write_paths"])
        ]
        declared = [
            {"stage": stage, "status": "passed", "evidence": f"synthetic target declaration for {stage}"}
            for stage in checked_bootstrap["required_stages"]
            if stage not in pilot_executor.SELF_OBSERVED_STAGES
        ]
        pilot_plan = {
            "$schema": pilot_executor.PILOT_PLAN_SCHEMA_REF,
            "schema_version": 1,
            "mode": "target-project-pilot-plan",
            "operation": "pilot-plan",
            "source": {"bootstrap_adoption_plan_sha256": bootstrap_digest},
            "target_project": bootstrap["target_project"],
            "pilot_id": "legacy-refresh-e2e",
            "task_branch": "agent/legacy-refresh-e2e-pilot",
            "commit_message": "synthetic lifecycle Pilot",
            "artifact_writes": writes,
            "declared_stage_evidence": declared,
            "diff_review": {"status": "approved", "evidence": "synthetic diff approval"},
            "human_approval": {"status": "approved", "evidence": "synthetic owner approval"},
            "rollback_evidence": {"status": "not-required", "evidence": "not required by selected assurance"},
            "production_verification": {"status": "not-required", "evidence": "not required by selected assurance"},
            "owner": "target-project",
        }
        pilot_path = self.fixture.base / "b-to-c-e2e-pilot-plan.json"
        pilot_path.write_text(json.dumps(pilot_plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pilot_preview, pilot_preview_status = pilot_executor.execute(
            bootstrap_path, self.fixture.target_root, pilot_path, apply=False
        )
        self.assertEqual((pilot_preview["result"], pilot_preview_status), ("pilot-planned", 0))
        update_branch = _git(self.fixture.target_root, "branch", "--show-current").strip()
        pilot_apply, pilot_status = pilot_executor.execute(bootstrap_path, self.fixture.target_root, pilot_path, apply=True)
        self.assertEqual((pilot_apply["result"], pilot_status), ("pilot-performed", 0))
        pilot_record_path = self.fixture.base / "b-to-c-e2e-pilot-record.json"
        pilot_record_path.write_text(json.dumps(pilot_apply["pilot_record"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pilot_evaluation = pilot_evaluator.generate_evaluation(bootstrap_path, pilot_record_path)
        self.assertEqual((pilot_evaluation["decision"], pilot_evaluation["conflicts"]), ("accepted", []))

        # The evaluated Pilot feeds a syntactically bound installation request;
        # it authorises no existing-harness overwrite in this refresh test.
        request = json.loads(self.paths["request"].read_text(encoding="utf-8"))
        request["source"] = {
            "adaptation_plan_sha256": installer.sha256_hex(installer.canonical_json_bytes(adaptation)),
            "bootstrap_adoption_plan_sha256": bootstrap_digest,
            "pilot_evaluation_sha256": pilot_evaluator.sha256_hex(pilot_evaluator.canonical_json_bytes(pilot_evaluation)),
        }
        request["harness_source"] = c_source
        request["expected_target_base_commit"] = pilot_apply["pilot_record"]["result_commit"]
        self.assertEqual(installer.validate_installation_request("e2e-installation-request", request)["harness_source"], c_source)

        # Return to the approved update branch, apply C from B's durable
        # report, then prove the C baseline is healthy and idempotent.
        _git(self.fixture.target_root, "checkout", "-q", update_branch)
        c_preview, c_preview_status = self.run_update(report_path=b_path)
        self.assertEqual((c_preview["result"], c_preview_status), ("update-planned", 0))
        c_report, c_status = self.run_update(apply=True, report_path=b_path)
        self.assertEqual((c_report["result"], c_status), ("updated", 0))
        c_path = self.fixture.base / "c-update.json"
        c_path.write_text(json.dumps(c_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "adopt harness C")
        c_inspection = lifecycle.inspect(self.fixture.target_root, c_path)
        self.assertEqual(c_inspection["result"], "healthy", c_inspection)
        c_current, c_current_status = self.run_update(apply=True, report_path=c_path)
        self.assertEqual((c_current["result"], c_current_status), ("already-current", 0))


class UpdateBlockingTests(UpdateFixture):
    def _assert_blocked_without_writing(self, expected_code: str) -> None:
        before = self.snapshot()
        output, status = self.run_update(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertFalse(output["writes_attempted"])
        self.assertIn(expected_code, {c["code"] for c in output["conflicts"]})
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.staging_leftovers(), [])

    def test_locally_modified_artifact_is_never_overwritten(self) -> None:
        """The single most important property of this lifecycle stage."""
        self.publish_new_harness_version()
        customized = "target project가 직접 고친 내용입니다\n".encode("utf-8")
        (self.fixture.target_root / UPDATED_LEAF).write_bytes(customized)
        self._assert_blocked_without_writing("update-artifact-locally-modified")
        self.assertEqual((self.fixture.target_root / UPDATED_LEAF).read_bytes(), customized)

    def test_missing_artifact_blocks_and_defers_to_repair(self) -> None:
        self.publish_new_harness_version()
        (self.fixture.target_root / UPDATED_LEAF).unlink()
        before = self.snapshot()
        output, status = self.run_update(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertIn("update-artifact-missing", {c["code"] for c in output["conflicts"]})
        self.assertFalse((self.fixture.target_root / UPDATED_LEAF).exists())
        self.assertEqual(self.snapshot(), before)

    def test_symlinked_artifact_is_blocked_and_never_followed(self) -> None:
        self.publish_new_harness_version()
        outside = self.fixture.base / "outside-the-target.md"
        outside.write_bytes("target root 밖의 파일\n".encode("utf-8"))
        artifact = self.fixture.target_root / UPDATED_LEAF
        artifact.unlink()
        artifact.symlink_to(outside)
        output, status = self.run_update(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertIn("update-artifact-unsafe", {c["code"] for c in output["conflicts"]})
        self.assertFalse(output["writes_attempted"])
        self.assertEqual(outside.read_bytes(), "target root 밖의 파일\n".encode("utf-8"))

    def test_hard_linked_artifact_is_blocked(self) -> None:
        self.publish_new_harness_version()
        (self.fixture.target_root / "extra-hard-link.md").hardlink_to(
            self.fixture.target_root / UPDATED_LEAF
        )
        output, status = self.run_update(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertIn("update-artifact-unsafe", {c["code"] for c in output["conflicts"]})
        self.assertFalse(output["writes_attempted"])

    def test_artifact_added_by_the_newer_version_is_blocked(self) -> None:
        """v1 replaces in place only; an artifact absent from the previous
        installation record is not something update may create."""
        self.publish_new_harness_version()
        report_path = self.rewrite_previous_report(
            lambda document: document.__setitem__(
                "planned_artifacts",
                [a for a in document["planned_artifacts"] if a["target_path"] != UPDATED_LEAF],
            )
        )
        before = self.snapshot()
        output, status = self.run_update(apply=True, report_path=report_path)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertIn("update-artifact-added", {c["code"] for c in output["conflicts"]})
        self.assertEqual(self.snapshot(), before)

    def test_artifact_removed_by_the_newer_version_is_blocked(self) -> None:
        self.publish_new_harness_version()
        report_path = self.rewrite_previous_report(
            lambda document: document["planned_artifacts"].append(
                {"role": "failure-policy", "target_path": ".ai-harness-RETIRED.md", "sha256": "a" * 64}
            )
        )
        before = self.snapshot()
        output, status = self.run_update(apply=True, report_path=report_path)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertIn("update-artifact-removed", {c["code"] for c in output["conflicts"]})
        self.assertEqual(self.snapshot(), before)

    def test_dirty_target_worktree_blocks_apply(self) -> None:
        self.publish_new_harness_version()
        (self.fixture.target_root / "unrelated-user-change.md").write_text("작업 중\n", encoding="utf-8")
        before = self.snapshot()
        output, status = self.run_update(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertIn("target-worktree-dirty", {c["code"] for c in output["conflicts"]})
        self.assertFalse(output["target_worktree_clean"])
        self.assertFalse(output["writes_attempted"])
        self.assertEqual(self.snapshot(), before)

    def test_dirty_target_worktree_still_allows_preview(self) -> None:
        self.publish_new_harness_version()
        (self.fixture.target_root / "unrelated-user-change.md").write_text("작업 중\n", encoding="utf-8")
        output, status = self.run_update()
        self.assertEqual((output["result"], status), ("update-planned", 0))
        self.assertFalse(output["writes_attempted"])


class UpdateRollbackTests(UpdateFixture):
    def test_post_update_readiness_failure_restores_previous_content(self) -> None:
        self.publish_new_harness_version()
        before = self.snapshot()
        with mock.patch.object(
            installer, "run_readiness_check",
            return_value={"result": "NOT_READY", "claude_ready": False, "codex_ready": False},
        ):
            output, status = self.run_update(apply=True)
        self.assertEqual((output["result"], status), ("rolled-back", 2))
        self.assertTrue(output["rollback_attempted"])
        self.assertTrue(output["rollback_completed"])
        self.assertFalse(output["writes_completed"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.staging_leftovers(), [])

    def test_falsely_ready_unselected_agent_restores_previous_content(self) -> None:
        self.fixture.doCleanups()
        self.fixture = ApplyAndRollbackTests("test_successful_apply_makes_the_target_ready")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.paths = self.fixture.build_all(selected_agents=["claude"])
        report = self.fixture.run_installer(self.paths, apply_mode=True)
        self.assertEqual(report["result"], "installed")
        self.report_path = self.fixture.base / "installation-report.json"
        self.report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "adopt harness")

        template = self.fixture.harness_root / "templates/embedded-core/policy/FAILURE.md.tmpl"
        template.write_text(template.read_text(encoding="utf-8") + "\nv2\n", encoding="utf-8")
        _git(self.fixture.harness_root, "add", "-A")
        _git(self.fixture.harness_root, "commit", "-q", "-m", "harness v2")
        self.paths = self.fixture.build_documents(
            _git(self.fixture.harness_root, "rev-parse", "HEAD").strip(),
            _git(self.fixture.target_root, "rev-parse", "HEAD").strip(),
            selected_agents=["claude"],
        )
        before = self.snapshot()
        with mock.patch.object(
            installer, "run_readiness_check",
            return_value={"result": "READY", "claude_ready": True, "codex_ready": True},
        ):
            output, status = self.run_update(apply=True)
        self.assertEqual((output["result"], status), ("rolled-back", 2))
        self.assertTrue(output["rollback_completed"])
        self.assertEqual(self.snapshot(), before)

    def test_incomplete_rollback_is_reported_truthfully(self) -> None:
        self.publish_new_harness_version()
        with mock.patch.object(
            installer, "run_readiness_check",
            return_value={"result": "NOT_READY", "claude_ready": False, "codex_ready": False},
        ):
            with mock.patch.object(
                updater, "_restore_previous_content",
                return_value=(False, ["injected restore failure"]),
            ):
                with self.assertRaises(updater.UpdateRollbackError) as caught:
                    self.run_update(apply=True)
        report = caught.exception.report
        self.assertEqual(report["result"], "rolled-back")
        self.assertTrue(report["rollback_attempted"])
        self.assertFalse(report["rollback_completed"])
        self.assertFalse(report["writes_completed"])


class UpdateInputContractTests(UpdateFixture):
    def test_refresh_plan_must_bind_the_exact_retained_report(self) -> None:
        """A refresh planner result cannot be replayed with another baseline."""
        self.publish_new_harness_version()
        plan = json.loads(self.paths["adaptation"].read_text(encoding="utf-8"))
        plan["refresh_baseline"] = {
            "installation_report_sha256": "0" * 64,
            "previous_harness_source": self.fixture.run_installer(self.paths, apply_mode=False)["harness_source"],
            "artifact_count": 19,
            "retained_target_paths": list(plan["managed_paths"]),
            "added_target_paths": [],
        }
        self.paths["adaptation"].write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        previous, installed = updater._load_previous_report(self.report_path)
        with self.assertRaisesRegex(updater.UpdateError, "does not bind"):
            updater._verify_refresh_plan_binding(self.paths["adaptation"], previous, installed)

    def test_refresh_plan_cannot_mutate_a_retained_path_by_overlap(self) -> None:
        """The conflict bypass accepts the report's exact path set only."""
        self.publish_new_harness_version()
        plan = json.loads(self.paths["adaptation"].read_text(encoding="utf-8"))
        previous, installed = updater._load_previous_report(self.report_path)
        plan["refresh_baseline"] = {
            "installation_report_sha256": installer.sha256_hex(installer.canonical_json_bytes(previous)),
            "previous_harness_source": previous["harness_source"],
            "artifact_count": len(installed),
            "retained_target_paths": sorted(installed),
            "added_target_paths": [],
        }
        plan["managed_paths"] = [
            "AGENTS.md/child" if path == "AGENTS.md" else path
            for path in plan["managed_paths"]
        ]
        self.paths["adaptation"].write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(updater.UpdateError, "exact retained artifact path set"):
            updater._verify_refresh_plan_binding(self.paths["adaptation"], previous, installed)

    def test_replayed_artifact_path_overlap_never_bypasses_conflicts(self) -> None:
        with self.assertRaisesRegex(updater.UpdateError, "exact retained artifact path set"):
            updater._verify_replayed_refresh_paths(
                [{"target_path": "AGENTS.md/child"}], {"AGENTS.md": "a" * 64}
            )

    def test_previous_report_must_record_a_completed_installation(self) -> None:
        self.publish_new_harness_version()
        report_path = self.rewrite_previous_report(
            lambda document: document.update({"result": "planned", "writes_completed": False})
        )
        with self.assertRaisesRegex(updater.UpdateError, "completed installation"):
            self.run_update(report_path=report_path)

    def test_previous_report_mode_must_be_supported(self) -> None:
        self.publish_new_harness_version()
        report_path = self.rewrite_previous_report(
            lambda document: document.update({"mode": "python-profile-installation"})
        )
        with self.assertRaisesRegex(updater.UpdateError, "installation, update, or baseline attestation report"):
            self.run_update(report_path=report_path)

    def test_malformed_attestation_never_reaches_update_preview(self) -> None:
        self.publish_new_harness_version()
        for missing in ("harness_source", "selected_agents", "retained_record_sha256"):
            report_path = self.rewrite_previous_report(
                lambda document, missing=missing: (
                    document.update({"mode": updater.BASELINE_ATTESTATION_MODE, "result": "attested", "writes_completed": True, "baseline_kind": "retained-installation-evidence", "harness_source": document["harness_source"], "selected_agents": ["claude", "codex"], "retained_record_sha256": {"installation": "a" * 64, "provenance": "b" * 64, "adaptation": "c" * 64}}),
                    document.pop(missing),
                )
            )
            with self.assertRaises(updater.UpdateError):
                self.run_update(report_path=report_path)

    def test_previous_report_target_identity_must_match(self) -> None:
        self.publish_new_harness_version()
        report_path = self.rewrite_previous_report(
            lambda document: document["target_project"].update({"repository": "example/other-project"})
        )
        with self.assertRaisesRegex(updater.UpdateError, "target origin"):
            self.run_update(report_path=report_path)

    def test_previous_report_artifact_path_must_be_a_flat_leaf(self) -> None:
        self.publish_new_harness_version()
        report_path = self.rewrite_previous_report(
            lambda document: document["planned_artifacts"][0].update({"target_path": "../escape.md"})
        )
        with self.assertRaises(installer.InstallerInputError):
            self.run_update(report_path=report_path)

    def test_target_on_default_branch_is_rejected(self) -> None:
        self.publish_new_harness_version()
        _git(self.fixture.target_root, "checkout", "-q", "main")
        with self.assertRaises(updater.UpdateError):
            self.run_update()

    def test_target_origin_mismatch_is_rejected(self) -> None:
        self.publish_new_harness_version()
        _git(self.fixture.target_root, "remote", "set-url", "origin",
             "https://example.invalid/other/target.git")
        with self.assertRaisesRegex(updater.UpdateError, "target origin"):
            self.run_update()

    def test_uncommitted_harness_template_change_is_rejected(self) -> None:
        """The replayed chain keeps the installer's pinned-byte guarantee."""
        self.publish_new_harness_version()
        template = self.fixture.harness_root / "templates/embedded-core/policy/FAILURE.md.tmpl"
        template.write_text(template.read_text(encoding="utf-8") + "\n커밋되지 않은 변경\n", encoding="utf-8")
        with self.assertRaisesRegex(installer.InstallerInputError, "does not match the pinned commit"):
            self.run_update()


class UpdateCliTests(UpdateFixture):
    def _run_cli(self, *extra: str, report_path: pathlib.Path | None = None):
        return subprocess.run(
            [
                sys.executable, str(ROOT / "scripts" / "update_embedded_harness.py"),
                "--harness-root", str(self.fixture.harness_root),
                "--target-root", str(self.fixture.target_root),
                "--adaptation-plan", str(self.paths["adaptation"]),
                "--bootstrap-plan", str(self.paths["bootstrap"]),
                "--pilot-evaluation", str(self.paths["pilot"]),
                "--installation-request", str(self.paths["request"]),
                "--installation-report", str(report_path or self.report_path),
                *extra,
            ],
            capture_output=True, text=True,
            env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(self.fixture.base),
                 "PYTHONDONTWRITEBYTECODE": "1"},
        )

    def test_cli_preview_exits_zero_without_writing(self) -> None:
        self.publish_new_harness_version()
        before = self.snapshot()
        completed = self._run_cli()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["result"], "update-planned")
        self.assertEqual(self.snapshot(), before)

    def test_cli_apply_exits_zero(self) -> None:
        self.publish_new_harness_version()
        completed = self._run_cli("--apply")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["result"], "updated")

    def test_cli_blocked_exits_two(self) -> None:
        self.publish_new_harness_version()
        (self.fixture.target_root / UPDATED_LEAF).write_text("사용자 수정\n", encoding="utf-8")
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
        self.publish_new_harness_version()
        before = (self.fixture.target_root / UPDATED_LEAF).read_bytes()
        self._run_cli()
        self.assertEqual((self.fixture.target_root / UPDATED_LEAF).read_bytes(), before)


class UpdateStaticBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = (ROOT / "scripts" / "update_embedded_harness.py").read_text(encoding="utf-8")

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

    def test_every_blocking_classification_has_a_reason(self) -> None:
        self.assertEqual(
            set(updater.BLOCKING_CLASSIFICATIONS), set(updater._CLASSIFICATION_REASONS)
        )

    def test_staging_prefix_stays_in_the_managed_flat_namespace(self) -> None:
        self.assertTrue(updater.STAGING_LEAF_PREFIX.startswith(installer.MANAGED_FILE_PREFIX))
        installer._require_flat_leaf(updater.STAGING_LEAF_PREFIX + "example.md")


if __name__ == "__main__":
    unittest.main()
