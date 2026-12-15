"""Focused tests for scripts/attest_target_project_pilot_refresh.py.

Pure-function tests call the module's functions directly. CLI-level tests
invoke the script through a local Python subprocess to observe exit status,
stdout, and stderr. An integration test feeds the tool's own output into
the real, unmodified `install_embedded_harness.validate_pilot_evaluation`
to prove installer compatibility actually holds, not just that this
module's own checks pass. All tests operate on isolated temporary fixtures
and the real checked-in example files, and never access a real target
repository, a network service, an external operational runtime, or
`--target-root`/`--harness-root` (this tool takes neither).
"""

from __future__ import annotations

import copy
import hashlib
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

# Set before sys.path.insert/import so the import itself cannot create
# scripts/__pycache__/*.pyc under any discovery ordering.
sys.dont_write_bytecode = True

sys.path.insert(0, str(REPO_ROOT / "scripts"))

import attest_target_project_pilot_refresh as attest_mod  # noqa: E402
import evaluate_target_project_pilot as evaluator  # noqa: E402
import install_embedded_harness as installer  # noqa: E402

BOOTSTRAP_PLAN_EXAMPLE = REPO_ROOT / "examples" / "target-project-bootstrap-adoption-plan.example.json"
PILOT_RECORD_EXAMPLE = REPO_ROOT / "examples" / "target-project-pilot-record.example.json"
PILOT_EVALUATION_EXAMPLE = REPO_ROOT / "examples" / "target-project-pilot-evaluation.example.json"
REFRESH_EVALUATION_EXAMPLE = REPO_ROOT / "examples" / "target-project-pilot-evaluation-refresh.example.json"
ATTEST_SCRIPT = REPO_ROOT / "scripts" / "attest_target_project_pilot_refresh.py"
PILOT_EVALUATION_SCHEMA_PATH = REPO_ROOT / "schemas" / "target-project-pilot-evaluation.schema.json"


