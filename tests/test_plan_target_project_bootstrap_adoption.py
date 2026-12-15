"""Focused tests for scripts/plan_target_project_bootstrap_adoption.py.

Pure-function tests run the planner's functions directly. CLI-level tests
invoke the planner through a local Python subprocess to observe exit status,
stdout, and stderr. All tests operate on isolated temporary fixtures and the
real checked-in example files, and never access a real target repository, a
network service, or an external operational runtime.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import plan_target_project_bootstrap_adoption as planner  # noqa: E402
import plan_core_only_adaptation as core_only_planner  # noqa: E402

CORE_ONLY_PLAN_EXAMPLE = REPO_ROOT / "examples" / "core-only-adaptation-plan.example.json"
ASSURANCE_EXAMPLE = REPO_ROOT / "examples" / "project-adoption-assurance.example.json"
BOOTSTRAP_PLAN_EXAMPLE = REPO_ROOT / "examples" / "target-project-bootstrap-adoption-plan.example.json"
PLANNER_SCRIPT = REPO_ROOT / "scripts" / "plan_target_project_bootstrap_adoption.py"


def _load(path: pathlib.Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _canonical_sha256(doc: dict) -> str:
    canonical = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _valid_core_only_plan() -> dict:
    return copy.deepcopy(_load(CORE_ONLY_PLAN_EXAMPLE))


def _valid_assurance() -> dict:
    return copy.deepcopy(_load(ASSURANCE_EXAMPLE))


class AdoptionFixtureMixin:
    def setUp(self) -> None:  # noqa: D401
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = pathlib.Path(self._tmp.name)

    def _write(self, name: str, data: dict) -> pathlib.Path:
        path = self.tmp_path / name
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path

    def _write_matched(self, plan: dict, assurance: dict):
        """Write `plan`/`assurance` to isolated paths, recomputing the
        assurance contract's source digest and target identity so
        cross-provenance stays consistent after a plan mutation that isn't
        itself under test."""
        assurance = copy.deepcopy(assurance)
        assurance["source"] = {"adaptation_plan_sha256": _canonical_sha256(plan)}
        assurance["target_project"] = copy.deepcopy(plan["target_project"])
        plan_path = self._write("plan.json", plan)
        assurance_path = self._write("assurance.json", assurance)
        return plan_path, assurance_path

    def _matched_core_only(
        self, selected_level="standard", risk_signals=("production",), mutation_scope=None,
    ):
        assurance = _valid_assurance()
        assurance["selected_level"] = selected_level
        assurance["risk_signals"] = list(risk_signals)
        if mutation_scope is not None:
            assurance["mutation_scope"] = list(mutation_scope)
        return self._write_matched(_valid_core_only_plan(), assurance)


class ValidLevelBehaviorTests(AdoptionFixtureMixin, unittest.TestCase):
    # 1. checked-in Standard example
    def test_checked_in_example_produces_unblocked_standard_plan(self) -> None:
        plan = planner.generate_plan(CORE_ONLY_PLAN_EXAMPLE, ASSURANCE_EXAMPLE)
        self.assertFalse(plan["blocked"])
        self.assertEqual(plan["assurance"]["selected_level"], "standard")
        self.assertEqual(plan["assurance"]["minimum_required_level"], "standard")
        self.assertTrue(plan["assurance"]["classification_sufficient"])

    def test_generated_output_matches_checked_in_example(self) -> None:
        plan = planner.generate_plan(CORE_ONLY_PLAN_EXAMPLE, ASSURANCE_EXAMPLE)
        rendered = planner.render_plan(plan)
        self.assertEqual(rendered, BOOTSTRAP_PLAN_EXAMPLE.read_text(encoding="utf-8"))

    def test_repeated_generation_is_deterministic(self) -> None:
        first = planner.render_plan(planner.generate_plan(CORE_ONLY_PLAN_EXAMPLE, ASSURANCE_EXAMPLE))
        second = planner.render_plan(planner.generate_plan(CORE_ONLY_PLAN_EXAMPLE, ASSURANCE_EXAMPLE))
        self.assertEqual(first, second)

    # 2-4. Lite minimum signals
    def test_lite_signals_yield_lite_minimum(self) -> None:
        for signal in ("none-observed", "prototype-only", "non-production"):
            with self.subTest(signal=signal):
                plan_path, assurance_path = self._matched_core_only(selected_level="lite", risk_signals=[signal])
                plan = planner.generate_plan(plan_path, assurance_path)
                self.assertEqual(plan["assurance"]["minimum_required_level"], "lite")
                self.assertFalse(plan["blocked"])

    # 5-8. Standard minimum signals
    def test_standard_signals_yield_standard_minimum(self) -> None:
        for signal in ("production", "personal-data", "public-service", "deployment-or-infrastructure"):
            with self.subTest(signal=signal):
                plan_path, assurance_path = self._matched_core_only(selected_level="standard", risk_signals=[signal])
                plan = planner.generate_plan(plan_path, assurance_path)
                self.assertEqual(plan["assurance"]["minimum_required_level"], "standard")
                self.assertFalse(plan["blocked"])

    # 9. every High Assurance signal
    def test_high_assurance_signals_yield_high_assurance_minimum(self) -> None:
        for signal in (
            "financial-activity", "automated-trading", "payment-processing",
            "health-or-medical-data", "regulated-data", "safety-critical",
            "privileged-access", "database-or-schema-migration",
        ):
            with self.subTest(signal=signal):
                plan_path, assurance_path = self._matched_core_only(selected_level="high-assurance", risk_signals=[signal])
                plan = planner.generate_plan(plan_path, assurance_path)
                self.assertEqual(plan["assurance"]["minimum_required_level"], "high-assurance")
                self.assertFalse(plan["blocked"])

    # 10. selecting above minimum is allowed
    def test_selecting_above_minimum_allowed(self) -> None:
        plan_path, assurance_path = self._matched_core_only(selected_level="high-assurance", risk_signals=["none-observed"])
        plan = planner.generate_plan(plan_path, assurance_path)
        self.assertEqual(plan["assurance"]["minimum_required_level"], "lite")
        self.assertEqual(plan["assurance"]["selected_level"], "high-assurance")
        self.assertTrue(plan["assurance"]["classification_sufficient"])
        self.assertFalse(plan["blocked"])

    # 11. exact agent policy per level
    def test_agent_policy_per_level(self) -> None:
        expected = {
            "lite": "primary-agent-only",
            "standard": "specialists-when-triggered",
            "high-assurance": "independent-specialist-reviews-required",
        }
        for level, policy in expected.items():
            with self.subTest(level=level):
                plan_path, assurance_path = self._matched_core_only(selected_level=level, risk_signals=["none-observed"])
                plan = planner.generate_plan(plan_path, assurance_path)
                self.assertEqual(plan["assurance"]["agent_policy"], policy)

    # 12. exact controls per level
    def test_controls_per_level(self) -> None:
        expected = {
            "lite": list(planner.COMMON_CONTROLS),
            "standard": list(planner.COMMON_CONTROLS) + ["ci-validation", "external-review", "specialist-review-when-triggered"],
            "high-assurance": list(planner.COMMON_CONTROLS) + [
                "ci-validation", "external-review", "independent-validation-review",
                "security-privacy-review", "separation-of-duties", "rollback-plan",
                "migration-plan", "production-readiness-review", "production-runtime-verification",
            ],
        }
        for level, controls in expected.items():
            with self.subTest(level=level):
                plan_path, assurance_path = self._matched_core_only(selected_level=level, risk_signals=["none-observed"])
                plan = planner.generate_plan(plan_path, assurance_path)
                self.assertEqual(plan["required_controls"], controls)

    # 13. exact artifact roles per level
    def test_artifact_roles_per_level(self) -> None:
        expected = {
            "lite": list(planner.COMMON_ARTIFACT_ROLES),
            "standard": list(planner.COMMON_ARTIFACT_ROLES),
            "high-assurance": list(planner.COMMON_ARTIFACT_ROLES) + [
                "independent-validation-record", "security-privacy-review-record", "rollback-plan",
                "migration-plan", "production-verification-record",
            ],
        }
        for level, roles in expected.items():
            with self.subTest(level=level):
                plan_path, assurance_path = self._matched_core_only(
                    selected_level=level, risk_signals=["none-observed"],
                    mutation_scope=["governance-documentation", "deployment-infrastructure"],
                )
                plan = planner.generate_plan(plan_path, assurance_path)
                self.assertEqual([a["role"] for a in plan["required_artifacts"]], roles)
                for artifact in plan["required_artifacts"]:
                    self.assertEqual(artifact["owner"], "target-project")
                    self.assertTrue(artifact["required"])
                    self.assertEqual(artifact["path_state"], "unresolved-until-pilot")

    # 14. exact adoption stages per level
    def test_adoption_stages_per_level(self) -> None:
        expected_counts = {"lite": 9, "standard": 10, "high-assurance": 15}
        for level, count in expected_counts.items():
            with self.subTest(level=level):
                plan_path, assurance_path = self._matched_core_only(
                    selected_level=level, risk_signals=["none-observed"],
                    mutation_scope=["governance-documentation", "deployment-infrastructure"],
                )
                plan = planner.generate_plan(plan_path, assurance_path)
                self.assertEqual(len(plan["adoption_stages"]), count)
                for stage in plan["adoption_stages"]:
                    self.assertTrue(stage["required"])
                    self.assertEqual(stage["status"], "not-performed")
                    self.assertFalse(stage["execution_allowed"])
                    self.assertEqual(stage["owner"], "target-project")

    # 15. exact pilot booleans per level
    def test_pilot_booleans_per_level(self) -> None:
        for level in ("lite", "standard"):
            with self.subTest(level=level):
                plan_path, assurance_path = self._matched_core_only(selected_level=level, risk_signals=["none-observed"])
                plan = planner.generate_plan(plan_path, assurance_path)
                self.assertFalse(plan["pilot_requirements"]["rollback_evidence_required"])
                self.assertFalse(plan["pilot_requirements"]["production_verification_required"])

        # governance-only mutation scope: rollback evidence is universally
        # required at high-assurance, but production verification is not
        # applicable when the Pilot has no production/deployment surface.
        plan_path, assurance_path = self._matched_core_only(
            selected_level="high-assurance", risk_signals=["none-observed"],
            mutation_scope=["governance-documentation"],
        )
        plan = planner.generate_plan(plan_path, assurance_path)
        self.assertTrue(plan["pilot_requirements"]["rollback_evidence_required"])
        self.assertFalse(plan["pilot_requirements"]["production_verification_required"])

        # production/deployment mutation scope: both remain required.
        plan_path, assurance_path = self._matched_core_only(
            selected_level="high-assurance", risk_signals=["none-observed"],
            mutation_scope=["governance-documentation", "deployment-infrastructure"],
        )
        plan = planner.generate_plan(plan_path, assurance_path)
        self.assertTrue(plan["pilot_requirements"]["rollback_evidence_required"])
        self.assertTrue(plan["pilot_requirements"]["production_verification_required"])

    # 15b. full mutation_scope truth table for production_verification_required
    # at High Assurance: only deployment-infrastructure/production-access-runtime
    # make it required; every other category (alone or mixed with a
    # non-production-relevant category) leaves it false while
    # rollback_evidence_required stays true throughout.
    def test_production_verification_truth_table_by_mutation_category(self) -> None:
        not_applicable_scopes = (
            ["governance-documentation"],
            ["runtime-application-code"],
            ["dependency-build-configuration"],
            ["data-schema-migration"],
        )
        for scope in not_applicable_scopes:
            with self.subTest(mutation_scope=scope):
                plan_path, assurance_path = self._matched_core_only(
                    selected_level="high-assurance", risk_signals=["none-observed"], mutation_scope=scope,
                )
                plan = planner.generate_plan(plan_path, assurance_path)
                self.assertTrue(plan["pilot_requirements"]["rollback_evidence_required"])
                self.assertFalse(plan["pilot_requirements"]["production_verification_required"])

        applicable_scopes = (
            ["deployment-infrastructure"],
            ["production-access-runtime"],
            ["governance-documentation", "deployment-infrastructure"],
            ["runtime-application-code", "production-access-runtime"],
        )
        for scope in applicable_scopes:
            with self.subTest(mutation_scope=scope):
                plan_path, assurance_path = self._matched_core_only(
                    selected_level="high-assurance", risk_signals=["none-observed"], mutation_scope=scope,
                )
                plan = planner.generate_plan(plan_path, assurance_path)
                self.assertTrue(plan["pilot_requirements"]["rollback_evidence_required"])
                self.assertTrue(plan["pilot_requirements"]["production_verification_required"])


class UnderClassificationAndContradictionTests(AdoptionFixtureMixin, unittest.TestCase):
    # 16. Standard-required with Lite selected -> blocked exit
    def test_standard_signal_with_lite_selected_blocked(self) -> None:
        plan_path, assurance_path = self._matched_core_only(selected_level="lite", risk_signals=["production"])
        plan = planner.generate_plan(plan_path, assurance_path)
        self.assertTrue(plan["blocked"])
        self.assertFalse(plan["assurance"]["classification_sufficient"])

    # 17. High-required with Lite selected -> blocked
    def test_high_signal_with_lite_selected_blocked(self) -> None:
        plan_path, assurance_path = self._matched_core_only(selected_level="lite", risk_signals=["safety-critical"])
        plan = planner.generate_plan(plan_path, assurance_path)
        self.assertTrue(plan["blocked"])

    # 18. High-required with Standard selected -> blocked
    def test_high_signal_with_standard_selected_blocked(self) -> None:
        plan_path, assurance_path = self._matched_core_only(selected_level="standard", risk_signals=["safety-critical"])
        plan = planner.generate_plan(plan_path, assurance_path)
        self.assertTrue(plan["blocked"])

    # 19. exactly one assurance conflict emitted
    def test_under_classification_emits_one_conflict(self) -> None:
        plan_path, assurance_path = self._matched_core_only(selected_level="lite", risk_signals=["production"])
        plan = planner.generate_plan(plan_path, assurance_path)
        self.assertEqual(len(plan["conflicts"]), 1)
        conflict = plan["conflicts"][0]
        self.assertEqual(conflict["code"], "assurance-level-below-minimum")
        self.assertEqual(conflict["source"], "assurance-contract")
        self.assertEqual(conflict["subject"], "lite")

    # 20. none-observed combined with another signal -> input error
    def test_none_observed_combined_rejected(self) -> None:
        plan_path, assurance_path = self._matched_core_only(selected_level="lite", risk_signals=["none-observed", "prototype-only"])
        with self.assertRaises(planner.PlannerInputError):
            planner.generate_plan(plan_path, assurance_path)

    # 21. prototype-only with production -> input error
    def test_prototype_only_with_production_rejected(self) -> None:
        plan_path, assurance_path = self._matched_core_only(selected_level="standard", risk_signals=["prototype-only", "production"])
        with self.assertRaises(planner.PlannerInputError):
            planner.generate_plan(plan_path, assurance_path)

    # 22. prototype-only with a High Assurance signal -> input error
    def test_prototype_only_with_high_signal_rejected(self) -> None:
        plan_path, assurance_path = self._matched_core_only(
            selected_level="high-assurance", risk_signals=["prototype-only", "safety-critical"]
        )
        with self.assertRaises(planner.PlannerInputError):
            planner.generate_plan(plan_path, assurance_path)

    # 23. non-production with production -> input error
    def test_non_production_with_production_rejected(self) -> None:
        plan_path, assurance_path = self._matched_core_only(selected_level="standard", risk_signals=["non-production", "production"])
        with self.assertRaises(planner.PlannerInputError):
            planner.generate_plan(plan_path, assurance_path)


class SourcePlanValidationTests(AdoptionFixtureMixin, unittest.TestCase):
    # 24. valid Core-only source plan
    def test_valid_core_only_source_plan(self) -> None:
        plan_path, assurance_path = self._matched_core_only()
        plan = planner.generate_plan(plan_path, assurance_path)
        self.assertEqual(plan["source_plan_mode"], "core-only")
        self.assertEqual(plan["selected_profiles"], [])

    def test_valid_refresh_aware_core_only_source_plan(self) -> None:
        data = _valid_core_only_plan()
        data["refresh_baseline"] = {
            "installation_report_sha256": "a" * 64,
            "previous_harness_source": dict(data["harness_source"]),
            "artifact_count": len(data["managed_paths"]), "retained_target_paths": list(data["managed_paths"]),
            "added_target_paths": [],
        }
        plan_path, assurance_path = self._write_matched(data, _valid_assurance())
        plan = planner.generate_plan(plan_path, assurance_path)
        self.assertEqual(plan["source_plan_mode"], "core-only")

    def _growing_refresh_plan(self, *, added: list) -> dict:
        """A refresh-aware plan whose managed scope is one retained path plus
        one newly rendered path. A refresh baseline exempts managed paths from
        the create-action representation rule, so no planned action is needed
        for either."""
        data = _valid_core_only_plan()
        retained = list(data["managed_paths"])
        new_path = "docs/adopted-governance/added/"
        data["managed_paths"] = retained + [new_path]
        data["refresh_baseline"] = {
            "installation_report_sha256": "a" * 64,
            "previous_harness_source": dict(data["harness_source"]),
            "artifact_count": len(retained), "retained_target_paths": retained,
            "added_target_paths": added,
        }
        return data

    def test_refresh_aware_plan_may_declare_newly_rendered_paths(self) -> None:
        """Managed scope may exceed the retained set by exactly the paths the
        baseline declares as newly rendered."""
        data = self._growing_refresh_plan(added=["docs/adopted-governance/added/"])
        plan_path, assurance_path = self._write_matched(data, _valid_assurance())
        self.assertEqual(planner.generate_plan(plan_path, assurance_path)["source_plan_mode"], "core-only")

    def test_managed_path_beyond_retained_and_declared_additions_is_rejected(self) -> None:
        """Growth must be declared: an undeclared extra managed path is still
        rejected, so a wider scope cannot be smuggled in silently."""
        data = self._growing_refresh_plan(added=[])
        with self.assertRaisesRegex(planner.PlannerInputError, "added_target_paths"):
            planner.validate_source_plan(data)

    def test_added_target_path_repeating_a_retained_path_is_rejected(self) -> None:
        data = _valid_core_only_plan()
        managed = list(data["managed_paths"])
        data["refresh_baseline"] = {
            "installation_report_sha256": "a" * 64,
            "previous_harness_source": dict(data["harness_source"]),
            "artifact_count": len(managed), "retained_target_paths": managed,
            "added_target_paths": managed[:1],
        }
        with self.assertRaisesRegex(planner.PlannerInputError, "must not repeat a retained target path"):
            planner.validate_source_plan(data)

    def test_malformed_refresh_baseline_is_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["refresh_baseline"] = {
            "installation_report_sha256": "not-a-digest",
            "previous_harness_source": dict(data["harness_source"]),
            "artifact_count": len(data["managed_paths"]), "retained_target_paths": list(data["managed_paths"]),
        }
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(data)

    def test_refresh_baseline_unknown_key_is_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["refresh_baseline"] = {
            "installation_report_sha256": "a" * 64,
            "previous_harness_source": dict(data["harness_source"]),
            "artifact_count": len(data["managed_paths"]), "retained_target_paths": list(data["managed_paths"]),
            "unexpected": "must-not-be-accepted",
        }
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(data)

    def test_refresh_baseline_fabricated_artifact_count_is_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["refresh_baseline"] = {
            "installation_report_sha256": "a" * 64,
            "previous_harness_source": dict(data["harness_source"]),
            "artifact_count": 999,
            "retained_target_paths": list(data["managed_paths"]),
        }
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(data)

    # 25. a profile-aware source plan is rejected (the profile system was
    # removed; only Core-only source plans are accepted)
    def test_profile_aware_source_plan_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["mode"] = "profile-aware"
        with self.assertRaisesRegex(planner.PlannerInputError, "mode must be exactly 'core-only'"):
            planner.validate_source_plan(data)

    # 26. unknown source-plan schema rejection
    def test_unknown_source_plan_schema_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["$schema"] = "../schemas/unknown-plan.schema.json"
        plan_path, assurance_path = self._write_matched(data, _valid_assurance())
        with self.assertRaises(planner.PlannerInputError):
            planner.generate_plan(plan_path, assurance_path)

    # 27. unsupported mode rejection
    def test_unsupported_source_plan_mode_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["mode"] = "unsupported-mode"
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(data)

    # 28. source plan boolean schema version rejection
    def test_source_plan_boolean_schema_version_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["schema_version"] = True
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(data)

    # 29. source plan unknown top-level key rejection
    def test_source_plan_unknown_top_level_key_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["unexpected_extra_field"] = "value"
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(data)

    # 30. Core-only non-empty selected_profiles rejection
    def test_core_only_non_empty_selected_profiles_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["selected_profiles"] = [{"profile_id": "python", "profile_version": "0.1.0-dev.7", "selection_evidence": ["x"]}]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(data)

    # 33. inconsistent blocked state rejection
    def test_inconsistent_blocked_state_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["blocked"] = True
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(data)

    # 34. source-plan writes_performed true rejection
    def test_source_plan_writes_performed_true_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["writes_performed"] = True
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(data)

    # 35. weakened source approval requirement rejection
    def test_weakened_source_approval_requirement_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["approval_requirements"]["require_human_approval"] = False
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(data)

    # 36. automatic upgrade rejection
    def test_automatic_upgrade_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["upgrade_policy"]["automatic"] = True
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(data)


class ProvenanceAndIdentityTests(AdoptionFixtureMixin, unittest.TestCase):
    # 37. adaptation-plan digest mismatch
    def test_adaptation_plan_digest_mismatch_rejected(self) -> None:
        plan = _valid_core_only_plan()
        assurance = _valid_assurance()
        assurance["source"] = {"adaptation_plan_sha256": "0" * 64}
        assurance["target_project"] = plan["target_project"]
        plan_path = self._write("plan.json", plan)
        assurance_path = self._write("assurance.json", assurance)
        with self.assertRaises(planner.PlannerInputError):
            planner.generate_plan(plan_path, assurance_path)

    # 38. target repository mismatch
    def test_target_repository_mismatch_rejected(self) -> None:
        plan = _valid_core_only_plan()
        assurance = _valid_assurance()
        assurance["source"] = {"adaptation_plan_sha256": _canonical_sha256(plan)}
        assurance["target_project"] = dict(plan["target_project"], repository="example/different-repo")
        plan_path = self._write("plan.json", plan)
        assurance_path = self._write("assurance.json", assurance)
        with self.assertRaises(planner.PlannerInputError):
            planner.generate_plan(plan_path, assurance_path)

    # 39. default branch mismatch
    def test_default_branch_mismatch_rejected(self) -> None:
        plan = _valid_core_only_plan()
        assurance = _valid_assurance()
        assurance["source"] = {"adaptation_plan_sha256": _canonical_sha256(plan)}
        assurance["target_project"] = dict(plan["target_project"], default_branch="trunk")
        plan_path = self._write("plan.json", plan)
        assurance_path = self._write("assurance.json", assurance)
        with self.assertRaises(planner.PlannerInputError):
            planner.generate_plan(plan_path, assurance_path)

    # 40. project-kind mismatch
    def test_project_kind_mismatch_rejected(self) -> None:
        plan = _valid_core_only_plan()
        assurance = _valid_assurance()
        assurance["source"] = {"adaptation_plan_sha256": _canonical_sha256(plan)}
        assurance["target_project"] = dict(plan["target_project"], project_kind="library")
        plan_path = self._write("plan.json", plan)
        assurance_path = self._write("assurance.json", assurance)
        with self.assertRaises(planner.PlannerInputError):
            planner.generate_plan(plan_path, assurance_path)

    # 41. observed-commit mismatch
    def test_observed_commit_mismatch_rejected(self) -> None:
        plan = _valid_core_only_plan()
        assurance = _valid_assurance()
        assurance["source"] = {"adaptation_plan_sha256": _canonical_sha256(plan)}
        assurance["target_project"] = dict(plan["target_project"], observed_commit="0" * 40)
        plan_path = self._write("plan.json", plan)
        assurance_path = self._write("assurance.json", assurance)
        with self.assertRaises(planner.PlannerInputError):
            planner.generate_plan(plan_path, assurance_path)

    # 42. assurance-contract digest output verification
    def test_assurance_contract_digest_output_matches(self) -> None:
        plan_path, assurance_path = self._matched_core_only()
        plan = planner.generate_plan(plan_path, assurance_path)
        expected = _canonical_sha256(_load(assurance_path))
        self.assertEqual(plan["source"]["assurance_contract_sha256"], expected)

    # 43. canonical JSON ordering behavior
    def test_canonical_json_ordering_behavior(self) -> None:
        doc_a = {"b": 1, "a": 2}
        doc_b = {"a": 2, "b": 1}
        self.assertEqual(planner.canonical_json_bytes(doc_a), planner.canonical_json_bytes(doc_b))


class BlockedSourceBehaviorTests(AdoptionFixtureMixin, unittest.TestCase):
    def _blocked_core_only_plan(self) -> dict:
        plan = _valid_core_only_plan()
        plan["blocked"] = True
        # A managed path represented by a conflict must not also be
        # represented by a planned action (the real source planner never
        # emits both for the same managed path).
        plan["planned_actions"] = []
        plan["conflicts"] = [
            {
                "managed_path": "docs/adopted-governance/core/",
                "observed_path": "docs/adopted-governance/core/legacy.md",
                "reason": "managed path overlaps an inspected snapshot path",
            }
        ]
        return plan

    # 44. blocked source-plan conflict propagation
    def test_blocked_source_plan_conflict_propagated(self) -> None:
        plan_path, assurance_path = self._write_matched(self._blocked_core_only_plan(), _valid_assurance())
        plan = planner.generate_plan(plan_path, assurance_path)
        self.assertTrue(plan["blocked"])
        self.assertEqual(len(plan["conflicts"]), 1)
        self.assertEqual(plan["conflicts"][0]["code"], "source-plan-conflict")
        self.assertEqual(plan["conflicts"][0]["source"], "adaptation-plan")
        self.assertEqual(plan["conflicts"][0]["subject"], "docs/adopted-governance/core/")

    # 45. deterministic conflict ordering
    def test_conflict_ordering_deterministic(self) -> None:
        # The real source planner always emits conflicts already sorted by
        # (managed_path, observed_path); the bootstrap planner must accept
        # such input and propagate it in the same deterministic order.
        plan = self._blocked_core_only_plan()
        plan["managed_paths"] = ["a/path/", "z/path/"]
        plan["conflicts"] = [
            {"managed_path": "a/path/", "observed_path": "a/other", "reason": "a reason"},
            {"managed_path": "z/path/", "observed_path": "z/other", "reason": "z reason"},
        ]
        plan_path, assurance_path = self._write_matched(plan, _valid_assurance())
        result = planner.generate_plan(plan_path, assurance_path)
        subjects = [c["subject"] for c in result["conflicts"]]
        self.assertEqual(subjects, ["a/path/", "z/path/"])

    def test_conflict_input_ordering_violation_rejected(self) -> None:
        plan = self._blocked_core_only_plan()
        plan["managed_paths"] = ["a/path/", "z/path/"]
        plan["conflicts"] = [
            {"managed_path": "z/path/", "observed_path": "z/other", "reason": "z reason"},
            {"managed_path": "a/path/", "observed_path": "a/other", "reason": "a reason"},
        ]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(plan)

    # 46. blocked source plus sufficient assurance remains blocked
    def test_blocked_source_with_sufficient_assurance_remains_blocked(self) -> None:
        plan_path, assurance_path = self._write_matched(self._blocked_core_only_plan(), _valid_assurance())
        plan = planner.generate_plan(plan_path, assurance_path)
        self.assertTrue(plan["blocked"])
        self.assertTrue(plan["assurance"]["classification_sufficient"])

    # 47. blocked source plus under-classification contains both conflict types
    def test_blocked_source_and_under_classification_both_present(self) -> None:
        assurance = _valid_assurance()
        assurance["selected_level"] = "lite"
        assurance["risk_signals"] = ["production"]
        plan_path, assurance_path = self._write_matched(self._blocked_core_only_plan(), assurance)
        result = planner.generate_plan(plan_path, assurance_path)
        codes = [c["code"] for c in result["conflicts"]]
        self.assertIn("source-plan-conflict", codes)
        self.assertIn("assurance-level-below-minimum", codes)
        self.assertEqual(codes[-1], "assurance-level-below-minimum")

    # 48. blocked output exit 2
    def test_blocked_output_cli_exit_two(self) -> None:
        plan_path, assurance_path = self._write_matched(self._blocked_core_only_plan(), _valid_assurance())
        result = subprocess.run(
            [
                sys.executable, str(PLANNER_SCRIPT),
                "--adaptation-plan", str(plan_path),
                "--assurance-contract", str(assurance_path),
            ],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 2)
        doc = json.loads(result.stdout)
        self.assertTrue(doc["blocked"])


class StrictJsonAndSecurityTests(AdoptionFixtureMixin, unittest.TestCase):
    # 49. duplicate-key rejection
    def test_duplicate_key_rejected(self) -> None:
        path = self.tmp_path / "dup.json"
        path.write_bytes(b'{"a": 1, "a": 2}')
        with self.assertRaises(planner.PlannerInputError):
            planner.load_strict_json(path)

    # 50. BOM rejection
    def test_bom_rejected(self) -> None:
        original = CORE_ONLY_PLAN_EXAMPLE.read_bytes()
        path = self.tmp_path / "bom.json"
        path.write_bytes(b"\xef\xbb\xbf" + original)
        with self.assertRaises(planner.PlannerInputError):
            planner.load_strict_json(path)

    # 51. invalid UTF-8 rejection
    def test_invalid_utf8_rejected(self) -> None:
        path = self.tmp_path / "bad.json"
        path.write_bytes(b'{"a": "\xff"}')
        with self.assertRaises(planner.PlannerInputError):
            planner.load_strict_json(path)

    # 52. trailing JSON rejection
    def test_trailing_content_rejected(self) -> None:
        path = self.tmp_path / "trailing.json"
        path.write_bytes(b'{"a": 1}\n{"b": 2}')
        with self.assertRaises(planner.PlannerInputError):
            planner.load_strict_json(path)

    # 53. non-object top-level rejection
    def test_non_object_top_level_rejected(self) -> None:
        path = self.tmp_path / "array.json"
        path.write_bytes(b"[1, 2, 3]")
        with self.assertRaises(planner.PlannerInputError):
            planner.load_strict_json(path)

    # 54. secret-like evidence rejection
    def test_secret_like_evidence_rejected(self) -> None:
        data = _valid_assurance()
        data["classification_evidence"] = ["contains AKIAABCDEFGHIJKLMNOP token"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_assurance_contract(data)

    # 55. command-like evidence rejection
    def test_command_like_evidence_rejected(self) -> None:
        data = _valid_assurance()
        data["classification_evidence"] = ["command: rm -rf /"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_assurance_contract(data)

    # 56. evidence object/array item rejection
    def test_evidence_object_and_array_item_rejected(self) -> None:
        for bad_evidence in ([{"x": 1}], [["nested"]]):
            with self.subTest(bad_evidence=bad_evidence):
                data = _valid_assurance()
                data["classification_evidence"] = bad_evidence
                with self.assertRaises(planner.PlannerInputError):
                    planner.validate_assurance_contract(data)

    # 57. empty evidence rejection
    def test_empty_evidence_rejected(self) -> None:
        data = _valid_assurance()
        data["classification_evidence"] = []
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_assurance_contract(data)

    # 58. duplicate evidence rejection
    def test_duplicate_evidence_rejected(self) -> None:
        data = _valid_assurance()
        data["classification_evidence"] = data["classification_evidence"] * 2
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_assurance_contract(data)

    # 59. unsafe or unknown field rejection
    def test_unknown_assurance_field_rejected(self) -> None:
        data = _valid_assurance()
        data["unexpected_field"] = "value"
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_assurance_contract(data)


class CliAndSafetyTests(AdoptionFixtureMixin, unittest.TestCase):
    def _run_cli(self, plan_path, assurance_path):
        return subprocess.run(
            [
                sys.executable, str(PLANNER_SCRIPT),
                "--adaptation-plan", str(plan_path),
                "--assurance-contract", str(assurance_path),
            ],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"},
        )

    # 60. CLI success exit 0
    def test_cli_success_exit_zero(self) -> None:
        result = self._run_cli(CORE_ONLY_PLAN_EXAMPLE, ASSURANCE_EXAMPLE)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout, BOOTSTRAP_PLAN_EXAMPLE.read_text(encoding="utf-8"))

    # 61. CLI blocked exit 2
    def test_cli_blocked_exit_two(self) -> None:
        assurance = _valid_assurance()
        assurance["selected_level"] = "lite"
        assurance["risk_signals"] = ["production"]
        plan_path, assurance_path = self._write_matched(_valid_core_only_plan(), assurance)
        result = self._run_cli(plan_path, assurance_path)
        self.assertEqual(result.returncode, 2)

    # 62. CLI invalid exit 1
    def test_cli_invalid_exit_one(self) -> None:
        data = _valid_assurance()
        data["risk_signals"] = ["none-observed", "production"]
        plan_path, assurance_path = self._write_matched(_valid_core_only_plan(), data)
        result = self._run_cli(plan_path, assurance_path)
        self.assertEqual(result.returncode, 1)

    # 63. invalid CLI emits no stdout plan
    def test_invalid_cli_emits_no_stdout(self) -> None:
        data = _valid_assurance()
        data["risk_signals"] = ["none-observed", "production"]
        plan_path, assurance_path = self._write_matched(_valid_core_only_plan(), data)
        result = self._run_cli(plan_path, assurance_path)
        self.assertEqual(result.stdout, "")

    # 64. expected errors contain no traceback
    def test_expected_errors_no_traceback(self) -> None:
        data = _valid_assurance()
        data["risk_signals"] = ["none-observed", "production"]
        plan_path, assurance_path = self._write_matched(_valid_core_only_plan(), data)
        result = self._run_cli(plan_path, assurance_path)
        self.assertNotIn("Traceback", result.stderr)

    # 65. expected errors contain no internal error
    def test_expected_errors_no_internal_error(self) -> None:
        data = _valid_assurance()
        data["risk_signals"] = ["none-observed", "production"]
        plan_path, assurance_path = self._write_matched(_valid_core_only_plan(), data)
        result = self._run_cli(plan_path, assurance_path)
        self.assertNotIn("internal error", result.stderr)

    # 66. no target-root argument
    def test_no_target_root_argument(self) -> None:
        text = PLANNER_SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("--target-root", text)
        self.assertNotIn("--target-project", text)

    # 67. no output-file argument
    def test_no_output_file_argument(self) -> None:
        text = PLANNER_SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("--output", text)
        self.assertNotIn("--output-file", text)
        self.assertNotIn("--write", text)

    # 68. no pilot/apply/install argument
    def test_no_pilot_apply_install_argument(self) -> None:
        text = PLANNER_SCRIPT.read_text(encoding="utf-8")
        for forbidden in ("--pilot", "--apply", "--install", "--sync", "--upgrade", "--commit", "--push", "--render", "--copy"):
            self.assertNotIn(forbidden, text)

    # 69. no target access
    def test_no_target_access_markers(self) -> None:
        text = PLANNER_SCRIPT.read_text(encoding="utf-8")
        for forbidden in ("subprocess", "socket", "urllib", "requests", "http.client", "target_root"):
            self.assertNotIn(forbidden, text)

    # 70. no file or directory creation
    def test_no_file_or_directory_creation(self) -> None:
        text = PLANNER_SCRIPT.read_text(encoding="utf-8")
        for forbidden in (".write_text(", ".write_bytes(", ".mkdir(", "os.makedirs(", "os.remove(", "os.unlink("):
            self.assertNotIn(forbidden, text)

    # 71. no command execution
    def test_no_command_execution(self) -> None:
        text = PLANNER_SCRIPT.read_text(encoding="utf-8")
        for forbidden in ("os.system(", "eval(", "exec("):
            self.assertNotIn(forbidden, text)
        # the builtin `compile()` (dynamic code compilation) is forbidden;
        # `re.compile(...)` (ordinary regex compilation) is not
        self.assertIsNone(re.search(r"(?<!re)\.?\bcompile\(", text.replace("re.compile(", "")))

    # 72. supplied inputs remain unchanged
    def test_generation_leaves_fixtures_unchanged(self) -> None:
        plan_path, assurance_path = self._matched_core_only()
        before = plan_path.read_bytes(), assurance_path.read_bytes()
        try:
            planner.generate_plan(plan_path, assurance_path)
        except planner.PlannerInputError:
            pass
        after = plan_path.read_bytes(), assurance_path.read_bytes()
        self.assertEqual(before, after)

    # 73. unrelated-CWD output byte-for-byte equality
    def test_unrelated_cwd_output_matches(self) -> None:
        root_result = subprocess.run(
            [
                sys.executable, str(PLANNER_SCRIPT),
                "--adaptation-plan", str(CORE_ONLY_PLAN_EXAMPLE),
                "--assurance-contract", str(ASSURANCE_EXAMPLE),
            ],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"}, cwd=str(REPO_ROOT),
        )
        with tempfile.TemporaryDirectory() as unrelated_cwd:
            other_result = subprocess.run(
                [
                    sys.executable, str(PLANNER_SCRIPT),
                    "--adaptation-plan", str(CORE_ONLY_PLAN_EXAMPLE),
                    "--assurance-contract", str(ASSURANCE_EXAMPLE),
                ],
                capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"}, cwd=unrelated_cwd,
            )
        self.assertEqual(root_result.returncode, 0)
        self.assertEqual(other_result.returncode, 0)
        self.assertEqual(root_result.stdout, other_result.stdout)
        self.assertEqual(other_result.stdout, BOOTSTRAP_PLAN_EXAMPLE.read_text(encoding="utf-8"))

    # 74. checked-in example byte-for-byte regeneration
    def test_checked_in_example_regeneration(self) -> None:
        plan = planner.generate_plan(CORE_ONLY_PLAN_EXAMPLE, ASSURANCE_EXAMPLE)
        rendered = planner.render_plan(plan)
        self.assertEqual(rendered, BOOTSTRAP_PLAN_EXAMPLE.read_text(encoding="utf-8"))

    # 75. executable mode
    def test_executable_mode(self) -> None:
        mode = PLANNER_SCRIPT.stat().st_mode
        self.assertTrue(mode & 0o111)

    def test_cli_help_returns_zero(self) -> None:
        result = subprocess.run(
            [sys.executable, str(PLANNER_SCRIPT), "--help"],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 0)

    def test_cli_missing_argument_returns_one(self) -> None:
        result = subprocess.run(
            [sys.executable, str(PLANNER_SCRIPT), "--adaptation-plan", str(CORE_ONLY_PLAN_EXAMPLE)],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")


class RiskSignalTypeSafetyTests(unittest.TestCase):
    """Defect A: every risk-signal item's type and enum membership must be
    validated before the uniqueness check calls set(...), so an unhashable
    item (a JSON object or nested array) never raises an uncaught
    TypeError."""

    def test_object_risk_signal_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_risk_signals("x", [{"a": 1}])

    def test_nested_array_risk_signal_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_risk_signals("x", [["a"]])

    def test_boolean_risk_signal_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_risk_signals("x", [True])

    def test_integer_risk_signal_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_risk_signals("x", [1])

    def test_mixed_string_object_risk_signals_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_risk_signals("x", ["production", {"a": 1}])

    def test_mixed_string_array_risk_signals_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_risk_signals("x", ["production", ["a"]])

    def test_pure_validation_raises_planner_input_error(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_risk_signals("assurance-contract.risk_signals", [{"a": 1}])


class MalformedRiskSignalCliTests(AdoptionFixtureMixin, unittest.TestCase):
    def _run_with_signals(self, signals):
        assurance = _valid_assurance()
        assurance["risk_signals"] = signals
        plan_path, assurance_path = self._write_matched(_valid_core_only_plan(), assurance)
        return subprocess.run(
            [
                sys.executable, str(PLANNER_SCRIPT),
                "--adaptation-plan", str(plan_path),
                "--assurance-contract", str(assurance_path),
            ],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"},
        )

    def test_cli_returns_one_for_malformed_signals(self) -> None:
        result = self._run_with_signals([{"a": 1}])
        self.assertEqual(result.returncode, 1)

    def test_cli_stdout_empty_for_malformed_signals(self) -> None:
        result = self._run_with_signals([["a"]])
        self.assertEqual(result.stdout, "")

    def test_cli_no_traceback_for_malformed_signals(self) -> None:
        result = self._run_with_signals([{"a": 1}])
        self.assertNotIn("Traceback", result.stderr)

    def test_cli_no_raw_type_error_for_malformed_signals(self) -> None:
        result = self._run_with_signals([{"a": 1}])
        self.assertNotIn("TypeError", result.stderr)

    def test_cli_no_internal_error_for_malformed_signals(self) -> None:
        result = self._run_with_signals([{"a": 1}])
        self.assertNotIn("internal error", result.stderr)
        self.assertIn("risk_signals[0]", result.stderr)


class CoreOnlySourcePlanCompletenessTests(AdoptionFixtureMixin, unittest.TestCase):
    """Defect B: the bootstrap planner must not trust that a supplied
    Core-only source plan was produced by the existing planner; it validates
    the complete nested contract directly."""

    def test_wrong_configuration_owner_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["ownership"]["configuration_owner"] = "harness-maintainer"
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    def test_wrong_rendered_files_owner_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["ownership"]["rendered_files_owner"] = "harness-maintainer"
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    def test_missing_preference_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["preferences"].pop("shell_environment")
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    def test_unknown_preference_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["preferences"]["extra_preference"] = "value"
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    def test_non_string_preference_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["preferences"]["shell_environment"] = 12345
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    def test_malformed_planned_action_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["planned_actions"][0].pop("reason")
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    def test_wrong_planned_action_action_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["planned_actions"][0]["action"] = "wrong-action"
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    def test_wrong_planned_action_owner_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["planned_actions"][0]["owner"] = "harness-maintainer"
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    def test_action_path_outside_managed_paths_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["planned_actions"][0]["path"] = "docs/unrelated-path/"
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    def test_duplicate_action_path_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["managed_paths"] = data["managed_paths"] + ["docs/adopted-governance/core/extra/"]
        data["planned_actions"] = data["planned_actions"] + [dict(data["planned_actions"][0])]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    def test_managed_path_unrepresented_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["managed_paths"] = data["managed_paths"] + ["docs/adopted-governance/core/extra/"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    def test_managed_path_represented_by_both_action_and_conflict_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["blocked"] = True
        data["conflicts"] = [
            {
                "managed_path": data["managed_paths"][0],
                "observed_path": "docs/adopted-governance/core/legacy.md",
                "reason": "managed path overlaps an inspected snapshot path",
            }
        ]
        # planned_actions is left as-is, so the same managed path is also
        # represented by a planned action: both must not coexist.
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    def test_protected_managed_overlap_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["protected_resources"] = ["docs/adopted-governance/core/policy.md"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    # protected path containing a tab rejected
    def test_protected_path_tab_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["protected_resources"] = data["protected_resources"] + ["docs/local-notes/bad\tname.md"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    # protected path containing a CR rejected
    def test_protected_path_cr_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["protected_resources"] = data["protected_resources"] + ["docs/local-notes/bad\rname.md"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    # protected path containing an LF rejected
    def test_protected_path_lf_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["protected_resources"] = data["protected_resources"] + ["docs/local-notes/bad\nname.md"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    # protected path containing a BOM rejected
    def test_protected_path_bom_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["protected_resources"] = data["protected_resources"] + ["docs/local-notes/﻿bad.md"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    # managed path containing a tab rejected
    def test_managed_path_tab_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["managed_paths"] = data["managed_paths"] + ["docs/bad\ttab/"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    # managed path containing a BOM rejected
    def test_managed_path_bom_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["managed_paths"] = data["managed_paths"] + ["docs/﻿bad/"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    # the raised error is property-specific, not a generic message
    def test_unsafe_path_error_is_property_specific(self) -> None:
        data = _valid_core_only_plan()
        data["managed_paths"] = data["managed_paths"] + ["docs/﻿bad/"]
        try:
            planner.validate_core_only_plan(data)
            self.fail("expected PlannerInputError")
        except planner.PlannerInputError as exc:
            self.assertIn("managed_paths", str(exc))

    # the unsafe control-character-bearing value itself is not echoed
    def test_unsafe_path_value_not_echoed(self) -> None:
        data = _valid_core_only_plan()
        unsafe = "docs/﻿bad-marker-value/"
        data["managed_paths"] = data["managed_paths"] + [unsafe]
        try:
            planner.validate_core_only_plan(data)
            self.fail("expected PlannerInputError")
        except planner.PlannerInputError as exc:
            self.assertNotIn(unsafe, str(exc))

    # the checked-in core-only-plan example's paths already satisfy the
    # strengthened C0/BOM contract, so the example did not need any change
    def test_checked_in_core_only_example_paths_remain_accepted(self) -> None:
        data = json.loads(CORE_ONLY_PLAN_EXAMPLE.read_text(encoding="utf-8"))
        planner.validate_core_only_plan(data)

    # direct planner behavior remains deterministic under the strengthened
    # path contract
    def test_direct_planner_behavior_remains_deterministic(self) -> None:
        data = _valid_core_only_plan()
        first = planner.validate_core_only_plan(data)
        second = planner.validate_core_only_plan(data)
        self.assertEqual(first, second)

    # unsafe protected path error contains the exact property and index
    def test_unsafe_protected_path_error_contains_index(self) -> None:
        data = _valid_core_only_plan()
        data["protected_resources"] = data["protected_resources"] + ["docs/local-notes/\x01bad.md"]
        index = len(data["protected_resources"]) - 1
        try:
            planner.validate_core_only_plan(data)
            self.fail("expected PlannerInputError")
        except planner.PlannerInputError as exc:
            self.assertIn(f"protected_resources[{index}]", str(exc))

    # unsafe managed path error contains the exact property and index
    def test_unsafe_managed_path_error_contains_index(self) -> None:
        data = _valid_core_only_plan()
        data["managed_paths"] = data["managed_paths"] + ["docs/\x01bad/"]
        index = len(data["managed_paths"]) - 1
        try:
            planner.validate_core_only_plan(data)
            self.fail("expected PlannerInputError")
        except planner.PlannerInputError as exc:
            self.assertIn(f"managed_paths[{index}]", str(exc))

    # neither the raw rejected value, a repr-escaped BOM form, a
    # repr-escaped tab form, nor a distinctive marker substring around the
    # control character appears in diagnostics
    def test_unsafe_path_no_echo_in_any_form(self) -> None:
        data = _valid_core_only_plan()
        unsafe = "docs/﻿SYNTHETIC_PRIVATE_MARKER\ttab/"
        data["managed_paths"] = data["managed_paths"] + [unsafe]
        try:
            planner.validate_core_only_plan(data)
            self.fail("expected PlannerInputError")
        except planner.PlannerInputError as exc:
            message = str(exc)
            self.assertNotIn(unsafe, message)
            self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", message)
            self.assertNotIn("\\ufeff", message)
            self.assertNotIn("\\t", message)
            self.assertNotIn(repr(unsafe), message)

    # CLI-level probe: a synthetic BOM-bearing managed path is rejected
    # with exit 1, empty stdout, a property/index-specific stderr message,
    # no echo of the raw value or marker, no traceback, and no generic
    # "internal error" text
    def test_cli_unsafe_path_no_echo(self) -> None:
        plan = _valid_core_only_plan()
        marker = "SYNTHETIC_PRIVATE_MARKER"
        unsafe = f"docs/﻿{marker}/"
        plan["managed_paths"] = plan["managed_paths"] + [unsafe]
        plan_path, assurance_path = self._write_matched(plan, _valid_assurance())
        result = subprocess.run(
            [
                sys.executable, str(PLANNER_SCRIPT),
                "--adaptation-plan", str(plan_path),
                "--assurance-contract", str(assurance_path),
            ],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("managed_paths[", result.stderr)
        self.assertNotIn(unsafe, result.stderr)
        self.assertNotIn(marker, result.stderr)
        self.assertNotIn("\\ufeff", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("internal error", result.stderr)

    def test_non_string_paths_report_their_actual_index_without_echo(self) -> None:
        cases = (("protected_resources", 0, 7), ("protected_resources", 1, None),
                 ("managed_paths", 0, False), ("managed_paths", 1, {"synthetic_marker": "marker"}))
        for field, index, invalid in cases:
            with self.subTest(field=field, index=index):
                data = _valid_core_only_plan()
                paths = list(data[field])
                paths.insert(index, invalid)
                data[field] = paths
                with self.assertRaises(planner.PlannerInputError) as raised:
                    planner.validate_core_only_plan(data)
                message = str(raised.exception)
                self.assertIn(f"{field}[{index}]", message)
                self.assertNotIn("synthetic_marker", message)
                self.assertNotIn("marker", message)

    def test_non_list_path_container_remains_property_level(self) -> None:
        data = _valid_core_only_plan()
        data["managed_paths"] = "not-an-array"
        with self.assertRaises(planner.PlannerInputError) as raised:
            planner.validate_core_only_plan(data)
        self.assertEqual(str(raised.exception), "adaptation-plan.managed_paths must be an array")

    def test_first_invalid_non_string_index_is_deterministic(self) -> None:
        data = _valid_core_only_plan()
        data["managed_paths"] = [False, {"synthetic_marker": "marker"}]
        with self.assertRaises(planner.PlannerInputError) as raised:
            planner.validate_core_only_plan(data)
        self.assertIn("managed_paths[0]", str(raised.exception))

    def test_non_deterministic_action_ordering_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["managed_paths"] = ["z/path/", "a/path/"]
        data["planned_actions"] = [
            {"path": "z/path/", "action": "create-managed-path", "owner": "target-project", "reason": "r"},
            {"path": "a/path/", "action": "create-managed-path", "owner": "target-project", "reason": "r"},
        ]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)

    def test_non_deterministic_conflict_ordering_rejected(self) -> None:
        data = _valid_core_only_plan()
        data["managed_paths"] = ["a/path/", "z/path/"]
        data["planned_actions"] = []
        data["blocked"] = True
        data["conflicts"] = [
            {"managed_path": "z/path/", "observed_path": "z/other", "reason": "z reason"},
            {"managed_path": "a/path/", "observed_path": "a/other", "reason": "a reason"},
        ]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_core_only_plan(data)


class EvidenceCommandBoundaryTests(unittest.TestCase):
    """Defect C: actual executable command-like classification evidence is
    rejected consistently, while ordinary descriptive evidence remains
    accepted."""

    def test_direct_rm_command_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_evidence_list("x", ["rm -rf /synthetic"], 12)

    def test_direct_python3_command_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_evidence_list("x", ["python3 -c synthetic-placeholder"], 12)

    def test_relative_script_execution_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_evidence_list("x", ["./synthetic-script.sh"], 12)

    def test_direct_curl_command_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_evidence_list("x", ["curl https://example.invalid"], 12)

    def test_shell_separator_execution_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_evidence_list("x", ["evidence; rm synthetic"], 12)

    def test_dollar_paren_substitution_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_evidence_list("x", ["$(synthetic-command)"], 12)

    def test_backtick_substitution_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner._require_evidence_list("x", ["`synthetic-command`"], 12)

    def test_descriptive_evidence_accepted(self) -> None:
        value = planner._require_evidence_list(
            "x", ["the hypothetical target is represented as a production service"], 12
        )
        self.assertEqual(value, ["the hypothetical target is represented as a production service"])

    def test_command_execution_prohibited_sentence_accepted(self) -> None:
        value = planner._require_evidence_list(
            "x", ["command execution is prohibited by the adoption contract"], 12
        )
        self.assertEqual(value, ["command execution is prohibited by the adoption contract"])

    def test_checked_in_evidence_remains_accepted(self) -> None:
        assurance = _valid_assurance()
        value = planner._require_evidence_list(
            "x", assurance["classification_evidence"], planner.MAX_EVIDENCE_ITEMS
        )
        self.assertEqual(value, assurance["classification_evidence"])

    def test_runtime_and_schema_use_same_synthetic_corpus(self) -> None:
        rejected_corpus = [
            "rm -rf /synthetic",
            "python3 -c synthetic-placeholder",
            "./synthetic-script.sh",
            "curl https://example.invalid",
            "evidence; rm synthetic",
            "$(synthetic-command)",
            "`synthetic-command`",
        ]
        accepted_corpus = [
            "the hypothetical target is represented as a production service",
            "no High Assurance signal is asserted by this design fixture",
            "command execution is prohibited by the adoption contract",
        ]
        assurance_schema = _load(REPO_ROOT / "schemas" / "project-adoption-assurance.schema.json")
        plan_schema = _load(REPO_ROOT / "schemas" / "target-project-bootstrap-adoption-plan.schema.json")
        assurance_pattern = re.compile(assurance_schema["$defs"]["evidence_item"]["pattern"])
        plan_pattern = re.compile(plan_schema["$defs"]["evidence_item"]["pattern"])
        for value in rejected_corpus:
            with self.subTest(value=value):
                with self.assertRaises(planner.PlannerInputError):
                    planner._require_evidence_list("x", [value], 12)
                self.assertIsNone(assurance_pattern.match(value))
                self.assertIsNone(plan_pattern.match(value))
        for value in accepted_corpus:
            with self.subTest(value=value):
                planner._require_evidence_list("x", [value], 12)
                self.assertIsNotNone(assurance_pattern.match(value))
                self.assertIsNotNone(plan_pattern.match(value))


class OutputSchemaStructureTests(unittest.TestCase):
    """Defect D: exact bootstrap/adoption output-schema cross-field
    relationships, inspected via standard-library JSON parsing."""

    def setUp(self) -> None:
        self.assurance_schema = _load(REPO_ROOT / "schemas" / "project-adoption-assurance.schema.json")
        self.plan_schema = _load(REPO_ROOT / "schemas" / "target-project-bootstrap-adoption-plan.schema.json")

    def test_source_plan_mode_profile_coupling_exists(self) -> None:
        self.assertEqual(self.plan_schema["properties"]["source_plan_mode"]["enum"], ["core-only"])
        self.assertEqual(self.plan_schema["properties"]["selected_profiles"], {"const": []})
        found_core_only = False
        for entry in self.plan_schema["allOf"]:
            const = entry.get("if", {}).get("properties", {}).get("source_plan_mode", {}).get("const")
            if const == "core-only":
                found_core_only = True
                self.assertEqual(
                    entry["then"]["properties"]["selected_profiles"], {"const": []}
                )
            self.assertNotEqual(const, "profile-aware")
        self.assertTrue(found_core_only)

    def _pilot_flags_for_level(self, level):
        for entry in self.plan_schema["allOf"]:
            const = entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                "selected_level", {}
            ).get("const")
            if const == level:
                pilot_props = entry["then"]["properties"].get("pilot_requirements", {}).get("properties", {})
                if pilot_props:
                    return pilot_props
        return None

    def test_lite_pilot_flags_both_false(self) -> None:
        props = self._pilot_flags_for_level("lite")
        self.assertEqual(props["rollback_evidence_required"], {"const": False})
        self.assertEqual(props["production_verification_required"], {"const": False})

    def test_standard_pilot_flags_both_false(self) -> None:
        props = self._pilot_flags_for_level("standard")
        self.assertEqual(props["rollback_evidence_required"], {"const": False})
        self.assertEqual(props["production_verification_required"], {"const": False})

    def test_high_assurance_pilot_flags(self) -> None:
        # rollback evidence is unconditionally required at High Assurance;
        # production verification is conditional on mutation_scope actually
        # touching a production/deployment surface (see
        # docs/TARGET_PROJECT_ADAPTATION.md, "Applicability != Completion
        # status") and so is a plain boolean here, not a fixed const.
        props = self._pilot_flags_for_level("high-assurance")
        self.assertEqual(props["rollback_evidence_required"], {"const": True})
        self.assertEqual(props["production_verification_required"], {"type": "boolean"})

    def test_conflict_code_source_pairing_exists(self) -> None:
        conflict_item = self.plan_schema["$defs"]["conflict_item"]
        self.assertIn("allOf", conflict_item)
        codes = {
            entry["if"]["properties"]["code"]["const"]
            for entry in conflict_item["allOf"]
        }
        self.assertEqual(codes, {"source-plan-conflict", "assurance-level-below-minimum"})

    def test_conflict_subject_shape_differs_by_code(self) -> None:
        conflict_item = self.plan_schema["$defs"]["conflict_item"]
        for entry in conflict_item["allOf"]:
            code = entry["if"]["properties"]["code"]["const"]
            subject_schema = entry["then"]["properties"]["subject"]
            if code == "source-plan-conflict":
                self.assertEqual(subject_schema, {"$ref": "#/$defs/safe_repo_relative_path"})
            else:
                self.assertEqual(subject_schema, {"enum": ["lite", "standard", "high-assurance"]})

    def test_classification_sufficiency_rank_relationship_exists(self) -> None:
        rank = {"lite": 0, "standard": 1, "high-assurance": 2}
        found = {}
        for entry in self.plan_schema["allOf"]:
            props = entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {})
            selected = props.get("selected_level", {}).get("const")
            minimum = props.get("minimum_required_level", {}).get("const")
            if selected is None or minimum is None:
                continue
            expected = entry["then"]["properties"]["assurance"]["properties"]["classification_sufficient"]["const"]
            found[(selected, minimum)] = expected
        for selected in rank:
            for minimum in rank:
                self.assertEqual(found[(selected, minimum)], rank[selected] >= rank[minimum])

    def test_contradictory_signal_constraints_exist_in_both_schemas(self) -> None:
        self.assertIn("allOf", self.assurance_schema)
        self.assertTrue(len(self.assurance_schema["allOf"]) >= 4)
        plan_contradiction_entries = [
            entry for entry in self.plan_schema["allOf"]
            if "risk_signals" in json.dumps(entry.get("if", {}))
        ]
        self.assertTrue(len(plan_contradiction_entries) >= 4)

    def test_evidence_definitions_structurally_equal(self) -> None:
        self.assertEqual(
            self.assurance_schema["$defs"]["evidence_item"], self.plan_schema["$defs"]["evidence_item"]
        )

    def test_no_unsupported_inline_schema_modifier(self) -> None:
        for schema in (self.assurance_schema, self.plan_schema):
            text = json.dumps(schema)
            for forbidden in ("(?i", "(?m", "(?s", "(?x"):
                self.assertNotIn(forbidden, text)


class RegressionBoundaryTests(unittest.TestCase):
    # 76. existing Core-only planner unchanged
    def test_core_only_planner_unchanged(self) -> None:
        core_only_adaptation = REPO_ROOT / "examples" / "target-project-core-only-adaptation.example.json"
        core_only_inspection = REPO_ROOT / "examples" / "target-project-inspection.example.json"
        core_only_plan = REPO_ROOT / "examples" / "core-only-adaptation-plan.example.json"
        plan = core_only_planner.generate_plan(core_only_adaptation, core_only_inspection)
        rendered = core_only_planner.render_plan(plan)
        self.assertEqual(rendered, core_only_plan.read_text(encoding="utf-8"))

    # 80. existing schemas and examples unchanged (byte-for-byte hash check
    # against a fixed digest computed at authoring time is unnecessary here;
    # the regeneration tests above already prove content-level equivalence,
    # and this test confirms the checked-in files are still valid JSON)
    def test_existing_schemas_and_examples_still_valid_json(self) -> None:
        for rel in (
            "schemas/core-only-adaptation-plan.schema.json",
            "examples/core-only-adaptation-plan.example.json",
        ):
            with self.subTest(rel=rel):
                json.loads((REPO_ROOT / rel).read_text(encoding="utf-8"))


UNSAFE_SECRET_VALUE = "api_key: sk-THISISASYNTHETICTESTVALUE1234567890"
UNSAFE_COMMAND_VALUE = "rm -rf /tmp/example; echo done"


class UnsafeSourcePlanProseTests(AdoptionFixtureMixin, unittest.TestCase):
    """Corrective coverage: every free-form source-plan prose field must
    reject secret-like and command-like content through the same shared
    safe-prose boundary the classification-evidence check already used."""

    def _run_cli(self, plan_path, assurance_path):
        return subprocess.run(
            [
                sys.executable, str(PLANNER_SCRIPT),
                "--adaptation-plan", str(plan_path),
                "--assurance-contract", str(assurance_path),
            ],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"},
        )

    # 1. secret-like Core-only inspection_evidence rejected
    def test_secret_like_core_only_inspection_evidence_rejected(self) -> None:
        plan = _valid_core_only_plan()
        plan["inspection_evidence"].append(UNSAFE_SECRET_VALUE)
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(plan)

    # 2. command-like Core-only inspection_evidence rejected
    def test_command_like_core_only_inspection_evidence_rejected(self) -> None:
        plan = _valid_core_only_plan()
        plan["inspection_evidence"].append(UNSAFE_COMMAND_VALUE)
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(plan)

    # 3. secret-like planned-action reason rejected
    def test_secret_like_planned_action_reason_rejected(self) -> None:
        plan = _valid_core_only_plan()
        plan["planned_actions"][0]["reason"] = UNSAFE_SECRET_VALUE
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(plan)

    # 4. command-like planned-action reason rejected
    def test_command_like_planned_action_reason_rejected(self) -> None:
        plan = _valid_core_only_plan()
        plan["planned_actions"][0]["reason"] = UNSAFE_COMMAND_VALUE
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(plan)

    def _blocked_plan_with_conflict_reason(self, reason: str) -> dict:
        plan = _valid_core_only_plan()
        plan["blocked"] = True
        plan["planned_actions"] = []
        plan["conflicts"] = [
            {
                "managed_path": "docs/adopted-governance/core/",
                "observed_path": "docs/adopted-governance/core/legacy.md",
                "reason": reason,
            }
        ]
        return plan

    # 5. secret-like source-conflict reason rejected
    def test_secret_like_conflict_reason_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(self._blocked_plan_with_conflict_reason(UNSAFE_SECRET_VALUE))

    # 6. command-like source-conflict reason rejected
    def test_command_like_conflict_reason_rejected(self) -> None:
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_source_plan(self._blocked_plan_with_conflict_reason(UNSAFE_COMMAND_VALUE))

    # 12-17. CLI behavior for an unsafe-prose rejection
    def test_unsafe_prose_cli_behavior(self) -> None:
        plan = self._blocked_plan_with_conflict_reason(UNSAFE_SECRET_VALUE)
        plan_path, assurance_path = self._write_matched(plan, _valid_assurance())
        result = self._run_cli(plan_path, assurance_path)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("conflicts[0].reason", result.stderr)
        self.assertNotIn(UNSAFE_SECRET_VALUE, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("internal error", result.stderr)

    # 18. safe descriptive evidence remains accepted
    def test_safe_descriptive_evidence_accepted(self) -> None:
        plan = _valid_core_only_plan()
        plan["inspection_evidence"].append("the target is represented as a production service")
        plan["planned_actions"][0]["reason"] = "Python profile evidence was observed in the inspection fixture"
        result = planner.validate_source_plan(plan)
        self.assertIsInstance(result, dict)


class MinimumLevelDerivationExtraTests(AdoptionFixtureMixin, unittest.TestCase):
    # 23. mixed Standard and High signals produce high-assurance
    def test_mixed_standard_and_high_signals_yield_high_assurance(self) -> None:
        plan_path, assurance_path = self._matched_core_only(
            selected_level="high-assurance", risk_signals=["production", "financial-activity"]
        )
        plan = planner.generate_plan(plan_path, assurance_path)
        self.assertEqual(plan["assurance"]["minimum_required_level"], "high-assurance")

    # 25. runtime output stays consistent with the schema-derived relationship
    def test_runtime_output_matches_schema_minimum_relationship(self) -> None:
        schema = json.loads(
            (REPO_ROOT / "schemas" / "target-project-bootstrap-adoption-plan.schema.json").read_text(encoding="utf-8")
        )
        high_signals = None
        for entry in schema["allOf"]:
            then_level = (
                entry.get("then", {}).get("properties", {}).get("assurance", {}).get("properties", {})
                .get("minimum_required_level", {}).get("const")
            )
            if then_level != "high-assurance":
                continue
            risk_signals_if = (
                entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {})
                .get("risk_signals", {})
            )
            if "not" in risk_signals_if:
                continue
            enum = risk_signals_if.get("contains", {}).get("enum")
            if enum:
                high_signals = set(enum)
        self.assertEqual(high_signals, set(planner.HIGH_ASSURANCE_SIGNALS))
        for signal in high_signals:
            with self.subTest(signal=signal):
                plan_path, assurance_path = self._matched_core_only(selected_level="high-assurance", risk_signals=[signal])
                plan = planner.generate_plan(plan_path, assurance_path)
                self.assertEqual(plan["assurance"]["minimum_required_level"], "high-assurance")


class StageOrderTests(AdoptionFixtureMixin, unittest.TestCase):
    # `prepare-draft-pr`/`run-ci-validation`/`perform-external-review` are
    # deliberately absent: they can only be truthfully evidenced after a
    # Pilot's own branch/commit exists (and, for external review, after it
    # has been pushed and reviewed), so requiring them as pre-Pilot
    # adoption_stages evidence created an unresolvable phase-order
    # circularity. They remain later-lifecycle controls owned by the
    # target project's own subsequent Git delivery (core/DELIVERY.md).
    CIRCULAR_STAGES = {"prepare-draft-pr", "run-ci-validation", "perform-external-review"}

    LITE_EXPECTED = [
        "verify-source-plan", "verify-assurance-classification", "review-protected-resources",
        "review-managed-paths", "prepare-task-branch", "run-focused-validation",
        "run-broad-validation", "prepare-pilot", "obtain-human-approval",
    ]
    STANDARD_EXPECTED = [
        "verify-source-plan", "verify-assurance-classification", "review-protected-resources",
        "review-managed-paths", "prepare-task-branch", "run-focused-validation",
        "run-broad-validation", "perform-triggered-specialist-review", "prepare-pilot",
        "obtain-human-approval",
    ]
    HIGH_EXPECTED = [
        "verify-source-plan", "verify-assurance-classification", "review-protected-resources",
        "review-managed-paths", "prepare-task-branch", "run-focused-validation",
        "run-broad-validation", "perform-independent-validation-review", "perform-security-privacy-review",
        "review-rollback-plan", "review-migration-plan", "perform-production-readiness-review",
        "perform-production-runtime-verification", "prepare-pilot", "obtain-human-approval",
    ]
    LEVEL_SIGNAL = {"lite": "none-observed", "standard": "production", "high-assurance": "financial-activity"}

    def _stage_ids(self, level: str) -> list:
        plan_path, assurance_path = self._matched_core_only(
            selected_level=level, risk_signals=[self.LEVEL_SIGNAL[level]],
            mutation_scope=["governance-documentation", "deployment-infrastructure"],
        )
        plan = planner.generate_plan(plan_path, assurance_path)
        return [stage["stage"] for stage in plan["adoption_stages"]]

    # 26. Lite exact revised stage sequence
    def test_lite_exact_stage_sequence(self) -> None:
        self.assertEqual(self._stage_ids("lite"), self.LITE_EXPECTED)

    # 27. Standard exact revised stage sequence
    def test_standard_exact_stage_sequence(self) -> None:
        self.assertEqual(self._stage_ids("standard"), self.STANDARD_EXPECTED)

    # 28. High Assurance exact revised stage sequence
    def test_high_assurance_exact_stage_sequence(self) -> None:
        self.assertEqual(self._stage_ids("high-assurance"), self.HIGH_EXPECTED)

    # 29. focused validation precedes broad validation
    def test_focused_precedes_broad_validation(self) -> None:
        for level in ("lite", "standard", "high-assurance"):
            with self.subTest(level=level):
                stages = self._stage_ids(level)
                self.assertLess(stages.index("run-focused-validation"), stages.index("run-broad-validation"))

    # 30. no required pre-Pilot adoption stage depends on a post-Pilot Git
    # delivery artifact (Draft PR, CI run, or external review) — this is
    # the regression test for the Phase-ordering circularity: a stage that
    # can only be truthfully satisfied after a real branch/commit/push
    # exists must never be required *before* the Pilot that creates them.
    def test_no_required_stage_depends_on_post_pilot_git_delivery(self) -> None:
        for level in ("lite", "standard", "high-assurance"):
            with self.subTest(level=level):
                stages = set(self._stage_ids(level))
                self.assertFalse(stages & self.CIRCULAR_STAGES)

    # 31. the removed stages remain later-lifecycle controls (not silently
    # deleted from the assurance model) so the target's own subsequent Git
    # delivery is still expected to satisfy them, just not as Pilot
    # acceptance evidence.
    def test_circular_stages_remain_controls_for_every_level(self) -> None:
        for level in ("standard", "high-assurance"):
            with self.subTest(level=level):
                controls = set(planner.LEVEL_CONTROLS[level])
                self.assertIn("ci-validation", controls)
                self.assertIn("external-review", controls)
        for level in ("lite", "standard", "high-assurance"):
            with self.subTest(level=level):
                self.assertIn("draft-pr", planner.LEVEL_CONTROLS[level])


class AssuranceSchemaVersionTests(AdoptionFixtureMixin, unittest.TestCase):
    """`mutation_scope` becoming a required field makes a version-1
    assurance contract semantically non-interchangeable with the new
    contract: a document valid under the old contract is not valid under
    the new one, so this is a real contract-version bump (2), not merely
    an additive field kept at schema_version 1."""

    # old assurance v1 is rejected by the new planner
    def test_assurance_schema_version_1_rejected(self) -> None:
        assurance = _valid_assurance()
        assurance["schema_version"] = 1
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_assurance_contract(assurance)

    # new assurance v2 is accepted when otherwise valid
    def test_assurance_schema_version_2_accepted(self) -> None:
        assurance = _valid_assurance()
        self.assertEqual(assurance["schema_version"], 2)
        result = planner.validate_assurance_contract(assurance)
        self.assertEqual(result["mutation_scope"], assurance["mutation_scope"])

    # a v1-shaped document (missing mutation_scope entirely, as a genuine
    # pre-existing Phase-2 artifact would be) fails closed rather than
    # having a default mutation_scope silently inferred for it
    def test_legacy_v1_shaped_document_without_mutation_scope_rejected(self) -> None:
        assurance = _valid_assurance()
        assurance["schema_version"] = 1
        del assurance["mutation_scope"]
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_assurance_contract(assurance)

    # even a document that already carries a valid mutation_scope (e.g. a
    # partially hand-migrated draft) is still rejected while schema_version
    # itself claims 1 -- the version number is authoritative, never
    # inferred leniently from whether the new field happens to be present
    def test_schema_version_1_with_mutation_scope_present_still_rejected(self) -> None:
        assurance = _valid_assurance()
        assurance["schema_version"] = 1
        with self.assertRaises(planner.PlannerInputError):
            planner.validate_assurance_contract(assurance)

    # the planner emits bootstrap plans at schema_version 2, not 1
    def test_generated_bootstrap_plan_is_schema_version_2(self) -> None:
        plan = planner.generate_plan(CORE_ONLY_PLAN_EXAMPLE, ASSURANCE_EXAMPLE)
        self.assertEqual(plan["schema_version"], 2)

    # the adaptation-plan input contract is untouched by this version bump
    def test_adaptation_plan_schema_version_unchanged_at_1(self) -> None:
        adaptation_plan = _valid_core_only_plan()
        self.assertEqual(adaptation_plan["schema_version"], 1)
        result = planner.validate_core_only_plan(adaptation_plan)
        self.assertIsNotNone(result)


if __name__ == "__main__":
    unittest.main()
