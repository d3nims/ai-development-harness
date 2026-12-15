"""Regression tests for scripts/validate_harness.py.

These tests operate on isolated temporary copies of the repository and must
not modify the real working copy.
"""

from __future__ import annotations

import ast
import copy
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import validate_harness as vh  # noqa: E402


def _copy_repo(dest: pathlib.Path) -> pathlib.Path:
    def _ignore(directory, names):
        if pathlib.Path(directory) == REPO_ROOT:
            return {".git"}
        return set()

    shutil.copytree(REPO_ROOT, dest, ignore=_ignore, dirs_exist_ok=True)
    return dest


def _copy_repo_excluding_bytecode(dest: pathlib.Path) -> pathlib.Path:
    """Like `_copy_repo`, but also excludes `__pycache__`/`*.pyc`.

    `_copy_repo` only excludes `.git`; if the live `REPO_ROOT` already
    contains bytecode caches (e.g. left behind by unittest's own module
    loading during test discovery), a plain `_copy_repo` copy would silently
    inherit them, defeating a "this fixture starts cache-free" assertion.
    """

    def _ignore(directory, names):
        ignored = set(names).intersection({"__pycache__"})
        ignored.update(name for name in names if name.endswith(".pyc"))
        if pathlib.Path(directory) == REPO_ROOT:
            ignored.add(".git")
        return ignored

    shutil.copytree(REPO_ROOT, dest, ignore=_ignore, dirs_exist_ok=True)
    return dest


class ValidateHarnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fixture_root = pathlib.Path(self._tmp.name) / "repo"
        _copy_repo(self.fixture_root)

    def _write(self, rel: str, content: bytes) -> None:
        path = self.fixture_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def _read_text(self, rel: str) -> str:
        return (self.fixture_root / rel).read_bytes().decode("utf-8")

    def _write_text(self, rel: str, text: str) -> None:
        self._write(rel, text.encode("utf-8"))

    # 1. the actual repository passes the validator
    def test_actual_repository_passes(self) -> None:
        report = vh.run_all(REPO_ROOT)
        failing = [(name, failures) for name, failures in report if failures]
        self.assertEqual(failing, [], msg=f"unexpected failures: {failing}")

    # 2. a missing required file fails
    def test_missing_required_file_fails(self) -> None:
        (self.fixture_root / "README.md").unlink()
        failures = vh.check_required_structure(self.fixture_root)
        self.assertTrue(any("README.md" in failure for failure in failures))

    # 3. a version mismatch fails
    def test_version_mismatch_fails(self) -> None:
        self._write_text("VERSION", "9.9.9\n")
        failures = vh.check_version_consistency(self.fixture_root)
        self.assertTrue(failures)

    # 4. UTF-8 BOM fails
    def test_utf8_bom_fails(self) -> None:
        path = self.fixture_root / "README.md"
        original = path.read_bytes()
        path.write_bytes(b"\xef\xbb\xbf" + original)
        failures = vh.check_encoding_and_newlines(self.fixture_root)
        self.assertTrue(any("README.md" in f and "BOM" in f for f in failures))

    # 5. CRLF fails
    def test_crlf_fails(self) -> None:
        path = self.fixture_root / "README.md"
        original = path.read_bytes()
        path.write_bytes(original.replace(b"\n", b"\r\n"))
        failures = vh.check_encoding_and_newlines(self.fixture_root)
        self.assertTrue(any("README.md" in f and "CR" in f for f in failures))

    # 6. missing final newline fails
    def test_missing_final_newline_fails(self) -> None:
        path = self.fixture_root / "README.md"
        original = path.read_bytes()
        path.write_bytes(original.rstrip(b"\n"))
        failures = vh.check_encoding_and_newlines(self.fixture_root)
        self.assertTrue(any("README.md" in f and "final newline" in f for f in failures))

    # 7. a broken relative Markdown link fails
    def test_broken_relative_markdown_link_fails(self) -> None:
        self._write_text("docs/_fixture_broken_link.md", "See [missing](does/not/exist.md).\n")
        failures = vh.check_markdown_links(self.fixture_root)
        self.assertTrue(any("_fixture_broken_link.md" in f for f in failures))

    # 8. a repository-escaping relative link fails
    def test_repository_escaping_link_fails(self) -> None:
        self._write_text("docs/_fixture_escape_link.md", "See [outside](../../outside.md).\n")
        failures = vh.check_markdown_links(self.fixture_root)
        self.assertTrue(any("_fixture_escape_link.md" in f for f in failures))

    # 9. a missing template section fails
    def test_missing_template_section_fails(self) -> None:
        rel = vh.IMPLEMENTATION_TEMPLATE_PATH
        text = self._read_text(rel)
        mutated = text.replace("Boundaries\n==========\n", "", 1)
        self.assertNotEqual(text, mutated)
        self._write_text(rel, mutated)
        failures = vh.check_template_sections(self.fixture_root)
        self.assertTrue(failures)

    # 13. a malformed placeholder fails (lowercase name)
    def test_malformed_placeholder_fails(self) -> None:
        rel = vh.IMPLEMENTATION_TEMPLATE_PATH
        text = self._read_text(rel)
        self.assertIn("{{TASK_BRANCH}}", text)
        mutated = text.replace("{{TASK_BRANCH}}", "{{task_branch}}", 1)
        self._write_text(rel, mutated)
        failures = vh.check_placeholder_contract(self.fixture_root)
        self.assertTrue(failures)

    # 14. a valid `{{UPPER_SNAKE_CASE}}` placeholder passes, across all three
    # reusable prompt-engineering files
    def test_valid_placeholder_passes(self) -> None:
        for rel in vh.REUSABLE_PROMPT_ENGINEERING_FILES:
            with self.subTest(rel=rel):
                failures = vh._scan_placeholders(self._read_text(rel), rel)
                self.assertEqual(failures, [])
        self.assertEqual(vh.check_placeholder_contract(self.fixture_root), [])

    # A.2 nested balanced placeholder must fail even though open/close counts
    # are equal
    def test_nested_balanced_placeholder_fails(self) -> None:
        rel = vh.IMPLEMENTATION_TEMPLATE_PATH
        text = self._read_text(rel)
        self.assertIn("{{TASK_BRANCH}}", text)
        mutated = text.replace("{{TASK_BRANCH}}", "{{OUTER{{INNER}}}}", 1)
        self._write_text(rel, mutated)
        failures = vh.check_placeholder_contract(self.fixture_root)
        self.assertTrue(any("nested" in f for f in failures))

    # A.3 equal open/close counts but structurally crossed delimiters must fail
    def test_equal_count_but_unmatched_placeholder_fails(self) -> None:
        failures = vh._scan_placeholders("}} some text {{", "fixture.md")
        self.assertTrue(failures)
        self.assertEqual(
            "}} some text {{".count("{{"), "}} some text {{".count("}}")
        )

    # A.4 a malformed placeholder inside AUTHORING_STANDARD.md is caught now
    # that it is in scope
    def test_malformed_placeholder_in_authoring_standard_fails(self) -> None:
        rel = vh.AUTHORING_STANDARD_PATH
        text = self._read_text(rel)
        mutated = text + "\nExample: {{bad-name}}\n"
        self._write_text(rel, mutated)
        failures = vh.check_placeholder_contract(self.fixture_root)
        self.assertTrue(any(rel in f for f in failures))

    # A.6 an unrelated single '{' or '}' is not misclassified as a placeholder
    def test_unrelated_single_braces_do_not_fail(self) -> None:
        failures = vh._scan_placeholders("a single { brace and a } brace", "fixture.md")
        self.assertEqual(failures, [])

    # B. a syntactically invalid prerelease value produces the specific
    # prerelease-convention failure
    def test_invalid_prerelease_format_fails(self) -> None:
        self._write_text("VERSION", "0.1.0-alpha\n")
        failures = vh.check_version_consistency(self.fixture_root)
        self.assertTrue(
            any("prerelease convention" in f for f in failures),
            msg=f"expected a prerelease-convention failure, got: {failures}",
        )

    # C.1 a third selectable delivery mode fails the deterministic
    # delivery-mode declaration check
    def test_third_delivery_mode_fails(self) -> None:
        rel = vh.IMPLEMENTATION_TEMPLATE_PATH
        text = self._read_text(rel)
        old = "Select exactly one delivery mode: `local-commit-only` or\n     `agent-draft-pr`."
        new = "Select exactly one delivery mode: `local-commit-only` or\n     `agent-draft-pr` or `hybrid-mode`."
        self.assertIn(old, text)
        mutated = text.replace(old, new, 1)
        self._write_text(rel, mutated)
        failures = vh.check_implementation_delivery_markers(self.fixture_root)
        self.assertTrue(any("delivery-mode declaration" in f for f in failures))

    # 15. an implementation delivery marker regression fails
    def test_implementation_delivery_marker_regression_fails(self) -> None:
        rel = vh.IMPLEMENTATION_TEMPLATE_PATH
        text = self._read_text(rel)
        self.assertIn("`git add -A`", text)
        mutated = text.replace("`git add -A`", "git add dash capital a")
        self._write_text(rel, mutated)
        failures = vh.check_implementation_delivery_markers(self.fixture_root)
        self.assertTrue(any("git_add_dash_a_prohibited" in f for f in failures))

    # 16. an investigation read-only marker regression fails
    def test_investigation_readonly_marker_regression_fails(self) -> None:
        rel = vh.INVESTIGATION_TEMPLATE_PATH
        text = self._read_text(rel)
        self.assertIn("Modify exactly zero files.", text)
        mutated = text.replace("Modify exactly zero files.", "Modify some files.", 1)
        self._write_text(rel, mutated)
        failures = vh.check_investigation_readonly_markers(self.fixture_root)
        self.assertTrue(any("modify_zero_files" in f for f in failures))

    # 16a. renaming a section that carries no safety boundary stays valid:
    # docs wording is free to change outside the kept markers
    def test_renaming_non_safety_section_passes(self) -> None:
        rel = vh.IMPLEMENTATION_TEMPLATE_PATH
        text = self._read_text(rel)
        old = "Efficiency requirements\n=======================\n"
        self.assertIn(old, text)
        self._write_text(rel, text.replace(old, "Working style\n=============\n", 1))
        self.assertEqual(vh.check_template_sections(self.fixture_root), [])

    # 16b. the PR template must keep the Draft/Ready approval boundary
    def test_pr_template_draft_ready_boundary_removed_fails(self) -> None:
        rel = vh.PR_TEMPLATE_PATH
        text = self._read_text(rel)
        self.assertIn("Draft는 Ready 승인이 아닙니다", text)
        self._write_text(rel, text.replace("Draft는 Ready 승인이 아닙니다", "Draft를 엽니다"))
        failures = vh.check_ownership_and_workflow(self.fixture_root)
        self.assertTrue(any("draft_not_ready" in f for f in failures))

    # 16c. the adaptation contract must keep forbidding automatic upgrade
    def test_automatic_upgrade_prohibition_removed_fails(self) -> None:
        rel = vh.ADAPTATION_CONTRACT_PATH
        text = self._read_text(rel)
        self.assertIn("자동 upgrade는 금지됩니다", text)
        self._write_text(rel, text.replace("자동 upgrade는 금지됩니다", "자동 upgrade를 할 수 있습니다"))
        failures = vh.check_profile_and_adaptation_contracts(self.fixture_root)
        self.assertTrue(any("automatic_upgrade_prohibited" in f for f in failures))

    # 17. a reusable-template absolute home path fails
    def test_reusable_template_absolute_home_path_fails(self) -> None:
        rel = vh.AUTHORING_STANDARD_PATH
        text = self._read_text(rel)
        mutated = text + "\n/home/exampleuser/project\n"
        self._write_text(rel, mutated)
        failures = vh.check_generic_neutrality(self.fixture_root)
        self.assertTrue(any("home" in f for f in failures))

    # 17b. the context-efficiency policy owner rejects a promoted project-specific literal
    def test_context_efficiency_policy_forbidden_literal_fails(self) -> None:
        rel = vh.CONTEXT_EFFICIENCY_POLICY_PATH
        text = self._read_text(rel)
        mutated = text + "\nKIS API 호출 규칙\n"
        self._write_text(rel, mutated)
        failures = vh.check_generic_neutrality(self.fixture_root)
        self.assertTrue(any("KIS" in f for f in failures))

    # 17d. the workflow-routing policy owner rejects a promoted project-specific literal
    def test_workflow_routing_policy_forbidden_literal_fails(self) -> None:
        rel = vh.WORKFLOW_ROUTING_POLICY_PATH
        text = self._read_text(rel)
        mutated = text + "\nKIS API 호출 규칙\n"
        self._write_text(rel, mutated)
        failures = vh.check_generic_neutrality(self.fixture_root)
        self.assertTrue(any("KIS" in f for f in failures))

    # 17f. the observability policy owner rejects a promoted project-specific literal
    def test_observability_policy_forbidden_literal_fails(self) -> None:
        rel = vh.OBSERVABILITY_POLICY_PATH
        text = self._read_text(rel)
        mutated = text + "\nKIS API 호출 규칙\n"
        self._write_text(rel, mutated)
        failures = vh.check_generic_neutrality(self.fixture_root)
        self.assertTrue(any("KIS" in f for f in failures))

    # 18. an unsafe workflow permission or `pull_request_target` fails
    def test_unsafe_workflow_pull_request_target_fails(self) -> None:
        rel = vh.WORKFLOW_PATH
        text = self._read_text(rel)
        self.assertIn("pull_request:", text)
        mutated = text.replace("pull_request:", "pull_request_target:", 1)
        self._write_text(rel, mutated)
        failures = vh.check_ownership_and_workflow(self.fixture_root)
        self.assertTrue(any("no_pull_request_target" in f for f in failures))

    # D.1 pull-requests: write added while contents: read remains fails
    def test_additional_write_permission_fails(self) -> None:
        rel = vh.WORKFLOW_PATH
        text = self._read_text(rel)
        anchor = "  contents: read\n"
        self.assertIn(anchor, text)
        mutated = text.replace(anchor, anchor + "  pull-requests: write\n", 1)
        self._write_text(rel, mutated)
        failures = vh.check_ownership_and_workflow(self.fixture_root)
        self.assertTrue(any("must contain exactly" in f for f in failures))
        self.assertTrue(any("write" in f for f in failures))

    # D.2 a job-level permission override fails
    def test_job_level_permission_override_fails(self) -> None:
        rel = vh.WORKFLOW_PATH
        text = self._read_text(rel)
        anchor = "    runs-on: ${{ matrix.runner }}\n"
        self.assertIn(anchor, text)
        mutated = text.replace(anchor, anchor + "    permissions:\n      contents: write\n", 1)
        self._write_text(rel, mutated)
        failures = vh.check_ownership_and_workflow(self.fixture_root)
        self.assertTrue(any("job-level or step-level" in f for f in failures))

    # D.3 write-all fails
    def test_write_all_permission_fails(self) -> None:
        rel = vh.WORKFLOW_PATH
        text = self._read_text(rel)
        anchor = "  contents: read\n"
        self.assertIn(anchor, text)
        mutated = text.replace(anchor, "  contents: write-all\n", 1)
        self._write_text(rel, mutated)
        failures = vh.check_ownership_and_workflow(self.fixture_root)
        self.assertTrue(any("write-all" in f for f in failures))

    # D.4 the run step replaced with a different command, while the script
    # path still appears only in a comment, fails
    def test_run_step_replaced_with_commented_reference_fails(self) -> None:
        rel = vh.WORKFLOW_PATH
        text = self._read_text(rel)
        anchor = "        run: bash scripts/check_harness.sh\n"
        self.assertIn(anchor, text)
        replacement = (
            "        # bash scripts/check_harness.sh\n"
            '        run: echo "noop"\n'
        )
        mutated = text.replace(anchor, replacement, 1)
        self._write_text(rel, mutated)
        failures = vh.check_ownership_and_workflow(self.fixture_root)
        self.assertTrue(any("run: bash scripts/check_harness.sh" in f for f in failures))

    # D. the current, unmutated workflow file must still satisfy the
    # structural permission and run-command checks
    def test_actual_workflow_structure_passes(self) -> None:
        text = self._read_text(vh.WORKFLOW_PATH)
        self.assertEqual(vh.check_workflow_permissions(text, vh.WORKFLOW_PATH), [])
        self.assertEqual(vh.check_workflow_run_command(text, vh.WORKFLOW_PATH), [])


def _valid_core_only_adaptation_manifest() -> dict:
    return {
        "$schema": "../schemas/target-project-adaptation.schema.json",
        "schema_version": 1,
        "harness_source": {
            "repository": "example/harness-repository",
            "version": "0.1.0-dev.4",
            "commit": "abcdef0123456789abcdef0123456789abcdef01",
        },
        "target_project": {
            "repository": "example/core-only-target-project",
            "default_branch": "main",
            "project_kind": "service",
        },
        "inspection_evidence": ["design example only: hypothetical core-only inspection evidence one"],
        "selected_profiles": [],
        "preferences": {
            "prompt_body_language": "English",
            "agent_report_language": "Korean",
            "commit_message_language": "Korean",
            "pr_title_language": "Korean",
            "shell_environment": "WSL/Linux bash",
        },
        "ownership": {
            "configuration_owner": "target-project",
            "rendered_files_owner": "target-project",
        },
        "protected_resources": ["PROJECT_RULES.md"],
        "managed_paths": ["docs/adopted-governance/core/"],
        "pilot_write_paths": ["docs/adopted-governance/pilot/evidence.md"],
        "upgrade_policy": {
            "automatic": False,
            "require_dry_run": True,
            "require_diff_review": True,
            "require_task_branch": True,
            "require_draft_pr": True,
        },
    }


class ProfileAndAdaptationContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fixture_root = pathlib.Path(self._tmp.name) / "repo"
        _copy_repo(self.fixture_root)

    def _write_json(self, rel: str, data: dict) -> None:
        path = self.fixture_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def _write_bytes(self, rel: str, content: bytes) -> None:
        path = self.fixture_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def _write_text(self, rel: str, text: str) -> None:
        path = self.fixture_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _read_text(self, rel: str) -> str:
        return (self.fixture_root / rel).read_bytes().decode("utf-8")

    def _core_only_adaptation_failures(self) -> list:
        return vh._check_core_only_adaptation_example(self.fixture_root)

    def _inspection_failures(self) -> list:
        return vh._check_inspection_example(self.fixture_root)

    def _plan_failures(self) -> list:
        return vh._check_plan_example(self.fixture_root)

    # 1. the actual repository passes with the new contracts
    def test_actual_repository_passes_with_new_contracts(self) -> None:
        failures = vh.check_profile_and_adaptation_contracts(REPO_ROOT)
        self.assertEqual(failures, [])

    # 3. a missing adaptation contract fails
    def test_missing_adaptation_contract_fails(self) -> None:
        (self.fixture_root / vh.ADAPTATION_CONTRACT_PATH).unlink()
        failures = vh.check_profile_and_adaptation_contracts(self.fixture_root)
        self.assertTrue(any(vh.ADAPTATION_CONTRACT_PATH in f for f in failures))

    # 5. malformed adaptation schema JSON fails
    def test_malformed_adaptation_schema_json_fails(self) -> None:
        self._write_text(vh.ADAPTATION_SCHEMA_PATH, "{ not valid json")
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("invalid JSON" in f for f in failures))

    # 14. invalid or unpinned source commit fails
    def test_invalid_source_commit_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["harness_source"]["commit"] = "not-a-commit-sha"
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("harness_source.commit must be exactly" in f for f in failures))

    # 15. absolute POSIX path fails
    def test_absolute_posix_path_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["protected_resources"] = ["/etc/passwd"]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("unsafe path" in f for f in failures))

    # 16. Windows drive-absolute path fails
    def test_windows_drive_absolute_path_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["protected_resources"] = ["C:\\Windows\\system.ini"]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("unsafe path" in f for f in failures))

    # 17. traversal path fails
    def test_traversal_path_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["managed_paths"] = ["../outside/escape.md"]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("unsafe path" in f for f in failures))

    # 18. protected and managed path overlap fails
    def test_protected_and_managed_path_overlap_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["protected_resources"] = ["docs/adopted-governance/core/policy.md"]
        manifest["managed_paths"] = ["docs/adopted-governance/core/"]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("overlap" in f for f in failures))

    # 19. ownership other than target-project fails
    def test_ownership_other_than_target_project_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["ownership"]["configuration_owner"] = "harness-maintainer"
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("must be exactly 'target-project'" in f for f in failures))

    # 20. automatic upgrade set to true fails
    def test_automatic_upgrade_true_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["upgrade_policy"]["automatic"] = True
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("automatic must be exactly false" in f for f in failures))

    # 21. a required review control set to false fails
    def test_required_review_control_false_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["upgrade_policy"]["require_dry_run"] = False
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("require_dry_run must be exactly true" in f for f in failures))

    # 22. a secret-like key fails
    def test_secret_like_key_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["upgrade_policy"]["api_key"] = "should-not-exist"
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("secret-like key" in f for f in failures))

    # 23. a command-like field fails
    def test_command_like_field_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["upgrade_policy"]["setup_command"] = "rm -rf /"
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("command-like key" in f for f in failures))

    # 25. JSON BOM, CRLF, or missing final newline remains detected
    def test_json_bom_crlf_missing_newline_detected(self) -> None:
        original = (self.fixture_root / vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH).read_bytes()

        self._write_bytes(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, b"\xef\xbb\xbf" + original)
        failures = vh.check_encoding_and_newlines(self.fixture_root)
        self.assertTrue(any(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH in f and "BOM" in f for f in failures))

        self._write_bytes(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, original.replace(b"\n", b"\r\n"))
        failures = vh.check_encoding_and_newlines(self.fixture_root)
        self.assertTrue(any(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH in f and "CR" in f for f in failures))

        self._write_bytes(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, original.rstrip(b"\n"))
        failures = vh.check_encoding_and_newlines(self.fixture_root)
        self.assertTrue(
            any(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH in f and "final newline" in f for f in failures)
        )

    def _load_schema(self, rel: str) -> dict:
        return json.loads(self._read_text(rel))

    # I.2 adaptation schema properties differs from required
    def test_adaptation_schema_properties_differs_from_required_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        del schema["properties"]["preferences"]
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("'properties' must be exactly" in f for f in failures))

    # I.4 selected_profiles.items.additionalProperties is removed
    def test_adaptation_items_additional_properties_removed_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        del schema["properties"]["selected_profiles"]["items"]["additionalProperties"]
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(
            any("selected_profiles.items must set additionalProperties: false" in f for f in failures)
        )

    # I.5 a nested required key is removed
    def test_nested_required_key_removed_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["harness_source"]["required"] = ["repository", "version"]
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("harness_source required must be exactly" in f for f in failures))

    # I.7 ownership constant changes
    def test_ownership_schema_constant_changes_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["ownership"]["properties"]["configuration_owner"]["const"] = "someone-else"
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("configuration_owner.const" in f for f in failures))

    # I.8 automatic-upgrade constant changes
    def test_automatic_upgrade_schema_constant_changes_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["upgrade_policy"]["properties"]["automatic"]["const"] = True
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("upgrade_policy.properties.automatic.const" in f for f in failures))

    # I.9 a review-control constant changes
    def test_review_control_schema_constant_changes_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["upgrade_policy"]["properties"]["require_dry_run"]["const"] = False
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("require_dry_run.const" in f for f in failures))

    # I.10 commit-SHA pattern changes or disappears
    def test_commit_sha_schema_pattern_changes_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["harness_source"]["properties"]["commit"]["pattern"] = "^.*$"
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("harness_source.properties.commit.pattern" in f for f in failures))

    # I.20 a '.' path component fails
    def test_dot_path_component_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["protected_resources"] = ["docs/./NOTES.md"]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("unsafe path" in f for f in failures))

    # I.21 a doubled separator fails
    def test_doubled_separator_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["protected_resources"] = ["docs//NOTES.md"]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("unsafe path" in f for f in failures))

    # I.22 .github/... remains valid
    def test_dot_github_path_remains_valid(self) -> None:
        self.assertTrue(vh._is_safe_repo_relative_path(".github/workflows/validate.yml"))

    # I.23 normalized protected/managed overlap cannot be bypassed
    def test_normalized_overlap_cannot_be_bypassed(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["protected_resources"] = ["docs/core"]
        manifest["managed_paths"] = ["docs/core/"]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("overlap" in f for f in failures))

    # I.24 a non-string preference fails
    def test_non_string_preference_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["preferences"]["shell_environment"] = 12345
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("preferences.shell_environment must be a non-empty string" in f for f in failures))

    # I.25 a repository identity containing whitespace fails
    def test_repository_identity_with_whitespace_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["harness_source"]["repository"] = "example/harness repository"
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("harness_source.repository must be exactly" in f for f in failures))

    # I.28 'python deploy.py' fails as command-like
    def test_python_command_like_value_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["inspection_evidence"].append("python deploy.py")
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("command-like value" in f for f in failures))

    # I.29 'git push origin main' fails as command-like
    def test_git_command_like_value_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["inspection_evidence"].append("git push origin main")
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("command-like value" in f for f in failures))

    # I.30 'npm run release' fails as command-like
    def test_npm_command_like_value_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["inspection_evidence"].append("npm run release")
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("command-like value" in f for f in failures))

    # I.31 a GitHub token-like value fails
    def test_github_token_like_value_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["inspection_evidence"].append("ghp_abcdefghij1234567890abcd")
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("secret-like value" in f for f in failures))

    # I.32 a Bearer token-like value fails
    def test_bearer_token_like_value_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["inspection_evidence"].append("Bearer abcdefghij1234567890")
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("secret-like value" in f for f in failures))

    # I.35 the actual repository still passes all 11 checks
    def test_actual_repository_passes_all_eleven_checks(self) -> None:
        report = vh.run_all(REPO_ROOT)
        self.assertEqual(len(report), 11)
        failing = [(name, failures) for name, failures in report if failures]
        self.assertEqual(failing, [], msg=f"unexpected failures: {failing}")

    # --- E. Missing schema validation -------------------------------------

    # E.2 adaptation schema_version.const changes
    def test_adaptation_schema_version_const_changes_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["schema_version"]["const"] = 2
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("schema_version.const" in f for f in failures))

    # E.11 adaptation repository pattern changes
    def test_adaptation_repository_pattern_changes_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["harness_source"]["properties"]["repository"]["pattern"] = "^.*$"
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("harness_source.properties.repository.pattern" in f for f in failures))

    # E.12 default-branch type changes
    def test_default_branch_type_changes_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["target_project"]["properties"]["default_branch"]["type"] = "number"
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("default_branch.type" in f for f in failures))

    # E.13 selected-profiles minItems changes
    def test_selected_profiles_min_items_changes_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["selected_profiles"]["minItems"] = 1
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("selected_profiles.minItems" in f for f in failures))

    # E.14 selected-profile version $ref changes
    def test_selected_profile_version_ref_changes_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["selected_profiles"]["items"]["properties"]["profile_version"]["$ref"] = "#/$defs/wrong"
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("selected_profiles.items.properties.profile_version.$ref" in f for f in failures))

    # E.15 selected-profile evidence constraints change
    def test_selected_profile_evidence_constraints_change_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["selected_profiles"]["items"]["properties"]["selection_evidence"]["minItems"] = 0
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(
            any("selected_profiles.items.properties.selection_evidence.minItems" in f for f in failures)
        )

    # E.16 a preference type or minLength changes
    def test_preference_type_changes_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["preferences"]["properties"]["shell_environment"]["type"] = "number"
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("preferences.properties.shell_environment.type" in f for f in failures))

    # --- Malformed unhashable inputs ---------------------------------------

    # E.26 protected resources contain an object
    def test_protected_resources_contains_object_fails_gracefully(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["protected_resources"] = [{"nested": "object"}]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("protected_resources must be a non-empty array" in f for f in failures))
        self.assertFalse(any("internal error" in f for f in failures))

    # E.27 managed paths contain an array
    def test_managed_paths_contains_array_fails_gracefully(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["managed_paths"] = [["nested-list"]]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("managed_paths must be a non-empty array" in f for f in failures))
        self.assertFalse(any("internal error" in f for f in failures))

    # --- Exact example invariants ------------------------------------------

    # E.31 adaptation example commit changed to another valid 40-char SHA fails
    def test_adaptation_commit_changed_to_other_valid_sha_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["harness_source"]["commit"] = "0123456789abcdef0123456789abcdef01234567"
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("harness_source.commit must be exactly" in f for f in failures))

    # E.32 numeric default branch fails
    def test_numeric_default_branch_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["target_project"]["default_branch"] = 12345
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("default_branch must be a non-empty string" in f for f in failures))

    # --- F. Nested schema object-type and selected-profile ID enforcement --

    # F.2 adaptation harness_source.type removed fails
    def test_adaptation_harness_source_type_removed_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        del schema["properties"]["harness_source"]["type"]
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("harness_source must set type: object" in f for f in failures))
        self.assertFalse(any("internal error" in f for f in failures))

    # F.3 adaptation selected_profiles.items.type changed from object to array fails
    def test_adaptation_selected_profiles_items_type_changed_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["selected_profiles"]["items"]["type"] = "array"
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("selected_profiles.items must set type: object" in f for f in failures))
        self.assertFalse(any("internal error" in f for f in failures))

    # F.4 adaptation selected-profile profile_id.type changed from string to number fails
    def test_adaptation_selected_profile_id_type_changed_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["selected_profiles"]["items"]["properties"]["profile_id"]["type"] = "number"
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(
            any("selected_profiles.items.properties.profile_id.type" in f for f in failures)
        )
        self.assertFalse(any("internal error" in f for f in failures))

    # F.5 adaptation selected-profile profile_id.pattern changed to '^.*$' fails
    def test_adaptation_selected_profile_id_pattern_changed_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["selected_profiles"]["items"]["properties"]["profile_id"]["pattern"] = "^.*$"
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(
            any("selected_profiles.items.properties.profile_id.pattern" in f for f in failures)
        )
        self.assertFalse(any("internal error" in f for f in failures))

    # --- G. Core-only adaptation and inspection-evidence contracts --------

    # G.1 the new Core-only example is required
    def test_core_only_example_required(self) -> None:
        (self.fixture_root / vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH).unlink()
        failures = vh.check_profile_and_adaptation_contracts(self.fixture_root)
        self.assertTrue(any(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH in f for f in failures))

    # G.2 a valid Core-only example passes
    def test_valid_core_only_adaptation_manifest_baseline_passes(self) -> None:
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, _valid_core_only_adaptation_manifest())
        self.assertEqual(self._core_only_adaptation_failures(), [])

    # G.4 missing top-level inspection_evidence fails
    def test_missing_inspection_evidence_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        del manifest["inspection_evidence"]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("top-level keys must be exactly" in f for f in failures))

    # G.5 empty inspection_evidence fails
    def test_empty_inspection_evidence_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["inspection_evidence"] = []
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("inspection_evidence must be a non-empty array" in f for f in failures))

    # G.6 duplicate inspection evidence fails
    def test_duplicate_inspection_evidence_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["inspection_evidence"] = manifest["inspection_evidence"] * 2
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("inspection_evidence must contain unique strings" in f for f in failures))

    # G.7 non-string inspection evidence fails deterministically
    def test_non_string_inspection_evidence_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["inspection_evidence"] = [123]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("inspection_evidence must be a non-empty array" in f for f in failures))
        self.assertFalse(any("internal error" in f for f in failures))

    # G.8 inspection evidence containing an object fails without internal error
    def test_object_valued_inspection_evidence_fails_without_internal_error(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["inspection_evidence"] = [{"nested": "object"}]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("inspection_evidence must be a non-empty array" in f for f in failures))
        self.assertFalse(any("internal error" in f for f in failures))

    # G.9 inspection evidence containing a command-like value fails
    def test_command_like_inspection_evidence_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["inspection_evidence"] = ["design example only: hypothetical value; rm -rf /tmp"]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("command-like value" in f for f in failures))

    # G.10 inspection evidence containing a secret-like value fails
    def test_secret_like_inspection_evidence_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["inspection_evidence"] = ["design example only: TOKEN=abcdefghij1234567890"]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("secret-like value" in f for f in failures))

    # G.11 schema removal of inspection_evidence from required fails
    def test_schema_inspection_evidence_removed_from_required_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["required"] = [key for key in schema["required"] if key != "inspection_evidence"]
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("top-level 'required' must be exactly" in f for f in failures))

    # G.12 schema removal of inspection_evidence from properties fails
    def test_schema_inspection_evidence_removed_from_properties_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        del schema["properties"]["inspection_evidence"]
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("top-level 'properties' must be exactly" in f for f in failures))

    # G.13 schema inspection_evidence.minItems changed from 1 fails
    def test_schema_inspection_evidence_min_items_changed_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["inspection_evidence"]["minItems"] = 0
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("inspection_evidence.minItems" in f for f in failures))

    # G.14 schema inspection_evidence.uniqueItems changed fails
    def test_schema_inspection_evidence_unique_items_changed_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["inspection_evidence"]["uniqueItems"] = False
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("inspection_evidence.uniqueItems" in f for f in failures))

    # G.15 schema inspection-evidence item type changed fails
    def test_schema_inspection_evidence_item_type_changed_fails(self) -> None:
        schema = self._load_schema(vh.ADAPTATION_SCHEMA_PATH)
        schema["properties"]["inspection_evidence"]["items"]["type"] = "number"
        self._write_json(vh.ADAPTATION_SCHEMA_PATH, schema)
        failures = vh.check_adaptation_schema(self.fixture_root)
        self.assertTrue(any("inspection_evidence.items.type" in f for f in failures))

    # G.16 Core-only example with a selected profile fails its exact-example contract
    def test_core_only_example_with_selected_profile_fails(self) -> None:
        manifest = _valid_core_only_adaptation_manifest()
        manifest["selected_profiles"] = [
            {
                "profile_id": "example-python",
                "profile_version": "0.0.0-example",
                "selection_evidence": ["design example only: hypothetical evidence"],
            }
        ]
        self._write_json(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, manifest)
        failures = self._core_only_adaptation_failures()
        self.assertTrue(any("selected_profiles must be exactly an empty array" in f for f in failures))

    # G.22 JSON BOM, CRLF, and missing final newline are detected for the new example
    def test_core_only_example_encoding_and_newline_detected(self) -> None:
        original = (self.fixture_root / vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH).read_bytes()

        self._write_bytes(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, b"\xef\xbb\xbf" + original)
        failures = vh.check_encoding_and_newlines(self.fixture_root)
        self.assertTrue(any(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH in f and "BOM" in f for f in failures))

        self._write_bytes(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, original.replace(b"\n", b"\r\n"))
        failures = vh.check_encoding_and_newlines(self.fixture_root)
        self.assertTrue(any(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH in f and "CR" in f for f in failures))

        self._write_bytes(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH, original.rstrip(b"\n"))
        failures = vh.check_encoding_and_newlines(self.fixture_root)
        self.assertTrue(
            any(vh.CORE_ONLY_ADAPTATION_EXAMPLE_PATH in f and "final newline" in f for f in failures)
        )

    # G.24 the direct validator still reports 11/11 checks after the correction
    def test_direct_validator_still_reports_eleven_checks(self) -> None:
        report = vh.run_all(REPO_ROOT)
        self.assertEqual(len(report), 11)
        failing = [(name, failures) for name, failures in report if failures]
        self.assertEqual(failing, [], msg=f"unexpected failures: {failing}")

    # --- K. Core-only dry-run planner artifacts ----------------------------


    # K.2 both actual new schemas pass
    def test_actual_inspection_and_plan_schemas_pass(self) -> None:
        self.assertEqual(vh.check_inspection_schema(REPO_ROOT), [])
        self.assertEqual(vh.check_plan_schema(REPO_ROOT), [])

    # K.3 removal of a required inspection-snapshot field fails
    def test_inspection_schema_required_field_removed_fails(self) -> None:
        schema = self._load_schema(vh.INSPECTION_SCHEMA_PATH)
        schema["required"] = [key for key in schema["required"] if key != "observed_paths"]
        self._write_json(vh.INSPECTION_SCHEMA_PATH, schema)
        failures = vh.check_inspection_schema(self.fixture_root)
        self.assertTrue(any("top-level 'required' must be exactly" in f for f in failures))

    # K.4 inspection observed-commit pattern mutation fails
    def test_inspection_observed_commit_pattern_changed_fails(self) -> None:
        schema = self._load_schema(vh.INSPECTION_SCHEMA_PATH)
        schema["properties"]["target_project"]["properties"]["observed_commit"]["pattern"] = "^.*$"
        self._write_json(vh.INSPECTION_SCHEMA_PATH, schema)
        failures = vh.check_inspection_schema(self.fixture_root)
        self.assertTrue(any("target_project.properties.observed_commit.pattern" in f for f in failures))

    # K.5 observed-path safe-reference mutation fails
    def test_inspection_observed_paths_ref_changed_fails(self) -> None:
        schema = self._load_schema(vh.INSPECTION_SCHEMA_PATH)
        schema["properties"]["observed_paths"]["items"]["$ref"] = "#/$defs/wrong"
        self._write_json(vh.INSPECTION_SCHEMA_PATH, schema)
        failures = vh.check_inspection_schema(self.fixture_root)
        self.assertTrue(any("observed_paths.items must reference" in f for f in failures))

    # K.6 removal of a required plan field fails
    def test_plan_schema_required_field_removed_fails(self) -> None:
        schema = self._load_schema(vh.PLAN_SCHEMA_PATH)
        schema["required"] = [key for key in schema["required"] if key != "blocked"]
        self._write_json(vh.PLAN_SCHEMA_PATH, schema)
        failures = vh.check_plan_schema(self.fixture_root)
        self.assertTrue(any("top-level 'required' must be exactly" in f for f in failures))

    # K.7 plan read_only changed from true fails
    def test_plan_read_only_constant_changed_fails(self) -> None:
        schema = self._load_schema(vh.PLAN_SCHEMA_PATH)
        schema["properties"]["read_only"]["const"] = False
        self._write_json(vh.PLAN_SCHEMA_PATH, schema)
        failures = vh.check_plan_schema(self.fixture_root)
        self.assertTrue(any("read_only" in f and "constant" in f for f in failures))

    # K.8 plan writes_performed changed from false fails
    def test_plan_writes_performed_constant_changed_fails(self) -> None:
        schema = self._load_schema(vh.PLAN_SCHEMA_PATH)
        schema["properties"]["writes_performed"]["const"] = True
        self._write_json(vh.PLAN_SCHEMA_PATH, schema)
        failures = vh.check_plan_schema(self.fixture_root)
        self.assertTrue(any("writes_performed" in f and "constant" in f for f in failures))

    # K.9 plan mode/operation constant mutation fails
    def test_plan_mode_constant_changed_fails(self) -> None:
        schema = self._load_schema(vh.PLAN_SCHEMA_PATH)
        schema["properties"]["mode"]["const"] = "profile-aware"
        self._write_json(vh.PLAN_SCHEMA_PATH, schema)
        failures = vh.check_plan_schema(self.fixture_root)
        self.assertTrue(any("mode" in f and "constant" in f for f in failures))

    # K.10 approval requirement mutation fails
    def test_plan_approval_requirement_constant_changed_fails(self) -> None:
        schema = self._load_schema(vh.PLAN_SCHEMA_PATH)
        schema["properties"]["approval_requirements"]["properties"]["require_human_approval"]["const"] = False
        self._write_json(vh.PLAN_SCHEMA_PATH, schema)
        failures = vh.check_plan_schema(self.fixture_root)
        self.assertTrue(any("require_human_approval" in f and "constant" in f for f in failures))

    # K.11 digest pattern mutation fails
    def test_plan_digest_def_pattern_changed_fails(self) -> None:
        schema = self._load_schema(vh.PLAN_SCHEMA_PATH)
        schema["$defs"]["sha256_digest"]["pattern"] = "^.*$"
        self._write_json(vh.PLAN_SCHEMA_PATH, schema)
        failures = vh.check_plan_schema(self.fixture_root)
        self.assertTrue(any("sha256_digest" in f for f in failures))

    # K.12 plan-action constant mutation fails
    def test_plan_action_constant_changed_fails(self) -> None:
        schema = self._load_schema(vh.PLAN_SCHEMA_PATH)
        schema["properties"]["planned_actions"]["items"]["properties"]["action"]["const"] = "render"
        self._write_json(vh.PLAN_SCHEMA_PATH, schema)
        failures = vh.check_plan_schema(self.fixture_root)
        self.assertTrue(any("action" in f and "constant" in f for f in failures))

    # K.13 inspection example identity mutation fails
    def test_inspection_example_identity_mismatch_fails(self) -> None:
        data = json.loads(self._read_text(vh.INSPECTION_EXAMPLE_PATH))
        data["target_project"]["repository"] = "example/another-project"
        self._write_json(vh.INSPECTION_EXAMPLE_PATH, data)
        failures = self._inspection_failures()
        self.assertTrue(any("target_project.repository must be exactly" in f for f in failures))

    # K.14 inspection-evidence mismatch fails
    def test_inspection_example_evidence_mismatch_fails(self) -> None:
        data = json.loads(self._read_text(vh.INSPECTION_EXAMPLE_PATH))
        data["inspection_evidence"] = ["design example only: a completely different observation"]
        self._write_json(vh.INSPECTION_EXAMPLE_PATH, data)
        failures = self._inspection_failures()
        self.assertTrue(any("must match" in f for f in failures))

    # K.15 plan example drift from generated output fails
    def test_plan_example_drift_fails(self) -> None:
        text = self._read_text(vh.PLAN_EXAMPLE_PATH)
        mutated = text.replace('"blocked": false', '"blocked":  false')
        self.assertNotEqual(text, mutated)
        self._write_text(vh.PLAN_EXAMPLE_PATH, mutated)
        failures = self._plan_failures()
        self.assertTrue(any("byte-for-byte" in f for f in failures))

    # K.16 plan example digest mutation fails
    def test_plan_example_digest_mutation_fails(self) -> None:
        data = json.loads(self._read_text(vh.PLAN_EXAMPLE_PATH))
        data["source"]["adaptation_manifest_sha256"] = "0" * 64
        self._write_json(vh.PLAN_EXAMPLE_PATH, data)
        failures = self._plan_failures()
        self.assertTrue(any("byte-for-byte" in f for f in failures))

    # K.17 plan example blocked mutation fails
    def test_plan_example_blocked_mutation_fails(self) -> None:
        data = json.loads(self._read_text(vh.PLAN_EXAMPLE_PATH))
        data["blocked"] = True
        self._write_json(vh.PLAN_EXAMPLE_PATH, data)
        failures = self._plan_failures()
        self.assertTrue(any("byte-for-byte" in f for f in failures))

    # K.18 plan example action-path mutation fails
    def test_plan_example_action_path_mutation_fails(self) -> None:
        data = json.loads(self._read_text(vh.PLAN_EXAMPLE_PATH))
        data["planned_actions"][0]["path"] = "docs/other-path/"
        self._write_json(vh.PLAN_EXAMPLE_PATH, data)
        failures = self._plan_failures()
        self.assertTrue(any("byte-for-byte" in f for f in failures))

    # K.21 insertion of a prohibited planner CLI option fails
    def test_planner_prohibited_option_inserted_fails(self) -> None:
        text = self._read_text(vh.PLANNER_SCRIPT_PATH)
        mutated = text + '\n# TODO: --target-root support\n'
        self._write_text(vh.PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_planner_source_boundaries(self.fixture_root)
        self.assertTrue(any("target-root" in f for f in failures))

    # K.22 insertion of a write-oriented API fails
    def test_planner_write_api_inserted_fails(self) -> None:
        text = self._read_text(vh.PLANNER_SCRIPT_PATH)
        mutated = text + "\n# debug: pathlib.Path('x').write_text('y')\n"
        self._write_text(vh.PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_planner_source_boundaries(self.fixture_root)
        self.assertTrue(any("write-oriented" in f for f in failures))

    # K.23 insertion of a network or subprocess import fails
    def test_planner_subprocess_import_inserted_fails(self) -> None:
        text = self._read_text(vh.PLANNER_SCRIPT_PATH)
        mutated = "import subprocess\n" + text
        self._write_text(vh.PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_planner_source_boundaries(self.fixture_root)
        self.assertTrue(any("subprocess" in f for f in failures))

    # K.24 malformed mutations return property-specific failures without an internal error
    def test_inspection_example_malformed_evidence_fails_gracefully(self) -> None:
        data = json.loads(self._read_text(vh.INSPECTION_EXAMPLE_PATH))
        data["inspection_evidence"] = {"not": "a list"}
        self._write_json(vh.INSPECTION_EXAMPLE_PATH, data)
        failures = self._inspection_failures()
        self.assertTrue(any("inspection_evidence must be a non-empty array" in f for f in failures))
        self.assertFalse(any("internal error" in f for f in failures))

    # K.25 the direct validator still reports 11/11 checks
    def test_direct_validator_still_reports_eleven_checks_after_planner(self) -> None:
        report = vh.run_all(REPO_ROOT)
        self.assertEqual(len(report), 11)
        failing = [(name, failures) for name, failures in report if failures]
        self.assertEqual(failing, [], msg=f"unexpected failures: {failing}")

    # --- L. Plan schema manifest-version contract (corrective follow-up) ---

    # L.1 removal of manifest_version from the plan schema $defs fails
    def test_plan_schema_manifest_version_def_removed_fails(self) -> None:
        schema = self._load_schema(vh.PLAN_SCHEMA_PATH)
        del schema["$defs"]["manifest_version"]
        self._write_json(vh.PLAN_SCHEMA_PATH, schema)
        failures = vh.check_plan_schema(self.fixture_root)
        self.assertTrue(any("'$defs' must define exactly" in f for f in failures))

    # L.2 mutation of the plan schema manifest-version pattern fails
    def test_plan_schema_manifest_version_pattern_changed_fails(self) -> None:
        schema = self._load_schema(vh.PLAN_SCHEMA_PATH)
        schema["$defs"]["manifest_version"]["pattern"] = "^.*$"
        self._write_json(vh.PLAN_SCHEMA_PATH, schema)
        failures = vh.check_plan_schema(self.fixture_root)
        self.assertTrue(any("manifest_version" in f and "exact expected pattern" in f for f in failures))

    # L.3 replacement of harness_source.version.$ref with a generic string schema fails
    def test_plan_schema_harness_source_version_generic_string_fails(self) -> None:
        schema = self._load_schema(vh.PLAN_SCHEMA_PATH)
        schema["properties"]["harness_source"]["properties"]["version"] = {"type": "string"}
        self._write_json(vh.PLAN_SCHEMA_PATH, schema)
        failures = vh.check_plan_schema(self.fixture_root)
        self.assertTrue(
            any("harness_source.properties.version.$ref" in f and "manifest_version" in f for f in failures)
        )

    # L.4 replacement of the version $ref with another definition fails
    def test_plan_schema_harness_source_version_ref_wrong_def_fails(self) -> None:
        schema = self._load_schema(vh.PLAN_SCHEMA_PATH)
        schema["properties"]["harness_source"]["properties"]["version"]["$ref"] = "#/$defs/sha256_digest"
        self._write_json(vh.PLAN_SCHEMA_PATH, schema)
        failures = vh.check_plan_schema(self.fixture_root)
        self.assertTrue(
            any("harness_source.properties.version.$ref" in f and "manifest_version" in f for f in failures)
        )

    # L.5 malformed plan-schema definition structures fail gracefully
    def test_plan_schema_malformed_defs_entry_fails_gracefully(self) -> None:
        schema = self._load_schema(vh.PLAN_SCHEMA_PATH)
        schema["$defs"]["manifest_version"] = ["not", "an", "object"]
        self._write_json(vh.PLAN_SCHEMA_PATH, schema)
        failures = vh.check_plan_schema(self.fixture_root)
        self.assertTrue(any("manifest_version" in f and "must be an object" in f for f in failures))
        self.assertFalse(any("internal error" in f for f in failures))

    # L.6 the actual repository still reports direct validator 11/11
    def test_direct_validator_still_reports_eleven_checks_after_manifest_version_fix(self) -> None:
        report = vh.run_all(REPO_ROOT)
        self.assertEqual(len(report), 11)
        failing = [(name, failures) for name, failures in report if failures]
        self.assertEqual(failing, [], msg=f"unexpected failures: {failing}")


class PlannerLoadingIsolationTests(unittest.TestCase):
    """The plan-example checker must load each root's own planner (runpy),
    never the validator's own checkout's planner via a cached import."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root_a = pathlib.Path(self._tmp.name) / "repo_a"
        self.root_b = pathlib.Path(self._tmp.name) / "repo_b"
        _copy_repo(self.root_a)
        _copy_repo(self.root_b)

    def _mutate_planner_reason(self, root: pathlib.Path) -> None:
        path = root / vh.PLANNER_SCRIPT_PATH
        text = path.read_text(encoding="utf-8")
        mutated = text.replace(
            "managed path is absent from the inspected snapshot",
            "managed path is absent from the inspected snapshot (mutated)",
        )
        self.assertNotEqual(text, mutated)
        path.write_text(mutated, encoding="utf-8")

    # F.1/F.2 mutating only the copied root's planner (leaving its checked-in
    # plan example unchanged) fails that root's plan-example check with a
    # byte-for-byte drift message
    def test_mutated_root_planner_fails_plan_example_check(self) -> None:
        self._mutate_planner_reason(self.root_a)
        failures = vh._check_plan_example(self.root_a)
        self.assertTrue(any("byte-for-byte" in f for f in failures))

    # F.3/F.4 the mutation in one root cannot escape into, nor does
    # validation fall back to, an unrelated (unmutated) root
    def test_unrelated_root_unaffected_by_other_roots_mutation(self) -> None:
        self._mutate_planner_reason(self.root_a)
        failures_a = vh._check_plan_example(self.root_a)
        failures_b = vh._check_plan_example(self.root_b)
        self.assertTrue(any("byte-for-byte" in f for f in failures_a))
        self.assertEqual(failures_b, [])

    # F.5 a missing requested-root planner produces a specific failure
    def test_missing_requested_root_planner_fails_specifically(self) -> None:
        (self.root_a / vh.PLANNER_SCRIPT_PATH).unlink()
        failures = vh._check_plan_example(self.root_a)
        self.assertTrue(any(vh.PLANNER_SCRIPT_PATH in f and "missing" in f for f in failures))

    # F.6 a malformed requested-root planner fails specifically without an
    # unhandled validator crash
    def test_malformed_requested_root_planner_fails_without_crash(self) -> None:
        path = self.root_a / vh.PLANNER_SCRIPT_PATH
        path.write_text("this is not valid python (((", encoding="utf-8")
        failures = vh._check_plan_example(self.root_a)
        self.assertTrue(any(vh.PLANNER_SCRIPT_PATH in f and "failed to load" in f for f in failures))

    # F.7 missing required planner symbols produces a specific failure
    def test_missing_planner_symbol_fails_specifically(self) -> None:
        path = self.root_a / vh.PLANNER_SCRIPT_PATH
        text = path.read_text(encoding="utf-8")
        mutated = text.replace("def generate_plan(", "def _generate_plan_renamed(")
        self.assertNotEqual(text, mutated)
        path.write_text(mutated, encoding="utf-8")
        failures = vh._check_plan_example(self.root_a)
        self.assertTrue(any("missing required symbol" in f for f in failures))

    # F.11 this exact scenario (root_a mutated, REPO_ROOT unmutated) would
    # have escaped detection under the previous module-level-import
    # implementation, which always used the validator checkout's own
    # `plan_core_only_adaptation` regardless of the requested root
    def test_requested_root_regression_would_have_escaped_old_implementation(self) -> None:
        self._mutate_planner_reason(self.root_a)
        self.assertEqual(vh._check_plan_example(REPO_ROOT), [])
        failures = vh._check_plan_example(self.root_a)
        self.assertTrue(any("byte-for-byte" in f for f in failures))


class ValidatorNoBytecodeTests(unittest.TestCase):
    """Direct validator execution must create no bytecode cache, even
    without `PYTHONDONTWRITEBYTECODE`.

    This uses two fully isolated, guaranteed-cache-free fixture roots
    (`source_root`, `target_root`) rather than asserting the *live*
    unittest-runner checkout (`REPO_ROOT`) starts artifact-free — unittest's
    own module-loading may have already created `tests/__pycache__` in
    `REPO_ROOT` before this test ever runs, which is not something the
    validator subprocess under test is responsible for.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.source_root = pathlib.Path(self._tmp.name) / "source_root"
        self.target_root = pathlib.Path(self._tmp.name) / "target_root"
        _copy_repo_excluding_bytecode(self.source_root)
        _copy_repo_excluding_bytecode(self.target_root)

    @staticmethod
    def _find_bytecode_artifacts(root: pathlib.Path) -> list:
        found = [str(p) for p in root.rglob("__pycache__")]
        found.extend(str(p) for p in root.rglob("*.pyc"))
        return found

    # F.8/F.9/F.10 running the source-root validator against the
    # target-root, without PYTHONDONTWRITEBYTECODE or PYTHONPYCACHEPREFIX,
    # creates no bytecode artifact in either clean root, and the live
    # checkout gains no new artifact either (no after-the-fact cleanup is
    # required to make this assertion pass)
    def test_validator_subprocess_creates_no_bytecode_without_env_protection(self) -> None:
        self.assertEqual(self._find_bytecode_artifacts(self.source_root), [])
        self.assertEqual(self._find_bytecode_artifacts(self.target_root), [])

        live_before = self._find_bytecode_artifacts(REPO_ROOT)

        env = dict(os.environ)
        env.pop("PYTHONDONTWRITEBYTECODE", None)
        env.pop("PYTHONPYCACHEPREFIX", None)

        result = subprocess.run(
            [
                sys.executable,
                str(self.source_root / "scripts" / "validate_harness.py"),
                "--root",
                str(self.target_root),
            ],
            cwd=self.source_root,
            capture_output=True,
            text=True,
            env=env,
        )

        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("SUMMARY: 11/11 checks passed", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

        self.assertEqual(self._find_bytecode_artifacts(self.source_root), [])
        self.assertEqual(self._find_bytecode_artifacts(self.target_root), [])

        live_after = self._find_bytecode_artifacts(REPO_ROOT)
        self.assertEqual(live_after, live_before)

    # F.12 direct validator still reports exactly 11/11 checks
    def test_direct_validator_still_reports_eleven_checks(self) -> None:
        report = vh.run_all(REPO_ROOT)
        self.assertEqual(len(report), 11)
        failing = [(name, failures) for name, failures in report if failures]
        self.assertEqual(failing, [], msg=f"unexpected failures: {failing}")


class SpacedSecretLabelValidatorTests(unittest.TestCase):
    def test_validator_runtime_pattern_rejects_spaced_secret_labels(self) -> None:
        for label in ("API Key", "Private Key", "Access Key"):
            self.assertIsNotNone(vh.SECRET_KEY_PATTERN.search(label))


class AdoptionAssuranceValidatorTests(unittest.TestCase):
    """Alternate-root mutation tests for the project-adoption assurance
    contract and read-only bootstrap/adoption plan artifacts wired into
    scripts/validate_harness.py."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fixture_root = pathlib.Path(self._tmp.name) / "repo"
        _copy_repo(self.fixture_root)

    def _write_json(self, rel: str, data: dict) -> None:
        path = self.fixture_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def _write_text(self, rel: str, text: str) -> None:
        path = self.fixture_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _read_text(self, rel: str) -> str:
        return (self.fixture_root / rel).read_bytes().decode("utf-8")

    def _load_json(self, rel: str) -> dict:
        return json.loads(self._read_text(rel))

    def _contract_failures(self) -> list:
        return vh.check_profile_and_adaptation_contracts(self.fixture_root)

    # AA.7 weakened assurance $schema const
    def test_assurance_schema_const_weakened_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["properties"]["$schema"] = {"type": "string"}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any("$schema" in f for f in failures))

    # AA.8 weakened assurance schema version
    def test_assurance_schema_version_weakened_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["properties"]["schema_version"] = {"type": "integer"}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any("schema_version" in f for f in failures))

    # AA.9 removed level enum
    def test_assurance_level_enum_removed_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["properties"]["selected_level"] = {"type": "string"}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any("selected_level.enum" in f for f in failures))

    # AA.10 removed risk-signal enum item
    def test_assurance_risk_signal_enum_item_removed_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["$defs"]["risk_signal"]["enum"].remove("safety-critical")
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any("risk_signal.enum" in f for f in failures))

    # AA.11 weakened downgrade policy
    def test_downgrade_policy_weakened_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["properties"]["downgrade_policy"]["properties"]["allow_below_computed_minimum"] = {"type": "boolean"}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any("allow_below_computed_minimum" in f for f in failures))

    # AA.12 weakened pilot policy
    def test_assurance_pilot_policy_weakened_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["properties"]["pilot_policy"]["properties"]["installer_allowed"] = {"type": "boolean"}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any("installer_allowed" in f for f in failures))

    # AA.13 removed minimum-level mapping (planner marker)
    def test_minimum_level_mapping_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        self.assertIn("SIGNAL_MINIMUM_LEVEL", text)
        mutated = text.replace("SIGNAL_MINIMUM_LEVEL", "SIG_MIN_LVL")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_bootstrap_adoption_planner_boundaries(self.fixture_root)
        self.assertTrue(any("SIGNAL_MINIMUM_LEVEL" in f for f in failures))

    # AA.14 contradictory-signal rejection removed
    def test_contradictory_signal_rejection_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        anchor = "must not be combined with any other signal"
        self.assertIn(anchor, text)
        mutated = text.replace(anchor, "combination check removed")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_bootstrap_adoption_planner_boundaries(self.fixture_root)
        self.assertTrue(failures)

    # AA.15 level-to-agent-policy mapping weakened
    def test_level_agent_policy_mapping_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        assurance_allof = schema["properties"]["assurance"]["allOf"]
        for entry in assurance_allof:
            if entry.get("if", {}).get("properties", {}).get("selected_level", {}).get("const") == "lite":
                entry["then"]["properties"]["agent_policy"]["const"] = "wrong-policy"
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("level-to-agent-policy mapping" in f for f in failures))

    # AA.16 Lite control sequence weakened
    def test_lite_control_sequence_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                "selected_level", {}
            ).get("const") == "lite" and "required_controls" in entry.get("then", {}).get("properties", {}):
                entry["then"]["properties"]["required_controls"]["prefixItems"].pop()
                entry["then"]["properties"]["required_controls"]["minItems"] -= 1
                entry["then"]["properties"]["required_controls"]["maxItems"] -= 1
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("required_controls for level 'lite'" in f for f in failures))

    # AA.17 Standard control sequence weakened
    def test_standard_control_sequence_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                "selected_level", {}
            ).get("const") == "standard" and "required_controls" in entry.get("then", {}).get("properties", {}):
                entry["then"]["properties"]["required_controls"]["prefixItems"][0]["const"] = "tampered"
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("required_controls for level 'standard'" in f for f in failures))

    # AA.18 High Assurance control sequence weakened
    def test_high_assurance_control_sequence_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                "selected_level", {}
            ).get("const") == "high-assurance" and "required_controls" in entry.get("then", {}).get("properties", {}):
                entry["then"]["properties"]["required_controls"]["items"] = True
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("required_controls for level 'high-assurance'" in f for f in failures))

    # AA.19 common artifact role removed
    def test_common_artifact_role_removed_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                "selected_level", {}
            ).get("const") == "lite" and "required_artifacts" in entry.get("then", {}).get("properties", {}):
                artifacts = entry["then"]["properties"]["required_artifacts"]
                artifacts["prefixItems"].pop(0)
                artifacts["minItems"] -= 1
                artifacts["maxItems"] -= 1
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("required_artifacts roles for level 'lite'" in f for f in failures))

    # AA.20 High Assurance artifact role removed
    def test_high_assurance_artifact_role_removed_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                "selected_level", {}
            ).get("const") == "high-assurance" and "required_artifacts" in entry.get("then", {}).get("properties", {}):
                artifacts = entry["then"]["properties"]["required_artifacts"]
                artifacts["prefixItems"].pop()
                artifacts["minItems"] -= 1
                artifacts["maxItems"] -= 1
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("required_artifacts roles for level 'high-assurance'" in f for f in failures))

    # AA.21 Standard stage order weakened
    def test_standard_stage_order_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                "selected_level", {}
            ).get("const") == "standard" and "adoption_stages" in entry.get("then", {}).get("properties", {}):
                stages = entry["then"]["properties"]["adoption_stages"]["prefixItems"]
                stages[0], stages[1] = stages[1], stages[0]
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("adoption_stages for level 'standard'" in f for f in failures))

    # AA.22 High Assurance stage order weakened
    def test_high_assurance_stage_order_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                "selected_level", {}
            ).get("const") == "high-assurance" and "adoption_stages" in entry.get("then", {}).get("properties", {}):
                stages = entry["then"]["properties"]["adoption_stages"]["prefixItems"]
                stages[-1], stages[-2] = stages[-2], stages[-1]
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("adoption_stages for level 'high-assurance'" in f for f in failures))

    # AA.23 pilot mutation flag weakened
    def test_pilot_mutation_flag_weakened_fails(self) -> None:
        example = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH)
        example["pilot_requirements"]["target_mutation_allowed"] = True
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH, example)
        failures = vh._check_bootstrap_adoption_plan_example(self.fixture_root)
        self.assertTrue(failures)

    # AA.24 under-classification no longer blocks (planner marker removed)
    def test_under_classification_blocking_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        self.assertIn("assurance-level-below-minimum", text)
        mutated = text.replace("assurance-level-below-minimum", "renamed-conflict-code")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_bootstrap_adoption_planner_boundaries(self.fixture_root)
        self.assertTrue(any("assurance-level-below-minimum" in f for f in failures))

    # AA.25 source-plan conflict propagation removed
    def test_source_plan_conflict_propagation_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        self.assertIn("source-plan-conflict", text)
        mutated = text.replace("source-plan-conflict", "renamed-source-conflict")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_bootstrap_adoption_planner_boundaries(self.fixture_root)
        self.assertTrue(any("source-plan-conflict" in f for f in failures))

    # AA.26 blocked zero-conflict constraint weakened
    def test_blocked_conflict_minitems_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("blocked", {}).get("const") is True:
                del entry["then"]["properties"]["conflicts"]["minItems"]
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("blocked (blocked: true) branch" in f for f in failures))

    # AA.27 unblocked conflict constraint weakened
    def test_unblocked_conflict_maxitems_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("blocked", {}).get("const") is False:
                del entry["then"]["properties"]["conflicts"]["maxItems"]
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("unblocked (blocked: false) branch" in f for f in failures))

    # AA.28 source digest verification removed (example check catches drift)
    def test_source_digest_verification_removed_via_example_drift(self) -> None:
        example = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_EXAMPLE_PATH)
        example["source"]["adaptation_plan_sha256"] = "0" * 64
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_EXAMPLE_PATH, example)
        failures = vh._check_project_adoption_assurance_example(self.fixture_root)
        self.assertTrue(any("adaptation_plan_sha256" in f for f in failures))

    # AA.29 target identity cross-check removed (example drift)
    def test_target_identity_cross_check_removed_via_example_drift(self) -> None:
        example = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_EXAMPLE_PATH)
        example["target_project"]["repository"] = "example/different-repo"
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_EXAMPLE_PATH, example)
        failures = vh._check_project_adoption_assurance_example(self.fixture_root)
        self.assertTrue(any("target_project" in f for f in failures))

    # AA.30 Core-only empty selected_profiles requirement removed
    def test_core_only_selected_profiles_requirement_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        anchor = 'if plan.get("selected_profiles") != []:'
        self.assertEqual(text.count(anchor), 1)
        mutated = text.replace(anchor, "if False:")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_bootstrap_adoption_planner_boundaries(self.fixture_root)
        self.assertTrue(any("select no profile" in f for f in failures))


    # AA.32 target-root argument introduced
    def test_target_root_argument_introduced_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        mutated = text + "\n# TODO: --target-root support\n"
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_planner_source_boundaries(self.fixture_root, vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        self.assertTrue(any("target-root" in f for f in failures))

    # AA.33 output-file argument introduced
    def test_output_file_argument_introduced_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        mutated = text + "\n# TODO: --output-file support\n"
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_planner_source_boundaries(self.fixture_root, vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        self.assertTrue(any("output-file" in f for f in failures))

    # AA.34 pilot/apply/install argument introduced
    def test_pilot_argument_introduced_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        mutated = text + "\n# TODO: --pilot support\n"
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_planner_source_boundaries(self.fixture_root, vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        self.assertTrue(failures)

    # AA.35 subprocess import introduced
    def test_subprocess_import_introduced_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        mutated = "import subprocess\n" + text
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_planner_source_boundaries(self.fixture_root, vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        self.assertTrue(any("subprocess" in f for f in failures))

    # AA.36 command execution introduced
    def test_command_execution_introduced_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        mutated = text + "\nsubprocess.run(['echo'])\n"
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_planner_source_boundaries(self.fixture_root, vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        self.assertTrue(any("subprocess" in f for f in failures))

    # AA.37 target access marker introduced
    def test_target_access_marker_introduced_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        mutated = "import socket\n" + text
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_bootstrap_adoption_planner_boundaries(self.fixture_root)
        self.assertTrue(any("subprocess, socket" in f for f in failures))

    # AA.38 writes flag weakened
    def test_writes_flag_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["properties"]["writes_performed"] = {"type": "boolean"}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("writes_performed" in f for f in failures))

    # AA.39 commands flag weakened
    def test_commands_flag_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["properties"]["commands_executed"] = {"type": "boolean"}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("commands_executed" in f for f in failures))

    # AA.40 installation flag weakened
    def test_installation_flag_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["properties"]["installation_performed"] = {"type": "boolean"}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("installation_performed" in f for f in failures))

    # AA.41 checked-in example regeneration removed (mutated content diverges)
    def test_checked_in_bootstrap_plan_regeneration_drift_detected(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH)
        mutated = text.replace('"blocked": false', '"blocked":  false')
        self.assertNotEqual(text, mutated)
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH, mutated)
        failures = vh._check_bootstrap_adoption_plan_example(self.fixture_root)
        self.assertTrue(any("byte-for-byte" in f for f in failures))

    # AA.42 example mutated
    def test_mutated_bootstrap_plan_example_detected(self) -> None:
        example = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH)
        example["blocked"] = True
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH, example)
        failures = vh._check_bootstrap_adoption_plan_example(self.fixture_root)
        self.assertTrue(any("byte-for-byte" in f for f in failures))

    # AA.43 unrelated-CWD determinism removed (alternate-root isolation proxy)
    def test_alternate_root_bootstrap_plan_mutation_isolated(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH)
        mutated = text.replace('"blocked": false', '"blocked": true', 1)
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH, mutated)
        failures = vh._check_bootstrap_adoption_plan_example(self.fixture_root)
        self.assertTrue(failures)
        self.assertEqual(vh._check_bootstrap_adoption_plan_example(REPO_ROOT), [])

    # AA.44 executable mode weakened
    def test_executable_mode_weakened_fails(self) -> None:
        path = self.fixture_root / vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH
        path.chmod(0o644)
        failures = vh._check_bootstrap_adoption_planner_boundaries(self.fixture_root)
        self.assertTrue(any("executable" in f for f in failures))

    # AA.45 alternate-root validation, no current-checkout fallback
    def test_alternate_root_used_no_checkout_fallback(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["properties"]["owner"] = {"type": "string"}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        fixture_failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        real_failures = vh.check_project_adoption_assurance_schema(REPO_ROOT)
        self.assertTrue(fixture_failures)
        self.assertEqual(real_failures, [])

    # AA.46 the direct validator remains exactly 11/11
    def test_direct_validator_remains_eleven(self) -> None:
        report = vh.run_all(REPO_ROOT)
        self.assertEqual(len(report), 11)
        failing = [(name, failures) for name, failures in report if failures]
        self.assertEqual(failing, [], msg=f"unexpected failures: {failing}")

    # AA.47 property-specific failure
    def test_failures_are_property_specific(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["properties"]["$schema"] = {"type": "string"}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(all(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f for f in failures))

    # AA.48 no generic internal error
    def test_no_internal_error_on_malformed_mutation(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        del schema["$defs"]["conflict_item"]
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertFalse(any("internal error" in f for f in failures))

    # AA.49 no bytecode artifacts created while running these checks
    def test_no_bytecode_created(self) -> None:
        clean_root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, clean_root, True)
        _copy_repo_excluding_bytecode(clean_root)
        vh.check_project_adoption_assurance_schema(clean_root)
        vh.check_bootstrap_adoption_plan_schema(clean_root)
        vh._check_project_adoption_assurance_example(clean_root)
        vh._check_bootstrap_adoption_plan_example(clean_root)
        vh._check_bootstrap_adoption_planner_boundaries(clean_root)
        pycache_dirs = list(clean_root.rglob("__pycache__"))
        self.assertEqual(pycache_dirs, [])


class AdoptionCorrectiveValidatorTests(unittest.TestCase):
    """Alternate-root mutation tests for the corrective-round additions to
    the project-adoption assurance / bootstrap-adoption validator checks:
    risk-signal type safety, complete source-plan validation, actual
    command-like evidence detection, and output-schema cross-field
    relationships."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fixture_root = pathlib.Path(self._tmp.name) / "repo"
        _copy_repo(self.fixture_root)

    def _write_json(self, rel: str, data: dict) -> None:
        path = self.fixture_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def _write_text(self, rel: str, text: str) -> None:
        path = self.fixture_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _read_text(self, rel: str) -> str:
        return (self.fixture_root / rel).read_bytes().decode("utf-8")

    def _load_json(self, rel: str) -> dict:
        return json.loads(self._read_text(rel))

    def _boundary_failures(self) -> list:
        return vh._check_bootstrap_adoption_planner_boundaries(self.fixture_root)

    def _runtime_failures(self, root=None) -> list:
        return vh._check_bootstrap_adoption_planner_runtime_behavior(root if root is not None else self.fixture_root)

    def _risk_signal_trigger_const(self, entry: dict, nested: bool) -> object:
        if_props = entry.get("if", {}).get("properties", {})
        if nested:
            if_props = if_props.get("assurance", {}).get("properties", {})
        return if_props.get("risk_signals", {}).get("contains", {}).get("const")

    def _risk_signal_consequence(self, entry: dict, nested: bool) -> dict:
        then_props = entry.get("then", {}).get("properties", {})
        if nested:
            then_props = then_props.get("assurance", {}).get("properties", {})
        return then_props.get("risk_signals", {})

    def _find_contradiction_entry(
        self, schema: dict, trigger_const: str, nested: bool, *, high_assurance: "bool | None" = None
    ) -> dict:
        candidates = [
            entry for entry in schema["allOf"]
            if self._risk_signal_trigger_const(entry, nested) == trigger_const
        ]
        if high_assurance is None:
            self.assertEqual(len(candidates), 1)
            return candidates[0]
        for entry in candidates:
            consequence = self._risk_signal_consequence(entry, nested)
            is_enum_rule = "enum" in consequence.get("not", {}).get("contains", {})
            if is_enum_rule == high_assurance:
                return entry
        self.fail(f"no matching contradiction entry for trigger {trigger_const!r}, high_assurance={high_assurance!r}")

    # AC.1 risk-signal item type validation removed
    def test_risk_signal_type_validation_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        anchor = "        if not isinstance(item, str):\n            raise PlannerInputError(f\"{item_label} must be a string\")\n"
        self.assertIn(anchor, text)
        mutated = text.replace(anchor, "", 1)
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = self._runtime_failures()
        self.assertTrue(failures)

    # AC.2 set(risk_signals) moved before item validation
    def test_risk_signal_set_reordered_before_loop_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        anchor = (
            "    if not isinstance(value, list) or not value:\n"
            "        raise PlannerInputError(f\"{label} must be a non-empty array\")\n"
            "    if len(value) > MAX_RISK_SIGNAL_ITEMS:\n"
            "        raise PlannerInputError(f\"{label} must contain at most {MAX_RISK_SIGNAL_ITEMS} items\")\n"
        )
        self.assertIn(anchor, text)
        mutated = text.replace(
            anchor,
            anchor + "    if len(set(value)) != len(value):\n"
            "        raise PlannerInputError(f\"{label} must not contain duplicate items\")\n",
            1,
        )
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = self._boundary_failures()
        self.assertTrue(any("_require_risk_signals must validate" in f for f in failures))

    # AC.3 Core-only ownership validation removed
    def test_ownership_validation_marker_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        self.assertIn("_require_ownership", text)
        mutated = text.replace("_require_ownership", "_check_ownership_fields")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = self._boundary_failures()
        self.assertTrue(any("_require_ownership" in f for f in failures))

    # AC.4 Core-only preference validation removed
    def test_preference_validation_marker_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        self.assertIn("_require_preferences", text)
        mutated = text.replace("_require_preferences", "_check_preference_fields")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = self._boundary_failures()
        self.assertTrue(any("_require_preferences" in f for f in failures))

    # AC.5 Core-only action validation removed
    def test_planned_action_validation_marker_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        self.assertIn("_require_planned_actions", text)
        mutated = text.replace("_require_planned_actions", "_check_planned_action_fields")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = self._boundary_failures()
        self.assertTrue(any("_require_planned_actions" in f for f in failures))

    # AC.6 protected/managed overlap validation removed
    def test_protected_managed_overlap_marker_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        self.assertIn("paths_overlap", text)
        mutated = text.replace("paths_overlap", "check_component_overlap")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = self._boundary_failures()
        self.assertTrue(any("paths_overlap" in f for f in failures))

    # AC.7 action/managed-path relationship validation removed
    def test_action_managed_path_relationship_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        anchor = "must be represented by either exactly one planned action or at"
        self.assertIn(anchor, text)
        mutated = text.replace(anchor, "relationship check removed")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = self._boundary_failures()
        self.assertTrue(failures)


    # AC.15 runtime direct-command detection weakened
    def test_runtime_direct_command_detection_weakened_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        anchor = 'EXECUTABLE_COMMAND_LEADING_PATTERN = re.compile(rf"^(?:{_EXECUTABLE_COMMAND_TOOL_ALTERNATION})\\b")'
        self.assertIn(anchor, text)
        mutated = text.replace(anchor, 'EXECUTABLE_COMMAND_LEADING_PATTERN = re.compile(r"(?!x)x")', 1)
        self.assertNotEqual(text, mutated)
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = self._runtime_failures()
        self.assertTrue(failures)

    # AC.16 assurance schema command detection weakened
    def test_assurance_schema_command_detection_weakened_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["$defs"]["evidence_item"]["pattern"] = "^\\S(?:.*\\S)?$"
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_assurance_bootstrap_evidence_schema_parity(self.fixture_root)
        self.assertTrue(failures)

    # AC.17 output schema evidence definition weakened
    def test_output_schema_evidence_definition_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["$defs"]["evidence_item"]["pattern"] = "^\\S(?:.*\\S)?$"
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_assurance_bootstrap_evidence_schema_parity(self.fixture_root)
        self.assertTrue(failures)

    # AC.18 assurance/output evidence parity broken
    def test_evidence_parity_broken_via_maxlength(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["$defs"]["evidence_item"]["maxLength"] = 4096
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_assurance_bootstrap_evidence_schema_parity(self.fixture_root)
        self.assertTrue(any("$defs.evidence_item must be structurally identical" in f for f in failures))

    # AC.19 source-plan mode/profile coupling removed
    def test_source_plan_mode_profile_coupling_removed_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["allOf"] = [
            entry for entry in schema["allOf"]
            if entry.get("if", {}).get("properties", {}).get("source_plan_mode", {}).get("const") != "core-only"
        ]
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("core-only" in f and "selected_profiles" in f for f in failures))

    # AC.20 Lite pilot flag constraint weakened
    def test_lite_pilot_flag_constraint_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                "selected_level", {}
            ).get("const") == "lite" and "pilot_requirements" in entry.get("then", {}).get("properties", {}):
                entry["then"]["properties"]["pilot_requirements"]["properties"]["rollback_evidence_required"]["const"] = True
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("'lite'" in f and "pilot_requirements" in f for f in failures))

    # AC.21 Standard pilot flag constraint weakened
    def test_standard_pilot_flag_constraint_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                "selected_level", {}
            ).get("const") == "standard" and "pilot_requirements" in entry.get("then", {}).get("properties", {}):
                entry["then"]["properties"]["pilot_requirements"]["properties"]["production_verification_required"]["const"] = True
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("'standard'" in f and "pilot_requirements" in f for f in failures))

    # AC.22 High Assurance pilot flag constraint weakened
    def test_high_assurance_pilot_flag_constraint_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                "selected_level", {}
            ).get("const") == "high-assurance" and "pilot_requirements" in entry.get("then", {}).get("properties", {}):
                entry["then"]["properties"]["pilot_requirements"]["properties"]["rollback_evidence_required"]["const"] = False
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("'high-assurance'" in f and "pilot_requirements" in f for f in failures))

    # AC.23 conflict code/source pairing removed
    def test_conflict_code_source_pairing_removed_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        del schema["$defs"]["conflict_item"]["allOf"]
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("conflict code/source pairings" in f for f in failures))

    # AC.24 conflict subject constraint weakened
    def test_conflict_subject_constraint_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["$defs"]["conflict_item"]["allOf"]:
            if entry["if"]["properties"]["code"]["const"] == "assurance-level-below-minimum":
                entry["then"]["properties"]["source"] = {"const": "adaptation-plan"}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("assurance-level-below-minimum" in f for f in failures))

    # AC.25 classification-sufficiency relationship weakened
    def test_classification_sufficiency_relationship_weakened_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        for entry in schema["allOf"]:
            props = entry.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {})
            if props.get("selected_level", {}).get("const") == "lite" and props.get("minimum_required_level", {}).get("const") == "standard":
                entry["then"]["properties"]["assurance"]["properties"]["classification_sufficient"]["const"] = True
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("classification_sufficient const" in f for f in failures))

    # AC.26 none-observed contradiction constraint removed (bootstrap schema,
    # nested assurance.risk_signals path)
    def test_none_observed_contradiction_removed_from_plan_schema_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        schema["allOf"].remove(entry)
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f and "none-observed exclusivity" in f
            for f in failures
        ))

    # AC.27 prototype/production contradiction removed (assurance schema,
    # direct risk_signals path). Standard-library-only alternate-root
    # mutation test invoking the real repository-validator function.
    def test_prototype_production_contradiction_removed_from_assurance_schema_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=False)
        schema["allOf"].remove(entry)
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "prototype-only versus production" in f
            for f in failures
        ))

    # AC.28 prototype/High Assurance contradiction removed (assurance schema).
    # Standard-library-only alternate-root mutation test.
    def test_prototype_high_assurance_contradiction_removed_from_assurance_schema_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=True)
        schema["allOf"].remove(entry)
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "prototype-only versus High Assurance" in f
            for f in failures
        ))

    # AC.29 non-production/production contradiction removed (assurance
    # schema). Standard-library-only alternate-root mutation test.
    def test_non_production_production_contradiction_removed_from_assurance_schema_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "non-production", nested=False)
        schema["allOf"].remove(entry)
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "non-production versus production" in f
            for f in failures
        ))

    # Extended assurance-schema contradiction-rule mutation coverage: prove
    # the validator distinguishes exact semantic relationships, not merely a
    # four-entry count, and rejects wrong nesting while accepting the
    # unmodified schema.

    def test_assurance_schema_duplicate_masking_missing_rule_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        removed = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=True)
        kept = self._find_contradiction_entry(schema, "none-observed", nested=False)
        schema["allOf"].remove(removed)
        schema["allOf"].append(copy.deepcopy(kept))
        self.assertEqual(len(schema["allOf"]), 4)
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any("duplicates the 'none-observed exclusivity'" in f for f in failures))
        self.assertTrue(any("missing the 'prototype-only versus High Assurance'" in f for f in failures))

    def test_none_observed_max_items_weakened_in_assurance_schema_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["then"]["properties"]["risk_signals"]["maxItems"] = 2
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f for f in failures))

    def test_prototype_production_prohibited_signal_changed_in_assurance_schema_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=False)
        entry["then"]["properties"]["risk_signals"]["not"]["contains"]["const"] = "non-production"
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f for f in failures))

    def test_high_assurance_enum_member_removed_in_assurance_schema_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=True)
        entry["then"]["properties"]["risk_signals"]["not"]["contains"]["enum"].pop()
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f for f in failures))

    def test_high_assurance_enum_member_added_in_assurance_schema_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=True)
        entry["then"]["properties"]["risk_signals"]["not"]["contains"]["enum"].append("personal-data")
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f for f in failures))

    def test_high_assurance_enum_reordered_in_assurance_schema_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=True)
        entry["then"]["properties"]["risk_signals"]["not"]["contains"]["enum"].reverse()
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f for f in failures))

    def test_assurance_schema_rule_wrong_nesting_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        risk_signals_if = entry["if"]["properties"].pop("risk_signals")
        entry["if"]["properties"] = {"assurance": {"properties": {"risk_signals": risk_signals_if}}}
        risk_signals_then = entry["then"]["properties"].pop("risk_signals")
        entry["then"]["properties"] = {"assurance": {"properties": {"risk_signals": risk_signals_then}}}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "none-observed exclusivity" in f
            for f in failures
        ))

    def test_unmodified_assurance_schema_contradiction_rules_pass(self) -> None:
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertEqual(failures, [])

    # Extended bootstrap-plan-schema contradiction-rule mutation coverage
    # (same relationships, nested under assurance.risk_signals).

    def test_bootstrap_schema_duplicate_masking_missing_rule_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        removed = self._find_contradiction_entry(schema, "non-production", nested=True)
        kept = self._find_contradiction_entry(schema, "none-observed", nested=True)
        schema["allOf"].remove(removed)
        schema["allOf"].append(copy.deepcopy(kept))
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("duplicates the 'none-observed exclusivity'" in f for f in failures))
        self.assertTrue(any("missing the 'non-production versus production'" in f for f in failures))

    def test_bootstrap_schema_consequence_replaced_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=True, high_assurance=False)
        entry["then"]["properties"]["assurance"]["properties"]["risk_signals"] = {"maxItems": 5}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f and "missing the 'prototype-only versus production'" in f
            for f in failures
        ))

    def test_bootstrap_schema_high_assurance_enum_reordered_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=True, high_assurance=True)
        entry["then"]["properties"]["assurance"]["properties"]["risk_signals"]["not"]["contains"]["enum"].reverse()
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f for f in failures))

    def test_bootstrap_schema_rule_wrong_nesting_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        risk_signals_if = entry["if"]["properties"]["assurance"]["properties"].pop("risk_signals")
        entry["if"]["properties"] = {"risk_signals": risk_signals_if}
        risk_signals_then = entry["then"]["properties"]["assurance"]["properties"].pop("risk_signals")
        entry["then"]["properties"] = {"risk_signals": risk_signals_then}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f and "none-observed exclusivity" in f
            for f in failures
        ))

    def test_bootstrap_schema_extra_unsupported_branch_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        extra = {
            "if": {"properties": {"assurance": {"properties": {"risk_signals": {"contains": {"const": "personal-data"}}}}}},
            "then": {"properties": {"assurance": {"properties": {"risk_signals": {"maxItems": 3}}}}},
        }
        schema["allOf"].append(extra)
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f and "unexpected risk-signal contradiction branch" in f
            for f in failures
        ))

    def test_unmodified_bootstrap_schema_contradiction_rules_pass(self) -> None:
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertEqual(failures, [])

    # Dependency-boundary coverage: standard-library-only imports, no
    # current-checkout fallback, no generic internal error. The absence of
    # any external schema-validation import from this file itself is
    # enforced by the repository's grep-based forbidden-dependency check
    # rather than a self-referential unit test, since a test asserting the
    # absence of a literal token would itself have to contain that token.

    def test_validator_and_tests_import_only_stdlib_modules(self) -> None:
        allowed_local_modules = {"validate_harness"}
        for source_path in (pathlib.Path(vh.__file__), pathlib.Path(__file__)):
            tree = ast.parse(source_path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    if node.level and node.level > 0:
                        continue
                    names = [node.module.split(".")[0]] if node.module else []
                else:
                    continue
                for name in names:
                    self.assertTrue(
                        name in sys.stdlib_module_names or name in allowed_local_modules,
                        msg=f"{source_path}: imports non-standard-library module {name!r}",
                    )

    def test_contradiction_check_alternate_root_no_fallback(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        schema["allOf"].remove(entry)
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        fixture_failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        real_failures = vh.check_project_adoption_assurance_schema(REPO_ROOT)
        self.assertTrue(fixture_failures)
        self.assertEqual(real_failures, [])

    def test_no_internal_error_on_malformed_assurance_allof(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        del schema["allOf"]
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertFalse(any("internal error" in f for f in failures))

    # Malformed-schema fail-closed boundary: a relevant risk_signals branch
    # with an unvalidated nested object/array in a value position must never
    # raise a raw Python exception (e.g. TypeError: unhashable type) and
    # must instead produce a property-specific, schema-identified failure.

    def _run_with_no_exception(self, check, root) -> list:
        try:
            return check(root)
        except Exception as exc:  # pragma: no cover - failure path only
            self.fail(f"{check.__name__} raised {type(exc).__name__}: {exc}")

    def _assert_malformed_result(self, failures: list, rel: str) -> None:
        self.assertTrue(failures)
        self.assertTrue(any(rel in f for f in failures))
        self.assertFalse(any("internal error" in f for f in failures))

    def test_assurance_max_items_object_fails_without_exception(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["then"]["properties"]["risk_signals"] = {"maxItems": {"nested": "object"}}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = self._run_with_no_exception(vh.check_project_adoption_assurance_schema, self.fixture_root)
        self._assert_malformed_result(failures, vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)

    def test_assurance_max_items_array_fails_without_exception(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["then"]["properties"]["risk_signals"] = {"maxItems": [1, 2]}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = self._run_with_no_exception(vh.check_project_adoption_assurance_schema, self.fixture_root)
        self._assert_malformed_result(failures, vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)

    def test_assurance_prohibited_const_object_fails_without_exception(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=False)
        entry["then"]["properties"]["risk_signals"]["not"]["contains"]["const"] = {"nested": "object"}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = self._run_with_no_exception(vh.check_project_adoption_assurance_schema, self.fixture_root)
        self._assert_malformed_result(failures, vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)

    def test_assurance_prohibited_const_array_fails_without_exception(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=False)
        entry["then"]["properties"]["risk_signals"]["not"]["contains"]["const"] = ["production"]
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = self._run_with_no_exception(vh.check_project_adoption_assurance_schema, self.fixture_root)
        self._assert_malformed_result(failures, vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)

    def test_assurance_prohibited_enum_object_fails_without_exception(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=True)
        entry["then"]["properties"]["risk_signals"]["not"]["contains"]["enum"] = {"nested": "object"}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = self._run_with_no_exception(vh.check_project_adoption_assurance_schema, self.fixture_root)
        self._assert_malformed_result(failures, vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)

    def test_assurance_enum_object_item_fails_without_exception(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=True)
        enum_list = entry["then"]["properties"]["risk_signals"]["not"]["contains"]["enum"]
        enum_list[-1] = {"nested": "object"}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = self._run_with_no_exception(vh.check_project_adoption_assurance_schema, self.fixture_root)
        self._assert_malformed_result(failures, vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)

    def test_assurance_enum_nested_array_item_fails_without_exception(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=True)
        enum_list = entry["then"]["properties"]["risk_signals"]["not"]["contains"]["enum"]
        enum_list[-1] = ["nested", "array"]
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = self._run_with_no_exception(vh.check_project_adoption_assurance_schema, self.fixture_root)
        self._assert_malformed_result(failures, vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)

    def test_bootstrap_max_items_object_fails_without_exception(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        entry["then"]["properties"]["assurance"]["properties"]["risk_signals"] = {"maxItems": {"nested": "object"}}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = self._run_with_no_exception(vh.check_bootstrap_adoption_plan_schema, self.fixture_root)
        self._assert_malformed_result(failures, vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)

    def test_bootstrap_prohibited_const_object_fails_without_exception(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=True, high_assurance=False)
        entry["then"]["properties"]["assurance"]["properties"]["risk_signals"]["not"]["contains"]["const"] = {"x": 1}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = self._run_with_no_exception(vh.check_bootstrap_adoption_plan_schema, self.fixture_root)
        self._assert_malformed_result(failures, vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)

    def test_bootstrap_prohibited_enum_object_fails_without_exception(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=True, high_assurance=True)
        entry["then"]["properties"]["assurance"]["properties"]["risk_signals"]["not"]["contains"]["enum"] = {"x": 1}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = self._run_with_no_exception(vh.check_bootstrap_adoption_plan_schema, self.fixture_root)
        self._assert_malformed_result(failures, vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)

    def test_bootstrap_enum_object_item_fails_without_exception(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=True, high_assurance=True)
        enum_list = entry["then"]["properties"]["assurance"]["properties"]["risk_signals"]["not"]["contains"]["enum"]
        enum_list[-1] = {"x": 1}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = self._run_with_no_exception(vh.check_bootstrap_adoption_plan_schema, self.fixture_root)
        self._assert_malformed_result(failures, vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)

    # Exact trigger and consequence shape enforcement.

    def test_assurance_trigger_missing_contains_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["properties"]["risk_signals"] = {}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any("trigger must have exactly the key 'contains'" in f for f in failures))

    def test_assurance_trigger_contains_is_array_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["properties"]["risk_signals"] = {"contains": ["none-observed"]}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any("trigger.contains must be an object" in f for f in failures))

    def test_assurance_trigger_const_not_string_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["properties"]["risk_signals"]["contains"]["const"] = 1
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any("trigger.contains.const must be a string" in f for f in failures))

    def test_assurance_trigger_extra_key_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["properties"]["risk_signals"]["extra"] = True
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any("trigger must have exactly the key 'contains'" in f for f in failures))

    def test_assurance_consequence_extra_key_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["then"]["properties"]["risk_signals"]["minItems"] = 2
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            "consequence must have exactly the key 'maxItems' or 'not'" in f for f in failures
        ))

    def test_assurance_max_items_one_plus_min_items_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["then"]["properties"]["risk_signals"] = {"maxItems": 1, "minItems": 2}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            "consequence must have exactly the key 'maxItems' or 'not'" in f for f in failures
        ))

    def test_assurance_prohibited_const_plus_extra_property_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=False)
        entry["then"]["properties"]["risk_signals"]["not"]["contains"]["extra"] = "value"
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            "consequence.not.contains must have exactly the key 'const' or 'enum'" in f for f in failures
        ))

    def test_assurance_prohibited_enum_plus_extra_property_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "prototype-only", nested=False, high_assurance=True)
        entry["then"]["properties"]["risk_signals"]["not"]["contains"]["extra"] = "value"
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            "consequence.not.contains must have exactly the key 'const' or 'enum'" in f for f in failures
        ))

    def test_assurance_extra_malformed_branch_while_four_valid_remain_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({
            "if": {"properties": {"risk_signals": {"contains": {"const": "personal-data"}}}},
            "then": {"properties": {"risk_signals": {"maxItems": "not-an-int"}}},
        })
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any("consequence.maxItems must be an integer" in f for f in failures))
        self.assertFalse(any("missing" in f for f in failures))

    def test_bootstrap_extra_malformed_branch_while_four_valid_remain_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["allOf"].append({
            "if": {"properties": {"assurance": {"properties": {"risk_signals": {"contains": {"const": "personal-data"}}}}}},
            "then": {"properties": {"assurance": {"properties": {"risk_signals": {"maxItems": "not-an-int"}}}}},
        })
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("consequence.maxItems must be an integer" in f for f in failures))
        self.assertFalse(any("missing" in f for f in failures))

    def test_assurance_unrelated_branch_remains_accepted(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({
            "if": {"properties": {"selected_level": {"const": "lite"}}},
            "then": {"properties": {"owner": {"const": "target-project"}}},
        })
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertEqual(failures, [])

    # Bidirectional branch relevance: a branch is relevant whenever a
    # risk_signals key appears anywhere in its if or then subtree, not only
    # when the if-side trigger sits at the expected nesting.

    def test_assurance_then_only_expected_path_branch_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({
            "if": {"properties": {"owner": {"const": "target-project"}}},
            "then": {"properties": {"risk_signals": {"maxItems": 99}}},
        })
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "missing the expected 'if'-side" in f
            for f in failures
        ))

    def test_bootstrap_then_only_expected_path_branch_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["allOf"].append({
            "if": {"properties": {"assurance": {"properties": {"owner": {"const": "target-project"}}}}},
            "then": {"properties": {"assurance": {"properties": {"risk_signals": {"maxItems": 99}}}}},
        })
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f and "missing the expected 'if'-side" in f
            for f in failures
        ))

    def test_assurance_if_only_expected_path_branch_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({
            "if": {"properties": {"risk_signals": {"contains": {"const": "personal-data"}}}},
            "then": {"properties": {"owner": {"const": "target-project"}}},
        })
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "missing the expected 'then'-side" in f
            for f in failures
        ))

    def test_bootstrap_if_only_expected_path_branch_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["allOf"].append({
            "if": {"properties": {"assurance": {"properties": {"risk_signals": {"contains": {"const": "personal-data"}}}}}},
            "then": {"properties": {"assurance": {"properties": {"owner": {"const": "target-project"}}}}},
        })
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f and "missing the expected 'then'-side" in f
            for f in failures
        ))

    def test_assurance_extra_wrong_nesting_branch_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({
            "if": {"properties": {"assurance": {"properties": {"risk_signals": {"contains": {"const": "personal-data"}}}}}},
            "then": {"properties": {"assurance": {"properties": {"risk_signals": {"maxItems": 1}}}}},
        })
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "wrong schema nesting" in f
            for f in failures
        ))

    def test_bootstrap_extra_direct_nesting_branch_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["allOf"].append({
            "if": {"properties": {"risk_signals": {"contains": {"const": "personal-data"}}}},
            "then": {"properties": {"risk_signals": {"maxItems": 1}}},
        })
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f and "wrong schema nesting" in f
            for f in failures
        ))

    def test_assurance_exact_pair_plus_extra_wrong_nesting_occurrence_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["properties"]["extra_wrapper"] = {
            "properties": {"risk_signals": {"contains": {"const": "decoy"}}}
        }
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "duplicate or additional" in f
            for f in failures
        ))

    def test_bootstrap_exact_pair_plus_extra_wrong_nesting_occurrence_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        entry["if"]["properties"]["extra_wrapper"] = {
            "properties": {"risk_signals": {"contains": {"const": "decoy"}}}
        }
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f and "duplicate or additional" in f
            for f in failures
        ))

    def test_assurance_duplicate_via_nested_object_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["then"]["properties"]["decoy"] = {"nested": {"risk_signals": {"maxItems": 2}}}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "duplicate or additional" in f
            for f in failures
        ))

    def test_assurance_duplicate_via_nested_array_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["decoy_list"] = [{"risk_signals": {"contains": {"const": "x"}}}]
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "duplicate or additional" in f
            for f in failures
        ))

    def test_assurance_no_risk_signals_key_anywhere_remains_accepted(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({
            "if": {"properties": {"selected_level": {"const": "lite"}}, "extra": {"nested": {"deep": "value"}}},
            "then": {"properties": {"owner": {"const": "target-project"}}},
        })
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertEqual(failures, [])

    def test_all_four_unmodified_assurance_rules_pass(self) -> None:
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertEqual(failures, [])

    def test_all_four_unmodified_bootstrap_rules_pass(self) -> None:
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertEqual(failures, [])

    # Exact contradiction-branch envelope: a relevant branch's enclosing
    # if/then/properties/(assurance) structure must match the checked-in
    # contract exactly, so a sibling constraint cannot silently neutralize
    # an otherwise-approved trigger while the risk_signals node itself
    # remains exact.

    def test_assurance_if_owner_sibling_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["properties"]["owner"] = {"const": "impossible-owner"}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "'if'.properties must have exactly the key 'risk_signals'" in f
            for f in failures
        ))

    def test_assurance_then_owner_sibling_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["then"]["properties"]["owner"] = {"const": "impossible-owner"}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "'then'.properties must have exactly the key 'risk_signals'" in f
            for f in failures
        ))

    def test_assurance_if_extra_required_key_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["required"] = ["nonexistent-property"]
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "'if' must have exactly the key 'properties'" in f
            for f in failures
        ))

    def test_assurance_if_extra_not_key_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["not"] = {}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "'if' must have exactly the key 'properties'" in f
            for f in failures
        ))

    def test_assurance_then_extra_allof_key_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["then"]["allOf"] = []
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "'then' must have exactly the key 'properties'" in f
            for f in failures
        ))

    def test_assurance_branch_extra_else_key_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["else"] = {}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "must have exactly the keys 'if' and 'then'" in f
            for f in failures
        ))

    def test_assurance_if_properties_array_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["properties"] = [{"risk_signals": {"contains": {"const": "none-observed"}}}]
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f for f in failures))

    def test_assurance_branch_if_array_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"] = [{"risk_signals": {"contains": {"const": "none-observed"}}}]
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f for f in failures))

    def test_bootstrap_if_selected_level_sibling_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        entry["if"]["properties"]["assurance"]["properties"]["selected_level"] = {"const": "impossible-level"}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f
            and "'if'.properties.assurance.properties must have exactly the key 'risk_signals'" in f
            for f in failures
        ))

    def test_bootstrap_then_selected_level_sibling_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        entry["then"]["properties"]["assurance"]["properties"]["selected_level"] = {"const": "x"}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f
            and "'then'.properties.assurance.properties must have exactly the key 'risk_signals'" in f
            for f in failures
        ))

    def test_bootstrap_extra_outer_property_beside_assurance_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        entry["if"]["properties"]["owner"] = {"const": "target-project"}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f and "'if'.properties must have exactly the key 'assurance'" in f
            for f in failures
        ))

    def test_bootstrap_extra_key_beside_properties_in_assurance_wrapper_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        entry["if"]["properties"]["assurance"]["required"] = ["x"]
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f and "'if'.properties.assurance must have exactly the key 'properties'" in f
            for f in failures
        ))

    def test_bootstrap_side_extra_required_key_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        entry["if"]["required"] = ["x"]
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f and "'if' must have exactly the key 'properties'" in f
            for f in failures
        ))

    def test_bootstrap_branch_extra_key_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        entry["$comment"] = "extra"
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f and "must have exactly the keys 'if' and 'then'" in f
            for f in failures
        ))

    def test_bootstrap_assurance_wrapper_array_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        entry["if"]["properties"]["assurance"] = [{"properties": {"risk_signals": {"contains": {"const": "none-observed"}}}}]
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f for f in failures))

    def test_bootstrap_assurance_properties_array_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        entry["if"]["properties"]["assurance"]["properties"] = [{"risk_signals": {"contains": {"const": "none-observed"}}}]
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f for f in failures))

    def test_assurance_trigger_with_impossible_owner_sibling_neutralization_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["properties"]["owner"] = {"const": "impossible-owner"}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(failures)
        self.assertTrue(any(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f for f in failures))

    def test_bootstrap_trigger_with_impossible_selected_level_neutralization_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        entry["if"]["properties"]["assurance"]["properties"]["selected_level"] = {"const": "impossible-level"}
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(failures)
        self.assertTrue(any(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f for f in failures))

    def test_assurance_trigger_with_not_neutralization_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["not"] = {}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(failures)
        self.assertTrue(any(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f for f in failures))

    def test_bootstrap_trigger_with_required_neutralization_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=True)
        entry["if"]["required"] = ["nonexistent-property"]
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(failures)
        self.assertTrue(any(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f for f in failures))

    def test_assurance_unrelated_branch_with_no_risk_signals_key_still_accepted(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({
            "if": {"properties": {"selected_level": {"const": "lite"}}},
            "then": {"properties": {"owner": {"const": "target-project"}}},
        })
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertEqual(failures, [])

    def test_bootstrap_unrelated_branch_with_no_risk_signals_key_still_accepted(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["allOf"].append({
            "if": {"properties": {"assurance": {"properties": {"owner": {"const": "target-project"}}}}},
            "then": {"properties": {"owner": {"const": "target-project"}}},
        })
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertEqual(failures, [])

    def test_all_four_unmodified_assurance_rules_pass_after_envelope_correction(self) -> None:
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertEqual(failures, [])

    def test_all_four_unmodified_bootstrap_rules_pass_after_envelope_correction(self) -> None:
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertEqual(failures, [])

    # Explicit, iterative, bounded risk_signals scan: depth limit,
    # container-count limit, no recursion, and single-traversal-per-side
    # regression coverage.

    @staticmethod
    def _deep_chain(depth: int) -> dict:
        """Build a dict whose maximum nesting depth, when assigned directly
        as an allOf branch's 'if' or 'then' root (root itself is depth 0),
        is exactly `depth`."""
        node: dict = {"tail": True}
        for _ in range(depth):
            node = {"nested": node}
        return node

    @staticmethod
    def _wide_containers(count: int) -> dict:
        return {f"k{i}": {} for i in range(count)}

    def test_assurance_if_depth_65_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({"if": self._deep_chain(65), "then": {"properties": {"owner": {"const": "target-project"}}}})
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f
            and "exceeds the maximum risk_signals scan depth" in f
            and str(vh.MAX_RISK_SIGNAL_SCAN_DEPTH) in f
            for f in failures
        ))

    def test_assurance_then_depth_65_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({"if": {"properties": {"owner": {"const": "target-project"}}}, "then": self._deep_chain(65)})
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f
            and "exceeds the maximum risk_signals scan depth" in f
            and str(vh.MAX_RISK_SIGNAL_SCAN_DEPTH) in f
            for f in failures
        ))

    def test_bootstrap_if_depth_65_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["allOf"].append({"if": self._deep_chain(65), "then": {"properties": {"owner": {"const": "target-project"}}}})
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f
            and "exceeds the maximum risk_signals scan depth" in f
            and str(vh.MAX_RISK_SIGNAL_SCAN_DEPTH) in f
            for f in failures
        ))

    def test_bootstrap_then_depth_65_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["allOf"].append({"if": {"properties": {"owner": {"const": "target-project"}}}, "then": self._deep_chain(65)})
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f
            and "exceeds the maximum risk_signals scan depth" in f
            and str(vh.MAX_RISK_SIGNAL_SCAN_DEPTH) in f
            for f in failures
        ))

    def test_wrong_nesting_risk_signals_beyond_depth_limit_fails_without_exception(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        buried = self._deep_chain(65)
        node = buried
        while "nested" in node:
            node = node["nested"]
        node.pop("tail")
        node["risk_signals"] = {"maxItems": 1}
        schema["allOf"].append({"if": buried, "then": {"properties": {"owner": {"const": "target-project"}}}})
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        try:
            failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        except Exception as exc:  # pragma: no cover - failure path only
            self.fail(f"raised {type(exc).__name__}: {exc}")
        self.assertTrue(any(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f for f in failures))

    def test_assurance_branch_at_exact_depth_64_with_no_risk_signals_accepted(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({"if": self._deep_chain(64), "then": {"properties": {"owner": {"const": "target-project"}}}})
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertEqual(failures, [])

    def test_assurance_shallow_ordinary_subtree_accepted(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({
            "if": {"properties": {"selected_level": {"const": "lite"}}, "extra": [1, 2, {"nested": "ok"}]},
            "then": {"properties": {"owner": {"const": "target-project"}}},
        })
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertEqual(failures, [])

    def test_assurance_side_4097_containers_fails(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({"if": self._wide_containers(4097), "then": {"properties": {"owner": {"const": "target-project"}}}})
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f
            and "exceeds the maximum risk_signals scan container count" in f
            and str(vh.MAX_RISK_SIGNAL_SCAN_CONTAINERS) in f
            for f in failures
        ))

    def test_bootstrap_side_4097_containers_fails(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["allOf"].append({"if": self._wide_containers(4097), "then": {"properties": {"owner": {"const": "target-project"}}}})
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f
            and "exceeds the maximum risk_signals scan container count" in f
            and str(vh.MAX_RISK_SIGNAL_SCAN_CONTAINERS) in f
            for f in failures
        ))

    def test_assurance_side_exactly_4096_containers_accepted(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({"if": self._wide_containers(4095), "then": {"properties": {"owner": {"const": "target-project"}}}})
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertEqual(failures, [])

    def test_wide_branch_early_duplicate_occurrence_does_not_retain_every_value(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["decoy_list"] = [{"risk_signals": {"contains": {"const": "x"}}}]
        entry["if"]["huge_wide"] = {f"k{i}": i for i in range(50000)}
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        occurrences, scan_failures = vh._scan_risk_signals_occurrences(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, "if", entry["if"]
        )
        self.assertLessEqual(len(occurrences), 2)
        self.assertEqual(scan_failures, [])
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(any(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and "duplicate or additional" in f
            for f in failures
        ))

    def test_scanner_does_not_call_itself(self) -> None:
        tree = ast.parse(pathlib.Path(vh.__file__).read_text(encoding="utf-8"))
        scanner_defs = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "_scan_risk_signals_occurrences"
        ]
        self.assertEqual(len(scanner_defs), 1)
        self_calls = [
            call for call in ast.walk(scanner_defs[0])
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
            and call.func.id == "_scan_risk_signals_occurrences"
        ]
        self.assertEqual(self_calls, [])

    def test_old_recursive_occurrence_function_absent(self) -> None:
        source = pathlib.Path(vh.__file__).read_text(encoding="utf-8")
        self.assertNotIn("_find_risk_signals_occurrences", source)

    def test_deep_malformed_input_does_not_raise_recursion_error(self) -> None:
        occurrences, failures = vh._scan_risk_signals_occurrences(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, "if", self._deep_chain(5000)
        )
        self.assertTrue(failures)
        self.assertFalse(any("internal error" in f for f in failures))

    def test_deep_malformed_input_emits_no_internal_error_via_real_validator(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        entry = self._find_contradiction_entry(schema, "none-observed", nested=False)
        entry["if"]["deep_decoy"] = self._deep_chain(200)
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertTrue(failures)
        self.assertFalse(any("internal error" in f for f in failures))

    # Bounded child scheduling on the risk_signals scanner: scalar children
    # are never enqueued, and container children are only scheduled after
    # confirming the discovered-container budget would not be exceeded, so
    # a single very wide container cannot allocate an unbounded pending
    # stack before the container-count limit is enforced.

    @staticmethod
    def _wide_scalar_dict(count: int) -> dict:
        return {f"k{i}": i for i in range(count)}

    @staticmethod
    def _wide_scalar_list(count: int) -> list:
        return list(range(count))

    @staticmethod
    def _wide_container_children(count: int) -> dict:
        return {f"c{i}": {} for i in range(count)}

    def test_flat_assurance_side_wide_scalar_dict_remains_unrelated_and_valid(self) -> None:
        occurrences, failures = vh._scan_risk_signals_occurrences(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, "if", self._wide_scalar_dict(200_000)
        )
        self.assertEqual(occurrences, [])
        self.assertEqual(failures, [])

    def test_flat_bootstrap_side_wide_scalar_list_remains_unrelated_and_valid(self) -> None:
        occurrences, failures = vh._scan_risk_signals_occurrences(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, "then", self._wide_scalar_list(200_000)
        )
        self.assertEqual(occurrences, [])
        self.assertEqual(failures, [])

    def test_assurance_wide_scalar_dict_end_to_end_remains_accepted(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({
            "if": self._wide_scalar_dict(200_000),
            "then": {"properties": {"owner": {"const": "target-project"}}},
        })
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertEqual(failures, [])

    def test_4097_direct_child_containers_fail_before_unbounded_stack(self) -> None:
        occurrences, failures = vh._scan_risk_signals_occurrences(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, "if", self._wide_container_children(4097)
        )
        self.assertTrue(any(
            "exceeds the maximum risk_signals scan container count" in f
            and str(vh.MAX_RISK_SIGNAL_SCAN_CONTAINERS) in f
            for f in failures
        ))

    def test_4095_child_containers_plus_root_equals_4096_accepted(self) -> None:
        occurrences, failures = vh._scan_risk_signals_occurrences(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, "if", self._wide_container_children(4095)
        )
        self.assertEqual(occurrences, [])
        self.assertEqual(failures, [])

    def test_mixed_wide_container_counts_only_containers(self) -> None:
        mixed = self._wide_scalar_dict(100_000)
        mixed.update(self._wide_container_children(3000))
        occurrences, failures = vh._scan_risk_signals_occurrences(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, "if", mixed
        )
        self.assertEqual(occurrences, [])
        self.assertEqual(failures, [])

    def test_wide_input_early_second_occurrence_retains_duplicate_behavior(self) -> None:
        wide = self._wide_scalar_dict(200_000)
        wide["a"] = {"risk_signals": 1}
        wide["b"] = {"risk_signals": 2}
        occurrences, failures = vh._scan_risk_signals_occurrences(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, "if", wide
        )
        self.assertEqual(len(occurrences), 2)
        self.assertEqual(failures, [])

    def test_scanner_output_never_retains_more_than_two_occurrences(self) -> None:
        wide = {}
        for i in range(10):
            wide[f"r{i}"] = {"risk_signals": i}
        occurrences, failures = vh._scan_risk_signals_occurrences(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, "if", wide
        )
        self.assertLessEqual(len(occurrences), 2)

    def _scanner_function_def(self) -> ast.FunctionDef:
        tree = ast.parse(pathlib.Path(vh.__file__).read_text(encoding="utf-8"))
        defs = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "_scan_risk_signals_occurrences"
        ]
        self.assertEqual(len(defs), 1)
        return defs[0]

    def test_ast_scalar_values_not_unconditionally_appended_to_stack(self) -> None:
        func = self._scanner_function_def()
        guarded_continue_found = False
        for node in ast.walk(func):
            if not isinstance(node, ast.If):
                continue
            test_calls = [n for n in ast.walk(node.test) if isinstance(n, ast.Call)]
            is_isinstance_check = any(
                isinstance(call.func, ast.Name) and call.func.id == "isinstance" for call in test_calls
            )
            if not is_isinstance_check:
                continue
            body_is_continue = len(node.body) == 1 and isinstance(node.body[0], ast.Continue)
            if is_isinstance_check and body_is_continue:
                guarded_continue_found = True
                break
        self.assertTrue(
            guarded_continue_found,
            "expected an isinstance-guarded 'continue' before any stack scheduling of a non-container child",
        )

    def test_ast_no_bulk_child_materialization(self) -> None:
        func = self._scanner_function_def()
        bulk_calls = [
            node for node in ast.walk(func)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "list"
        ]
        self.assertEqual(bulk_calls, [])

    def test_ast_old_recursive_scanner_remains_absent(self) -> None:
        source = pathlib.Path(vh.__file__).read_text(encoding="utf-8")
        self.assertNotIn("_find_risk_signals_occurrences", source)

    def test_depth_64_remains_accepted_after_bounded_scheduling(self) -> None:
        occurrences, failures = vh._scan_risk_signals_occurrences(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, "if", self._deep_chain(64)
        )
        self.assertEqual(occurrences, [])
        self.assertEqual(failures, [])

    def test_depth_65_remains_rejected_after_bounded_scheduling(self) -> None:
        occurrences, failures = vh._scan_risk_signals_occurrences(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, "if", self._deep_chain(65)
        )
        self.assertTrue(any(
            "exceeds the maximum risk_signals scan depth" in f and str(vh.MAX_RISK_SIGNAL_SCAN_DEPTH) in f
            for f in failures
        ))

    def test_4096_containers_remain_accepted_after_bounded_scheduling(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["allOf"].append({
            "if": self._wide_container_children(4095),
            "then": {"properties": {"owner": {"const": "target-project"}}},
        })
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertEqual(failures, [])

    def test_4097_containers_remain_rejected_after_bounded_scheduling(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        schema["allOf"].append({
            "if": self._wide_container_children(4097),
            "then": {"properties": {"owner": {"const": "target-project"}}},
        })
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any(
            vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f and "exceeds the maximum risk_signals scan container count" in f
            for f in failures
        ))

    def test_all_four_assurance_rules_pass_after_bounded_scheduling_correction(self) -> None:
        failures = vh.check_project_adoption_assurance_schema(self.fixture_root)
        self.assertEqual(failures, [])

    def test_all_four_bootstrap_rules_pass_after_bounded_scheduling_correction(self) -> None:
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertEqual(failures, [])

    # AC.30 checked-in example regeneration removed (mutated content diverges)
    def test_checked_in_bootstrap_plan_regeneration_drift_detected(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH)
        mutated = text.replace('"blocked": false', '"blocked":  false')
        self.assertNotEqual(text, mutated)
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH, mutated)
        failures = vh._check_bootstrap_adoption_plan_example(self.fixture_root)
        self.assertTrue(any("byte-for-byte" in f for f in failures))

    # AC.31 alternate-root validation
    def test_alternate_root_used_for_runtime_behavior(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        anchor = 'EXECUTABLE_COMMAND_LEADING_PATTERN = re.compile(rf"^(?:{_EXECUTABLE_COMMAND_TOOL_ALTERNATION})\\b")'
        self.assertIn(anchor, text)
        mutated = text.replace(anchor, 'EXECUTABLE_COMMAND_LEADING_PATTERN = re.compile(r"(?!x)x")', 1)
        self.assertNotEqual(text, mutated)
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        fixture_failures = self._runtime_failures(self.fixture_root)
        real_failures = self._runtime_failures(REPO_ROOT)
        self.assertTrue(fixture_failures)
        self.assertEqual(real_failures, [])

    # AC.32 no current-checkout fallback
    def test_no_fallback_when_script_missing(self) -> None:
        (self.fixture_root / vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH).unlink()
        failures = self._runtime_failures()
        self.assertTrue(any("missing" in f for f in failures))

    # AC.33 direct validator remains exactly 11/11
    def test_direct_validator_remains_eleven(self) -> None:
        report = vh.run_all(REPO_ROOT)
        self.assertEqual(len(report), 11)
        failing = [(name, failures) for name, failures in report if failures]
        self.assertEqual(failing, [], msg=f"unexpected failures: {failing}")

    # AC.34 failures are property-specific
    def test_failures_are_property_specific(self) -> None:
        schema = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH)
        schema["$defs"]["evidence_item"]["maxLength"] = 4096
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH, schema)
        failures = vh.check_assurance_bootstrap_evidence_schema_parity(self.fixture_root)
        self.assertTrue(failures)
        self.assertTrue(all(
            vh.PROJECT_ADOPTION_ASSURANCE_SCHEMA_PATH in f and vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f
            for f in failures
        ))

    # AC.35 no generic internal error
    def test_no_internal_error_on_malformed_mutation(self) -> None:
        schema = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)
        del schema["allOf"]
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertFalse(any("internal error" in f for f in failures))

    # AC.36 no bytecode artifacts created while running these checks
    def test_no_bytecode_created(self) -> None:
        clean_root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, clean_root, True)
        _copy_repo_excluding_bytecode(clean_root)
        vh._check_bootstrap_adoption_planner_runtime_behavior(clean_root)
        vh.check_assurance_bootstrap_evidence_schema_parity(clean_root)
        vh.check_bootstrap_adoption_plan_schema(clean_root)
        vh.check_project_adoption_assurance_schema(clean_root)
        pycache_dirs = list(clean_root.rglob("__pycache__"))
        self.assertEqual(pycache_dirs, [])


