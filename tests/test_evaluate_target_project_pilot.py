"""Focused tests for scripts/evaluate_target_project_pilot.py.

Pure-function tests run the evaluator's functions directly. CLI-level tests
invoke the evaluator through a local Python subprocess to observe exit
status, stdout, and stderr. All tests operate on isolated temporary fixtures
and the real checked-in example files, and never access a real target
repository, a network service, or an external operational runtime.
"""

from __future__ import annotations

import copy
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

# Set before sys.path.insert/import so the import itself cannot create
# scripts/__pycache__/evaluate_target_project_pilot.*.pyc under any
# discovery ordering (unittest discover, direct module run, or CI).
sys.dont_write_bytecode = True

sys.path.insert(0, str(REPO_ROOT / "scripts"))

import evaluate_target_project_pilot as evaluator  # noqa: E402

BOOTSTRAP_PLAN_EXAMPLE = REPO_ROOT / "examples" / "target-project-bootstrap-adoption-plan.example.json"
PILOT_RECORD_EXAMPLE = REPO_ROOT / "examples" / "target-project-pilot-record.example.json"
PILOT_EVALUATION_EXAMPLE = REPO_ROOT / "examples" / "target-project-pilot-evaluation.example.json"
EVALUATOR_SCRIPT = REPO_ROOT / "scripts" / "evaluate_target_project_pilot.py"
PILOT_EVALUATION_SCHEMA_PATH = REPO_ROOT / "schemas" / "target-project-pilot-evaluation.schema.json"


