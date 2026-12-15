# harness-ci-platforms: macos windows
"""Focused tests for scripts/install_embedded_harness.py.

Every apply-mode test operates on isolated, synthetic temporary Git
repositories created under the system temporary directory. No test installs
into, reads, or mutates a real target project, and no test performs network
access: the synthetic remotes are local configuration values only, never
contacted.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import hashlib
import io
import json
import os
import pathlib
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from typing import Dict, List, Optional, Sequence
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import install_embedded_harness as installer  # noqa: E402
import plan_target_project_bootstrap_adoption as bootstrap_planner  # noqa: E402

INSTALLER_SCRIPT = REPO_ROOT / "scripts" / "install_embedded_harness.py"
REQUEST_SCHEMA_PATH = REPO_ROOT / "schemas" / "embedded-harness-installation-request.schema.json"
REPORT_SCHEMA_PATH = REPO_ROOT / "schemas" / "embedded-harness-installation-report.schema.json"
REQUEST_EXAMPLE_PATH = REPO_ROOT / "examples" / "embedded-harness-installation-request.example.json"
REPORT_EXAMPLE_PATH = REPO_ROOT / "examples" / "embedded-harness-installation-report.example.json"
BOOTSTRAP_PLAN_SCHEMA_PATH = REPO_ROOT / "schemas" / "target-project-bootstrap-adoption-plan.schema.json"
CORE_ONLY_ADAPTATION_PLAN_EXAMPLE_PATH = REPO_ROOT / "examples" / "core-only-adaptation-plan.example.json"
PROJECT_ADOPTION_ASSURANCE_EXAMPLE_PATH = REPO_ROOT / "examples" / "project-adoption-assurance.example.json"

IS_WINDOWS = sys.platform == "win32"
WRITE_TRACKER = installer._WindowsWriteTracker if IS_WINDOWS else installer._WriteTracker


def _can_create_symlinks() -> bool:
    """Windows needs Developer Mode or elevation to create symlinks."""
    probe = pathlib.Path(tempfile.mkdtemp(prefix="symlink-probe-"))
    try:
        (probe / "link").symlink_to(probe / "target")
        return True
    except OSError:
        return False
    finally:
        shutil.rmtree(probe, ignore_errors=True)


requires_symlinks = unittest.skipUnless(
    _can_create_symlinks(), "this host cannot create symlinks (Windows without Developer Mode or elevation)"
)
def _remove_tree(path: pathlib.Path) -> None:
    """`shutil.rmtree` that also removes Git's read-only object files on Windows."""
    if IS_WINDOWS:
        for entry in path.rglob("*"):
            if entry.is_file():
                os.chmod(entry, stat.S_IWRITE)
    shutil.rmtree(path)


posix_descriptor_primitives = unittest.skipIf(
    IS_WINDOWS, "exercises POSIX descriptor primitives (O_DIRECTORY, dir_fd) that Windows does not provide"
)

HARNESS_REPOSITORY = "example/harness-repository"
TARGET_REPOSITORY = "example/core-only-target-project"
HARNESS_VERSION = "0.1.0-dev.99"
TASK_BRANCH = "agent/example-core-only-installation"
DEFAULT_BRANCH = "main"

BUNDLE_SOURCE_FILES = tuple(
    spec.source for spec in installer.ARTIFACT_SPECS if spec.source is not None
)

COMMON_MANAGED_ARTIFACTS = frozenset({
    "PROJECT_RULES.md",
    ".ai-harness-SECURITY_BOUNDARIES.md",
    ".ai-harness-VALIDATION.md",
    ".ai-harness-DELIVERY.md",
    ".ai-harness-FAILURE.md",
    ".ai-harness-CONTEXT_EFFICIENCY.md",
    ".ai-harness-WORKFLOW_ROUTING.md",
    ".ai-harness-OBSERVABILITY.md",
    ".ai-harness-task-run-record.schema.json",
    ".ai-harness-record_task_run.py",
    ".ai-harness-evaluate_task_runs.py",
    ".ai-harness-OWNERSHIP.md",
    ".ai-harness-check_target_agent_readiness.py",
    ".ai-harness-target-project-agent-readiness.schema.json",
    ".ai-harness-adaptation.json",
    ".ai-harness-provenance.json",
    ".ai-harness-installation.json",
})
CLAUDE_MANAGED_ARTIFACTS = COMMON_MANAGED_ARTIFACTS | {"CLAUDE.md"}
CODEX_MANAGED_ARTIFACTS = COMMON_MANAGED_ARTIFACTS | {"AGENTS.md"}
BOTH_MANAGED_ARTIFACTS = COMMON_MANAGED_ARTIFACTS | {"AGENTS.md", "CLAUDE.md"}


def expected_managed_artifacts(selected_agents: Sequence[str]) -> frozenset[str]:
    if tuple(selected_agents) == ("claude",):
        return CLAUDE_MANAGED_ARTIFACTS
    if tuple(selected_agents) == ("codex",):
        return CODEX_MANAGED_ARTIFACTS
    if tuple(selected_agents) == ("claude", "codex"):
        return BOTH_MANAGED_ARTIFACTS
    raise AssertionError(f"unexpected synthetic selected agents: {selected_agents!r}")


# ---------------------------------------------------------------------------
# Complete JSON Schema evaluator
# ---------------------------------------------------------------------------


def _resolve_schema_ref(schema_root: dict, ref: str) -> dict:
    assert ref.startswith("#/"), f"only local refs are supported, got {ref!r}"
    node: object = schema_root
    for part in ref[2:].split("/"):
        node = node[part]  # type: ignore[index]
    assert isinstance(node, dict)
    return node


_TYPE_CHECKS = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
}


def _equal(instance: object, expected: object) -> bool:
    """JSON equality that never conflates a boolean with 0 or 1."""
    if isinstance(expected, bool) != isinstance(instance, bool):
        return False
    return instance == expected


def _schema_errors(instance, schema: dict, schema_root: dict, path: str = "$") -> List[str]:
    """A standard-library-only evaluator for the Draft 2020-12 keyword
    subset this repository's schemas use.

    It walks the entire schema document, including every `allOf` branch
    together, rather than re-implementing or hand-extracting any single
    branch, so tests exercise the actual combined schema semantics. It adds
    no dependency and is not a general-purpose JSON Schema implementation.
    """
    import re as _re

    errors: List[str] = []
    if "$ref" in schema:
        # Draft 2020-12: `$ref` alongside other keywords is an independent
        # subschema applied to the same instance, not a merge or override of
        # sibling keywords. Evaluating it separately keeps a sibling
        # `properties` from narrowing the referenced schema's own
        # `additionalProperties` allowlist.
        errors.extend(
            _schema_errors(instance, _resolve_schema_ref(schema_root, schema["$ref"]), schema_root, path)
        )

    if "const" in schema and not _equal(instance, schema["const"]):
        errors.append(f"{path}: expected const {schema['const']!r}, got {instance!r}")
    if "enum" in schema and not any(_equal(instance, option) for option in schema["enum"]):
        errors.append(f"{path}: {instance!r} not in enum {schema['enum']!r}")
    if "type" in schema:
        expected_types = schema["type"]
        if isinstance(expected_types, str):
            expected_types = [expected_types]
        if not any(_TYPE_CHECKS[name](instance) for name in expected_types if name in _TYPE_CHECKS):
            errors.append(f"{path}: expected type {schema['type']!r}, got {type(instance).__name__}")
    if "pattern" in schema and isinstance(instance, str):
        if _re.search(schema["pattern"], instance) is None:
            errors.append(f"{path}: does not match pattern {schema['pattern']!r}")
    if "minLength" in schema and isinstance(instance, str) and len(instance) < schema["minLength"]:
        errors.append(f"{path}: string shorter than minLength {schema['minLength']}")
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: array shorter than minItems {schema['minItems']}")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: array longer than maxItems {schema['maxItems']}")
        if schema.get("uniqueItems") is True:
            seen: List[object] = []
            for item in instance:
                if any(_equal(item, other) for other in seen):
                    errors.append(f"{path}: array items are not unique")
                    break
                seen.append(item)
        if "items" in schema:
            for index, item in enumerate(instance):
                errors.extend(_schema_errors(item, schema["items"], schema_root, f"{path}[{index}]"))
        if "contains" in schema:
            if not any(
                not _schema_errors(item, schema["contains"], schema_root, path) for item in instance
            ):
                errors.append(f"{path}: no array item matched 'contains'")
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"{path}: missing required property {key!r}")
        for key, subschema in schema.get("properties", {}).items():
            if key in instance:
                errors.extend(_schema_errors(instance[key], subschema, schema_root, f"{path}.{key}"))
        if schema.get("additionalProperties") is False:
            allowed = set(schema.get("properties", {}).keys())
            for key in instance:
                if key not in allowed:
                    errors.append(f"{path}: unexpected additional property {key!r}")
    if "allOf" in schema:
        for subschema in schema["allOf"]:
            errors.extend(_schema_errors(instance, subschema, schema_root, path))
    if "anyOf" in schema:
        if not any(not _schema_errors(instance, sub, schema_root, path) for sub in schema["anyOf"]):
            errors.append(f"{path}: none of the anyOf branches matched")
    if "not" in schema and not _schema_errors(instance, schema["not"], schema_root, path):
        errors.append(f"{path}: instance unexpectedly matched 'not'")
    if "if" in schema:
        if not _schema_errors(instance, schema["if"], schema_root, path):
            if "then" in schema:
                errors.extend(_schema_errors(instance, schema["then"], schema_root, path))
        elif "else" in schema:
            errors.extend(_schema_errors(instance, schema["else"], schema_root, path))
    return errors


def validate_against(instance: object, schema: dict) -> List[str]:
    """Validate against a complete real schema document, not a fragment."""
    return _schema_errors(instance, schema, schema)


# ---------------------------------------------------------------------------
# Synthetic fixture construction
# ---------------------------------------------------------------------------


def _git(repo: pathlib.Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")},
    )
    return completed.stdout


def _init_repository(path: pathlib.Path, remote_identity: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "symbolic-ref", "HEAD", f"refs/heads/{DEFAULT_BRANCH}")
    _git(path, "config", "user.email", "fixture@example.invalid")
    _git(path, "config", "user.name", "Harness Fixture")
    _git(path, "config", "commit.gpgsign", "false")
    _git(path, "config", "core.autocrlf", "false")
    _git(path, "remote", "add", "origin", f"https://example.invalid/{remote_identity}.git")


class InstallerFixtureMixin:
    """Builds an isolated synthetic harness checkout, target repository, and
    a fully chained set of source documents for one test."""

    def setUp(self) -> None:  # noqa: D401
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = pathlib.Path(self._tmp.name)
        self.harness_root = self.base / "harness"
        self.target_root = self.base / "target"
        self.doc_root = self.base / "documents"
        self.doc_root.mkdir(parents=True, exist_ok=True)

    # -- synthetic repositories ------------------------------------------------

    def build_harness(self) -> str:
        """Build a synthetic harness checkout containing every path this
        installer pins and verifies byte-for-byte
        (`installer.PINNED_SOURCE_PATHS`): the bundle templates, the
        readiness script and schema, and all four input-document schemas —
        not just the bundle templates. Missing any of these from the
        fixture would make every test fail at the provenance-verification
        step rather than reaching the behavior under test."""
        _init_repository(self.harness_root, HARNESS_REPOSITORY)
        for relative in installer.PINNED_SOURCE_PATHS:
            if relative == installer.VERSION_FILE_PATH:
                continue
            destination = self.harness_root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO_ROOT / relative, destination)
        (self.harness_root / installer.VERSION_FILE_PATH).write_text(
            HARNESS_VERSION + "\n", encoding="utf-8", newline="\n"
        )
        _git(self.harness_root, "add", "--", *installer.PINNED_SOURCE_PATHS)
        _git(self.harness_root, "commit", "-q", "-m", "synthetic harness checkout")
        self.harness_head = _git(self.harness_root, "rev-parse", "HEAD").strip()
        return self.harness_head

    def build_target(self, extra_files: Optional[Dict[str, str]] = None) -> str:
        _init_repository(self.target_root, TARGET_REPOSITORY)
        (self.target_root / "README.md").write_text("# synthetic target\n", encoding="utf-8", newline="\n")
        paths = ["README.md"]
        for relative, content in (extra_files or {}).items():
            path = self.target_root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
            paths.append(relative)
        _git(self.target_root, "add", "--", *paths)
        _git(self.target_root, "commit", "-q", "-m", "synthetic target baseline")
        _git(self.target_root, "checkout", "-q", "-b", TASK_BRANCH)
        self.target_head = _git(self.target_root, "rev-parse", "HEAD").strip()
        return self.target_head

    def commit_target_symlink(self, link_relative: str, external_target: pathlib.Path) -> None:
        """Commit a symlink inside the target so the worktree stays clean."""
        link_path = self.target_root / link_relative
        link_path.parent.mkdir(parents=True, exist_ok=True)
        link_path.symlink_to(external_target)
        _git(self.target_root, "add", "--", link_relative)
        _git(self.target_root, "commit", "-q", "-m", "synthetic symlink")

    # -- source documents -----------------------------------------------------

    def build_documents(
        self,
        harness_head: str,
        target_head: str,
        *,
        selected_agents: Sequence[str] = ("claude", "codex"),
        managed_paths: Optional[Sequence[str]] = None,
        protected_resources: Optional[Sequence[str]] = None,
        adaptation_mutate=None,
        bootstrap_mutate=None,
        pilot_mutate=None,
        request_mutate=None,
    ) -> Dict[str, pathlib.Path]:
        def target_project() -> dict:
            return {
                "repository": TARGET_REPOSITORY,
                "default_branch": DEFAULT_BRANCH,
                "project_kind": "service",
                "observed_commit": target_head,
            }

        def request_target_project() -> dict:
            """The installation-request's leaner target_project shape: no
            commit field of its own. `expected_target_base_commit` is the
            request's only commit representation."""
            return {
                "repository": TARGET_REPOSITORY,
                "default_branch": DEFAULT_BRANCH,
                "project_kind": "service",
            }

        def default_policy_bindings() -> list:
            """One declaration per policy-bearing role, covering all four
            binding kinds so the common fixture exercises each validation
            branch rather than only the simplest one."""
            return [
                {"role": "context-efficiency-policy", "binding": "embedded-in-procedure",
                 "procedure_path": "docs/project-local-authority.md"},
                {"role": "delivery-policy", "binding": "not-applicable",
                 "reason_code": "no-git-remote"},
                {"role": "failure-policy", "binding": "reviewer-asserted",
                 "note": "Escalation follows this project's own runbook."},
                {"role": "observability-policy", "binding": "enforced-by-hook",
                 "hook_event": "SessionStart"},
                {"role": "ownership-record", "binding": "embedded-in-procedure",
                 "procedure_path": "docs/project-local-authority.md"},
                {"role": "security-boundaries", "binding": "embedded-in-procedure",
                 "procedure_path": "docs/project-local-authority.md"},
                {"role": "validation-policy", "binding": "not-applicable",
                 "reason_code": "no-automated-validation"},
                {"role": "workflow-routing-policy", "binding": "embedded-in-procedure",
                 "procedure_path": "docs/project-local-authority.md"},
            ]

        def harness_source() -> dict:
            return {
                "repository": HARNESS_REPOSITORY,
                "version": HARNESS_VERSION,
                "commit": harness_head,
            }

        adaptation = json.loads(
            (REPO_ROOT / "examples" / "core-only-adaptation-plan.example.json").read_text(encoding="utf-8")
        )
        adaptation["harness_source"] = harness_source()
        adaptation["target_project"] = target_project()
        adaptation["managed_paths"] = list(
            managed_paths if managed_paths is not None
            else sorted(expected_managed_artifacts(selected_agents))
        )
        adaptation["protected_resources"] = list(
            protected_resources if protected_resources is not None else ["README.md"]
        )
        adaptation["planned_actions"] = []
        if adaptation_mutate is not None:
            adaptation_mutate(adaptation)
        adaptation_digest = installer.sha256_hex(installer.canonical_json_bytes(adaptation))

        bootstrap = json.loads(
            (REPO_ROOT / "examples" / "target-project-bootstrap-adoption-plan.example.json").read_text(
                encoding="utf-8"
            )
        )
        bootstrap["harness_source"] = harness_source()
        bootstrap["target_project"] = target_project()
        bootstrap["managed_paths"] = list(adaptation["managed_paths"])
        bootstrap["protected_resources"] = list(adaptation["protected_resources"])
        bootstrap["source"]["adaptation_plan_sha256"] = adaptation_digest
        if bootstrap_mutate is not None:
            bootstrap_mutate(bootstrap)
        bootstrap_digest = installer.sha256_hex(installer.canonical_json_bytes(bootstrap))

        pilot = json.loads(
            (REPO_ROOT / "examples" / "target-project-pilot-evaluation.example.json").read_text(
                encoding="utf-8"
            )
        )
        pilot["target_project"] = target_project()
        pilot["source"]["bootstrap_adoption_plan_sha256"] = bootstrap_digest
        if pilot_mutate is not None:
            pilot_mutate(pilot)
        pilot_digest = installer.sha256_hex(installer.canonical_json_bytes(pilot))

        request = {
            "$schema": "../schemas/embedded-harness-installation-request.schema.json",
            "schema_version": 2,
            "mode": "embedded-harness-installation-request",
            "operation": "installation-request",
            "installation_scope": "core-only",
            "source": {
                "adaptation_plan_sha256": adaptation_digest,
                "bootstrap_adoption_plan_sha256": bootstrap_digest,
                "pilot_evaluation_sha256": pilot_digest,
            },
            "harness_source": harness_source(),
            "target_project": request_target_project(),
            "target_task_branch": TASK_BRANCH,
            "expected_target_base_commit": target_head,
            "project_local_authority_path": "docs/project-local-authority.md",
            "selected_agents": sorted(selected_agents),
            "policy_bindings": default_policy_bindings(),
            "ownership": {
                "installed_files_owner": "target-project",
                "configuration_owner": "target-project",
            },
            "overwrite_policy": {
                "overwrite_existing": False,
                "merge_existing": False,
                "delete_existing": False,
                "automatic_upgrade": False,
            },
        }
        if request_mutate is not None:
            request_mutate(request)

        paths: Dict[str, pathlib.Path] = {}
        for name, document in (
            ("adaptation", adaptation), ("bootstrap", bootstrap),
            ("pilot", pilot), ("request", request),
        ):
            path = self.doc_root / f"{name}.json"
            path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
            paths[name] = path
        return paths

    def build_all(self, **kwargs) -> Dict[str, pathlib.Path]:
        target_extra = {
            "docs/project-local-authority.md": "# Synthetic project-local authority\n",
            **(kwargs.pop("target_extra_files", None) or {}),
        }
        harness_head = self.build_harness()
        target_head = self.build_target(target_extra)
        return self.build_documents(harness_head, target_head, **kwargs)

    # -- invocation -----------------------------------------------------------

    def run_installer(self, documents: Dict[str, pathlib.Path], *, apply_mode: bool = False, **kwargs) -> dict:
        return installer.generate_installation(
            self.harness_root, self.target_root, documents["adaptation"], documents["bootstrap"],
            documents["pilot"], documents["request"], apply_mode=apply_mode, **kwargs,
        )

    def run_cli(self, documents: Dict[str, pathlib.Path], *, apply_mode: bool = False):
        argv = [
            sys.executable, str(INSTALLER_SCRIPT),
            "--harness-root", str(self.harness_root),
            "--target-root", str(self.target_root),
            "--adaptation-plan", str(documents["adaptation"]),
            "--bootstrap-plan", str(documents["bootstrap"]),
            "--pilot-evaluation", str(documents["pilot"]),
            "--installation-request", str(documents["request"]),
        ]
        if apply_mode:
            argv.append("--apply")
        return subprocess.run(
            argv, capture_output=True, text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )

    # -- observation ----------------------------------------------------------

    def snapshot_target(self) -> Dict[str, bytes]:
        return {
            str(path.relative_to(self.target_root)): path.read_bytes()
            for path in sorted(self.target_root.rglob("*"))
            if path.is_file() and ".git" not in path.relative_to(self.target_root).parts
        }

    def target_entries(self) -> List[str]:
        return sorted(
            path.relative_to(self.target_root).as_posix()
            for path in self.target_root.rglob("*")
            if ".git" not in path.relative_to(self.target_root).parts
        )


# ---------------------------------------------------------------------------
# Input and provenance
# ---------------------------------------------------------------------------


