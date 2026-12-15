"""Regression coverage for the documented synthetic Core-only onboarding path."""

from __future__ import annotations

import pathlib
import sys
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

# Discovery may import this module before the evaluator's own focused test.
# Keep the repository-wide no-bytecode boundary intact in that ordering too.
sys.dont_write_bytecode = True
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import evaluate_target_project_pilot as pilot_evaluator  # noqa: E402
import plan_core_only_adaptation as core_planner  # noqa: E402
import plan_target_project_bootstrap_adoption as bootstrap_planner  # noqa: E402
from tests.test_install_embedded_harness import InstallerFixtureMixin  # noqa: E402


EXAMPLES = REPO_ROOT / "examples"


class CoreOnlyOnboardingReferenceTests(InstallerFixtureMixin, unittest.TestCase):
    def test_checked_in_reference_chain_is_deterministic_and_unblocked(self) -> None:
        """Inspection through pilot evaluation matches the committed reference outputs."""
        adaptation = core_planner.generate_plan(
            EXAMPLES / "target-project-core-only-adaptation.example.json",
            EXAMPLES / "target-project-inspection.example.json",
        )
        self.assertEqual(
            core_planner.render_plan(adaptation),
            (EXAMPLES / "core-only-adaptation-plan.example.json").read_text(encoding="utf-8"),
        )

        bootstrap = bootstrap_planner.generate_plan(
            EXAMPLES / "core-only-adaptation-plan.example.json",
            EXAMPLES / "project-adoption-assurance.example.json",
        )
        self.assertEqual(
            bootstrap_planner.render_plan(bootstrap),
            (EXAMPLES / "target-project-bootstrap-adoption-plan.example.json").read_text(encoding="utf-8"),
        )

        evaluation = pilot_evaluator.generate_evaluation(
            EXAMPLES / "target-project-bootstrap-adoption-plan.example.json",
            EXAMPLES / "target-project-pilot-record.example.json",
        )
        self.assertEqual(evaluation["decision"], "accepted")
        self.assertTrue(evaluation["installer_eligibility"] == "eligible-for-separate-installer-task")
        self.assertEqual(
            pilot_evaluator.render_evaluation(evaluation),
            (EXAMPLES / "target-project-pilot-evaluation.example.json").read_text(encoding="utf-8"),
        )

    def test_synthetic_rebound_chain_is_installer_dry_run_ready_without_writes(self) -> None:
        """The final installer boundary accepts a provenance-rebound synthetic chain only as a dry run."""
        documents = self.build_all()
        before = self.snapshot_target()
        report = self.run_installer(documents)
        self.assertEqual(report["result"], "planned")
        self.assertTrue(report["dry_run"])
        self.assertFalse(report["writes_attempted"])
        self.assertEqual(self.snapshot_target(), before)