def _load(path: pathlib.Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _canonical_sha256(doc: dict) -> str:
    canonical = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _valid_old_bootstrap_plan() -> dict:
    return copy.deepcopy(_load(BOOTSTRAP_PLAN_EXAMPLE))


def _valid_old_pilot_record() -> dict:
    return copy.deepcopy(_load(PILOT_RECORD_EXAMPLE))


def _valid_old_pilot_evaluation() -> dict:
    return copy.deepcopy(_load(PILOT_EVALUATION_EXAMPLE))


def _valid_new_bootstrap_plan(old_bootstrap: dict) -> dict:
    """A bootstrap plan differing from `old_bootstrap` in exactly
    `harness_source`/`source` -- the one shape this tool is meant to
    attest."""
    new_bootstrap = copy.deepcopy(old_bootstrap)
    new_bootstrap["harness_source"] = {
        "repository": old_bootstrap["harness_source"]["repository"],
        "version": "0.1.0-dev.99",
        "commit": "f" * 40,
    }
    new_bootstrap["source"] = {
        "adaptation_plan_sha256": "a" * 64,
        "assurance_contract_sha256": "b" * 64,
    }
    return new_bootstrap


class RefreshFixtureMixin:
    def setUp(self) -> None:  # noqa: D401
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = pathlib.Path(self._tmp.name)

    def _write(self, name: str, data: dict) -> pathlib.Path:
        path = self.tmp_path / name
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path

    def _write_all(self, *, old_bootstrap=None, old_evaluation=None, old_record=None, new_bootstrap=None):
        old_bootstrap = old_bootstrap if old_bootstrap is not None else _valid_old_bootstrap_plan()
        old_record = old_record if old_record is not None else _valid_old_pilot_record()
        old_evaluation = old_evaluation if old_evaluation is not None else _valid_old_pilot_evaluation()
        new_bootstrap = new_bootstrap if new_bootstrap is not None else _valid_new_bootstrap_plan(old_bootstrap)
        return (
            self._write("old_bootstrap.json", old_bootstrap),
            self._write("old_evaluation.json", old_evaluation),
            self._write("old_record.json", old_record),
            self._write("new_bootstrap.json", new_bootstrap),
        )

    def _run_cli(self, old_bootstrap_path, old_evaluation_path, old_record_path, new_bootstrap_path):
        return subprocess.run(
            [
                sys.executable, str(ATTEST_SCRIPT),
                "--old-bootstrap-plan", str(old_bootstrap_path),
                "--old-pilot-evaluation", str(old_evaluation_path),
                "--old-pilot-record", str(old_record_path),
                "--new-bootstrap-plan", str(new_bootstrap_path),
            ],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"},
        )


class HappyPathTests(RefreshFixtureMixin, unittest.TestCase):
    def test_valid_refresh_accepted(self) -> None:
        paths = self._write_all()
        document = attest_mod.generate_attestation(*paths)
        self.assertEqual(document["decision"], "accepted")
        self.assertFalse(document["blocked"])
        self.assertEqual(document["installer_eligibility"], "eligible-for-separate-installer-task")
        self.assertEqual(document["evidence_scope"]["source"], "carried-forward-bootstrap-equivalence")
        for key in (
            "independently_observed", "target_state_verified", "git_state_verified", "production_runtime_verified",
        ):
            self.assertFalse(document["evidence_scope"][key])

    def test_output_pilot_record_sha256_matches_retained_record_unchanged(self) -> None:
        old_evaluation = _valid_old_pilot_evaluation()
        paths = self._write_all(old_evaluation=old_evaluation)
        document = attest_mod.generate_attestation(*paths)
        self.assertEqual(
            document["source"]["pilot_record_sha256"], old_evaluation["source"]["pilot_record_sha256"]
        )

    def test_source_bootstrap_digest_points_at_new_bootstrap_plan(self) -> None:
        old_bootstrap = _valid_old_bootstrap_plan()
        new_bootstrap = _valid_new_bootstrap_plan(old_bootstrap)
        paths = self._write_all(old_bootstrap=old_bootstrap, new_bootstrap=new_bootstrap)
        document = attest_mod.generate_attestation(*paths)
        self.assertEqual(document["source"]["bootstrap_adoption_plan_sha256"], _canonical_sha256(new_bootstrap))

    def test_carried_forward_from_references_old_documents(self) -> None:
        old_bootstrap = _valid_old_bootstrap_plan()
        old_evaluation = _valid_old_pilot_evaluation()
        paths = self._write_all(old_bootstrap=old_bootstrap, old_evaluation=old_evaluation)
        document = attest_mod.generate_attestation(*paths)
        carried = document["evidence_scope"]["carried_forward_from"]
        self.assertEqual(carried["previous_bootstrap_adoption_plan_sha256"], _canonical_sha256(old_bootstrap))
        self.assertEqual(carried["previous_pilot_evaluation_sha256"], _canonical_sha256(old_evaluation))
        self.assertEqual(carried["previous_harness_source"], old_bootstrap["harness_source"])

    def test_emitted_document_passes_schema_validation(self) -> None:
        paths = self._write_all()
        document = attest_mod.generate_attestation(*paths)
        schema = _load(PILOT_EVALUATION_SCHEMA_PATH)
        errors = installer._schema_errors(document, schema, schema)
        self.assertEqual(errors, [], f"emitted document violates its own schema: {errors}")

    def test_emitted_document_passes_install_embedded_harness_validate_pilot_evaluation(self) -> None:
        """The integration proof: feed this tool's output into the real,
        unmodified installer entry point with the new bootstrap plan's
        digest, exactly as `install_embedded_harness.py` would during an
        actual refresh."""
        old_bootstrap = _valid_old_bootstrap_plan()
        new_bootstrap = _valid_new_bootstrap_plan(old_bootstrap)
        paths = self._write_all(old_bootstrap=old_bootstrap, new_bootstrap=new_bootstrap)
        document = attest_mod.generate_attestation(*paths)
        new_bootstrap_digest = _canonical_sha256(new_bootstrap)
        result = installer.validate_pilot_evaluation("pilot-evaluation", document, new_bootstrap_digest)
        self.assertEqual(result["decision"], "accepted")
        self.assertFalse(result["blocked"])

    def test_cli_exit_zero_and_emits_document(self) -> None:
        result = self._run_cli(*self._write_all())
        self.assertEqual(result.returncode, 0, result.stderr)
        document = json.loads(result.stdout)
        self.assertEqual(document["decision"], "accepted")


class NoOpAndFieldDriftTests(RefreshFixtureMixin, unittest.TestCase):
    def test_harness_source_unchanged_rejected(self) -> None:
        old_bootstrap = _valid_old_bootstrap_plan()
        # new == old, including harness_source: not a refresh.
        paths = self._write_all(old_bootstrap=old_bootstrap, new_bootstrap=copy.deepcopy(old_bootstrap))
        with self.assertRaises(attest_mod.PilotRefreshAttestationError) as ctx:
            attest_mod.generate_attestation(*paths)
        self.assertIn("harness_source", str(ctx.exception))

    def _assert_drift_rejected(self, mutator, field_hint: str) -> None:
        old_bootstrap = _valid_old_bootstrap_plan()
        new_bootstrap = _valid_new_bootstrap_plan(old_bootstrap)
        mutator(new_bootstrap)
        paths = self._write_all(old_bootstrap=old_bootstrap, new_bootstrap=new_bootstrap)
        # Some mutations are caught by the reused bootstrap-plan structural
        # validator itself (e.g. an internal invariant like blocked<->
        # conflicts) before this tool's own equivalence check ever runs.
        # Either layer refusing to attest is a correct fail-closed outcome.
        with self.assertRaises((attest_mod.PilotRefreshAttestationError, evaluator.EvaluatorInputError)) as ctx:
            attest_mod.generate_attestation(*paths)
        if isinstance(ctx.exception, attest_mod.PilotRefreshAttestationError):
            self.assertIn(field_hint, str(ctx.exception))

    def test_target_project_drift_rejected(self) -> None:
        self._assert_drift_rejected(lambda b: b["target_project"].__setitem__("project_kind", "library"), "target_project")

    def test_assurance_drift_rejected(self) -> None:
        def mutate(b: dict) -> None:
            b["assurance"] = copy.deepcopy(b["assurance"])
            b["assurance"]["classification_evidence"] = b["assurance"]["classification_evidence"] + ["extra evidence"]

        self._assert_drift_rejected(mutate, "assurance")

    def test_protected_resources_drift_rejected(self) -> None:
        def mutate(b: dict) -> None:
            b["protected_resources"] = b["protected_resources"] + ["some/newly/protected/path"]

        self._assert_drift_rejected(mutate, "protected_resources")

    def test_managed_paths_drift_rejected(self) -> None:
        def mutate(b: dict) -> None:
            b["managed_paths"] = b["managed_paths"] + ["some/new/managed/path.md"]

        self._assert_drift_rejected(mutate, "managed_paths")

    def test_pilot_write_paths_drift_rejected(self) -> None:
        def mutate(b: dict) -> None:
            b["pilot_write_paths"] = b["pilot_write_paths"] + ["docs/adopted-governance/pilot/NEW.md"]

        self._assert_drift_rejected(mutate, "pilot_write_paths")

    def test_blocked_drift_rejected(self) -> None:
        def mutate(b: dict) -> None:
            b["blocked"] = not b["blocked"]

        self._assert_drift_rejected(mutate, "blocked")

    def test_read_only_drift_rejected(self) -> None:
        def mutate(b: dict) -> None:
            b["read_only"] = not b["read_only"]

        self._assert_drift_rejected(mutate, "read_only")


class PreviousEvaluationTrustTests(RefreshFixtureMixin, unittest.TestCase):
    def test_previous_evaluation_not_accepted_rejected(self) -> None:
        old_evaluation = _valid_old_pilot_evaluation()
        old_evaluation["decision"] = "blocked"
        paths = self._write_all(old_evaluation=old_evaluation)
        with self.assertRaises(attest_mod.PilotRefreshAttestationError) as ctx:
            attest_mod.generate_attestation(*paths)
        self.assertIn("accepted", str(ctx.exception))

    def test_previous_evaluation_blocked_true_rejected(self) -> None:
        old_evaluation = _valid_old_pilot_evaluation()
        old_evaluation["blocked"] = True
        paths = self._write_all(old_evaluation=old_evaluation)
        with self.assertRaises(attest_mod.PilotRefreshAttestationError):
            attest_mod.generate_attestation(*paths)

    def test_previous_evaluation_not_eligible_rejected(self) -> None:
        old_evaluation = _valid_old_pilot_evaluation()
        old_evaluation["installer_eligibility"] = "not-eligible"
        paths = self._write_all(old_evaluation=old_evaluation)
        with self.assertRaises(attest_mod.PilotRefreshAttestationError):
            attest_mod.generate_attestation(*paths)

    def test_previous_evaluation_declared_bootstrap_digest_mismatch_rejected(self) -> None:
        old_evaluation = _valid_old_pilot_evaluation()
        old_evaluation["source"] = dict(old_evaluation["source"])
        old_evaluation["source"]["bootstrap_adoption_plan_sha256"] = "0" * 64
        paths = self._write_all(old_evaluation=old_evaluation)
        with self.assertRaises((attest_mod.PilotRefreshAttestationError, installer.InstallerInputError)):
            attest_mod.generate_attestation(*paths)

    def test_old_pilot_record_does_not_match_evaluation_declared_digest_rejected(self) -> None:
        old_record = _valid_old_pilot_record()
        old_record["pilot_id"] = "a-different-pilot-id"
        paths = self._write_all(old_record=old_record)
        with self.assertRaises(attest_mod.PilotRefreshAttestationError) as ctx:
            attest_mod.generate_attestation(*paths)
        self.assertIn("pilot_record", str(ctx.exception))


class MalformedInputTests(RefreshFixtureMixin, unittest.TestCase):
    def _corrupt_and_expect_rejection(self, which: str, raw: bytes) -> None:
        paths = list(self._write_all())
        index = {"old_bootstrap": 0, "old_evaluation": 1, "old_record": 2, "new_bootstrap": 3}[which]
        corrupted = self.tmp_path / f"corrupt_{which}.json"
        corrupted.write_bytes(raw)
        paths[index] = corrupted
        with self.assertRaises((attest_mod.PilotRefreshAttestationError, evaluator.EvaluatorInputError)):
            attest_mod.generate_attestation(*paths)

    def test_malformed_json_rejected(self) -> None:
        self._corrupt_and_expect_rejection("new_bootstrap", b"{not json")

    def test_duplicate_object_key_rejected(self) -> None:
        self._corrupt_and_expect_rejection("old_bootstrap", b'{"a": 1, "a": 2}')

    def test_bom_rejected(self) -> None:
        self._corrupt_and_expect_rejection("old_evaluation", b"\xef\xbb\xbf" + json.dumps(_valid_old_pilot_evaluation()).encode("utf-8"))

    def test_invalid_utf8_rejected(self) -> None:
        self._corrupt_and_expect_rejection("old_record", b"\xff\xfe\x00\x01")

    def test_trailing_content_rejected(self) -> None:
        raw = json.dumps(_valid_old_bootstrap_plan()).encode("utf-8") + b"\ntrailing"
        self._corrupt_and_expect_rejection("new_bootstrap", raw)

    def test_missing_required_cli_argument_rejected(self) -> None:
        result = subprocess.run(
            [sys.executable, str(ATTEST_SCRIPT), "--old-bootstrap-plan", str(BOOTSTRAP_PLAN_EXAMPLE)],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")

    def test_unknown_cli_argument_rejected(self) -> None:
        result = self._run_cli(*self._write_all())
        result = subprocess.run(
            [sys.executable, str(ATTEST_SCRIPT), "--bogus-flag", "x"] + result.args[2:],
            capture_output=True, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")


class RefreshExampleTests(RefreshFixtureMixin, unittest.TestCase):
    """The checked-in refresh-shape example must itself be a real,
    reproducible attestation output, not a hand-typed approximation."""

    def test_refresh_example_matches_real_regeneration(self) -> None:
        checked_in = _load(REFRESH_EVALUATION_EXAMPLE)
        old_bootstrap = _valid_old_bootstrap_plan()
        new_bootstrap = copy.deepcopy(old_bootstrap)
        new_bootstrap["harness_source"] = {
            "repository": old_bootstrap["harness_source"]["repository"],
            "version": "0.1.0-dev.5",
            "commit": "f" * 40,
        }
        new_bootstrap["source"] = {
            "adaptation_plan_sha256": "a" * 64,
            "assurance_contract_sha256": "b" * 64,
        }
        paths = self._write_all(old_bootstrap=old_bootstrap, new_bootstrap=new_bootstrap)
        regenerated = attest_mod.generate_attestation(*paths)
        self.assertEqual(regenerated, checked_in)


if __name__ == "__main__":
    unittest.main()