class InputAndProvenanceTests(InstallerFixtureMixin, unittest.TestCase):
    def test_valid_core_only_chain_plans_successfully(self) -> None:
        documents = self.build_all()
        report = self.run_installer(documents)
        self.assertEqual(report["result"], "planned")
        self.assertFalse(report["blocked"])
        self.assertEqual(report["conflicts"], [])
        self.assertTrue(report["dry_run"])

    def test_project_local_authority_is_bound_into_initial_rendered_rules(self) -> None:
        documents = self.build_all()
        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "installed")
        self.assertEqual(report["project_local_authority_path"], "docs/project-local-authority.md")
        rules = (self.target_root / "PROJECT_RULES.md").read_text(encoding="utf-8")
        self.assertIn("[project-local authority](docs/project-local-authority.md)", rules)
        ownership = (self.target_root / ".ai-harness-OWNERSHIP.md").read_text(encoding="utf-8")
        self.assertIn("(.ai-harness-installation.json)", ownership)
        self.assertIn("(.ai-harness-adaptation.json)", ownership)
        self.assertIn("(.ai-harness-provenance.json)", ownership)

    def test_policy_bindings_are_retained_in_the_installation_record(self) -> None:
        """The drift check must not depend on the operator still holding the
        original request document: the target carries its own declaration."""
        documents = self.build_all()
        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "installed")
        record = json.loads(
            (self.target_root / ".ai-harness-installation.json").read_text(encoding="utf-8")
        )
        declaration = record["policy_bindings"]
        self.assertEqual(declaration["mode"], "declared-policy-binding-set")
        self.assertEqual(
            sorted(entry["role"] for entry in declaration["bindings"]),
            sorted(installer.POLICY_BEARING_ROLES),
        )
        self.assertEqual(
            [entry["role"] for entry in declaration["bindings"]],
            sorted(entry["role"] for entry in declaration["bindings"]),
            "retained bindings must be deterministically ordered",
        )

    def test_policy_bearing_roles_are_a_subset_of_installed_roles(self) -> None:
        installed_roles = {spec.role for spec in installer.ARTIFACT_SPECS}
        self.assertTrue(installer.POLICY_BEARING_ROLES <= installed_roles)
        self.assertEqual(len(installer.ARTIFACT_SPECS), 19)

    def test_project_local_authority_path_rejects_unsafe_or_non_markdown_input(self) -> None:
        documents = self.build_all()
        request = json.loads(documents["request"].read_text(encoding="utf-8"))
        for value in ("/absolute.md", "../escape.md", "docs\\windows.md", "C:/drive.md", "docs/not-markdown.txt"):
            with self.subTest(value=value):
                request["project_local_authority_path"] = value
                with self.assertRaisesRegex(installer.InstallerInputError, "project_local_authority_path"):
                    installer.validate_installation_request("installation-request", request)

    def test_project_local_authority_path_requires_existing_regular_file(self) -> None:
        documents = self.build_all(request_mutate=lambda request: request.__setitem__(
            "project_local_authority_path", "docs/missing-authority.md"
        ))
        with self.assertRaisesRegex(installer.InstallerInputError, "existing regular file"):
            self.run_installer(documents)

    @requires_symlinks
    def test_project_local_authority_path_rejects_symlink(self) -> None:
        external = self.base / "outside-authority.md"
        external.write_text("# external\n", encoding="utf-8", newline="\n")
        self.build_harness()
        self.build_target({"docs/project-local-authority.md": "# authority\n"})
        authority = self.target_root / "docs/project-local-authority.md"
        authority.unlink()
        authority.symlink_to(external)
        _git(self.target_root, "add", "--", "docs/project-local-authority.md")
        _git(self.target_root, "commit", "-q", "-m", "synthetic authority symlink")
        target_head = _git(self.target_root, "rev-parse", "HEAD").strip()
        documents = self.build_documents(self.harness_head, target_head)
        with self.assertRaisesRegex(installer.InstallerInputError, "must not traverse or name a symlink"):
            self.run_installer(documents)

    def test_project_local_authority_path_rejects_planned_artifact_collision(self) -> None:
        documents = self.build_all(request_mutate=lambda request: request.__setitem__(
            "project_local_authority_path", "PROJECT_RULES.md"
        ))
        with self.assertRaisesRegex(installer.InstallerInputError, "conflicts with a planned installer artifact"):
            self.run_installer(documents)

    def test_profile_aware_chain_rejected(self) -> None:
        def mutate(adaptation):
            adaptation["mode"] = "profile-aware"

        documents = self.build_all(adaptation_mutate=mutate)
        with self.assertRaises(installer.InstallerInputError):
            self.run_installer(documents)

    def test_non_empty_selected_profiles_rejected(self) -> None:
        def mutate(adaptation):
            adaptation["selected_profiles"] = [
                {"profile_id": "python", "profile_version": "0.1.0", "selection_evidence": ["example"]}
            ]

        documents = self.build_all(adaptation_mutate=mutate)
        with self.assertRaisesRegex(installer.InstallerInputError, "selected_profiles"):
            self.run_installer(documents)

    def test_blocked_adaptation_plan_blocks_without_writes(self) -> None:
        def mutate(adaptation):
            adaptation["blocked"] = True

        documents = self.build_all(adaptation_mutate=mutate)
        before = self.target_entries()
        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "blocked")
        self.assertFalse(report["writes_attempted"])
        self.assertIn("source-adaptation-plan-blocked", {c["code"] for c in report["conflicts"]})
        self.assertEqual(self.target_entries(), before)

    def test_blocked_bootstrap_plan_blocks(self) -> None:
        def mutate(bootstrap):
            bootstrap["blocked"] = True
            # The real bootstrap-plan schema requires a non-empty
            # `conflicts` whenever `blocked` is true.
            bootstrap["conflicts"] = [
                {
                    "code": "assurance-level-below-minimum",
                    "source": "assurance-contract",
                    "subject": "standard",
                    "reason": "example only: assurance classification below minimum",
                }
            ]

        documents = self.build_all(bootstrap_mutate=mutate)
        report = self.run_installer(documents)
        self.assertEqual(report["result"], "blocked")
        self.assertIn("source-bootstrap-plan-blocked", {c["code"] for c in report["conflicts"]})

    # A schema-valid "blocked" pilot evaluation: the real pilot-evaluation
    # schema ties `decision`, `blocked`, `conflicts`, and
    # `installer_eligibility` together (decision=="blocked" requires
    # blocked=true, at least one conflict, and installer_eligibility ==
    # "not-eligible"), so a hand-built "blocked" mutation must supply all
    # four consistently to remain schema-valid.
    @staticmethod
    def _mark_pilot_blocked(pilot: dict) -> None:
        pilot["decision"] = "blocked"
        pilot["blocked"] = True
        pilot["installer_eligibility"] = "not-eligible"
        pilot["conflicts"] = [
            {
                "code": "diff-review-not-approved",
                "source": "pilot-record",
                "subject": "diff_review",
                "reason": "example only: diff review was not approved",
            }
        ]

    def test_non_accepted_pilot_evaluation_blocks(self) -> None:
        documents = self.build_all(pilot_mutate=self._mark_pilot_blocked)
        report = self.run_installer(documents)
        self.assertEqual(report["result"], "blocked")
        self.assertIn("source-pilot-evaluation-not-accepted", {c["code"] for c in report["conflicts"]})

    def test_ineligible_installer_eligibility_blocks(self) -> None:
        """`installer_eligibility` is restricted by the real schema to
        exactly `"eligible-for-separate-installer-task"` or
        `"not-eligible"`, and the schema itself ties `"not-eligible"` to a
        `decision: "blocked"` evaluation — so the only schema-valid way to
        exercise a non-eligible value is the same fully-consistent
        "blocked" shape used above."""
        documents = self.build_all(pilot_mutate=self._mark_pilot_blocked)
        report = self.run_installer(documents)
        self.assertEqual(report["result"], "blocked")
        self.assertIn("source-pilot-evaluation-not-accepted", {c["code"] for c in report["conflicts"]})

    def test_source_digest_mismatch_rejected(self) -> None:
        def mutate(request):
            request["source"]["adaptation_plan_sha256"] = "0" * 64

        documents = self.build_all(request_mutate=mutate)
        with self.assertRaisesRegex(installer.InstallerInputError, "adaptation_plan_sha256"):
            self.run_installer(documents)

    def test_bootstrap_chain_digest_mismatch_rejected(self) -> None:
        documents = self.build_all()
        bootstrap = json.loads(documents["bootstrap"].read_text(encoding="utf-8"))
        bootstrap["source"]["adaptation_plan_sha256"] = "1" * 64
        documents["bootstrap"].write_text(json.dumps(bootstrap, indent=2) + "\n", encoding="utf-8", newline="\n")
        with self.assertRaises(installer.InstallerInputError):
            self.run_installer(documents)

    def test_bootstrap_plan_schema_version_1_rejected(self) -> None:
        """mutation_scope-derived applicability semantics make a version-1
        bootstrap plan non-interchangeable with the current contract; the
        installer must reject it, not reinterpret it."""
        documents = self.build_all()
        bootstrap = json.loads(documents["bootstrap"].read_text(encoding="utf-8"))
        self.assertEqual(bootstrap["schema_version"], 2)
        bootstrap["schema_version"] = 1
        documents["bootstrap"].write_text(json.dumps(bootstrap, indent=2) + "\n", encoding="utf-8", newline="\n")
        with self.assertRaises(installer.InstallerInputError):
            self.run_installer(documents)

    def test_bootstrap_plan_schema_version_2_accepted(self) -> None:
        documents = self.build_all()
        report = self.run_installer(documents)
        self.assertIn(report["result"], ("planned", "blocked"))

    def test_harness_repository_mismatch_rejected(self) -> None:
        documents = self.build_all()
        _git(self.harness_root, "remote", "set-url", "origin", "https://example.invalid/other/harness.git")
        with self.assertRaisesRegex(installer.InstallerInputError, "harness-root repository identity"):
            self.run_installer(documents)

    def test_harness_head_mismatch_rejected(self) -> None:
        documents = self.build_all()
        (self.harness_root / "extra.txt").write_text("drift\n", encoding="utf-8", newline="\n")
        _git(self.harness_root, "add", "--", "extra.txt")
        _git(self.harness_root, "commit", "-q", "-m", "harness drift")
        with self.assertRaisesRegex(installer.InstallerInputError, "HEAD does not match"):
            self.run_installer(documents)

    def test_declared_harness_version_mismatch_rejected(self) -> None:
        """The declared harness_source.version disagrees with the actual
        pinned VERSION content, while identity and HEAD both stay correct
        (isolating the version-content check itself)."""

        def wrong_version(document):
            document["harness_source"]["version"] = "9.9.9"

        documents = self.build_all(
            adaptation_mutate=wrong_version, bootstrap_mutate=wrong_version, request_mutate=wrong_version,
        )
        with self.assertRaisesRegex(installer.InstallerInputError, "VERSION does not match"):
            self.run_installer(documents)

    def test_uncommitted_version_modification_rejected(self) -> None:
        documents = self.build_all()
        before = self.target_entries()
        (self.harness_root / installer.VERSION_FILE_PATH).write_text("9.9.9\n", encoding="utf-8", newline="\n")
        with self.assertRaisesRegex(installer.InstallerInputError, "does not match the pinned commit"):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_uncommitted_template_modification_rejected(self) -> None:
        """Pinned source bytes: an uncommitted change to a used template is
        rejected before any target write, and the modified bytes are never
        installed."""
        documents = self.build_all()
        before = self.target_entries()
        template_path = self.harness_root / installer.BUNDLE_ROOT / "AGENTS.md.tmpl"
        template_path.write_text(template_path.read_text(encoding="utf-8") + "\ntampered\n", encoding="utf-8", newline="\n")
        with self.assertRaisesRegex(installer.InstallerInputError, "does not match the pinned commit"):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_uncommitted_readiness_script_modification_rejected(self) -> None:
        """Pinned source bytes: an uncommitted change to the readiness
        script is rejected before any target write."""
        documents = self.build_all()
        before = self.target_entries()
        script_path = self.harness_root / installer.READINESS_SCRIPT_PATH
        script_path.write_text(script_path.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8", newline="\n")
        with self.assertRaisesRegex(installer.InstallerInputError, "does not match the pinned commit"):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_uncommitted_readiness_schema_modification_rejected(self) -> None:
        """Pinned source bytes: an uncommitted change to the readiness
        schema is rejected before any target write."""
        documents = self.build_all()
        before = self.target_entries()
        schema_path = self.harness_root / installer.READINESS_SCHEMA_PATH
        data = json.loads(schema_path.read_text(encoding="utf-8"))
        data["title"] = data.get("title", "") + " (tampered)"
        schema_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
        with self.assertRaisesRegex(installer.InstallerInputError, "does not match the pinned commit"):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_uncommitted_input_schema_modification_rejected(self) -> None:
        """Pinned source bytes: an uncommitted change to one consumed input
        schema (the adaptation-plan schema) is rejected before any target
        write."""
        documents = self.build_all()
        before = self.target_entries()
        schema_path = self.harness_root / installer.ADAPTATION_SCHEMA_PATH_ON_DISK
        data = json.loads(schema_path.read_text(encoding="utf-8"))
        data["title"] = data.get("title", "") + " (tampered)"
        schema_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
        with self.assertRaisesRegex(installer.InstallerInputError, "does not match the pinned commit"):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_target_repository_mismatch_rejected(self) -> None:
        documents = self.build_all()
        _git(self.target_root, "remote", "set-url", "origin", "https://example.invalid/other/target.git")
        with self.assertRaisesRegex(installer.InstallerInputError, "target-root repository identity"):
            self.run_installer(documents)

    def test_target_head_mismatch_rejected(self) -> None:
        documents = self.build_all()
        (self.target_root / "drift.txt").write_text("drift\n", encoding="utf-8", newline="\n")
        _git(self.target_root, "add", "--", "drift.txt")
        _git(self.target_root, "commit", "-q", "-m", "target drift")
        with self.assertRaisesRegex(installer.InstallerInputError, "expected_target_base_commit"):
            self.run_installer(documents)

    def test_wrong_branch_rejected(self) -> None:
        documents = self.build_all()
        _git(self.target_root, "checkout", "-q", "-b", "agent/some-other-branch")
        with self.assertRaisesRegex(installer.InstallerInputError, "approved target_task_branch"):
            self.run_installer(documents)

    def test_default_branch_rejected(self) -> None:
        documents = self.build_all()
        _git(self.target_root, "checkout", "-q", DEFAULT_BRANCH)
        with self.assertRaises(installer.InstallerInputError):
            self.run_installer(documents)

    def test_detached_head_rejected(self) -> None:
        documents = self.build_all()
        head = _git(self.target_root, "rev-parse", "HEAD").strip()
        _git(self.target_root, "checkout", "-q", "--detach", head)
        with self.assertRaisesRegex(installer.InstallerInputError, "detached"):
            self.run_installer(documents)

    def test_dirty_target_worktree_rejected(self) -> None:
        documents = self.build_all()
        (self.target_root / "dirty.txt").write_text("uncommitted\n", encoding="utf-8", newline="\n")
        with self.assertRaisesRegex(installer.InstallerInputError, "not clean"):
            self.run_installer(documents)

    def test_target_task_branch_equal_to_default_branch_rejected(self) -> None:
        def mutate(request):
            request["target_task_branch"] = DEFAULT_BRANCH

        documents = self.build_all(request_mutate=mutate)
        with self.assertRaisesRegex(installer.InstallerInputError, "must differ"):
            self.run_installer(documents)

    def test_overwrite_policy_must_forbid_overwriting(self) -> None:
        def mutate(request):
            request["overwrite_policy"]["overwrite_existing"] = True

        documents = self.build_all(request_mutate=mutate)
        with self.assertRaisesRegex(installer.InstallerInputError, "overwrite_existing"):
            self.run_installer(documents)

    def test_target_identity_disagreement_across_documents_rejected(self) -> None:
        def mutate(pilot):
            pilot["target_project"]["project_kind"] = "library"

        documents = self.build_all(pilot_mutate=mutate)
        with self.assertRaisesRegex(installer.InstallerInputError, "target_project"):
            self.run_installer(documents)

    # -- canonical target base commit -----------------------------------------
    #
    # `expected_target_base_commit` is the request's only commit field; it
    # must agree with every upstream layer's own target_project.observed_commit
    # (and, separately, with the target's actual HEAD — already covered by
    # test_target_head_mismatch_rejected). Each of the next three tests
    # diverges exactly one upstream layer's observed_commit from the rest of
    # the chain; whichever check catches it first (the pre-existing
    # cross-document identity check, or the canonical-commit check itself),
    # the outcome required by the contract is the same: rejected, exit 1, no
    # writes.

    _DIVERGENT_COMMIT = "f" * 40

    def test_request_commit_differs_from_adaptation_observed_commit_rejected(self) -> None:
        def mutate(adaptation):
            adaptation["target_project"]["observed_commit"] = self._DIVERGENT_COMMIT

        documents = self.build_all(adaptation_mutate=mutate)
        before = self.target_entries()
        with self.assertRaises(installer.InstallerInputError):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_request_commit_differs_from_bootstrap_observed_commit_rejected(self) -> None:
        def mutate(bootstrap):
            bootstrap["target_project"]["observed_commit"] = self._DIVERGENT_COMMIT

        documents = self.build_all(bootstrap_mutate=mutate)
        before = self.target_entries()
        with self.assertRaises(installer.InstallerInputError):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_request_commit_differs_from_pilot_observed_commit_rejected(self) -> None:
        def mutate(pilot):
            pilot["target_project"]["observed_commit"] = self._DIVERGENT_COMMIT

        documents = self.build_all(pilot_mutate=mutate)
        before = self.target_entries()
        with self.assertRaises(installer.InstallerInputError):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_canonical_commit_check_rejects_consistent_upstream_chain_disagreeing_with_request(self) -> None:
        """All three upstream layers agree with each other (satisfying the
        pre-existing cross-document identity checks) but disagree with the
        request's expected_target_base_commit — isolating the canonical
        target base commit check's own message."""

        def mutate(document):
            document["target_project"]["observed_commit"] = self._DIVERGENT_COMMIT

        documents = self.build_all(
            adaptation_mutate=mutate, bootstrap_mutate=mutate, pilot_mutate=mutate,
        )
        with self.assertRaisesRegex(installer.InstallerInputError, "expected_target_base_commit must equal"):
            self.run_installer(documents)

    def test_consistent_canonical_commit_chain_succeeds(self) -> None:
        """Positive control: a fully consistent chain (already exercised by
        test_valid_core_only_chain_plans_successfully) plans successfully."""
        documents = self.build_all()
        report = self.run_installer(documents)
        self.assertEqual(report["result"], "planned")

    def test_harness_and_target_overlap_rejected(self) -> None:
        documents = self.build_all()
        with self.assertRaisesRegex(installer.InstallerInputError, "overlap|same directory"):
            installer.generate_installation(
                self.harness_root, self.harness_root, documents["adaptation"], documents["bootstrap"],
                documents["pilot"], documents["request"],
            )

    def test_non_git_target_rejected(self) -> None:
        documents = self.build_all()
        _remove_tree(self.target_root / ".git")
        with self.assertRaisesRegex(installer.InstallerInputError, "not a Git repository"):
            self.run_installer(documents)

    def test_repository_identity_parsing_forms(self) -> None:
        self.assertEqual(
            installer.repository_identity_from_remote_url("git@example.invalid:owner/name.git"), "owner/name"
        )
        self.assertEqual(
            installer.repository_identity_from_remote_url("https://example.invalid/owner/name.git"), "owner/name"
        )
        self.assertEqual(
            installer.repository_identity_from_remote_url("https://example.invalid/owner/name/"), "owner/name"
        )
        self.assertIsNone(installer.repository_identity_from_remote_url("name-only"))
        self.assertIsNone(installer.repository_identity_from_remote_url(""))


# ---------------------------------------------------------------------------
# Complete schema validation
# ---------------------------------------------------------------------------


class CompleteSchemaValidationTests(InstallerFixtureMixin, unittest.TestCase):
    """The installer accepts only documents that satisfy their complete
    real schema contracts, not a hand-picked subset of fields. These tests
    exercise that through the real CLI/`generate_installation` entry point,
    against the actual checked-in schema documents (loaded from the
    pinned, verified harness bytes at runtime) — not a fragment
    reimplemented in test code."""

    def test_request_with_extra_command_field_rejected(self) -> None:
        def mutate(request):
            request["command"] = "rm -rf /"

        documents = self.build_all(request_mutate=mutate)
        before = self.target_entries()
        with self.assertRaisesRegex(installer.InstallerInputError, "not permitted by the schema"):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_request_with_extra_secret_field_rejected(self) -> None:
        def mutate(request):
            request["secret"] = "hunter2"

        documents = self.build_all(request_mutate=mutate)
        before = self.target_entries()
        with self.assertRaisesRegex(installer.InstallerInputError, "not permitted by the schema"):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_request_without_policy_bindings_rejected(self) -> None:
        """An installation whose policies nobody has said they will exercise
        is exactly the silently dormant state this field exists to prevent,
        so the declaration is required rather than optional."""

        def mutate(request):
            del request["policy_bindings"]

        documents = self.build_all(request_mutate=mutate)
        before = self.target_entries()
        with self.assertRaises(installer.InstallerInputError):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_request_missing_one_policy_bearing_role_rejected(self) -> None:
        def mutate(request):
            request["policy_bindings"] = [
                entry for entry in request["policy_bindings"]
                if entry["role"] != "security-boundaries"
            ]

        documents = self.build_all(request_mutate=mutate)
        before = self.target_entries()
        with self.assertRaises(installer.InstallerInputError):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_request_with_free_form_exemption_reason_rejected(self) -> None:
        """An exemption stated in prose cannot be re-checked once the target
        changes, so only the closed reason-code set is accepted."""

        def mutate(request):
            for entry in request["policy_bindings"]:
                if entry["binding"] == "not-applicable":
                    entry["reason_code"] = "we decided it does not apply"
                    break

        documents = self.build_all(request_mutate=mutate)
        before = self.target_entries()
        with self.assertRaises(installer.InstallerInputError):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_request_with_two_companion_fields_rejected(self) -> None:
        def mutate(request):
            for entry in request["policy_bindings"]:
                if entry["binding"] == "enforced-by-hook":
                    entry["procedure_path"] = "docs/project-local-authority.md"
                    break

        documents = self.build_all(request_mutate=mutate)
        before = self.target_entries()
        with self.assertRaises(installer.InstallerInputError):
            self.run_installer(documents, apply_mode=True)
        self.assertEqual(self.target_entries(), before)

    def test_request_missing_required_but_semantically_unused_property_rejected(self) -> None:
        """`ownership` is schema-required but is not read by any
        installer-side extraction helper before the complete schema
        validation pass; omitting it must still be rejected."""

        def mutate(request):
            del request["ownership"]

        documents = self.build_all(request_mutate=mutate)
        with self.assertRaisesRegex(installer.InstallerInputError, "missing required property 'ownership'"):
            self.run_installer(documents)

    def test_adaptation_plan_missing_required_schema_property_rejected(self) -> None:
        """`conflicts` is required by the real adaptation-plan schema but is
        never read by `validate_adaptation_plan`'s partial extraction;
        omitting it must still be rejected by the complete schema pass."""

        def mutate(adaptation):
            del adaptation["conflicts"]

        documents = self.build_all(adaptation_mutate=mutate)
        with self.assertRaisesRegex(installer.InstallerInputError, "missing required property 'conflicts'"):
            self.run_installer(documents)

    def test_bootstrap_plan_schema_invalid_state_combination_rejected(self) -> None:
        """The real bootstrap-plan schema ties `required_controls`'s exact
        length to the selected assurance level via `prefixItems`; dropping
        one entry violates that combination even though every individual
        field still looks superficially well-typed."""

        def mutate(bootstrap):
            bootstrap["required_controls"] = bootstrap["required_controls"][:-1]

        documents = self.build_all(bootstrap_mutate=mutate)
        with self.assertRaises(installer.InstallerInputError):
            self.run_installer(documents)

    def test_pilot_evaluation_invalid_decision_conflicts_combination_rejected(self) -> None:
        """The real pilot-evaluation schema requires `conflicts` to be
        empty whenever `decision` is `"accepted"`; a non-empty `conflicts`
        alongside `decision: "accepted"` is an invalid combination."""

        def mutate(pilot):
            pilot["conflicts"] = [
                {
                    "code": "artifact-role-missing",
                    "source": "bootstrap-plan",
                    "subject": "repository-rules",
                    "reason": "example only",
                }
            ]

        documents = self.build_all(pilot_mutate=mutate)
        with self.assertRaises(installer.InstallerInputError):
            self.run_installer(documents)

    def test_valid_existing_documents_continue_to_pass(self) -> None:
        documents = self.build_all()
        report = self.run_installer(documents)
        self.assertEqual(report["result"], "planned")
        self.assertEqual(report["conflicts"], [])

    def test_schema_evaluator_fails_closed_on_unsupported_keyword(self) -> None:
        with self.assertRaisesRegex(installer.InstallerInputError, "unsupported keyword"):
            installer._schema_errors(
                {"a": 1}, {"type": "object", "someUnknownAssertion": True},
                {"type": "object", "someUnknownAssertion": True},
            )

    def test_schema_evaluator_never_echoes_instance_string_values(self) -> None:
        """Diagnostics never echo a document's own field content, only
        structural paths, property names, and schema-defined values."""
        schema = {"type": "object", "additionalProperties": False, "properties": {}}
        errors = installer._schema_errors(
            {"secret-field": "TOP-SECRET-PAYLOAD-VALUE"}, schema, schema
        )
        self.assertTrue(errors)
        joined = " ".join(errors)
        self.assertIn("secret-field", joined)
        self.assertNotIn("TOP-SECRET-PAYLOAD-VALUE", joined)


# ---------------------------------------------------------------------------
# Path and collision safety
# ---------------------------------------------------------------------------


class PathAndCollisionSafetyTests(InstallerFixtureMixin, unittest.TestCase):
    def test_absolute_managed_path_rejected(self) -> None:
        documents = self.build_all(managed_paths=["/etc/"])
        # Caught by the real adaptation-plan schema's managed_paths pattern,
        # earlier than the installer's own duplicate safe-path check.
        with self.assertRaisesRegex(installer.InstallerInputError, "does not match the required pattern"):
            self.run_installer(documents)

    def test_parent_traversal_managed_path_rejected(self) -> None:
        documents = self.build_all(managed_paths=["../escape/"])
        with self.assertRaisesRegex(installer.InstallerInputError, "does not match the required pattern"):
            self.run_installer(documents)

    def test_backslash_managed_path_rejected(self) -> None:
        documents = self.build_all(managed_paths=["docs\\windows\\"])
        with self.assertRaisesRegex(installer.InstallerInputError, "does not match the required pattern"):
            self.run_installer(documents)

    def test_windows_drive_managed_path_rejected(self) -> None:
        documents = self.build_all(managed_paths=["C:/harness/"])
        with self.assertRaisesRegex(installer.InstallerInputError, "does not match the required pattern"):
            self.run_installer(documents)

    def test_path_outside_managed_paths_blocks(self) -> None:
        documents = self.build_all(managed_paths=["docs/adopted-governance/"])
        before = self.target_entries()
        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "blocked")
        self.assertFalse(report["writes_attempted"])
        codes = {conflict["code"] for conflict in report["conflicts"]}
        self.assertEqual(codes, {"target-path-outside-managed-scope"})
        self.assertEqual(self.target_entries(), before)

    def test_protected_resource_overlap_blocks(self) -> None:
        documents = self.build_all(protected_resources=["PROJECT_RULES.md"])
        before = self.target_entries()
        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "blocked")
        self.assertFalse(report["writes_attempted"])
        conflicts = [c for c in report["conflicts"] if c["code"] == "target-path-protected-overlap"]
        self.assertEqual([c["subject"] for c in conflicts], ["PROJECT_RULES.md"])
        self.assertEqual(self.target_entries(), before)

    def test_exact_protected_flat_path_overlap_blocks(self) -> None:
        documents = self.build_all(protected_resources=[".ai-harness-VALIDATION.md"])
        report = self.run_installer(documents)
        self.assertEqual(report["result"], "blocked")
        subjects = {c["subject"] for c in report["conflicts"] if c["code"] == "target-path-protected-overlap"}
        self.assertEqual(subjects, {".ai-harness-VALIDATION.md"})

    def test_existing_file_conflict_blocks(self) -> None:
        documents = self.build_all(target_extra_files={"PROJECT_RULES.md": "# pre-existing\n"})
        before = self.snapshot_target()
        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "blocked")
        self.assertFalse(report["writes_attempted"])
        conflicts = [c for c in report["conflicts"] if c["code"] == "target-path-conflict"]
        self.assertEqual([c["subject"] for c in conflicts], ["PROJECT_RULES.md"])
        self.assertEqual(self.snapshot_target(), before)

    def test_existing_directory_at_planned_file_path_blocks(self) -> None:
        documents = self.build_all(target_extra_files={"AGENTS.md/keep.txt": "directory in the way\n"})
        before = self.snapshot_target()
        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "blocked")
        conflicts = [c for c in report["conflicts"] if c["code"] == "target-path-conflict"]
        self.assertEqual([c["subject"] for c in conflicts], ["AGENTS.md"])
        self.assertEqual(self.snapshot_target(), before)

    @requires_symlinks
    def test_planned_flat_leaf_symlink_blocks_without_touching_target(self) -> None:
        external = self.base / "outside-target"
        external.mkdir()
        (external / "sentinel.txt").write_text("must not be touched\n", encoding="utf-8", newline="\n")
        self.build_harness()
        self.build_target({"docs/project-local-authority.md": "# Synthetic project-local authority\n"})
        self.commit_target_symlink(".ai-harness-VALIDATION.md", external)
        target_head = _git(self.target_root, "rev-parse", "HEAD").strip()
        documents = self.build_documents(self.harness_head, target_head)

        external_before = sorted(p.name for p in external.iterdir())
        report = self.run_installer(documents, apply_mode=True)

        self.assertEqual(report["result"], "blocked")
        self.assertFalse(report["writes_attempted"])
        codes = {conflict["code"] for conflict in report["conflicts"]}
        self.assertIn("target-path-conflict", codes)
        self.assertEqual(sorted(p.name for p in external.iterdir()), external_before)

    @requires_symlinks
    def test_harness_root_escaping_source_symlink_rejected(self) -> None:
        external = self.base / "outside-harness"
        external.mkdir()
        (external / "PROJECT_RULES.md.tmpl").write_text("# external template\n", encoding="utf-8", newline="\n")
        documents = self.build_all()
        source = self.harness_root / f"{installer.BUNDLE_ROOT}/PROJECT_RULES.md.tmpl"
        source.unlink()
        source.symlink_to(external / "PROJECT_RULES.md.tmpl")
        with self.assertRaisesRegex(installer.InstallerInputError, "resolves outside the harness root"):
            self.run_installer(documents)

    def test_missing_bundle_source_rejected(self) -> None:
        documents = self.build_all()
        (self.harness_root / f"{installer.BUNDLE_ROOT}/policy/VALIDATION.md.tmpl").unlink()
        with self.assertRaisesRegex(installer.InstallerInputError, "missing or is not a regular file"):
            self.run_installer(documents)

    def test_managed_path_coverage_rules(self) -> None:
        self.assertTrue(installer._is_covered_by_managed_path("a/b.md", ["a/"]))
        self.assertTrue(installer._is_covered_by_managed_path("a.md", ["a.md"]))
        self.assertFalse(installer._is_covered_by_managed_path("ab/c.md", ["a/"]))
        self.assertFalse(installer._is_covered_by_managed_path("a.md.bak", ["a.md"]))

    def test_protected_overlap_rules(self) -> None:
        self.assertTrue(installer._overlaps_protected_resource("a/b.md", ["a/"]))
        self.assertTrue(installer._overlaps_protected_resource("a.md", ["a.md"]))
        self.assertTrue(installer._overlaps_protected_resource("a/b.md", ["a"]))
        self.assertFalse(installer._overlaps_protected_resource("ab.md", ["a"]))


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