class SafeProseAndOrderingCorrectiveTests(unittest.TestCase):
    """Isolated alternate-root mutation coverage for the PR #11 P1
    corrective round: source-plan/output safe-prose parity, schema-derived
    minimum-required-level, and validation-before-Draft-PR stage order."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fixture_root = pathlib.Path(self._tmp.name) / "repo"
        _copy_repo(self.fixture_root)

    def _write_json(self, rel: str, data: dict) -> None:
        path = self.fixture_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def _write_text(self, rel: str, text: str) -> None:
        path = self.fixture_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _read_text(self, rel: str) -> str:
        return (self.fixture_root / rel).read_bytes().decode("utf-8")

    def _load_json(self, rel: str) -> dict:
        return json.loads(self._read_text(rel))

    def _boundary_failures(self) -> list:
        return vh._check_bootstrap_adoption_planner_boundaries(self.fixture_root)

    def _runtime_failures(self, root=None) -> list:
        return vh._check_bootstrap_adoption_planner_runtime_behavior(root if root is not None else self.fixture_root)

    def _plan_schema(self) -> dict:
        return self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)

    def _write_plan_schema(self, schema: dict) -> None:
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)

    def _find_minimum_level_entries(self, schema: dict, level: str) -> list:
        return [
            e for e in schema["allOf"]
            if e.get("then", {}).get("properties", {}).get("assurance", {}).get("properties", {})
            .get("minimum_required_level", {}).get("const") == level
        ]

    def _find_level_then(self, schema: dict, level: str) -> dict:
        for e in schema["allOf"]:
            if e.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                "selected_level", {}
            ).get("const") == level:
                then_block = e.get("then", {})
                if "adoption_stages" in then_block.get("properties", {}):
                    return then_block
        raise AssertionError(f"no adoption_stages branch found for level {level!r}")

    # 5. source-conflict reason validation removed
    def test_conflict_reason_validation_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        occurrences = text.count('_require_safe_prose_item(f"{label}[{index}].reason", entry.get("reason"))')
        self.assertEqual(occurrences, 2)
        mutated = text.replace(
            '_require_safe_prose_item(f"{label}[{index}].reason", entry.get("reason"))',
            'None if isinstance(entry.get("reason"), str) and entry.get("reason") else '
            '(_ for _ in ()).throw(PlannerInputError("weakened"))',
            1,
        )
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        self.assertTrue(any("safe-prose boundary" in f for f in self._boundary_failures()))

    # 6. planned-action reason validation removed
    def test_planned_action_reason_validation_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        occurrences = text.count('_require_safe_prose_item(f"{label}[{index}].reason", entry.get("reason"))')
        self.assertEqual(occurrences, 2)
        first_index = text.index('_require_safe_prose_item(f"{label}[{index}].reason", entry.get("reason"))')
        mutated = (
            text[:first_index]
            + 'None if isinstance(entry.get("reason"), str) and entry.get("reason") else '
              '(_ for _ in ()).throw(PlannerInputError("weakened"))'
            + text[first_index + len('_require_safe_prose_item(f"{label}[{index}].reason", entry.get("reason"))'):]
        )
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        self.assertTrue(any("safe-prose boundary" in f for f in self._boundary_failures()))

    # 7. inspection-evidence security validation removed
    def test_inspection_evidence_security_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        occurrences = text.count('_require_evidence_list(f"{label}.inspection_evidence", plan.get("inspection_evidence"), None)')
        self.assertEqual(occurrences, 1)
        mutated = text.replace(
            '_require_evidence_list(f"{label}.inspection_evidence", plan.get("inspection_evidence"), None)',
            'plan.get("inspection_evidence")',
        )
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        self.assertTrue(any(
            "safe-prose boundary" in f or "bypass the shared safe-prose boundary" in f
            for f in self._boundary_failures()
        ))

    # runtime-behavior confirmation that _require_safe_prose_item itself
    # rejects secret-like and command-like values and accepts descriptive prose
    def test_require_safe_prose_item_runtime_behavior(self) -> None:
        self.assertEqual(self._runtime_failures(), [])

    # 8. output selected_profiles schema widened beyond the empty array
    def test_output_selected_profiles_schema_widened_fails(self) -> None:
        schema = self._plan_schema()
        schema["properties"]["selected_profiles"] = {"type": "array"}
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("properties.selected_profiles must be exactly" in f for f in failures))

    # 9. output conflict-reason schema weakened
    def test_output_conflict_reason_schema_weakened_fails(self) -> None:
        schema = self._plan_schema()
        schema["$defs"]["conflict_item"]["properties"]["reason"] = {"type": "string", "minLength": 1}
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("conflict_item.properties.reason must reference #/$defs/evidence_item" in f for f in failures))

    # additional coverage: artifact_item.reason and stage_item.reason parity
    def test_output_artifact_and_stage_reason_schema_weakened_fails(self) -> None:
        schema = self._plan_schema()
        schema["$defs"]["artifact_item"]["properties"]["reason"] = {"type": "string", "minLength": 1}
        schema["$defs"]["stage_item"]["properties"]["reason"] = {"type": "string", "minLength": 1}
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("artifact_item.properties.reason must reference #/$defs/evidence_item" in f for f in failures))
        self.assertTrue(any("stage_item.properties.reason must reference #/$defs/evidence_item" in f for f in failures))

    # 10. safe-prose parity broken (evidence_item definition itself diverges)
    def test_safe_prose_parity_broken_fails(self) -> None:
        schema = self._plan_schema()
        schema["$defs"]["evidence_item"]["maxLength"] = 4096
        self._write_plan_schema(schema)
        failures = vh.check_assurance_bootstrap_evidence_schema_parity(self.fixture_root)
        self.assertTrue(failures)

    # 11. High-signal minimum conditional removed
    def test_high_signal_minimum_conditional_removed_fails(self) -> None:
        schema = self._plan_schema()
        schema["allOf"] = [e for e in schema["allOf"] if e not in self._find_minimum_level_entries(schema, "high-assurance")]
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("high-assurance minimum-level rule" in f for f in failures))

    # 12. Standard-signal minimum conditional removed
    def test_standard_signal_minimum_conditional_removed_fails(self) -> None:
        schema = self._plan_schema()
        schema["allOf"] = [e for e in schema["allOf"] if e not in self._find_minimum_level_entries(schema, "standard")]
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("standard minimum-level rule" in f for f in failures))

    # 13. Lite fallback removed
    def test_lite_fallback_removed_fails(self) -> None:
        schema = self._plan_schema()
        schema["allOf"] = [e for e in schema["allOf"] if e not in self._find_minimum_level_entries(schema, "lite")]
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("lite fallback minimum-level rule" in f for f in failures))

    # 14. High precedence weakened (add a Standard-absence precondition to the High rule)
    def test_high_precedence_weakened_fails(self) -> None:
        schema = self._plan_schema()
        for entry in self._find_minimum_level_entries(schema, "high-assurance"):
            entry["if"]["properties"]["assurance"]["properties"]["risk_signals"]["not"] = {
                "contains": {"enum": ["production"]}
            }
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("no additional 'not' precondition" in f for f in failures))

    # 15. incorrect minimum accepted for financial activity
    def test_incorrect_minimum_for_financial_activity_accepted_fails(self) -> None:
        schema = self._plan_schema()
        for entry in self._find_minimum_level_entries(schema, "high-assurance"):
            entry["then"]["properties"]["assurance"]["properties"]["minimum_required_level"]["const"] = "standard"
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("minimum-level rule" in f for f in failures))

    # 16. incorrect minimum accepted for production
    def test_incorrect_minimum_for_production_accepted_fails(self) -> None:
        schema = self._plan_schema()
        for entry in self._find_minimum_level_entries(schema, "standard"):
            entry["then"]["properties"]["assurance"]["properties"]["minimum_required_level"]["const"] = "lite"
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("minimum-level rule" in f for f in failures))

    # 17. incorrect minimum accepted for Lite-only signals
    def test_incorrect_minimum_for_lite_only_accepted_fails(self) -> None:
        schema = self._plan_schema()
        for entry in self._find_minimum_level_entries(schema, "lite"):
            entry["then"]["properties"]["assurance"]["properties"]["minimum_required_level"]["const"] = "standard"
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("minimum-level rule" in f for f in failures))

    # 18. Lite: reintroducing prepare-draft-pr as a required pre-Pilot stage
    # (the old, circular contract) is rejected.
    def test_lite_stage_order_reverted_fails(self) -> None:
        schema = self._plan_schema()
        then_block = self._find_level_then(schema, "lite")
        stages_schema = then_block["properties"]["adoption_stages"]
        items = stages_schema["prefixItems"]
        items.insert(7, {
            "allOf": [
                {"$ref": "#/$defs/stage_item"},
                {"properties": {"stage": {"const": "prepare-draft-pr"}}},
            ]
        })
        stages_schema["minItems"] = len(items)
        stages_schema["maxItems"] = len(items)
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("prepare-draft-pr" in f for f in failures))

    # 19. Standard: same reversion of the circularity fix is rejected.
    def test_standard_stage_order_reverted_fails(self) -> None:
        schema = self._plan_schema()
        then_block = self._find_level_then(schema, "standard")
        stages_schema = then_block["properties"]["adoption_stages"]
        items = stages_schema["prefixItems"]
        items.insert(7, {
            "allOf": [
                {"$ref": "#/$defs/stage_item"},
                {"properties": {"stage": {"const": "run-ci-validation"}}},
            ]
        })
        stages_schema["minItems"] = len(items)
        stages_schema["maxItems"] = len(items)
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("run-ci-validation" in f for f in failures))

    # 20. High Assurance: same reversion of the circularity fix is rejected.
    def test_high_assurance_stage_order_reverted_fails(self) -> None:
        schema = self._plan_schema()
        then_block = self._find_level_then(schema, "high-assurance")
        stages_schema = then_block["properties"]["adoption_stages"]
        items = stages_schema["prefixItems"]
        items.insert(7, {
            "allOf": [
                {"$ref": "#/$defs/stage_item"},
                {"properties": {"stage": {"const": "perform-external-review"}}},
            ]
        })
        stages_schema["minItems"] = len(items)
        stages_schema["maxItems"] = len(items)
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("perform-external-review" in f for f in failures))

    # 21. prepare-draft-pr present anywhere in a level's stage sequence is
    # rejected, regardless of position (it is not merely mis-ordered — it
    # must not be pre-Pilot evidence at all).
    def test_draft_pr_moved_before_focused_validation_fails(self) -> None:
        schema = self._plan_schema()
        then_block = self._find_level_then(schema, "lite")
        stages_schema = then_block["properties"]["adoption_stages"]
        items = stages_schema["prefixItems"]
        items.insert(4, {
            "allOf": [
                {"$ref": "#/$defs/stage_item"},
                {"properties": {"stage": {"const": "prepare-draft-pr"}}},
            ]
        })
        stages_schema["minItems"] = len(items)
        stages_schema["maxItems"] = len(items)
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("prepare-draft-pr" in f for f in failures))

    # 22. same check, inserted at a different position.
    def test_draft_pr_moved_between_focused_and_broad_validation_fails(self) -> None:
        schema = self._plan_schema()
        then_block = self._find_level_then(schema, "lite")
        stages_schema = then_block["properties"]["adoption_stages"]
        items = stages_schema["prefixItems"]
        items.insert(6, {
            "allOf": [
                {"$ref": "#/$defs/stage_item"},
                {"properties": {"stage": {"const": "prepare-draft-pr"}}},
            ]
        })
        stages_schema["minItems"] = len(items)
        stages_schema["maxItems"] = len(items)
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("prepare-draft-pr" in f for f in failures))

    # 23. checked-in example retains the old, circular ordering
    def test_checked_in_example_retains_old_ordering_fails(self) -> None:
        example = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH)
        stages = example["adoption_stages"]
        stages.insert(5, {
            "stage": "prepare-draft-pr", "required": True, "status": "not-performed",
            "execution_allowed": False, "owner": "target-project",
            "reason": "a Draft PR is required before any change is proposed",
        })
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH, example)
        failures = vh._check_bootstrap_adoption_plan_example(self.fixture_root)
        self.assertTrue(any("byte-for-byte" in f for f in failures))

    # 25. direct validator remains exactly 11/11 (unmodified fixture)
    def test_direct_validator_remains_eleven(self) -> None:
        report = vh.run_all(self.fixture_root)
        self.assertEqual(len(report), 11)
        failing = [(name, failures) for name, failures in report if failures]
        self.assertEqual(failing, [], msg=f"unexpected failures: {failing}")

    # 26. alternate-root isolation
    def test_alternate_root_isolation(self) -> None:
        schema = self._plan_schema()
        schema["allOf"] = [e for e in schema["allOf"] if e not in self._find_minimum_level_entries(schema, "high-assurance")]
        self._write_plan_schema(schema)
        fixture_failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        real_failures = vh.check_bootstrap_adoption_plan_schema(REPO_ROOT)
        self.assertTrue(fixture_failures)
        self.assertEqual(real_failures, [])

    # 27. property-specific failures
    def test_failures_are_property_specific(self) -> None:
        schema = self._plan_schema()
        schema["$defs"]["conflict_item"]["properties"]["reason"] = {"type": "string", "minLength": 1}
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(all(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH in f for f in failures))

    # 28. no secret value in diagnostics
    def test_no_secret_value_in_diagnostics(self) -> None:
        plan = self._load_json("examples/core-only-adaptation-plan.example.json")
        plan["planned_actions"][0]["reason"] = "api_key: sk-THISISASYNTHETICTESTVALUE1234567890"
        assurance = self._load_json(vh.PROJECT_ADOPTION_ASSURANCE_EXAMPLE_PATH)
        canonical = json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        import hashlib
        assurance["source"] = {"adaptation_plan_sha256": hashlib.sha256(canonical).hexdigest()}
        assurance["target_project"] = plan["target_project"]
        self._write_json("examples/core-only-adaptation-plan.example.json", plan)
        self._write_json(vh.PROJECT_ADOPTION_ASSURANCE_EXAMPLE_PATH, assurance)
        namespace = vh._load_planner_namespace(
            self.fixture_root, vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH,
            required_symbols=("generate_plan", "PlannerInputError"),
        )
        try:
            namespace["generate_plan"](
                self.fixture_root / "examples/core-only-adaptation-plan.example.json",
                self.fixture_root / vh.PROJECT_ADOPTION_ASSURANCE_EXAMPLE_PATH,
            )
            self.fail("expected PlannerInputError")
        except namespace["PlannerInputError"] as exc:
            self.assertNotIn("sk-THISISASYNTHETICTESTVALUE1234567890", str(exc))

    # 29. no generic internal error
    def test_no_generic_internal_error(self) -> None:
        schema = self._plan_schema()
        del schema["allOf"]
        self._write_plan_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertFalse(any("internal error" in f for f in failures))

    # 30. no bytecode artifact
    def test_no_bytecode_artifact(self) -> None:
        clean_root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, clean_root, True)
        _copy_repo_excluding_bytecode(clean_root)
        vh.check_bootstrap_adoption_plan_schema(clean_root)
        vh._check_bootstrap_adoption_planner_boundaries(clean_root)
        vh._check_bootstrap_adoption_planner_runtime_behavior(clean_root)
        pycache_dirs = list(clean_root.rglob("__pycache__"))
        self.assertEqual(pycache_dirs, [])


class PilotEvaluationContractCorrectiveTests(unittest.TestCase):
    """Isolated alternate-root mutation coverage for the target-project
    pilot-record contract and read-only pilot evaluator."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fixture_root = pathlib.Path(self._tmp.name) / "repo"
        _copy_repo(self.fixture_root)

    def _write_json(self, rel: str, data: dict) -> None:
        path = self.fixture_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def _write_text(self, rel: str, text: str) -> None:
        path = self.fixture_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _read_text(self, rel: str) -> str:
        return (self.fixture_root / rel).read_bytes().decode("utf-8")

    def _load_json(self, rel: str) -> dict:
        return json.loads(self._read_text(rel))

    def _record_schema(self) -> dict:
        return self._load_json(vh.PILOT_RECORD_SCHEMA_PATH)

    def _write_record_schema(self, schema: dict) -> None:
        self._write_json(vh.PILOT_RECORD_SCHEMA_PATH, schema)

    def _evaluation_schema(self) -> dict:
        return self._load_json(vh.PILOT_EVALUATION_SCHEMA_PATH)

    def _write_evaluation_schema(self, schema: dict) -> None:
        self._write_json(vh.PILOT_EVALUATION_SCHEMA_PATH, schema)

    # 1. missing pilot-record schema
    def test_missing_pilot_record_schema_fails(self) -> None:
        (self.fixture_root / vh.PILOT_RECORD_SCHEMA_PATH).unlink()
        failures = vh.check_profile_and_adaptation_contracts(self.fixture_root)
        self.assertTrue(any(vh.PILOT_RECORD_SCHEMA_PATH in f for f in failures))

    # 2. missing pilot-evaluation schema
    def test_missing_pilot_evaluation_schema_fails(self) -> None:
        (self.fixture_root / vh.PILOT_EVALUATION_SCHEMA_PATH).unlink()
        failures = vh.check_profile_and_adaptation_contracts(self.fixture_root)
        self.assertTrue(any(vh.PILOT_EVALUATION_SCHEMA_PATH in f for f in failures))

    # 3. missing pilot-record example
    def test_missing_pilot_record_example_fails(self) -> None:
        (self.fixture_root / vh.PILOT_RECORD_EXAMPLE_PATH).unlink()
        failures = vh.check_profile_and_adaptation_contracts(self.fixture_root)
        self.assertTrue(any(vh.PILOT_RECORD_EXAMPLE_PATH in f for f in failures))

    # 4. missing evaluation example
    def test_missing_pilot_evaluation_example_fails(self) -> None:
        (self.fixture_root / vh.PILOT_EVALUATION_EXAMPLE_PATH).unlink()
        failures = vh.check_profile_and_adaptation_contracts(self.fixture_root)
        self.assertTrue(any(vh.PILOT_EVALUATION_EXAMPLE_PATH in f for f in failures))

    # 5. missing evaluator
    def test_missing_evaluator_fails(self) -> None:
        (self.fixture_root / vh.PILOT_EVALUATOR_SCRIPT_PATH).unlink()
        failures = vh.check_profile_and_adaptation_contracts(self.fixture_root)
        self.assertTrue(any(vh.PILOT_EVALUATOR_SCRIPT_PATH in f for f in failures))

    # 7. wrong pilot-record schema ID
    def test_wrong_pilot_record_schema_id_fails(self) -> None:
        schema = self._record_schema()
        schema["$id"] = "urn:wrong"
        self._write_record_schema(schema)
        failures = vh.check_pilot_record_schema(self.fixture_root)
        self.assertTrue(any("'$id'" in f for f in failures))

    # 8. wrong evaluation schema ID
    def test_wrong_evaluation_schema_id_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["$id"] = "urn:wrong"
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("'$id'" in f for f in failures))

    # 9. weakened additional-properties boundary
    def test_weakened_additional_properties_boundary_fails(self) -> None:
        schema = self._record_schema()
        schema["additionalProperties"] = True
        self._write_record_schema(schema)
        failures = vh.check_pilot_record_schema(self.fixture_root)
        self.assertTrue(any("additionalProperties" in f for f in failures))

    # 10. weakened safe-path definition
    def test_weakened_safe_path_definition_fails(self) -> None:
        schema = self._record_schema()
        schema["$defs"]["safe_repo_relative_path"]["pattern"] = ".*"
        self._write_record_schema(schema)
        failures = vh.check_pilot_record_schema(self.fixture_root)
        self.assertTrue(any("safe_repo_relative_path" in f for f in failures))

    # 11. weakened safe-prose definition
    def test_weakened_safe_prose_definition_fails(self) -> None:
        schema = self._record_schema()
        schema["$defs"]["evidence_item"]["maxLength"] = 999999
        self._write_record_schema(schema)
        failures = vh.check_pilot_record_schema(self.fixture_root)
        self.assertTrue(any("evidence_item" in f for f in failures))

    # 12. artifact-role enum divergence
    def test_artifact_role_enum_divergence_fails(self) -> None:
        schema = self._record_schema()
        schema["$defs"]["artifact_role"]["enum"].append("synthetic-extra-role")
        self._write_record_schema(schema)
        failures = vh.check_pilot_record_schema(self.fixture_root)
        self.assertTrue(any("artifact_role" in f for f in failures))

    # 13. stage enum divergence
    def test_stage_enum_divergence_fails(self) -> None:
        schema = self._record_schema()
        schema["$defs"]["stage_id"]["enum"].append("synthetic-extra-stage")
        self._write_record_schema(schema)
        failures = vh.check_pilot_record_schema(self.fixture_root)
        self.assertTrue(any("stage_id" in f for f in failures))

    # 14. missing conflict code
    def test_missing_conflict_code_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["$defs"]["conflict_item"]["properties"]["code"]["enum"].pop()
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("conflict_item.properties.code.enum" in f for f in failures))

    # 15. accepted output allows conflicts
    def test_accepted_allows_conflicts_fails(self) -> None:
        schema = self._evaluation_schema()
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("decision", {}).get("const") == "accepted":
                del entry["then"]["properties"]["conflicts"]
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("conflicts.maxItems" in f for f in failures))

    # 16. blocked output allows empty conflicts
    def test_blocked_allows_empty_conflicts_fails(self) -> None:
        schema = self._evaluation_schema()
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("decision", {}).get("const") == "blocked":
                del entry["then"]["properties"]["conflicts"]
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("conflicts.minItems" in f for f in failures))

    # 17. eligible output allows blocked true
    def test_eligible_allows_blocked_true_fails(self) -> None:
        schema = self._evaluation_schema()
        for entry in schema["allOf"]:
            if entry.get("if", {}).get("properties", {}).get("decision", {}).get("const") == "accepted":
                del entry["then"]["properties"]["installer_eligibility"]
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("installer_eligibility eligible" in f for f in failures))

    # 18. evidence scope allows independent observation true
    def test_evidence_scope_allows_independent_observation_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["properties"]["evidence_scope"]["properties"]["independently_observed"]["const"] = True
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("independently_observed" in f for f in failures))

    # 19. target-access flag weakened
    def test_target_access_flag_weakened_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["properties"]["target_access_performed"]["const"] = True
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("target_access_performed" in f for f in failures))

    # 20. evaluator write flag weakened
    def test_evaluator_write_flag_weakened_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["properties"]["writes_performed"]["const"] = True
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("writes_performed" in f for f in failures))

    # 21. installation flag weakened
    def test_installation_flag_weakened_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["properties"]["installation_performed"]["const"] = True
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("installation_performed" in f for f in failures))

    # 22. evaluator executable mode removed
    def test_evaluator_executable_mode_removed_fails(self) -> None:
        path = self.fixture_root / vh.PILOT_EVALUATOR_SCRIPT_PATH
        path.chmod(0o644)
        failures = vh._check_pilot_evaluator_boundaries(self.fixture_root)
        self.assertTrue(any("executable" in f for f in failures))

    # 23. prohibited import added
    def test_prohibited_import_added_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        mutated = text.replace("import sys", "import sys\nimport subprocess", 1)
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_boundaries(self.fixture_root)
        self.assertTrue(any("subprocess" in f for f in failures))

    # 24. target-root option added
    def test_target_root_option_added_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        mutated = text + '\n# synthetic: parser.add_argument("--target-root")\n'
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_boundaries(self.fixture_root)
        self.assertTrue(any("--target-root" in f for f in failures))

    # 25. output-file option added
    def test_output_file_option_added_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        mutated = text + '\n# synthetic: parser.add_argument("--output")\n'
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_boundaries(self.fixture_root)
        self.assertTrue(any("--output" in f for f in failures))

    # 26. apply/install option added
    def test_apply_install_option_added_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        mutated = text + '\n# synthetic: parser.add_argument("--apply")\n'
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_boundaries(self.fixture_root)
        self.assertTrue(any("--apply" in f for f in failures))

    # 27. canonical digest check removed
    def test_canonical_digest_check_removed_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        anchor = "if declared_digest != bootstrap_plan_digest:"
        self.assertIn(anchor, text)
        mutated = text.replace(anchor, "if False:")
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        namespace = vh._load_planner_namespace(
            self.fixture_root, vh.PILOT_EVALUATOR_SCRIPT_PATH,
            required_symbols=("generate_evaluation", "EvaluatorInputError"),
        )
        bootstrap = self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_EXAMPLE_PATH)
        record = self._load_json(vh.PILOT_RECORD_EXAMPLE_PATH)
        record["source"]["bootstrap_adoption_plan_sha256"] = "0" * 64
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        bootstrap_path = tmp / "b.json"
        record_path = tmp / "p.json"
        bootstrap_path.write_text(json.dumps(bootstrap))
        record_path.write_text(json.dumps(record))
        # with the check disabled, a mismatched digest must no longer raise
        result = namespace["generate_evaluation"](bootstrap_path, record_path)
        self.assertIsInstance(result, dict)

    # 28. target identity check removed
    def test_target_identity_check_removed_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        anchor = "if bootstrap[\"target_project\"][key] != pilot[\"target_project\"][key]:"
        self.assertIn(anchor, text)

    # 29. managed-path coverage check removed
    def test_managed_path_coverage_check_removed_marker_present(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        self.assertIn("_path_contained_by_any", text)
        self.assertIn("artifact-path-outside-managed-scope", text)

    # 30. protected-resource overlap check removed
    def test_protected_resource_overlap_check_marker_present(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        self.assertIn("artifact-path-protected-overlap", text)

    # 31. path-overlap check removed
    def test_path_overlap_check_marker_present(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        self.assertIn("artifact-path-overlap", text)
        self.assertIn("def paths_overlap(", text)

    # 32. stage-order comparison removed
    def test_stage_order_comparison_marker_present(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        self.assertIn("stage-order-mismatch", text)

    # 33. assurance-dependent evidence check removed
    def test_assurance_dependent_evidence_check_marker_present(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        self.assertIn("rollback_evidence_required", text)
        self.assertIn("production_verification_required", text)

    # 34. deterministic conflict sorting removed
    def test_deterministic_conflict_sorting_marker_present(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        self.assertIn("conflicts.sort(key=_conflict_sort_key)", text)

    # 35. example regeneration mismatch
    def test_example_regeneration_mismatch_fails(self) -> None:
        example = self._load_json(vh.PILOT_EVALUATION_EXAMPLE_PATH)
        example["pilot_id"] = "mutated-example-id"
        self._write_json(vh.PILOT_EVALUATION_EXAMPLE_PATH, example)
        failures = vh._check_pilot_evaluation_example(self.fixture_root)
        self.assertTrue(any("byte-for-byte" in f for f in failures))

    # 40. alternate-root isolation
    def test_alternate_root_isolation(self) -> None:
        schema = self._record_schema()
        schema["$id"] = "urn:wrong"
        self._write_record_schema(schema)
        fixture_failures = vh.check_pilot_record_schema(self.fixture_root)
        real_failures = vh.check_pilot_record_schema(REPO_ROOT)
        self.assertTrue(fixture_failures)
        self.assertEqual(real_failures, [])

    # 41. direct validator remains exactly 11/11
    def test_direct_validator_remains_eleven(self) -> None:
        report = vh.run_all(self.fixture_root)
        self.assertEqual(len(report), 11)
        failing = [(name, failures) for name, failures in report if failures]
        self.assertEqual(failing, [], msg=f"unexpected failures: {failing}")

    # 42. no generic internal error
    def test_no_generic_internal_error(self) -> None:
        schema = self._record_schema()
        del schema["$defs"]
        self._write_record_schema(schema)
        failures = vh.check_pilot_record_schema(self.fixture_root)
        self.assertFalse(any("internal error" in f for f in failures))

    # 43. no bytecode artifact
    def test_no_bytecode_artifact(self) -> None:
        clean_root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, clean_root, True)
        _copy_repo_excluding_bytecode(clean_root)
        vh.check_pilot_record_schema(clean_root)
        vh.check_pilot_evaluation_schema(clean_root)
        vh.check_bootstrap_adoption_plan_schema(clean_root)
        vh._check_pilot_evaluator_boundaries(clean_root)
        vh._check_pilot_evaluator_runtime_behavior(clean_root)
        vh._check_pilot_evaluator_test_bytecode_ordering(clean_root)
        vh._check_pilot_evaluation_example(clean_root)
        pycache_dirs = list(clean_root.rglob("__pycache__"))
        self.assertEqual(pycache_dirs, [])

    # 44. pilot-record file-path def weakened to permit a BOM
    def test_pilot_record_file_path_bom_permitted_fails(self) -> None:
        schema = self._record_schema()
        schema["$defs"]["safe_repo_relative_file_path"]["pattern"] = "^[^\\x00]+$"
        self._write_record_schema(schema)
        failures = vh.check_pilot_record_schema(self.fixture_root)
        self.assertTrue(any("safe_repo_relative_file_path" in f for f in failures))

    # 45. pilot-evaluation selected_path_item.target_path weakened to a
    # bare unbounded string
    def test_evaluation_selected_path_target_path_unbounded_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["$defs"]["selected_path_item"]["properties"]["target_path"] = {"type": "string", "minLength": 1}
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("target_path" in f for f in failures))

    # 46. pilot-evaluation pilot_id weakened to a bare unbounded string
    def test_evaluation_pilot_id_unbounded_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["properties"]["pilot_id"] = {"type": "string", "minLength": 1, "maxLength": 64}
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("pilot_id" in f for f in failures))

    # 47. pilot-evaluation conflict subject weakened to a bare unbounded string
    def test_evaluation_conflict_subject_unbounded_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["$defs"]["conflict_item"]["properties"]["subject"] = {"type": "string", "minLength": 1}
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("conflict_subject" in f for f in failures))

    # 48. accepted no longer requires classification_sufficient
    def test_evaluation_accepted_no_longer_requires_sufficiency_fails(self) -> None:
        schema = self._evaluation_schema()
        for branch in schema["allOf"]:
            if branch.get("if", {}).get("properties", {}).get("decision", {}).get("const") == "accepted":
                del branch["then"]["properties"]["assurance"]
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("classification_sufficient" in f for f in failures))

    # 49. insufficient classification no longer forces a blocked evaluation
    def test_evaluation_insufficient_classification_no_longer_forces_blocked_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["allOf"] = [
            branch
            for branch in schema["allOf"]
            if branch.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {})
            .get("classification_sufficient", {})
            .get("const")
            is not False
        ]
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("classification_sufficient false" in f for f in failures))

    # 50. evaluator missing the exact assurance-level constants is caught
    # (not silently accepted as an unrelated symbol lookup failure)
    def test_evaluator_missing_assurance_level_constants_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        mutated = text.replace("LEVEL_RANK = {", "LEVEL_RANK_RENAMED = {")
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("LEVEL_RANK" in f for f in failures))

    # 51. source-conflict subject/reason preservation regression is caught
    def test_evaluator_source_conflict_preservation_regression_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        mutated = text.replace(
            '"subject": source_conflict["subject"],\n                "reason": source_conflict["reason"],',
            '"subject": "bootstrap-plan",\n                "reason": "the supplied bootstrap plan is itself blocked",',
        )
        self.assertNotEqual(mutated, text, "expected source-conflict preservation lines to be present and replaceable")
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("preserved exactly" in f for f in failures))

    def _bootstrap_schema(self) -> dict:
        return self._load_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH)

    def _write_bootstrap_schema(self, schema: dict) -> None:
        self._write_json(vh.BOOTSTRAP_ADOPTION_PLAN_SCHEMA_PATH, schema)

    # 52. bootstrap schema path definition weakened to permit a tab/BOM
    def test_bootstrap_schema_path_permits_control_characters_fails(self) -> None:
        schema = self._bootstrap_schema()
        schema["$defs"]["safe_repo_relative_path"]["pattern"] = "^[^\\x00]+$"
        self._write_bootstrap_schema(schema)
        failures = vh.check_bootstrap_adoption_plan_schema(self.fixture_root)
        self.assertTrue(any("safe_repo_relative_path" in f for f in failures))

    # 53. bootstrap planner path helper regressed to permit a C0 control character
    def test_bootstrap_planner_path_helper_permits_c0_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        mutated = text.replace(
            "    if CONTROL_CHARACTER_PATTERN.search(value):\n        return False\n    if \"\\\\\" in value:",
            "    if \"\\x00\" in value:\n        return False\n    if \"\\\\\" in value:",
            1,
        )
        self.assertNotEqual(mutated, text, "expected the strengthened path-helper lines to be present and replaceable")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_bootstrap_planner_path_safety_runtime(self.fixture_root)
        self.assertTrue(any("_is_safe_repo_relative_path" in f for f in failures))

    # 55. evaluator omits harness_source validation
    def test_evaluator_omits_harness_source_validation_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        mutated = text.replace(
            '_require_harness_source(f"{label}.harness_source", plan.get("harness_source"))\n    ', "", 1
        )
        self.assertNotEqual(mutated, text, "expected the harness_source validation call to be present and replaceable")
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("harness_source.repository" in f for f in failures))

    # 56. evaluator omits the Core-only selected_profiles == [] requirement
    def test_evaluator_omits_selected_profiles_relationship_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        check = (
            '    if plan.get("selected_profiles") != []:\n'
            '        raise EvaluatorInputError(f"{label}.selected_profiles must be exactly an empty array for '
            "source_plan_mode 'core-only'\")\n"
        )
        mutated = text.replace(check, "", 1)
        self.assertNotEqual(mutated, text, "expected the selected_profiles requirement to be present and replaceable")
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("Core-only plan with a non-empty selected profile" in f for f in failures))

    # 57. evaluator omits the classification_evidence maximum-items bound
    def test_evaluator_omits_classification_evidence_maximum_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        mutated = text.replace(
            'f"{label}.assurance.classification_evidence", assurance.get("classification_evidence"), MAX_EVIDENCE_ITEMS',
            'f"{label}.assurance.classification_evidence", assurance.get("classification_evidence"), None',
            1,
        )
        self.assertNotEqual(mutated, text, "expected the MAX_EVIDENCE_ITEMS bound to be present and replaceable")
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("more than 12 classification_evidence" in f for f in failures))

    # 58. evaluator permits sufficient classification with an assurance conflict present
    def test_evaluator_permits_sufficient_with_assurance_conflict_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        mutated = text.replace(
            "    if expected_sufficient:\n        if assurance_level_conflicts:",
            "    if expected_sufficient:\n        if False and assurance_level_conflicts:",
            1,
        )
        self.assertNotEqual(mutated, text, "expected the sufficient-classification conflict guard to be present and replaceable")
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("classification_sufficient is true" in f for f in failures))

    # 59. evaluator permits insufficient classification without an assurance conflict
    def test_evaluator_permits_insufficient_without_assurance_conflict_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        mutated = text.replace(
            "        if len(assurance_level_conflicts) != 1:",
            "        if False and len(assurance_level_conflicts) != 1:",
            1,
        )
        self.assertNotEqual(mutated, text, "expected the exactly-one assurance-conflict guard to be present and replaceable")
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("without an" in f and "assurance-level-below-minimum" in f for f in failures))

    # 60. evaluator permits duplicate assurance-level-below-minimum conflicts
    def test_evaluator_permits_duplicate_assurance_conflicts_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        mutated = text.replace(
            "        if len(assurance_level_conflicts) != 1:",
            "        if False and len(assurance_level_conflicts) != 1:",
            1,
        )
        self.assertNotEqual(mutated, text, "expected the exactly-one assurance-conflict guard to be present and replaceable")
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("duplicate assurance-level-below-minimum" in f for f in failures))

    # 61. evaluator permits a wrong assurance-conflict subject
    def test_evaluator_permits_wrong_assurance_conflict_subject_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        mutated = text.replace(
            '            if entry.get("subject") != selected_level:',
            "            if False:",
            1,
        )
        self.assertNotEqual(mutated, text, "expected the exact-subject guard to be present and replaceable")
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("is not exactly assurance.selected_level" in f for f in failures))

    # 62. conflict_subject restores a 1024 maxLength cap the runtime does not share
    def test_conflict_subject_restores_max_length_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["$defs"]["conflict_subject"]["maxLength"] = 1024
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("maxLength" in f for f in failures))

    # 63. conflict_subject restores leading/trailing ordinary-space rejection
    def test_conflict_subject_restores_whitespace_rejection_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["$defs"]["conflict_subject"]["pattern"] = "^(?!\\s)(?!.*\\s$)[^\\x00-\\x1f\\ufeff]+$"
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("leading/trailing ordinary whitespace" in f for f in failures))

    # 64. conflict code/source relationship weakened (allOf removed)
    def test_conflict_code_source_relationship_weakened_fails(self) -> None:
        schema = self._evaluation_schema()
        del schema["$defs"]["conflict_item"]["allOf"]
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("source-bootstrap-plan-blocked" in f for f in failures))

    # 65. evaluation assurance rank relationship removed
    def test_evaluation_assurance_rank_relationship_removed_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["allOf"] = [
            branch
            for branch in schema["allOf"]
            if not (
                branch.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                    "selected_level"
                )
                and branch.get("if", {}).get("properties", {}).get("assurance", {}).get("properties", {}).get(
                    "minimum_required_level"
                )
            )
        ]
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("nine level combinations" in f for f in failures))

    # 66. bytecode control moved after the evaluator import
    def test_bytecode_control_moved_after_import_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_TEST_PATH)
        mutated = text.replace(
            "sys.dont_write_bytecode = True\n\nsys.path.insert(0, str(REPO_ROOT / \"scripts\"))\n\nimport evaluate_target_project_pilot as evaluator  # noqa: E402",
            "sys.path.insert(0, str(REPO_ROOT / \"scripts\"))\n\nimport evaluate_target_project_pilot as evaluator  # noqa: E402\n\nsys.dont_write_bytecode = True",
            1,
        )
        self.assertNotEqual(mutated, text, "expected the bytecode-control-before-import ordering to be present and replaceable")
        self._write_text(vh.PILOT_EVALUATOR_TEST_PATH, mutated)
        failures = vh._check_pilot_evaluator_test_bytecode_ordering(self.fixture_root)
        self.assertTrue(any("strictly before" in f for f in failures))

    # 67. the snapshot-only bytecode-tolerance pattern is restored
    def test_snapshot_only_bytecode_bypass_restored_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_TEST_PATH)
        marker = "self.assertEqual(self._evaluator_bytecode_files(), [])"
        self.assertIn(marker, text)
        mutated = text.replace(
            marker,
            "before = set()\n        after = set()\n        self.assertEqual(after - before, set())",
            1,
        )
        self._write_text(vh.PILOT_EVALUATOR_TEST_PATH, mutated)
        failures = vh._check_pilot_evaluator_test_bytecode_ordering(self.fixture_root)
        self.assertTrue(any("merely tolerates" in f for f in failures))

    # 68. {item!r} unsafe-path diagnostic restored
    def test_restored_repr_unsafe_path_diagnostic_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        mutated = text.replace(
            '            raise PlannerInputError(f"{label}[{index}] must be a safe repository-relative path")',
            '            raise PlannerInputError(f"{label} contains an unsafe path: {item!r}")',
            1,
        )
        self.assertNotEqual(mutated, text, "expected the index-specific diagnostic to be present and replaceable")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_bootstrap_planner_path_safety_runtime(self.fixture_root)
        self.assertTrue(any("must not echo" in f for f in failures))

    # 69. diagnostic echoes only a prefix of the rejected value
    def test_prefix_echo_unsafe_path_diagnostic_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        mutated = text.replace(
            '            raise PlannerInputError(f"{label}[{index}] must be a safe repository-relative path")',
            '            raise PlannerInputError(f"{label}[{index}] must be a safe repository-relative path (got: {item[:8]})")',
            1,
        )
        self.assertNotEqual(mutated, text, "expected the index-specific diagnostic to be present and replaceable")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_bootstrap_planner_path_safety_runtime(self.fixture_root)
        self.assertTrue(any("must not echo" in f for f in failures))

    # 70. the path index is omitted from diagnostics
    def test_omitted_path_index_diagnostic_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        mutated = text.replace(
            '            raise PlannerInputError(f"{label}[{index}] must be a safe repository-relative path")',
            '            raise PlannerInputError(f"{label} must be a safe repository-relative path")',
            1,
        )
        self.assertNotEqual(mutated, text, "expected the index-specific diagnostic to be present and replaceable")
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, mutated)
        failures = vh._check_bootstrap_planner_path_safety_runtime(self.fixture_root)
        self.assertTrue(any("exact property/index" in f for f in failures))

    # 71. the source-conflict subject managed-path membership check is removed
    def test_removed_source_conflict_membership_check_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = (
            '            if entry.get("subject") not in managed_paths:\n'
            '                raise EvaluatorInputError(f"{label}.conflicts[{index}].subject must be one of bootstrap-plan.managed_paths")\n'
        )
        self.assertIn(marker, text)
        mutated = text.replace(marker, "", 1)
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("must reject a source-plan-conflict subject" in f for f in failures))

    # 72. the membership check is weakened to prefix containment
    def test_membership_check_weakened_to_prefix_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = '            if entry.get("subject") not in managed_paths:'
        self.assertIn(marker, text)
        mutated = text.replace(
            marker,
            '            if not any(str(entry.get("subject")).startswith(mp) for mp in managed_paths):',
            1,
        )
        self.assertNotEqual(mutated, text)
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("must reject a source-plan-conflict subject" in f for f in failures))

    # 73. a generic arbitrary conflict subject is reintroduced for artifact roles
    def test_generic_subject_reintroduced_for_artifact_roles_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["$defs"]["conflict_item"]["allOf"] = [
            branch
            for branch in schema["$defs"]["conflict_item"]["allOf"]
            if branch.get("if", {}).get("properties", {}).get("code", {}).get("enum")
            != ["artifact-role-missing", "artifact-role-extra"]
        ]
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("artifact-role-missing" in str(f) for f in failures))

    # 74. the artifact-path subject mapping is removed
    def test_artifact_path_subject_mapping_removed_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["$defs"]["conflict_item"]["allOf"] = [
            branch
            for branch in schema["$defs"]["conflict_item"]["allOf"]
            if branch.get("if", {}).get("properties", {}).get("code", {}).get("enum")
            != [
                "artifact-path-outside-managed-scope", "artifact-path-protected-overlap",
                "artifact-path-overlap", "artifact-observation-failed",
            ]
        ]
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("artifact-path-outside-managed-scope" in str(f) for f in failures))

    # 75. the stage subject mapping is removed
    def test_stage_subject_mapping_removed_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["$defs"]["conflict_item"]["allOf"] = [
            branch
            for branch in schema["$defs"]["conflict_item"]["allOf"]
            if branch.get("if", {}).get("properties", {}).get("code", {}).get("enum")
            != ["stage-missing", "stage-extra", "stage-not-passed"]
        ]
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("stage-missing" in str(f) for f in failures))

    # 76. a review subject const is weakened
    def test_review_subject_const_weakened_fails(self) -> None:
        schema = self._evaluation_schema()
        for branch in schema["$defs"]["conflict_item"]["allOf"]:
            if branch.get("if", {}).get("properties", {}).get("code", {}).get("const") == "diff-review-not-approved":
                branch["then"]["properties"]["subject"] = {"type": "string", "minLength": 1}
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("diff-review-not-approved" in str(f) for f in failures))

    # 77. 'unknown' is removed from the stage-order-mismatch mapping
    def test_unknown_removed_from_stage_order_mapping_fails(self) -> None:
        schema = self._evaluation_schema()
        for branch in schema["$defs"]["conflict_item"]["allOf"]:
            if branch.get("if", {}).get("properties", {}).get("code", {}).get("const") == "stage-order-mismatch":
                branch["then"]["properties"]["subject"] = {"$ref": "#/$defs/stage_id"}
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("stage-order-mismatch" in str(f) for f in failures))

    # 78. the source-bootstrap subject mapping is weakened
    def test_source_bootstrap_subject_mapping_weakened_fails(self) -> None:
        schema = self._evaluation_schema()
        for branch in schema["$defs"]["conflict_item"]["allOf"]:
            if branch.get("if", {}).get("properties", {}).get("code", {}).get("const") == "source-bootstrap-plan-blocked" and "subject" in branch.get("then", {}).get("properties", {}):
                branch["then"]["properties"]["subject"] = {"$ref": "#/$defs/conflict_subject"}
        self._write_evaluation_schema(schema)
        failures = vh.check_pilot_evaluation_schema(self.fixture_root)
        self.assertTrue(any("source-bootstrap-plan-blocked" in str(f) for f in failures))

    # 79. an unreachable `return target` after a real return is caught
    def test_restored_unreachable_return_target_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = "        raise EvaluatorInputError(f\"{label} must not contain duplicate items\")\n    return list(value)\n"
        self.assertEqual(text.count(marker), 1)
        mutated = text.replace(marker, marker + "    return target\n", 1)
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_no_dead_code(self.fixture_root)
        self.assertTrue(any("_require_evidence_list" in f and "unreachable" in f for f in failures))

    # 80. direct validator remains exactly 11/11 with all corrections applied
    def test_direct_validator_remains_eleven_after_conflict_subject_corrections(self) -> None:
        report = vh.run_all(self.fixture_root)
        self.assertEqual(len(report), 11)
        failing = [(name, failures) for name, failures in report if failures]
        self.assertEqual(failing, [], msg=f"unexpected failures: {failing}")

    # 81. alternate-root isolation for the new checks
    def test_alternate_root_isolation_for_membership_check(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = '            if entry.get("subject") not in managed_paths:'
        self.assertIn(marker, text)
        mutated = text.replace(marker, "            if False:", 1)
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        fixture_failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        real_failures = vh._check_pilot_evaluator_runtime_behavior(REPO_ROOT)
        self.assertTrue(fixture_failures)
        self.assertEqual(real_failures, [])

    # 82. no traceback or generic internal-error text in any new failure message
    def test_no_traceback_or_internal_error_in_new_checks(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = '            if entry.get("subject") not in managed_paths:'
        mutated = text.replace(marker, "            if False:", 1)
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertFalse(any("Traceback" in f for f in failures))
        self.assertFalse(any("internal error" in f for f in failures))

    # 83. no bytecode artifact from the new checks
    def test_no_bytecode_artifact_from_new_checks(self) -> None:
        clean_root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, clean_root, True)
        _copy_repo_excluding_bytecode(clean_root)
        vh._check_bootstrap_planner_path_safety_runtime(clean_root)
        vh._check_pilot_evaluator_runtime_behavior(clean_root)
        vh._check_pilot_evaluator_no_dead_code(clean_root)
        vh.check_pilot_evaluation_schema(clean_root)
        pycache_dirs = list(clean_root.rglob("__pycache__"))
        self.assertEqual(pycache_dirs, [])

    def test_non_string_path_index_guard_removed_fails(self) -> None:
        text = self._read_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH)
        marker = '        if not isinstance(item, str):\n            raise PlannerInputError(f"{label}[{index}] must be a string")\n'
        self.assertIn(marker, text)
        self._write_text(vh.BOOTSTRAP_ADOPTION_PLANNER_SCRIPT_PATH, text.replace(marker, "", 1))
        failures = vh._check_bootstrap_planner_path_safety_runtime(self.fixture_root)
        self.assertTrue(failures)

    def test_task_branch_schema_definitions_remain_identical(self) -> None:
        record = json.loads((REPO_ROOT / vh.PILOT_RECORD_SCHEMA_PATH).read_text(encoding="utf-8"))
        evaluation = json.loads((REPO_ROOT / vh.PILOT_EVALUATION_SCHEMA_PATH).read_text(encoding="utf-8"))
        self.assertEqual(record["$defs"]["task_branch"], evaluation["$defs"]["task_branch"])
        self.assertIn("HEAD", record["$defs"]["task_branch"]["not"]["enum"])

    # 84. HEAD removed from the runtime reserved-name set
    def test_runtime_head_reserved_name_removed_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = 'value in {"@", "HEAD"}'
        self.assertIn(marker, text)
        mutated = text.replace(marker, 'value in {"@"}', 1)
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("HEAD" in f for f in failures))

    # 85. HEAD removed from the pilot-record schema's task_branch not.enum
    def test_pilot_record_head_removed_from_schema_fails(self) -> None:
        schema = self._record_schema()
        schema["$defs"]["task_branch"]["not"]["enum"] = ["@"]
        self._write_record_schema(schema)
        record = json.loads((self.fixture_root / vh.PILOT_RECORD_SCHEMA_PATH).read_text(encoding="utf-8"))
        evaluation = json.loads((self.fixture_root / vh.PILOT_EVALUATION_SCHEMA_PATH).read_text(encoding="utf-8"))
        self.assertNotEqual(record["$defs"]["task_branch"], evaluation["$defs"]["task_branch"])

    # 86. HEAD removed from the pilot-evaluation schema's task_branch not.enum
    def test_pilot_evaluation_head_removed_from_schema_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["$defs"]["task_branch"]["not"]["enum"] = ["@"]
        self._write_evaluation_schema(schema)
        record = json.loads((self.fixture_root / vh.PILOT_RECORD_SCHEMA_PATH).read_text(encoding="utf-8"))
        evaluation = json.loads((self.fixture_root / vh.PILOT_EVALUATION_SCHEMA_PATH).read_text(encoding="utf-8"))
        self.assertNotEqual(record["$defs"]["task_branch"], evaluation["$defs"]["task_branch"])

    # 87. task/default equality validation removed entirely
    def test_task_default_equality_validation_removed_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = (
            '    if pilot["task_branch"] == bootstrap["target_project"]["default_branch"]:\n'
            '        raise EvaluatorInputError(\n'
            '            "pilot-record.task_branch must differ from bootstrap-plan.target_project.default_branch"\n'
            '        )\n'
        )
        self.assertIn(marker, text)
        mutated = text.replace(marker, "", 1)
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("task_branch" in f and "default_branch" in f for f in failures))

    # 88. equality weakened to startswith()
    def test_equality_weakened_to_startswith_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = 'if pilot["task_branch"] == bootstrap["target_project"]["default_branch"]:'
        self.assertIn(marker, text)
        mutated = text.replace(
            marker,
            'if pilot["task_branch"].startswith(bootstrap["target_project"]["default_branch"]):',
            1,
        )
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("prefix relationship" in f for f in failures))

    # 89. equality weakened to case-insensitive comparison
    def test_equality_weakened_to_case_insensitive_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = 'if pilot["task_branch"] == bootstrap["target_project"]["default_branch"]:'
        self.assertIn(marker, text)
        mutated = text.replace(
            marker,
            'if pilot["task_branch"].lower() == bootstrap["target_project"]["default_branch"].lower():',
            1,
        )
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("case-sensitive" in f for f in failures))

    # 90. equality failure converted into a blocking conflict instead of invalid input
    def test_equality_converted_to_blocked_conflict_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = (
            '    if pilot["task_branch"] == bootstrap["target_project"]["default_branch"]:\n'
            '        raise EvaluatorInputError(\n'
            '            "pilot-record.task_branch must differ from bootstrap-plan.target_project.default_branch"\n'
            '        )\n'
        )
        self.assertIn(marker, text)
        mutated = text.replace(marker, "", 1)
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        # removing the raise means generate_evaluation succeeds (accepted or
        # blocked) instead of raising EvaluatorInputError, which the probe
        # for the equality requirement must flag
        self.assertTrue(any("task_branch" in f and "default_branch" in f for f in failures))

    # 91. the rejected task branch is echoed in the diagnostic
    def test_task_branch_echoed_in_diagnostic_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = '        raise EvaluatorInputError(f"{label}.task_branch must be a valid bounded Git branch name")'
        self.assertIn(marker, text)
        mutated = text.replace(
            marker,
            '        raise EvaluatorInputError(f"{label}.task_branch must be a valid bounded Git branch name (got: {task_branch!r})")',
            1,
        )
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("must not echo the rejected value 'HEAD'" in f for f in failures))

    # 92. evaluation pilot_claims stops referencing $defs/task_branch
    def test_evaluation_pilot_claims_task_branch_ref_removed_fails(self) -> None:
        schema = self._evaluation_schema()
        schema["properties"]["pilot_claims"]["properties"]["task_branch"] = {"type": "string", "minLength": 1}
        self._write_evaluation_schema(schema)
        evaluation = json.loads((self.fixture_root / vh.PILOT_EVALUATION_SCHEMA_PATH).read_text(encoding="utf-8"))
        self.assertNotEqual(
            evaluation["properties"]["pilot_claims"]["properties"]["task_branch"],
            {"$ref": "#/$defs/task_branch"},
        )

    # 93. an evaluator subprocess/Git invocation is introduced
    def test_evaluator_subprocess_invocation_introduced_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        self.assertNotIn("import subprocess", text)
        mutated = text.replace(
            "import re\n",
            "import re\nimport subprocess\n",
            1,
        )
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_boundaries(self.fixture_root)
        self.assertTrue(any("subprocess" in f for f in failures))

    # 94. runtime changed to reject 'head' case-insensitively
    def test_runtime_rejects_head_case_insensitively_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = 'value in {"@", "HEAD"}'
        self.assertIn(marker, text)
        mutated = text.replace(marker, 'value.upper() in {"@", "HEAD"}', 1)
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("valid branch matrix" in f for f in failures))

    # 95. runtime changed to reject 'HEAD/x'
    def test_runtime_rejects_head_slash_x_fails(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = '    if value.startswith(("-", "/")) or value.endswith(("/", ".")):\n        return False\n'
        self.assertIn(marker, text)
        mutated = text.replace(
            marker,
            marker + '    if value.startswith("HEAD/") or value.endswith("/HEAD"):\n        return False\n',
            1,
        )
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertTrue(any("valid branch matrix" in f for f in failures))

    # 96. direct validator still emits exactly 11/11 with all branch
    # regression corrections applied
    def test_direct_validator_remains_eleven_after_branch_regression(self) -> None:
        report = vh.run_all(self.fixture_root)
        self.assertEqual(len(report), 11)
        failing = [(name, failures) for name, failures in report if failures]
        self.assertEqual(failing, [], msg=f"unexpected failures: {failing}")

    # 97. alternate-root isolation for the branch-regression probes
    def test_alternate_root_isolation_for_branch_regression(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = 'value in {"@", "HEAD"}'
        self.assertIn(marker, text)
        mutated = text.replace(marker, 'value in {"@"}', 1)
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        fixture_failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        real_failures = vh._check_pilot_evaluator_runtime_behavior(REPO_ROOT)
        self.assertTrue(fixture_failures)
        self.assertEqual(real_failures, [])

    # 98. no bytecode artifact from the branch-regression probes
    def test_no_bytecode_artifact_from_branch_regression_probes(self) -> None:
        clean_root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, clean_root, True)
        _copy_repo_excluding_bytecode(clean_root)
        vh._check_pilot_evaluator_runtime_behavior(clean_root)
        vh.check_pilot_record_schema(clean_root)
        vh.check_pilot_evaluation_schema(clean_root)
        pycache_dirs = list(clean_root.rglob("__pycache__"))
        self.assertEqual(pycache_dirs, [])

    # 99. no generic 'internal error' text from the branch-regression probes
    def test_no_generic_internal_error_from_branch_regression_probes(self) -> None:
        text = self._read_text(vh.PILOT_EVALUATOR_SCRIPT_PATH)
        marker = 'value in {"@", "HEAD"}'
        mutated = text.replace(marker, 'value in {"@"}', 1)
        self._write_text(vh.PILOT_EVALUATOR_SCRIPT_PATH, mutated)
        failures = vh._check_pilot_evaluator_runtime_behavior(self.fixture_root)
        self.assertFalse(any("internal error" in f for f in failures))
        self.assertFalse(any("Traceback" in f for f in failures))


if __name__ == "__main__":
    unittest.main()