def _load(path: pathlib.Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _canonical_sha256(doc: dict) -> str:
    canonical = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _valid_bootstrap_plan() -> dict:
    return copy.deepcopy(_load(BOOTSTRAP_PLAN_EXAMPLE))


def _valid_pilot_record() -> dict:
    return copy.deepcopy(_load(PILOT_RECORD_EXAMPLE))


class PilotFixtureMixin:
    def setUp(self) -> None:  # noqa: D401
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = pathlib.Path(self._tmp.name)

    def _write(self, name: str, data: dict) -> pathlib.Path:
        path = self.tmp_path / name
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path

    def _write_matched(self, bootstrap: dict, record: dict):
        """Write `bootstrap`/`record` to isolated paths, recomputing the
        pilot record's declared bootstrap-plan digest so cross-provenance
        stays consistent after a bootstrap-plan mutation that isn't itself
        under test."""
        record = copy.deepcopy(record)
        record["source"] = {"bootstrap_adoption_plan_sha256": _canonical_sha256(bootstrap)}
        bootstrap_path = self._write("bootstrap.json", bootstrap)
        record_path = self._write("record.json", record)
        return bootstrap_path, record_path

    def _matched(self, bootstrap_mutator=None, record_mutator=None):
        bootstrap = _valid_bootstrap_plan()
        record = _valid_pilot_record()
        if bootstrap_mutator is not None:
            bootstrap_mutator(bootstrap)
        if record_mutator is not None:
            record_mutator(record)
        return self._write_matched(bootstrap, record)

    def _run_cli(self, bootstrap_path, record_path):
        return subprocess.run(
            [
                sys.executable, str(EVALUATOR_SCRIPT),
                "--bootstrap-plan", str(bootstrap_path),
                "--pilot-record", str(record_path),
            ],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"},
        )


class StrictInputHandlingTests(PilotFixtureMixin, unittest.TestCase):
    # 1. valid accepted example
    def test_valid_accepted_example(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        self.assertEqual(evaluation["decision"], "accepted")
        self.assertFalse(evaluation["blocked"])

    # 2. malformed bootstrap JSON
    def test_malformed_bootstrap_json_rejected(self) -> None:
        tmp = self.tmp_path / "bootstrap.json"
        tmp.write_text("{not json", encoding="utf-8")
        record_path = self._write("record.json", _valid_pilot_record())
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(tmp, record_path)

    # 3. malformed pilot JSON
    def test_malformed_pilot_json_rejected(self) -> None:
        bootstrap_path = self._write("bootstrap.json", _valid_bootstrap_plan())
        tmp = self.tmp_path / "record.json"
        tmp.write_text("{not json", encoding="utf-8")
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, tmp)

    # 4. duplicate object key
    def test_duplicate_object_key_rejected(self) -> None:
        bootstrap_path = self._write("bootstrap.json", _valid_bootstrap_plan())
        tmp = self.tmp_path / "record.json"
        tmp.write_text('{"a": 1, "a": 2}', encoding="utf-8")
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, tmp)

    # 5. BOM
    def test_bom_rejected(self) -> None:
        bootstrap_path = self._write("bootstrap.json", _valid_bootstrap_plan())
        tmp = self.tmp_path / "record.json"
        tmp.write_bytes(b"\xef\xbb\xbf" + json.dumps(_valid_pilot_record()).encode("utf-8"))
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, tmp)

    # 6. invalid UTF-8
    def test_invalid_utf8_rejected(self) -> None:
        bootstrap_path = self._write("bootstrap.json", _valid_bootstrap_plan())
        tmp = self.tmp_path / "record.json"
        tmp.write_bytes(b"\xff\xfe\x00\x01")
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, tmp)

    # 7. trailing JSON content
    def test_trailing_content_rejected(self) -> None:
        bootstrap_path = self._write("bootstrap.json", _valid_bootstrap_plan())
        tmp = self.tmp_path / "record.json"
        tmp.write_text(json.dumps(_valid_pilot_record()) + "\ngarbage", encoding="utf-8")
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, tmp)

    # 8. wrong top-level type
    def test_wrong_top_level_type_rejected(self) -> None:
        bootstrap_path = self._write("bootstrap.json", _valid_bootstrap_plan())
        tmp = self.tmp_path / "record.json"
        tmp.write_text("[]", encoding="utf-8")
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, tmp)

    # 9. unsupported schema reference
    def test_unsupported_schema_reference_rejected(self) -> None:
        bootstrap_path, record_path = self._matched(record_mutator=lambda r: r.__setitem__("$schema", "wrong"))
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 10. unsupported schema version
    def test_unsupported_schema_version_rejected(self) -> None:
        bootstrap_path, record_path = self._matched(record_mutator=lambda r: r.__setitem__("schema_version", 2))
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 11. unknown CLI argument
    def test_unknown_cli_argument_rejected(self) -> None:
        result = subprocess.run(
            [sys.executable, str(EVALUATOR_SCRIPT), "--target-root", "/tmp"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 1)


class ProvenanceAndIdentityTests(PilotFixtureMixin, unittest.TestCase):
    # 12. bootstrap digest mismatch
    def test_bootstrap_digest_mismatch_rejected(self) -> None:
        bootstrap_path = self._write("bootstrap.json", _valid_bootstrap_plan())
        record = _valid_pilot_record()
        record["source"]["bootstrap_adoption_plan_sha256"] = "0" * 64
        record_path = self._write("record.json", record)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 13. target repository mismatch
    def test_target_repository_mismatch_rejected(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["target_project"].__setitem__("repository", "other/repo")
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 14. default branch mismatch
    def test_default_branch_mismatch_rejected(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["target_project"].__setitem__("default_branch", "develop")
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 15. project-kind mismatch
    def test_project_kind_mismatch_rejected(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["target_project"].__setitem__("project_kind", "library")
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 16. observed-commit mismatch
    def test_observed_commit_mismatch_rejected(self) -> None:
        other_commit = "1" * 40

        def mutate(r):
            r["target_project"]["observed_commit"] = other_commit
            r["base_commit"] = other_commit

        bootstrap_path, record_path = self._matched(record_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 17. base commit differs from observed commit
    def test_base_commit_differs_from_observed_commit_rejected(self) -> None:
        bootstrap_path, record_path = self._matched(record_mutator=lambda r: r.__setitem__("base_commit", "2" * 40))
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 18. result commit equals base commit
    def test_result_commit_equals_base_commit_rejected(self) -> None:
        observed = _valid_bootstrap_plan()["target_project"]["observed_commit"]
        bootstrap_path, record_path = self._matched(record_mutator=lambda r: r.__setitem__("result_commit", observed))
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)


UNSAFE_SECRET_VALUE = "api_key: sk-THISISASYNTHETICTESTVALUE1234567890"
UNSAFE_COMMAND_VALUE = "rm -rf /tmp/example; echo done"


class SecurityTests(PilotFixtureMixin, unittest.TestCase):
    # 19. secret-like stage evidence rejected
    def test_secret_like_stage_evidence_rejected(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["stage_evidence"][0].__setitem__("evidence", UNSAFE_SECRET_VALUE)
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 20. command-like stage evidence rejected
    def test_command_like_stage_evidence_rejected(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["stage_evidence"][0].__setitem__("evidence", UNSAFE_COMMAND_VALUE)
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 21. secret-like review evidence rejected
    def test_secret_like_review_evidence_rejected(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["diff_review"].__setitem__("evidence", UNSAFE_SECRET_VALUE)
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 22. command-like review evidence rejected
    def test_command_like_review_evidence_rejected(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["human_approval"].__setitem__("evidence", UNSAFE_COMMAND_VALUE)
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 23-27. CLI behavior for an unsafe-evidence rejection
    def test_unsafe_evidence_cli_behavior(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["stage_evidence"][0].__setitem__("evidence", UNSAFE_SECRET_VALUE)
        )
        result = self._run_cli(bootstrap_path, record_path)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("stage_evidence[0].evidence", result.stderr)
        self.assertNotIn(UNSAFE_SECRET_VALUE, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("internal error", result.stderr)


class ArtifactRoleAndPathEvaluationTests(PilotFixtureMixin, unittest.TestCase):
    # 28. exact required role coverage accepted
    def test_exact_required_role_coverage_accepted(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        self.assertTrue(evaluation["artifact_evaluation"]["complete"])
        self.assertEqual(
            evaluation["artifact_evaluation"]["required_roles"], evaluation["artifact_evaluation"]["observed_roles"]
        )

    # 29. missing role blocked
    def test_missing_role_blocked(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["artifact_observations"].pop()
        )
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("artifact-role-missing", [c["code"] for c in evaluation["conflicts"]])

    # 30. extra role blocked
    def test_extra_role_blocked(self) -> None:
        def mutate(r):
            extra = copy.deepcopy(r["artifact_observations"][0])
            extra["role"] = "migration-plan"
            extra["target_path"] = "docs/adopted-governance/core/records/migration-plan.json"
            r["artifact_observations"].append(extra)

        bootstrap_path, record_path = self._matched(record_mutator=mutate)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("artifact-role-extra", [c["code"] for c in evaluation["conflicts"]])

    # 31. duplicate role invalid
    def test_duplicate_role_invalid(self) -> None:
        def mutate(r):
            dup = copy.deepcopy(r["artifact_observations"][0])
            dup["target_path"] = "docs/adopted-governance/core/duplicate-role.md"
            r["artifact_observations"].append(dup)

        bootstrap_path, record_path = self._matched(record_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 32. duplicate target path invalid
    def test_duplicate_target_path_invalid(self) -> None:
        def mutate(r):
            dup = copy.deepcopy(r["artifact_observations"][0])
            dup["role"] = "migration-plan"
            r["artifact_observations"].append(dup)

        bootstrap_path, record_path = self._matched(record_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 33. path outside exact Pilot write scope blocked
    def test_path_outside_pilot_write_scope_blocked(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["artifact_observations"][0].__setitem__("target_path", "outside/PROJECT_RULES.md")
        )
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("artifact-path-outside-pilot-write-scope", [c["code"] for c in evaluation["conflicts"]])

    # 34. path overlapping a protected resource blocked
    def test_path_overlapping_protected_resource_blocked(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["artifact_observations"][0].__setitem__("target_path", "PROJECT_RULES.md")
        )
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("artifact-path-protected-overlap", [c["code"] for c in evaluation["conflicts"]])

    # 35. a protected resource equal to (or a component-prefix ancestor of)
    # an existing managed path always overlaps managed_paths, which is
    # invalid bootstrap-plan input under validate_bootstrap_plan's
    # protected/managed disjointness check (matching the planner's own
    # _require_no_protected_managed_overlap contract), not a blocked
    # evaluation.
    def test_protected_resource_equal_to_managed_path_invalid(self) -> None:
        bootstrap = _valid_bootstrap_plan()
        record = _valid_pilot_record()
        bootstrap["protected_resources"] = list(bootstrap["protected_resources"]) + ["docs/adopted-governance/core/"]
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 36. protected resource nested under a managed path is an invalid
    # bootstrap plan: any selected artifact path lives inside managed_paths
    # by construction, so a protected resource nested below such a path
    # would always overlap managed_paths, which validate_bootstrap_plan
    # rejects as invalid input (matching the planner's own
    # protected/managed disjointness contract) rather than producing a
    # blocked evaluation.
    def test_protected_resource_nested_under_managed_path_invalid(self) -> None:
        bootstrap = _valid_bootstrap_plan()
        bootstrap["protected_resources"] = list(bootstrap["protected_resources"]) + [
            "docs/adopted-governance/core/records/adaptation.json/nested"
        ]
        record = _valid_pilot_record()
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 37. selected artifact paths overlapping each other blocked
    def test_selected_paths_overlapping_each_other_blocked(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["artifact_observations"][1].__setitem__(
                "target_path", r["artifact_observations"][0]["target_path"] + "/nested.md"
            )
        )
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("artifact-path-overlap", [c["code"] for c in evaluation["conflicts"]])

    # 38. failed artifact observation blocked
    def test_failed_artifact_observation_blocked(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["artifact_observations"][0].__setitem__("status", "failed")
        )
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("artifact-observation-failed", [c["code"] for c in evaluation["conflicts"]])

    # 39. unsafe path invalid
    def test_unsafe_path_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["artifact_observations"][0].__setitem__("target_path", "docs/\x00bad.md")
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 40. Windows path invalid
    def test_windows_path_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["artifact_observations"][0].__setitem__("target_path", "C:/bad.md")
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 41. traversal path invalid
    def test_traversal_path_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["artifact_observations"][0].__setitem__(
                "target_path", "docs/../etc/passwd"
            )
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 42. directory-like path invalid
    def test_directory_like_path_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["artifact_observations"][0].__setitem__(
                "target_path", "docs/adopted-governance/core/"
            )
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)


class StageEvidenceTests(PilotFixtureMixin, unittest.TestCase):
    # 43. exact stage sequence accepted
    def test_exact_stage_sequence_accepted(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        self.assertTrue(evaluation["stage_evaluation"]["complete"])

    # 44. missing stage blocked
    def test_missing_stage_blocked(self) -> None:
        bootstrap_path, record_path = self._matched(record_mutator=lambda r: r["stage_evidence"].pop())
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("stage-missing", [c["code"] for c in evaluation["conflicts"]])

    # 45. extra stage blocked
    def test_extra_stage_blocked(self) -> None:
        def mutate(r):
            r["stage_evidence"] = list(r["stage_evidence"]) + [
                {"stage": "review-migration-plan", "status": "passed", "evidence": "design example only: extra stage"}
            ]

        bootstrap_path, record_path = self._matched(record_mutator=mutate)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("stage-extra", [c["code"] for c in evaluation["conflicts"]])

    # 46. reordered stage blocked
    def test_reordered_stage_blocked(self) -> None:
        def mutate(r):
            stages = list(r["stage_evidence"])
            stages[0], stages[1] = stages[1], stages[0]
            r["stage_evidence"] = stages

        bootstrap_path, record_path = self._matched(record_mutator=mutate)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("stage-order-mismatch", [c["code"] for c in evaluation["conflicts"]])

    # 47. failed stage blocked
    def test_failed_stage_blocked(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["stage_evidence"][0].__setitem__("status", "failed")
        )
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("stage-not-passed", [c["code"] for c in evaluation["conflicts"]])

    # 48. not-performed stage blocked
    def test_not_performed_stage_blocked(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["stage_evidence"][0].__setitem__("status", "not-performed")
        )
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("stage-not-passed", [c["code"] for c in evaluation["conflicts"]])

    # 49. duplicate stage invalid
    def test_duplicate_stage_invalid(self) -> None:
        def mutate(r):
            dup = copy.deepcopy(r["stage_evidence"][0])
            r["stage_evidence"].append(dup)

        bootstrap_path, record_path = self._matched(record_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)


class ReviewAndAssuranceTests(PilotFixtureMixin, unittest.TestCase):
    # 50. rejected diff review blocked
    def test_rejected_diff_review_blocked(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["diff_review"].__setitem__("status", "rejected")
        )
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("diff-review-not-approved", [c["code"] for c in evaluation["conflicts"]])

    # 51. missing diff review blocked
    def test_missing_diff_review_blocked(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["diff_review"].__setitem__("status", "not-performed")
        )
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("diff-review-not-approved", [c["code"] for c in evaluation["conflicts"]])

    # 52. rejected human approval blocked
    def test_rejected_human_approval_blocked(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["human_approval"].__setitem__("status", "rejected")
        )
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("human-approval-not-approved", [c["code"] for c in evaluation["conflicts"]])

    # 53. missing human approval blocked
    def test_missing_human_approval_blocked(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["human_approval"].__setitem__("status", "not-performed")
        )
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("human-approval-not-approved", [c["code"] for c in evaluation["conflicts"]])

    # 54. Standard not-required rollback accepted
    def test_standard_not_required_rollback_accepted(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        self.assertTrue(evaluation["review_evaluation"]["rollback_evidence_satisfied"])

    # 55. Standard not-required production verification accepted
    def test_standard_not_required_production_verification_accepted(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        self.assertTrue(evaluation["review_evaluation"]["production_verification_satisfied"])

    def _high_assurance_bootstrap(self) -> dict:
        """Build the exact current High Assurance bootstrap-plan contract
        (evaluator.LEVEL_CONTROLS/LEVEL_ARTIFACT_ROLES/LEVEL_STAGES), rather
        than appending High-only items after a Standard sequence: the
        High Assurance stage order interleaves new stages before
        prepare-pilot/obtain-human-approval and drops the Standard-only
        perform-triggered-specialist-review stage, so naive appending
        produces a wrong order/membership that validate_bootstrap_plan now
        rejects."""
        bootstrap = _valid_bootstrap_plan()
        bootstrap["assurance"]["selected_level"] = "high-assurance"
        bootstrap["assurance"]["minimum_required_level"] = "high-assurance"
        bootstrap["assurance"]["risk_signals"] = ["financial-activity"]
        bootstrap["assurance"]["agent_policy"] = "independent-specialist-reviews-required"
        # A production/deployment mutation is required here so that
        # production_verification_required is genuinely applicable, not
        # just asserted; see production_controls_applicable.
        bootstrap["assurance"]["mutation_scope"] = ["governance-documentation", "deployment-infrastructure"]
        bootstrap["pilot_requirements"]["rollback_evidence_required"] = True
        bootstrap["pilot_requirements"]["production_verification_required"] = True
        bootstrap["required_controls"] = list(evaluator.LEVEL_CONTROLS["high-assurance"])

        extra_roles = [
            ("independent-validation-record", "docs/adopted-governance/pilot/independent-validation.md"),
            ("security-privacy-review-record", "docs/adopted-governance/pilot/security-privacy-review.md"),
            ("rollback-plan", "docs/adopted-governance/pilot/rollback-plan.md"),
            ("migration-plan", "docs/adopted-governance/pilot/migration-plan.md"),
            ("production-verification-record", "docs/adopted-governance/pilot/production-verification.md"),
        ]
        for role, _ in extra_roles:
            bootstrap["required_artifacts"].append(
                {
                    "role": role, "owner": "target-project", "required": True,
                    "path_state": "unresolved-until-pilot",
                    "reason": "target path selection is deferred to a separately approved pilot",
                }
            )

        existing_stages = {stage["stage"]: stage for stage in bootstrap["adoption_stages"]}
        bootstrap["adoption_stages"] = [
            existing_stages.get(
                stage_id,
                {
                    "stage": stage_id, "required": True, "status": "not-performed",
                    "execution_allowed": False, "owner": "target-project",
                    "reason": "required at this assurance level",
                },
            )
            for stage_id in evaluator.LEVEL_STAGES["high-assurance"]
        ]
        return bootstrap, extra_roles

    def _high_assurance_record(self, bootstrap: dict, extra_roles) -> dict:
        record = _valid_pilot_record()
        for role, path in extra_roles:
            record["artifact_observations"].append(
                {
                    "role": role, "target_path": path, "operation": "create",
                    "content_sha256": hashlib.sha256(path.encode()).hexdigest(),
                    "status": "observed", "owner": "target-project",
                }
            )
        existing_evidence = {evidence["stage"]: evidence for evidence in record["stage_evidence"]}
        record["stage_evidence"] = [
            existing_evidence.get(
                stage["stage"],
                {"stage": stage["stage"], "status": "passed", "evidence": "design example only: extra stage evidence"},
            )
            for stage in bootstrap["adoption_stages"]
        ]
        bootstrap["pilot_write_paths"] = [item["target_path"] for item in record["artifact_observations"]]
        return record

    # 56. High Assurance missing rollback evidence blocked
    def test_high_assurance_missing_rollback_evidence_blocked(self) -> None:
        bootstrap, extra_roles = self._high_assurance_bootstrap()
        record = self._high_assurance_record(bootstrap, extra_roles)
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("rollback-evidence-missing", [c["code"] for c in evaluation["conflicts"]])

    # 57. High Assurance missing production verification blocked
    def test_high_assurance_missing_production_verification_blocked(self) -> None:
        bootstrap, extra_roles = self._high_assurance_bootstrap()
        record = self._high_assurance_record(bootstrap, extra_roles)
        record["rollback_evidence"] = {"status": "provided", "evidence": "design example only: rollback evidence provided"}
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("production-verification-missing", [c["code"] for c in evaluation["conflicts"]])

    # 58. High Assurance provided evidence accepted
    def test_high_assurance_provided_evidence_accepted(self) -> None:
        bootstrap, extra_roles = self._high_assurance_bootstrap()
        record = self._high_assurance_record(bootstrap, extra_roles)
        record["rollback_evidence"] = {"status": "provided", "evidence": "design example only: rollback evidence provided"}
        record["production_verification"] = {
            "status": "provided", "evidence": "design example only: production verification evidence provided"
        }
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertFalse(evaluation["blocked"])
        self.assertEqual(evaluation["decision"], "accepted")


class BootstrapPlanContractEnforcementTests(PilotFixtureMixin, unittest.TestCase):
    """Tests for validate_bootstrap_plan's exact assurance-derivation,
    exact-order control/role/stage sequence, pilot-requirement, conflict-
    shape, and approval-requirement enforcement added in this corrective
    round."""

    # wrong derived minimum_required_level rejected
    def test_wrong_minimum_required_level_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b["assurance"].__setitem__("minimum_required_level", "high-assurance")
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # wrong classification_sufficient rejected
    def test_wrong_classification_sufficient_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b["assurance"].__setitem__("classification_sufficient", False)
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # wrong agent_policy rejected
    def test_wrong_agent_policy_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b["assurance"].__setitem__("agent_policy", "primary-agent-only")
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # unknown risk signal rejected
    def test_unknown_risk_signal_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b["assurance"].__setitem__("risk_signals", ["not-a-real-signal"])
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # duplicate risk signal rejected
    def test_duplicate_risk_signal_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b["assurance"].__setitem__("risk_signals", ["production", "production"])
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # contradictory risk signals rejected
    def test_contradictory_risk_signals_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b["assurance"].__setitem__(
                "risk_signals", ["prototype-only", "production"]
            )
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # missing required control rejected
    def test_missing_required_control_invalid(self) -> None:
        def mutate(b):
            controls = list(b["required_controls"])
            controls.pop()
            b["required_controls"] = controls

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # reordered required control rejected
    def test_reordered_required_control_invalid(self) -> None:
        def mutate(b):
            controls = list(b["required_controls"])
            controls[0], controls[1] = controls[1], controls[0]
            b["required_controls"] = controls

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # a Standard bootstrap plan using the High Assurance required_controls
    # sequence is invalid: the exact sequence is level-bound, not just any
    # valid sequence for some level
    def test_high_assurance_controls_on_standard_plan_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b.__setitem__(
                "required_controls", list(evaluator.LEVEL_CONTROLS["high-assurance"])
            )
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # required_artifacts using the Standard-level role sequence for a
    # High Assurance plan (fewer roles than required) is invalid
    def test_standard_role_sequence_for_high_assurance_invalid(self) -> None:
        bootstrap, extra_roles = self._high_assurance_bootstrap_helper()
        bootstrap["required_artifacts"] = [
            {
                "role": role, "owner": "target-project", "required": True,
                "path_state": "unresolved-until-pilot",
                "reason": "target path selection is deferred to a separately approved pilot",
            }
            for role in evaluator.LEVEL_ARTIFACT_ROLES["standard"]
        ]
        record = _valid_pilot_record()
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    def _high_assurance_bootstrap_helper(self):
        rat = ReviewAndAssuranceTests("test_high_assurance_provided_evidence_accepted")
        return rat._high_assurance_bootstrap()

    # a High Assurance plan retaining the Standard-only
    # perform-triggered-specialist-review stage is invalid
    def test_high_assurance_with_standard_only_stage_invalid(self) -> None:
        bootstrap, extra_roles = self._high_assurance_bootstrap_helper()
        stages = list(bootstrap["adoption_stages"])
        stages.insert(
            -2,
            {
                "stage": "perform-triggered-specialist-review", "required": True, "status": "not-performed",
                "execution_allowed": False, "owner": "target-project", "reason": "required at this assurance level",
            },
        )
        bootstrap["adoption_stages"] = stages
        record = _valid_pilot_record()
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # a High Assurance plan with a stage appended after
    # obtain-human-approval (violating the exact required order) is invalid
    def test_high_assurance_stage_appended_after_human_approval_invalid(self) -> None:
        bootstrap, extra_roles = self._high_assurance_bootstrap_helper()
        bootstrap["adoption_stages"] = list(bootstrap["adoption_stages"]) + [
            {
                "stage": "review-migration-plan", "required": True, "status": "not-performed",
                "execution_allowed": False, "owner": "target-project", "reason": "required at this assurance level",
            }
        ]
        record = _valid_pilot_record()
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # High Assurance pilot_requirements.rollback_evidence_required must be
    # exactly True; False is invalid input, not merely a stricter block
    def test_high_assurance_rollback_required_false_invalid(self) -> None:
        bootstrap, extra_roles = self._high_assurance_bootstrap_helper()
        bootstrap["pilot_requirements"]["rollback_evidence_required"] = False
        record = self._high_assurance_record_helper(bootstrap, extra_roles)
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # Standard pilot_requirements.rollback_evidence_required must be
    # exactly False; True is invalid input for Standard
    def test_standard_rollback_required_true_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b["pilot_requirements"].__setitem__("rollback_evidence_required", True)
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    def _high_assurance_record_helper(self, bootstrap, extra_roles):
        rat = ReviewAndAssuranceTests("test_high_assurance_provided_evidence_accepted")
        return rat._high_assurance_record(bootstrap, extra_roles)

    # malformed approval_requirements (missing key) rejected
    def test_malformed_approval_requirements_invalid(self) -> None:
        def mutate(b):
            approvals = dict(b["approval_requirements"])
            del approvals["require_pilot_approval"]
            b["approval_requirements"] = approvals

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # approval_requirements with a wrong const value rejected
    def test_approval_requirements_wrong_const_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b["approval_requirements"].__setitem__("require_human_approval", False)
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # a bootstrap conflict with a control-character subject is rejected
    def test_bootstrap_conflict_unsafe_subject_invalid(self) -> None:
        def mutate(b):
            b["conflicts"] = [
                {
                    "code": "source-plan-conflict", "source": "adaptation-plan",
                    "subject": "docs/\x00bad.md", "reason": "synthetic source conflict for this test",
                }
            ]
            b["blocked"] = True

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # a bootstrap conflict with a command-like reason is rejected
    def test_bootstrap_conflict_unsafe_reason_invalid(self) -> None:
        def mutate(b):
            b["conflicts"] = [
                {
                    "code": "source-plan-conflict", "source": "adaptation-plan",
                    "subject": "docs/adopted-governance/core/",
                    "reason": "rm -rf /; synthetic",
                }
            ]
            b["blocked"] = True

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # a bootstrap conflict with a malformed code is rejected
    def test_bootstrap_conflict_unknown_code_invalid(self) -> None:
        def mutate(b):
            b["conflicts"] = [
                {
                    "code": "not-a-real-code", "source": "adaptation-plan",
                    "subject": "docs/adopted-governance/core/",
                    "reason": "synthetic source conflict for this test",
                }
            ]
            b["blocked"] = True

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # a bootstrap plan claiming insufficient classification without being
    # itself blocked is invalid input: an accepted-yet-insufficient
    # evaluation must be structurally impossible
    def test_insufficient_classification_not_blocked_invalid(self) -> None:
        def mutate(b):
            b["assurance"]["selected_level"] = "lite"
            b["assurance"]["classification_sufficient"] = False
            # deliberately leave blocked=False, which is contradictory input

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # a valid source-plan-conflict's subject and reason are preserved
    # exactly (not replaced by a generic fallback) in the propagated
    # source-bootstrap-plan-blocked evaluation conflict
    def test_source_conflict_subject_and_reason_preserved_exactly(self) -> None:
        subject = "docs/adopted-governance/core/"
        reason = "design example only: a specific, distinguishing conflict reason"

        def mutate(b):
            b["conflicts"] = [
                {"code": "source-plan-conflict", "source": "adaptation-plan", "subject": subject, "reason": reason}
            ]
            b["blocked"] = True

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        propagated = [c for c in evaluation["conflicts"] if c["code"] == "source-bootstrap-plan-blocked"]
        self.assertEqual(len(propagated), 1)
        self.assertEqual(propagated[0]["subject"], subject)
        self.assertEqual(propagated[0]["reason"], reason)

    # generated artifact-path-* conflict reasons never interpolate the raw
    # supplied path value; a path containing shell-metacharacter-like
    # punctuation must not appear in the reason text
    def test_generated_conflict_reasons_do_not_interpolate_paths(self) -> None:
        bootstrap_path, record_path = self._matched(
            record_mutator=lambda r: r["artifact_observations"][0].__setitem__("target_path", "PROJECT_RULES.md")
        )
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        for conflict in evaluation["conflicts"]:
            if conflict["code"] in (
                "artifact-path-outside-managed-scope", "artifact-path-protected-overlap", "artifact-path-overlap",
            ):
                self.assertNotIn("PROJECT_RULES.md", conflict["reason"])

    # every generated conflict reason (across a representative blocked
    # scenario) independently passes the shared safe-prose contract
    def test_all_generated_conflict_reasons_are_safe_prose(self) -> None:
        def mutate(r):
            r["artifact_observations"][0].__setitem__("target_path", "PROJECT_RULES.md")
            r["stage_evidence"][0].__setitem__("status", "failed")
            r["diff_review"].__setitem__("status", "rejected")
            r["human_approval"].__setitem__("status", "rejected")

        bootstrap_path, record_path = self._matched(record_mutator=mutate)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["conflicts"])
        for conflict in evaluation["conflicts"]:
            evaluator._require_safe_prose_item("conflict.reason", conflict["reason"])


class HarnessSourceAndProfileContractTests(PilotFixtureMixin, unittest.TestCase):
    """Tests for complete harness_source validation, the
    source_plan_mode<->selected_profiles relationship, classification
    evidence bounds/uniqueness, and the assurance-level-below-minimum
    conflict relationship added in this corrective round."""

    # harness_source.repository malformed rejected
    def test_malformed_harness_source_repository_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b["harness_source"].__setitem__("repository", "not-owner-slash-name")
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # harness_source.version malformed rejected
    def test_malformed_harness_source_version_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b["harness_source"].__setitem__("version", "not-a-version")
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # harness_source.commit malformed rejected
    def test_malformed_harness_source_commit_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b["harness_source"].__setitem__("commit", "deadbeef")
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # Core-only plan with a non-empty selected profile rejected
    def test_core_only_with_selected_profile_invalid(self) -> None:
        def mutate(b):
            b["selected_profiles"] = [
                {"profile_id": "python", "profile_version": "0.1.0", "selection_evidence": ["design example only"]}
            ]

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # a source_plan_mode other than 'core-only' rejected (the profile
    # system was removed, so a profile-aware plan is never accepted)
    def test_profile_aware_source_plan_mode_invalid(self) -> None:
        bootstrap = _valid_bootstrap_plan()
        bootstrap["source_plan_mode"] = "profile-aware"
        record = _valid_pilot_record()
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        with self.assertRaisesRegex(evaluator.EvaluatorInputError, "source_plan_mode"):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 13 classification-evidence items (over the max of 12) rejected
    def test_thirteen_classification_evidence_items_invalid(self) -> None:
        def mutate(b):
            b["assurance"]["classification_evidence"] = [f"design example only: item {i}" for i in range(13)]

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # duplicate classification evidence rejected
    def test_duplicate_classification_evidence_invalid(self) -> None:
        def mutate(b):
            b["assurance"]["classification_evidence"] = ["design example only: same", "design example only: same"]

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # unsafe classification evidence rejected without echoing the value
    def test_unsafe_classification_evidence_invalid_no_echo(self) -> None:
        def mutate(b):
            b["assurance"]["classification_evidence"] = ["api_key: sk-synthetic-example-secret-value"]

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        try:
            evaluator.generate_evaluation(bootstrap_path, record_path)
            self.fail("expected EvaluatorInputError")
        except evaluator.EvaluatorInputError as exc:
            self.assertNotIn("sk-synthetic-example-secret-value", str(exc))

    # sufficient classification with an assurance-level-below-minimum
    # conflict present is rejected
    def test_sufficient_classification_with_assurance_conflict_invalid(self) -> None:
        def mutate(b):
            b["conflicts"] = [
                {
                    "code": "assurance-level-below-minimum", "source": "assurance-contract",
                    "subject": "standard", "reason": "design example only: synthetic assurance conflict",
                }
            ]
            b["blocked"] = True

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    @staticmethod
    def _make_insufficient(b: dict) -> None:
        """Mutate the Standard-level fixture so classification becomes
        insufficient (selected 'standard' < minimum 'high-assurance')
        without disturbing the already-valid Standard required_controls/
        required_artifacts/adoption_stages/pilot_requirements/agent_policy
        sequences, so only the assurance-conflict relationship is under
        test."""
        b["assurance"]["risk_signals"] = ["financial-activity"]
        b["assurance"]["minimum_required_level"] = "high-assurance"
        b["assurance"]["classification_sufficient"] = False

    # insufficient classification without an assurance conflict is rejected
    def test_insufficient_classification_without_assurance_conflict_invalid(self) -> None:
        def mutate(b):
            self._make_insufficient(b)
            b["blocked"] = True
            b["conflicts"] = []

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # insufficient classification with only a source-plan conflict (no
    # assurance-level conflict) is rejected
    def test_insufficient_classification_only_source_conflict_invalid(self) -> None:
        def mutate(b):
            self._make_insufficient(b)
            b["blocked"] = True
            b["conflicts"] = [
                {
                    "code": "source-plan-conflict", "source": "adaptation-plan",
                    "subject": "docs/adopted-governance/core/",
                    "reason": "design example only: synthetic source conflict",
                }
            ]

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # wrong assurance-conflict subject (not exactly assurance.selected_level) rejected
    def test_wrong_assurance_conflict_subject_invalid(self) -> None:
        def mutate(b):
            self._make_insufficient(b)
            b["blocked"] = True
            b["conflicts"] = [
                {
                    "code": "assurance-level-below-minimum", "source": "assurance-contract",
                    "subject": "high-assurance", "reason": "design example only: synthetic assurance conflict",
                }
            ]

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # duplicate assurance-level-below-minimum conflicts rejected
    def test_duplicate_assurance_conflicts_invalid(self) -> None:
        def mutate(b):
            self._make_insufficient(b)
            b["blocked"] = True
            conflict = {
                "code": "assurance-level-below-minimum", "source": "assurance-contract",
                "subject": "standard", "reason": "design example only: synthetic assurance conflict",
            }
            b["conflicts"] = [conflict, dict(conflict)]

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # a valid insufficient-classification plan with exactly one correctly
    # shaped assurance-level-below-minimum conflict remains a blocked
    # (not invalid) evaluation, and a coexisting source-plan conflict is
    # permitted alongside it
    def test_valid_insufficient_classification_remains_blocked(self) -> None:
        def mutate(b):
            self._make_insufficient(b)
            b["blocked"] = True
            b["conflicts"] = [
                {
                    "code": "assurance-level-below-minimum", "source": "assurance-contract",
                    "subject": "standard", "reason": "design example only: synthetic assurance conflict",
                },
                {
                    "code": "source-plan-conflict", "source": "adaptation-plan",
                    "subject": "docs/adopted-governance/core/",
                    "reason": "design example only: synthetic source conflict",
                },
            ]

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertEqual(evaluation["decision"], "blocked")

    # bootstrap protected path with a C0 control character is rejected
    def test_bootstrap_protected_path_c0_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b.__setitem__(
                "protected_resources", list(b["protected_resources"]) + ["docs/local-notes/\x01bad.md"]
            )
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # bootstrap managed path with a BOM is rejected
    def test_bootstrap_managed_path_bom_invalid(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b.__setitem__(
                "managed_paths", list(b["managed_paths"]) + ["docs/﻿bom/"]
            )
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # the strengthened source planner's own path helper continues to
    # accept the checked-in bootstrap example's paths (regression guard)
    def test_strengthened_planner_output_remains_accepted(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        self.assertEqual(evaluation["decision"], "accepted")


class SourceConflictManagedPathMembershipTests(PilotFixtureMixin, unittest.TestCase):
    """A source-plan-conflict subject must be exactly one entry in the
    bootstrap plan's already-validated managed_paths, not merely any safe
    repository-relative path."""

    def _managed_path(self, bootstrap: dict) -> str:
        return bootstrap["managed_paths"][0]

    # 1. subject equal to a managed path is accepted
    def test_managed_path_subject_accepted(self) -> None:
        def mutate(b):
            b["conflicts"] = [
                {
                    "code": "source-plan-conflict", "source": "adaptation-plan",
                    "subject": self._managed_path(b), "reason": "design example only: synthetic",
                }
            ]
            b["blocked"] = True

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertEqual(evaluation["decision"], "blocked")

    # 2. a directory-style managed path subject (trailing slash) is accepted
    def test_directory_style_managed_path_subject_accepted(self) -> None:
        bootstrap = _valid_bootstrap_plan()
        self.assertTrue(bootstrap["managed_paths"][0].endswith("/"))
        record = _valid_pilot_record()
        bootstrap["conflicts"] = [
            {
                "code": "source-plan-conflict", "source": "adaptation-plan",
                "subject": bootstrap["managed_paths"][0], "reason": "design example only: synthetic",
            }
        ]
        bootstrap["blocked"] = True
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])

    # 3. a safe but unrelated (not a managed path) subject is rejected
    def test_unrelated_safe_subject_rejected(self) -> None:
        def mutate(b):
            b["conflicts"] = [
                {
                    "code": "source-plan-conflict", "source": "adaptation-plan",
                    "subject": "docs/unrelated-path/not-managed.md", "reason": "design example only: synthetic",
                }
            ]
            b["blocked"] = True

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # 4/5/6/7/8. unrelated subject rejection exits 1 with empty stdout,
    # property-specific stderr, and no echo of the rejected subject or its
    # escaped/repr form
    def test_unrelated_subject_cli_behavior(self) -> None:
        unrelated = "docs/unrelated-SYNTHETIC-marker/file.md"

        def mutate(b):
            b["conflicts"] = [
                {
                    "code": "source-plan-conflict", "source": "adaptation-plan",
                    "subject": unrelated, "reason": "design example only: synthetic",
                }
            ]
            b["blocked"] = True

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        result = self._run_cli(bootstrap_path, record_path)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("conflicts[0].subject", result.stderr)
        self.assertIn("managed_paths", result.stderr)
        self.assertNotIn(unrelated, result.stderr)
        self.assertNotIn("SYNTHETIC", result.stderr)
        self.assertNotIn(repr(unrelated), result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    # 9. source conflict subject/reason propagation remains exact under the
    # new managed-path membership requirement
    def test_managed_path_subject_reason_preserved_exactly(self) -> None:
        reason = "design example only: a specific, distinguishing conflict reason"

        def mutate(b):
            b["conflicts"] = [
                {
                    "code": "source-plan-conflict", "source": "adaptation-plan",
                    "subject": self._managed_path(b), "reason": reason,
                }
            ]
            b["blocked"] = True

        bootstrap = _valid_bootstrap_plan()
        mutate(bootstrap)
        record = _valid_pilot_record()
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        propagated = [c for c in evaluation["conflicts"] if c["code"] == "source-bootstrap-plan-blocked"]
        self.assertEqual(len(propagated), 1)
        self.assertEqual(propagated[0]["subject"], bootstrap["managed_paths"][0])
        self.assertEqual(propagated[0]["reason"], reason)

    # 10. a source conflict (managed-path subject) plus a valid assurance
    # conflict remains a valid blocked evaluation
    def test_managed_path_source_conflict_plus_assurance_conflict_valid(self) -> None:
        def mutate(b):
            b["assurance"]["risk_signals"] = ["financial-activity"]
            b["assurance"]["minimum_required_level"] = "high-assurance"
            b["assurance"]["classification_sufficient"] = False
            b["blocked"] = True
            b["conflicts"] = [
                {
                    "code": "assurance-level-below-minimum", "source": "assurance-contract",
                    "subject": "standard", "reason": "design example only: synthetic assurance conflict",
                },
                {
                    "code": "source-plan-conflict", "source": "adaptation-plan",
                    "subject": self._managed_path(b), "reason": "design example only: synthetic source conflict",
                },
            ]

        bootstrap_path, record_path = self._matched(bootstrap_mutator=mutate)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertEqual(evaluation["decision"], "blocked")


class ConflictSubjectSchemaCoverageTests(unittest.TestCase):
    """Structural, no-jsonschema-package coverage proving every runtime
    conflict subject the evaluator can emit is representable by the
    pilot-evaluation output schema's $defs.conflict_subject pattern, and
    that the schema's assurance-rank relationship matches the runtime."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = json.loads(PILOT_EVALUATION_SCHEMA_PATH.read_text(encoding="utf-8"))
        cls.subject_pattern = re.compile(cls.schema["$defs"]["conflict_subject"]["pattern"])

    # a valid artifact path longer than 1024 characters remains representable
    def test_long_path_representable(self) -> None:
        long_path = "docs/" + ("a" * 1200) + ".md"
        self.assertTrue(self.subject_pattern.match(long_path))

    # a valid path with a leading ordinary space remains representable
    def test_leading_space_path_representable(self) -> None:
        self.assertTrue(self.subject_pattern.match(" docs/leading-space.md"))

    # a valid path with a trailing ordinary space remains representable
    def test_trailing_space_path_representable(self) -> None:
        self.assertTrue(self.subject_pattern.match("docs/trailing-space.md "))

    # source-bootstrap conflict path subjects remain representable
    def test_source_conflict_path_subject_representable(self) -> None:
        self.assertTrue(self.subject_pattern.match("docs/adopted-governance/core/records/adaptation.json"))
        self.assertTrue(self.subject_pattern.match("docs/adopted-governance/core/"))

    # artifact-role, stage, assurance-level, review-field, and "unknown"
    # subjects remain representable
    def test_non_path_subject_categories_representable(self) -> None:
        for subject in (
            "repository-rules", "run-focused-validation", "lite", "standard", "high-assurance",
            "diff_review", "human_approval", "rollback_evidence", "production_verification", "unknown",
        ):
            self.assertTrue(self.subject_pattern.match(subject), msg=subject)

    # C0 control characters and BOM remain rejected
    def test_control_character_and_bom_subjects_rejected(self) -> None:
        for subject in ("docs/\x00bad.md", "docs/\x1fbad.md", "﻿docs/bad.md"):
            self.assertIsNone(self.subject_pattern.match(subject), msg=repr(subject))

    def _accepted_then(self):
        for branch in self.schema["allOf"]:
            if branch.get("if", {}).get("properties", {}).get("decision", {}).get("const") == "accepted":
                return branch["then"]
        return None

    def _rank_branch(self, selected: str, minimum: str):
        for branch in self.schema["allOf"]:
            cond = branch.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {})
            if cond.get("selected_level", {}).get("const") == selected and cond.get("minimum_required_level", {}).get("const") == minimum:
                return branch["then"]["properties"]["assurance"]["properties"]["classification_sufficient"]["const"]
        return None

    # schema rejects Lite-selected/Standard-minimum/true
    def test_rank_relationship_rejects_lite_standard_true(self) -> None:
        self.assertFalse(self._rank_branch("lite", "standard"))

    # schema rejects Lite-selected/High-minimum/true
    def test_rank_relationship_rejects_lite_high_true(self) -> None:
        self.assertFalse(self._rank_branch("lite", "high-assurance"))

    # schema rejects Standard-selected/High-minimum/true
    def test_rank_relationship_rejects_standard_high_true(self) -> None:
        self.assertFalse(self._rank_branch("standard", "high-assurance"))

    # valid rank combinations remain permitted (sufficient forced true)
    def test_rank_relationship_permits_valid_combinations(self) -> None:
        for selected, minimum in (("lite", "lite"), ("standard", "standard"), ("high-assurance", "high-assurance"), ("standard", "lite"), ("high-assurance", "standard")):
            self.assertTrue(self._rank_branch(selected, minimum), msg=(selected, minimum))

    # code/source relationship: source-bootstrap-plan-blocked <-> bootstrap-plan
    def test_conflict_code_source_relationship_encoded(self) -> None:
        conflict_allof = self.schema["$defs"]["conflict_item"]["allOf"]
        blocked_branch = next(
            b for b in conflict_allof
            if b["if"].get("properties", {}).get("code", {}).get("const") == "source-bootstrap-plan-blocked"
        )
        self.assertEqual(blocked_branch["then"]["properties"]["source"]["const"], "bootstrap-plan")
        other_branch = next(b for b in conflict_allof if "not" in b["if"])
        self.assertEqual(other_branch["then"]["properties"]["source"]["const"], "pilot-record")

    def _subject_branches_for_code(self, code: str):
        conflict_allof = self.schema["$defs"]["conflict_item"]["allOf"]
        branches = []
        for branch in conflict_allof:
            code_prop = branch.get("if", {}).get("properties", {}).get("code", {})
            codes = [code_prop["const"]] if "const" in code_prop else list(code_prop.get("enum", []))
            subject_schema = branch.get("then", {}).get("properties", {}).get("subject")
            if code in codes and subject_schema is not None:
                branches.append(subject_schema)
        return branches

    # exact code-to-subject mapping exists for all 15 conflict codes; no
    # code falls through to only the broad generic conflict_subject base
    def test_all_conflict_codes_have_exact_subject_mapping(self) -> None:
        all_codes = self.schema["$defs"]["conflict_item"]["properties"]["code"]["enum"]
        for code in all_codes:
            branches = self._subject_branches_for_code(code)
            self.assertEqual(len(branches), 1, msg=f"{code} must have exactly one subject-mapping branch")

    # artifact-role-missing/extra reference the closed artifact_role enum,
    # so arbitrary prose can never satisfy it
    def test_artifact_role_codes_use_closed_enum_not_prose(self) -> None:
        for code in ("artifact-role-missing", "artifact-role-extra"):
            subject_schema = self._subject_branches_for_code(code)[0]
            self.assertEqual(subject_schema, {"$ref": "#/$defs/artifact_role"})
            artifact_role_def = self.schema["$defs"]["artifact_role"]
            self.assertIn("enum", artifact_role_def)
            self.assertNotIn("some arbitrary prose subject", artifact_role_def["enum"])

    # artifact path conflict codes reference safe_repo_relative_file_path,
    # which forbids a directory-only trailing slash
    def test_artifact_path_codes_reject_directory_only_trailing_slash(self) -> None:
        file_path_pattern = re.compile(self.schema["$defs"]["safe_repo_relative_file_path"]["pattern"])
        for code in (
            "artifact-path-outside-managed-scope", "artifact-path-protected-overlap",
            "artifact-path-overlap", "artifact-observation-failed",
        ):
            subject_schema = self._subject_branches_for_code(code)[0]
            self.assertEqual(subject_schema, {"$ref": "#/$defs/safe_repo_relative_file_path"})
        self.assertIsNone(file_path_pattern.match("docs/directory-only/"))
        self.assertTrue(file_path_pattern.match("docs/directory-only/file.md"))

    # stage conflict codes reference the closed stage_id enum, so arbitrary
    # text can never satisfy them
    def test_stage_codes_use_closed_enum_not_arbitrary_text(self) -> None:
        for code in ("stage-missing", "stage-extra", "stage-not-passed"):
            subject_schema = self._subject_branches_for_code(code)[0]
            self.assertEqual(subject_schema, {"$ref": "#/$defs/stage_id"})
        stage_id_def = self.schema["$defs"]["stage_id"]
        self.assertIn("enum", stage_id_def)
        self.assertNotIn("some arbitrary stage text", stage_id_def["enum"])

    # stage-order-mismatch permits the exact literal 'unknown' in addition
    # to a real stage_id
    def test_stage_order_mismatch_permits_unknown(self) -> None:
        subject_schema = self._subject_branches_for_code("stage-order-mismatch")[0]
        any_of = subject_schema.get("anyOf", [])
        self.assertIn({"$ref": "#/$defs/stage_id"}, any_of)
        self.assertIn({"const": "unknown"}, any_of)

    # each review conflict code requires its exact field-name const
    def test_review_codes_require_exact_field_name(self) -> None:
        expected = {
            "diff-review-not-approved": "diff_review",
            "human-approval-not-approved": "human_approval",
            "rollback-evidence-missing": "rollback_evidence",
            "production-verification-missing": "production_verification",
        }
        for code, field_name in expected.items():
            subject_schema = self._subject_branches_for_code(code)[0]
            self.assertEqual(subject_schema, {"const": field_name})

    # source-bootstrap-plan-blocked permits both a managed directory path
    # and an assurance-level identifier via anyOf (not oneOf, since an
    # assurance-level string also satisfies the generic path syntax)
    def test_source_bootstrap_permits_managed_directory_and_assurance_level(self) -> None:
        subject_schema = self._subject_branches_for_code("source-bootstrap-plan-blocked")[0]
        self.assertIn("anyOf", subject_schema)
        any_of = subject_schema["anyOf"]
        self.assertIn({"$ref": "#/$defs/safe_repo_relative_path"}, any_of)
        self.assertIn({"enum": ["lite", "standard", "high-assurance"]}, any_of)
        path_pattern = re.compile(self.schema["$defs"]["safe_repo_relative_path"]["pattern"])
        self.assertTrue(path_pattern.match("docs/adopted-governance/core/"))


class LevelSequenceRegressionTests(PilotFixtureMixin, unittest.TestCase):
    """Regression coverage proving the exact Lite/Standard/High Assurance
    control/role/stage sequences remain independently enforceable at every
    level, not only High Assurance."""

    def _lite_bootstrap_and_record(self):
        bootstrap = _valid_bootstrap_plan()
        bootstrap["assurance"]["selected_level"] = "lite"
        bootstrap["assurance"]["minimum_required_level"] = "lite"
        bootstrap["assurance"]["risk_signals"] = ["non-production"]
        bootstrap["assurance"]["agent_policy"] = "primary-agent-only"
        bootstrap["required_controls"] = list(evaluator.LEVEL_CONTROLS["lite"])
        lite_roles = set(evaluator.LEVEL_ARTIFACT_ROLES["lite"])
        bootstrap["required_artifacts"] = [a for a in bootstrap["required_artifacts"] if a["role"] in lite_roles]
        lite_stages = set(evaluator.LEVEL_STAGES["lite"])
        bootstrap["adoption_stages"] = [s for s in bootstrap["adoption_stages"] if s["stage"] in lite_stages]

        record = _valid_pilot_record()
        record["artifact_observations"] = [o for o in record["artifact_observations"] if o["role"] in lite_roles]
        record["stage_evidence"] = [e for e in record["stage_evidence"] if e["stage"] in lite_stages]
        bootstrap["pilot_write_paths"] = [item["target_path"] for item in record["artifact_observations"]]
        return bootstrap, record

    # exact Lite sequence accepted
    def test_exact_lite_sequence_accepted(self) -> None:
        bootstrap, record = self._lite_bootstrap_and_record()
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertFalse(evaluation["blocked"])
        self.assertEqual(evaluation["decision"], "accepted")
        self.assertEqual(evaluation["assurance"]["selected_level"], "lite")

    # exact Standard sequence accepted (checked-in example)
    def test_exact_standard_sequence_accepted(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        self.assertFalse(evaluation["blocked"])
        self.assertEqual(evaluation["assurance"]["selected_level"], "standard")


class SourceBlockingTests(PilotFixtureMixin, unittest.TestCase):
    def _blocked_bootstrap(self) -> dict:
        bootstrap = _valid_bootstrap_plan()
        bootstrap["conflicts"] = [
            {
                "code": "source-plan-conflict", "source": "adaptation-plan",
                "subject": "docs/adopted-governance/core/", "reason": "synthetic source conflict for this test",
            }
        ]
        bootstrap["blocked"] = True
        return bootstrap

    # 59. blocked bootstrap plan propagates a blocked evaluation
    def test_blocked_bootstrap_plan_propagates_blocked_evaluation(self) -> None:
        bootstrap = self._blocked_bootstrap()
        record = _valid_pilot_record()
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertEqual(evaluation["decision"], "blocked")

    # 60. source conflict remains represented
    def test_source_conflict_remains_represented(self) -> None:
        bootstrap = self._blocked_bootstrap()
        record = _valid_pilot_record()
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        codes = [(c["code"], c["source"]) for c in evaluation["conflicts"]]
        self.assertIn(("source-bootstrap-plan-blocked", "bootstrap-plan"), codes)

    # 61. accepted result is impossible when source is blocked
    def test_accepted_result_impossible_when_source_blocked(self) -> None:
        bootstrap = self._blocked_bootstrap()
        record = _valid_pilot_record()
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertNotEqual(evaluation["decision"], "accepted")


class OutputContractTests(PilotFixtureMixin, unittest.TestCase):
    # 62. conflicts sorted by (code, subject, source)
    def test_conflicts_sorted_deterministically(self) -> None:
        def mutate(r):
            r["artifact_observations"].pop()
            r["stage_evidence"].pop()

        bootstrap_path, record_path = self._matched(record_mutator=mutate)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        keys = [(c["code"], c["subject"], c["source"]) for c in evaluation["conflicts"]]
        self.assertEqual(keys, sorted(keys))

    # 63. required roles preserve bootstrap order
    def test_required_roles_preserve_bootstrap_order(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        bootstrap = _load(BOOTSTRAP_PLAN_EXAMPLE)
        expected = [a["role"] for a in bootstrap["required_artifacts"]]
        self.assertEqual(evaluation["artifact_evaluation"]["required_roles"], expected)

    # 64. required stages preserve bootstrap order
    def test_required_stages_preserve_bootstrap_order(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        bootstrap = _load(BOOTSTRAP_PLAN_EXAMPLE)
        expected = [s["stage"] for s in bootstrap["adoption_stages"]]
        self.assertEqual(evaluation["stage_evaluation"]["required_stages"], expected)

    # 65. selected paths preserve required-role order
    def test_selected_paths_preserve_required_role_order(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        roles = [p["role"] for p in evaluation["artifact_evaluation"]["selected_paths"]]
        self.assertEqual(roles, evaluation["artifact_evaluation"]["required_roles"])

    # 66. deterministic output across repeated runs
    def test_deterministic_output(self) -> None:
        first = evaluator.render_evaluation(evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE))
        second = evaluator.render_evaluation(evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE))
        self.assertEqual(first, second)

    # 67. unrelated-CWD output is byte-for-byte identical
    def test_unrelated_cwd_output_matches(self) -> None:
        root_result = subprocess.run(
            [
                sys.executable, str(EVALUATOR_SCRIPT),
                "--bootstrap-plan", str(BOOTSTRAP_PLAN_EXAMPLE),
                "--pilot-record", str(PILOT_RECORD_EXAMPLE),
            ],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"}, cwd=str(REPO_ROOT),
        )
        with tempfile.TemporaryDirectory() as unrelated_cwd:
            other_result = subprocess.run(
                [
                    sys.executable, str(EVALUATOR_SCRIPT),
                    "--bootstrap-plan", str(BOOTSTRAP_PLAN_EXAMPLE),
                    "--pilot-record", str(PILOT_RECORD_EXAMPLE),
                ],
                capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"}, cwd=unrelated_cwd,
            )
        self.assertEqual(root_result.returncode, 0)
        self.assertEqual(other_result.returncode, 0)
        self.assertEqual(root_result.stdout, other_result.stdout)

    # 68. checked-in evaluation example regenerates byte-for-byte
    def test_checked_in_evaluation_example_regenerates(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        rendered = evaluator.render_evaluation(evaluation)
        self.assertEqual(rendered, PILOT_EVALUATION_EXAMPLE.read_text(encoding="utf-8"))

    # 69. accepted exit status 0
    def test_accepted_exit_status_zero(self) -> None:
        result = self._run_cli(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        self.assertEqual(result.returncode, 0)

    # 70. blocked exit status 2
    def test_blocked_exit_status_two(self) -> None:
        bootstrap_path, record_path = self._matched(record_mutator=lambda r: r["artifact_observations"].pop())
        result = self._run_cli(bootstrap_path, record_path)
        self.assertEqual(result.returncode, 2)

    # 71. invalid exit status 1
    def test_invalid_exit_status_one(self) -> None:
        bootstrap_path = self._write("bootstrap.json", _valid_bootstrap_plan())
        record = _valid_pilot_record()
        record["source"]["bootstrap_adoption_plan_sha256"] = "0" * 64
        record_path = self._write("record.json", record)
        result = self._run_cli(bootstrap_path, record_path)
        self.assertEqual(result.returncode, 1)

    # 72. one trailing newline
    def test_one_trailing_newline(self) -> None:
        result = self._run_cli(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        self.assertTrue(result.stdout.endswith("\n"))
        self.assertFalse(result.stdout.endswith("\n\n"))

    # 73. UTF-8 output
    def test_utf8_output(self) -> None:
        result = subprocess.run(
            [
                sys.executable, str(EVALUATOR_SCRIPT),
                "--bootstrap-plan", str(BOOTSTRAP_PLAN_EXAMPLE),
                "--pilot-record", str(PILOT_RECORD_EXAMPLE),
            ],
            capture_output=True, env={"PYTHONDONTWRITEBYTECODE": "1"},
        )
        result.stdout.decode("utf-8")

    # 74. evaluator side-effect flags all false
    def test_side_effect_flags_all_false(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        for key in ("target_access_performed", "writes_performed", "commands_executed", "installation_performed"):
            self.assertFalse(evaluation[key])

    # 75. evidence-scope independent-observation flags all false
    def test_evidence_scope_flags_all_false(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        scope = evaluation["evidence_scope"]
        self.assertEqual(scope["source"], "supplied-pilot-record")
        for key in ("independently_observed", "target_state_verified", "git_state_verified", "production_runtime_verified"):
            self.assertFalse(scope[key])


class BranchContractRegressionTests(PilotFixtureMixin, unittest.TestCase):
    """Direct CLI and Git-oracle regression coverage for the exact-HEAD and
    task/default-branch-equality boundary in the pilot-record contract.
    The runtime (`_is_valid_git_branch_name`, the exact `==` comparison in
    generate_evaluation) and both task_branch schema definitions are a
    fixed, already-corrected contract this class only re-proves at the
    CLI/schema-structure level; it does not change runtime behavior."""

    # exact HEAD: real CLI invocation, not merely the helper function
    def test_cli_exact_head_task_branch_rejected(self) -> None:
        bootstrap_path, record_path = self._matched(record_mutator=lambda r: r.__setitem__("task_branch", "HEAD"))
        result = self._run_cli(bootstrap_path, record_path)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("pilot-record.task_branch", result.stderr)
        self.assertNotIn("HEAD", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("internal error", result.stderr)

    # task branch equal to default branch: real CLI invocation
    def test_cli_task_branch_equals_default_branch_rejected(self) -> None:
        bootstrap = _valid_bootstrap_plan()
        self.assertEqual(bootstrap["target_project"]["default_branch"], "main")
        record = _valid_pilot_record()
        record["task_branch"] = "main"
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        result = self._run_cli(bootstrap_path, record_path)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("task_branch", result.stderr)
        self.assertIn("default_branch", result.stderr)
        self.assertNotIn('"blocked"', result.stderr)
        self.assertNotIn('"decision"', result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("internal error", result.stderr)

    # exact, case-sensitive equality: a case-differing task_branch remains valid
    def test_case_sensitive_task_branch_accepted(self) -> None:
        bootstrap = _valid_bootstrap_plan()
        self.assertEqual(bootstrap["target_project"]["default_branch"], "main")
        record = _valid_pilot_record()
        record["task_branch"] = "Main"
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertEqual(evaluation["decision"], "accepted")

    # exact equality, not prefix equality: a task_branch that only starts
    # with default_branch remains valid
    def test_prefix_of_default_branch_not_treated_as_equal(self) -> None:
        bootstrap = _valid_bootstrap_plan()
        self.assertEqual(bootstrap["target_project"]["default_branch"], "main")
        record = _valid_pilot_record()
        record["task_branch"] = "main/topic"
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertEqual(evaluation["decision"], "accepted")

    # test-only oracle: compare the bounded branch matrix against the real
    # `git check-ref-format --branch`. Git is invoked only in this test
    # method, never by the evaluator itself.
    #
    # Bare "@" is deliberately excluded from the oracle comparison: real
    # `git check-ref-format --branch @` exits 0 (git special-cases a bare
    # "@" as the `@{-N}`-family previous-branch shorthand, not as ordinary
    # ref-name grammar), while this runtime intentionally rejects "@" as a
    # reserved word beyond raw grammar (matching the accepted, fixed
    # contract). That divergence is proven directly below, without the
    # oracle.
    def test_git_check_ref_format_oracle_parity(self) -> None:
        git_path = shutil.which("git")
        if git_path is None:
            self.skipTest("git is not available in this environment")

        rejected = (
            "HEAD", "foo.lock", "a/foo.lock", "a//b", "x:y", "-bad",
            ".hidden", "a/.hidden", "a..b", "a@{b",
        )
        accepted = (
            "head", "Head", "HEAD/x", "x/HEAD", "feature/pilot-contract",
            "agent/example-core-only-standard-pilot", "release.v1", "user_name/task-1", "foo@bar",
        )
        for value in rejected:
            oracle = subprocess.run(
                [git_path, "check-ref-format", "--branch", value], capture_output=True, text=True,
            )
            self.assertNotEqual(oracle.returncode, 0, msg=f"oracle unexpectedly accepted {value!r}")
            self.assertFalse(evaluator._is_valid_git_branch_name(value), msg=value)
        for value in accepted:
            oracle = subprocess.run(
                [git_path, "check-ref-format", "--branch", value], capture_output=True, text=True,
            )
            self.assertEqual(oracle.returncode, 0, msg=f"oracle unexpectedly rejected {value!r}")
            self.assertTrue(evaluator._is_valid_git_branch_name(value), msg=value)

        # "@" is a reserved word this runtime rejects regardless of git's
        # --branch-mode special-casing
        self.assertFalse(evaluator._is_valid_git_branch_name("@"))

    # schema regression: both task_branch definitions are identical and
    # retain the exact-HEAD/@ rejection, length bounds, and grammar pattern
    def test_task_branch_schema_definitions_regression(self) -> None:
        record_schema = json.loads(
            (REPO_ROOT / "schemas" / "target-project-pilot-record.schema.json").read_text(encoding="utf-8")
        )
        evaluation_schema = json.loads(PILOT_EVALUATION_SCHEMA_PATH.read_text(encoding="utf-8"))
        record_def = record_schema["$defs"]["task_branch"]
        evaluation_def = evaluation_schema["$defs"]["task_branch"]
        self.assertEqual(record_def, evaluation_def)
        self.assertEqual(record_def.get("not"), {"enum": ["@", "HEAD"]})
        self.assertEqual(record_def.get("minLength"), 1)
        self.assertEqual(record_def.get("maxLength"), 255)
        pattern = re.compile(record_def["pattern"])
        # "@" is rejected by the pattern's own negative lookahead;
        # "HEAD" is grammatically valid Git-ref syntax and is rejected only
        # by the separate `not: {enum: [...]}` keyword, not the pattern
        # alone, so both must be checked through their respective mechanism.
        self.assertIsNone(pattern.match("@"))
        self.assertIsNotNone(pattern.match("HEAD"))
        self.assertEqual(
            evaluation_schema["properties"]["pilot_claims"]["properties"]["task_branch"],
            {"$ref": "#/$defs/task_branch"},
        )


class StaticBoundaryTests(unittest.TestCase):
    # 76. executable mode
    def test_executable_mode(self) -> None:
        mode = EVALUATOR_SCRIPT.stat().st_mode
        self.assertTrue(mode & 0o100)

    # 77. no prohibited import
    def test_no_prohibited_import(self) -> None:
        import ast

        tree = ast.parse(EVALUATOR_SCRIPT.read_text(encoding="utf-8"))
        imported_names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_names.add(node.module.split(".")[0])
        forbidden = {
            "subprocess", "socket", "urllib", "requests", "http",
            "plan_target_project_bootstrap_adoption", "validate_harness",
        }
        self.assertEqual(imported_names & forbidden, set())

    # 78. no target-root option
    def test_no_target_root_option(self) -> None:
        text = EVALUATOR_SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("target-root", text)
        self.assertNotIn("target_root", text)

    # 79. no output-file option
    def test_no_output_file_option(self) -> None:
        text = EVALUATOR_SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("--output", text)

    # 80. no apply/install/deploy option
    def test_no_apply_install_deploy_option(self) -> None:
        text = EVALUATOR_SCRIPT.read_text(encoding="utf-8")
        for forbidden in ("--apply", "--install", "--deploy", "--execute"):
            self.assertNotIn(forbidden, text)

    # 81. no target filesystem access
    def test_no_target_filesystem_access(self) -> None:
        text = EVALUATOR_SCRIPT.read_text(encoding="utf-8")
        for forbidden in (".write_text(", ".write_bytes(", ".mkdir(", "os.makedirs(", "shutil."):
            self.assertNotIn(forbidden, text)

    # 82. no subprocess or command execution
    def test_no_subprocess_or_command_execution(self) -> None:
        text = EVALUATOR_SCRIPT.read_text(encoding="utf-8")
        for forbidden in ("os.system(", "eval(", "exec(", "subprocess"):
            self.assertNotIn(forbidden, text)

    # 83. no network access
    def test_no_network_access(self) -> None:
        text = EVALUATOR_SCRIPT.read_text(encoding="utf-8")
        for forbidden in ("socket", "urllib", "http.client", "requests"):
            self.assertNotIn(forbidden, text)

    @staticmethod
    def _evaluator_bytecode_files() -> List[pathlib.Path]:
        pycache_dir = REPO_ROOT / "scripts" / "__pycache__"
        if not pycache_dir.exists():
            return []
        return sorted(pycache_dir.glob("evaluate_target_project_pilot*"))

    # 84a. the bytecode-write control is set before the evaluator import
    # (not merely tolerated after the fact)
    def test_bytecode_control_precedes_import(self) -> None:
        import ast

        tree = ast.parse(pathlib.Path(__file__).read_text(encoding="utf-8"))
        control_line = None
        import_line = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (
                        isinstance(target, ast.Attribute)
                        and target.attr == "dont_write_bytecode"
                        and isinstance(target.value, ast.Name)
                        and target.value.id == "sys"
                    ):
                        control_line = node.lineno
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "evaluate_target_project_pilot":
                        import_line = node.lineno
        self.assertIsNotNone(control_line, "sys.dont_write_bytecode must be assigned in this test module")
        self.assertIsNotNone(import_line, "evaluate_target_project_pilot must be imported in this test module")
        self.assertLess(control_line, import_line)

    # 84b. this process's current bytecode-write control is active
    def test_bytecode_control_currently_active(self) -> None:
        self.assertTrue(sys.dont_write_bytecode)

    # 84c. unittest-discovery's own import of the evaluator created no
    # evaluator bytecode artifact (narrow to evaluator-related files so an
    # unrelated pre-existing artifact outside the approved scope cannot
    # cause a false failure)
    def test_no_evaluator_bytecode_from_discovery_import(self) -> None:
        self.assertEqual(self._evaluator_bytecode_files(), [])

    # 84d. invoking the evaluator subprocess under PYTHONDONTWRITEBYTECODE=1
    # creates no evaluator bytecode artifact
    def test_no_bytecode_artifact(self) -> None:
        result = subprocess.run(
            [
                sys.executable, str(EVALUATOR_SCRIPT),
                "--bootstrap-plan", str(BOOTSTRAP_PLAN_EXAMPLE),
                "--pilot-record", str(PILOT_RECORD_EXAMPLE),
            ],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self._evaluator_bytecode_files(), [])

    def test_help_output(self) -> None:
        result = subprocess.run([sys.executable, str(EVALUATOR_SCRIPT), "--help"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn("--bootstrap-plan", result.stdout)
        self.assertIn("--pilot-record", result.stdout)

    def test_git_branch_name_contract(self) -> None:
        for value in ("feature/pilot-contract", "agent/example-core-only-standard-pilot", "topic", "release.v1", "user_name/task-1", "foo@bar", "head", "Head", "HEAD/x", "x/HEAD"):
            self.assertTrue(evaluator._is_valid_git_branch_name(value))
        for value in ("HEAD", "foo.lock", "a/foo.lock", "foo.lock/bar", "a//b", "x:y", "-bad", ".hidden", "a/.hidden", "a..b", "a@{b", "@", "/bad", "bad/", "bad.", "a~b", "a^b", "a?b", "a*b", "a[b", "a\\b", "a b", "a\tb", "a\x7fb", "a\ufeffb"):
            self.assertFalse(evaluator._is_valid_git_branch_name(value))


class MutationScopeApplicabilityRegressionTests(PilotFixtureMixin, unittest.TestCase):
    """Regression coverage for the mutation_scope/applicability design that
    separates a target project's domain risk (assurance.risk_signals) from
    what the *current* adoption Pilot actually mutates
    (assurance.mutation_scope): see docs/TARGET_PROJECT_ADAPTATION.md,
    "Target Risk Profile != Current Adoption Mutation Risk" and
    "Applicability != Completion status"."""

    PRODUCTION_ONLY_STAGES = frozenset(
        {"perform-production-readiness-review", "perform-production-runtime-verification"}
    )
    PRODUCTION_ONLY_ROLES = frozenset({"production-verification-record"})
    HIGH_ONLY_ROLES = (
        ("independent-validation-record", "docs/adopted-governance/pilot/independent-validation.md"),
        ("security-privacy-review-record", "docs/adopted-governance/pilot/security-privacy-review.md"),
        ("rollback-plan", "docs/adopted-governance/pilot/rollback-plan.md"),
        ("migration-plan", "docs/adopted-governance/pilot/migration-plan.md"),
        ("production-verification-record", "docs/adopted-governance/pilot/production-verification.md"),
    )

    def _high_assurance_bootstrap_and_record(self, risk_signals, mutation_scope):
        """Build a self-consistent High Assurance bootstrap plan + matching
        pilot record for an arbitrary risk_signals/mutation_scope
        combination, correctly excluding (never falsely completing)
        evidence for whichever controls mutation_scope makes inapplicable."""
        production_applicable = evaluator.production_controls_applicable(mutation_scope)

        bootstrap = _valid_bootstrap_plan()
        bootstrap["assurance"]["selected_level"] = "high-assurance"
        bootstrap["assurance"]["minimum_required_level"] = "high-assurance"
        bootstrap["assurance"]["risk_signals"] = list(risk_signals)
        bootstrap["assurance"]["mutation_scope"] = list(mutation_scope)
        bootstrap["assurance"]["agent_policy"] = "independent-specialist-reviews-required"
        bootstrap["pilot_requirements"]["rollback_evidence_required"] = True
        bootstrap["pilot_requirements"]["production_verification_required"] = production_applicable
        bootstrap["required_controls"] = list(evaluator.LEVEL_CONTROLS["high-assurance"])

        for role, _ in self.HIGH_ONLY_ROLES:
            required = not (role in self.PRODUCTION_ONLY_ROLES and not production_applicable)
            bootstrap["required_artifacts"].append(
                {
                    "role": role, "owner": "target-project", "required": required,
                    "path_state": "unresolved-until-pilot",
                    "reason": (
                        "target path selection is deferred to a separately approved pilot" if required
                        else "mutation_scope does not include a production/deployment category"
                    ),
                }
            )

        existing_stages = {stage["stage"]: stage for stage in bootstrap["adoption_stages"]}
        new_stages = []
        for stage_id in evaluator.LEVEL_STAGES["high-assurance"]:
            if stage_id in existing_stages:
                new_stages.append(existing_stages[stage_id])
                continue
            required = not (stage_id in self.PRODUCTION_ONLY_STAGES and not production_applicable)
            new_stages.append(
                {
                    "stage": stage_id, "required": required, "status": "not-performed",
                    "execution_allowed": False, "owner": "target-project",
                    "reason": "required at this assurance level" if required
                    else "mutation_scope does not include a production/deployment category",
                }
            )
        bootstrap["adoption_stages"] = new_stages

        record = _valid_pilot_record()
        for role, path in self.HIGH_ONLY_ROLES:
            if role in self.PRODUCTION_ONLY_ROLES and not production_applicable:
                continue
            record["artifact_observations"].append(
                {
                    "role": role, "target_path": path, "operation": "create",
                    "content_sha256": hashlib.sha256(path.encode()).hexdigest(),
                    "status": "observed", "owner": "target-project",
                }
            )
        existing_evidence = {evidence["stage"]: evidence for evidence in record["stage_evidence"]}
        record["stage_evidence"] = [
            existing_evidence.get(
                stage["stage"],
                {"stage": stage["stage"], "status": "passed", "evidence": "design example only: extra stage evidence"},
            )
            for stage in bootstrap["adoption_stages"]
            if stage["required"]
        ]
        record["rollback_evidence"] = {"status": "provided", "evidence": "design example only: rollback evidence provided"}
        record["production_verification"] = (
            {"status": "provided", "evidence": "design example only: production verification evidence provided"}
            if production_applicable
            else {"status": "not-required", "evidence": "not applicable: mutation_scope has no production surface"}
        )
        bootstrap["pilot_write_paths"] = [item["target_path"] for item in record["artifact_observations"]]
        return bootstrap, record

    # H1. High-risk target + governance-only Pilot: target risk stays
    # recorded, production verification is not forced by an unrelated
    # future domain requirement, and the applicable High Assurance controls
    # (rollback, independent validation, security/privacy review) remain.
    def test_high_risk_target_with_governance_only_pilot_accepted(self) -> None:
        risk_signals = ["financial-activity", "payment-processing", "privileged-access", "database-or-schema-migration"]
        bootstrap, record = self._high_assurance_bootstrap_and_record(
            risk_signals=risk_signals, mutation_scope=["governance-documentation"],
        )
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertFalse(evaluation["blocked"])
        self.assertEqual(evaluation["decision"], "accepted")
        # target risk is preserved verbatim in the bootstrap plan (the
        # evaluator's own input record of the target's risk classification),
        # not downgraded or discarded by this narrow governance-only pilot
        self.assertEqual(set(bootstrap["assurance"]["risk_signals"]), set(risk_signals))
        self.assertTrue(evaluation["review_evaluation"]["production_verification_satisfied"])
        self.assertNotIn("perform-production-readiness-review", evaluation["stage_evaluation"]["required_stages"])
        self.assertNotIn("perform-production-runtime-verification", evaluation["stage_evaluation"]["required_stages"])
        self.assertIn("perform-independent-validation-review", evaluation["stage_evaluation"]["required_stages"])
        self.assertIn("perform-security-privacy-review", evaluation["stage_evaluation"]["required_stages"])
        self.assertIn("review-rollback-plan", evaluation["stage_evaluation"]["required_stages"])

    # H2. High-risk target + DB/schema mutation: migration-related controls
    # remain required (they are tied to assurance level, not gated by
    # production_controls_applicable) even though this mutation still has
    # no production/deployment surface.
    def test_high_risk_target_with_schema_migration_mutation_keeps_migration_controls(self) -> None:
        bootstrap, record = self._high_assurance_bootstrap_and_record(
            risk_signals=["database-or-schema-migration"],
            mutation_scope=["governance-documentation", "data-schema-migration"],
        )
        required_stage_ids = {s["stage"] for s in bootstrap["adoption_stages"] if s["required"]}
        self.assertIn("review-migration-plan", required_stage_ids)
        required_role_ids = {a["role"] for a in bootstrap["required_artifacts"] if a["required"]}
        self.assertIn("migration-plan", required_role_ids)
        # data-schema-migration alone still carries no production/deployment
        # surface, so production verification remains inapplicable
        self.assertFalse(bootstrap["pilot_requirements"]["production_verification_required"])
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertEqual(evaluation["decision"], "accepted")

    # H3. High-risk target + production/deployment mutation: production
    # readiness/runtime verification remains required and must be provided,
    # not silently waived.
    def test_high_risk_target_with_production_mutation_requires_production_verification(self) -> None:
        bootstrap, record = self._high_assurance_bootstrap_and_record(
            risk_signals=["financial-activity"],
            mutation_scope=["governance-documentation", "production-access-runtime"],
        )
        self.assertTrue(bootstrap["pilot_requirements"]["production_verification_required"])
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertEqual(evaluation["decision"], "accepted")

        blocked_record = copy.deepcopy(record)
        blocked_record["production_verification"] = {"status": "missing", "evidence": "not yet performed"}
        bootstrap_path2, record_path2 = self._write_matched(bootstrap, blocked_record)
        blocked_evaluation = evaluator.generate_evaluation(bootstrap_path2, record_path2)
        self.assertTrue(blocked_evaluation["blocked"])
        self.assertIn("production-verification-missing", [c["code"] for c in blocked_evaluation["conflicts"]])

    # H5. A genuinely required (applicable) stage that was not performed
    # keeps the Pilot blocked -- applicability never becomes a shortcut
    # around real fail-closed enforcement.
    def test_genuinely_required_stage_not_performed_stays_blocked(self) -> None:
        bootstrap, record = self._high_assurance_bootstrap_and_record(
            risk_signals=["financial-activity"], mutation_scope=["governance-documentation"],
        )
        for evidence in record["stage_evidence"]:
            if evidence["stage"] == "perform-security-privacy-review":
                evidence["status"] = "not-performed"
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertTrue(evaluation["blocked"])
        self.assertIn("stage-not-passed", [c["code"] for c in evaluation["conflicts"]])

    # H6. An explicitly inapplicable stage/role, backed by valid
    # planner-derived (not agent-asserted) evidence, must not be treated as
    # "required but not performed" -- it must be excluded from
    # required_stages/required_roles and produce no conflict at all.
    def test_inapplicable_production_controls_excluded_not_unperformed(self) -> None:
        bootstrap, record = self._high_assurance_bootstrap_and_record(
            risk_signals=["financial-activity"], mutation_scope=["governance-documentation"],
        )
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        evaluation = evaluator.generate_evaluation(bootstrap_path, record_path)
        self.assertEqual(evaluation["decision"], "accepted")
        self.assertEqual(evaluation["conflicts"], [])
        for excluded in ("perform-production-readiness-review", "perform-production-runtime-verification"):
            self.assertNotIn(excluded, evaluation["stage_evaluation"]["required_stages"])
        self.assertNotIn("production-verification-record", evaluation["artifact_evaluation"]["required_roles"])

    # H7. A bootstrap plan that tries to freely assert a required
    # security/production stage or artifact role as inapplicable, despite
    # mutation_scope genuinely making it applicable, is rejected fail-closed
    # -- applicability is planner/evidence-derived, never agent-asserted.
    def test_freeform_inapplicable_production_stage_rejected(self) -> None:
        bootstrap, record = self._high_assurance_bootstrap_and_record(
            risk_signals=["financial-activity"], mutation_scope=["deployment-infrastructure"],
        )
        for stage in bootstrap["adoption_stages"]:
            if stage["stage"] == "perform-production-readiness-review":
                stage["required"] = False
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    def test_freeform_inapplicable_production_artifact_role_rejected(self) -> None:
        bootstrap, record = self._high_assurance_bootstrap_and_record(
            risk_signals=["financial-activity"], mutation_scope=["deployment-infrastructure"],
        )
        for artifact in bootstrap["required_artifacts"]:
            if artifact["role"] == "production-verification-record":
                artifact["required"] = False
        bootstrap_path, record_path = self._write_matched(bootstrap, record)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # H8. No level's stage sequence requires a post-Pilot Git delivery
    # artifact (Draft PR, CI run, external review) as pre-Pilot evidence --
    # the phase-order circularity fix, checked directly against the
    # evaluator's own independently re-derived LEVEL_STAGES.
    def test_no_level_requires_post_pilot_git_delivery_stage(self) -> None:
        circular = {"prepare-draft-pr", "run-ci-validation", "perform-external-review"}
        for level, stages in evaluator.LEVEL_STAGES.items():
            with self.subTest(level=level):
                self.assertFalse(set(stages) & circular)


class BootstrapPlanSchemaVersionTests(PilotFixtureMixin, unittest.TestCase):
    """The bootstrap/adoption plan's mutation_scope-derived applicability
    semantics are not interchangeable with a version-1 plan, so the
    evaluator requires schema_version 2 and rejects version-1 documents
    outright rather than reinterpreting them."""

    # old bootstrap v1 is rejected by the new evaluator
    def test_bootstrap_schema_version_1_rejected(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b.__setitem__("schema_version", 1)
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # new bootstrap v2 is accepted when otherwise valid
    def test_bootstrap_schema_version_2_accepted(self) -> None:
        bootstrap = _valid_bootstrap_plan()
        self.assertEqual(bootstrap["schema_version"], 2)
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        self.assertEqual(evaluation["decision"], "accepted")

    # a genuinely v1-shaped bootstrap plan (missing mutation_scope in its
    # assurance block, as an unmigrated Phase-2 artifact would be) fails
    # closed rather than having mutation_scope silently inferred
    def test_legacy_v1_shaped_bootstrap_without_mutation_scope_rejected(self) -> None:
        def strip_mutation_scope(bootstrap: dict) -> None:
            bootstrap["schema_version"] = 1
            del bootstrap["assurance"]["mutation_scope"]

        bootstrap_path, record_path = self._matched(bootstrap_mutator=strip_mutation_scope)
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # even a bootstrap plan whose assurance block already carries a valid
    # mutation_scope is still rejected while the document's own
    # schema_version claims 1 -- the version number is authoritative and is
    # never overridden by leniently inspecting the document's shape
    def test_schema_version_1_with_mutation_scope_present_still_rejected(self) -> None:
        bootstrap_path, record_path = self._matched(
            bootstrap_mutator=lambda b: b.__setitem__("schema_version", 1)
        )
        with self.assertRaises(evaluator.EvaluatorInputError):
            evaluator.generate_evaluation(bootstrap_path, record_path)

    # the pilot-record input contract is untouched by this version bump
    def test_pilot_record_schema_version_unchanged_at_1(self) -> None:
        record = _valid_pilot_record()
        self.assertEqual(record["schema_version"], 1)

    # the evaluator's own pilot-evaluation output contract is independently
    # versioned from the bootstrap-plan and pilot-record contracts above --
    # it changed shape separately (carried-forward-bootstrap-equivalence
    # evidence_scope branch) and must stamp its own named constant, not a
    # stray magic number coincidentally equal to either sibling version
    def test_pilot_evaluation_output_schema_version_matches_named_constant(self) -> None:
        evaluation = evaluator.generate_evaluation(BOOTSTRAP_PLAN_EXAMPLE, PILOT_RECORD_EXAMPLE)
        self.assertEqual(evaluation["schema_version"], evaluator.PILOT_EVALUATION_SCHEMA_VERSION)
        self.assertEqual(evaluator.PILOT_EVALUATION_SCHEMA_VERSION, 2)


if __name__ == "__main__":
    unittest.main()