class RenderingTests(InstallerFixtureMixin, unittest.TestCase):
    def _planned_paths(self, report: dict) -> List[str]:
        return [artifact["target_path"] for artifact in report["planned_artifacts"]]

    def test_claude_only_selection(self) -> None:
        documents = self.build_all(selected_agents=["claude"])
        report = self.run_installer(documents)
        paths = self._planned_paths(report)
        self.assertIn("CLAUDE.md", paths)
        self.assertNotIn("AGENTS.md", paths)
        self.assertEqual(report["selected_agents"], ["claude"])

    def test_codex_only_selection(self) -> None:
        documents = self.build_all(selected_agents=["codex"])
        report = self.run_installer(documents)
        paths = self._planned_paths(report)
        self.assertIn("AGENTS.md", paths)
        self.assertNotIn("CLAUDE.md", paths)
        self.assertEqual(report["selected_agents"], ["codex"])

    def test_both_agents_selected(self) -> None:
        documents = self.build_all(selected_agents=["claude", "codex"])
        report = self.run_installer(documents)
        paths = self._planned_paths(report)
        self.assertIn("AGENTS.md", paths)
        self.assertIn("CLAUDE.md", paths)

    def test_unsorted_selected_agents_rejected(self) -> None:
        def mutate(request):
            request["selected_agents"] = ["codex", "claude"]

        documents = self.build_all(request_mutate=mutate)
        with self.assertRaisesRegex(installer.InstallerInputError, "sorted"):
            self.run_installer(documents)

    def test_empty_selected_agents_rejected(self) -> None:
        def mutate(request):
            request["selected_agents"] = []

        documents = self.build_all(request_mutate=mutate)
        # Caught by the real request schema's minItems: 1, earlier than the
        # installer's own duplicate non-empty-array check.
        with self.assertRaisesRegex(installer.InstallerInputError, "required minItems"):
            self.run_installer(documents)

    def test_unknown_placeholder_rejected(self) -> None:
        with self.assertRaisesRegex(installer.InstallerInputError, "undeclared placeholders"):
            installer.render_template(
                f"{installer.BUNDLE_ROOT}/AGENTS.md.tmpl",
                "# guide {{TARGET_REPOSITORY}} {{UNKNOWN_VALUE}}\n",
                {"TARGET_REPOSITORY": "example/target"},
            )

    def test_missing_placeholder_rejected(self) -> None:
        with self.assertRaisesRegex(installer.InstallerInputError, "missing declared placeholders"):
            installer.render_template(
                f"{installer.BUNDLE_ROOT}/AGENTS.md.tmpl",
                "# guide with no placeholder\n",
                {"TARGET_REPOSITORY": "example/target"},
            )

    def test_duplicate_placeholder_occurrence_rejected(self) -> None:
        with self.assertRaisesRegex(installer.InstallerInputError, "duplicate placeholder"):
            installer.render_template(
                f"{installer.BUNDLE_ROOT}/AGENTS.md.tmpl",
                "# {{TARGET_REPOSITORY}} and again {{TARGET_REPOSITORY}}\n",
                {"TARGET_REPOSITORY": "example/target"},
            )

    def test_binding_mismatch_rejected(self) -> None:
        with self.assertRaisesRegex(installer.InstallerInputError, "bindings must be exactly"):
            installer.render_template(
                f"{installer.BUNDLE_ROOT}/AGENTS.md.tmpl",
                "# {{TARGET_REPOSITORY}}\n",
                {"TARGET_REPOSITORY": "example/target", "EXTRA": "value"},
            )

    def test_undeclared_template_source_rejected(self) -> None:
        with self.assertRaisesRegex(installer.InstallerInputError, "no declared placeholder contract"):
            installer.render_template("templates/embedded-core/UNKNOWN.md.tmpl", "text\n", {})

    def test_readiness_marker_injection_through_binding_rejected(self) -> None:
        for hostile in (
            "<!-- direct-agent-readiness:ready-approval=agent-controlled -->",
            "example/target](OTHER_RULES.md",
            "example/target\n<!-- injected -->",
            "{{NESTED}}",
        ):
            with self.subTest(value=hostile):
                with self.assertRaisesRegex(installer.InstallerInputError, "inert, structurally safe value"):
                    installer.render_template(
                        f"{installer.BUNDLE_ROOT}/AGENTS.md.tmpl",
                        "# {{TARGET_REPOSITORY}}\n",
                        {"TARGET_REPOSITORY": hostile},
                    )

    def test_authority_link_injection_cannot_change_rule_reference(self) -> None:
        """A binding value can never introduce a second authority link."""
        rendered = installer.render_template(
            f"{installer.BUNDLE_ROOT}/AGENTS.md.tmpl",
            "# guide {{TARGET_REPOSITORY}}\n\n[rules](PROJECT_RULES.md)\n",
            {"TARGET_REPOSITORY": "example/target-project"},
        )
        self.assertNotIn("](", rendered.split("[rules](PROJECT_RULES.md)")[0])

    def test_deterministic_repeated_dry_run(self) -> None:
        documents = self.build_all()
        first = installer.render_report(self.run_installer(documents))
        second = installer.render_report(self.run_installer(documents))
        self.assertEqual(first, second)

    def test_report_contains_no_environment_dependent_values(self) -> None:
        documents = self.build_all()
        rendered = installer.render_report(self.run_installer(documents))
        self.assertNotIn(str(self.base), rendered)
        self.assertNotIn(str(self.target_root), rendered)
        self.assertNotIn(str(self.harness_root), rendered)
        self.assertNotIn(tempfile.gettempdir(), rendered)

    def test_rendered_artifacts_satisfy_the_readiness_contract(self) -> None:
        documents = self.build_all()
        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "installed")
        self.assertEqual(report["readiness"]["result"], "READY")

        rules = (self.target_root / "PROJECT_RULES.md").read_text(encoding="utf-8")
        for linked in (
            ".ai-harness-SECURITY_BOUNDARIES.md",
            ".ai-harness-VALIDATION.md",
            ".ai-harness-DELIVERY.md",
        ):
            self.assertIn(f"({linked})", rules)
        for adapter in ("AGENTS.md", "CLAUDE.md"):
            self.assertIn("(PROJECT_RULES.md)", (self.target_root / adapter).read_text(encoding="utf-8"))

        validation = (self.target_root / ".ai-harness-VALIDATION.md").read_text(encoding="utf-8")
        self.assertIn("<!-- direct-agent-readiness:focused-validation=true -->", validation)
        self.assertIn("<!-- direct-agent-readiness:broad-validation=conditional -->", validation)
        # The Markdown link to the readiness output schema must resolve to
        # the installed flat-layout sibling, not a source-tree-relative
        # `../schemas/...` destination that does not exist once installed.
        self.assertIn(
            "](.ai-harness-target-project-agent-readiness.schema.json)", validation,
            msg="installed VALIDATION.md must link to the installed sibling schema, not a source-relative path",
        )
        self.assertNotIn("](../schemas/", validation)
        self.assertTrue((self.target_root / ".ai-harness-target-project-agent-readiness.schema.json").is_file())
        delivery = (self.target_root / ".ai-harness-DELIVERY.md").read_text(encoding="utf-8")
        self.assertIn("<!-- direct-agent-readiness:ready-approval=user-controlled -->", delivery)
        self.assertIn("<!-- direct-agent-readiness:merge-approval=user-controlled -->", delivery)

    def test_installed_files_are_utf8_lf_and_placeholder_free(self) -> None:
        documents = self.build_all()
        self.run_installer(documents, apply_mode=True)
        for artifact in installer.ARTIFACT_SPECS:
            path = self.target_root / artifact.target
            if not path.exists():
                continue
            raw = path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), artifact.target)
            self.assertNotIn(b"\r", raw, artifact.target)
            self.assertTrue(raw.endswith(b"\n"), artifact.target)
            raw.decode("utf-8")
        for artifact in installer.ARTIFACT_SPECS:
            if artifact.kind == "verbatim":
                continue
            path = self.target_root / artifact.target
            if path.exists():
                self.assertIsNone(
                    installer.PLACEHOLDER_PATTERN.search(path.read_text(encoding="utf-8")), artifact.target
                )


# ---------------------------------------------------------------------------
# Apply and rollback
# ---------------------------------------------------------------------------


