#!/usr/bin/env python3
"""Attest a provenance-only Pilot refresh from retained, accepted evidence.

This is deliberately an attestation, not a re-executed Pilot. It is used
only when an already-installed target project needs to move its Harness
provenance to a new pinned commit and nothing else about its adoption
decision surface (assurance classification, mutation scope, managed/
protected/pilot-write paths, required controls, required artifact roles,
required adoption stages, pilot requirements, or target identity) has
changed.

Safety argument (verified, not assumed): `evaluate_target_project_pilot.py`'s
accept/blocked decision logic (`_evaluate_artifacts`, `_evaluate_stages`,
`_evaluate_reviews`, and the `conflicts` carried over from the bootstrap
plan) is a pure function of the bootstrap plan's `target_project`,
`assurance`, `required_roles`, `protected_resources`, `pilot_write_paths`,
`required_stages`, `pilot_requirements`, and `conflicts`, plus the supplied
pilot record. It never reads `harness_source`. Therefore, if a new
bootstrap plan is proven byte-identical to a prior *accepted* bootstrap
plan in every field except `harness_source` and the `source` digest object
that merely references it, re-running that same unmodified decision logic
against the new bootstrap plan and the *same, unmodified* retained pilot
record is guaranteed -- by construction, not by assumption -- to reproduce
the same accepted result. This program performs that proof and that
re-derivation; it does not trust either claim.

This program does not perform, simulate, or independently observe a
target-project Pilot -- exactly like `evaluate_target_project_pilot.py`,
which it imports and reuses rather than reimplements. It never reads
`--target-root` or `--harness-root`: it operates entirely over four
already-produced JSON documents.

What this attestation proves and does not prove: it proves that the
target's adoption decision surface visible in the bootstrap plan (risk
classification, mutation scope, managed/protected/pilot-write paths,
required controls/artifacts/stages/pilot-requirements, target identity)
is unchanged, and that the same previously human-approved pilot record
still satisfies that unchanged surface. It does not prove that every byte
the installer will actually render under the new Harness commit is
unchanged -- Pilot artifacts live under `pilot_write_paths` (target-owned
governance records), which are structurally unrelated to the artifacts
`install_embedded_harness.py` renders under `managed_paths`, so no
rendered-template byte comparison is meaningful here or was ever meaningful
for a fresh Pilot either. See `docs/HARNESS_LIFECYCLE_UPDATE.md`, section
"Refresh-aware pilot evidence".

This program only applies to refreshes of an already-installed target. It
takes no first-install path: it structurally requires a prior *accepted*
pilot evaluation as input, which cannot exist before a first install.

Usage:

    python3 scripts/attest_target_project_pilot_refresh.py \\
      --old-bootstrap-plan PATH \\
      --old-pilot-evaluation PATH \\
      --old-pilot-record PATH \\
      --new-bootstrap-plan PATH

Exit status:

    0  valid carried-forward pilot evaluation emitted to stdout
    1  invalid arguments, malformed input, bootstrap-plan field drift
       beyond harness_source/source, no-op input (harness_source
       unchanged), a previous evaluation that was not genuinely accepted,
       or any other contract violation; no document emitted
"""

from __future__ import annotations

import argparse
import pathlib
import sys
from typing import List

import evaluate_target_project_pilot as evaluator
import install_embedded_harness as installer

MODE = "target-project-pilot-evaluation"

# Exactly the two top-level bootstrap-plan fields whose change this tool
# exists to certify as safe. Every other top-level field must be
# byte-identical between the old (previously accepted) and new bootstrap
# plan, or this is not a provenance-only refresh.
BOOTSTRAP_FIELDS_ALLOWED_TO_DIFFER = frozenset({"harness_source", "source"})


class PilotRefreshAttestationError(ValueError):
    pass


def _require_bootstrap_field_equivalence(old_data: dict, new_data: dict) -> None:
    """Prove the new bootstrap plan differs from the old one in no field
    except `harness_source`/`source`, and that it actually differs there.

    Both documents have already passed `evaluator.validate_bootstrap_plan`,
    so both are guaranteed to share exactly `BOOTSTRAP_TOP_LEVEL_KEYS` as
    their key set; only value equality needs checking here.
    """
    for key in sorted(evaluator.BOOTSTRAP_TOP_LEVEL_KEYS - BOOTSTRAP_FIELDS_ALLOWED_TO_DIFFER):
        if old_data.get(key) != new_data.get(key):
            raise PilotRefreshAttestationError(
                f"new-bootstrap-plan.{key} differs from old-bootstrap-plan.{key}; this tool only attests "
                f"refreshes where every field except harness_source/source is unchanged -- a real Pilot "
                f"re-execution is required for this change"
            )
    if old_data.get("harness_source") == new_data.get("harness_source"):
        raise PilotRefreshAttestationError(
            "new-bootstrap-plan.harness_source is identical to old-bootstrap-plan.harness_source; this tool "
            "attests provenance-only refreshes and refuses a no-op input"
        )


