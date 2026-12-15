"""Focused tests for scripts/plan_core_only_adaptation.py.

Pure-function tests run the planner's functions directly. Approved CLI-level
tests invoke the planner through a local Python subprocess to observe exit
status, stdout, and stderr. All tests operate on isolated temporary fixtures
and the real checked-in example files, and never access a real target
repository, a network service, or an external operational runtime.
"""

from __future__ import annotations

import copy
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import plan_core_only_adaptation as planner  # noqa: E402

ADAPTATION_EXAMPLE = REPO_ROOT / "examples" / "target-project-core-only-adaptation.example.json"
INSPECTION_EXAMPLE = REPO_ROOT / "examples" / "target-project-inspection.example.json"
PLAN_EXAMPLE = REPO_ROOT / "examples" / "core-only-adaptation-plan.example.json"
PLANNER_SCRIPT = REPO_ROOT / "scripts" / "plan_core_only_adaptation.py"


def _load(path: pathlib.Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _valid_manifest() -> dict:
    return copy.deepcopy(_load(ADAPTATION_EXAMPLE))


def _valid_snapshot() -> dict:
    return copy.deepcopy(_load(INSPECTION_EXAMPLE))


class PlannerFixtureMixin:
    def setUp(self) -> None:  # noqa: D401
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = pathlib.Path(self._tmp.name)

    def _write(self, name: str, data: dict) -> pathlib.Path:
        path = self.tmp_path / name
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path

    def _write_bytes(self, name: str, content: bytes) -> pathlib.Path:
        path = self.tmp_path / name
        path.write_bytes(content)
        return path


class PureFunctionTests(PlannerFixtureMixin, unittest.TestCase):
    def _refresh_evidence(self, manifest: dict, snapshot: dict) -> tuple[pathlib.Path, pathlib.Path]:
        """Create a report plus healthy read-only inspection for one 19-file install."""
        manifest["managed_paths"] = [path for _role, path in planner._FIXED_ARTIFACTS]
        manifest["protected_resources"] = []
        snapshot["observed_paths"] = list(manifest["managed_paths"])
        manifest["inspection_evidence"] = list(snapshot["inspection_evidence"])
        entries = [
            {"role": role, "target_path": path, "sha256": f"{index:064x}"}
            for index, (role, path) in enumerate(planner._FIXED_ARTIFACTS, start=1)
        ]
        report = {
            "mode": "embedded-harness-installation", "result": "installed", "writes_completed": True,
            "harness_source": dict(manifest["harness_source"]), "target_project": dict(snapshot["target_project"]),
            "selected_agents": ["claude", "codex"], "planned_artifacts": entries,
        }
        lifecycle = {
            "mode": "harness-lifecycle-inspection", "result": "healthy", "issues": [],
            "target_project": dict(snapshot["target_project"]),
            "managed_artifacts": [{"role": item["role"], "target_path": item["target_path"], "sha256": item["sha256"]} for item in entries],
        }
        return self._write("previous-report.json", report), self._write("lifecycle.json", lifecycle)

    def test_healthy_provenance_baseline_turns_only_recorded_artifacts_into_refresh_actions(self) -> None:
        manifest, snapshot = _valid_manifest(), _valid_snapshot()
        report, lifecycle = self._refresh_evidence(manifest, snapshot)
        manifest_path, snapshot_path = self._write("manifest.json", manifest), self._write("snapshot.json", snapshot)
        plan = planner.generate_plan(manifest_path, snapshot_path, report, lifecycle)
        self.assertFalse(plan["blocked"])
        self.assertEqual(plan["refresh_baseline"]["artifact_count"], 19)
        self.assertEqual(plan["planned_actions"], [])

    def test_unhealthy_or_digest_mismatched_refresh_evidence_fails_closed(self) -> None:
        manifest, snapshot = _valid_manifest(), _valid_snapshot()
        report, lifecycle = self._refresh_evidence(manifest, snapshot)
        data = _load(lifecycle); data["managed_artifacts"][0]["sha256"] = "f" * 64
        lifecycle.write_text(json.dumps(data) + "\n", encoding="utf-8")
        with self.assertRaises(planner.PlannerInputError):
            planner.generate_plan(self._write("manifest.json", manifest), self._write("snapshot.json", snapshot), report, lifecycle)

    def test_refresh_omitted_or_replaced_retained_path_blocks_at_planning(self) -> None:
        manifest, snapshot = _valid_manifest(), _valid_snapshot()
        report, lifecycle = self._refresh_evidence(manifest, snapshot)
        manifest["managed_paths"] = manifest["managed_paths"][:-1]
        manifest["inspection_evidence"] = list(snapshot["inspection_evidence"])
        plan = planner.generate_plan(self._write("manifest.json", manifest), self._write("snapshot.json", snapshot), report, lifecycle)
        self.assertTrue(plan["blocked"])
        self.assertTrue(any("exactly equal retained" in item["reason"] for item in plan["conflicts"]))

    def _pre_growth_evidence(self, manifest: dict, snapshot: dict, missing: int = 4):
        """Evidence for a target installed before the artifact set grew: the
        report and the target know only the first `19 - missing` artifacts,
        while this harness version still renders all of them."""
        all_paths = [path for _role, path in planner._FIXED_ARTIFACTS]
        retained, added = all_paths[:-missing], all_paths[-missing:]
        manifest["managed_paths"] = sorted(retained + added)
        manifest["protected_resources"] = []
        snapshot["observed_paths"] = list(retained)
        manifest["inspection_evidence"] = list(snapshot["inspection_evidence"])
        entries = [
            {"role": role, "target_path": path, "sha256": f"{index:064x}"}
            for index, (role, path) in enumerate(planner._FIXED_ARTIFACTS[:-missing], start=1)
        ]
        report = {
            "mode": "embedded-harness-installation", "result": "installed", "writes_completed": True,
            "harness_source": dict(manifest["harness_source"]), "target_project": dict(snapshot["target_project"]),
            "selected_agents": ["claude", "codex"], "planned_artifacts": entries,
        }
        lifecycle = {
            "mode": "harness-lifecycle-inspection", "result": "healthy", "issues": [],
            "target_project": dict(snapshot["target_project"]),
            "managed_artifacts": [
                {"role": i["role"], "target_path": i["target_path"], "sha256": i["sha256"]} for i in entries
            ],
        }
        return (
            self._write("pre-growth-report.json", report),
            self._write("pre-growth-lifecycle.json", lifecycle),
            sorted(added),
        )

    def test_pre_growth_baseline_is_rejected_without_the_explicit_option(self) -> None:
        """The default stays exactly as strict as it was: an installation
        predating the artifact set's growth is not silently accepted."""
        manifest, snapshot = _valid_manifest(), _valid_snapshot()
        report, lifecycle, _added = self._pre_growth_evidence(manifest, snapshot)
        with self.assertRaisesRegex(planner.PlannerInputError, "authoritative Core-only role/target_path mapping"):
            planner.generate_plan(
                self._write("manifest.json", manifest), self._write("snapshot.json", snapshot), report, lifecycle,
            )

    def test_permitted_growth_plans_newly_rendered_paths_as_create_actions(self) -> None:
        manifest, snapshot = _valid_manifest(), _valid_snapshot()
        report, lifecycle, added = self._pre_growth_evidence(manifest, snapshot)
        plan = planner.generate_plan(
            self._write("manifest.json", manifest), self._write("snapshot.json", snapshot), report, lifecycle,
            permit_artifact_set_growth=True,
        )
        self.assertFalse(plan["blocked"])
        self.assertEqual(sorted(item["path"] for item in plan["planned_actions"]), added)
        self.assertEqual(plan["refresh_baseline"]["added_target_paths"], added)
        self.assertEqual(
            plan["refresh_baseline"]["artifact_count"], len(planner._FIXED_ARTIFACTS) - len(added)
        )

    def test_permitted_growth_still_blocks_a_newly_rendered_path_that_is_occupied(self) -> None:
        """Growth never claims a path something already occupies: ownership
        is still proven, never inferred from the path being planned."""
        manifest, snapshot = _valid_manifest(), _valid_snapshot()
        report, lifecycle, added = self._pre_growth_evidence(manifest, snapshot)
        snapshot["observed_paths"] = list(snapshot["observed_paths"]) + [added[0]]
        plan = planner.generate_plan(
            self._write("manifest.json", manifest), self._write("snapshot.json", snapshot), report, lifecycle,
            permit_artifact_set_growth=True,
        )
        self.assertTrue(plan["blocked"])
        self.assertTrue(any(item["managed_path"] == added[0] for item in plan["conflicts"]))

    def test_permitted_growth_still_blocks_dropping_a_retained_path(self) -> None:
        manifest, snapshot = _valid_manifest(), _valid_snapshot()
        report, lifecycle, _added = self._pre_growth_evidence(manifest, snapshot)
        dropped = snapshot["observed_paths"][0]
        manifest["managed_paths"] = [p for p in manifest["managed_paths"] if p != dropped]
        plan = planner.generate_plan(
            self._write("manifest.json", manifest), self._write("snapshot.json", snapshot), report, lifecycle,
            permit_artifact_set_growth=True,
        )
        self.assertTrue(plan["blocked"])
        self.assertTrue(any("retain every proven artifact" in item["reason"] for item in plan["conflicts"]))

    def test_growth_never_accepts_a_role_this_harness_does_not_render(self) -> None:
        """Subset, never superset: a retained pair outside this version's own
        table is a rename, a removal, or a forgery, and stays rejected."""
        manifest, snapshot = _valid_manifest(), _valid_snapshot()
        report, lifecycle, _added = self._pre_growth_evidence(manifest, snapshot)
        data = _load(report)
        data["planned_artifacts"][0]["target_path"] = ".ai-harness-not-a-real-artifact.md"
        report.write_text(json.dumps(data) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(planner.PlannerInputError, "authoritative Core-only role/target_path mapping"):
            planner.generate_plan(
                self._write("manifest.json", manifest), self._write("snapshot.json", snapshot), report, lifecycle,
                permit_artifact_set_growth=True,
            )

    def test_growth_option_requires_a_refresh(self) -> None:
        manifest, snapshot = _valid_manifest(), _valid_snapshot()
        with self.assertRaisesRegex(planner.PlannerInputError, "only meaningful for a refresh"):
            planner.generate_plan(
                self._write("manifest.json", manifest), self._write("snapshot.json", snapshot),
                permit_artifact_set_growth=True,
            )

    def test_existing_unmanaged_path_stays_a_first_install_conflict(self) -> None:
        manifest, snapshot = _valid_manifest(), _valid_snapshot()
        manifest["managed_paths"] = [".ai-harness-unowned.md"]
        snapshot["observed_paths"] = [".ai-harness-unowned.md"]
        manifest["inspection_evidence"] = list(snapshot["inspection_evidence"])
        plan = planner.build_plan(manifest, snapshot, "0" * 64, "1" * 64)
        self.assertTrue(plan["blocked"])

    def test_exact_retained_path_is_the_only_refresh_ownership_exception(self) -> None:
        manifest, snapshot = _valid_manifest(), _valid_snapshot()
        manifest["managed_paths"] = ["AGENTS.md"]
        snapshot["observed_paths"] = ["AGENTS.md"]
        manifest["inspection_evidence"] = list(snapshot["inspection_evidence"])
        baseline = {
            "managed_paths": ["AGENTS.md"], "installation_report_sha256": "a" * 64,
            "previous_harness_source": dict(manifest["harness_source"]), "artifact_count": 1, "retained_target_paths": ["AGENTS.md"],
        }
        plan = planner.build_plan(
            manifest, snapshot, "0" * 64, "1" * 64,
            baseline,
        )
        self.assertFalse(plan["blocked"])
        self.assertEqual(plan["planned_actions"], [])

    def test_overlap_is_not_retained_ownership(self) -> None:
        cases = (
            ("AGENTS.md", "AGENTS.md/child"),
            ("config/rules.md", "config"),
            ("config", "config/rules.md"),
            ("AGENTS.md", "AGENTS.md.backup"),
            ("AGENTS.md", ".ai-harness-unrecorded.md"),
        )
        for baseline_path, candidate_path in cases:
            with self.subTest(baseline=baseline_path, candidate=candidate_path):
                manifest, snapshot = _valid_manifest(), _valid_snapshot()
                manifest["managed_paths"] = [candidate_path]
                snapshot["observed_paths"] = [baseline_path]
                manifest["inspection_evidence"] = list(snapshot["inspection_evidence"])
                baseline = {
                    "managed_paths": [baseline_path], "installation_report_sha256": "a" * 64,
                    "previous_harness_source": dict(manifest["harness_source"]), "artifact_count": 1, "retained_target_paths": [baseline_path],
                }
                plan = planner.build_plan(
                    manifest, snapshot, "0" * 64, "1" * 64,
                    baseline,
                )
                self.assertTrue(plan["blocked"])
                self.assertTrue(any(item["managed_path"] == candidate_path for item in plan["conflicts"]))

    # 1. checked-in valid examples produce an unblocked plan
    def test_checked_in_examples_produce_unblocked_plan(self) -> None:
        plan = planner.generate_plan(ADAPTATION_EXAMPLE, INSPECTION_EXAMPLE)
        self.assertFalse(plan["blocked"])
        self.assertEqual(plan["conflicts"], [])

    # 2. generated output equals the checked-in plan example byte-for-byte
    def test_generated_output_matches_checked_in_example(self) -> None:
        plan = planner.generate_plan(ADAPTATION_EXAMPLE, INSPECTION_EXAMPLE)
        rendered = planner.render_plan(plan)
        self.assertEqual(rendered, PLAN_EXAMPLE.read_text(encoding="utf-8"))

    # 3. repeated generation is deterministic
    def test_repeated_generation_is_deterministic(self) -> None:
        first = planner.render_plan(planner.generate_plan(ADAPTATION_EXAMPLE, INSPECTION_EXAMPLE))
        second = planner.render_plan(planner.generate_plan(ADAPTATION_EXAMPLE, INSPECTION_EXAMPLE))
        self.assertEqual(first, second)

    # 4. canonical digests match the specified algorithm
    def test_canonical_digest_matches_specified_algorithm(self) -> None:
        import hashlib

        manifest = _valid_manifest()
        expected_bytes = json.dumps(
            manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        expected_digest = hashlib.sha256(expected_bytes).hexdigest()
        self.assertEqual(planner.canonical_json_bytes(manifest), expected_bytes)
        self.assertEqual(planner.sha256_hex(expected_bytes), expected_digest)

    # 7. valid execution leaves fixture directories unchanged
    def test_valid_execution_leaves_fixtures_unchanged(self) -> None:
        manifest_path = self._write("manifest.json", _valid_manifest())
        snapshot_path = self._write("snapshot.json", _valid_snapshot())
        before = manifest_path.read_bytes(), snapshot_path.read_bytes()
        planner.generate_plan(manifest_path, snapshot_path)
        after = manifest_path.read_bytes(), snapshot_path.read_bytes()
        self.assertEqual(before, after)
        self.assertEqual(sorted(p.name for p in self.tmp_path.iterdir()), ["manifest.json", "snapshot.json"])

    # 8. profile-bearing adaptation input is rejected
    def test_profile_bearing_manifest_rejected(self) -> None:
        manifest = _valid_manifest()
        manifest["selected_profiles"] = [
            {
                "profile_id": "example-python",
                "profile_version": "0.0.0-example",
                "selection_evidence": ["design example only: hypothetical evidence"],
            }
        ]
        manifest_path = self._write("manifest.json", manifest)
        snapshot_path = self._write("snapshot.json", _valid_snapshot())
        with self.assertRaises(planner.PlannerInputError):
            planner.generate_plan(manifest_path, snapshot_path)

    # 9. non-empty selected_profiles is rejected
    def test_non_empty_selected_profiles_rejected(self) -> None:
        manifest = _valid_manifest()
        manifest["selected_profiles"] = [{"profile_id": "x", "profile_version": "1.0.0", "selection_evidence": ["e"]}]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_adaptation_manifest(manifest)

    # 10. missing selected_profiles is rejected
    def test_missing_selected_profiles_rejected(self) -> None:
        manifest = _valid_manifest()
        del manifest["selected_profiles"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_adaptation_manifest(manifest)

    # 11. target repository mismatch is rejected
    def test_target_repository_mismatch_rejected(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        snapshot["target_project"]["repository"] = "example/some-other-project"
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_identity_match(manifest, snapshot)

    # 12. default-branch mismatch is rejected
    def test_default_branch_mismatch_rejected(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        snapshot["target_project"]["default_branch"] = "trunk"
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_identity_match(manifest, snapshot)

    # 13. project-kind mismatch is rejected
    def test_project_kind_mismatch_rejected(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        snapshot["target_project"]["project_kind"] = "library"
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_identity_match(manifest, snapshot)

    # 14. inspection-evidence mismatch is rejected
    def test_inspection_evidence_mismatch_rejected(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        snapshot["inspection_evidence"] = ["design example only: a different observation"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_identity_match(manifest, snapshot)

    # 15. missing inspection evidence is rejected
    def test_missing_inspection_evidence_rejected(self) -> None:
        manifest = _valid_manifest()
        del manifest["inspection_evidence"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_adaptation_manifest(manifest)

    # 16. duplicate inspection evidence is rejected
    def test_duplicate_inspection_evidence_rejected(self) -> None:
        manifest = _valid_manifest()
        manifest["inspection_evidence"] = manifest["inspection_evidence"] * 2
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_adaptation_manifest(manifest)

    # 17. unsafe observed path is rejected
    def test_unsafe_observed_path_rejected(self) -> None:
        snapshot = _valid_snapshot()
        snapshot["observed_paths"] = ["../escape.txt"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_inspection_snapshot(snapshot)

    # 18. duplicate observed path is rejected
    def test_duplicate_observed_path_rejected(self) -> None:
        snapshot = _valid_snapshot()
        snapshot["observed_paths"] = snapshot["observed_paths"] * 2
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_inspection_snapshot(snapshot)

    # 19. exact managed/observed path overlap creates a conflict
    def test_exact_overlap_creates_conflict(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        managed = manifest["managed_paths"][0]
        snapshot["observed_paths"] = [managed]
        plan = planner.build_plan(manifest, snapshot, "0" * 64, "0" * 64)
        self.assertTrue(plan["blocked"])
        self.assertEqual(len(plan["conflicts"]), 1)

    # 20. managed ancestor overlap creates a conflict
    def test_managed_ancestor_overlap_creates_conflict(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        manifest["managed_paths"] = ["docs"]
        snapshot["observed_paths"] = ["docs/a"]
        plan = planner.build_plan(manifest, snapshot, "0" * 64, "0" * 64)
        self.assertTrue(plan["blocked"])

    # 21. observed ancestor overlap creates a conflict
    def test_observed_ancestor_overlap_creates_conflict(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        manifest["managed_paths"] = ["docs/a"]
        snapshot["observed_paths"] = ["docs"]
        plan = planner.build_plan(manifest, snapshot, "0" * 64, "0" * 64)
        self.assertTrue(plan["blocked"])

    # 22. similar string prefixes without component overlap do not conflict
    def test_non_component_prefix_does_not_conflict(self) -> None:
        self.assertFalse(planner.paths_overlap("docs/a", "docs/ab"))
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        manifest["managed_paths"] = ["docs/a"]
        snapshot["observed_paths"] = ["docs/ab"]
        plan = planner.build_plan(manifest, snapshot, "0" * 64, "0" * 64)
        self.assertFalse(plan["blocked"])
        self.assertEqual(plan["conflicts"], [])

    # 31. command-like evidence is rejected
    def test_command_like_evidence_rejected(self) -> None:
        manifest = _valid_manifest()
        manifest["inspection_evidence"] = ["design example only: hypothetical value; rm -rf /tmp"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_adaptation_manifest(manifest)

    # 32. secret-like evidence is rejected
    def test_secret_like_evidence_rejected(self) -> None:
        manifest = _valid_manifest()
        manifest["inspection_evidence"] = ["design example only: TOKEN=abcdefghij1234567890"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_adaptation_manifest(manifest)

    # 33. protected/managed overlap is rejected
    def test_protected_managed_overlap_rejected(self) -> None:
        manifest = _valid_manifest()
        manifest["managed_paths"] = list(manifest["protected_resources"])
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_adaptation_manifest(manifest)

    # 34. automatic upgrade true is rejected
    def test_automatic_upgrade_true_rejected(self) -> None:
        manifest = _valid_manifest()
        manifest["upgrade_policy"]["automatic"] = True
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_adaptation_manifest(manifest)

    # 35. a false review-control flag is rejected
    def test_false_review_control_rejected(self) -> None:
        manifest = _valid_manifest()
        manifest["upgrade_policy"]["require_draft_pr"] = False
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_adaptation_manifest(manifest)

    _MALFORMED_SCALARS = ([1, 2], {"nested": "object"}, 42, True, None)

    # 9. manifest harness repository rejects array, object, number, boolean, and null
    def test_manifest_harness_repository_rejects_malformed_types(self) -> None:
        for malformed in self._MALFORMED_SCALARS:
            with self.subTest(malformed=malformed):
                manifest = _valid_manifest()
                manifest["harness_source"]["repository"] = malformed
                with self.assertRaises(planner.PlannerInputError):
                    planner.validate_adaptation_manifest(manifest)

    # 10. manifest target repository rejects array, object, number, boolean, and null
    def test_manifest_target_repository_rejects_malformed_types(self) -> None:
        for malformed in self._MALFORMED_SCALARS:
            with self.subTest(malformed=malformed):
                manifest = _valid_manifest()
                manifest["target_project"]["repository"] = malformed
                with self.assertRaises(planner.PlannerInputError):
                    planner.validate_adaptation_manifest(manifest)

    # 11. snapshot target repository rejects array, object, number, boolean, and null
    def test_snapshot_target_repository_rejects_malformed_types(self) -> None:
        for malformed in self._MALFORMED_SCALARS:
            with self.subTest(malformed=malformed):
                snapshot = _valid_snapshot()
                snapshot["target_project"]["repository"] = malformed
                with self.assertRaises(planner.PlannerInputError):
                    planner.validate_inspection_snapshot(snapshot)

    # 12. manifest project kind rejects array, object, number, boolean, and null
    def test_manifest_project_kind_rejects_malformed_types(self) -> None:
        for malformed in self._MALFORMED_SCALARS:
            with self.subTest(malformed=malformed):
                manifest = _valid_manifest()
                manifest["target_project"]["project_kind"] = malformed
                with self.assertRaises(planner.PlannerInputError):
                    planner.validate_adaptation_manifest(manifest)

    # 13. snapshot project kind rejects array, object, number, boolean, and null
    def test_snapshot_project_kind_rejects_malformed_types(self) -> None:
        for malformed in self._MALFORMED_SCALARS:
            with self.subTest(malformed=malformed):
                snapshot = _valid_snapshot()
                snapshot["target_project"]["project_kind"] = malformed
                with self.assertRaises(planner.PlannerInputError):
                    planner.validate_inspection_snapshot(snapshot)

    # 15. reversed inspection-evidence order is rejected
    def test_reversed_inspection_evidence_order_rejected(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        snapshot["inspection_evidence"] = list(reversed(manifest["inspection_evidence"]))
        self.assertEqual(set(manifest["inspection_evidence"]), set(snapshot["inspection_evidence"]))
        self.assertNotEqual(manifest["inspection_evidence"], snapshot["inspection_evidence"])
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_identity_match(manifest, snapshot)

    # 16. matching arrays in matching order still pass
    def test_matching_ordered_evidence_passes(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        self.assertEqual(manifest["inspection_evidence"], snapshot["inspection_evidence"])
        planner.validate_identity_match(manifest, snapshot)  # must not raise

    # 40. plan contains no timestamp or environment-dependent value
    def test_plan_has_no_timestamp_or_environment_field(self) -> None:
        plan = planner.generate_plan(ADAPTATION_EXAMPLE, INSPECTION_EXAMPLE)
        for forbidden_key in ("timestamp", "hostname", "cwd", "current_directory", "user"):
            self.assertNotIn(forbidden_key, plan)

    # 38. source inspection proves no network or subprocess dependency
    def test_source_has_no_network_or_subprocess_dependency(self) -> None:
        text = PLANNER_SCRIPT.read_text(encoding="utf-8")
        for forbidden in ("subprocess", "socket", "urllib", "requests", "http.client"):
            self.assertNotIn(forbidden, text)

    # 39. source inspection proves no write-oriented API
    def test_source_has_no_write_oriented_api(self) -> None:
        text = PLANNER_SCRIPT.read_text(encoding="utf-8")
        for forbidden in (".write_text(", ".write_bytes(", ".mkdir(", "os.makedirs(", "os.remove("):
            self.assertNotIn(forbidden, text)

    # 36. no output-file argument exists
    def test_no_output_file_argument(self) -> None:
        text = PLANNER_SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("--output", text)

    # 37. no target-root argument exists
    def test_no_target_root_argument(self) -> None:
        text = PLANNER_SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("--target-root", text)


class SchemaVersionTypeTests(PlannerFixtureMixin, unittest.TestCase):
    """`schema_version` must be the exact Python `int` value 1, never `bool`."""

    _NON_INTEGER_VERSIONS = (False, 1.0, "1", None, [1], {"v": 1}, 0, 2)

    # E.1 manifest schema_version: true is rejected
    def test_manifest_schema_version_true_rejected(self) -> None:
        manifest = _valid_manifest()
        manifest["schema_version"] = True
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_adaptation_manifest(manifest)

    # E.2 snapshot schema_version: true is rejected
    def test_snapshot_schema_version_true_rejected(self) -> None:
        snapshot = _valid_snapshot()
        snapshot["schema_version"] = True
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_inspection_snapshot(snapshot)

    # E.3 both documents using true cannot generate an exit-0 plan
    def test_both_schema_version_true_cannot_generate_plan(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        manifest["schema_version"] = True
        snapshot["schema_version"] = True
        manifest_path = self._write("manifest.json", manifest)
        snapshot_path = self._write("snapshot.json", snapshot)
        with self.assertRaises(planner.PlannerInputError):
            planner.generate_plan(manifest_path, snapshot_path)

    # E.4 manifest schema version rejects false/1.0/"1"/null/array/object/0/2
    def test_manifest_schema_version_rejects_non_integer_values(self) -> None:
        for malformed in self._NON_INTEGER_VERSIONS:
            with self.subTest(malformed=malformed):
                manifest = _valid_manifest()
                manifest["schema_version"] = malformed
                with self.assertRaises(planner.PlannerInputError):
                    planner.validate_adaptation_manifest(manifest)

    # E.5 snapshot schema version rejects the same values
    def test_snapshot_schema_version_rejects_non_integer_values(self) -> None:
        for malformed in self._NON_INTEGER_VERSIONS:
            with self.subTest(malformed=malformed):
                snapshot = _valid_snapshot()
                snapshot["schema_version"] = malformed
                with self.assertRaises(planner.PlannerInputError):
                    planner.validate_inspection_snapshot(snapshot)

    # E.6 valid integer 1 still passes
    def test_schema_version_integer_one_passes(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        self.assertEqual(type(manifest["schema_version"]), int)
        self.assertEqual(type(snapshot["schema_version"]), int)
        planner.validate_adaptation_manifest(manifest)  # must not raise
        planner.validate_inspection_snapshot(snapshot)  # must not raise


class StrictJsonLoadingTests(PlannerFixtureMixin, unittest.TestCase):
    # 27. invalid JSON is rejected without traceback
    def test_invalid_json_rejected(self) -> None:
        path = self._write_bytes("broken.json", b"{ not valid json")
        with self.assertRaises(planner.PlannerInputError):
            planner.load_strict_json(path)

    # 28. duplicate JSON object keys are rejected
    def test_duplicate_object_keys_rejected(self) -> None:
        path = self._write_bytes("dup.json", b'{"a": 1, "a": 2}')
        with self.assertRaises(planner.PlannerInputError):
            planner.load_strict_json(path)

    # 29. UTF-8 BOM is rejected
    def test_utf8_bom_rejected(self) -> None:
        original = ADAPTATION_EXAMPLE.read_bytes()
        path = self._write_bytes("bom.json", b"\xef\xbb\xbf" + original)
        with self.assertRaises(planner.PlannerInputError):
            planner.load_strict_json(path)

    # 30. malformed non-string values fail without traceback
    def test_malformed_non_string_value_fails_without_traceback(self) -> None:
        manifest = _valid_manifest()
        manifest["inspection_evidence"] = [{"nested": "object"}]
        path = self._write("manifest.json", manifest)
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_adaptation_manifest(planner.load_strict_json(path))


class CliTests(PlannerFixtureMixin, unittest.TestCase):
    def _run_cli(self, adaptation_path: pathlib.Path, inspection_path: pathlib.Path):
        return self._run_cli_argv(
            [
                "--adaptation-manifest",
                str(adaptation_path),
                "--inspection-snapshot",
                str(inspection_path),
            ]
        )

    def _run_cli_argv(self, argv: list):
        return subprocess.run(
            [sys.executable, str(PLANNER_SCRIPT), *argv],
            capture_output=True,
            text=True,
            env={"PYTHONDONTWRITEBYTECODE": "1"},
        )

    # 5. CLI valid execution returns 0
    # 6. CLI valid execution writes only to stdout
    def test_cli_valid_execution_returns_zero_and_uses_stdout_only(self) -> None:
        result = self._run_cli(ADAPTATION_EXAMPLE, INSPECTION_EXAMPLE)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout, PLAN_EXAMPLE.read_text(encoding="utf-8"))

    # 23. blocked plan returns exit status 2
    # 24. blocked plan is still emitted to stdout
    def test_cli_blocked_plan_returns_two_and_emits_plan(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        snapshot["observed_paths"] = list(manifest["managed_paths"])
        manifest_path = self._write("manifest.json", manifest)
        snapshot_path = self._write("snapshot.json", snapshot)
        result = self._run_cli(manifest_path, snapshot_path)
        self.assertEqual(result.returncode, 2)
        plan = json.loads(result.stdout)
        self.assertTrue(plan["blocked"])

    # 25. invalid input returns exit status 1
    # 26. invalid input emits no plan to stdout
    def test_cli_invalid_input_returns_one_and_emits_no_plan(self) -> None:
        manifest = _valid_manifest()
        manifest["selected_profiles"] = [{"profile_id": "x", "profile_version": "1.0.0", "selection_evidence": ["e"]}]
        manifest_path = self._write("manifest.json", manifest)
        snapshot_path = self._write("snapshot.json", _valid_snapshot())
        result = self._run_cli(manifest_path, snapshot_path)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue(result.stderr.strip())

    # 1. missing --adaptation-manifest returns 1
    def test_cli_missing_adaptation_manifest_returns_one(self) -> None:
        result = self._run_cli_argv(
            ["--inspection-snapshot", str(INSPECTION_EXAMPLE)]
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)

    # 2. missing --inspection-snapshot returns 1
    def test_cli_missing_inspection_snapshot_returns_one(self) -> None:
        result = self._run_cli_argv(
            ["--adaptation-manifest", str(ADAPTATION_EXAMPLE)]
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)

    # 3. unknown option returns 1
    def test_cli_unknown_option_returns_one(self) -> None:
        result = self._run_cli_argv(["--unknown-option", "value"])
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)

    # 4. missing option value returns 1
    def test_cli_missing_option_value_returns_one(self) -> None:
        result = self._run_cli_argv(
            ["--adaptation-manifest", str(ADAPTATION_EXAMPLE), "--inspection-snapshot"]
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)

    # 5. all argument errors emit no stdout plan (covered across the above)
    # 6. all argument errors emit no traceback (covered across the above)

    # 7. --help returns 0
    def test_cli_help_returns_zero(self) -> None:
        result = self._run_cli_argv(["--help"])
        self.assertEqual(result.returncode, 0)

    # 14. representative malformed repository/project-kind values via the CLI
    #     return 1, emit no plan, and contain no traceback
    def test_cli_malformed_project_kind_returns_one_without_traceback(self) -> None:
        manifest = _valid_manifest()
        manifest["target_project"]["project_kind"] = ["not", "a", "string"]
        manifest_path = self._write("manifest.json", manifest)
        snapshot_path = self._write("snapshot.json", _valid_snapshot())
        result = self._run_cli(manifest_path, snapshot_path)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue(result.stderr.strip())

    def test_cli_malformed_repository_returns_one_without_traceback(self) -> None:
        manifest = _valid_manifest()
        manifest["target_project"]["repository"] = {"not": "a string"}
        manifest_path = self._write("manifest.json", manifest)
        snapshot_path = self._write("snapshot.json", _valid_snapshot())
        result = self._run_cli(manifest_path, snapshot_path)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue(result.stderr.strip())

    # E.7-E.9 malformed schema_version via the CLI returns 1, no stdout plan,
    #         and no traceback
    def test_cli_boolean_schema_version_returns_one_without_traceback(self) -> None:
        manifest = _valid_manifest()
        manifest["schema_version"] = True
        manifest_path = self._write("manifest.json", manifest)
        snapshot_path = self._write("snapshot.json", _valid_snapshot())
        result = self._run_cli(manifest_path, snapshot_path)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue(result.stderr.strip())

    def _run_cli_bytes(self, argv: list, env: dict):
        return subprocess.run(
            [sys.executable, str(PLANNER_SCRIPT), *argv],
            capture_output=True,
            env=env,
        )

    # E.10-E.13 valid non-ASCII data succeeds under PYTHONIOENCODING=ascii,
    #           raw stdout bytes decode as UTF-8, non-ASCII values are
    #           preserved, and output ends with exactly one final newline
    def test_cli_non_ascii_input_succeeds_under_ascii_stdio_encoding(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        non_ascii_evidence = manifest["inspection_evidence"][0] + " — 한국어"
        manifest["inspection_evidence"] = [non_ascii_evidence, manifest["inspection_evidence"][1]]
        snapshot["inspection_evidence"] = list(manifest["inspection_evidence"])
        manifest["preferences"]["shell_environment"] = "WSL/Linux bash (한국어 테스트)"
        manifest_path = self._write("manifest.json", manifest)
        snapshot_path = self._write("snapshot.json", snapshot)

        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "ascii"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        result = self._run_cli_bytes(
            [
                "--adaptation-manifest",
                str(manifest_path),
                "--inspection-snapshot",
                str(snapshot_path),
            ],
            env,
        )

        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, b"")
        decoded = result.stdout.decode("utf-8")
        self.assertIn("한국어", decoded)
        self.assertTrue(decoded.endswith("\n"))
        self.assertFalse(decoded.endswith("\n\n"))
        plan = json.loads(decoded)
        self.assertFalse(plan["blocked"])

    # E.14 blocked multilingual input still returns 2
    def test_cli_blocked_non_ascii_input_returns_two_under_ascii_stdio_encoding(self) -> None:
        manifest = _valid_manifest()
        snapshot = _valid_snapshot()
        non_ascii_evidence = manifest["inspection_evidence"][0] + " — 한국어"
        manifest["inspection_evidence"] = [non_ascii_evidence, manifest["inspection_evidence"][1]]
        snapshot["inspection_evidence"] = list(manifest["inspection_evidence"])
        snapshot["observed_paths"] = list(manifest["managed_paths"])
        manifest_path = self._write("manifest.json", manifest)
        snapshot_path = self._write("snapshot.json", snapshot)

        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "ascii"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        result = self._run_cli_bytes(
            [
                "--adaptation-manifest",
                str(manifest_path),
                "--inspection-snapshot",
                str(snapshot_path),
            ],
            env,
        )

        self.assertEqual(result.returncode, 2)
        decoded = result.stdout.decode("utf-8")
        plan = json.loads(decoded)
        self.assertTrue(plan["blocked"])


if __name__ == "__main__":
    unittest.main()