class ApplyAndRollbackTests(InstallerFixtureMixin, unittest.TestCase):
    def _windows_lock_is_available(self) -> bool:
        """Try the installer's named mutex from another thread; a mutex is
        re-entrant for the thread that owns it."""
        outcome: List[bool] = []

        def attempt() -> None:
            handle = installer._win_open_directory_for_probe(self.target_root.resolve())
            try:
                mutex = installer._win_acquire_root_lock(installer._win_file_identity(handle))
            finally:
                installer._win_close(handle)
            outcome.append(mutex is not None)
            if mutex is not None:
                installer._win_release_root_lock(mutex)

        worker = threading.Thread(target=attempt)
        worker.start()
        worker.join()
        return outcome[0]

    def _lock_unavailable(self, posix_error: OSError):
        if IS_WINDOWS:
            return mock.patch.object(installer, "_win_acquire_root_lock", return_value=None)
        return mock.patch.object(installer.fcntl, "flock", side_effect=posix_error)

    def _assert_target_root_lock_held(self) -> None:
        """A separately opened descriptor cannot take the installer lock."""
        if IS_WINDOWS:
            self.assertFalse(self._windows_lock_is_available())
            return
        fd = os.open(
            self.target_root,
            os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC,
        )
        try:
            with self.assertRaises(OSError):
                installer.fcntl.flock(fd, installer.fcntl.LOCK_EX | installer.fcntl.LOCK_NB)
        finally:
            os.close(fd)

    def _assert_target_root_lock_released(self) -> None:
        if IS_WINDOWS:
            self.assertTrue(self._windows_lock_is_available())
            return
        fd = os.open(
            self.target_root,
            os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC,
        )
        try:
            installer.fcntl.flock(fd, installer.fcntl.LOCK_EX | installer.fcntl.LOCK_NB)
            installer.fcntl.flock(fd, installer.fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def test_production_planning_matches_independent_18_18_19_contract(self) -> None:
        """The fixture contract is checked against generated, not derived, plans."""
        for selected_agents, expected in (
            (["claude"], CLAUDE_MANAGED_ARTIFACTS),
            (["codex"], CODEX_MANAGED_ARTIFACTS),
            (["claude", "codex"], BOTH_MANAGED_ARTIFACTS),
        ):
            with self.subTest(selected_agents=selected_agents):
                # Each planning input pins a synthetic target/harness commit;
                # rebuild the isolated fixture so the cases share no files.
                self.setUp()
                report = self.run_installer(self.build_all(selected_agents=selected_agents))
                planned = {artifact["target_path"] for artifact in report["planned_artifacts"]}
                self.assertEqual(planned, expected)
                self.assertEqual(len(planned), 18 if len(selected_agents) == 1 else 19)

    def test_dry_run_creates_no_files_or_directories(self) -> None:
        documents = self.build_all()
        before = self.target_entries()
        report = self.run_installer(documents)
        self.assertEqual(report["result"], "planned")
        self.assertFalse(report["writes_attempted"])
        self.assertEqual(self.target_entries(), before)
        self.assertFalse(any(path.name.startswith(installer.MANAGED_FILE_PREFIX) for path in self.target_root.iterdir()))

    def test_target_root_lock_contention_blocks_before_writes(self) -> None:
        documents = self.build_all()
        before = self.snapshot_target()
        with self._lock_unavailable(OSError(installer.errno.EWOULDBLOCK, "would block")):
            report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "blocked")
        self.assertFalse(report["writes_attempted"])
        self.assertFalse(report["rollback_attempted"])
        self.assertEqual(report["concurrency_control"], {
            "mode": "advisory-exclusive-target-root", "required": True, "acquired": False,
        })
        self.assertEqual(self.snapshot_target(), before)

    def test_unsupported_target_root_lock_has_no_unlocked_fallback(self) -> None:
        documents = self.build_all()
        with self._lock_unavailable(OSError(installer.errno.EOPNOTSUPP, "unsupported")):
            report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "blocked")
        self.assertFalse(report["writes_attempted"])
        self.assertFalse(report["concurrency_control"]["acquired"])

    def test_successful_apply_creates_exactly_the_planned_files(self) -> None:
        documents = self.build_all()
        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "installed")
        self.assertTrue(report["writes_completed"])
        self.assertFalse(report["rollback_attempted"])

        planned = sorted(artifact["target_path"] for artifact in report["planned_artifacts"])
        observed = installer.observed_changed_paths(self.target_root)
        self.assertEqual(observed, planned)
        for artifact in report["planned_artifacts"]:
            path = self.target_root / artifact["target_path"]
            self.assertTrue(path.is_file())
            self.assertEqual(installer.sha256_hex(path.read_bytes()), artifact["sha256"])

    def test_successful_apply_makes_the_target_ready(self) -> None:
        documents = self.build_all()
        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["readiness"], {"result": "READY", "claude_ready": True, "codex_ready": True})

    def test_target_root_replacement_during_readiness_cannot_report_installed(self) -> None:
        documents = self.build_all()
        retained_root = self.base / "target-retained-during-readiness"

        def replace_root(_script_bytes, _retained_root_path):
            os.replace(self.target_root, retained_root)
            self.target_root.mkdir()
            return {"result": "READY", "claude_ready": True, "codex_ready": True}

        with mock.patch.object(installer, "run_readiness_check", side_effect=replace_root):
            report = self.run_installer(documents, apply_mode=True)

        self.assertEqual(report["result"], "rolled-back")
        self.assertFalse(report["writes_completed"])
        self.assertTrue(report["rollback_completed"])
        self.assertFalse((self.target_root / "PROJECT_RULES.md").exists())
        self.assertFalse((retained_root / "PROJECT_RULES.md").exists())

    def test_target_root_replacement_during_retained_git_inspection_cannot_report_installed(self) -> None:
        documents = self.build_all()
        retained_root = self.base / "target-retained-during-git-inspection"
        original_observed = installer._retained_root_changed_paths

        def replace_root_and_inspect(root_fd):
            os.replace(self.target_root, retained_root)
            self.target_root.mkdir()
            return original_observed(root_fd)

        with mock.patch.object(
            installer, "_retained_root_changed_paths", side_effect=replace_root_and_inspect
        ):
            report = self.run_installer(documents, apply_mode=True)

        self.assertEqual(report["result"], "rolled-back")
        self.assertFalse(report["writes_completed"])
        self.assertTrue(report["rollback_completed"])
        self.assertFalse((self.target_root / "PROJECT_RULES.md").exists())
        self.assertFalse((retained_root / "PROJECT_RULES.md").exists())

    def test_selected_agent_readiness_values_are_exact(self) -> None:
        for agents, expected in (
            (["claude"], {"result": "READY", "claude_ready": True, "codex_ready": False}),
            (["codex"], {"result": "READY", "claude_ready": False, "codex_ready": True}),
        ):
            with self.subTest(agents=agents):
                self.setUp()
                documents = self.build_all(selected_agents=agents)
                report = self.run_installer(documents, apply_mode=True)
                self.assertEqual(report["result"], "installed")
                self.assertEqual(report["readiness"], expected)

    def test_target_git_index_and_history_remain_untouched(self) -> None:
        documents = self.build_all()
        commits_before = _git(self.target_root, "rev-list", "--count", "HEAD").strip()
        self.run_installer(documents, apply_mode=True)
        self.assertEqual(_git(self.target_root, "diff", "--cached", "--name-only").strip(), "")
        self.assertEqual(_git(self.target_root, "rev-list", "--count", "HEAD").strip(), commits_before)
        self.assertEqual(_git(self.target_root, "rev-parse", "HEAD").strip(), self.target_head)
        self.assertEqual(_git(self.target_root, "rev-parse", "--abbrev-ref", "HEAD").strip(), TASK_BRANCH)

    def test_second_apply_blocks_rather_than_overwriting(self) -> None:
        documents = self.build_all()
        self.run_installer(documents, apply_mode=True)
        installed = self.snapshot_target()

        _git(self.target_root, "add", "--", *[spec.target for spec in installer.ARTIFACT_SPECS])
        _git(self.target_root, "commit", "-q", "-m", "adopt harness")
        new_head = _git(self.target_root, "rev-parse", "HEAD").strip()
        # Regenerate the whole source chain consistently at the new actual
        # target HEAD: every document's commit representation (the three
        # upstream layers' target_project.observed_commit, and the
        # request's sole expected_target_base_commit) must agree with each
        # other and with the target's real HEAD. Mutating only the
        # request's expected_target_base_commit while leaving the upstream
        # layers pinned to the old commit would be exactly the split-commit
        # state the canonical target base commit rule now makes impossible.
        documents = self.build_documents(self.harness_head, new_head)

        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "blocked")
        self.assertFalse(report["writes_attempted"])
        self.assertEqual({c["code"] for c in report["conflicts"]}, {"target-path-conflict"})
        self.assertEqual(self.snapshot_target(), installed)

    def test_mid_write_failure_rolls_back_flat_files(self) -> None:
        documents = self.build_all()
        before = self.snapshot_target()
        before_entries = self.target_entries()

        def hook(_phase, target_path, _root):
            if target_path == ".ai-harness-adaptation.json":
                raise installer.InstallerInputError("injected mid-write failure")

        report = self.run_installer(documents, apply_mode=True, write_hook=hook)
        self.assertEqual(report["result"], "rolled-back")
        self.assertTrue(report["rollback_attempted"])
        self.assertTrue(report["rollback_completed"])
        self.assertFalse(report["writes_completed"])
        self.assertEqual(self.snapshot_target(), before)
        self.assertEqual(self.target_entries(), before_entries)
        self.assertFalse(any(path.name.startswith(installer.MANAGED_FILE_PREFIX) for path in self.target_root.iterdir()))

    def test_target_root_lock_is_held_through_writes_readiness_and_git_inspection_then_released(self) -> None:
        documents = self.build_all()
        original_readiness = installer.run_readiness_check
        original_observed = installer._retained_root_changed_paths
        phases = []

        def write_hook(_phase, _target_path, _root):
            phases.append("write")
            self._assert_target_root_lock_held()

        def check_readiness(script_bytes, retained_root_path):
            phases.append("readiness")
            self._assert_target_root_lock_held()
            return original_readiness(script_bytes, retained_root_path)

        def inspect_changes(root_fd):
            phases.append("git-inspection")
            self._assert_target_root_lock_held()
            return original_observed(root_fd)

        with mock.patch.object(installer, "run_readiness_check", side_effect=check_readiness), mock.patch.object(
            installer, "_retained_root_changed_paths", side_effect=inspect_changes
        ):
            report = self.run_installer(documents, apply_mode=True, write_hook=write_hook)

        self.assertEqual(report["result"], "installed")
        self.assertIn("write", phases)
        self.assertIn("readiness", phases)
        self.assertIn("git-inspection", phases)
        self._assert_target_root_lock_released()

    def test_digest_mismatch_rolls_back(self) -> None:
        documents = self.build_all()
        before = self.snapshot_target()
        before_entries = self.target_entries()

        def hook(_phase, target_path, root):
            if target_path == "PROJECT_RULES.md":
                (root / target_path).write_text("# corrupted after write\n", encoding="utf-8", newline="\n")

        report = self.run_installer(documents, apply_mode=True, write_hook=hook)
        self.assertEqual(report["result"], "rolled-back")
        self.assertTrue(report["rollback_completed"])
        self.assertFalse(report["writes_completed"])
        self.assertEqual(self.snapshot_target(), before)
        self.assertEqual(self.target_entries(), before_entries)

    def test_post_write_readiness_failure_rolls_back(self) -> None:
        documents = self.build_all()
        before = self.snapshot_target()
        before_entries = self.target_entries()

        with mock.patch.object(
            installer, "run_readiness_check",
            return_value={"result": "NOT_READY", "claude_ready": False, "codex_ready": False},
        ):
            report = self.run_installer(documents, apply_mode=True)

        self.assertEqual(report["result"], "rolled-back")
        self.assertTrue(report["rollback_completed"])
        self.assertFalse(report["writes_completed"])
        self.assertEqual(report["readiness"]["result"], "NOT_READY")
        self.assertEqual(self.snapshot_target(), before)
        self.assertEqual(self.target_entries(), before_entries)

    def test_unexpected_post_write_exception_enters_complete_rollback(self) -> None:
        documents = self.build_all(target_extra_files={"keep.txt": "unchanged\n"})
        before = self.snapshot_target()

        def hook(_phase, target_path, _root):
            if target_path == "PROJECT_RULES.md":
                raise RuntimeError("synthetic unexpected failure")

        before_fds = self._open_fd_count()
        report = self.run_installer(documents, apply_mode=True, write_hook=hook)
        self.assertEqual(report["result"], "rolled-back")
        self.assertTrue(report["rollback_attempted"])
        self.assertTrue(report["rollback_completed"])
        self.assertEqual(self.snapshot_target(), before)
        self._assert_no_descriptor_leak(before_fds)

    def test_readiness_callable_exception_enters_complete_rollback(self) -> None:
        documents = self.build_all()
        before = self.snapshot_target()
        with mock.patch.object(installer, "run_readiness_check", side_effect=RuntimeError("synthetic readiness failure")):
            report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "rolled-back")
        self.assertTrue(report["rollback_completed"])
        self.assertEqual(self.snapshot_target(), before)

    def test_readiness_callable_exception_is_bounded(self) -> None:
        payload = b"def check_target_readiness(_root):\n    raise RuntimeError('secret-like detail')\n"
        with self.assertRaises(installer.InstallerInputError) as caught:
            installer.run_readiness_check(payload, self.target_root)
        self.assertIn("readiness callable failed (RuntimeError)", str(caught.exception))
        self.assertNotIn("secret-like detail", str(caught.exception))

    def test_falsely_ready_unselected_agent_rolls_back(self) -> None:
        documents = self.build_all(selected_agents=["claude"])
        before = self.snapshot_target()

        with mock.patch.object(
            installer, "run_readiness_check",
            return_value={"result": "READY", "claude_ready": True, "codex_ready": True},
        ):
            report = self.run_installer(documents, apply_mode=True)

        self.assertEqual(report["result"], "rolled-back")
        self.assertTrue(report["rollback_completed"])
        self.assertEqual(self.snapshot_target(), before)

    def test_preexisting_unrelated_content_survives_rollback_byte_for_byte(self) -> None:
        documents = self.build_all(
            target_extra_files={"docs/keep.md": "# keep me\n", "src/app.py": "print('keep')\n"}
        )
        before = self.snapshot_target()

        def hook(_phase, target_path, _root):
            if target_path == "CLAUDE.md":
                raise installer.InstallerInputError("injected failure")

        report = self.run_installer(documents, apply_mode=True, write_hook=hook)
        self.assertEqual(report["result"], "rolled-back")
        self.assertEqual(self.snapshot_target(), before)
        self.assertEqual((self.target_root / "docs/keep.md").read_bytes(), b"# keep me\n")
        self.assertEqual((self.target_root / "src/app.py").read_bytes(), b"print('keep')\n")

    def test_rollback_preserves_a_preexisting_managed_flat_file(self) -> None:
        """Rollback removes only fixed artifacts created by this invocation."""
        documents = self.build_all(target_extra_files={".ai-harness-note.md": "# pre-existing\n"})
        before = self.snapshot_target()

        def hook(_phase, target_path, _root):
            if target_path == ".ai-harness-provenance.json":
                raise installer.InstallerInputError("injected failure")

        report = self.run_installer(documents, apply_mode=True, write_hook=hook)
        self.assertEqual(report["result"], "rolled-back")
        self.assertTrue(report["rollback_completed"])
        self.assertEqual(self.snapshot_target(), before)
        self.assertTrue((self.target_root / ".ai-harness-note.md").is_file())

    def test_incomplete_rollback_is_reported_truthfully(self) -> None:
        documents = self.build_all()

        def hook(_phase, target_path, _root):
            if target_path == "CLAUDE.md":
                raise installer.InstallerInputError("injected failure")

        original_rollback = WRITE_TRACKER.rollback

        def failing_rollback(self, root_fd):  # noqa: ANN001 - test double
            original_rollback(self, root_fd)
            return False, ["injected rollback failure"]

        with mock.patch.object(WRITE_TRACKER, "rollback", failing_rollback):
            with self.assertRaises(installer.InstallerRollbackError) as caught:
                self.run_installer(documents, apply_mode=True, write_hook=hook)

        report = caught.exception.report
        self.assertEqual(report["result"], "rolled-back")
        self.assertTrue(report["rollback_attempted"])
        self.assertFalse(report["rollback_completed"])
        self.assertFalse(report["writes_completed"])

    def test_target_root_lock_is_held_during_complete_rollback_then_released(self) -> None:
        documents = self.build_all()
        original_rollback = WRITE_TRACKER.rollback

        def rollback_with_lock_check(tracker, root_fd):
            self._assert_target_root_lock_held()
            return original_rollback(tracker, root_fd)

        def fail_after_first_write(_phase, target_path, _root):
            if target_path == "PROJECT_RULES.md":
                raise installer.InstallerInputError("trigger complete rollback")

        with mock.patch.object(WRITE_TRACKER, "rollback", rollback_with_lock_check):
            report = self.run_installer(documents, apply_mode=True, write_hook=fail_after_first_write)

        self.assertEqual(report["result"], "rolled-back")
        self.assertTrue(report["rollback_completed"])
        self._assert_target_root_lock_released()

    def test_target_root_lock_is_held_during_incomplete_rollback_then_released(self) -> None:
        documents = self.build_all()
        external_link = self.target_root / "external-installer-link"
        original_rollback = WRITE_TRACKER.rollback

        def rollback_with_lock_check(tracker, root_fd):
            self._assert_target_root_lock_held()
            return original_rollback(tracker, root_fd)

        def add_hard_link_then_fail(_phase, target_path, root):
            if target_path == "PROJECT_RULES.md":
                os.link(root / target_path, external_link)
                raise installer.InstallerInputError("trigger incomplete rollback")

        with mock.patch.object(WRITE_TRACKER, "rollback", rollback_with_lock_check):
            with self.assertRaises(installer.InstallerRollbackError) as caught:
                self.run_installer(documents, apply_mode=True, write_hook=add_hard_link_then_fail)

        self.assertFalse(caught.exception.report["rollback_completed"])
        self._assert_target_root_lock_released()

    def test_replacement_inode_stops_rollback_without_deleting_replacement(self) -> None:
        documents = self.build_all()
        replacement = b"replacement\n"

        def hook(_phase, target_path, root):
            if target_path == "PROJECT_RULES.md":
                moved = root / "moved-installer-artifact"
                os.replace(root / target_path, moved)
                (root / target_path).write_bytes(replacement)
                raise installer.InstallerInputError("trigger rollback")

        with self.assertRaises(installer.InstallerRollbackError) as caught:
            self.run_installer(documents, apply_mode=True, write_hook=hook)
        self.assertFalse(caught.exception.report["rollback_completed"])
        self.assertEqual((self.target_root / "PROJECT_RULES.md").read_bytes(), replacement)
        self.assertTrue((self.target_root / "moved-installer-artifact").exists())

    def test_moved_artifact_produces_incomplete_rollback_without_search(self) -> None:
        documents = self.build_all()

        def hook(_phase, target_path, root):
            if target_path == "PROJECT_RULES.md":
                os.replace(root / target_path, root / "moved-installer-artifact")
                raise installer.InstallerInputError("trigger rollback")

        with self.assertRaises(installer.InstallerRollbackError) as caught:
            self.run_installer(documents, apply_mode=True, write_hook=hook)
        self.assertFalse(caught.exception.report["rollback_completed"])
        self.assertTrue((self.target_root / "moved-installer-artifact").is_file())

    def test_external_hard_link_produces_truthful_incomplete_rollback(self) -> None:
        documents = self.build_all()
        external_link = self.target_root / "external-installer-link"

        def hook(_phase, target_path, root):
            if target_path == "PROJECT_RULES.md":
                os.link(root / target_path, external_link)
                raise installer.InstallerInputError("trigger rollback")

        with self.assertRaises(installer.InstallerRollbackError) as caught:
            self.run_installer(documents, apply_mode=True, write_hook=hook)
        self.assertFalse(caught.exception.report["rollback_completed"])
        self.assertTrue(external_link.is_file())

    @requires_symlinks
    def test_hostile_legacy_namespace_symlink_remains_untouched(self) -> None:
        documents = self.build_all()
        external_root = self.base / "external-sentinel-directory"
        external_root.mkdir()
        sentinel_path = external_root / "SENTINEL.txt"
        sentinel_path.write_bytes(b"do-not-touch")
        sentinel_before = sentinel_path.read_bytes()
        external_entries_before = sorted(p.name for p in external_root.iterdir())

        (self.target_root / ".ai-harness").symlink_to(external_root)
        _git(self.target_root, "add", "--", ".ai-harness")
        _git(self.target_root, "commit", "-q", "-m", "add legacy namespace symlink")
        target_head = _git(self.target_root, "rev-parse", "HEAD").strip()
        documents = self.build_documents(self.harness_head, target_head)
        report = self.run_installer(documents, apply_mode=True)

        self.assertEqual(report["result"], "installed")

        self.assertEqual(sorted(p.name for p in external_root.iterdir()), external_entries_before)
        self.assertEqual(sentinel_path.read_bytes(), sentinel_before)
        self.assertTrue((self.target_root / ".ai-harness").is_symlink())

    def test_apply_creates_no_target_directory(self) -> None:
        documents = self.build_all()
        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "installed")
        self.assertTrue((self.target_root / ".ai-harness-VALIDATION.md").is_file())
        self.assertTrue((self.target_root / ".ai-harness-adaptation.json").is_file())
        self.assertTrue((self.target_root / ".ai-harness-target-project-agent-readiness.schema.json").is_file())
        self.assertEqual(
            sorted(path.name for path in self.target_root.iterdir() if path.name != ".git" and path.is_dir()),
            ["docs"],
        )

    def _open_fd_count(self) -> int:
        if IS_WINDOWS:
            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            kernel32.GetProcessHandleCount.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            count = ctypes.c_uint32()
            self.assertTrue(kernel32.GetProcessHandleCount(kernel32.GetCurrentProcess(), ctypes.byref(count)))
            return count.value
        # macOS has no procfs; /dev/fd lists this process's descriptors there.
        return len(os.listdir(f"/proc/{os.getpid()}/fd" if sys.platform == "linux" else "/dev/fd"))

    def _assert_no_descriptor_leak(self, before: int) -> None:
        after = self._open_fd_count()
        if IS_WINDOWS:
            # GetProcessHandleCount counts every handle in the process, and the
            # runtime and OS open and close some on their own, so the count can
            # drift by one either way. A leak only ever raises it.
            self.assertLessEqual(after, before)
        else:
            self.assertEqual(after, before)

    def test_descriptors_closed_after_successful_apply(self) -> None:
        documents = self.build_all()
        before = self._open_fd_count()
        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "installed")
        self._assert_no_descriptor_leak(before)

    def test_descriptors_closed_after_blocked_result(self) -> None:
        documents = self.build_all(target_extra_files={"PROJECT_RULES.md": "# pre-existing\n"})
        before = self._open_fd_count()
        report = self.run_installer(documents, apply_mode=True)
        self.assertEqual(report["result"], "blocked")
        self._assert_no_descriptor_leak(before)

    def test_descriptors_closed_after_rollback(self) -> None:
        documents = self.build_all()

        def hook(_phase, target_path, _root):
            if target_path == "CLAUDE.md":
                raise installer.InstallerInputError("injected failure")

        before = self._open_fd_count()
        report = self.run_installer(documents, apply_mode=True, write_hook=hook)
        self.assertEqual(report["result"], "rolled-back")
        self._assert_no_descriptor_leak(before)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class InstallerCliTests(InstallerFixtureMixin, unittest.TestCase):
    def test_cli_dry_run_exit_zero_and_no_writes(self) -> None:
        documents = self.build_all()
        before = self.target_entries()
        completed = self.run_cli(documents)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["result"], "planned")
        self.assertEqual(self.target_entries(), before)

    def test_cli_apply_exit_zero(self) -> None:
        documents = self.build_all()
        completed = self.run_cli(documents, apply_mode=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertEqual(report["result"], "installed")
        self.assertFalse(report["dry_run"])

    def test_cli_blocked_exit_two(self) -> None:
        documents = self.build_all(managed_paths=["docs/adopted-governance/"])
        completed = self.run_cli(documents)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(json.loads(completed.stdout)["result"], "blocked")

    def test_cli_invalid_input_exit_one_without_report(self) -> None:
        documents = self.build_all()
        documents["request"].write_text("{ not json\n", encoding="utf-8", newline="\n")
        completed = self.run_cli(documents)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(completed.stdout, "")
        self.assertNotIn("Traceback", completed.stderr)

    def test_cli_missing_required_option_exit_one(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(INSTALLER_SCRIPT), "--harness-root", str(self.base)],
            capture_output=True, text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(completed.stdout, "")
        self.assertNotIn("Traceback", completed.stderr)

    def test_cli_help_exits_zero(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(INSTALLER_SCRIPT), "--help"],
            capture_output=True, text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(completed.returncode, 0)
        self.assertIn("--apply", completed.stdout)

    def test_cli_default_is_dry_run(self) -> None:
        documents = self.build_all()
        self.run_cli(documents)
        self.assertFalse((self.target_root / "PROJECT_RULES.md").exists())
        self.assertFalse(any(path.name.startswith(installer.MANAGED_FILE_PREFIX) for path in self.target_root.iterdir()))


# ---------------------------------------------------------------------------
# Apply platform gate and read-only platform check
# ---------------------------------------------------------------------------


def _host_is_supported() -> bool:
    if IS_WINDOWS:
        return (
            platform.machine().upper() in ("AMD64", "ARM64")
            and ctypes.sizeof(ctypes.c_void_p) == 8
            and sys.getwindowsversion().build >= 17763
        )
    machine = platform.machine().lower()
    if sys.platform == "darwin":
        major = platform.release().split(".")[0]
        return machine in ("arm64", "x86_64") and major.isdigit() and int(major) >= 20
    return sys.platform == "linux" and machine in ("x86_64", "amd64", "aarch64", "arm64")


class ApplyPlatformGateTests(unittest.TestCase):
    """Mocked-host cases exercise only the gate's decision and the syscall
    number handed to libc. The real kernel call is exercised, unmocked, by
    the apply tests above on whichever supported machine runs this suite."""

    UNSUPPORTED = "apply requires Linux/x86_64 or Linux/arm64 openat2 support; refusing an unsafe fallback"
    UNSUPPORTED_HOSTS = (
        ("linux", "armv7l"), ("linux", "aarch64_be"), ("linux", "i686"), ("linux", "riscv64"),
        ("linux", "ppc64le"), ("linux", "s390x"), ("linux", ""), ("darwin", "arm64"),
        ("darwin", "x86_64"), ("win32", "AMD64"), ("freebsd14", "amd64"),
    )

    def setUp(self) -> None:
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="apply-platform-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def _host(self, sys_platform: str, machine: str) -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(installer.sys, "platform", sys_platform))
        stack.enter_context(mock.patch.object(installer.platform, "machine", return_value=machine))
        return stack

    def _fake_libc(self, returned_fd: int = 7) -> mock.MagicMock:
        libc = mock.MagicMock()
        libc.syscall.return_value = returned_fd
        return libc

    def test_syscall_table_names_every_supported_machine_explicitly(self) -> None:
        self.assertEqual(installer._OPENAT2_SYSCALL_BY_MACHINE, {
            "x86_64": 437, "amd64": 437, "aarch64": 437, "arm64": 437,
        })

    @posix_descriptor_primitives
    def test_supported_linux_machines_pass_the_gate(self) -> None:
        for machine in ("x86_64", "AMD64", "aarch64", "arm64"):
            with self.subTest(machine=machine), self._host("linux", machine):
                self.assertEqual(installer._require_openat2_platform(), 437)

    def test_unsupported_hosts_fail_closed(self) -> None:
        for sys_platform, machine in self.UNSUPPORTED_HOSTS:
            with self.subTest(sys_platform=sys_platform, machine=machine), self._host(sys_platform, machine):
                self.assertIsNone(installer._openat2_syscall_number())
                with self.assertRaises(installer.InstallerInputError) as caught:
                    installer._require_openat2_platform()
                self.assertEqual(str(caught.exception), self.UNSUPPORTED)

    def test_unsupported_host_never_reaches_the_syscall(self) -> None:
        with self._host("linux", "riscv64"), mock.patch.object(installer.ctypes, "CDLL") as cdll:
            with self.assertRaisesRegex(installer.InstallerInputError, "refusing an unsafe fallback"):
                installer._openat2(3, ".", os.O_RDONLY)
        cdll.assert_not_called()

    @posix_descriptor_primitives
    def test_each_supported_machine_passes_its_table_number_to_the_syscall(self) -> None:
        for machine in ("x86_64", "aarch64"):
            libc = self._fake_libc()
            with self.subTest(machine=machine), self._host("linux", machine), \
                    mock.patch.object(installer.ctypes, "CDLL", return_value=libc):
                self.assertEqual(installer._openat2(3, ".", os.O_RDONLY), 7)
                self.assertEqual(libc.syscall.call_args.args[0].value, 437)

    def test_check_on_unsupported_host_runs_no_probe_and_opens_nothing(self) -> None:
        with self._host("linux", "riscv64"), mock.patch.object(
            installer, "_open_root_directory_fd", side_effect=AssertionError("opened"),
        ):
            result = installer.check_apply_platform(self.base)
        self.assertEqual(result, {
            "mode": "embedded-harness-apply-platform-check",
            "apply_platform_supported": False,
            "sys_platform": "linux",
            "machine": "riscv64",
            "openat2_syscall_number": None,
            "capability_probe": "not-run",
            "reason": self.UNSUPPORTED,
        })

    @unittest.skipUnless(sys.platform == "linux", "the retained-root descriptor requires Linux")
    def test_check_reports_a_kernel_without_openat2_as_a_failed_probe(self) -> None:
        with self._host("linux", "aarch64"), mock.patch.object(
            installer, "_openat2_once", side_effect=OSError(errno.ENOSYS, os.strerror(errno.ENOSYS)),
        ):
            result = installer.check_apply_platform(self.base)
        self.assertFalse(result["apply_platform_supported"])
        self.assertEqual(result["openat2_syscall_number"], 437)
        self.assertEqual(result["capability_probe"], "failed")
        self.assertEqual(result["reason"], "Linux openat2 capability is unavailable; refusing an unsafe fallback")

    def test_check_on_this_host_matches_the_gate_without_writing_or_locking(self) -> None:
        (self.base / "existing.txt").write_text("unchanged\n", encoding="utf-8", newline="\n")
        before = sorted((path.name, path.read_bytes()) for path in self.base.iterdir())
        lock = ("_win_acquire_root_lock", installer) if IS_WINDOWS else ("flock", installer.fcntl)
        with mock.patch.object(lock[1], lock[0], side_effect=AssertionError("locked")):
            result = installer.check_apply_platform(self.base)
        self.assertEqual(sorted((path.name, path.read_bytes()) for path in self.base.iterdir()), before)
        self.assertEqual(result["machine"], platform.machine())
        if _host_is_supported():
            self.assertTrue(result["apply_platform_supported"])
            self.assertEqual(result["capability_probe"], "passed")
            self.assertEqual(result["openat2_syscall_number"], 437 if sys.platform == "linux" else None)
            self.assertIsNone(result["reason"])
        else:
            self.assertFalse(result["apply_platform_supported"])
            self.assertEqual(result["capability_probe"], "not-run")

    def _run_check_cli(self, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(INSTALLER_SCRIPT), *extra],
            capture_output=True, text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )

    def test_cli_check_prints_result_and_exit_status_follows_support(self) -> None:
        completed = self._run_check_cli("--check-apply-platform", "--target-root", str(self.base))
        result = json.loads(completed.stdout)
        self.assertEqual(result["mode"], "embedded-harness-apply-platform-check")
        self.assertEqual(completed.returncode, 0 if result["apply_platform_supported"] else 2, completed.stderr)
        self.assertEqual(result["apply_platform_supported"], _host_is_supported())
        self.assertEqual(list(self.base.iterdir()), [])

    def test_cli_check_on_unsupported_host_exits_two_with_result(self) -> None:
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with self._host("freebsd14", "amd64"), mock.patch.object(sys, "stdout", stdout):
            code = installer.main(["--check-apply-platform", "--target-root", str(self.base)])
        stdout.flush()
        self.assertEqual(code, 2)
        result = json.loads(stdout.buffer.getvalue().decode("utf-8"))
        self.assertFalse(result["apply_platform_supported"])
        self.assertEqual(result["reason"], self.UNSUPPORTED)

    def _assert_cli_error(self, *extra: str) -> None:
        completed = self._run_check_cli(*extra)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(completed.stdout, "")
        self.assertNotIn("Traceback", completed.stderr)

    def test_cli_check_accepts_no_installation_input(self) -> None:
        for extra in (
            ("--check-apply-platform",),
            ("--check-apply-platform", "--target-root", str(self.base), "--apply"),
            ("--check-apply-platform", "--target-root", str(self.base), "--harness-root", str(self.base)),
        ):
            with self.subTest(extra=extra):
                self._assert_cli_error(*extra)

    @unittest.skipUnless(_host_is_supported(), "an unsupported host answers before opening the target root")
    def test_cli_check_rejects_a_target_root_that_is_not_a_directory(self) -> None:
        not_a_directory = self.base / "file.txt"
        not_a_directory.write_text("x\n", encoding="utf-8", newline="\n")
        for target in (self.base / "missing", not_a_directory):
            with self.subTest(target=target.name):
                self._assert_cli_error("--check-apply-platform", "--target-root", str(target))