def _require_previous_evaluation_accepted(old_bootstrap_data: dict, old_evaluation_data: dict) -> None:
    old_bootstrap_digest = evaluator.sha256_hex(evaluator.canonical_json_bytes(old_bootstrap_data))
    try:
        validated = installer.validate_pilot_evaluation(
            "old-pilot-evaluation", old_evaluation_data, old_bootstrap_digest
        )
    except installer.InstallerInputError as exc:
        raise PilotRefreshAttestationError(f"old-pilot-evaluation is invalid: {exc}") from exc
    if validated["decision"] != "accepted":
        raise PilotRefreshAttestationError(
            f"old-pilot-evaluation.decision must be exactly 'accepted', found {validated['decision']!r}"
        )
    if validated["blocked"] is not False:
        raise PilotRefreshAttestationError("old-pilot-evaluation.blocked must be exactly false")
    if validated["installer_eligibility"] != "eligible-for-separate-installer-task":
        raise PilotRefreshAttestationError(
            "old-pilot-evaluation.installer_eligibility must be exactly 'eligible-for-separate-installer-task', "
            f"found {validated['installer_eligibility']!r}"
        )


def _require_pilot_record_matches_evaluation(old_evaluation_data: dict, old_pilot_record_data: dict) -> str:
    """Return the retained pilot record's digest after proving it is the
    exact record the old evaluation actually referenced -- never trust a
    caller-supplied pairing."""
    declared = old_evaluation_data["source"]["pilot_record_sha256"]
    actual = evaluator.sha256_hex(evaluator.canonical_json_bytes(old_pilot_record_data))
    if declared != actual:
        raise PilotRefreshAttestationError(
            "old-pilot-record does not match old-pilot-evaluation.source.pilot_record_sha256; supply the exact "
            "retained pilot record the old evaluation was generated from"
        )
    return actual


def attest(old_bootstrap_data: dict, old_evaluation_data: dict, old_pilot_record_data: dict, new_bootstrap_data: dict) -> dict:
    old_bootstrap = evaluator.validate_bootstrap_plan(old_bootstrap_data)
    new_bootstrap = evaluator.validate_bootstrap_plan(new_bootstrap_data)
    old_pilot = evaluator.validate_pilot_record(old_pilot_record_data)

    _require_bootstrap_field_equivalence(old_bootstrap_data, new_bootstrap_data)
    _require_previous_evaluation_accepted(old_bootstrap_data, old_evaluation_data)
    pilot_record_digest = _require_pilot_record_matches_evaluation(old_evaluation_data, old_pilot_record_data)

    conflicts: List[dict] = []
    for source_conflict in new_bootstrap["conflicts"]:
        conflicts.append(
            {
                "code": "source-bootstrap-plan-blocked",
                "source": "bootstrap-plan",
                "subject": source_conflict["subject"],
                "reason": source_conflict["reason"],
            }
        )

    artifact_evaluation, artifact_conflicts = evaluator._evaluate_artifacts(
        new_bootstrap["required_roles"], new_bootstrap["protected_resources"], new_bootstrap["pilot_write_paths"],
        old_pilot["artifact_observations"],
    )
    conflicts.extend(artifact_conflicts)

    stage_evaluation, stage_conflicts = evaluator._evaluate_stages(
        new_bootstrap["required_stages"], old_pilot["stage_evidence"]
    )
    conflicts.extend(stage_conflicts)

    review_evaluation, review_conflicts = evaluator._evaluate_reviews(new_bootstrap["pilot_requirements"], old_pilot)
    conflicts.extend(review_conflicts)

    conflicts.sort(key=evaluator._conflict_sort_key)

    if conflicts:
        # Unreachable if `_require_bootstrap_field_equivalence` is complete:
        # every input to the four evaluation calls above came either from
        # `new_bootstrap` fields already proven equal to `old_bootstrap`, or
        # from the unchanged `old_pilot`. Kept as defense-in-depth, mirroring
        # `attest_embedded_harness_baseline.py`'s "recompute, do not trust"
        # idiom: if this ever triggers, the field-equivalence list above is
        # missing a decision-relevant field, which is a real bug this catches
        # rather than silently emitting an incorrect 'accepted' document.
        raise PilotRefreshAttestationError(
            "recomputed evaluation is blocked despite proven bootstrap-plan field equivalence; refusing to "
            "attest -- this indicates a defect in this tool's field-equivalence check, not in the target's "
            "adoption evidence"
        )

    new_bootstrap_digest = evaluator.sha256_hex(evaluator.canonical_json_bytes(new_bootstrap_data))
    old_bootstrap_digest = evaluator.sha256_hex(evaluator.canonical_json_bytes(old_bootstrap_data))
    old_evaluation_digest = evaluator.sha256_hex(evaluator.canonical_json_bytes(old_evaluation_data))

    return {
        "$schema": evaluator.EVALUATION_SCHEMA_REF,
        "schema_version": evaluator.PILOT_EVALUATION_SCHEMA_VERSION,
        "mode": evaluator.EVALUATION_MODE,
        "operation": evaluator.EVALUATION_OPERATION,
        "source": {
            "bootstrap_adoption_plan_sha256": new_bootstrap_digest,
            "pilot_record_sha256": pilot_record_digest,
        },
        "target_project": new_bootstrap["target_project"],
        "pilot_id": old_pilot["pilot_id"],
        "assurance": {
            "selected_level": new_bootstrap["assurance"]["selected_level"],
            "minimum_required_level": new_bootstrap["assurance"]["minimum_required_level"],
            "classification_sufficient": new_bootstrap["assurance"]["classification_sufficient"],
        },
        "pilot_claims": {
            "task_branch": old_pilot["task_branch"],
            "base_commit": old_pilot["base_commit"],
            "result_commit": old_pilot["result_commit"],
            "pilot_writes_performed": True,
            "installation_performed": False,
            "deployment_performed": False,
            "production_access_performed": False,
        },
        "artifact_evaluation": artifact_evaluation,
        "stage_evaluation": stage_evaluation,
        "review_evaluation": review_evaluation,
        "conflicts": conflicts,
        "blocked": False,
        "decision": "accepted",
        "installer_eligibility": "eligible-for-separate-installer-task",
        "evidence_scope": {
            "source": "carried-forward-bootstrap-equivalence",
            "independently_observed": False,
            "target_state_verified": False,
            "git_state_verified": False,
            "production_runtime_verified": False,
            "carried_forward_from": {
                "previous_pilot_evaluation_sha256": old_evaluation_digest,
                "previous_bootstrap_adoption_plan_sha256": old_bootstrap_digest,
                "previous_harness_source": old_bootstrap_data["harness_source"],
            },
        },
        "target_access_performed": False,
        "writes_performed": False,
        "commands_executed": False,
        "installation_performed": False,
        "owner": "target-project",
    }


