# Core-only Onboarding Reference Path

This is the completed **synthetic, dry-run** reference for `HARN-CORE-006`.
It connects existing Core-only contracts without installing into a user target project.

1. **Inspection evidence**: `target-project-inspection.example.json` records observed target facts.
2. **Adaptation planning**: `plan_core_only_adaptation.py` consumes the adaptation manifest and
   inspection evidence, producing `core-only-adaptation-plan.example.json`.
3. **Bootstrap planning**: `plan_target_project_bootstrap_adoption.py` combines that plan with
   `project-adoption-assurance.example.json` and produces the bootstrap/adoption plan.
4. **Pilot evidence and evaluation**: the pilot record is evaluated by
   `evaluate_target_project_pilot.py`; an accepted result is installer-eligible, not installation approval.
5. **Installer-ready dry run**: the focused synthetic test rebinds source/target provenance to
   temporary Git repositories and passes the four chained documents to the Core-only installer
   without `--apply`.

`tests/test_core_only_onboarding_reference.py` verifies the first four checked-in outputs are
deterministic and verifies the final synthetic dry run creates no target files. The test does not
independently observe pilot evidence, install a real target, execute an agent, deploy, or grant
human approval. A real target installation remains a separately approved operation under
[EMBEDDED_HARNESS_INSTALLER.md](EMBEDDED_HARNESS_INSTALLER.md).
