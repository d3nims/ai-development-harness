"""Focused synthetic tests for declared policy-binding drift checking."""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import check_policy_binding_drift as drift  # noqa: E402
import install_embedded_harness as installer  # noqa: E402


def git(root: pathlib.Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


class PolicyBindingDriftTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = pathlib.Path(self.tmp.name) / "target"
        (self.target / "docs").mkdir(parents=True)
        # A procedure document that genuinely references the installed
        # security-boundaries artifact.
        (self.target / "docs" / "procedure.md").write_text(
            "Before any change, read .ai-harness-SECURITY_BOUNDARIES.md.\n", encoding="utf-8"
        )

    def write_record(self, bindings: list) -> None:
        record = {
            "schema_version": 1,
            "record": "installation",
            "installation_scope": "core-only",
            "policy_bindings": {
                "schema_version": 1,
                "mode": "declared-policy-binding-set",
                "bindings": bindings,
            },
        }
        (self.target / ".ai-harness-installation.json").write_text(
            json.dumps(record), encoding="utf-8"
        )

    # -- input contract ---------------------------------------------------

    def test_missing_target_root_argument_is_invalid_input(self) -> None:
        self.assertEqual(drift.main([]), 1)

    def test_nonexistent_target_root_is_invalid_input(self) -> None:
        self.assertEqual(drift.main(["--target-root", str(self.target / "missing")]), 1)

    def test_absent_installation_record_is_invalid_input(self) -> None:
        self.assertEqual(drift.main(["--target-root", str(self.target)]), 1)

    def test_record_predating_this_contract_is_invalid_input(self) -> None:
        (self.target / ".ai-harness-installation.json").write_text(
            json.dumps({"record": "installation", "schema_version": 1}), encoding="utf-8"
        )
        self.assertEqual(drift.main(["--target-root", str(self.target)]), 1)

    # -- embedded-in-procedure -------------------------------------------

    def test_procedure_that_references_the_policy_is_honored(self) -> None:
        self.write_record([{
            "role": "security-boundaries", "binding": "embedded-in-procedure",
            "procedure_path": "docs/procedure.md",
        }])
        report = drift.check(self.target)
        self.assertEqual(report["result"], "honored")
        self.assertEqual(report["bindings"][0]["status"], "honored")

    def test_procedure_that_stopped_referencing_the_policy_is_drift(self) -> None:
        (self.target / "docs" / "procedure.md").write_text("unrelated prose\n", encoding="utf-8")
        self.write_record([{
            "role": "security-boundaries", "binding": "embedded-in-procedure",
            "procedure_path": "docs/procedure.md",
        }])
        report = drift.check(self.target)
        self.assertEqual(report["result"], "drifted")
        self.assertEqual(report["bindings"][0]["status"], "drifted")

    def test_deleted_procedure_document_is_drift(self) -> None:
        self.write_record([{
            "role": "security-boundaries", "binding": "embedded-in-procedure",
            "procedure_path": "docs/gone.md",
        }])
        self.assertEqual(drift.check(self.target)["bindings"][0]["status"], "drifted")

    def test_procedure_escaping_the_target_root_is_not_followed(self) -> None:
        outside = pathlib.Path(self.tmp.name) / "outside.md"
        outside.write_text(".ai-harness-SECURITY_BOUNDARIES.md\n", encoding="utf-8")
        (self.target / "docs" / "escape.md").symlink_to(outside)
        self.write_record([{
            "role": "security-boundaries", "binding": "embedded-in-procedure",
            "procedure_path": "docs/escape.md",
        }])
        # The escaping document does contain the reference, so a checker that
        # followed the symlink would wrongly report this binding as honored.
        self.assertEqual(drift.check(self.target)["bindings"][0]["status"], "drifted")

    # -- enforced-by-hook -------------------------------------------------

    def test_declared_hook_present_in_agent_config_is_honored(self) -> None:
        (self.target / ".claude").mkdir()
        (self.target / ".claude" / "settings.json").write_text(
            json.dumps({"hooks": {"SessionStart": [{"command": "echo hi"}]}}), encoding="utf-8"
        )
        self.write_record([{
            "role": "observability-policy", "binding": "enforced-by-hook",
            "hook_event": "SessionStart",
        }])
        self.assertEqual(drift.check(self.target)["bindings"][0]["status"], "honored")

    def test_declared_hook_with_no_configuration_at_all_is_drift(self) -> None:
        self.write_record([{
            "role": "observability-policy", "binding": "enforced-by-hook",
            "hook_event": "SessionStart",
        }])
        self.assertEqual(drift.check(self.target)["bindings"][0]["status"], "drifted")

    def test_declared_hook_absent_from_existing_configuration_is_drift(self) -> None:
        (self.target / ".claude").mkdir()
        (self.target / ".claude" / "settings.json").write_text(
            json.dumps({"hooks": {"Stop": []}}), encoding="utf-8"
        )
        self.write_record([{
            "role": "observability-policy", "binding": "enforced-by-hook",
            "hook_event": "SessionStart",
        }])
        self.assertEqual(drift.check(self.target)["bindings"][0]["status"], "drifted")

    # -- not-applicable exemptions ---------------------------------------

    def test_no_git_repository_exemption_holds_for_a_plain_directory(self) -> None:
        self.write_record([{
            "role": "delivery-policy", "binding": "not-applicable",
            "reason_code": "no-git-repository",
        }])
        self.assertEqual(drift.check(self.target)["bindings"][0]["status"], "honored")

    def test_no_git_repository_exemption_goes_stale_once_git_appears(self) -> None:
        git(self.target, "init", "-q")
        self.write_record([{
            "role": "delivery-policy", "binding": "not-applicable",
            "reason_code": "no-git-repository",
        }])
        report = drift.check(self.target)
        self.assertEqual(report["bindings"][0]["status"], "stale-exemption")
        self.assertEqual(report["result"], "drifted")

    def test_no_git_remote_exemption_goes_stale_once_a_remote_appears(self) -> None:
        git(self.target, "init", "-q")
        self.write_record([{
            "role": "delivery-policy", "binding": "not-applicable",
            "reason_code": "no-git-remote",
        }])
        self.assertEqual(drift.check(self.target)["bindings"][0]["status"], "honored")
        git(self.target, "remote", "add", "origin", "https://example.invalid/example/target.git")
        self.assertEqual(drift.check(self.target)["bindings"][0]["status"], "stale-exemption")

    def test_no_automated_validation_exemption_goes_stale_once_ci_appears(self) -> None:
        self.write_record([{
            "role": "validation-policy", "binding": "not-applicable",
            "reason_code": "no-automated-validation",
        }])
        self.assertEqual(drift.check(self.target)["bindings"][0]["status"], "honored")
        workflows = self.target / ".github" / "workflows"
        workflows.mkdir(parents=True)
        (workflows / "ci.yml").write_text("on: push\n", encoding="utf-8")
        self.assertEqual(drift.check(self.target)["bindings"][0]["status"], "stale-exemption")

    # -- reviewer-asserted ------------------------------------------------

    def test_reviewer_assertion_is_never_reported_as_honored(self) -> None:
        self.write_record([{
            "role": "failure-policy", "binding": "reviewer-asserted",
            "note": "handled by an external runbook",
        }])
        report = drift.check(self.target)
        self.assertEqual(report["bindings"][0]["status"], "unverifiable")
        # Unverifiable is not drift: it does not fail the run, but it is
        # never counted as a satisfied binding either.
        self.assertEqual(report["result"], "honored")

    # -- reporting --------------------------------------------------------

    def test_role_to_installed_artifact_mapping_comes_from_the_installer(self) -> None:
        mapping = drift._installed_leaf_by_role()
        self.assertEqual(mapping["security-boundaries"], ".ai-harness-SECURITY_BOUNDARIES.md")
        self.assertEqual(len(mapping), len(installer.ARTIFACT_SPECS))

    def test_report_is_deterministic_and_valid_utf8_json(self) -> None:
        self.write_record([
            {"role": "validation-policy", "binding": "not-applicable",
             "reason_code": "no-automated-validation"},
            {"role": "security-boundaries", "binding": "embedded-in-procedure",
             "procedure_path": "docs/procedure.md"},
        ])
        first = drift.render_report(drift.check(self.target))
        second = drift.render_report(drift.check(self.target))
        self.assertEqual(first, second)
        json.loads(first)
        first.encode("utf-8")
        self.assertEqual(
            [item["role"] for item in json.loads(first)["bindings"]],
            ["security-boundaries", "validation-policy"],
        )

    def test_exit_status_two_signals_drift_without_writing_anything(self) -> None:
        before = sorted(p.name for p in self.target.rglob("*"))
        self.write_record([{
            "role": "security-boundaries", "binding": "embedded-in-procedure",
            "procedure_path": "docs/gone.md",
        }])
        self.assertEqual(drift.main(["--target-root", str(self.target)]), 2)
        after = sorted(p.name for p in self.target.rglob("*"))
        self.assertEqual(after, sorted(before + [".ai-harness-installation.json"]))


if __name__ == "__main__":
    unittest.main()