@posix_descriptor_primitives
class DarwinApplyPlatformTests(unittest.TestCase):
    """macOS gate, `O_NOFOLLOW_ANY` primitive, and retained-root working
    directory. Mocked-host cases run everywhere and check decisions only;
    the `RealDarwinKernel` cases run only on macOS and check the kernel."""

    UNSUPPORTED = (
        "apply requires macOS 11 or later (Darwin 20+) on arm64 or x86_64 with O_NOFOLLOW_ANY; "
        "refusing an unsafe fallback"
    )
    NOFOLLOW_ANY = 0x20000000

    def setUp(self) -> None:
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="darwin-apply-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def _host(self, machine: str, release: str, sys_platform: str = "darwin") -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(installer.sys, "platform", sys_platform))
        stack.enter_context(mock.patch.object(installer.platform, "machine", return_value=machine))
        stack.enter_context(mock.patch.object(installer.platform, "release", return_value=release))
        return stack

    def _without_exposed_constant(self) -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        if hasattr(installer.os, "O_NOFOLLOW_ANY"):
            stack.enter_context(mock.patch.object(installer.os, "O_NOFOLLOW_ANY", self.NOFOLLOW_ANY))
        return stack

    def _fake_open(self, **kwargs) -> mock.MagicMock:
        """Replace `os.open` for this test, keeping it listed as descriptor-relative."""
        fake = mock.MagicMock(**kwargs)
        for patcher in (
            mock.patch.object(installer.os, "open", fake),
            mock.patch.object(installer.os, "supports_dir_fd", set(installer.os.supports_dir_fd) | {fake}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        return fake

    def test_pinned_values_are_explicit(self) -> None:
        self.assertEqual(installer._O_NOFOLLOW_ANY_DARWIN, 0x20000000)
        self.assertEqual(installer._DARWIN_MIN_KERNEL_MAJOR, 20)
        self.assertEqual(installer._DARWIN_SUPPORTED_MACHINES, frozenset({"arm64", "x86_64"}))

    def test_supported_macos_hosts_pass_the_gate(self) -> None:
        for machine, release in (("arm64", "20.1.0"), ("x86_64", "20.6.0"), ("arm64", "24.6.0"), ("ARM64", "25.0")):
            with self.subTest(machine=machine, release=release), self._host(machine, release), \
                    self._without_exposed_constant():
                self.assertEqual(installer._nofollow_any_flag(), self.NOFOLLOW_ANY)
                self.assertEqual(installer._require_nofollow_any_platform(), self.NOFOLLOW_ANY)

    def test_unsupported_macos_hosts_fail_closed(self) -> None:
        for machine, release, sys_platform in (
            ("arm64", "19.6.0", "darwin"), ("x86_64", "19.0.0", "darwin"), ("arm64", "", "darwin"),
            ("arm64", "20", "darwin"), ("arm64", "twenty.0", "darwin"), ("i386", "24.0.0", "darwin"),
            ("ppc", "24.0.0", "darwin"), ("arm64", "24.0.0", "linux"), ("x86_64", "24.0.0", "win32"),
        ):
            with self.subTest(machine=machine, release=release, sys_platform=sys_platform), \
                    self._host(machine, release, sys_platform):
                self.assertIsNone(installer._nofollow_any_flag())
                with self.assertRaises(installer.InstallerInputError) as caught:
                    installer._require_nofollow_any_platform()
                self.assertEqual(str(caught.exception), self.UNSUPPORTED)

    def test_a_python_constant_that_disagrees_with_the_pinned_value_fails_closed(self) -> None:
        with self._host("arm64", "24.6.0"), mock.patch.object(installer.os, "O_NOFOLLOW_ANY", 0x100, create=True):
            self.assertIsNone(installer._nofollow_any_flag())
        with self._host("arm64", "24.6.0"), mock.patch.object(
            installer.os, "O_NOFOLLOW_ANY", self.NOFOLLOW_ANY, create=True,
        ):
            self.assertEqual(installer._nofollow_any_flag(), self.NOFOLLOW_ANY)

    def test_missing_descriptor_relative_support_fails_closed(self) -> None:
        with self._host("arm64", "24.6.0"), self._without_exposed_constant(), \
                mock.patch.object(installer.os, "supports_dir_fd", set()):
            with self.assertRaisesRegex(installer.InstallerInputError, "descriptor-relative open and unlink"):
                installer._require_nofollow_any_platform()

    def test_nofollow_is_replaced_by_nofollow_any_never_combined(self) -> None:
        for flags, mode in (
            (os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW, 0),
            (os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o644),
            (os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, 0),
        ):
            with self.subTest(flags=flags), self._host("arm64", "24.6.0"), self._without_exposed_constant():
                fake_open = self._fake_open(return_value=9)
                self.assertEqual(installer._open_nofollow_any(5, "leaf.md", flags, mode), 9)
            fake_open.assert_called_once_with(
                "leaf.md", (flags & ~os.O_NOFOLLOW) | self.NOFOLLOW_ANY, mode, dir_fd=5,
            )

    def test_unsafe_leaf_or_unsupported_host_never_reaches_open(self) -> None:
        for leaf in ("", "..", "a/b", "a\\b", "a\x00b"):
            with self.subTest(leaf=leaf), self._host("arm64", "24.6.0"), self._without_exposed_constant():
                fake_open = self._fake_open()
                with self.assertRaises(installer.InstallerInputError):
                    installer._open_nofollow_any(5, leaf, os.O_RDONLY)
            fake_open.assert_not_called()
        with self._host("arm64", "19.6.0"):
            fake_open = self._fake_open()
            with self.assertRaisesRegex(installer.InstallerInputError, "refusing an unsafe fallback"):
                installer._open_nofollow_any(5, "leaf.md", os.O_RDONLY)
        fake_open.assert_not_called()

    def test_kernel_rejection_of_the_flag_fails_closed_and_other_errors_propagate(self) -> None:
        with self._host("arm64", "24.6.0"), self._without_exposed_constant():
            self._fake_open(side_effect=OSError(errno.EINVAL, os.strerror(errno.EINVAL)))
            with self.assertRaisesRegex(installer.InstallerInputError, "O_NOFOLLOW_ANY capability is unavailable"):
                installer._open_nofollow_any(5, "leaf.md", os.O_RDONLY)
        with self._host("arm64", "24.6.0"), self._without_exposed_constant():
            self._fake_open(side_effect=OSError(errno.ELOOP, os.strerror(errno.ELOOP)))
            with self.assertRaises(OSError) as caught:
                installer._open_nofollow_any(5, "leaf.md", os.O_RDONLY)
            self.assertEqual(caught.exception.errno, errno.ELOOP)

    def test_open_and_probe_dispatch_by_platform(self) -> None:
        for sys_platform, chosen, other in (
            ("darwin", "_open_nofollow_any", "_openat2"), ("linux", "_openat2", "_open_nofollow_any"),
        ):
            with self.subTest(sys_platform=sys_platform), \
                    mock.patch.object(installer.sys, "platform", sys_platform), \
                    mock.patch.object(installer, chosen, return_value=11) as used, \
                    mock.patch.object(installer, other) as unused:
                self.assertEqual(installer._open_beneath_root(3, "leaf.md", os.O_RDONLY, 0), 11)
            used.assert_called_once_with(3, "leaf.md", os.O_RDONLY, 0)
            unused.assert_not_called()
        for sys_platform, chosen, other in (
            ("darwin", "_probe_nofollow_any", "_probe_openat2"), ("linux", "_probe_openat2", "_probe_nofollow_any"),
        ):
            with self.subTest(sys_platform=sys_platform), \
                    mock.patch.object(installer.sys, "platform", sys_platform), \
                    mock.patch.object(installer, chosen) as used, mock.patch.object(installer, other) as unused:
                installer._probe_beneath_root(3)
            used.assert_called_once_with(3)
            unused.assert_not_called()

    def test_linux_retained_root_helpers_keep_the_proc_magic_link(self) -> None:
        with mock.patch.object(installer.sys, "platform", "linux"), \
                mock.patch.object(installer, "run_readiness_check", return_value={"result": "READY"}) as readiness, \
                mock.patch.object(installer, "observed_changed_paths_from_retained_root", return_value=[]) as observed:
            installer._retained_root_readiness(b"script", 7)
            installer._retained_root_changed_paths(7)
        readiness.assert_called_once_with(b"script", pathlib.Path("/proc/self/fd/7"))
        observed.assert_called_once_with(7)

    def test_darwin_readiness_runs_at_the_retained_root_and_restores_the_cwd(self) -> None:
        before = os.getcwd()
        root_fd = os.open(self.base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, root_fd)
        seen = []

        def readiness(_script_bytes, retained_root):
            seen.append((retained_root, os.path.realpath(os.getcwd())))
            return {"result": "READY"}

        with mock.patch.object(installer.sys, "platform", "darwin"), \
                mock.patch.object(installer, "run_readiness_check", side_effect=readiness):
            installer._retained_root_readiness(b"script", root_fd)
        self.assertEqual(seen, [(pathlib.Path("."), os.path.realpath(self.base))])
        self.assertEqual(os.getcwd(), before)

        with mock.patch.object(installer.sys, "platform", "darwin"), \
                mock.patch.object(installer, "run_readiness_check", side_effect=RuntimeError("synthetic")):
            with self.assertRaises(RuntimeError):
                installer._retained_root_readiness(b"script", root_fd)
        self.assertEqual(os.getcwd(), before)

    def test_darwin_git_inspection_follows_the_descriptor_not_the_pathname(self) -> None:
        repo = self.base / "target"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        root_fd = os.open(repo, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, root_fd)
        moved = self.base / "moved"
        os.replace(repo, moved)
        (moved / "retained.txt").write_text("x\n", encoding="utf-8", newline="\n")
        repo.mkdir()
        before = os.getcwd()
        with mock.patch.object(installer.sys, "platform", "darwin"):
            self.assertEqual(installer._retained_root_changed_paths(root_fd), ["retained.txt"])
        self.assertEqual(os.getcwd(), before)

    def test_darwin_check_reports_macos_fields(self) -> None:
        with self._host("arm64", "19.6.0"), mock.patch.object(
            installer, "_open_root_directory_fd", side_effect=AssertionError("opened"),
        ):
            result = installer.check_apply_platform(self.base)
        self.assertEqual(result, {
            "mode": "embedded-harness-apply-platform-check",
            "apply_platform_supported": False,
            "sys_platform": "darwin",
            "machine": "arm64",
            "openat2_syscall_number": None,
            "capability_probe": "not-run",
            "reason": self.UNSUPPORTED,
            "kernel_release": "19.6.0",
            "o_nofollow_any_flag": None,
        })
        for probe_effect, expected_probe, supported in (
            (None, "passed", True),
            (installer.InstallerInputError("O_NOFOLLOW_ANY capability probe failed: synthetic"), "failed", False),
        ):
            with self.subTest(expected_probe=expected_probe), self._host("x86_64", "24.6.0"), \
                    self._without_exposed_constant(), \
                    mock.patch.object(installer, "_probe_nofollow_any", side_effect=probe_effect) as probe, \
                    mock.patch.object(installer, "_probe_openat2") as linux_probe:
                result = installer.check_apply_platform(self.base)
            probe.assert_called_once()
            linux_probe.assert_not_called()
            self.assertEqual(result["apply_platform_supported"], supported)
            self.assertEqual(result["capability_probe"], expected_probe)
            self.assertEqual(result["o_nofollow_any_flag"], self.NOFOLLOW_ANY)
            self.assertEqual(result["kernel_release"], "24.6.0")
            self.assertIsNone(result["openat2_syscall_number"])

    def test_probe_rejects_a_reopen_that_is_not_the_retained_root(self) -> None:
        other = self.base / "other"
        other.mkdir()
        root_fd = os.open(self.base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, root_fd)
        with self._host("arm64", "24.6.0"), mock.patch.object(
            installer, "_open_nofollow_any",
            side_effect=lambda *_args: os.open(other, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC),
        ), mock.patch.object(installer, "_probe_kernel_honors_nofollow_any") as kernel_probe:
            with self.assertRaisesRegex(installer.InstallerInputError, "did not reopen the retained root"):
                installer._probe_nofollow_any(root_fd)
        kernel_probe.assert_not_called()

    def _kernel_probe(self, *, is_symlink: bool, **open_kwargs) -> None:
        mode = stat.S_IFLNK | 0o755 if is_symlink else stat.S_IFDIR | 0o755
        with self._host("arm64", "24.6.0"), self._without_exposed_constant(), mock.patch.object(
            installer.os, "lstat", return_value=os.stat_result((mode, 0, 0, 1, 0, 0, 0, 0, 0, 0)),
        ):
            self._fake_open(**open_kwargs)
            installer._probe_kernel_honors_nofollow_any()

    def test_kernel_probe_requires_eloop_on_a_known_symlink(self) -> None:
        self._kernel_probe(is_symlink=True, side_effect=OSError(errno.ELOOP, os.strerror(errno.ELOOP)))
        self.assertEqual(installer.os.open.call_args.args[0], "/etc")
        self.assertTrue(installer.os.open.call_args.args[1] & self.NOFOLLOW_ANY)

    def test_kernel_probe_fails_closed_when_the_flag_is_ignored_or_unverifiable(self) -> None:
        for is_symlink, open_kwargs, message in (
            (True, {"return_value": 12}, "did not honor O_NOFOLLOW_ANY"),
            (True, {"side_effect": OSError(errno.EACCES, os.strerror(errno.EACCES))}, "capability probe failed"),
            (False, {"side_effect": AssertionError("opened")}, "needs /etc to be a symlink"),
        ):
            with self.subTest(message=message), mock.patch.object(installer.os, "close"):
                with self.assertRaisesRegex(installer.InstallerInputError, message):
                    self._kernel_probe(is_symlink=is_symlink, **open_kwargs)

    def test_retained_root_cwd_withholds_relative_import_paths_and_restores_them(self) -> None:
        root_fd = os.open(self.base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, root_fd)
        before_cwd, before_path = os.getcwd(), list(sys.path)
        with mock.patch.object(sys, "path", ["", "relative/dir", "/abs/dir", *before_path]):
            with installer._cwd_at_retained_root(root_fd):
                self.assertEqual(os.path.realpath(os.getcwd()), os.path.realpath(self.base))
                self.assertTrue(all(entry and os.path.isabs(entry) for entry in sys.path))
                self.assertIn("/abs/dir", sys.path)
            self.assertEqual(sys.path[:3], ["", "relative/dir", "/abs/dir"])
        self.assertEqual(os.getcwd(), before_cwd)
        self.assertEqual(sys.path, before_path)

    def _plant_fake_git(self, directory: pathlib.Path) -> pathlib.Path:
        marker = self.base / "planted-git-ran"
        fake_git = directory / "git"
        fake_git.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 0\n", encoding="utf-8", newline="\n")
        fake_git.chmod(0o755)
        return marker

    def test_git_planted_in_the_target_root_never_runs_through_a_relative_path_entry(self) -> None:
        repo = self.base / "target"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        marker = self._plant_fake_git(repo)
        root_fd = os.open(repo, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, root_fd)
        for hostile_path in ("", ".", "relative/bin"):
            original = os.environ.get("PATH", "")
            with self.subTest(hostile_path=hostile_path), \
                    mock.patch.dict(os.environ, {"PATH": os.pathsep.join([hostile_path, original])}), \
                    mock.patch.object(installer.sys, "platform", "darwin"):
                self.assertEqual(installer._retained_root_changed_paths(root_fd), ["git"])
                self.assertEqual(os.environ["PATH"], os.pathsep.join([hostile_path, original]))
            self.assertFalse(marker.exists(), f"target-planted git ran via PATH entry {hostile_path!r}")

    def test_git_planted_in_the_target_is_not_found_when_invoked_from_inside_the_target(self) -> None:
        """The installer is commonly run from inside the target (`--target-root .`),
        so the working directory is already the target before the window opens."""
        repo = self.base / "target"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        marker = self._plant_fake_git(repo)
        root_fd = os.open(repo, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, root_fd)
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        real_git = os.path.realpath(shutil.which("git"))
        for hostile_path in ("", ".", "relative/bin"):
            original = os.environ.get("PATH", "")
            os.chdir(repo)
            with self.subTest(hostile_path=hostile_path), \
                    mock.patch.dict(os.environ, {"PATH": os.pathsep.join([hostile_path, original])}), \
                    mock.patch.object(installer.sys, "platform", "darwin"):
                with installer._cwd_at_retained_root(root_fd):
                    self.assertEqual(os.path.realpath(shutil.which("git")), real_git)
                self.assertEqual(installer._retained_root_changed_paths(root_fd), ["git"])
            os.chdir(before)
            self.assertFalse(marker.exists(), f"target-planted git was resolved via PATH entry {hostile_path!r}")

    def test_git_is_searched_only_in_absolute_path_entries(self) -> None:
        root_fd = os.open(self.base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, root_fd)
        original = os.environ.get("PATH", "")
        absolute_entries = [entry for entry in original.split(os.pathsep) if entry and os.path.isabs(entry)]
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["", ".", "rel", original])}), \
                mock.patch.object(installer.shutil, "which", wraps=shutil.which) as which:
            with installer._cwd_at_retained_root(root_fd):
                pass
        which.assert_called_once_with("git", path=os.pathsep.join(absolute_entries))

    def test_retained_root_window_pins_git_resolved_before_entering_it(self) -> None:
        root_fd = os.open(self.base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, root_fd)
        self._plant_fake_git(self.base)
        expected = os.path.abspath(shutil.which("git"))
        original = os.environ.get("PATH", "")
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["", ".", original])}):
            with installer._cwd_at_retained_root(root_fd):
                entries = os.environ["PATH"].split(os.pathsep)
                self.assertTrue(all(entry and os.path.isabs(entry) for entry in entries))
                self.assertEqual(shutil.which("git"), expected)
            self.assertEqual(os.environ["PATH"], os.pathsep.join(["", ".", original]))

    def test_an_unset_path_is_restored_as_unset(self) -> None:
        root_fd = os.open(self.base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, root_fd)
        git_dir = os.path.dirname(os.path.abspath(shutil.which("git")))
        default_entries = [entry for entry in os.defpath.split(os.pathsep) if entry and os.path.isabs(entry)]
        with mock.patch.dict(os.environ, clear=False), \
                mock.patch.object(installer.shutil, "which", return_value=os.path.join(git_dir, "git")) as which:
            os.environ.pop("PATH", None)
            with installer._cwd_at_retained_root(root_fd):
                self.assertEqual(os.environ["PATH"], os.pathsep.join([git_dir, *default_entries]))
            self.assertNotIn("PATH", os.environ)
        which.assert_called_once_with("git", path=os.pathsep.join(default_entries))

    def test_unresolvable_git_fails_closed_before_entering_the_retained_root(self) -> None:
        root_fd = os.open(self.base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, root_fd)
        before = os.getcwd()
        with mock.patch.object(installer.shutil, "which", return_value=None), \
                mock.patch.object(installer.os, "fchdir") as fchdir:
            with self.assertRaisesRegex(installer.InstallerInputError, "git executable"):
                with installer._cwd_at_retained_root(root_fd):
                    self.fail("the retained-root window must not open")
        fchdir.assert_not_called()
        self.assertEqual(os.getcwd(), before)

    def test_unreadable_working_directory_fails_closed_without_moving(self) -> None:
        root_fd = os.open(self.base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, root_fd)
        before = os.getcwd()
        with mock.patch.object(installer.os, "open", side_effect=OSError(errno.EACCES, "denied")), \
                mock.patch.object(installer.os, "fchdir") as fchdir:
            with self.assertRaisesRegex(installer.InstallerInputError, "working directory must be readable"):
                with installer._cwd_at_retained_root(root_fd):
                    self.fail("the retained-root window must not open")
        fchdir.assert_not_called()
        self.assertEqual(os.getcwd(), before)