def generate_attestation(
    old_bootstrap_plan_path: pathlib.Path,
    old_pilot_evaluation_path: pathlib.Path,
    old_pilot_record_path: pathlib.Path,
    new_bootstrap_plan_path: pathlib.Path,
) -> dict:
    old_bootstrap_data = evaluator.load_strict_json(old_bootstrap_plan_path)
    old_evaluation_data = evaluator.load_strict_json(old_pilot_evaluation_path)
    old_pilot_record_data = evaluator.load_strict_json(old_pilot_record_path)
    new_bootstrap_data = evaluator.load_strict_json(new_bootstrap_plan_path)
    return attest(old_bootstrap_data, old_evaluation_data, old_pilot_record_data, new_bootstrap_data)


def render_evaluation(evaluation: dict) -> str:
    return evaluator.render_evaluation(evaluation)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class _ArgumentParser(argparse.ArgumentParser):
    """Route argument-parsing errors through the expected-error boundary
    instead of argparse's own `SystemExit(2)`, which would collide with a
    meaningful exit status in this repository's other CLI tools."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise PilotRefreshAttestationError(f"argument error: {message}")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(description="Attest a provenance-only Pilot refresh from retained, accepted evidence.")
    parser.add_argument("--old-bootstrap-plan", required=True, type=pathlib.Path)
    parser.add_argument("--old-pilot-evaluation", required=True, type=pathlib.Path)
    parser.add_argument("--old-pilot-record", required=True, type=pathlib.Path)
    parser.add_argument("--new-bootstrap-plan", required=True, type=pathlib.Path)
    return parser


def main(argv: List[str] | None = None) -> int:
    if sys.platform == "win32":
        # Only the installer's apply is supported on Windows; this script runs
        # Git by name without the installer's executable-lookup hardening.
        print("attest_target_project_pilot_refresh.py is not supported on Windows", file=sys.stderr)
        return 1
    try:
        args = _build_arg_parser().parse_args(argv)
        evaluation = generate_attestation(
            args.old_bootstrap_plan, args.old_pilot_evaluation, args.old_pilot_record, args.new_bootstrap_plan
        )
    except (PilotRefreshAttestationError, evaluator.EvaluatorInputError, installer.InstallerInputError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    sys.stdout.buffer.write(render_evaluation(evaluation).encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