@unittest.skipUnless(sys.platform == "darwin", "exercises the real macOS kernel")
class RealDarwinKernelTests(unittest.TestCase):
    """Unmocked checks of the xnu behavior the macOS primitive relies on."""

    def setUp(self) -> None:
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="darwin-kernel-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        (self.base / "regular.md").write_text("content\n", encoding="utf-8", newline="\n")
        (self.base / "sub").mkdir()
        (self.base / "sub" / "inner.md").write_text("inner\n", encoding="utf-8", newline="\n")
        os.symlink("regular.md", self.base / "link.md")
        os.symlink("missing.md", self.base / "dangling.md")
        os.symlink("sub", self.base / "linkdir")
        self.root_fd = os.open(self.base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self.addCleanup(os.close, self.root_fd)

    def test_this_host_is_supported_and_the_probe_passes(self) -> None:
        self.assertEqual(installer._nofollow_any_flag(), 0x20000000)
        result = installer.check_apply_platform(self.base)
        self.assertTrue(result["apply_platform_supported"], result)
        self.assertEqual(result["capability_probe"], "passed")

    def test_regular_leaf_opens(self) -> None:
        fd = installer._open_nofollow_any(self.root_fd, "regular.md", os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            self.assertEqual(os.read(fd, 100), b"content\n")
        finally:
            os.close(fd)

    def test_symlink_leaf_is_refused(self) -> None:
        with self.assertRaises(OSError) as caught:
            installer._open_nofollow_any(self.root_fd, "link.md", os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        self.assertEqual(caught.exception.errno, errno.ELOOP)

    def test_exclusive_create_never_follows_a_symlink_leaf(self) -> None:
        flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW
        for leaf in ("link.md", "dangling.md"):
            with self.subTest(leaf=leaf), self.assertRaises(FileExistsError):
                installer._open_nofollow_any(self.root_fd, leaf, flags, 0o644)
        self.assertFalse((self.base / "missing.md").exists())

    def test_kernel_honors_nofollow_any_at_an_intermediate_component(self) -> None:
        """Discriminating: the same lookup succeeds without the flag."""
        fd = os.open("linkdir/inner.md", os.O_RDONLY | os.O_CLOEXEC, dir_fd=self.root_fd)
        os.close(fd)
        with self.assertRaises(OSError) as caught:
            os.open("linkdir/inner.md", os.O_RDONLY | os.O_CLOEXEC | 0x20000000, dir_fd=self.root_fd)
        self.assertEqual(caught.exception.errno, errno.ELOOP)

    def test_kernel_rejects_nofollow_combined_with_nofollow_any(self) -> None:
        """Why the primitive replaces O_NOFOLLOW instead of adding to it."""
        with self.assertRaises(OSError) as caught:
            os.open("regular.md", os.O_RDONLY | os.O_NOFOLLOW | 0x20000000, dir_fd=self.root_fd)
        self.assertEqual(caught.exception.errno, errno.EINVAL)


class WindowsApplyPlatformTests(InstallerFixtureMixin, unittest.TestCase):
    """Windows gate, leaf rules, dispatch, and executable-lookup hardening.
    Mocked cases run everywhere and check decisions only; the
    `RealWindowsKernelTests` cases run only on Windows."""

    UNSUPPORTED = (
        "apply requires 64-bit Windows 10 1809 (build 17763) or later on AMD64 or ARM64 with "
        "NtCreateFile OBJ_DONT_REPARSE; refusing an unsafe fallback"
    )

    def _host(self, machine: str, build: Optional[int], sys_platform: str = "win32") -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(installer.sys, "platform", sys_platform))
        stack.enter_context(mock.patch.object(installer.platform, "machine", return_value=machine))
        stack.enter_context(mock.patch.object(installer, "_windows_build", return_value=build))
        return stack

    def test_pinned_values_and_64_bit_layouts_are_explicit(self) -> None:
        self.assertEqual(installer._OBJ_DONT_REPARSE, 0x00001000)
        self.assertEqual(installer._OBJ_CASE_INSENSITIVE, 0x00000040)
        self.assertEqual(installer._STATUS_REPARSE_POINT_ENCOUNTERED, 0xC000050B)
        self.assertEqual(installer._WINDOWS_MIN_BUILD, 17763)
        self.assertEqual(installer._WINDOWS_SUPPORTED_MACHINES, frozenset({"AMD64", "ARM64"}))
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(
                [ctypes.sizeof(structure) for structure in (
                    installer._UnicodeString, installer._ObjectAttributes, installer._IoStatusBlock,
                    installer._FileIdInfo, installer._FileStandardInfo, installer._FileAttributeTagInfo,
                    installer._Overlapped,
                )],
                [16, 48, 16, 24, 24, 8, 32],
            )
            self.assertEqual(
                [installer._ObjectAttributes.RootDirectory.offset, installer._ObjectAttributes.ObjectName.offset,
                 installer._ObjectAttributes.Attributes.offset, installer._ObjectAttributes.SecurityDescriptor.offset],
                [8, 16, 24, 32],
            )

    def test_supported_windows_hosts_pass_the_gate(self) -> None:
        for machine, build in (("AMD64", 17763), ("ARM64", 26100), ("amd64", 22631)):
            with self.subTest(machine=machine, build=build), self._host(machine, build):
                self.assertEqual(installer._require_ntcreatefile_platform(), build)

    def test_unsupported_windows_hosts_fail_closed(self) -> None:
        for machine, build, sys_platform in (
            ("AMD64", 17134, "win32"), ("ARM64", None, "win32"), ("x86", 22631, "win32"),
            ("ARM", 22631, "win32"), ("AMD64", 22631, "linux"), ("AMD64", 22631, "cygwin"),
        ):
            with self.subTest(machine=machine, build=build, sys_platform=sys_platform), \
                    self._host(machine, build, sys_platform):
                self.assertIsNone(installer._windows_platform_build())
                with self.assertRaises(installer.InstallerInputError) as caught:
                    installer._require_ntcreatefile_platform()
                self.assertEqual(str(caught.exception), self.UNSUPPORTED)

    def test_windows_leaf_rules(self) -> None:
        for leaf in (*COMMON_MANAGED_ARTIFACTS, *CLAUDE_MANAGED_ARTIFACTS, *CODEX_MANAGED_ARTIFACTS,
                     "CONSOLE.md", "nullable.md", "COM10.md"):
            with self.subTest(leaf=leaf):
                installer._require_windows_leaf(leaf)
        for leaf in ("a:b", "file.md:stream", "NUL", "nul.md", "Com1.txt", "LPT\u00b9", "CONIN$", "aux .md",
                     "name.", "name ", "a<b", "a>b", 'a"b', "a|b", "a?b", "a*b", "tab\tx", ".", "..", "a/b", "a\\b", ""):
            with self.subTest(leaf=leaf), self.assertRaises(installer.InstallerInputError):
                installer._require_windows_leaf(leaf)

    def test_unsafe_leaf_never_reaches_ntcreatefile(self) -> None:
        with self._host("AMD64", 22631), mock.patch.object(installer, "_nt_create_file") as nt_create:
            for leaf in ("a:b", "NUL.md", "a/b"):
                with self.subTest(leaf=leaf), self.assertRaises(installer.InstallerInputError):
                    installer._open_ntcreatefile(5, leaf, 0, 0, installer._NT_FILE_OPEN)
        nt_create.assert_not_called()

    def test_ntstatus_mapping_fails_closed(self) -> None:
        self.assertIsInstance(installer._win_ntstatus_error(0xC0000035, "x"), FileExistsError)
        self.assertIsInstance(installer._win_ntstatus_error(0xC0000034, "x"), FileNotFoundError)
        self.assertIsInstance(installer._win_ntstatus_error(0xC000003A, "x"), FileNotFoundError)
        loop = installer._win_ntstatus_error(0xC000050B, "x")
        self.assertIsInstance(loop, OSError)
        self.assertEqual(loop.errno, errno.ELOOP)
        unavailable = installer._win_ntstatus_error(0xC000000D, "x")
        self.assertIsInstance(unavailable, installer.InstallerInputError)
        self.assertIn("OBJ_DONT_REPARSE capability is unavailable", str(unavailable))

    def test_apply_dispatches_to_the_windows_orchestration(self) -> None:
        documents = self.build_all()
        sentinel = {"result": "windows-apply"}
        with mock.patch.object(installer.sys, "platform", "win32"), \
                mock.patch.object(installer, "_harden_windows_executable_lookup") as harden, \
                mock.patch.object(installer, "_apply_installation_windows", return_value=sentinel) as windows_apply, \
                mock.patch.object(installer, "apply_installation", side_effect=AssertionError("posix apply")):
            report = installer.generate_installation(
                self.harness_root, self.target_root, documents["adaptation"], documents["bootstrap"],
                documents["pilot"], documents["request"], apply_mode=True,
            )
        self.assertIs(report, sentinel)
        harden.assert_called_once_with()
        windows_apply.assert_called_once()

    def test_windows_retained_root_helpers_use_the_final_path_of_the_handle(self) -> None:
        final = pathlib.Path("C:/retained/target")
        with mock.patch.object(installer.sys, "platform", "win32"), \
                mock.patch.object(installer, "_win_final_path", return_value=final) as final_path, \
                mock.patch.object(installer, "run_readiness_check", return_value={"result": "READY"}) as readiness, \
                mock.patch.object(installer, "observed_changed_paths", return_value=["a"]) as observed, \
                mock.patch.object(installer, "_cwd_at_retained_root", side_effect=AssertionError("cwd changed")):
            installer._retained_root_readiness(b"script", 9)
            self.assertEqual(installer._retained_root_changed_paths(9), ["a"])
        readiness.assert_called_once_with(b"script", final)
        observed.assert_called_once_with(final)
        self.assertEqual(final_path.call_args_list, [mock.call(9), mock.call(9)])

    def test_rooted_windows_path_entries(self) -> None:
        for entry in ("C:\\Program Files\\Git\\cmd", "c:/tools", "\\\\server\\share\\bin"):
            with self.subTest(entry=entry):
                self.assertTrue(installer._is_rooted_windows_path(entry))
        for entry in ("", ".", "..", "bin", ".\\bin", "\\bin", "/bin", "C:bin", "C:"):
            with self.subTest(entry=entry):
                self.assertFalse(installer._is_rooted_windows_path(entry))

    def test_volume_without_posix_deletion_fails_closed_before_any_write(self) -> None:
        with self._host("AMD64", 22631), mock.patch.object(installer, "_win_file_identity", return_value=(1, b"x" * 16)), \
                mock.patch.object(installer, "_win_volume_flags", return_value=0), \
                mock.patch.object(installer, "_win_api", side_effect=AssertionError("junction probe reached")):
            with self.assertRaisesRegex(installer.InstallerInputError, "does not support POSIX-semantics deletion"):
                installer._probe_ntcreatefile(5)

    def test_scripts_outside_the_installer_refuse_windows(self) -> None:
        import attest_embedded_harness_baseline
        import attest_target_project_pilot_refresh
        import check_policy_binding_drift
        for module in (attest_embedded_harness_baseline, attest_target_project_pilot_refresh, check_policy_binding_drift):
            stderr = io.StringIO()
            with self.subTest(module=module.__name__), mock.patch.object(module.sys, "platform", "win32"), \
                    mock.patch.object(sys, "stderr", stderr):
                self.assertEqual(module.main([]), 1)
            self.assertIn("is not supported on Windows", stderr.getvalue())

    @unittest.skipUnless(IS_WINDOWS, "Windows PATH entries need a drive or UNC root")
    def test_executable_lookup_hardening_keeps_only_absolute_path_entries(self) -> None:
        git_dir = self.base / "git-bin"
        git_dir.mkdir()
        (git_dir / "git.exe").write_bytes(b"")
        absolute_other = str(self.base / "other-bin")
        hostile = os.pathsep.join(["", ".", "relative/bin", str(git_dir), absolute_other])
        with mock.patch.dict(os.environ, {"PATH": hostile}):
            os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
            installer._harden_windows_executable_lookup()
            self.assertEqual(os.environ["PATH"], os.pathsep.join([str(git_dir), absolute_other]))
            self.assertIn("NoDefaultCurrentDirectoryInExePath", os.environ)
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([".", absolute_other])}):
            with self.assertRaisesRegex(installer.InstallerInputError, "git.exe was not found"):
                installer._harden_windows_executable_lookup()

    def test_windows_check_reports_windows_fields(self) -> None:
        with self._host("AMD64", 17134), mock.patch.object(
            installer, "_win_open_root_directory", side_effect=AssertionError("opened"),
        ):
            result = installer.check_apply_platform(self.base)
        self.assertEqual(result, {
            "mode": "embedded-harness-apply-platform-check",
            "apply_platform_supported": False,
            "sys_platform": "win32",
            "machine": "AMD64",
            "openat2_syscall_number": None,
            "capability_probe": "not-run",
            "reason": self.UNSUPPORTED,
            "windows_build": 17134,
            "obj_dont_reparse_flag": None,
        })
        for probe_effect, expected_probe, supported in (
            (None, "passed", True),
            (installer.InstallerInputError("NtCreateFile capability probe failed: synthetic"), "failed", False),
        ):
            with self.subTest(expected_probe=expected_probe), self._host("ARM64", 26100), \
                    mock.patch.object(installer, "_win_open_root_directory", return_value=77), \
                    mock.patch.object(installer, "_win_close") as close, \
                    mock.patch.object(installer, "_probe_ntcreatefile", side_effect=probe_effect) as probe:
                result = installer.check_apply_platform(self.base)
            probe.assert_called_once_with(77)
            close.assert_called_once_with(77)
            self.assertEqual(result["apply_platform_supported"], supported)
            self.assertEqual(result["capability_probe"], expected_probe)
            self.assertEqual(result["windows_build"], 26100)
            self.assertEqual(result["obj_dont_reparse_flag"], 0x00001000)
            self.assertIsNone(result["openat2_syscall_number"])


@unittest.skipUnless(IS_WINDOWS, "exercises the real Windows kernel")
class RealWindowsKernelTests(unittest.TestCase):
    """Unmocked checks of the NT behavior the Windows primitive relies on."""

    SHARE_ALL = 0x1 | 0x2 | 0x4

    def setUp(self) -> None:
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="windows-kernel-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.root = installer._win_open_root_directory(self.base)
        self.addCleanup(installer._win_close, self.root)

    def _junction(self, name: str, target: pathlib.Path) -> None:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.base / name), str(target)], check=True, capture_output=True)

    def test_project_local_authority_through_a_junction_is_rejected(self) -> None:
        """A junction needs no privilege and `Path.is_symlink()` does not see it."""
        target = self.base / "target"
        outside = self.base / "outside"
        target.mkdir()
        outside.mkdir()
        (outside / "project-local-authority.md").write_text("# outside authority\n", encoding="utf-8", newline="\n")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(target / "docs"), str(outside)], check=True, capture_output=True)
        with self.assertRaisesRegex(installer.InstallerInputError, "must not traverse or name a symlink"):
            installer.validate_project_local_authority(
                target.resolve(), {"project_local_authority_path": "docs/project-local-authority.md"}, ["claude"],
            )

    def test_this_host_is_supported_and_the_probe_passes(self) -> None:
        result = installer.check_apply_platform(self.base)
        self.assertTrue(result["apply_platform_supported"], result)
        self.assertEqual(result["capability_probe"], "passed")
        self.assertEqual(result["windows_build"], sys.getwindowsversion().build)
        self.assertEqual(result["obj_dont_reparse_flag"], 0x00001000)

    def test_obj_dont_reparse_refuses_a_final_component_junction(self) -> None:
        (self.base / "real").mkdir()
        self._junction("junc", self.base / "real")
        status, handle = installer._nt_create_file(
            self.root, "junc", 0, self.SHARE_ALL, installer._NT_FILE_OPEN, installer._NT_FILE_DIRECTORY_FILE,
        )
        self.assertEqual(status, 0xC000050B, f"handle {handle}")
        with self.assertRaises(OSError):
            installer._open_ntcreatefile(self.root, "junc", 0, self.SHARE_ALL, installer._NT_FILE_OPEN)

    @requires_symlinks
    def test_symlink_leaf_is_refused_and_never_followed_by_create(self) -> None:
        (self.base / "regular.md").write_bytes(b"content\n")
        (self.base / "link.md").symlink_to(self.base / "regular.md")
        (self.base / "dangling.md").symlink_to(self.base / "missing.md")
        with self.assertRaises(OSError) as caught:
            installer._open_ntcreatefile(self.root, "link.md", 0, self.SHARE_ALL, installer._NT_FILE_OPEN)
        self.assertEqual(caught.exception.errno, errno.ELOOP)
        # Exclusive creation over an existing symlink is refused either as a
        # name collision or, because OBJ_DONT_REPARSE is checked first, as a
        # reparse point (observed on Windows Server 2025 and Windows 11 arm64).
        for leaf in ("link.md", "dangling.md"):
            with self.subTest(leaf=leaf):
                with self.assertRaises(OSError) as refused:
                    installer._open_ntcreatefile(self.root, leaf, 0x2, 0x1 | 0x4, installer._NT_FILE_CREATE)
                self.assertIn(refused.exception.errno, (errno.EEXIST, errno.ELOOP))
        self.assertFalse((self.base / "missing.md").exists())
        self.assertEqual((self.base / "regular.md").read_bytes(), b"content\n")
        with self.assertRaisesRegex(installer.InstallerInputError, "could not create approved artifact|never overwritten"):
            installer._win_write_new_file(
                self.root, {"target_path": "link.md", "sha256": "0" * 64, "content": b"x\n"},
                installer._WindowsWriteTracker(),
            )

    def test_target_volume_supports_posix_deletion(self) -> None:
        self.assertTrue(installer._win_volume_flags(self.root) & installer._WIN_FILE_SUPPORTS_POSIX_UNLINK_RENAME)

    def test_digest_mismatch_is_detected_from_the_retained_handle(self) -> None:
        tracker = installer._WindowsWriteTracker()
        self.addCleanup(tracker.close_all)
        installer._win_write_new_file(self.root, {"target_path": "leaf.md", "sha256": "0" * 64, "content": b"x\n"}, tracker)
        with self.assertRaisesRegex(installer.InstallerInputError, "does not match its planned content digest"):
            installer._win_verify_retained_artifact(self.root, tracker.created_files[0])

    def test_root_identity_drift_is_detected(self) -> None:
        identity = installer._win_file_identity(self.root)
        with self.assertRaisesRegex(installer.InstallerInputError, "retained target-root descriptor identity drifted"):
            installer._win_verify_root_identity(self.root, self.base, (identity[0], bytes(16)))
        other = self.base / "other"
        other.mkdir()
        with self.assertRaisesRegex(installer.InstallerInputError, "target-root pathname identity drifted"):
            installer._win_verify_root_identity(self.root, other, identity)
        installer._win_verify_root_identity(self.root, self.base, identity)

    def test_exclusive_create_collides_with_a_case_variant(self) -> None:
        tracker = installer._WindowsWriteTracker()
        self.addCleanup(tracker.close_all)
        installer._win_write_new_file(self.root, {"target_path": "leaf.md", "sha256": "0" * 64, "content": b"x\n"}, tracker)
        with self.assertRaisesRegex(installer.InstallerInputError, "already exists and is never overwritten"):
            installer._win_write_new_file(self.root, {"target_path": "LEAF.MD", "sha256": "0" * 64, "content": b"y\n"}, tracker)

    def test_rollback_removes_exactly_the_retained_file(self) -> None:
        content = b"retained\n"
        tracker = installer._WindowsWriteTracker()
        installer._win_write_new_file(
            self.root, {"target_path": "leaf.md", "sha256": hashlib.sha256(content).hexdigest(), "content": content}, tracker,
        )
        installer._win_verify_retained_artifact(self.root, tracker.created_files[0])
        self.assertEqual((True, []), tracker.rollback(self.root))
        self.assertFalse((self.base / "leaf.md").exists())

    def test_external_hard_link_is_detected_and_rollback_reported_incomplete(self) -> None:
        content = b"x\n"
        tracker = installer._WindowsWriteTracker()
        installer._win_write_new_file(
            self.root, {"target_path": "leaf.md", "sha256": hashlib.sha256(content).hexdigest(), "content": content}, tracker,
        )
        subprocess.run(["cmd", "/c", "mklink", "/H", str(self.base / "external.md"), str(self.base / "leaf.md")],
                       check=True, capture_output=True)
        with self.assertRaisesRegex(installer.InstallerInputError, "unexpected hard link"):
            installer._win_verify_retained_artifact(self.root, tracker.created_files[0])
        completed, failures = tracker.rollback(self.root)
        self.assertFalse(completed)
        self.assertEqual(failures, ["rollback detected remaining links to an installer-created artifact"])
        self.assertTrue((self.base / "external.md").exists())

    def test_retained_root_cannot_be_renamed_and_final_path_names_it(self) -> None:
        self.assertEqual(os.path.normcase(str(installer._win_final_path(self.root))), os.path.normcase(str(self.base)))
        with self.assertRaises(PermissionError):
            os.rename(self.base, self.base.with_name(self.base.name + "-renamed"))

    def test_named_mutex_excludes_another_thread_until_released(self) -> None:
        identity = installer._win_file_identity(self.root)
        mutex = installer._win_acquire_root_lock(identity)
        self.assertIsNotNone(mutex)
        outcome: List[Optional[int]] = []
        worker = threading.Thread(target=lambda: outcome.append(installer._win_acquire_root_lock(identity)))
        worker.start()
        worker.join()
        self.assertEqual(outcome, [None])
        installer._win_release_root_lock(mutex)

    def test_hardening_stops_a_git_planted_in_the_working_directory(self) -> None:
        planted = self.base / "target"
        planted.mkdir()
        shutil.copyfile(pathlib.Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe", planted / "git.exe")
        original = os.environ.get("PATH", "")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(planted)
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join(["", ".", original])}):
            os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
            before = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout
            self.assertFalse(before.startswith("git version"), "the planted git.exe should run without hardening")
            installer._harden_windows_executable_lookup()
            after = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout
        self.assertTrue(after.startswith("git version"), after)


# ---------------------------------------------------------------------------
# Report and request schema invariants
# ---------------------------------------------------------------------------


class SchemaEvaluabilityTests(unittest.TestCase):
    """Every schema the installer validates must be one its own bounded
    evaluator can actually evaluate.

    `_schema_errors` refuses any keyword it does not implement, which is the
    right fail-closed behaviour -- but it means a checked-in schema using
    such a keyword is not "strictly validated", it is *never* validated:
    every document reaching that branch is rejected outright. That failure
    only surfaces when some document finally exercises the branch, which for
    an optional property can be long after the schema was written."""

    def test_installer_validated_schemas_use_only_evaluable_keywords(self) -> None:
        supported = installer._SCHEMA_ASSERTION_KEYWORDS | installer._SCHEMA_ANNOTATION_KEYWORDS
        offenders = []

        def walk(node: object, path: str) -> None:
            if isinstance(node, dict):
                for key, value in node.items():
                    if key in ("properties", "$defs"):
                        for name, sub in (value or {}).items():
                            walk(sub, f"{path}.{key}.{name}")
                        continue
                    if key not in supported:
                        offenders.append(f"{path}.{key}")
                    walk(value, f"{path}.{key}")
            elif isinstance(node, list):
                for index, item in enumerate(node):
                    walk(item, f"{path}[{index}]")

        # Exactly the four documents `generate_installation` feeds to
        # `_schema_errors`. Schemas the installer only copies verbatim into a
        # target (the task-run record schema, the readiness schema) are
        # enforced by their own validators and are deliberately out of scope.
        evaluated = (
            installer.ADAPTATION_SCHEMA_PATH_ON_DISK,
            installer.BOOTSTRAP_SCHEMA_PATH_ON_DISK,
            installer.PILOT_EVALUATION_SCHEMA_PATH_ON_DISK,
            installer.REQUEST_SCHEMA_PATH_ON_DISK,
        )
        for relative in evaluated:
            walk(json.loads((REPO_ROOT / relative).read_text(encoding="utf-8")), relative)
        self.assertEqual(offenders, [], f"schema keywords the installer cannot evaluate: {offenders}")


class SchemaInvariantTests(InstallerFixtureMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.report_schema = json.loads(REPORT_SCHEMA_PATH.read_text(encoding="utf-8"))
        cls.request_schema = json.loads(REQUEST_SCHEMA_PATH.read_text(encoding="utf-8"))

    def _base_installed_report(self, **overrides) -> dict:
        report = {
            "$schema": "../schemas/embedded-harness-installation-report.schema.json",
            "schema_version": 1,
            "mode": "embedded-harness-installation",
            "operation": "apply",
            "dry_run": False,
            "installation_scope": "core-only",
            "source": {
                "adaptation_plan_sha256": "a" * 64,
                "bootstrap_adoption_plan_sha256": "b" * 64,
                "pilot_evaluation_sha256": "c" * 64,
                "installation_request_sha256": "d" * 64,
            },
            "harness_source": {
                "repository": "example/harness-repository",
                "version": "0.1.0-dev.1",
                "commit": "0" * 40,
            },
            "target_project": {
                "repository": "example/target-project",
                "default_branch": "main",
                "project_kind": "service",
            },
            "target_task_branch": "agent/example-installation",
            "expected_target_base_commit": "1" * 40,
            "project_local_authority_path": "docs/project-local-authority.md",
            "selected_agents": ["claude", "codex"],
            "planned_artifacts": [
                {"role": "repository-rules", "target_path": "PROJECT_RULES.md", "sha256": "e" * 64}
            ],
            "conflicts": [],
            "blocked": False,
            "concurrency_control": {
                "mode": "advisory-exclusive-target-root",
                "required": True,
                "acquired": True,
            },
            "readiness": {"result": "READY", "claude_ready": True, "codex_ready": True},
            "writes_attempted": True,
            "writes_completed": True,
            "rollback_attempted": False,
            "rollback_completed": False,
            "result": "installed",
            "ownership": {"installed_files_owner": "target-project", "configuration_owner": "target-project"},
            "deployment_performed": False,
            "target_git_commit_performed": False,
            "target_git_push_performed": False,
            "target_pull_request_created": False,
            "automatic_upgrade_performed": False,
        }
        report.update(overrides)
        return report

    def test_valid_installed_report_accepted(self) -> None:
        self.assertEqual(validate_against(self._base_installed_report(), self.report_schema), [])

    def test_installed_with_writes_not_completed_rejected(self) -> None:
        payload = self._base_installed_report(writes_completed=False)
        self.assertTrue(validate_against(payload, self.report_schema))

    def test_installed_with_non_ready_readiness_rejected(self) -> None:
        payload = self._base_installed_report(
            readiness={"result": "NOT_READY", "claude_ready": True, "codex_ready": True}
        )
        self.assertTrue(validate_against(payload, self.report_schema))

    def test_installed_with_null_readiness_rejected(self) -> None:
        self.assertTrue(validate_against(self._base_installed_report(readiness=None), self.report_schema))

    def test_dry_run_with_writes_rejected(self) -> None:
        payload = self._base_installed_report(
            operation="dry-run", dry_run=True, result="planned",
            writes_attempted=True, writes_completed=True,
        )
        self.assertTrue(validate_against(payload, self.report_schema))

    def test_blocked_with_remaining_writes_rejected(self) -> None:
        payload = self._base_installed_report(
            result="blocked", blocked=True, writes_completed=True,
            conflicts=[{"code": "target-path-conflict", "subject": "PROJECT_RULES.md", "reason": "exists"}],
        )
        self.assertTrue(validate_against(payload, self.report_schema))

    def test_rolled_back_with_installation_success_rejected(self) -> None:
        payload = self._base_installed_report(
            result="rolled-back", rollback_attempted=True, writes_completed=True,
        )
        self.assertTrue(validate_against(payload, self.report_schema))

    def test_selected_claude_without_claude_ready_rejected(self) -> None:
        payload = self._base_installed_report(
            selected_agents=["claude"],
            readiness={"result": "READY", "claude_ready": False, "codex_ready": False},
        )
        self.assertTrue(validate_against(payload, self.report_schema))

    def test_selected_codex_without_codex_ready_rejected(self) -> None:
        payload = self._base_installed_report(
            selected_agents=["codex"],
            readiness={"result": "READY", "claude_ready": False, "codex_ready": False},
        )
        self.assertTrue(validate_against(payload, self.report_schema))

    def test_blocked_flag_without_blocked_result_rejected(self) -> None:
        self.assertTrue(validate_against(self._base_installed_report(blocked=True), self.report_schema))

    def test_valid_blocked_report_accepted(self) -> None:
        payload = self._base_installed_report(
            result="blocked", blocked=True, writes_attempted=False, writes_completed=False,
            readiness=None,
            conflicts=[{"code": "target-path-conflict", "subject": "PROJECT_RULES.md", "reason": "exists"}],
        )
        self.assertEqual(validate_against(payload, self.report_schema), [])

    def test_valid_rolled_back_report_accepted(self) -> None:
        payload = self._base_installed_report(
            result="rolled-back", writes_attempted=True, writes_completed=False,
            rollback_attempted=True, rollback_completed=True,
            readiness={"result": "NOT_READY", "claude_ready": False, "codex_ready": False},
        )
        self.assertEqual(validate_against(payload, self.report_schema), [])

    def test_valid_planned_report_accepted(self) -> None:
        payload = self._base_installed_report(
            operation="dry-run", dry_run=True, result="planned",
            writes_attempted=False, writes_completed=False, readiness=None,
            concurrency_control={"mode": "advisory-exclusive-target-root", "required": True, "acquired": False},
        )
        self.assertEqual(validate_against(payload, self.report_schema), [])

    def test_generated_reports_validate_against_the_real_schema(self) -> None:
        documents = self.build_all()
        planned = self.run_installer(documents)
        self.assertEqual(validate_against(planned, self.report_schema), [])
        installed = self.run_installer(documents, apply_mode=True)
        self.assertEqual(validate_against(installed, self.report_schema), [])

    def test_generated_blocked_report_validates(self) -> None:
        documents = self.build_all(managed_paths=["docs/adopted-governance/"])
        report = self.run_installer(documents)
        self.assertEqual(validate_against(report, self.report_schema), [])

    def test_generated_rolled_back_report_validates(self) -> None:
        documents = self.build_all()

        def hook(_phase, target_path, _root):
            if target_path == "CLAUDE.md":
                raise installer.InstallerInputError("injected failure")

        report = self.run_installer(documents, apply_mode=True, write_hook=hook)
        self.assertEqual(validate_against(report, self.report_schema), [])

    def test_example_documents_validate_against_their_schemas(self) -> None:
        request = json.loads(REQUEST_EXAMPLE_PATH.read_text(encoding="utf-8"))
        report = json.loads(REPORT_EXAMPLE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(validate_against(request, self.request_schema), [])
        self.assertEqual(validate_against(report, self.report_schema), [])

    def test_example_request_is_accepted_by_the_installer_contract(self) -> None:
        request = json.loads(REQUEST_EXAMPLE_PATH.read_text(encoding="utf-8"))
        bound = installer.validate_installation_request("installation-request", request)
        self.assertEqual(bound["selected_agents"], ["claude", "codex"])

    def test_example_request_source_digests_match_the_example_chain(self) -> None:
        request = json.loads(REQUEST_EXAMPLE_PATH.read_text(encoding="utf-8"))
        for key, rel in (
            ("adaptation_plan_sha256", "examples/core-only-adaptation-plan.example.json"),
            ("bootstrap_adoption_plan_sha256", "examples/target-project-bootstrap-adoption-plan.example.json"),
            ("pilot_evaluation_sha256", "examples/target-project-pilot-evaluation.example.json"),
        ):
            document = json.loads((REPO_ROOT / rel).read_text(encoding="utf-8"))
            expected = installer.sha256_hex(installer.canonical_json_bytes(document))
            self.assertEqual(request["source"][key], expected, rel)

    def test_example_report_artifacts_match_a_bundle_regeneration(self) -> None:
        request = json.loads(REQUEST_EXAMPLE_PATH.read_text(encoding="utf-8"))
        report = json.loads(REPORT_EXAMPLE_PATH.read_text(encoding="utf-8"))
        adaptation = json.loads(
            (REPO_ROOT / "examples" / "core-only-adaptation-plan.example.json").read_text(encoding="utf-8")
        )
        bound = installer.validate_installation_request("installation-request", request)
        bound_adaptation = installer.validate_adaptation_plan("adaptation-plan", adaptation)
        verified_bytes = {path: (REPO_ROOT / path).read_bytes() for path in installer.PINNED_SOURCE_PATHS}
        artifacts = installer.plan_artifacts(verified_bytes, bound, bound_adaptation, report["source"])
        regenerated = [
            {"role": a["role"], "target_path": a["target_path"], "sha256": a["sha256"]} for a in artifacts
        ]
        self.assertEqual(report["planned_artifacts"], regenerated)


# ---------------------------------------------------------------------------
# Static boundaries
# ---------------------------------------------------------------------------


class StaticBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = INSTALLER_SCRIPT.read_text(encoding="utf-8")

    def test_no_shell_subprocess(self) -> None:
        """No subprocess call may enable shell interpretation.

        Checked structurally rather than by substring, so the module's own
        prose explaining that `shell=True` is never used cannot mask a real
        occurrence, and cannot falsely fail the check either.
        """
        import ast

        tree = ast.parse(self.text)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg == "shell":
                    self.assertFalse(
                        isinstance(keyword.value, ast.Constant) and keyword.value.value,
                        "a subprocess call enables shell interpretation",
                    )

    def test_no_network_import(self) -> None:
        import ast

        tree = ast.parse(self.text)
        forbidden = {"socket", "urllib", "http", "requests", "ftplib", "telnetlib", "smtplib", "ssl"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".")[0], forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split(".")[0], forbidden)

    def test_git_is_invoked_only_through_the_two_read_only_helpers(self) -> None:
        """Only the fixed read-only helpers may invoke Git subprocesses."""
        import ast

        tree = ast.parse(self.text)
        call_sites = []
        for parent in ast.walk(tree):
            if not isinstance(parent, ast.FunctionDef):
                continue
            for node in ast.walk(parent):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "subprocess"
                ):
                    call_sites.append(parent.name)
        self.assertEqual(
            sorted(call_sites), ["_git_blob_bytes", "_run_git", "observed_changed_paths_from_retained_root"],
            f"unexpected subprocess call sites: {call_sites}",
        )

    def test_every_git_subcommand_is_read_only(self) -> None:
        """Every literal Git subcommand passed to either of the two
        blessed Git call sites is read-only. This extracts the actual
        subcommand from each call shape rather than filtering against the
        allowlist while scanning, so an unrecognized (potentially
        mutating) verb is still collected into `observed` and fails the
        final assertion instead of being silently skipped."""
        import ast

        read_only_subcommands = {"rev-parse", "config", "status", "symbolic-ref", "ls-tree", "cat-file"}
        tree = ast.parse(self.text)
        observed = set()

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name) and node.func.id in ("_run_git", "_require_git"):
                # _run_git(repo_root, [<subcommand>, ...]) /
                # _require_git(repo_root, [<subcommand>, ...], label)
                for argument in node.args:
                    if isinstance(argument, ast.List) and argument.elts:
                        first = argument.elts[0]
                        if isinstance(first, ast.Constant) and isinstance(first.value, str):
                            observed.add(first.value)
            elif (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "subprocess"
                and node.func.attr == "run"
            ):
                # subprocess.run(["git", "-C", <non-literal repo path>,
                # <subcommand>, ...], ...): the subcommand is the first
                # string literal after "git" and "-C" (the repo-root
                # argument itself is never a literal, so it is naturally
                # excluded by only collecting `ast.Constant` elements).
                for argument in node.args:
                    if not isinstance(argument, ast.List):
                        continue
                    literals = [
                        element.value for element in argument.elts
                        if isinstance(element, ast.Constant) and isinstance(element.value, str)
                    ]
                    after_git = literals[1:] if literals[:1] == ["git"] else literals
                    after_dash_c = after_git[1:] if after_git[:1] == ["-C"] else after_git
                    if after_dash_c:
                        observed.add(after_dash_c[0])

        self.assertTrue(observed, "no Git subcommand literals were found")
        self.assertEqual(observed - read_only_subcommands, set())

    def test_apply_requires_explicit_option(self) -> None:
        self.assertIn('"--apply"', self.text)
        self.assertIn('action="store_true"', self.text)

    def test_bundle_sources_exist_and_are_lf_utf8(self) -> None:
        for relative in BUNDLE_SOURCE_FILES:
            path = REPO_ROOT / relative
            self.assertTrue(path.is_file(), relative)
            raw = path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), relative)
            self.assertNotIn(b"\r", raw, relative)
            self.assertTrue(raw.endswith(b"\n"), relative)
            raw.decode("utf-8")

    def test_every_template_has_a_declared_placeholder_contract(self) -> None:
        for spec in installer.ARTIFACT_SPECS:
            if spec.kind != "template":
                continue
            self.assertIn(spec.source, installer.TEMPLATE_PLACEHOLDERS, spec.source)
            declared = installer.TEMPLATE_PLACEHOLDERS[spec.source]
            text = (REPO_ROOT / spec.source).read_text(encoding="utf-8")
            found = installer.PLACEHOLDER_PATTERN.findall(text)
            self.assertEqual(set(found), set(declared), spec.source)
            for name in declared:
                self.assertEqual(found.count(name), 1, f"{spec.source}: {name}")

    def test_artifact_targets_are_unique_and_safe(self) -> None:
        targets = [spec.target for spec in installer.ARTIFACT_SPECS]
        self.assertEqual(len(targets), len(set(targets)))
        for target in targets:
            self.assertTrue(installer._is_safe_repo_relative_path(target), target)

    def test_artifact_targets_are_flat_and_use_the_managed_prefix(self) -> None:
        for spec in installer.ARTIFACT_SPECS:
            self.assertNotIn("/", spec.target)
            if spec.target not in {"PROJECT_RULES.md", "AGENTS.md", "CLAUDE.md"}:
                self.assertTrue(spec.target.startswith(installer.MANAGED_FILE_PREFIX), spec.target)

    def test_selected_artifact_sets_match_independent_exact_contract(self) -> None:
        for selected_agents, expected in (
            (("claude",), CLAUDE_MANAGED_ARTIFACTS),
            (("codex",), CODEX_MANAGED_ARTIFACTS),
            (("claude", "codex"), BOTH_MANAGED_ARTIFACTS),
        ):
            with self.subTest(selected_agents=selected_agents):
                actual = {spec.target for spec in installer._selected_specs(selected_agents)}
                self.assertEqual(actual, expected)
                self.assertEqual(len(actual), 18 if len(selected_agents) == 1 else 19)

    def test_flat_prefix_is_not_implicit_managed_path_authority(self) -> None:
        self.assertFalse(installer._is_covered_by_managed_path(
            ".ai-harness-VALIDATION.md", [installer.MANAGED_FILE_PREFIX]
        ))
        self.assertFalse(installer._overlaps_protected_resource(
            ".ai-harness-VALIDATION.md", [installer.MANAGED_FILE_PREFIX]
        ))


class RealHarnessCheckoutTests(InstallerFixtureMixin, unittest.TestCase):
    """Prove the bundle actually shipped in this repository renders and
    plans, using a fresh synthetic commit of this repository's current
    working-tree bundle content as the harness source.

    This deliberately does not use `REPO_ROOT` with this repository's own
    `HEAD` directly: the working tree may carry in-progress, not-yet
    -committed edits relative to `HEAD` (exactly this repository's own
    normal development state), and the pinned-commit-byte verification
    this installer performs is specifically designed to reject that
    mismatch. Committing a fresh synthetic snapshot of the current
    on-disk bundle content instead still exercises the real, current
    template/readiness/schema files from this repository, without
    depending on this repository's own commit history being clean.
    """

    def test_dry_run_against_this_repository_bundle_as_harness_root(self) -> None:
        real_version = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.build_harness()
        (self.harness_root / installer.VERSION_FILE_PATH).write_text(real_version + "\n", encoding="utf-8", newline="\n")
        _git(self.harness_root, "commit", "-a", "-q", "-m", "use this repository's real VERSION")
        harness_head = _git(self.harness_root, "rev-parse", "HEAD").strip()

        target_head = self.build_target({"docs/project-local-authority.md": "# Synthetic project-local authority\n"})

        def use_real_harness(document):
            document["harness_source"] = {
                "repository": HARNESS_REPOSITORY, "version": real_version, "commit": harness_head,
            }

        documents = self.build_documents(
            harness_head, target_head,
            adaptation_mutate=use_real_harness,
            bootstrap_mutate=use_real_harness,
            request_mutate=use_real_harness,
        )
        report = installer.generate_installation(
            self.harness_root, self.target_root, documents["adaptation"], documents["bootstrap"],
            documents["pilot"], documents["request"],
        )
        self.assertEqual(report["result"], "planned")
        self.assertEqual(report["conflicts"], [])
        self.assertEqual(self.target_entries(), ["README.md", "docs", "docs/project-local-authority.md"])


def _generate_bootstrap_plan(selected_level: str, risk_signals, mutation_scope) -> dict:
    """Generate a real bootstrap plan via the authoritative planner for an
    arbitrary selected_level/risk_signals/mutation_scope combination,
    reusing the checked-in Core-only adaptation plan example. Shared by the
    schema-compatibility and installer-semantic-validation regression
    classes below so neither duplicates large synthetic JSON documents."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = pathlib.Path(tmp)
        adaptation_plan = json.loads(CORE_ONLY_ADAPTATION_PLAN_EXAMPLE_PATH.read_text(encoding="utf-8"))
        adaptation_path = tmp_path / "adaptation-plan.json"
        adaptation_path.write_text(json.dumps(adaptation_plan, indent=2) + "\n", encoding="utf-8", newline="\n")

        assurance = json.loads(PROJECT_ADOPTION_ASSURANCE_EXAMPLE_PATH.read_text(encoding="utf-8"))
        assurance["selected_level"] = selected_level
        assurance["risk_signals"] = list(risk_signals)
        assurance["mutation_scope"] = list(mutation_scope)
        assurance["target_project"] = dict(adaptation_plan["target_project"])
        assurance["source"] = {
            "adaptation_plan_sha256": installer.sha256_hex(installer.canonical_json_bytes(adaptation_plan)),
        }
        assurance_path = tmp_path / "assurance.json"
        assurance_path.write_text(json.dumps(assurance, indent=2) + "\n", encoding="utf-8", newline="\n")

        return bootstrap_planner.generate_plan(adaptation_path, assurance_path)


def _adaptation_plan_digest() -> str:
    adaptation_plan = json.loads(CORE_ONLY_ADAPTATION_PLAN_EXAMPLE_PATH.read_text(encoding="utf-8"))
    return installer.sha256_hex(installer.canonical_json_bytes(adaptation_plan))


class BootstrapPlanSchemaCompatibilityTests(unittest.TestCase):
    """Regression for a real planner/schema contract inconsistency: the
    checked-in bootstrap-plan schema's generic `pilot_requirements.allOf`
    once required `production_verification_required == true` whenever
    `rollback_evidence_required == true`, contradicting the planner's
    mutation_scope-derived semantics
    (`production_verification_required = is_high_assurance and
    production_applicable`). A High Assurance governance-only adoption
    (`rollback_evidence_required=true`, `production_verification_required=false`)
    is a valid, intended planner output that the schema must accept, not a
    document the installer's schema-validation boundary should reject."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.bootstrap_schema = json.loads(BOOTSTRAP_PLAN_SCHEMA_PATH.read_text(encoding="utf-8"))

    def _generate_plan(self, selected_level: str, risk_signals, mutation_scope) -> dict:
        return _generate_bootstrap_plan(selected_level, risk_signals, mutation_scope)

    def _assert_schema_valid(self, plan: dict) -> None:
        errors = installer._schema_errors(plan, self.bootstrap_schema, self.bootstrap_schema)
        self.assertEqual(errors, [], f"planner-generated bootstrap plan failed schema validation: {errors}")

    # the exact previously-failing combination reproduced against the
    # adoption of a real project: High Assurance + a governance-only
    # mutation scope
    def test_high_assurance_governance_only_plan_validates(self) -> None:
        plan = self._generate_plan("high-assurance", ["financial-activity"], ["governance-documentation"])
        self.assertFalse(plan["blocked"])
        self.assertTrue(plan["pilot_requirements"]["rollback_evidence_required"])
        self.assertFalse(plan["pilot_requirements"]["production_verification_required"])
        self._assert_schema_valid(plan)

    def test_high_assurance_runtime_application_code_only_plan_validates(self) -> None:
        plan = self._generate_plan("high-assurance", ["financial-activity"], ["runtime-application-code"])
        self.assertTrue(plan["pilot_requirements"]["rollback_evidence_required"])
        self.assertFalse(plan["pilot_requirements"]["production_verification_required"])
        self._assert_schema_valid(plan)

    def test_high_assurance_data_schema_migration_only_plan_validates(self) -> None:
        plan = self._generate_plan("high-assurance", ["financial-activity"], ["data-schema-migration"])
        self.assertTrue(plan["pilot_requirements"]["rollback_evidence_required"])
        self.assertFalse(plan["pilot_requirements"]["production_verification_required"])
        self._assert_schema_valid(plan)

    def test_high_assurance_deployment_infrastructure_plan_validates(self) -> None:
        plan = self._generate_plan("high-assurance", ["financial-activity"], ["deployment-infrastructure"])
        self.assertTrue(plan["pilot_requirements"]["rollback_evidence_required"])
        self.assertTrue(plan["pilot_requirements"]["production_verification_required"])
        self._assert_schema_valid(plan)

    def test_high_assurance_production_access_runtime_plan_validates(self) -> None:
        plan = self._generate_plan("high-assurance", ["financial-activity"], ["production-access-runtime"])
        self.assertTrue(plan["pilot_requirements"]["rollback_evidence_required"])
        self.assertTrue(plan["pilot_requirements"]["production_verification_required"])
        self._assert_schema_valid(plan)

    def test_high_assurance_mixed_scope_with_deployment_plan_validates(self) -> None:
        plan = self._generate_plan(
            "high-assurance", ["financial-activity"],
            ["governance-documentation", "deployment-infrastructure"],
        )
        self.assertTrue(plan["pilot_requirements"]["rollback_evidence_required"])
        self.assertTrue(plan["pilot_requirements"]["production_verification_required"])
        self._assert_schema_valid(plan)

    def test_lite_and_standard_plans_validate(self) -> None:
        for level, signal in (("lite", "none-observed"), ("standard", "production")):
            with self.subTest(level=level):
                plan = self._generate_plan(level, [signal], ["governance-documentation"])
                self.assertFalse(plan["pilot_requirements"]["rollback_evidence_required"])
                self.assertFalse(plan["pilot_requirements"]["production_verification_required"])
                self._assert_schema_valid(plan)

    # Combinations that are unconditionally impossible at the schema level
    # (independent of mutation_scope) must still be rejected -- this fix
    # must not remove enforcement, only stop the schema from wrongly
    # constraining the one field (production_verification_required at
    # High Assurance) whose correct value is mutation_scope-dependent and
    # therefore intentionally left to the evaluator's independent
    # cross-field check, not the schema.
    def test_high_assurance_with_rollback_required_false_rejected(self) -> None:
        plan = self._generate_plan("high-assurance", ["financial-activity"], ["governance-documentation"])
        plan["pilot_requirements"]["rollback_evidence_required"] = False
        errors = installer._schema_errors(plan, self.bootstrap_schema, self.bootstrap_schema)
        self.assertTrue(errors)

    def test_standard_with_rollback_required_true_rejected(self) -> None:
        plan = self._generate_plan("standard", ["production"], ["governance-documentation"])
        plan["pilot_requirements"]["rollback_evidence_required"] = True
        errors = installer._schema_errors(plan, self.bootstrap_schema, self.bootstrap_schema)
        self.assertTrue(errors)

    def test_standard_with_production_verification_required_true_rejected(self) -> None:
        plan = self._generate_plan("standard", ["production"], ["governance-documentation"])
        plan["pilot_requirements"]["production_verification_required"] = True
        errors = installer._schema_errors(plan, self.bootstrap_schema, self.bootstrap_schema)
        self.assertTrue(errors)

    def test_lite_with_rollback_required_true_rejected(self) -> None:
        plan = self._generate_plan("lite", ["none-observed"], ["governance-documentation"])
        plan["pilot_requirements"]["rollback_evidence_required"] = True
        errors = installer._schema_errors(plan, self.bootstrap_schema, self.bootstrap_schema)
        self.assertTrue(errors)

    # The mutation_scope-dependent contradictions below (governance-only
    # claiming production_verification_required=true, or a production-
    # relevant scope claiming it false) are, by design, NOT schema-level
    # rejectable -- the schema has no way to correlate against
    # assurance.mutation_scope. They are already independently enforced by
    # evaluate_target_project_pilot.py's own cross-field recomputation
    # (expected_production_verification_flag), unaffected by this schema
    # fix and covered by its existing regression suite
    # (MutationScopeApplicabilityRegressionTests).
    def test_schema_alone_cannot_and_does_not_reject_mutation_scope_dependent_contradiction(self) -> None:
        plan = self._generate_plan("high-assurance", ["financial-activity"], ["governance-documentation"])
        plan["pilot_requirements"]["production_verification_required"] = True
        errors = installer._schema_errors(plan, self.bootstrap_schema, self.bootstrap_schema)
        self.assertEqual(errors, [])


class BootstrapPlanInstallerSemanticValidationTests(unittest.TestCase):
    """`install_embedded_harness.validate_bootstrap_plan()` must
    independently re-derive and enforce the same mutation_scope-dependent
    relationship between assurance.selected_level/assurance.mutation_scope
    and pilot_requirements.rollback_evidence_required/
    production_verification_required that the planner and the Pilot
    evaluator already enforce -- without importing
    evaluate_target_project_pilot.py -- so a bootstrap plan that is
    schema-valid (see BootstrapPlanSchemaCompatibilityTests above, which
    proves the schema alone cannot express this relationship) but
    semantically inconsistent is still rejected before Installation Preview
    proceeds."""

    def _validate(self, plan: dict) -> dict:
        return installer.validate_bootstrap_plan("bootstrap-plan", plan, _adaptation_plan_digest())

    # PASS: exactly that adoption's combination, plus the rest of
    # the mutation_scope truth table.
    def test_high_assurance_governance_only_accepted(self) -> None:
        plan = _generate_bootstrap_plan("high-assurance", ["financial-activity"], ["governance-documentation"])
        self._validate(plan)

    def test_high_assurance_data_schema_migration_accepted(self) -> None:
        plan = _generate_bootstrap_plan("high-assurance", ["financial-activity"], ["data-schema-migration"])
        self._validate(plan)

    def test_high_assurance_deployment_infrastructure_accepted(self) -> None:
        plan = _generate_bootstrap_plan("high-assurance", ["financial-activity"], ["deployment-infrastructure"])
        self._validate(plan)

    def test_high_assurance_production_access_runtime_accepted(self) -> None:
        plan = _generate_bootstrap_plan("high-assurance", ["financial-activity"], ["production-access-runtime"])
        self._validate(plan)

    def test_high_assurance_mixed_scope_with_deployment_accepted(self) -> None:
        plan = _generate_bootstrap_plan(
            "high-assurance", ["financial-activity"],
            ["governance-documentation", "deployment-infrastructure"],
        )
        self._validate(plan)

    def test_lite_and_standard_accepted(self) -> None:
        for level, signal in (("lite", "none-observed"), ("standard", "production")):
            with self.subTest(level=level):
                plan = _generate_bootstrap_plan(level, [signal], ["governance-documentation"])
                self._validate(plan)

    # FAIL: mutation_scope-dependent contradictions the schema alone
    # cannot express (see test_schema_alone_cannot_and_does_not_reject_...
    # above) but the installer must still reject.
    def test_high_assurance_governance_only_with_rollback_false_rejected(self) -> None:
        plan = _generate_bootstrap_plan("high-assurance", ["financial-activity"], ["governance-documentation"])
        plan["pilot_requirements"]["rollback_evidence_required"] = False
        with self.assertRaisesRegex(installer.InstallerInputError, "rollback_evidence_required"):
            self._validate(plan)

    def test_high_assurance_governance_only_with_production_true_rejected(self) -> None:
        plan = _generate_bootstrap_plan("high-assurance", ["financial-activity"], ["governance-documentation"])
        plan["pilot_requirements"]["production_verification_required"] = True
        with self.assertRaisesRegex(installer.InstallerInputError, "production_verification_required"):
            self._validate(plan)

    def test_high_assurance_deployment_infrastructure_with_production_false_rejected(self) -> None:
        plan = _generate_bootstrap_plan("high-assurance", ["financial-activity"], ["deployment-infrastructure"])
        plan["pilot_requirements"]["production_verification_required"] = False
        with self.assertRaisesRegex(installer.InstallerInputError, "production_verification_required"):
            self._validate(plan)

    def test_high_assurance_production_access_runtime_with_production_false_rejected(self) -> None:
        plan = _generate_bootstrap_plan("high-assurance", ["financial-activity"], ["production-access-runtime"])
        plan["pilot_requirements"]["production_verification_required"] = False
        with self.assertRaisesRegex(installer.InstallerInputError, "production_verification_required"):
            self._validate(plan)

    def test_standard_with_rollback_true_rejected(self) -> None:
        plan = _generate_bootstrap_plan("standard", ["production"], ["governance-documentation"])
        plan["pilot_requirements"]["rollback_evidence_required"] = True
        with self.assertRaisesRegex(installer.InstallerInputError, "rollback_evidence_required"):
            self._validate(plan)

    def test_standard_with_production_true_rejected(self) -> None:
        plan = _generate_bootstrap_plan("standard", ["production"], ["governance-documentation"])
        plan["pilot_requirements"]["production_verification_required"] = True
        with self.assertRaisesRegex(installer.InstallerInputError, "production_verification_required"):
            self._validate(plan)


if __name__ == "__main__":
    unittest.main()
