#!/usr/bin/env python3
"""Core-only embedded direct-agent harness installer (v1).

This program installs a self-contained, target-owned direct-agent harness
into exactly one explicitly supplied target Git repository. It is the first
write-capable layer of this repository: every earlier layer (adaptation
planner, bootstrap/adoption planner, pilot evaluator, readiness checker) is
read-only.

Dry run is the default. Nothing is ever written unless `--apply` is passed
explicitly on the command line. There is no interactive prompt and no
stored boolean that can substitute for that explicit, user-controlled
invocation.

Supported scope is exactly Core-only installation with an empty
`selected_profiles`. Profile installation, multi-profile composition,
upgrade, synchronization, repair, migration, and uninstall are out of
scope and are never performed.

The installer never overwrites, merges into, deletes, or silently updates
an existing target file. Every planned output path must be absent before
apply; an existing file, directory, or symlink at a planned path is a
blocking conflict, never an overwrite.

Input validation is complete, not a hand-picked subset of fields: all four
input documents (the Core-only adaptation plan, the bootstrap/adoption
plan, the pilot evaluation, and the installation request itself) are
validated against their entire real, checked-in schema documents with a
bounded, standard-library-only evaluator (see `_schema_errors`), which
fails closed on any schema assertion keyword it does not understand. A
document's own `$schema` string is never trusted as proof that it is
valid.

Every one of those schema documents, the readiness implementation, the
readiness schema, and every bundle template consumed for the selected
installation is itself verified byte-for-byte against the exact commit
pinned by `harness_source.commit` before it is used for anything — never
merely confirmed clean via `git status` and then read later, which would
leave a time-of-check/time-of-use gap. See
`verify_harness_provenance_and_load_sources` and `PINNED_SOURCE_PATHS`.

The commit approved for installation is unambiguous: the installation
request carries exactly one commit field, `expected_target_base_commit`
(its `target_project` has no commit field of its own), and that value must
equal the adaptation plan's, bootstrap/adoption plan's, and pilot
evaluation's own `target_project.observed_commit`, and the target
repository's actual `HEAD` at installation time.

Apply uses an all-or-rollback model. The complete flat root-level write set
(rendered content plus final digests) is established before the first byte
is written. Each leaf is created beneath one retained target-root
descriptor, by Linux `openat2` (x86_64 or arm64), by macOS 11+ `openat`
with `O_NOFOLLOW_ANY` (arm64 or x86_64), or by 64-bit Windows 10 1809+
ntdll `NtCreateFile` with `OBJ_DONT_REPARSE` beneath a retained directory
HANDLE (AMD64 or ARM64), with no ordinary-open creation fallback. A
cooperative advisory lock (`flock` on that descriptor, or a named mutex
keyed on the root's file ID on Windows) is held through
writes, validation, and rollback. Each created artifact descriptor is
retained for digest, inode, and link-count evidence. Post-write
failures, including ordinary Python exceptions, enter rollback. Detected
replacement, moved, missing, or hard-linked artifacts result in truthful incomplete rollback rather
than unsafe cleanup. This protocol does not claim protection from an
uncooperative same-authority process that ignores the advisory lock, nor
does Linux provide an atomic compare-and-unlink operation.

The installer performs no network access. It executes Git only through
fixed-argument, non-shell subprocess calls: to read metadata (repository
identity, HEAD, branch, worktree status) and to read pinned blob content
(`git ls-tree`, `git cat-file -p`) for provenance verification. It never
creates or switches branches, stages, commits, pushes, opens a pull
request, mutates Git configuration, touches `.git`, or deletes unrelated
files in either repository.

The contract this program implements is owned by
[docs/EMBEDDED_HARNESS_INSTALLER.md](../docs/EMBEDDED_HARNESS_INSTALLER.md).
This program is that contract's implementation, not a separate policy
owner.

Usage:

    python3 scripts/install_embedded_harness.py \
      --harness-root PATH \
      --target-root PATH \
      --adaptation-plan PATH \
      --bootstrap-plan PATH \
      --pilot-evaluation PATH \
      --installation-request PATH \
      [--apply]

    python3 scripts/install_embedded_harness.py \
      --check-apply-platform --target-root PATH

`--check-apply-platform` is a separate read-only mode that takes no
installation input: it runs only apply's platform gate and capability
probe (Linux `openat2`, macOS `O_NOFOLLOW_ANY`, Windows `NtCreateFile`)
against `--target-root` and
prints a small JSON result
(see `check_apply_platform`). It exits 0 when apply is supported on this
host, 2 when it is not, and 1 on an argument or target-root error.

Exit status:

    0  valid unblocked dry run, or successfully completed installation;
       the installation report is printed to stdout
    2  valid blocked result with no remaining writes, or a controlled
       post-write failure that was fully rolled back; the report is
       printed to stdout
    1  invalid arguments, malformed input, contract violation, or an
       unrecoverable internal failure. No report is printed, except for a
       rollback that could not be completed, where the truthful
       rolled-back report is printed and the exit status remains 1.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import errno
import hashlib
import json
import ntpath
import os
import pathlib
import platform
import re
import shutil
import stat
import subprocess
import sys
from typing import Callable, Dict, FrozenSet, List, Optional, Sequence, Tuple

if os.name == "posix":
    # Windows has no fcntl; its apply path serializes with a named mutex instead.
    import fcntl

# `SCHEMA_VERSION` governs the adaptation-plan and installation-request
# input contracts consumed here, plus this installer's own output record
# schemas -- none of which changed shape in this round. The bootstrap/
# adoption plan did change previously (mutation_scope-derived
# applicability semantics are not interchangeable with a version-1
# document), so it is independently versioned below. The pilot-evaluation
# input contract also changed shape in this round (added the
# carried-forward-bootstrap-equivalence evidence_scope branch produced by
# scripts/attest_target_project_pilot_refresh.py), so it too is
# independently versioned rather than sharing SCHEMA_VERSION.
SCHEMA_VERSION = 1
BOOTSTRAP_PLAN_SCHEMA_VERSION = 2
PILOT_EVALUATION_SCHEMA_VERSION = 2
# Bumped independently of SCHEMA_VERSION when `policy_bindings` became a
# required request property: the adaptation plan and the three target-local
# records still carry version 1, and no cross-document check ties these
# numbers to each other.
REQUEST_SCHEMA_VERSION = 2
POLICY_BINDING_SCHEMA_VERSION = 1

# Roles whose installed artifact states policy an agent is expected to
# follow. Entry adapters, PROJECT_RULES.md, schemas, executable checkers, and
# the three records state no policy of their own and are therefore not
# binding-declaration subjects.
POLICY_BEARING_ROLES = frozenset(
    {
        "context-efficiency-policy", "delivery-policy", "failure-policy",
        "observability-policy", "ownership-record", "security-boundaries",
        "validation-policy", "workflow-routing-policy",
    }
)
_BINDING_COMPANION_FIELD = {
    "embedded-in-procedure": "procedure_path",
    "enforced-by-hook": "hook_event",
    "not-applicable": "reason_code",
    "reviewer-asserted": "note",
}
_EXEMPTION_REASON_CODES = frozenset(
    {"no-automated-validation", "no-git-remote", "no-git-repository"}
)

REPORT_MODE = "embedded-harness-installation"
APPLY_PLATFORM_CHECK_MODE = "embedded-harness-apply-platform-check"
REPORT_SCHEMA_REF = "../schemas/embedded-harness-installation-report.schema.json"

EXPECTED_REQUEST_SCHEMA_REF = "../schemas/embedded-harness-installation-request.schema.json"
EXPECTED_REQUEST_MODE = "embedded-harness-installation-request"
EXPECTED_REQUEST_OPERATION = "installation-request"

EXPECTED_ADAPTATION_SCHEMA_REF = "../schemas/core-only-adaptation-plan.schema.json"
EXPECTED_ADAPTATION_MODE = "core-only"
EXPECTED_ADAPTATION_OPERATION = "dry-run"

EXPECTED_BOOTSTRAP_SCHEMA_REF = "../schemas/target-project-bootstrap-adoption-plan.schema.json"
EXPECTED_BOOTSTRAP_MODE = "target-project-bootstrap-adoption"
EXPECTED_BOOTSTRAP_OPERATION = "dry-run"

# The bootstrap-plan schema intentionally cannot express that
# pilot_requirements.production_verification_required depends on
# assurance.mutation_scope (see plan_target_project_bootstrap_adoption.py
# and evaluate_target_project_pilot.py, which both independently derive it
# the same way). The installer re-derives it a third time here, on its own,
# rather than importing the evaluator, so Installation Preview stays
# independently fail-closed even if a bootstrap plan crosses the schema
# boundary with a mutation_scope-inconsistent value.
BOOTSTRAP_PRODUCTION_RELEVANT_MUTATION_CATEGORIES = frozenset(
    {"deployment-infrastructure", "production-access-runtime"}
)

EXPECTED_PILOT_EVALUATION_SCHEMA_REF = "../schemas/target-project-pilot-evaluation.schema.json"
EXPECTED_PILOT_EVALUATION_MODE = "target-project-pilot-evaluation"
EXPECTED_PILOT_EVALUATION_OPERATION = "read-only"

# The exact accepted values this installer requires from the upstream
# pilot evaluation. Anything else is not installable.
ELIGIBLE_INSTALLER_ELIGIBILITY = "eligible-for-separate-installer-task"
ACCEPTED_PILOT_DECISION = "accepted"

INSTALLATION_SCOPE = "core-only"
SUPPORTED_AGENTS: Tuple[str, ...] = ("claude", "codex")

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
COMMIT_SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
OWNER_NAME_PATTERN = re.compile(r"^[^/\s]+/[^/\s]+$")
MANIFEST_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z]+(\.[0-9A-Za-z]+)*)?$")
CONTROL_CHARACTER_PATTERN = re.compile(r"[\x00-\x1f\ufeff]")
PROJECT_KINDS = frozenset({"documentation", "service", "library", "application", "monorepo", "other"})

# Template placeholder syntax. A rendered artifact must never contain an
# unresolved placeholder; the readiness contract rejects any inspected file
# that still carries one.
PLACEHOLDER_PATTERN = re.compile(r"\{\{([A-Z][A-Z0-9_]*)\}\}")
RESIDUAL_BRACE_PATTERN = re.compile(r"\{\{|\}\}")

# Binding values are inert text. This deliberately narrow allowlist admits
# exactly the shapes this installer binds (repository identity, semantic
# version, commit SHA) and structurally cannot express a Markdown link, an
# HTML comment, a readiness marker, a newline, or a placeholder, so a
# binding value can never inject structural authority into a rendered
# artifact.
SAFE_BINDING_VALUE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,200}$")

READINESS_SCRIPT_PATH = "scripts/check_target_agent_readiness.py"
READINESS_SCHEMA_PATH = "schemas/target-project-agent-readiness.schema.json"
TASK_RUN_SCHEMA_PATH = "schemas/harness-task-run-record.schema.json"
TASK_RUN_RECORDER_SCRIPT_PATH = "scripts/record_task_run.py"
TASK_RUN_EVALUATOR_SCRIPT_PATH = "scripts/evaluate_task_runs.py"
VERSION_FILE_PATH = "VERSION"
BUNDLE_ROOT = "templates/embedded-core"

MANAGED_FILE_PREFIX = ".ai-harness-"

# Harness-root-relative paths of the four real input-document schemas this
# installer validates against. These are on-disk paths inside the verified
# harness checkout, distinct from the `$schema` reference strings embedded
# inside the documents themselves (which are never trusted as proof that a
# document is actually valid — see `verify_harness_provenance_and_load_sources`).
ADAPTATION_SCHEMA_PATH_ON_DISK = "schemas/core-only-adaptation-plan.schema.json"
BOOTSTRAP_SCHEMA_PATH_ON_DISK = "schemas/target-project-bootstrap-adoption-plan.schema.json"
PILOT_EVALUATION_SCHEMA_PATH_ON_DISK = "schemas/target-project-pilot-evaluation.schema.json"
REQUEST_SCHEMA_PATH_ON_DISK = "schemas/embedded-harness-installation-request.schema.json"


class ArtifactSpec:
    """One planned installation artifact.

    `agent` is None for an artifact that is always installed, or the exact
    agent id whose selection is required for the artifact to be planned.
    """

    __slots__ = ("role", "source", "target", "kind", "agent")

    def __init__(self, role: str, source: Optional[str], target: str, kind: str, agent: Optional[str]) -> None:
        self.role = role
        self.source = source
        self.target = target
        self.kind = kind
        self.agent = agent


# The exact, deterministic Core-only target layout. This table is the
# installer's complete write surface: nothing outside it is ever created.
ARTIFACT_SPECS: Tuple[ArtifactSpec, ...] = (
    ArtifactSpec("repository-rules", f"{BUNDLE_ROOT}/PROJECT_RULES.md.tmpl", "PROJECT_RULES.md", "template", None),
    ArtifactSpec("codex-entry-adapter", f"{BUNDLE_ROOT}/AGENTS.md.tmpl", "AGENTS.md", "template", "codex"),
    ArtifactSpec("claude-entry-adapter", f"{BUNDLE_ROOT}/CLAUDE.md.tmpl", "CLAUDE.md", "template", "claude"),
    ArtifactSpec(
        "security-boundaries", f"{BUNDLE_ROOT}/policy/SECURITY_BOUNDARIES.md.tmpl",
        ".ai-harness-SECURITY_BOUNDARIES.md", "template", None,
    ),
    ArtifactSpec(
        "validation-policy", f"{BUNDLE_ROOT}/policy/VALIDATION.md.tmpl",
        ".ai-harness-VALIDATION.md", "template", None,
    ),
    ArtifactSpec(
        "delivery-policy", f"{BUNDLE_ROOT}/policy/DELIVERY.md.tmpl",
        ".ai-harness-DELIVERY.md", "template", None,
    ),
    ArtifactSpec(
        "failure-policy", f"{BUNDLE_ROOT}/policy/FAILURE.md.tmpl",
        ".ai-harness-FAILURE.md", "template", None,
    ),
    ArtifactSpec(
        "context-efficiency-policy", f"{BUNDLE_ROOT}/policy/CONTEXT_EFFICIENCY.md.tmpl",
        ".ai-harness-CONTEXT_EFFICIENCY.md", "template", None,
    ),
    ArtifactSpec(
        "workflow-routing-policy", f"{BUNDLE_ROOT}/policy/WORKFLOW_ROUTING.md.tmpl",
        ".ai-harness-WORKFLOW_ROUTING.md", "template", None,
    ),
    ArtifactSpec(
        "observability-policy", f"{BUNDLE_ROOT}/policy/OBSERVABILITY.md.tmpl",
        ".ai-harness-OBSERVABILITY.md", "template", None,
    ),
    ArtifactSpec(
        "task-run-schema", TASK_RUN_SCHEMA_PATH,
        ".ai-harness-task-run-record.schema.json", "verbatim", None,
    ),
    ArtifactSpec(
        "task-run-recorder", TASK_RUN_RECORDER_SCRIPT_PATH,
        ".ai-harness-record_task_run.py", "verbatim", None,
    ),
    ArtifactSpec(
        "task-run-evaluator", TASK_RUN_EVALUATOR_SCRIPT_PATH,
        ".ai-harness-evaluate_task_runs.py", "verbatim", None,
    ),
    ArtifactSpec(
        "ownership-record", f"{BUNDLE_ROOT}/policy/OWNERSHIP.md.tmpl",
        ".ai-harness-OWNERSHIP.md", "template", None,
    ),
    ArtifactSpec(
        "validation-entrypoint", READINESS_SCRIPT_PATH,
        ".ai-harness-check_target_agent_readiness.py", "verbatim", None,
    ),
    ArtifactSpec(
        "readiness-schema", READINESS_SCHEMA_PATH,
        ".ai-harness-target-project-agent-readiness.schema.json", "verbatim", None,
    ),
    ArtifactSpec("adaptation-record", None, ".ai-harness-adaptation.json", "record", None),
    ArtifactSpec("provenance-record", None, ".ai-harness-provenance.json", "record", None),
    ArtifactSpec("installation-record", None, ".ai-harness-installation.json", "record", None),
)


def _validate_flat_artifact_specs() -> None:
    """Fail closed if the fixed installer write surface stops being flat."""
    targets = []
    for spec in ARTIFACT_SPECS:
        target = spec.target
        if not isinstance(target, str) or not target or "/" in target or "\\" in target:
            raise InstallerInputError("installer artifact targets must be non-empty single-component paths")
        if target in {".", ".."} or any(ord(char) < 32 or char == "\x7f" for char in target):
            raise InstallerInputError("installer artifact targets must be safe single-component paths")
        if target not in {"PROJECT_RULES.md", "AGENTS.md", "CLAUDE.md"} and not target.startswith(MANAGED_FILE_PREFIX):
            raise InstallerInputError("installer managed artifact targets must use the approved flat prefix")
        targets.append(target)
    if len(targets) != len(set(targets)):
        raise InstallerInputError("installer artifact targets must be unique")

# The complete, fixed set of harness-root-relative paths this installer
# reads for any invocation, regardless of `selected_agents` (every template
# is verified even if not installed, so verification never depends on a
# document-supplied selection). This is a hard-coded constant, never derived
# from any input document: the installer never executes an arbitrary source
# path or revision expression supplied by a document. Every one of these
# paths is verified byte-for-byte against the exact pinned harness commit
# before it is used for anything (schema loading, rendering, verbatim
# installation, or readiness execution) — see
# `verify_harness_provenance_and_load_sources`.
PINNED_SOURCE_PATHS: Tuple[str, ...] = (
    VERSION_FILE_PATH,
    READINESS_SCRIPT_PATH,
    READINESS_SCHEMA_PATH,
    ADAPTATION_SCHEMA_PATH_ON_DISK,
    BOOTSTRAP_SCHEMA_PATH_ON_DISK,
    PILOT_EVALUATION_SCHEMA_PATH_ON_DISK,
    REQUEST_SCHEMA_PATH_ON_DISK,
) + tuple(sorted({spec.source for spec in ARTIFACT_SPECS if spec.source is not None}))

# Required placeholder set per template source. A template must declare
# exactly these names, each exactly once: an unknown, missing, or duplicated
# placeholder is a contract violation, never a silent substitution.
TEMPLATE_PLACEHOLDERS: Dict[str, FrozenSet[str]] = {
    f"{BUNDLE_ROOT}/PROJECT_RULES.md.tmpl": frozenset({"TARGET_REPOSITORY", "PROJECT_LOCAL_AUTHORITY_PATH"}),
    f"{BUNDLE_ROOT}/AGENTS.md.tmpl": frozenset({"TARGET_REPOSITORY"}),
    f"{BUNDLE_ROOT}/CLAUDE.md.tmpl": frozenset({"TARGET_REPOSITORY"}),
    f"{BUNDLE_ROOT}/policy/SECURITY_BOUNDARIES.md.tmpl": frozenset(),
    f"{BUNDLE_ROOT}/policy/VALIDATION.md.tmpl": frozenset(),
    f"{BUNDLE_ROOT}/policy/DELIVERY.md.tmpl": frozenset(),
    f"{BUNDLE_ROOT}/policy/FAILURE.md.tmpl": frozenset(),
    f"{BUNDLE_ROOT}/policy/CONTEXT_EFFICIENCY.md.tmpl": frozenset(),
    f"{BUNDLE_ROOT}/policy/WORKFLOW_ROUTING.md.tmpl": frozenset(),
    f"{BUNDLE_ROOT}/policy/OBSERVABILITY.md.tmpl": frozenset(),
    f"{BUNDLE_ROOT}/policy/OWNERSHIP.md.tmpl": frozenset(
        {"TARGET_REPOSITORY", "HARNESS_REPOSITORY", "HARNESS_VERSION", "HARNESS_COMMIT"}
    ),
}

CONFLICT_CODES = frozenset(
    {
        "source-adaptation-plan-blocked",
        "source-bootstrap-plan-blocked",
        "source-pilot-evaluation-not-accepted",
        "target-path-conflict",
        "target-path-outside-managed-scope",
        "target-path-protected-overlap",
        "target-path-parent-symlink-escape",
        "target-root-concurrency-conflict",
    }
)

RESULT_VALUES = frozenset({"planned", "blocked", "installed", "rolled-back"})


class InstallerInputError(Exception):
    """Raised for any deterministic, expected input-contract violation."""


class InstallerRollbackError(Exception):
    """Raised when a controlled rollback could not be fully completed.

    Carries the truthful, machine-readable report so the caller can emit it
    rather than claiming either success or a clean rollback.
    """

    def __init__(self, message: str, report: dict) -> None:
        super().__init__(message)
        self.report = report


# ---------------------------------------------------------------------------
# Strict JSON loading
#
# Duplicated verbatim from scripts/evaluate_target_project_pilot.py per this
# repository's "never import between scripts" convention.
# ---------------------------------------------------------------------------


def _no_duplicate_keys(pairs: List[Tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate object key: {key!r}")
        result[key] = value
    return result


def load_strict_json(path: pathlib.Path) -> dict:
    """Read exactly one JSON document from `path` under a strict contract."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise InstallerInputError(f"{path}: cannot read file: {exc}") from exc
    if raw.startswith(b"\xef\xbb\xbf"):
        raise InstallerInputError(f"{path}: UTF-8 BOM is not allowed")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InstallerInputError(f"{path}: not valid UTF-8: {exc}") from exc
    decoder = json.JSONDecoder(object_pairs_hook=_no_duplicate_keys)
    try:
        data, end_index = decoder.raw_decode(text)
    except (json.JSONDecodeError, ValueError) as exc:
        raise InstallerInputError(f"{path}: invalid JSON: {exc}") from exc
    if text[end_index:].strip():
        raise InstallerInputError(f"{path}: trailing content after JSON document")
    if not isinstance(data, dict):
        raise InstallerInputError(f"{path}: top-level JSON value must be an object")
    return data


def canonical_json_bytes(document: object) -> bytes:
    return json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def render_record_bytes(document: object) -> bytes:
    """Render a target-local record file deterministically."""
    return (json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def load_strict_json_bytes(raw: bytes, label: str) -> dict:
    """Same strict contract as `load_strict_json`, but from already-obtained
    bytes rather than a filesystem path — used for schema documents loaded
    from verified, pinned harness bytes."""
    if raw.startswith(b"\xef\xbb\xbf"):
        raise InstallerInputError(f"{label}: UTF-8 BOM is not allowed")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InstallerInputError(f"{label}: not valid UTF-8: {exc}") from exc
    decoder = json.JSONDecoder(object_pairs_hook=_no_duplicate_keys)
    try:
        data, end_index = decoder.raw_decode(text)
    except (json.JSONDecodeError, ValueError) as exc:
        raise InstallerInputError(f"{label}: invalid JSON: {exc}") from exc
    if text[end_index:].strip():
        raise InstallerInputError(f"{label}: trailing content after JSON document")
    if not isinstance(data, dict):
        raise InstallerInputError(f"{label}: top-level JSON value must be an object")
    return data


# ---------------------------------------------------------------------------
# Complete JSON Schema (Draft 2020-12 subset) evaluator
#
# This installer must accept only documents that satisfy the complete real
# schema contracts checked into this repository, not a hand-picked subset of
# fields. This is a bounded, standard-library-only evaluator for exactly the
# keyword set the five schemas this installer consumes actually use: `$ref`,
# `type`, `const`, `enum`, `pattern`, `minLength`, `maxLength`, `minItems`,
# `maxItems`, `uniqueItems`, `items`, `prefixItems`, `contains`, `required`,
# `properties`, `additionalProperties`, `allOf`, `anyOf`, `oneOf`, `not`, and
# `if`/`then`/`else`. `$id`, `title`, `description`, `$comment`, `$defs`, and
# `$schema` are treated as annotations, never as assertions. It walks the
# entire schema document for every call — including every `allOf`/`if`
# branch together — rather than validating only selected fragments.
#
# If a schema node contains any key that is neither a known assertion
# keyword nor a known annotation keyword, validation fails closed
# immediately: an assertion keyword this evaluator does not understand must
# never be silently treated as a no-op, since that would let a future
# schema change quietly stop enforcing an invariant this installer depends
# on. This is not a general-purpose JSON Schema implementation and adds no
# dependency.
#
# Diagnostics never echo an instance value (a document's own field
# content), only structural paths, schema-defined property names, and
# schema-defined (trusted) constraint values, so a hostile document cannot
# use its own field values to inject content into the installer's own
# error output.
# ---------------------------------------------------------------------------


def _schema_equal(a: object, b: object) -> bool:
    """JSON equality that never conflates a boolean with 0 or 1."""
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


def _resolve_schema_ref(schema_root: dict, ref: str) -> dict:
    if not ref.startswith("#/"):
        raise InstallerInputError(f"schema uses an unsupported non-local $ref: {ref!r}")
    node: object = schema_root
    for part in ref[2:].split("/"):
        if not isinstance(node, dict) or part not in node:
            raise InstallerInputError(f"schema $ref could not be resolved: {ref!r}")
        node = node[part]
    if not isinstance(node, dict):
        raise InstallerInputError(f"schema $ref does not resolve to an object: {ref!r}")
    return node


_SCHEMA_TYPE_CHECKS: Dict[str, Callable[[object], bool]] = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
}

_SCHEMA_ASSERTION_KEYWORDS = frozenset(
    {
        "$ref", "type", "const", "enum", "pattern", "minLength", "maxLength",
        "minItems", "maxItems", "uniqueItems", "items", "prefixItems", "contains",
        "required", "properties", "additionalProperties",
        "allOf", "anyOf", "oneOf", "not", "if", "then", "else",
    }
)
_SCHEMA_ANNOTATION_KEYWORDS = frozenset({"$id", "title", "description", "$comment", "$defs", "$schema"})


def _schema_errors(instance: object, schema: dict, schema_root: dict, path: str = "$") -> List[str]:
    if not isinstance(schema, dict):
        raise InstallerInputError(f"{path}: schema node is not an object")
    unknown = set(schema.keys()) - _SCHEMA_ASSERTION_KEYWORDS - _SCHEMA_ANNOTATION_KEYWORDS
    if unknown:
        raise InstallerInputError(
            f"{path}: schema uses unsupported keyword(s) {sorted(unknown)}; refusing to validate"
        )

    errors: List[str] = []

    if "$ref" in schema:
        # Draft 2020-12: `$ref` alongside sibling keywords is an independent
        # subschema applied to the same instance, not a merge with siblings.
        errors.extend(_schema_errors(instance, _resolve_schema_ref(schema_root, schema["$ref"]), schema_root, path))

    if "const" in schema and not _schema_equal(instance, schema["const"]):
        errors.append(f"{path}: does not equal the required const value")
    if "enum" in schema and not any(_schema_equal(instance, option) for option in schema["enum"]):
        errors.append(f"{path}: is not one of the allowed enum values")
    if "type" in schema:
        check = _SCHEMA_TYPE_CHECKS.get(schema["type"])
        if check is None:
            raise InstallerInputError(f"{path}: schema uses an unsupported type {schema['type']!r}")
        if not check(instance):
            errors.append(f"{path}: does not match the required type {schema['type']!r}")
    if "pattern" in schema and isinstance(instance, str):
        if re.search(schema["pattern"], instance) is None:
            errors.append(f"{path}: does not match the required pattern")
    if "minLength" in schema and isinstance(instance, str) and len(instance) < schema["minLength"]:
        errors.append(f"{path}: string is shorter than the required minLength {schema['minLength']}")
    if "maxLength" in schema and isinstance(instance, str) and len(instance) > schema["maxLength"]:
        errors.append(f"{path}: string is longer than the required maxLength {schema['maxLength']}")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: array is shorter than the required minItems {schema['minItems']}")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: array is longer than the required maxItems {schema['maxItems']}")
        if schema.get("uniqueItems") is True:
            seen: List[object] = []
            for item in instance:
                if any(_schema_equal(item, other) for other in seen):
                    errors.append(f"{path}: array items are not unique")
                    break
                seen.append(item)
        prefix = schema.get("prefixItems")
        start_index = 0
        if prefix is not None:
            if not isinstance(prefix, list):
                raise InstallerInputError(f"{path}: schema prefixItems is not an array")
            for index, subschema in enumerate(prefix):
                if index < len(instance):
                    errors.extend(_schema_errors(instance[index], subschema, schema_root, f"{path}[{index}]"))
            start_index = len(prefix)
        if "items" in schema:
            for index in range(start_index, len(instance)):
                errors.extend(_schema_errors(instance[index], schema["items"], schema_root, f"{path}[{index}]"))
        if "contains" in schema:
            if not any(not _schema_errors(item, schema["contains"], schema_root, path) for item in instance):
                errors.append(f"{path}: no array item satisfies the required 'contains' schema")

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
                    errors.append(f"{path}: contains a property not permitted by the schema: {key!r}")

    if "allOf" in schema:
        for subschema in schema["allOf"]:
            errors.extend(_schema_errors(instance, subschema, schema_root, path))
    if "anyOf" in schema:
        if not any(not _schema_errors(instance, sub, schema_root, path) for sub in schema["anyOf"]):
            errors.append(f"{path}: does not match any of the allowed 'anyOf' schemas")
    if "oneOf" in schema:
        matches = sum(1 for sub in schema["oneOf"] if not _schema_errors(instance, sub, schema_root, path))
        if matches != 1:
            errors.append(f"{path}: matches {matches} of the 'oneOf' schemas, expected exactly 1")
    if "not" in schema and not _schema_errors(instance, schema["not"], schema_root, path):
        errors.append(f"{path}: unexpectedly matches the schema required to fail ('not')")
    if "if" in schema:
        if not _schema_errors(instance, schema["if"], schema_root, path):
            if "then" in schema:
                errors.extend(_schema_errors(instance, schema["then"], schema_root, path))
        elif "else" in schema:
            errors.extend(_schema_errors(instance, schema["else"], schema_root, path))

    return errors


def validate_against_schema(label: str, instance: object, schema: dict) -> None:
    """Validate `instance` against the complete `schema` document (every
    keyword together, not a hand-selected fragment). Raises
    `InstallerInputError` listing the violations if any are found."""
    errors = _schema_errors(instance, schema, schema)
    if errors:
        shown = errors[:8]
        remainder = f" (+{len(errors) - 8} more)" if len(errors) > 8 else ""
        raise InstallerInputError(f"{label}: schema validation failed: " + "; ".join(shown) + remainder)


# ---------------------------------------------------------------------------
# Shared validation helpers (duplicated, never imported)
# ---------------------------------------------------------------------------


def _require_exact_keys(label: str, obj: object, expected_keys: FrozenSet[str]) -> dict:
    if not isinstance(obj, dict):
        raise InstallerInputError(f"{label} must be an object")
    keys = set(obj.keys())
    if keys != set(expected_keys):
        raise InstallerInputError(f"{label} keys must be exactly {sorted(expected_keys)}, found {sorted(keys)}")
    return obj


def _require_schema_version(label: str, value: object, expected: int = SCHEMA_VERSION) -> int:
    if type(value) is not int or value != expected:
        raise InstallerInputError(f"{label} must be exactly the integer {expected}")
    return value


def _require_const(label: str, value: object, expected: str) -> str:
    if value != expected:
        raise InstallerInputError(f"{label} must be exactly {expected!r}")
    return expected


def _require_sha256(label: str, value: object) -> str:
    if not isinstance(value, str) or not SHA256_PATTERN.match(value):
        raise InstallerInputError(f"{label} must be exactly 64 lowercase hexadecimal characters")
    return value


def _require_commit(label: str, value: object) -> str:
    if not isinstance(value, str) or not COMMIT_SHA_PATTERN.match(value):
        raise InstallerInputError(f"{label} must be exactly 40 lowercase hexadecimal characters")
    return value


def _require_target_project(label: str, value: object) -> dict:
    """The upstream (adaptation/bootstrap/pilot) target_project shape,
    which still carries the layer's own `observed_commit`."""
    target = _require_exact_keys(
        label, value, frozenset({"repository", "default_branch", "project_kind", "observed_commit"})
    )
    if not isinstance(target.get("repository"), str) or not OWNER_NAME_PATTERN.match(target["repository"]):
        raise InstallerInputError(f"{label}.repository must be in 'owner/name' form")
    if not isinstance(target.get("default_branch"), str) or not target["default_branch"]:
        raise InstallerInputError(f"{label}.default_branch must be a non-empty string")
    if target.get("project_kind") not in PROJECT_KINDS:
        raise InstallerInputError(f"{label}.project_kind must be a valid project kind")
    _require_commit(f"{label}.observed_commit", target.get("observed_commit"))
    return target


def _require_request_target_project(label: str, value: object) -> dict:
    """The installation-request target_project shape. Deliberately does not
    carry its own commit field: `expected_target_base_commit` is the
    request's only commit representation, so two divergent commit values on
    the request side are structurally impossible (see
    `docs/EMBEDDED_HARNESS_INSTALLER.md`'s canonical target base commit
    rule)."""
    target = _require_exact_keys(
        label, value, frozenset({"repository", "default_branch", "project_kind"})
    )
    if not isinstance(target.get("repository"), str) or not OWNER_NAME_PATTERN.match(target["repository"]):
        raise InstallerInputError(f"{label}.repository must be in 'owner/name' form")
    if not isinstance(target.get("default_branch"), str) or not target["default_branch"]:
        raise InstallerInputError(f"{label}.default_branch must be a non-empty string")
    if target.get("project_kind") not in PROJECT_KINDS:
        raise InstallerInputError(f"{label}.project_kind must be a valid project kind")
    return target


def _require_harness_source(label: str, value: object) -> dict:
    harness = _require_exact_keys(label, value, frozenset({"repository", "version", "commit"}))
    if not isinstance(harness.get("repository"), str) or not OWNER_NAME_PATTERN.match(harness["repository"]):
        raise InstallerInputError(f"{label}.repository must be in 'owner/name' form")
    if not isinstance(harness.get("version"), str) or not MANIFEST_VERSION_PATTERN.match(harness["version"]):
        raise InstallerInputError(f"{label}.version must follow the manifest version syntax")
    _require_commit(f"{label}.commit", harness.get("commit"))
    return harness


def _is_valid_git_branch_name(value: object) -> bool:
    """Pure-Python subset of ``git check-ref-format --branch`` rules.

    Duplicated verbatim from scripts/evaluate_target_project_pilot.py.
    """
    if not isinstance(value, str) or not value or len(value) > 255 or value in {"@", "HEAD"}:
        return False
    if value.startswith(("-", "/")) or value.endswith(("/", ".")):
        return False
    if "//" in value or ".." in value or "@{" in value:
        return False
    if any(ord(char) <= 0x20 or ord(char) == 0x7F or char == "\ufeff" for char in value):
        return False
    if any(char in "~^:?*[\\" for char in value):
        return False
    return all(not component.startswith(".") and not component.endswith(".lock") for component in value.split("/"))


def _is_safe_repo_relative_path(value: object) -> bool:
    """Directory-permitting safe repository-relative path contract.

    Duplicated verbatim from scripts/evaluate_target_project_pilot.py: no
    absolute path, no `..` traversal, no Windows drive path, no
    backslash-separated path, no control character.
    """
    if not isinstance(value, str) or not value:
        return False
    if CONTROL_CHARACTER_PATTERN.search(value):
        return False
    if "\\" in value:
        return False
    if value.startswith("/"):
        return False
    if re.match(r"^[A-Za-z]:[\\/]", value):
        return False
    parts = value.split("/")
    if any(part in (".", "..") for part in parts):
        return False
    body = parts[:-1] if parts[-1] == "" else parts
    if not body:
        return False
    if any(part == "" for part in body):
        return False
    return True


def _require_safe_path_list(label: str, value: object) -> List[str]:
    if not isinstance(value, list):
        raise InstallerInputError(f"{label} must be an array")
    for index, item in enumerate(value):
        if not _is_safe_repo_relative_path(item):
            raise InstallerInputError(
                f"{label}[{index}] must be a safe repository-relative path without an absolute prefix, "
                f"'..' traversal, Windows drive prefix, backslash separator, or control character"
            )
    if len(set(value)) != len(value):
        raise InstallerInputError(f"{label} must not contain duplicate items")
    return list(value)


# ---------------------------------------------------------------------------
# Source-document validation
# ---------------------------------------------------------------------------


def validate_adaptation_plan(label: str, plan: dict) -> dict:
    """Independently validate the supplied Core-only adaptation plan.

    This never regenerates or trusts that the document was produced by the
    real planner; only the fields this installer actually depends on are
    bound, and every one of them is checked here.
    """
    _require_const(f"{label}.$schema", plan.get("$schema"), EXPECTED_ADAPTATION_SCHEMA_REF)
    _require_schema_version(f"{label}.schema_version", plan.get("schema_version"))
    _require_const(f"{label}.mode", plan.get("mode"), EXPECTED_ADAPTATION_MODE)
    _require_const(f"{label}.operation", plan.get("operation"), EXPECTED_ADAPTATION_OPERATION)
    if plan.get("read_only") is not True:
        raise InstallerInputError(f"{label}.read_only must be exactly true")
    if plan.get("writes_performed") is not False:
        raise InstallerInputError(f"{label}.writes_performed must be exactly false")
    if plan.get("selected_profiles") != []:
        raise InstallerInputError(
            f"{label}.selected_profiles must be exactly an empty array: this installer supports only "
            f"Core-only installation and never installs a profile"
        )
    harness_source = _require_harness_source(f"{label}.harness_source", plan.get("harness_source"))
    target_project = _require_target_project(f"{label}.target_project", plan.get("target_project"))
    protected_resources = _require_safe_path_list(f"{label}.protected_resources", plan.get("protected_resources"))
    managed_paths = _require_safe_path_list(f"{label}.managed_paths", plan.get("managed_paths"))
    if not managed_paths:
        raise InstallerInputError(f"{label}.managed_paths must declare at least one managed path")
    if not isinstance(plan.get("blocked"), bool):
        raise InstallerInputError(f"{label}.blocked must be a boolean")
    ownership = _require_exact_keys(
        f"{label}.ownership", plan.get("ownership"),
        frozenset({"configuration_owner", "rendered_files_owner"}),
    )
    for key in ("configuration_owner", "rendered_files_owner"):
        _require_const(f"{label}.ownership.{key}", ownership.get(key), "target-project")
    return {
        "harness_source": harness_source,
        "target_project": target_project,
        "protected_resources": protected_resources,
        "managed_paths": managed_paths,
        "blocked": plan["blocked"],
    }


def validate_bootstrap_plan(label: str, plan: dict, adaptation_plan_digest: str) -> dict:
    _require_const(f"{label}.$schema", plan.get("$schema"), EXPECTED_BOOTSTRAP_SCHEMA_REF)
    _require_schema_version(f"{label}.schema_version", plan.get("schema_version"), expected=BOOTSTRAP_PLAN_SCHEMA_VERSION)
    _require_const(f"{label}.mode", plan.get("mode"), EXPECTED_BOOTSTRAP_MODE)
    _require_const(f"{label}.operation", plan.get("operation"), EXPECTED_BOOTSTRAP_OPERATION)
    _require_const(f"{label}.source_plan_mode", plan.get("source_plan_mode"), EXPECTED_ADAPTATION_MODE)
    if plan.get("selected_profiles") != []:
        raise InstallerInputError(
            f"{label}.selected_profiles must be exactly an empty array for a Core-only installation"
        )
    if plan.get("installation_performed") is not False:
        raise InstallerInputError(f"{label}.installation_performed must be exactly false")
    source = _require_exact_keys(
        f"{label}.source", plan.get("source"),
        frozenset({"adaptation_plan_sha256", "assurance_contract_sha256"}),
    )
    declared = _require_sha256(f"{label}.source.adaptation_plan_sha256", source.get("adaptation_plan_sha256"))
    _require_sha256(f"{label}.source.assurance_contract_sha256", source.get("assurance_contract_sha256"))
    if declared != adaptation_plan_digest:
        raise InstallerInputError(
            f"{label}.source.adaptation_plan_sha256 does not match the supplied adaptation plan's canonical digest"
        )
    harness_source = _require_harness_source(f"{label}.harness_source", plan.get("harness_source"))
    target_project = _require_target_project(f"{label}.target_project", plan.get("target_project"))
    if not isinstance(plan.get("blocked"), bool):
        raise InstallerInputError(f"{label}.blocked must be a boolean")

    # The checked-in bootstrap-plan schema deliberately cannot express the
    # mutation_scope-dependent relationship between
    # assurance.selected_level/assurance.mutation_scope and
    # pilot_requirements.rollback_evidence_required/
    # production_verification_required -- that cross-field logic lives in
    # Python (matching the planner and the Pilot evaluator), not in JSON
    # Schema. The installer independently re-derives and asserts the exact
    # same relationship here, without importing the evaluator, so a
    # bootstrap plan that is schema-valid but semantically inconsistent is
    # still rejected before Installation Preview proceeds.
    assurance = plan.get("assurance")
    if not isinstance(assurance, dict):
        raise InstallerInputError(f"{label}.assurance must be an object")
    selected_level = assurance.get("selected_level")
    if selected_level not in ("lite", "standard", "high-assurance"):
        raise InstallerInputError(f"{label}.assurance.selected_level must be one of lite, standard, high-assurance")
    mutation_scope = assurance.get("mutation_scope")
    if not isinstance(mutation_scope, list) or not mutation_scope:
        raise InstallerInputError(f"{label}.assurance.mutation_scope must be a non-empty array")

    pilot_requirements = plan.get("pilot_requirements")
    if not isinstance(pilot_requirements, dict):
        raise InstallerInputError(f"{label}.pilot_requirements must be an object")

    expected_high_assurance_flag = selected_level == "high-assurance"
    if pilot_requirements.get("rollback_evidence_required") is not expected_high_assurance_flag:
        raise InstallerInputError(
            f"{label}.pilot_requirements.rollback_evidence_required must be exactly "
            f"{expected_high_assurance_flag!r} for assurance.selected_level {selected_level!r}"
        )

    production_applicable = bool(BOOTSTRAP_PRODUCTION_RELEVANT_MUTATION_CATEGORIES.intersection(mutation_scope))
    expected_production_verification_flag = expected_high_assurance_flag and production_applicable
    if pilot_requirements.get("production_verification_required") is not expected_production_verification_flag:
        raise InstallerInputError(
            f"{label}.pilot_requirements.production_verification_required must be exactly "
            f"{expected_production_verification_flag!r} for assurance.selected_level {selected_level!r} and "
            f"assurance.mutation_scope {mutation_scope!r}"
        )

    return {
        "harness_source": harness_source,
        "target_project": target_project,
        "blocked": plan["blocked"],
    }


def validate_pilot_evaluation(label: str, evaluation: dict, bootstrap_plan_digest: str) -> dict:
    _require_const(f"{label}.$schema", evaluation.get("$schema"), EXPECTED_PILOT_EVALUATION_SCHEMA_REF)
    _require_schema_version(
        f"{label}.schema_version", evaluation.get("schema_version"), expected=PILOT_EVALUATION_SCHEMA_VERSION
    )
    _require_const(f"{label}.mode", evaluation.get("mode"), EXPECTED_PILOT_EVALUATION_MODE)
    _require_const(f"{label}.operation", evaluation.get("operation"), EXPECTED_PILOT_EVALUATION_OPERATION)
    if evaluation.get("installation_performed") is not False:
        raise InstallerInputError(f"{label}.installation_performed must be exactly false")
    source = _require_exact_keys(
        f"{label}.source", evaluation.get("source"),
        frozenset({"bootstrap_adoption_plan_sha256", "pilot_record_sha256"}),
    )
    declared = _require_sha256(
        f"{label}.source.bootstrap_adoption_plan_sha256", source.get("bootstrap_adoption_plan_sha256")
    )
    _require_sha256(f"{label}.source.pilot_record_sha256", source.get("pilot_record_sha256"))
    if declared != bootstrap_plan_digest:
        raise InstallerInputError(
            f"{label}.source.bootstrap_adoption_plan_sha256 does not match the supplied bootstrap/adoption "
            f"plan's canonical digest"
        )
    target_project = _require_target_project(f"{label}.target_project", evaluation.get("target_project"))
    decision = evaluation.get("decision")
    if not isinstance(decision, str) or not decision:
        raise InstallerInputError(f"{label}.decision must be a non-empty string")
    eligibility = evaluation.get("installer_eligibility")
    if not isinstance(eligibility, str) or not eligibility:
        raise InstallerInputError(f"{label}.installer_eligibility must be a non-empty string")
    if not isinstance(evaluation.get("blocked"), bool):
        raise InstallerInputError(f"{label}.blocked must be a boolean")
    return {
        "target_project": target_project,
        "decision": decision,
        "installer_eligibility": eligibility,
        "blocked": evaluation["blocked"],
    }


def _require_selected_agents(label: str, value: object) -> List[str]:
    if not isinstance(value, list) or not value:
        raise InstallerInputError(f"{label} must be a non-empty array")
    for index, item in enumerate(value):
        if item not in SUPPORTED_AGENTS:
            raise InstallerInputError(f"{label}[{index}] must be one of {sorted(SUPPORTED_AGENTS)}")
    if len(set(value)) != len(value):
        raise InstallerInputError(f"{label} must not contain duplicate items")
    if list(value) != sorted(value):
        raise InstallerInputError(f"{label} must be sorted in ascending order for a deterministic report")
    return list(value)


def _require_policy_bindings(label: str, value: object) -> List[dict]:
    """Validate one declaration per policy-bearing role and normalize it.

    A binding declares where an installed policy is actually exercised. It is
    intent about future work, so it cannot be derived from the target's
    current bytes and must be authored. What this function can enforce is
    that the claim is complete (every policy-bearing role answered), mutually
    exclusive (exactly the companion field its binding kind requires), and
    later re-checkable (`not-applicable` carries a closed reason code rather
    than free prose).

    `reviewer-asserted` is deliberately permitted and deliberately carries
    only free text: some judgements genuinely cannot be re-checked
    mechanically. Keeping it a distinct binding kind means a drift check can
    report it as unverifiable instead of silently counting it as satisfied.
    """
    if not isinstance(value, list):
        raise InstallerInputError(f"{label} must be an array")
    bindings: List[dict] = []
    seen_roles: Set[str] = set()
    for index, entry in enumerate(value):
        entry_label = f"{label}[{index}]"
        if not isinstance(entry, dict):
            raise InstallerInputError(f"{entry_label} must be an object")
        role = entry.get("role")
        if role not in POLICY_BEARING_ROLES:
            raise InstallerInputError(
                f"{entry_label}.role must be one of {sorted(POLICY_BEARING_ROLES)}"
            )
        if role in seen_roles:
            raise InstallerInputError(f"{entry_label}.role duplicates an earlier declaration")
        seen_roles.add(role)

        binding = entry.get("binding")
        companion = _BINDING_COMPANION_FIELD.get(binding)
        if companion is None:
            raise InstallerInputError(
                f"{entry_label}.binding must be one of {sorted(_BINDING_COMPANION_FIELD)}"
            )
        if set(entry) != {"role", "binding", companion}:
            raise InstallerInputError(
                f"{entry_label} for binding {binding!r} must contain exactly "
                f"'role', 'binding', and {companion!r}"
            )

        supplied = entry[companion]
        if binding == "embedded-in-procedure":
            if not _is_safe_repo_relative_path(supplied):
                raise InstallerInputError(
                    f"{entry_label}.procedure_path must be one safe repository-relative path without an "
                    "absolute prefix, '..' traversal, Windows drive prefix, backslash separator, or "
                    "control character"
                )
        elif binding == "enforced-by-hook":
            if not isinstance(supplied, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", supplied):
                raise InstallerInputError(
                    f"{entry_label}.hook_event must be a short identifier naming one execution-time hook event"
                )
        elif binding == "not-applicable":
            if supplied not in _EXEMPTION_REASON_CODES:
                raise InstallerInputError(
                    f"{entry_label}.reason_code must be one of {sorted(_EXEMPTION_REASON_CODES)}: an "
                    "exemption stated in free prose cannot be re-checked once the target changes"
                )
        else:
            if not isinstance(supplied, str) or not supplied.strip() or len(supplied) > 300:
                raise InstallerInputError(
                    f"{entry_label}.note must be a non-empty statement of at most 300 characters"
                )
        bindings.append({"role": role, "binding": binding, companion: supplied})

    missing = sorted(POLICY_BEARING_ROLES - seen_roles)
    if missing:
        raise InstallerInputError(
            f"{label} must declare exactly one binding for every policy-bearing role; missing {missing}"
        )
    return sorted(bindings, key=lambda item: item["role"])


def validate_installation_request(label: str, request: dict) -> dict:
    _require_const(f"{label}.$schema", request.get("$schema"), EXPECTED_REQUEST_SCHEMA_REF)
    _require_schema_version(
        f"{label}.schema_version", request.get("schema_version"), expected=REQUEST_SCHEMA_VERSION
    )
    _require_const(f"{label}.mode", request.get("mode"), EXPECTED_REQUEST_MODE)
    _require_const(f"{label}.operation", request.get("operation"), EXPECTED_REQUEST_OPERATION)
    _require_const(f"{label}.installation_scope", request.get("installation_scope"), INSTALLATION_SCOPE)

    source = _require_exact_keys(
        f"{label}.source", request.get("source"),
        frozenset({"adaptation_plan_sha256", "bootstrap_adoption_plan_sha256", "pilot_evaluation_sha256"}),
    )
    for key in ("adaptation_plan_sha256", "bootstrap_adoption_plan_sha256", "pilot_evaluation_sha256"):
        _require_sha256(f"{label}.source.{key}", source.get(key))

    harness_source = _require_harness_source(f"{label}.harness_source", request.get("harness_source"))
    target_project = _require_request_target_project(f"{label}.target_project", request.get("target_project"))

    task_branch = request.get("target_task_branch")
    if not _is_valid_git_branch_name(task_branch):
        raise InstallerInputError(f"{label}.target_task_branch must be a valid Git branch name")
    if task_branch == target_project["default_branch"]:
        raise InstallerInputError(
            f"{label}.target_task_branch must differ from {label}.target_project.default_branch"
        )
    expected_base = _require_commit(f"{label}.expected_target_base_commit", request.get("expected_target_base_commit"))

    project_local_authority_path = request.get("project_local_authority_path")
    if not _is_safe_repo_relative_path(project_local_authority_path) or not project_local_authority_path.endswith(".md"):
        raise InstallerInputError(
            f"{label}.project_local_authority_path must be one safe repository-relative Markdown path without "
            "an absolute prefix, '..' traversal, Windows drive prefix, backslash separator, or control character"
        )

    selected_agents = _require_selected_agents(f"{label}.selected_agents", request.get("selected_agents"))
    policy_bindings = _require_policy_bindings(f"{label}.policy_bindings", request.get("policy_bindings"))

    ownership = _require_exact_keys(
        f"{label}.ownership", request.get("ownership"),
        frozenset({"installed_files_owner", "configuration_owner"}),
    )
    for key in ("installed_files_owner", "configuration_owner"):
        _require_const(f"{label}.ownership.{key}", ownership.get(key), "target-project")

    overwrite_policy = _require_exact_keys(
        f"{label}.overwrite_policy", request.get("overwrite_policy"),
        frozenset({"overwrite_existing", "merge_existing", "delete_existing", "automatic_upgrade"}),
    )
    for key in ("overwrite_existing", "merge_existing", "delete_existing", "automatic_upgrade"):
        if overwrite_policy.get(key) is not False:
            raise InstallerInputError(
                f"{label}.overwrite_policy.{key} must be exactly false: this installer never overwrites, "
                f"merges into, deletes, or automatically upgrades an existing target file"
            )

    return {
        "source": {key: source[key] for key in sorted(source)},
        "harness_source": harness_source,
        "target_project": target_project,
        "target_task_branch": task_branch,
        "expected_target_base_commit": expected_base,
        "project_local_authority_path": project_local_authority_path,
        "selected_agents": selected_agents,
        "policy_bindings": policy_bindings,
    }


def _is_link(path: pathlib.Path) -> bool:
    """`Path.is_symlink()`, extended on Windows to every reparse point.

    A Windows junction redirects a path like a symlink but needs no privilege
    and is not reported by `is_symlink()`, so there any reparse point counts.
    """
    if path.is_symlink():
        return True
    if sys.platform != "win32":
        return False
    try:
        return bool(getattr(os.lstat(path), "st_file_attributes", 0) & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return False


def validate_project_local_authority(
    target_root_resolved: pathlib.Path, bound_request: dict, selected_agents: Sequence[str]
) -> None:
    """Require one existing regular target-owned Markdown authority document.

    The request supplies a path, never content.  Every component is rejected if
    it is a symlink, including an in-root symlink, so rendering cannot create a
    durable authority link that later escapes the approved target tree.
    """
    relative_path = bound_request["project_local_authority_path"]
    artifact_targets = {spec.target for spec in _selected_specs(selected_agents)}
    if relative_path in artifact_targets:
        raise InstallerInputError(
            "installation-request.project_local_authority_path conflicts with a planned installer artifact"
        )

    candidate = target_root_resolved / relative_path
    try:
        candidate.relative_to(target_root_resolved)
    except ValueError as exc:
        raise InstallerInputError(
            "installation-request.project_local_authority_path resolves outside target root"
        ) from exc

    current = target_root_resolved
    for component in relative_path.split("/"):
        current = current / component
        if _is_link(current):
            raise InstallerInputError(
                "installation-request.project_local_authority_path must not traverse or name a symlink"
            )
    if not candidate.is_file():
        raise InstallerInputError(
            "installation-request.project_local_authority_path must name an existing regular file"
        )
    try:
        if not candidate.read_text(encoding="utf-8").strip():
            raise InstallerInputError(
                "installation-request.project_local_authority_path must name a non-empty Markdown document"
            )
    except UnicodeDecodeError as exc:
        raise InstallerInputError(
            "installation-request.project_local_authority_path must be UTF-8 Markdown"
        ) from exc


def _require_identical_mapping(label_a: str, value_a: dict, label_b: str, value_b: dict, keys: Sequence[str]) -> None:
    for key in keys:
        if value_a.get(key) != value_b.get(key):
            raise InstallerInputError(f"{label_a}.{key} must match {label_b}.{key} exactly")


# ---------------------------------------------------------------------------
# Git metadata (fixed-argument, non-shell, read-only)
# ---------------------------------------------------------------------------


def _resolve_git_executable() -> str:
    """Resolve `git` using only PATH's absolute entries.

    A bare `"git"` argv[0] is searched for by the operating system: on
    POSIX, a `.` or empty `PATH` entry makes that search include the
    process's current directory; on Windows, `CreateProcess` searches the
    current directory before `PATH` regardless of its content. Either way,
    a file literally named `git`/`git.exe` committed inside a target
    repository can run instead of the real Git whenever this program's own
    working directory is inside that target -- an ordinary way to invoke a
    tool that takes `--target-root`, not a misconfiguration. Resolving to
    an absolute path up front and using it as argv[0] needs no further
    search, so neither mechanism has anything left to act on.
    """
    search_path = os.environ.get("PATH") or os.defpath
    names = ("git.exe", "git") if os.name == "nt" else ("git",)
    for entry in search_path.split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        for name in names:
            candidate = os.path.join(entry, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    raise InstallerInputError("the git executable could not be resolved from absolute PATH entries")


def _run_git(repo_root: pathlib.Path, args: Sequence[str]) -> Tuple[int, str]:
    """Run one fixed-argument, read-only Git command inside `repo_root`.

    `shell=True` is never used, no argument is interpolated into a shell
    string, and no command that mutates a repository is ever issued from
    this program.
    """
    try:
        completed = subprocess.run(
            [_resolve_git_executable(), "-C", str(repo_root), *args],
            capture_output=True,
            check=False,
            env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, ValueError) as exc:
        raise InstallerInputError(f"git {' '.join(args)}: could not be executed: {exc}") from exc
    try:
        stdout = completed.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InstallerInputError(f"git {' '.join(args)}: output was not valid UTF-8: {exc}") from exc
    return completed.returncode, stdout


def _require_git(repo_root: pathlib.Path, args: Sequence[str], label: str) -> str:
    code, stdout = _run_git(repo_root, args)
    if code != 0:
        raise InstallerInputError(f"{label}: 'git {' '.join(args)}' failed")
    return stdout


def _git_blob_bytes(repo_root: pathlib.Path, oid: str) -> bytes:
    """Read one Git blob's raw content by object id. Fixed-argument,
    non-shell, read-only; `oid` always comes from a `git ls-tree` result
    this program just parsed, never from an input document."""
    try:
        completed = subprocess.run(
            [_resolve_git_executable(), "-C", str(repo_root), "cat-file", "-p", oid],
            capture_output=True,
            check=False,
            env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, ValueError) as exc:
        raise InstallerInputError(f"git cat-file -p {oid}: could not be executed: {exc}") from exc
    if completed.returncode != 0:
        raise InstallerInputError(f"git cat-file -p {oid}: failed")
    return completed.stdout


def repository_identity_from_remote_url(url: str) -> Optional[str]:
    """Derive an 'owner/name' identity from a Git remote URL.

    Deliberately narrow and deterministic: it understands the scp-like and
    URL-style remote forms this repository's contracts use, strips a
    trailing '.git', and returns the final two path components. It performs
    no network access and never resolves the remote.
    """
    text = url.strip()
    if not text:
        return None
    if "://" in text:
        text = text.split("://", 1)[1]
    elif ":" in text and "/" in text:
        head, _, tail = text.partition(":")
        if "/" not in head:
            text = tail
    text = text.rstrip("/")
    if text.endswith(".git"):
        text = text[: -len(".git")]
    parts = [part for part in text.split("/") if part]
    if len(parts) < 2:
        return None
    identity = f"{parts[-2]}/{parts[-1]}"
    if not OWNER_NAME_PATTERN.match(identity):
        return None
    return identity


def _require_git_repository(repo_root: pathlib.Path, label: str) -> None:
    code, stdout = _run_git(repo_root, ["rev-parse", "--is-inside-work-tree"])
    if code != 0 or stdout.strip() != "true":
        raise InstallerInputError(f"{label} is not a Git repository work tree")


def _observed_repository_identity(repo_root: pathlib.Path, label: str) -> str:
    code, stdout = _run_git(repo_root, ["config", "--get", "remote.origin.url"])
    if code != 0 or not stdout.strip():
        raise InstallerInputError(f"{label}: 'remote.origin.url' is not configured, cannot verify repository identity")
    identity = repository_identity_from_remote_url(stdout)
    if identity is None:
        raise InstallerInputError(f"{label}: 'remote.origin.url' is not in a recognized 'owner/name' form")
    return identity


def _minimal_harness_source_shape(request_data: object) -> dict:
    """Step 2 of the bootstrap sequence: a minimal, narrow extraction and
    shape check of the request's harness provenance — just enough to know
    which exact commit to pin against — performed before any schema
    document can be loaded (the request's own schema must itself come from
    that pinned commit, so it cannot yet be used to validate the request).
    This intentionally duplicates only the narrow `harness_source` shape
    already enforced later by the complete schema validation pass; it does
    not substitute for it."""
    if not isinstance(request_data, dict):
        raise InstallerInputError("installation-request: top-level value must be an object")
    return _require_harness_source("installation-request.harness_source", request_data.get("harness_source"))


def _verify_git_tree_entry_is_regular_file(
    harness_root: pathlib.Path, commit: str, relative_path: str
) -> str:
    """Return the blob object id for `relative_path` in `commit`'s tree,
    after verifying the tree entry is a supported regular file (mode
    100644 or 100755) — never a symlink (120000), submodule, or anything
    else."""
    code, stdout = _run_git(harness_root, ["ls-tree", "-z", commit, "--", relative_path])
    if code != 0:
        raise InstallerInputError(f"--harness-root: 'git ls-tree' failed for {relative_path}")
    entries = [entry for entry in stdout.split("\x00") if entry]
    if len(entries) != 1:
        raise InstallerInputError(
            f"--harness-root: pinned commit does not contain exactly one tree entry for {relative_path}"
        )
    meta, _, entry_path = entries[0].partition("\t")
    meta_parts = meta.split(" ")
    if len(meta_parts) != 3 or entry_path != relative_path:
        raise InstallerInputError(f"--harness-root: unexpected 'git ls-tree' output for {relative_path}")
    mode, object_type, oid = meta_parts
    if object_type != "blob" or mode not in ("100644", "100755"):
        raise InstallerInputError(
            f"--harness-root: {relative_path} in the pinned commit is not a supported regular file "
            f"(it may be a symlink or other special entry)"
        )
    return oid


def _verify_pinned_bytes(harness_root_resolved: pathlib.Path, commit: str, relative_path: str) -> bytes:
    """Verify `relative_path` byte-for-byte against the exact pinned
    `commit`, and return those verified bytes.

    This closes the time-of-check/time-of-use gap a plain `git status`
    clean check leaves open: it does not merely confirm the worktree has no
    uncommitted changes in general, it independently obtains the exact
    pinned commit's blob for this specific path from Git's object store and
    requires the root-contained worktree file to be byte-for-byte identical
    to it. An uncommitted modification — even one that leaves `git status`
    clean for unrelated reasons, or one made after some other check ran —
    is rejected here, before any target write."""
    oid = _verify_git_tree_entry_is_regular_file(harness_root_resolved, commit, relative_path)
    pinned_bytes = _git_blob_bytes(harness_root_resolved, oid)
    worktree_bytes = _read_source_within_root(harness_root_resolved, relative_path, "--harness-root")
    if worktree_bytes != pinned_bytes:
        raise InstallerInputError(
            f"--harness-root: {relative_path} worktree content does not match the pinned commit's blob "
            f"byte-for-byte (uncommitted modification?)"
        )
    return worktree_bytes


def verify_harness_provenance_and_load_sources(
    harness_root: pathlib.Path, minimal_harness_source: dict
) -> Tuple[str, Dict[str, bytes]]:
    """Steps 3-5 of the bootstrap sequence: verify the harness checkout's
    Git identity and exact pinned commit, then verify and cache every
    installer-consumed source byte against that exact commit.

    Returns (verified_head, verified_bytes). `verified_bytes` maps every
    path in `PINNED_SOURCE_PATHS` to its verified content; nothing in this
    program re-reads any of these paths from disk after this point —
    schema loading, rendering, verbatim artifact installation, and
    post-write readiness execution all use only these cached bytes."""
    _require_git_repository(harness_root, "--harness-root")
    identity = _observed_repository_identity(harness_root, "--harness-root")
    if identity != minimal_harness_source["repository"]:
        raise InstallerInputError(
            "--harness-root repository identity does not match the pinned harness_source.repository"
        )
    head = _require_git(harness_root, ["rev-parse", "HEAD"], "--harness-root").strip()
    if not COMMIT_SHA_PATTERN.match(head):
        raise InstallerInputError("--harness-root HEAD is not a resolvable 40-character commit")
    if head != minimal_harness_source["commit"]:
        raise InstallerInputError("--harness-root HEAD does not match the pinned harness_source.commit")

    verified_bytes: Dict[str, bytes] = {}
    for relative_path in PINNED_SOURCE_PATHS:
        verified_bytes[relative_path] = _verify_pinned_bytes(harness_root, head, relative_path)

    try:
        version_text = verified_bytes[VERSION_FILE_PATH].decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise InstallerInputError(f"--harness-root: {VERSION_FILE_PATH} is not valid UTF-8: {exc}") from exc
    if version_text != minimal_harness_source["version"]:
        raise InstallerInputError(
            f"--harness-root {VERSION_FILE_PATH} does not match the pinned harness_source.version"
        )

    return head, verified_bytes


def verify_target_preconditions(target_root: pathlib.Path, request: dict) -> None:
    """Fail closed unless the target repository is exactly as approved."""
    _require_git_repository(target_root, "--target-root")
    identity = _observed_repository_identity(target_root, "--target-root")
    if identity != request["target_project"]["repository"]:
        raise InstallerInputError(
            "--target-root repository identity does not match the approved target_project.repository"
        )
    code, _ = _run_git(target_root, ["symbolic-ref", "--quiet", "HEAD"])
    if code != 0:
        raise InstallerInputError("--target-root HEAD is detached; installation requires the approved task branch")
    branch = _require_git(target_root, ["rev-parse", "--abbrev-ref", "HEAD"], "--target-root").strip()
    if branch != request["target_task_branch"]:
        raise InstallerInputError("--target-root is not on the approved target_task_branch")
    if branch == request["target_project"]["default_branch"]:
        raise InstallerInputError("--target-root must not be on the target project's default branch")
    head = _require_git(target_root, ["rev-parse", "HEAD"], "--target-root").strip()
    if not COMMIT_SHA_PATTERN.match(head):
        raise InstallerInputError("--target-root HEAD is not a resolvable 40-character commit")
    if head != request["expected_target_base_commit"]:
        raise InstallerInputError("--target-root HEAD does not match the approved expected_target_base_commit")
    status = _require_git(target_root, ["status", "--porcelain", "-z", "--untracked-files=all"], "--target-root")
    if status.strip("\x00").strip():
        raise InstallerInputError("--target-root worktree is not clean; installation requires a clean worktree")


def observed_changed_paths(target_root: pathlib.Path) -> List[str]:
    """Return every path Git reports as changed or untracked, sorted."""
    status = _require_git(target_root, ["status", "--porcelain", "-z", "--untracked-files=all"], "--target-root")
    paths: List[str] = []
    for entry in status.split("\x00"):
        if len(entry) > 3:
            paths.append(entry[3:])
    return sorted(paths)


def observed_changed_paths_from_retained_root(root_fd: int) -> List[str]:
    """Read target Git state through the retained root authority only."""
    root_path = f"/proc/self/fd/{root_fd}"
    try:
        completed = subprocess.run(
            [_resolve_git_executable(), "-C", root_path, "status", "--porcelain", "-z", "--untracked-files=all"],
            capture_output=True,
            check=False,
            pass_fds=(root_fd,),
            env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, ValueError) as exc:
        raise InstallerInputError(f"retained-root git status could not be executed: {exc}") from exc
    if completed.returncode != 0:
        raise InstallerInputError("retained-root git status failed")
    try:
        status = completed.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InstallerInputError("retained-root git status output was not valid UTF-8") from exc
    return sorted(entry[3:] for entry in status.split("\x00") if len(entry) > 3)


# ---------------------------------------------------------------------------
# Bundle source reading and rendering
# ---------------------------------------------------------------------------


def _read_source_within_root(root_resolved: pathlib.Path, relative_path: str, label: str) -> bytes:
    """Read one bundle source, refusing anything that escapes `root`.

    Containment is checked before existence or file-type acceptance, so a
    path that traverses a symlinked external directory is rejected as an
    escape rather than silently treated as merely missing.
    """
    candidate = root_resolved / relative_path
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise InstallerInputError(f"{label}: {relative_path} could not be resolved: {exc}") from exc
    try:
        resolved.relative_to(root_resolved)
    except ValueError:
        raise InstallerInputError(
            f"{label}: {relative_path} resolves outside the harness root and was not read"
        ) from None
    if not resolved.is_file():
        raise InstallerInputError(f"{label}: {relative_path} is missing or is not a regular file")
    try:
        return resolved.read_bytes()
    except OSError as exc:
        raise InstallerInputError(f"{label}: {relative_path} could not be read: {exc}") from exc


def _decode_source_text(relative_path: str, raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        raise InstallerInputError(f"bundle source {relative_path} must not contain a UTF-8 BOM")
    if b"\r" in raw:
        raise InstallerInputError(f"bundle source {relative_path} must use LF newlines")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InstallerInputError(f"bundle source {relative_path} is not valid UTF-8: {exc}") from exc


def render_template(relative_path: str, template_text: str, bindings: Dict[str, str]) -> str:
    """Render one bundle template under the strict placeholder contract.

    Every declared placeholder must appear exactly once, no undeclared
    placeholder may appear, bindings must cover exactly the declared names,
    and every binding value is inert text that structurally cannot inject a
    readiness marker or a Markdown authority link. No template expression is
    ever evaluated and no rendered content is ever executed.
    """
    declared = TEMPLATE_PLACEHOLDERS.get(relative_path)
    if declared is None:
        raise InstallerInputError(f"bundle source {relative_path} has no declared placeholder contract")

    found = PLACEHOLDER_PATTERN.findall(template_text)
    found_set = set(found)
    unknown = sorted(found_set - set(declared))
    if unknown:
        raise InstallerInputError(f"bundle source {relative_path} contains undeclared placeholders: {unknown}")
    missing = sorted(set(declared) - found_set)
    if missing:
        raise InstallerInputError(f"bundle source {relative_path} is missing declared placeholders: {missing}")
    duplicated = sorted({name for name in found_set if found.count(name) != 1})
    if duplicated:
        raise InstallerInputError(
            f"bundle source {relative_path} declares duplicate placeholder occurrences: {duplicated}"
        )

    binding_names = set(bindings)
    if binding_names != set(declared):
        raise InstallerInputError(
            f"bundle source {relative_path} bindings must be exactly {sorted(declared)}, "
            f"found {sorted(binding_names)}"
        )
    for name in sorted(declared):
        value = bindings[name]
        if not isinstance(value, str) or not SAFE_BINDING_VALUE_PATTERN.match(value):
            raise InstallerInputError(
                f"bundle source {relative_path} binding {name!r} is not an inert, structurally safe value"
            )

    rendered = PLACEHOLDER_PATTERN.sub(lambda match: bindings[match.group(1)], template_text)

    if PLACEHOLDER_PATTERN.search(rendered) or RESIDUAL_BRACE_PATTERN.search(rendered):
        raise InstallerInputError(f"bundle source {relative_path} still contains an unresolved placeholder")
    return rendered


def _require_installable_output(target_path: str, text: str, *, rendered: bool) -> bytes:
    """Enforce the target-file output contract before anything is written.

    `rendered` is True for content this installer generated (a rendered
    template or a generated record) and False for a verbatim copy of an
    already checked-in harness file. The unresolved-placeholder scan applies
    only to rendered content: a verbatim source may legitimately contain
    placeholder-shaped text as data \u2014 the readiness implementation itself
    carries the placeholder regex it enforces \u2014 and such a file is never one
    of the documents the readiness contract scans for placeholders.
    """
    if text.startswith("\ufeff"):
        raise InstallerInputError(f"planned artifact {target_path} must not begin with a UTF-8 BOM")
    if "\r" in text:
        raise InstallerInputError(f"planned artifact {target_path} must use LF newlines")
    if not text.endswith("\n"):
        raise InstallerInputError(f"planned artifact {target_path} must end with a final newline")
    if rendered and (PLACEHOLDER_PATTERN.search(text) or RESIDUAL_BRACE_PATTERN.search(text)):
        raise InstallerInputError(f"planned artifact {target_path} contains an unresolved placeholder")
    return text.encode("utf-8")


# ---------------------------------------------------------------------------
# Path scope and collision safety
# ---------------------------------------------------------------------------


def _is_covered_by_managed_path(target_path: str, managed_paths: Sequence[str]) -> bool:
    for managed in managed_paths:
        if managed.endswith("/"):
            if target_path.startswith(managed):
                return True
        elif target_path == managed:
            return True
    return False


def _overlaps_protected_resource(target_path: str, protected_resources: Sequence[str]) -> bool:
    for protected in protected_resources:
        if protected.endswith("/"):
            if target_path.startswith(protected):
                return True
        elif target_path == protected or target_path.startswith(protected + "/"):
            return True
    return False


def _parent_component_escapes_root(target_root_resolved: pathlib.Path, target_path: str) -> bool:
    """True if any existing parent component is a symlink leaving the root."""
    parts = target_path.split("/")[:-1]
    current = target_root_resolved
    for part in parts:
        current = current / part
        if _is_link(current):
            try:
                resolved = current.resolve()
            except OSError:
                return True
            try:
                resolved.relative_to(target_root_resolved)
            except ValueError:
                return True
    return False


def _conflict(code: str, subject: str, reason: str) -> dict:
    if code not in CONFLICT_CODES:
        raise InstallerInputError(f"internal error: unknown conflict code {code!r}")
    return {"code": code, "subject": subject, "reason": reason}


def _conflict_sort_key(conflict: dict) -> Tuple[str, str, str]:
    return (conflict["code"], conflict["subject"], conflict["reason"])


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


def _selected_specs(selected_agents: Sequence[str]) -> List[ArtifactSpec]:
    return [spec for spec in ARTIFACT_SPECS if spec.agent is None or spec.agent in selected_agents]


def plan_artifacts(
    verified_bytes: Dict[str, bytes],
    bound_request: dict,
    adaptation: dict,
    source_digests: Dict[str, str],
) -> List[dict]:
    """Render every planned artifact in memory and compute final digests.

    Returns artifacts sorted by target path. Nothing is written here. Every
    bundle source is read from `verified_bytes` — the cache already checked
    byte-for-byte against the pinned harness commit — never re-read from
    disk, so a change to a template file after provenance verification can
    never affect what gets installed.
    """
    _validate_flat_artifact_specs()
    harness_source = bound_request["harness_source"]
    bindings_by_name = {
        "TARGET_REPOSITORY": bound_request["target_project"]["repository"],
        "PROJECT_LOCAL_AUTHORITY_PATH": bound_request["project_local_authority_path"],
        "HARNESS_REPOSITORY": harness_source["repository"],
        "HARNESS_VERSION": harness_source["version"],
        "HARNESS_COMMIT": harness_source["commit"],
    }

    specs = _selected_specs(bound_request["selected_agents"])
    content_by_target: Dict[str, bytes] = {}
    role_by_target: Dict[str, str] = {}

    for spec in specs:
        role_by_target[spec.target] = spec.role
        if spec.kind == "record":
            continue
        raw = verified_bytes[spec.source]
        text = _decode_source_text(spec.source, raw)
        rendered = spec.kind == "template"
        if rendered:
            declared = TEMPLATE_PLACEHOLDERS.get(spec.source, frozenset())
            bindings = {name: bindings_by_name[name] for name in declared}
            text = render_template(spec.source, text, bindings)
        content_by_target[spec.target] = _require_installable_output(spec.target, text, rendered=rendered)

    def digest_of(target_path: str) -> str:
        return sha256_hex(content_by_target[target_path])

    content_targets = sorted(content_by_target)

    adaptation_record = {
        "schema_version": SCHEMA_VERSION,
        "record": "adaptation",
        "installation_scope": INSTALLATION_SCOPE,
        "selected_profiles": [],
        "selected_agents": list(bound_request["selected_agents"]),
        "target_project": bound_request["target_project"],
        "project_local_authority_path": bound_request["project_local_authority_path"],
        "managed_paths": list(adaptation["managed_paths"]),
        "protected_resources": list(adaptation["protected_resources"]),
        "ownership": {"installed_files_owner": "target-project", "configuration_owner": "target-project"},
        "source": dict(source_digests),
    }
    content_by_target[".ai-harness-adaptation.json"] = render_record_bytes(adaptation_record)

    provenance_record = {
        "schema_version": SCHEMA_VERSION,
        "record": "provenance",
        "harness_source": harness_source,
        "source": dict(source_digests),
        "bundle_sources": [
            {"source_path": spec.source, "target_path": spec.target, "role": spec.role}
            for spec in sorted((s for s in specs if s.kind != "record"), key=lambda s: s.target)
        ],
        "automatic_upgrade_performed": False,
        "deployment_performed": False,
        "target_git_commit_performed": False,
        "target_git_push_performed": False,
        "target_pull_request_created": False,
        "production_runtime_verified": False,
    }
    content_by_target[".ai-harness-provenance.json"] = render_record_bytes(provenance_record)

    recorded_artifacts = [
        {"role": role_by_target[target], "target_path": target, "sha256": digest_of(target)}
        for target in content_targets
    ] + [
        {
            "role": role_by_target[target],
            "target_path": target,
            "sha256": sha256_hex(content_by_target[target]),
        }
        for target in (".ai-harness-adaptation.json", ".ai-harness-provenance.json")
    ]
    installation_record = {
        "schema_version": SCHEMA_VERSION,
        "record": "installation",
        "installation_scope": INSTALLATION_SCOPE,
        "selected_agents": list(bound_request["selected_agents"]),
        "harness_source": harness_source,
        "target_project": bound_request["target_project"],
        "target_task_branch": bound_request["target_task_branch"],
        "expected_target_base_commit": bound_request["expected_target_base_commit"],
        "project_local_authority_path": bound_request["project_local_authority_path"],
        "ownership": {"installed_files_owner": "target-project", "configuration_owner": "target-project"},
        "artifacts": recorded_artifacts,
        # Retained so a later drift check never depends on the operator
        # still holding the original request document: a declaration that
        # can only be re-read from a file someone had to remember to keep is
        # one forgotten file away from being uncheckable forever.
        "policy_bindings": {
            "schema_version": POLICY_BINDING_SCHEMA_VERSION,
            "mode": "declared-policy-binding-set",
            "bindings": [dict(binding) for binding in bound_request["policy_bindings"]],
        },
        # This is durable lifecycle evidence embedded in an existing managed
        # record, never a twentieth artifact.  The record cannot hash itself;
        # consumers bind its current bytes while independently checking every
        # other recorded artifact and retained provenance.
        "lifecycle_baseline": {
            "schema_version": 1,
            "mode": "durable-core-only-installation-baseline",
            "result": "installed",
            "harness_source": harness_source,
            "target_project": bound_request["target_project"],
            "selected_agents": list(bound_request["selected_agents"]),
            "artifacts": recorded_artifacts,
        },
        "overwrite_performed": False,
        "automatic_upgrade_performed": False,
    }
    content_by_target[".ai-harness-installation.json"] = render_record_bytes(installation_record)

    return [
        {
            "role": role_by_target[target],
            "target_path": target,
            "sha256": sha256_hex(content_by_target[target]),
            "content": content_by_target[target],
        }
        for target in sorted(content_by_target)
    ]


def evaluate_conflicts(
    target_root_resolved: pathlib.Path,
    artifacts: Sequence[dict],
    adaptation: dict,
    sources_blocked: Sequence[dict],
) -> List[dict]:
    conflicts: List[dict] = list(sources_blocked)
    for artifact in artifacts:
        target_path = artifact["target_path"]
        if not _is_covered_by_managed_path(target_path, adaptation["managed_paths"]):
            conflicts.append(
                _conflict(
                    "target-path-outside-managed-scope", target_path,
                    "planned artifact path is not covered by an approved managed path",
                )
            )
        if _overlaps_protected_resource(target_path, adaptation["protected_resources"]):
            conflicts.append(
                _conflict(
                    "target-path-protected-overlap", target_path,
                    "planned artifact path overlaps a declared protected resource",
                )
            )
        if _parent_component_escapes_root(target_root_resolved, target_path):
            conflicts.append(
                _conflict(
                    "target-path-parent-symlink-escape", target_path,
                    "a parent component of the planned artifact path resolves outside the target root",
                )
            )
            continue
        candidate = target_root_resolved / target_path
        if _is_link(candidate) or candidate.exists():
            conflicts.append(
                _conflict(
                    "target-path-conflict", target_path,
                    "an existing file, directory, or symlink already occupies the planned artifact path",
                )
            )
    conflicts.sort(key=_conflict_sort_key)
    return conflicts


# ---------------------------------------------------------------------------
# Readiness verification (runs the existing readiness implementation)
# ---------------------------------------------------------------------------


def run_readiness_check(readiness_script_bytes: bytes, target_root: pathlib.Path) -> dict:
    """Run the harness's own direct-agent readiness implementation.

    Executed from the already pinned-and-verified bytes cached during
    provenance verification (`readiness_script_bytes`) — never by re-reading
    `scripts/check_target_agent_readiness.py` from disk at this point, so a
    change to that file after provenance verification can never affect
    which implementation is executed. The single existing readiness
    implementation is executed rather than duplicated, so this installer
    can never drift from the readiness contract it must satisfy. The
    compiled module's `__name__` is a non-`__main__` value, so the
    readiness CLI entry point never executes. This never executes an
    arbitrary path or revision expression supplied by an input document —
    the bytes come only from the fixed `PINNED_SOURCE_PATHS` constant.
    """
    namespace: Dict[str, object] = {
        "__name__": "_embedded_installer_readiness",
        "__file__": f"<pinned:{READINESS_SCRIPT_PATH}>",
    }
    try:
        code_object = compile(readiness_script_bytes, f"<pinned:{READINESS_SCRIPT_PATH}>", "exec")
        exec(code_object, namespace)  # noqa: S102 - executing the harness's own verified, pinned implementation
    except Exception as exc:  # noqa: BLE001 - any load failure is an installer failure
        raise InstallerInputError(f"{READINESS_SCRIPT_PATH}: failed to load: {exc!r}") from exc
    check = namespace.get("check_target_readiness")
    if not callable(check):
        raise InstallerInputError(f"{READINESS_SCRIPT_PATH}: missing required symbol 'check_target_readiness'")
    try:
        report = check(target_root)
    except Exception as exc:  # noqa: BLE001 - pinned readiness failures enter installer rollback
        raise InstallerInputError(f"{READINESS_SCRIPT_PATH}: readiness callable failed ({type(exc).__name__})") from exc
    if not isinstance(report, dict):
        raise InstallerInputError(f"{READINESS_SCRIPT_PATH}: readiness implementation returned a non-object report")
    for key in ("result", "claude_ready", "codex_ready"):
        if key not in report:
            raise InstallerInputError(f"{READINESS_SCRIPT_PATH}: readiness report is missing {key!r}")
    return {
        "result": report["result"],
        "claude_ready": bool(report["claude_ready"]),
        "codex_ready": bool(report["codex_ready"]),
    }


# ---------------------------------------------------------------------------
# Apply and rollback
# ---------------------------------------------------------------------------


class _UnsafeTraversalError(InstallerInputError):
    """A path component was not the expected real directory (for example,
    replaced by a symlink after the initial pre-write scan), detected via
    `O_NOFOLLOW`. This is a subclass of `InstallerInputError` so ordinary
    `except InstallerInputError` handling during the write phase already
    treats it as a write failure that triggers rollback; rollback code
    catches it specifically to report a truthful, non-destructive failure
    for that one item instead of silently skipping or unsafely deleting
    through the replacement."""


# The write surface is intentionally limited to Linux on the machines listed
# in `_OPENAT2_SYSCALL_BY_MACHINE`.  `openat2` is the kernel operation that
# binds every artifact open to the retained root and rejects symlink,
# magic-link, and escape resolution.  There is no ordinary `open` fallback
# for artifact creation.
#
# `openat2` (Linux 5.6) is invoked by raw syscall number, so every supported
# machine names its number explicitly together with the kernel source that
# defines it.  Both entries are 437 because Linux 5.1+ allocates each new
# syscall one shared number (alpha, ia64, and mips add a fixed offset); that
# is a convention, not a guarantee this table relies on:
#   x86_64: arch/x86/entry/syscalls/syscall_64.tbl  `437 common openat2`
#   arm64:  include/uapi/asm-generic/unistd.h       `#define __NR_openat2 437`
#           (Linux 6.11+ generates it from scripts/syscall.tbl `437 common openat2`)
# A machine absent from this table fails closed; it is never assumed to share
# a number.  The read-only capability probe then exercises the call on the
# running kernel before any write.  `struct open_how` and the RESOLVE_* values
# are architecture-independent (include/uapi/linux/openat2.h); the O_* open
# flags are not (arm64 and x86_64 differ), so they always come from `os`.
_OPENAT2_SYSCALL_BY_MACHINE = {
    "x86_64": 437,
    "amd64": 437,
    "aarch64": 437,
    "arm64": 437,
}
_RESOLVE_NO_MAGICLINKS = 0x02
_RESOLVE_NO_SYMLINKS = 0x04
_RESOLVE_BENEATH = 0x08
_OPENAT2_RESOLVE_FLAGS = _RESOLVE_BENEATH | _RESOLVE_NO_SYMLINKS | _RESOLVE_NO_MAGICLINKS
_OPENAT2_EAGAIN_ATTEMPTS = 4


class _OpenHow(ctypes.Structure):
    _fields_ = [("flags", ctypes.c_ulonglong), ("mode", ctypes.c_ulonglong), ("resolve", ctypes.c_ulonglong)]


def _openat2_syscall_number() -> Optional[int]:
    """The `openat2` syscall number for this host, or None when unsupported."""
    if sys.platform != "linux":
        return None
    return _OPENAT2_SYSCALL_BY_MACHINE.get(platform.machine().lower())


def _require_openat2_platform() -> int:
    syscall_number = _openat2_syscall_number()
    if syscall_number is None:
        raise InstallerInputError(
            "apply requires Linux/x86_64 or Linux/arm64 openat2 support; refusing an unsafe fallback"
        )
    required = ("O_CREAT", "O_EXCL", "O_RDWR", "O_CLOEXEC", "O_NOFOLLOW", "O_DIRECTORY")
    missing = [name for name in required if not hasattr(os, name)]
    if missing:
        raise InstallerInputError(f"apply lacks required open flags {missing}; refusing an unsafe fallback")
    return syscall_number


def _require_flat_leaf(leaf: str) -> None:
    if not leaf or leaf in (".", "..") or "/" in leaf or "\\" in leaf or "\x00" in leaf:
        raise InstallerInputError("artifact operation requires an approved flat target leaf")


def _openat2_once(syscall_number: int, dir_fd: int, leaf: str, flags: int, mode: int = 0) -> int:
    """Perform one constrained Linux openat2 call for a fixed flat leaf."""
    if leaf != ".":
        _require_flat_leaf(leaf)
    how = _OpenHow(flags=flags, mode=mode, resolve=_OPENAT2_RESOLVE_FLAGS)
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.syscall(
        ctypes.c_long(syscall_number), ctypes.c_int(dir_fd),
        ctypes.c_char_p(leaf.encode("utf-8")), ctypes.byref(how), ctypes.sizeof(how),
    )
    if result == -1:
        error_number = ctypes.get_errno()
        raise OSError(error_number, os.strerror(error_number), leaf)
    return int(result)


def _openat2(dir_fd: int, leaf: str, flags: int, mode: int = 0) -> int:
    """Open under the retained root, retrying only bounded kernel EAGAIN."""
    syscall_number = _require_openat2_platform()
    for attempt in range(_OPENAT2_EAGAIN_ATTEMPTS):
        try:
            return _openat2_once(syscall_number, dir_fd, leaf, flags, mode)
        except OSError as exc:
            if exc.errno == errno.EAGAIN and attempt + 1 < _OPENAT2_EAGAIN_ATTEMPTS:
                continue
            if exc.errno in (errno.ENOSYS, errno.EINVAL, errno.E2BIG):
                raise InstallerInputError("Linux openat2 capability is unavailable; refusing an unsafe fallback") from exc
            raise
    raise AssertionError("bounded openat2 retry loop did not return or raise")


def _probe_openat2(root_fd: int) -> None:
    """Read-only kernel capability probe performed before writes begin."""
    try:
        probe_fd = _openat2(root_fd, ".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError as exc:
        raise InstallerInputError(f"openat2 capability probe failed: {exc.strerror}") from exc
    os.close(probe_fd)


# macOS has no `openat2`; its write surface is `openat` (via `os.open` with
# `dir_fd`) plus `O_NOFOLLOW_ANY`, which makes the kernel fail with ELOOP on
# the first symlink met anywhere in the lookup (xnu `vn_open_auth` sets
# `NAMEI_NOFOLLOW_ANY`, and `namei` starts `ni_loopcnt` at MAXSYMLINKS).
#   value 0x20000000: bsd/sys/fcntl.h `#define O_NOFOLLOW_ANY 0x20000000`,
#     first in xnu-7195 (macOS 11, Darwin 20), absent from xnu-6153
#     (macOS 10.15, Darwin 19), unchanged through xnu-12377.
# Why this matches the Linux RESOLVE_* guarantee for this installer:
#   RESOLVE_BENEATH: every leaf passes `_require_flat_leaf` (no "/", "..",
#     or NUL; "." only for the probe), so the lookup is exactly one
#     component resolved from the retained root descriptor and cannot leave
#     it. `O_RESOLVE_BENEATH` (xnu-12377, Darwin 25+ only) is therefore not
#     needed and is not used; on older kernels its bit is FMARK.
#   RESOLVE_NO_SYMLINKS: O_NOFOLLOW_ANY rejects a symlink leaf, and would
#     also reject one at any intermediate component.
#   RESOLVE_NO_MAGICLINKS: not applicable; magic links are a Linux procfs
#     concept and macOS has none.
# xnu returns EINVAL for O_NOFOLLOW_ANY combined with O_NOFOLLOW, so the
# callers' O_NOFOLLOW is replaced, never combined.  A kernel older than
# Darwin 20 would silently ignore the unknown bit and then follow a symlink
# leaf, so the kernel-version gate below is a safety requirement, not an
# optimization.  If this Python exposes `os.O_NOFOLLOW_ANY` it must equal
# the pinned value; otherwise the pinned value is used.
_O_NOFOLLOW_ANY_DARWIN = 0x20000000
_DARWIN_MIN_KERNEL_MAJOR = 20
_DARWIN_SUPPORTED_MACHINES = frozenset({"arm64", "x86_64"})


def _darwin_kernel_major() -> Optional[int]:
    match = re.fullmatch(r"([0-9]+)\.[0-9]+(?:\.[0-9]+)?", platform.release())
    return int(match.group(1)) if match else None


def _nofollow_any_flag() -> Optional[int]:
    """The `O_NOFOLLOW_ANY` value for this host, or None when unsupported."""
    if sys.platform != "darwin" or platform.machine().lower() not in _DARWIN_SUPPORTED_MACHINES:
        return None
    kernel_major = _darwin_kernel_major()
    if kernel_major is None or kernel_major < _DARWIN_MIN_KERNEL_MAJOR:
        return None
    exposed = getattr(os, "O_NOFOLLOW_ANY", None)
    if exposed is not None and exposed != _O_NOFOLLOW_ANY_DARWIN:
        return None
    return _O_NOFOLLOW_ANY_DARWIN


def _require_nofollow_any_platform() -> int:
    no_follow_any = _nofollow_any_flag()
    if no_follow_any is None:
        raise InstallerInputError(
            "apply requires macOS 11 or later (Darwin 20+) on arm64 or x86_64 with O_NOFOLLOW_ANY; "
            "refusing an unsafe fallback"
        )
    required = ("O_CREAT", "O_EXCL", "O_RDWR", "O_CLOEXEC", "O_NOFOLLOW", "O_DIRECTORY")
    missing = [name for name in required if not hasattr(os, name)]
    if missing:
        raise InstallerInputError(f"apply lacks required open flags {missing}; refusing an unsafe fallback")
    if os.open not in os.supports_dir_fd or os.unlink not in os.supports_dir_fd:
        raise InstallerInputError("apply requires descriptor-relative open and unlink; refusing an unsafe fallback")
    return no_follow_any


def _open_nofollow_any(dir_fd: int, leaf: str, flags: int, mode: int = 0) -> int:
    """Open under the retained root on macOS; the Darwin counterpart of `_openat2`."""
    no_follow_any = _require_nofollow_any_platform()
    if leaf != ".":
        _require_flat_leaf(leaf)
    try:
        return os.open(leaf, (flags & ~os.O_NOFOLLOW) | no_follow_any, mode, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno == errno.EINVAL:
            raise InstallerInputError("macOS O_NOFOLLOW_ANY capability is unavailable; refusing an unsafe fallback") from exc
        raise


def _probe_nofollow_any(root_fd: int) -> None:
    """Read-only capability probe performed before writes begin (macOS)."""
    try:
        probe_fd = _open_nofollow_any(root_fd, ".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError as exc:
        raise InstallerInputError(f"O_NOFOLLOW_ANY capability probe failed: {exc.strerror}") from exc
    try:
        probe, root = os.fstat(probe_fd), os.fstat(root_fd)
    finally:
        os.close(probe_fd)
    if probe.st_dev != root.st_dev or probe.st_ino != root.st_ino:
        raise InstallerInputError("O_NOFOLLOW_ANY capability probe did not reopen the retained root")
    _probe_kernel_honors_nofollow_any()


# `/etc` is a SIP-protected symlink to `private/etc` on every macOS release, so
# opening it with O_NOFOLLOW_ANY must fail with ELOOP on a kernel that honors
# the flag and would succeed on one that ignores it.  This read-only check
# verifies the kernel itself instead of trusting the version string alone.
_DARWIN_KNOWN_SYMLINK = "/etc"


def _probe_kernel_honors_nofollow_any() -> None:
    no_follow_any = _require_nofollow_any_platform()
    try:
        known_symlink = stat.S_ISLNK(os.lstat(_DARWIN_KNOWN_SYMLINK).st_mode)
    except OSError:
        known_symlink = False
    if not known_symlink:
        raise InstallerInputError(
            f"O_NOFOLLOW_ANY capability probe needs {_DARWIN_KNOWN_SYMLINK} to be a symlink; refusing an unsafe fallback"
        )
    try:
        followed_fd = os.open(_DARWIN_KNOWN_SYMLINK, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | no_follow_any)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return
        raise InstallerInputError(f"O_NOFOLLOW_ANY capability probe failed: {exc.strerror}") from exc
    os.close(followed_fd)
    raise InstallerInputError("the kernel did not honor O_NOFOLLOW_ANY; refusing an unsafe fallback")


def _open_beneath_root(dir_fd: int, leaf: str, flags: int, mode: int = 0) -> int:
    """Open a flat leaf beneath the retained root with this platform's primitive."""
    if sys.platform == "darwin":
        return _open_nofollow_any(dir_fd, leaf, flags, mode)
    return _openat2(dir_fd, leaf, flags, mode)


def _probe_beneath_root(root_fd: int) -> None:
    if sys.platform == "darwin":
        _probe_nofollow_any(root_fd)
    else:
        _probe_openat2(root_fd)


@contextlib.contextmanager
def _cwd_at_retained_root(root_fd: int):
    """Make the retained root descriptor the process working directory.

    macOS has no `/proc/self/fd` magic link, so a path relative to the working
    directory is its equivalent: lookups start at the retained vnode, not at a
    pathname. Readiness resolves that path immediately and Git inherits the
    working directory, exactly as both do through the Linux magic link.

    While the target root is the working directory, nothing relative may
    resolve into it: empty and relative `sys.path` entries are withheld from
    imports, and `PATH` is pinned so that `git`, run by name from both the
    installer and the readiness checker, is the executable resolved before
    entering the window. `PATH` becomes that executable's directory followed
    by the original absolute entries; empty, ".", and relative entries would
    otherwise make a target-planted `git` run.

    `git` is searched only among the absolute `PATH` entries. The working
    directory before the window is not trusted either, because the installer
    is commonly run from inside the target (`--target-root .`).
    """
    saved_env_path = os.environ.get("PATH")
    search_path = os.defpath if saved_env_path is None else saved_env_path
    absolute_entries = [entry for entry in search_path.split(os.pathsep) if entry and os.path.isabs(entry)]
    resolved_git = shutil.which("git", path=os.pathsep.join(absolute_entries))
    if resolved_git is None or not os.path.isabs(resolved_git):
        raise InstallerInputError(
            "the git executable could not be resolved from absolute PATH entries before entering the retained root"
        )
    try:
        previous_fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError as exc:
        raise InstallerInputError(
            f"the current working directory must be readable to be restored on macOS: {exc.strerror}"
        ) from exc
    saved_path = list(sys.path)
    pinned_env_path = os.pathsep.join([os.path.dirname(resolved_git), *absolute_entries])
    try:
        os.fchdir(root_fd)
        try:
            sys.path[:] = [entry for entry in saved_path if entry and os.path.isabs(entry)]
            os.environ["PATH"] = pinned_env_path
            yield pathlib.Path(".")
        finally:
            if saved_env_path is None:
                os.environ.pop("PATH", None)
            else:
                os.environ["PATH"] = saved_env_path
            sys.path[:] = saved_path
            os.fchdir(previous_fd)
    finally:
        os.close(previous_fd)


def _retained_root_readiness(readiness_script_bytes: bytes, root_fd: int) -> dict:
    if sys.platform == "darwin":
        with _cwd_at_retained_root(root_fd) as retained_root:
            return run_readiness_check(readiness_script_bytes, retained_root)
    if sys.platform == "win32":
        return run_readiness_check(readiness_script_bytes, _win_final_path(root_fd))
    return run_readiness_check(readiness_script_bytes, pathlib.Path(f"/proc/self/fd/{root_fd}"))


def _retained_root_changed_paths(root_fd: int) -> List[str]:
    if sys.platform == "darwin":
        with _cwd_at_retained_root(root_fd) as retained_root:
            return observed_changed_paths(retained_root)
    if sys.platform == "win32":
        return observed_changed_paths(_win_final_path(root_fd))
    return observed_changed_paths_from_retained_root(root_fd)


def _open_root_directory_fd(target_root_resolved: pathlib.Path) -> int:
    try:
        return os.open(
            str(target_root_resolved), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        )
    except OSError as exc:
        raise InstallerInputError(
            f"--target-root could not be opened as a directory descriptor: {exc.strerror}"
        ) from exc


def check_apply_platform(target_root: pathlib.Path) -> dict:
    """Answer, before any installation input exists, whether apply can run here.

    Runs exactly the platform gate and `openat2` capability probe that apply
    runs, against `target_root`, and nothing else: no input validation, no
    Git call, no lock, no write. A supported result is therefore necessary
    but not sufficient for a later apply to succeed.
    """
    if sys.platform == "darwin":
        return _check_apply_platform_darwin(target_root)
    if sys.platform == "win32":
        return _check_apply_platform_windows(target_root)
    result = {
        "mode": APPLY_PLATFORM_CHECK_MODE,
        "apply_platform_supported": False,
        "sys_platform": sys.platform,
        "machine": platform.machine(),
        "openat2_syscall_number": _openat2_syscall_number(),
        "capability_probe": "not-run",
        "reason": None,
    }
    try:
        _require_openat2_platform()
    except InstallerInputError as exc:
        result["reason"] = str(exc)
        return result
    root_fd = _open_root_directory_fd(target_root.resolve())
    try:
        _probe_openat2(root_fd)
    except InstallerInputError as exc:
        result["capability_probe"] = "failed"
        result["reason"] = str(exc)
        return result
    finally:
        os.close(root_fd)
    result["capability_probe"] = "passed"
    result["apply_platform_supported"] = True
    return result


def _check_apply_platform_darwin(target_root: pathlib.Path) -> dict:
    """`check_apply_platform` for macOS: the same keys plus two macOS-only ones."""
    result = {
        "mode": APPLY_PLATFORM_CHECK_MODE,
        "apply_platform_supported": False,
        "sys_platform": sys.platform,
        "machine": platform.machine(),
        "openat2_syscall_number": None,
        "capability_probe": "not-run",
        "reason": None,
        "kernel_release": platform.release(),
        "o_nofollow_any_flag": _nofollow_any_flag(),
    }
    try:
        _require_nofollow_any_platform()
    except InstallerInputError as exc:
        result["reason"] = str(exc)
        return result
    root_fd = _open_root_directory_fd(target_root.resolve())
    try:
        _probe_nofollow_any(root_fd)
    except InstallerInputError as exc:
        result["capability_probe"] = "failed"
        result["reason"] = str(exc)
        return result
    finally:
        os.close(root_fd)
    result["capability_probe"] = "passed"
    result["apply_platform_supported"] = True
    return result


class _RetainedArtifact:
    __slots__ = ("leaf", "fd", "sha256", "st_dev", "st_ino")

    def __init__(self, leaf: str, fd: int, sha256: str) -> None:
        self.leaf = leaf
        self.fd = fd
        self.sha256 = sha256
        self.st_dev = -1
        self.st_ino = -1

    def capture_identity(self) -> None:
        current = os.fstat(self.fd)
        if not stat.S_ISREG(current.st_mode):
            raise InstallerInputError("openat2 creation did not produce a regular artifact file")
        self.st_dev = current.st_dev
        self.st_ino = current.st_ino


class _WriteTracker:
    """Own every created artifact descriptor until success or rollback."""

    def __init__(self) -> None:
        self.created_files: List[_RetainedArtifact] = []

    def close_all(self) -> None:
        for artifact in self.created_files:
            if artifact.fd >= 0:
                try:
                    os.close(artifact.fd)
                except OSError:
                    # Descriptors are best-effort closed on every exit path;
                    # rollback separately records any cleanup uncertainty.
                    pass
                finally:
                    artifact.fd = -1

    def rollback(self, root_fd: int) -> Tuple[bool, List[str]]:
        """Cooperatively remove only names still bound to retained inodes."""
        failures: List[str] = []
        try:
            for artifact in reversed(self.created_files):
                try:
                    check_fd = _open_beneath_root(root_fd, artifact.leaf, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
                    current = os.fstat(check_fd)
                    os.close(check_fd)
                    check_fd = -1
                    if (not stat.S_ISREG(current.st_mode) or current.st_dev != artifact.st_dev or current.st_ino != artifact.st_ino):
                        failures.append("rollback found a missing, replaced, or unsafe expected artifact")
                        break
                    os.unlink(artifact.leaf, dir_fd=root_fd)
                    if os.fstat(artifact.fd).st_nlink != 0:
                        failures.append("rollback detected remaining links to an installer-created artifact")
                        break
                except Exception:  # noqa: BLE001 - rollback must fail closed without descriptor leaks
                    failures.append("rollback could not safely remove an expected installer artifact")
                    break
                finally:
                    if 'check_fd' in locals() and check_fd >= 0:
                        try:
                            os.close(check_fd)
                        except OSError:
                            pass
        finally:
            self.close_all()
        return (not failures), failures


def _write_all(fd: int, payload: bytes) -> None:
    offset = 0
    while offset < len(payload):
        try:
            written = os.write(fd, payload[offset:])
        except OSError as exc:
            raise InstallerInputError(f"could not write installer artifact: {exc.strerror}") from exc
        if written <= 0:
            raise InstallerInputError("could not write installer artifact completely")
        offset += written
    try:
        os.fsync(fd)
    except OSError as exc:
        raise InstallerInputError(f"could not synchronize installer artifact: {exc.strerror}") from exc


def _digest_fd(fd: int) -> str:
    digest = hashlib.sha256()
    offset = 0
    while True:
        try:
            chunk = os.pread(fd, 65536, offset)
        except OSError as exc:
            raise InstallerInputError(f"could not verify retained installer artifact: {exc.strerror}") from exc
        if not chunk:
            return digest.hexdigest()
        digest.update(chunk)
        offset += len(chunk)


def _write_new_file(root_fd: int, artifact: dict, tracker: _WriteTracker) -> None:
    leaf = artifact["target_path"]
    try:
        fd = _open_beneath_root(
            root_fd, leaf, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o644
        )
    except FileExistsError as exc:
        raise InstallerInputError(f"{leaf} already exists and is never overwritten") from exc
    except OSError as exc:
        raise InstallerInputError(f"could not create approved artifact: {exc.strerror}") from exc
    retained = _RetainedArtifact(leaf, fd, artifact["sha256"])
    tracker.created_files.append(retained)
    retained.capture_identity()
    _write_all(fd, artifact["content"])


def _verify_retained_artifact(root_fd: int, artifact: _RetainedArtifact) -> None:
    if _digest_fd(artifact.fd) != artifact.sha256:
        raise InstallerInputError("a retained artifact does not match its planned content digest")
    try:
        reopened_fd = _open_beneath_root(root_fd, artifact.leaf, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError as exc:
        raise InstallerInputError("an expected artifact could not be safely reopened") from exc
    try:
        reopened = os.fstat(reopened_fd)
        if (not stat.S_ISREG(reopened.st_mode) or reopened.st_dev != artifact.st_dev or reopened.st_ino != artifact.st_ino):
            raise InstallerInputError("an expected artifact was replaced or is not a regular file")
        if reopened.st_nlink != 1:
            raise InstallerInputError("an expected artifact has an unexpected hard link")
    finally:
        os.close(reopened_fd)


def _verify_root_identity(root_fd: int, target_root_resolved: pathlib.Path, root_identity: os.stat_result) -> None:
    retained = os.fstat(root_fd)
    if retained.st_dev != root_identity.st_dev or retained.st_ino != root_identity.st_ino:
        raise InstallerInputError("retained target-root descriptor identity drifted")
    try:
        current = os.stat(target_root_resolved, follow_symlinks=False)
    except OSError as exc:
        raise InstallerInputError("target-root pathname identity drifted") from exc
    if (not stat.S_ISDIR(current.st_mode) or current.st_dev != root_identity.st_dev or current.st_ino != root_identity.st_ino):
        raise InstallerInputError("target-root pathname identity drifted")


def apply_installation(
    readiness_script_bytes: bytes,
    target_root: pathlib.Path,
    target_root_resolved: pathlib.Path,
    artifacts: Sequence[dict],
    selected_agents: Sequence[str],
    report: dict,
    write_hook=None,
) -> dict:
    """Write the established write set, then verify or roll back entirely.

    `write_hook` exists only so focused tests can inject a controlled
    mid-write, digest, readiness, or parent-replacement failure; it is
    never used by the CLI.
    """
    root_fd = _open_root_directory_fd(target_root_resolved)
    try:
        root_identity = os.fstat(root_fd)
        try:
            fcntl.flock(root_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            report["conflicts"] = [_conflict(
                "target-root-concurrency-conflict", "target-root",
                "the cooperative exclusive target-root lock could not be acquired",
            )]
            report["blocked"] = True
            report["result"] = "blocked"
            return report
        report["concurrency_control"]["acquired"] = True
        _probe_beneath_root(root_fd)
        tracker = _WriteTracker()
        report["writes_attempted"] = True
        failure_reason: Optional[str] = None

        try:
            for artifact in artifacts:
                target_path = artifact["target_path"]
                _write_new_file(root_fd, artifact, tracker)
                if write_hook is not None:
                    write_hook("after-write", target_path, target_root_resolved)

            for artifact in tracker.created_files:
                try:
                    _verify_retained_artifact(root_fd, artifact)
                except InstallerInputError as exc:
                    failure_reason = str(exc)
                    break

            if failure_reason is None:
                try:
                    _verify_root_identity(root_fd, target_root_resolved, root_identity)
                except InstallerInputError as exc:
                    failure_reason = str(exc)

            if failure_reason is None:
                readiness = _retained_root_readiness(readiness_script_bytes, root_fd)
                report["readiness"] = readiness
                if readiness["result"] != "READY":
                    failure_reason = "post-write readiness verification did not report READY"
                else:
                    for agent in SUPPORTED_AGENTS:
                        ready = readiness[f"{agent}_ready"]
                        if agent in selected_agents and not ready:
                            failure_reason = f"selected agent {agent!r} is not reported ready after installation"
                            break
                        if agent not in selected_agents and ready:
                            failure_reason = (
                                f"unselected agent {agent!r} is falsely reported ready after installation"
                            )
                            break

            if failure_reason is None:
                expected_paths = sorted(artifact["target_path"] for artifact in artifacts)
                if _retained_root_changed_paths(root_fd) != expected_paths:
                    failure_reason = "changed target paths do not match the planned artifact set exactly"
        except Exception as exc:  # noqa: BLE001 - every ordinary post-write failure rolls back
            if isinstance(exc, InstallerInputError):
                failure_reason = str(exc)
            else:
                failure_reason = f"post-write operation failed ({type(exc).__name__})"

        if failure_reason is None:
            try:
                _verify_root_identity(root_fd, target_root_resolved, root_identity)
            except Exception as exc:  # noqa: BLE001 - final identity failure must roll back
                failure_reason = (
                    str(exc) if isinstance(exc, InstallerInputError)
                    else f"post-write operation failed ({type(exc).__name__})"
                )

        if failure_reason is None:
            report["writes_completed"] = True
            report["result"] = "installed"
            tracker.close_all()
            return report

        report["writes_completed"] = False
        report["rollback_attempted"] = True
        completed, _failures = tracker.rollback(root_fd)
        report["rollback_completed"] = completed
        report["result"] = "rolled-back"
        if not completed:
            raise InstallerRollbackError(
                f"installation failed and rollback could not be completed: {failure_reason}", report
            )
        return report
    finally:
        os.close(root_fd)


# ---------------------------------------------------------------------------
# Windows apply (NtCreateFile beneath a retained root handle)
# ---------------------------------------------------------------------------
#
# Windows has neither `openat2` nor `O_NOFOLLOW_ANY`, and `os.open` there can
# neither open a directory nor take `dir_fd`.  The write surface is ntdll
# `NtCreateFile` with OBJECT_ATTRIBUTES.RootDirectory set to a retained root
# directory HANDLE and ObjectName set to exactly one flat leaf.  Layouts and
# values come from mingw-w64 ntdef.h/winternl.h/winnt.h/winbase.h and phnt,
# with Microsoft Learn for semantics; the sizes were checked with ctypes on
# 64-bit Windows (UNICODE_STRING 16, OBJECT_ATTRIBUTES 48, IO_STATUS_BLOCK 16):
#   UNICODE_STRING {USHORT Length; USHORT MaximumLength; PWCH Buffer}
#   OBJECT_ATTRIBUTES {ULONG Length; HANDLE RootDirectory; PUNICODE_STRING
#     ObjectName; ULONG Attributes; PVOID SecurityDescriptor;
#     PVOID SecurityQualityOfService}
#   IO_STATUS_BLOCK {union {NTSTATUS Status; PVOID Pointer}; ULONG_PTR Information}
#   OBJ_DONT_REPARSE 0x00001000 (ntdef.h `#define OBJ_DONT_REPARSE 0x00001000`)
# Why this matches the Linux RESOLVE_* guarantee for this installer:
#   RESOLVE_BENEATH: every leaf passes `_require_flat_leaf` and the Windows
#     leaf rules in `_require_windows_leaf`, so the name is one component
#     resolved from the retained root handle and cannot leave it.
#   RESOLVE_NO_SYMLINKS: OBJ_DONT_REPARSE makes the open fail with
#     STATUS_REPARSE_POINT_ENCOUNTERED (0xC000050B) when the leaf is a
#     reparse point (symlink, junction, mount point).  Microsoft documents the
#     flag but not its effect on the final component, so the read-only probe
#     checks exactly that on the running kernel before any write, and every
#     opened leaf is also re-checked for FILE_ATTRIBUTE_REPARSE_POINT.
#   RESOLVE_NO_MAGICLINKS: not applicable; magic links are a Linux procfs
#     concept.
# No source states a minimum Windows version for OBJ_DONT_REPARSE; a kernel
# that lacks it returns STATUS_INVALID_PARAMETER, which fails closed and is
# never retried without the flag.  The gate requires Windows 10 1809 (build
# 17763) or later for FileDispositionInfoEx POSIX deletion and FileIdInfo,
# read through ntdll `RtlGetVersion`, which manifest compatibility shims do
# not rewrite.  Only 64-bit processes are supported: the layouts above are
# the 64-bit ones.
_WINDOWS_MIN_BUILD = 17763
_WINDOWS_SUPPORTED_MACHINES = frozenset({"AMD64", "ARM64"})
_OBJ_CASE_INSENSITIVE = 0x00000040
_OBJ_DONT_REPARSE = 0x00001000
_NT_FILE_OPEN = 1
_NT_FILE_CREATE = 2
_NT_FILE_DIRECTORY_FILE = 0x00000001
_NT_FILE_SYNCHRONOUS_IO_NONALERT = 0x00000020
_NT_FILE_NON_DIRECTORY_FILE = 0x00000040
_WIN_DELETE = 0x00010000
_WIN_SYNCHRONIZE = 0x00100000
_WIN_FILE_READ_DATA = 0x00000001
_WIN_FILE_WRITE_DATA = 0x00000002
_WIN_FILE_TRAVERSE = 0x00000020
_WIN_FILE_READ_ATTRIBUTES = 0x00000080
_WIN_FILE_SHARE_READ = 0x00000001
_WIN_FILE_SHARE_WRITE = 0x00000002
_WIN_FILE_SHARE_DELETE = 0x00000004
_WIN_FILE_ATTRIBUTE_DIRECTORY = 0x00000010
_WIN_FILE_ATTRIBUTE_NORMAL = 0x00000080
_WIN_FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
_WIN_OPEN_EXISTING = 3
_WIN_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_WIN_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_WIN_FILE_STANDARD_INFO = 1
_WIN_FILE_ATTRIBUTE_TAG_INFO = 9
_WIN_FILE_ID_INFO = 18
_WIN_FILE_DISPOSITION_INFO_EX = 21
_WIN_FILE_DISPOSITION_FLAG_DELETE = 0x00000001
_WIN_FILE_DISPOSITION_FLAG_POSIX_SEMANTICS = 0x00000002
_WIN_ERROR_HANDLE_EOF = 38
_WIN_FILE_SUPPORTS_POSIX_UNLINK_RENAME = 0x00000400  # winnt.h
_WIN_WAIT_OBJECT_0 = 0x00000000
_WIN_WAIT_ABANDONED = 0x00000080
_STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
_STATUS_OBJECT_NAME_COLLISION = 0xC0000035
_STATUS_OBJECT_PATH_NOT_FOUND = 0xC000003A
_STATUS_INVALID_PARAMETER = 0xC000000D
_STATUS_REPARSE_POINT_ENCOUNTERED = 0xC000050B
# Reserved device names are resolved by Win32 path parsing regardless of
# extension (for example "NUL.md"); ":" would name an alternate data stream.
_WINDOWS_RESERVED_LEAF_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{prefix}{digit}" for prefix in ("COM", "LPT") for digit in "0123456789¹²³"}
)
_WINDOWS_FORBIDDEN_LEAF_CHARACTERS = frozenset('<>:"|?*')
# Every Windows 10 and 11 installation has this compatibility junction at the
# root of the system drive, so opening it with OBJ_DONT_REPARSE must fail with
# STATUS_REPARSE_POINT_ENCOUNTERED on a kernel that honors the flag for a
# final component, and succeed (by following it) on one that does not.
_WINDOWS_KNOWN_JUNCTION = "Documents and Settings"


class _UnicodeString(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_uint16), ("MaximumLength", ctypes.c_uint16), ("Buffer", ctypes.c_void_p)]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [
        ("Length", ctypes.c_uint32), ("RootDirectory", ctypes.c_void_p), ("ObjectName", ctypes.c_void_p),
        ("Attributes", ctypes.c_uint32), ("SecurityDescriptor", ctypes.c_void_p),
        ("SecurityQualityOfService", ctypes.c_void_p),
    ]


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]


class _FileIdInfo(ctypes.Structure):
    _fields_ = [("VolumeSerialNumber", ctypes.c_uint64), ("FileId", ctypes.c_ubyte * 16)]


class _FileStandardInfo(ctypes.Structure):
    _fields_ = [
        ("AllocationSize", ctypes.c_int64), ("EndOfFile", ctypes.c_int64), ("NumberOfLinks", ctypes.c_uint32),
        ("DeletePending", ctypes.c_ubyte), ("Directory", ctypes.c_ubyte),
    ]


class _FileAttributeTagInfo(ctypes.Structure):
    _fields_ = [("FileAttributes", ctypes.c_uint32), ("ReparseTag", ctypes.c_uint32)]


class _FileDispositionInfoEx(ctypes.Structure):
    _fields_ = [("Flags", ctypes.c_uint32)]


class _Overlapped(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t), ("Offset", ctypes.c_uint32),
        ("OffsetHigh", ctypes.c_uint32), ("hEvent", ctypes.c_void_p),
    ]


class _RtlOsVersionInfo(ctypes.Structure):
    _fields_ = [
        ("dwOSVersionInfoSize", ctypes.c_uint32), ("dwMajorVersion", ctypes.c_uint32),
        ("dwMinorVersion", ctypes.c_uint32), ("dwBuildNumber", ctypes.c_uint32),
        ("dwPlatformId", ctypes.c_uint32), ("szCSDVersion", ctypes.c_uint16 * 128),
    ]


_WIN_API_CACHE: Dict[str, object] = {}


def _win_api() -> Dict[str, object]:
    """Load and type the ntdll/kernel32 entry points once (Windows only)."""
    if _WIN_API_CACHE:
        return _WIN_API_CACHE
    ntdll = ctypes.WinDLL("ntdll")  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    handle, u32, ptr = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p
    signatures = {
        (ntdll, "NtCreateFile"): ([ctypes.POINTER(handle), u32, ctypes.POINTER(_ObjectAttributes),
                                   ctypes.POINTER(_IoStatusBlock), ptr, u32, u32, u32, u32, ptr, u32], ctypes.c_int32),
        (ntdll, "RtlNtStatusToDosError"): ([ctypes.c_int32], u32),
        (ntdll, "RtlGetVersion"): ([ctypes.POINTER(_RtlOsVersionInfo)], ctypes.c_int32),
        (kernel32, "CreateFileW"): ([ctypes.c_wchar_p, u32, u32, ptr, u32, u32, handle], handle),
        (kernel32, "CloseHandle"): ([handle], ctypes.c_int),
        (kernel32, "GetFileInformationByHandleEx"): ([handle, u32, ptr, u32], ctypes.c_int),
        (kernel32, "SetFileInformationByHandle"): ([handle, u32, ptr, u32], ctypes.c_int),
        (kernel32, "GetFinalPathNameByHandleW"): ([handle, ctypes.c_wchar_p, u32, u32], u32),
        (kernel32, "GetSystemWindowsDirectoryW"): ([ctypes.c_wchar_p, u32], u32),
        (kernel32, "GetFileAttributesW"): ([ctypes.c_wchar_p], u32),
        (kernel32, "GetVolumeInformationByHandleW"): ([handle, ctypes.c_wchar_p, u32, ctypes.POINTER(u32),
                                                       ctypes.POINTER(u32), ctypes.POINTER(u32), ctypes.c_wchar_p, u32],
                                                      ctypes.c_int),
        (kernel32, "WriteFile"): ([handle, ptr, u32, ctypes.POINTER(u32), ptr], ctypes.c_int),
        (kernel32, "ReadFile"): ([handle, ptr, u32, ctypes.POINTER(u32), ctypes.POINTER(_Overlapped)], ctypes.c_int),
        (kernel32, "FlushFileBuffers"): ([handle], ctypes.c_int),
        (kernel32, "CreateMutexW"): ([ptr, ctypes.c_int, ctypes.c_wchar_p], handle),
        (kernel32, "WaitForSingleObject"): ([handle, u32], u32),
        (kernel32, "ReleaseMutex"): ([handle], ctypes.c_int),
    }
    for (library, name), (argtypes, restype) in signatures.items():
        function = getattr(library, name)
        function.argtypes = argtypes
        function.restype = restype
        _WIN_API_CACHE[name] = function
    return _WIN_API_CACHE


def _windows_build() -> Optional[int]:
    """The Windows 10+ build number from RtlGetVersion, or None."""
    if sys.platform != "win32":
        return None
    info = _RtlOsVersionInfo()
    info.dwOSVersionInfoSize = ctypes.sizeof(info)
    if _win_api()["RtlGetVersion"](ctypes.byref(info)) != 0 or info.dwMajorVersion != 10:
        return None
    return int(info.dwBuildNumber)


def _windows_platform_build() -> Optional[int]:
    """The build number when this host is a supported Windows, else None."""
    if sys.platform != "win32" or platform.machine().upper() not in _WINDOWS_SUPPORTED_MACHINES:
        return None
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        return None
    build = _windows_build()
    if build is None or build < _WINDOWS_MIN_BUILD:
        return None
    return build


def _require_ntcreatefile_platform() -> int:
    build = _windows_platform_build()
    if build is None:
        raise InstallerInputError(
            "apply requires 64-bit Windows 10 1809 (build 17763) or later on AMD64 or ARM64 with "
            "NtCreateFile OBJ_DONT_REPARSE; refusing an unsafe fallback"
        )
    return build


def _require_windows_leaf(leaf: str) -> None:
    _require_flat_leaf(leaf)
    stem = leaf.split(".", 1)[0].rstrip(" ").upper()
    if (
        leaf == "."
        or any(char in _WINDOWS_FORBIDDEN_LEAF_CHARACTERS or ord(char) < 0x20 for char in leaf)
        or leaf.endswith((".", " "))
        or stem in _WINDOWS_RESERVED_LEAF_STEMS
    ):
        raise InstallerInputError("artifact operation requires an approved flat target leaf")


def _win_close(handle: int) -> None:
    _win_api()["CloseHandle"](handle)


def _win_ntstatus_error(status: int, leaf: str) -> Exception:
    if status == _STATUS_OBJECT_NAME_COLLISION:
        return FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), leaf)
    if status in (_STATUS_OBJECT_NAME_NOT_FOUND, _STATUS_OBJECT_PATH_NOT_FOUND):
        return FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), leaf)
    if status == _STATUS_REPARSE_POINT_ENCOUNTERED:
        return OSError(errno.ELOOP, "reparse point encountered", leaf)
    if status == _STATUS_INVALID_PARAMETER:
        return InstallerInputError("Windows OBJ_DONT_REPARSE capability is unavailable; refusing an unsafe fallback")
    dos_error = _win_api()["RtlNtStatusToDosError"](ctypes.c_int32(status).value)
    return OSError(0, f"NTSTATUS 0x{status:08X}", leaf, dos_error)


def _nt_create_file(root_handle: int, name: str, access: int, share: int, disposition: int, options: int) -> Tuple[int, int]:
    """One NtCreateFile call relative to `root_handle`; returns (status, handle)."""
    encoded_name = name.encode("utf-16-le")
    name_buffer = ctypes.create_string_buffer(encoded_name, len(encoded_name) + 2)
    unicode_name = _UnicodeString(len(encoded_name), len(encoded_name), ctypes.cast(name_buffer, ctypes.c_void_p))
    attributes = _ObjectAttributes(
        ctypes.sizeof(_ObjectAttributes), root_handle, ctypes.cast(ctypes.byref(unicode_name), ctypes.c_void_p),
        _OBJ_CASE_INSENSITIVE | _OBJ_DONT_REPARSE, None, None,
    )
    io_status = _IoStatusBlock()
    handle = ctypes.c_void_p()
    status = _win_api()["NtCreateFile"](
        ctypes.byref(handle), access | _WIN_SYNCHRONIZE | _WIN_FILE_READ_ATTRIBUTES, ctypes.byref(attributes),
        ctypes.byref(io_status), None, _WIN_FILE_ATTRIBUTE_NORMAL, share, disposition,
        options | _NT_FILE_SYNCHRONOUS_IO_NONALERT, None, 0,
    )
    status &= 0xFFFFFFFF
    if status != 0 and handle.value:
        # A non-zero success or warning status is still refused; its handle is not kept.
        _win_close(int(handle.value))
        return status, 0
    return status, int(handle.value or 0)


def _win_query(handle: int, information_class: int, structure: ctypes.Structure) -> ctypes.Structure:
    if not _win_api()["GetFileInformationByHandleEx"](handle, information_class, ctypes.byref(structure), ctypes.sizeof(structure)):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
    return structure


def _win_file_identity(handle: int) -> Tuple[int, bytes]:
    info = _win_query(handle, _WIN_FILE_ID_INFO, _FileIdInfo())
    return int(info.VolumeSerialNumber), bytes(info.FileId)


def _win_standard_info(handle: int) -> _FileStandardInfo:
    return _win_query(handle, _WIN_FILE_STANDARD_INFO, _FileStandardInfo())  # type: ignore[return-value]


def _win_is_reparse_or_directory(handle: int) -> bool:
    tag = _win_query(handle, _WIN_FILE_ATTRIBUTE_TAG_INFO, _FileAttributeTagInfo())
    return bool(tag.FileAttributes & (_WIN_FILE_ATTRIBUTE_REPARSE_POINT | _WIN_FILE_ATTRIBUTE_DIRECTORY))


def _open_ntcreatefile(root_handle: int, leaf: str, access: int, share: int, disposition: int) -> int:
    """Open a flat leaf beneath the retained root on Windows; the counterpart of `_openat2`."""
    _require_ntcreatefile_platform()
    _require_windows_leaf(leaf)
    status, handle = _nt_create_file(root_handle, leaf, access, share, disposition, _NT_FILE_NON_DIRECTORY_FILE)
    if status != 0:
        raise _win_ntstatus_error(status, leaf)
    try:
        unsafe = _win_is_reparse_or_directory(handle)
    except OSError:
        _win_close(handle)
        raise
    if unsafe:
        _win_close(handle)
        raise OSError(errno.ELOOP, "reparse point or directory at an artifact leaf", leaf)
    return handle


def _win_open_root_directory(target_root_resolved: pathlib.Path) -> int:
    """Open the target root as a directory HANDLE that denies rename and delete."""
    handle = _win_api()["CreateFileW"](
        str(target_root_resolved), _WIN_FILE_READ_DATA | _WIN_FILE_TRAVERSE | _WIN_FILE_READ_ATTRIBUTES | _WIN_SYNCHRONIZE,
        _WIN_FILE_SHARE_READ | _WIN_FILE_SHARE_WRITE, None, _WIN_OPEN_EXISTING,
        _WIN_FILE_FLAG_BACKUP_SEMANTICS | _WIN_FILE_FLAG_OPEN_REPARSE_POINT, None,
    )
    if handle is None or handle == ctypes.c_void_p(-1).value:
        error = ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
        raise InstallerInputError(f"--target-root could not be opened as a directory descriptor: {error.strerror}")
    try:
        tag = _win_query(handle, _WIN_FILE_ATTRIBUTE_TAG_INFO, _FileAttributeTagInfo())
    except OSError as exc:
        _win_close(handle)
        raise InstallerInputError(f"--target-root could not be inspected: {exc.strerror}") from exc
    if not tag.FileAttributes & _WIN_FILE_ATTRIBUTE_DIRECTORY or tag.FileAttributes & _WIN_FILE_ATTRIBUTE_REPARSE_POINT:
        _win_close(handle)
        raise InstallerInputError("--target-root must be a real directory, not a reparse point")
    return handle


def _win_volume_flags(handle: int) -> int:
    flags = ctypes.c_uint32()
    if not _win_api()["GetVolumeInformationByHandleW"](handle, None, 0, None, None, ctypes.byref(flags), None, 0):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
    return int(flags.value)


def _probe_ntcreatefile(root_handle: int) -> None:
    """Read-only capability probe performed before writes begin (Windows).

    The target root's own volume must support file IDs and POSIX-semantics
    deletion (NTFS does; FAT and exFAT do not), so a rollback can never be
    impossible by construction; the kernel's OBJ_DONT_REPARSE behavior is
    then checked on the system drive's known junction.
    """
    _require_ntcreatefile_platform()
    try:
        _win_file_identity(root_handle)
        volume_flags = _win_volume_flags(root_handle)
    except OSError as exc:
        raise InstallerInputError(f"NtCreateFile capability probe failed: {exc.strerror}") from exc
    if not volume_flags & _WIN_FILE_SUPPORTS_POSIX_UNLINK_RENAME:
        raise InstallerInputError(
            "the target root's volume does not support POSIX-semantics deletion; refusing an unsafe fallback"
        )
    api = _win_api()
    buffer = ctypes.create_unicode_buffer(260)
    length = api["GetSystemWindowsDirectoryW"](buffer, len(buffer))
    if not length or length >= len(buffer) or len(buffer.value) < 3 or buffer.value[1:3] != ":\\":
        raise InstallerInputError("NtCreateFile capability probe could not locate the system drive")
    system_root = pathlib.Path(buffer.value[:3])
    attributes = api["GetFileAttributesW"](str(system_root / _WINDOWS_KNOWN_JUNCTION))
    if attributes == 0xFFFFFFFF or not attributes & _WIN_FILE_ATTRIBUTE_REPARSE_POINT:
        raise InstallerInputError(
            f"NtCreateFile capability probe needs {system_root / _WINDOWS_KNOWN_JUNCTION} to be a junction; "
            "refusing an unsafe fallback"
        )
    drive_handle = _win_open_directory_for_probe(system_root)
    try:
        status, followed = _nt_create_file(
            drive_handle, _WINDOWS_KNOWN_JUNCTION, 0, _WIN_FILE_SHARE_READ | _WIN_FILE_SHARE_WRITE | _WIN_FILE_SHARE_DELETE,
            _NT_FILE_OPEN, _NT_FILE_DIRECTORY_FILE,
        )
    finally:
        _win_close(drive_handle)
    if status == _STATUS_REPARSE_POINT_ENCOUNTERED:
        return
    if status == 0:
        _win_close(followed)
        raise InstallerInputError("the kernel did not honor OBJ_DONT_REPARSE; refusing an unsafe fallback")
    if status == _STATUS_INVALID_PARAMETER:
        raise InstallerInputError("Windows OBJ_DONT_REPARSE capability is unavailable; refusing an unsafe fallback")
    raise InstallerInputError(f"NtCreateFile capability probe failed: NTSTATUS 0x{status:08X}")


def _win_open_directory_for_probe(path: pathlib.Path) -> int:
    handle = _win_api()["CreateFileW"](
        str(path), _WIN_FILE_TRAVERSE | _WIN_FILE_READ_ATTRIBUTES | _WIN_SYNCHRONIZE,
        _WIN_FILE_SHARE_READ | _WIN_FILE_SHARE_WRITE | _WIN_FILE_SHARE_DELETE, None, _WIN_OPEN_EXISTING,
        _WIN_FILE_FLAG_BACKUP_SEMANTICS, None,
    )
    if handle is None or handle == ctypes.c_void_p(-1).value:
        error = ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
        raise InstallerInputError(f"NtCreateFile capability probe failed: {error.strerror}")
    return handle


def _win_final_path(handle: int) -> pathlib.Path:
    """The path the retained handle names now; the counterpart of /proc/self/fd."""
    api = _win_api()
    required = api["GetFinalPathNameByHandleW"](handle, None, 0, 0)
    if not required:
        raise InstallerInputError("the retained target root path could not be resolved")
    buffer = ctypes.create_unicode_buffer(required)
    written = api["GetFinalPathNameByHandleW"](handle, buffer, required, 0)
    if not written or written >= required:
        raise InstallerInputError("the retained target root path could not be resolved")
    path = buffer.value
    if path.startswith("\\\\?\\UNC\\"):
        path = "\\\\" + path[len("\\\\?\\UNC\\"):]
    elif path.startswith("\\\\?\\"):
        path = path[len("\\\\?\\"):]
    return pathlib.Path(path)


def _win_write_all(handle: int, payload: bytes) -> None:
    api = _win_api()
    offset = 0
    while offset < len(payload):
        chunk = payload[offset:offset + (1 << 20)]
        written = ctypes.c_uint32()
        if not api["WriteFile"](handle, chunk, len(chunk), ctypes.byref(written), None) or written.value == 0:
            raise InstallerInputError(f"could not write installer artifact: {ctypes.WinError(ctypes.get_last_error()).strerror}")  # type: ignore[attr-defined]
        offset += written.value
    if not api["FlushFileBuffers"](handle):
        raise InstallerInputError(f"could not synchronize installer artifact: {ctypes.WinError(ctypes.get_last_error()).strerror}")  # type: ignore[attr-defined]


def _win_digest(handle: int) -> str:
    """SHA-256 of the file behind `handle`, read at explicit offsets (pread)."""
    api = _win_api()
    digest = hashlib.sha256()
    offset = 0
    buffer = ctypes.create_string_buffer(65536)
    while True:
        overlapped = _Overlapped(0, 0, offset & 0xFFFFFFFF, offset >> 32, None)
        read = ctypes.c_uint32()
        if not api["ReadFile"](handle, buffer, len(buffer), ctypes.byref(read), ctypes.byref(overlapped)):
            error = ctypes.get_last_error()
            if error == _WIN_ERROR_HANDLE_EOF:
                return digest.hexdigest()
            raise InstallerInputError(f"could not verify retained installer artifact: {ctypes.WinError(error).strerror}")  # type: ignore[attr-defined]
        if read.value == 0:
            return digest.hexdigest()
        digest.update(buffer.raw[:read.value])
        offset += read.value


def _win_acquire_root_lock(root_identity: Tuple[int, bytes]) -> Optional[int]:
    """Cooperative, non-blocking named-mutex lock keyed on the root's file ID.

    The counterpart of the POSIX `flock` on the retained root: every
    installer process on this machine derives the same name for the same
    directory. It is advisory, like `flock`. Returns the owned mutex handle,
    or None when it is held elsewhere or cannot be created.
    """
    api = _win_api()
    volume, file_id = root_identity
    mutex = api["CreateMutexW"](None, False, f"Global\\ai-development-harness-target-root-{volume:016x}-{file_id.hex()}")
    if not mutex:
        return None
    if api["WaitForSingleObject"](mutex, 0) in (_WIN_WAIT_OBJECT_0, _WIN_WAIT_ABANDONED):
        return mutex
    _win_close(mutex)
    return None


def _win_release_root_lock(mutex: int) -> None:
    api = _win_api()
    api["ReleaseMutex"](mutex)
    _win_close(mutex)


class _WindowsRetainedArtifact:
    __slots__ = ("leaf", "handle", "sha256", "identity")

    def __init__(self, leaf: str, handle: int, sha256: str) -> None:
        self.leaf = leaf
        self.handle = handle
        self.sha256 = sha256
        self.identity: Optional[Tuple[int, bytes]] = None


class _WindowsWriteTracker:
    """Own every created artifact HANDLE until success or rollback."""

    def __init__(self) -> None:
        self.created_files: List[_WindowsRetainedArtifact] = []

    def close_all(self) -> None:
        for artifact in self.created_files:
            if artifact.handle:
                try:
                    _win_close(artifact.handle)
                finally:
                    artifact.handle = 0

    def rollback(self, root_handle: int) -> Tuple[bool, List[str]]:
        """Delete only names still bound to the retained files.

        Each name is reopened beneath the retained root with OBJ_DONT_REPARSE,
        its file ID is compared with the retained handle's, and deletion is
        requested on that same verified handle with POSIX semantics, so the
        name that is removed is exactly the file that was checked.
        """
        failures: List[str] = []
        try:
            for artifact in reversed(self.created_files):
                check = 0
                try:
                    check = _open_ntcreatefile(
                        root_handle, artifact.leaf, _WIN_DELETE,
                        _WIN_FILE_SHARE_READ | _WIN_FILE_SHARE_WRITE | _WIN_FILE_SHARE_DELETE, _NT_FILE_OPEN,
                    )
                    if artifact.identity is None or _win_file_identity(check) != artifact.identity:
                        failures.append("rollback found a missing, replaced, or unsafe expected artifact")
                        break
                    disposition = _FileDispositionInfoEx(
                        _WIN_FILE_DISPOSITION_FLAG_DELETE | _WIN_FILE_DISPOSITION_FLAG_POSIX_SEMANTICS
                    )
                    if not _win_api()["SetFileInformationByHandle"](
                        check, _WIN_FILE_DISPOSITION_INFO_EX, ctypes.byref(disposition), ctypes.sizeof(disposition),
                    ):
                        failures.append("rollback could not safely remove an expected installer artifact")
                        break
                    _win_close(check)
                    check = 0
                    if _win_standard_info(artifact.handle).NumberOfLinks != 0:
                        failures.append("rollback detected remaining links to an installer-created artifact")
                        break
                except Exception:  # noqa: BLE001 - rollback must fail closed without handle leaks
                    failures.append("rollback could not safely remove an expected installer artifact")
                    break
                finally:
                    if check:
                        _win_close(check)
        finally:
            self.close_all()
        return (not failures), failures


def _win_write_new_file(root_handle: int, artifact: dict, tracker: _WindowsWriteTracker) -> None:
    leaf = artifact["target_path"]
    try:
        handle = _open_ntcreatefile(
            root_handle, leaf, _WIN_FILE_READ_DATA | _WIN_FILE_WRITE_DATA,
            _WIN_FILE_SHARE_READ | _WIN_FILE_SHARE_DELETE, _NT_FILE_CREATE,
        )
    except FileExistsError as exc:
        raise InstallerInputError(f"{leaf} already exists and is never overwritten") from exc
    except OSError as exc:
        raise InstallerInputError(f"could not create approved artifact: {exc.strerror}") from exc
    retained = _WindowsRetainedArtifact(leaf, handle, artifact["sha256"])
    tracker.created_files.append(retained)
    retained.identity = _win_file_identity(handle)
    _win_write_all(handle, artifact["content"])


def _win_verify_retained_artifact(root_handle: int, artifact: _WindowsRetainedArtifact) -> None:
    if _win_digest(artifact.handle) != artifact.sha256:
        raise InstallerInputError("a retained artifact does not match its planned content digest")
    try:
        reopened = _open_ntcreatefile(
            root_handle, artifact.leaf, 0, _WIN_FILE_SHARE_READ | _WIN_FILE_SHARE_WRITE | _WIN_FILE_SHARE_DELETE,
            _NT_FILE_OPEN,
        )
    except OSError as exc:
        raise InstallerInputError("an expected artifact could not be safely reopened") from exc
    try:
        if _win_file_identity(reopened) != artifact.identity:
            raise InstallerInputError("an expected artifact was replaced or is not a regular file")
        if _win_standard_info(reopened).NumberOfLinks != 1:
            raise InstallerInputError("an expected artifact has an unexpected hard link")
    finally:
        _win_close(reopened)


def _win_verify_root_identity(root_handle: int, target_root_resolved: pathlib.Path, root_identity: Tuple[int, bytes]) -> None:
    if _win_file_identity(root_handle) != root_identity:
        raise InstallerInputError("retained target-root descriptor identity drifted")
    try:
        current = _win_open_root_directory(target_root_resolved)
    except InstallerInputError as exc:
        raise InstallerInputError("target-root pathname identity drifted") from exc
    try:
        if _win_file_identity(current) != root_identity:
            raise InstallerInputError("target-root pathname identity drifted")
    finally:
        _win_close(current)


def _is_rooted_windows_path(entry: str) -> bool:
    """True for `C:\\dir` or `\\\\server\\share\\dir`, never for `dir`, `.`, `\\dir`, or `C:dir`."""
    drive, rest = ntpath.splitdrive(entry)
    return bool(drive) and rest.startswith(("\\", "/"))


def _harden_windows_executable_lookup() -> None:
    """Keep `git`, run by name, from resolving into the target on Windows.

    CreateProcess searches the parent's current directory before PATH unless
    NoDefaultCurrentDirectoryInExePath exists in the parent's environment,
    and treats empty, ".", and relative PATH entries as relative to that
    directory. The installer is commonly run from inside the target
    (`--target-root .`), so both are closed for the whole Windows run: the
    variable is set, PATH keeps only absolute entries, and a `git.exe` must
    exist in one of them.
    """
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    entries = [entry for entry in os.environ.get("PATH", "").split(os.pathsep) if _is_rooted_windows_path(entry)]
    os.environ["PATH"] = os.pathsep.join(entries)
    if not any(os.path.isfile(os.path.join(entry, "git.exe")) for entry in entries):
        raise InstallerInputError("git.exe was not found in any absolute PATH entry; refusing an unsafe fallback")


def _apply_installation_windows(
    readiness_script_bytes: bytes,
    target_root: pathlib.Path,
    target_root_resolved: pathlib.Path,
    artifacts: Sequence[dict],
    selected_agents: Sequence[str],
    report: dict,
    write_hook=None,
) -> dict:
    """`apply_installation` for Windows, with retained HANDLEs instead of fds.

    The sequence, report fields, and failure handling mirror the POSIX
    function step for step. The retained root handle denies rename and
    delete, so the path `GetFinalPathNameByHandleW` returns keeps naming it
    for readiness and Git inspection without changing the working directory.
    """
    root_handle = _win_open_root_directory(target_root_resolved)
    mutex: Optional[int] = None
    try:
        try:
            root_identity = _win_file_identity(root_handle)
        except OSError as exc:
            raise InstallerInputError(f"--target-root identity could not be read: {exc.strerror}") from exc
        mutex = _win_acquire_root_lock(root_identity)
        if mutex is None:
            report["conflicts"] = [_conflict(
                "target-root-concurrency-conflict", "target-root",
                "the cooperative exclusive target-root lock could not be acquired",
            )]
            report["blocked"] = True
            report["result"] = "blocked"
            return report
        report["concurrency_control"]["acquired"] = True
        _probe_ntcreatefile(root_handle)
        tracker = _WindowsWriteTracker()
        report["writes_attempted"] = True
        failure_reason: Optional[str] = None

        try:
            for artifact in artifacts:
                target_path = artifact["target_path"]
                _win_write_new_file(root_handle, artifact, tracker)
                if write_hook is not None:
                    write_hook("after-write", target_path, target_root_resolved)

            for artifact in tracker.created_files:
                try:
                    _win_verify_retained_artifact(root_handle, artifact)
                except InstallerInputError as exc:
                    failure_reason = str(exc)
                    break

            if failure_reason is None:
                try:
                    _win_verify_root_identity(root_handle, target_root_resolved, root_identity)
                except InstallerInputError as exc:
                    failure_reason = str(exc)

            if failure_reason is None:
                readiness = _retained_root_readiness(readiness_script_bytes, root_handle)
                report["readiness"] = readiness
                if readiness["result"] != "READY":
                    failure_reason = "post-write readiness verification did not report READY"
                else:
                    for agent in SUPPORTED_AGENTS:
                        ready = readiness[f"{agent}_ready"]
                        if agent in selected_agents and not ready:
                            failure_reason = f"selected agent {agent!r} is not reported ready after installation"
                            break
                        if agent not in selected_agents and ready:
                            failure_reason = (
                                f"unselected agent {agent!r} is falsely reported ready after installation"
                            )
                            break

            if failure_reason is None:
                expected_paths = sorted(artifact["target_path"] for artifact in artifacts)
                if _retained_root_changed_paths(root_handle) != expected_paths:
                    failure_reason = "changed target paths do not match the planned artifact set exactly"
        except Exception as exc:  # noqa: BLE001 - every ordinary post-write failure rolls back
            if isinstance(exc, InstallerInputError):
                failure_reason = str(exc)
            else:
                failure_reason = f"post-write operation failed ({type(exc).__name__})"

        if failure_reason is None:
            try:
                _win_verify_root_identity(root_handle, target_root_resolved, root_identity)
            except Exception as exc:  # noqa: BLE001 - final identity failure must roll back
                failure_reason = (
                    str(exc) if isinstance(exc, InstallerInputError)
                    else f"post-write operation failed ({type(exc).__name__})"
                )

        if failure_reason is None:
            report["writes_completed"] = True
            report["result"] = "installed"
            tracker.close_all()
            return report

        report["writes_completed"] = False
        report["rollback_attempted"] = True
        completed, _failures = tracker.rollback(root_handle)
        report["rollback_completed"] = completed
        report["result"] = "rolled-back"
        if not completed:
            raise InstallerRollbackError(
                f"installation failed and rollback could not be completed: {failure_reason}", report
            )
        return report
    finally:
        if mutex is not None:
            _win_release_root_lock(mutex)
        _win_close(root_handle)


def _check_apply_platform_windows(target_root: pathlib.Path) -> dict:
    """`check_apply_platform` for Windows: the same keys plus two Windows-only ones."""
    result = {
        "mode": APPLY_PLATFORM_CHECK_MODE,
        "apply_platform_supported": False,
        "sys_platform": sys.platform,
        "machine": platform.machine(),
        "openat2_syscall_number": None,
        "capability_probe": "not-run",
        "reason": None,
        "windows_build": _windows_build(),
        "obj_dont_reparse_flag": _OBJ_DONT_REPARSE if _windows_platform_build() is not None else None,
    }
    try:
        _require_ntcreatefile_platform()
    except InstallerInputError as exc:
        result["reason"] = str(exc)
        return result
    root_handle = _win_open_root_directory(target_root.resolve())
    try:
        _probe_ntcreatefile(root_handle)
    except InstallerInputError as exc:
        result["capability_probe"] = "failed"
        result["reason"] = str(exc)
        return result
    finally:
        _win_close(root_handle)
    result["capability_probe"] = "passed"
    result["apply_platform_supported"] = True
    return result


# ---------------------------------------------------------------------------
# Report assembly
# ---------------------------------------------------------------------------


def build_report(bound_request: dict, source_digests: Dict[str, str], artifacts: Sequence[dict], apply_mode: bool) -> dict:
    return {
        "$schema": REPORT_SCHEMA_REF,
        "schema_version": SCHEMA_VERSION,
        "mode": REPORT_MODE,
        "operation": "apply" if apply_mode else "dry-run",
        "dry_run": not apply_mode,
        "installation_scope": INSTALLATION_SCOPE,
        "source": dict(source_digests),
        "harness_source": bound_request["harness_source"],
        "target_project": bound_request["target_project"],
        "target_task_branch": bound_request["target_task_branch"],
        "expected_target_base_commit": bound_request["expected_target_base_commit"],
        "project_local_authority_path": bound_request["project_local_authority_path"],
        "selected_agents": list(bound_request["selected_agents"]),
        "planned_artifacts": [
            {"role": artifact["role"], "target_path": artifact["target_path"], "sha256": artifact["sha256"]}
            for artifact in artifacts
        ],
        "conflicts": [],
        "blocked": False,
        "concurrency_control": {
            "mode": "advisory-exclusive-target-root",
            "required": True,
            "acquired": False,
        },
        "readiness": None,
        "writes_attempted": False,
        "writes_completed": False,
        "rollback_attempted": False,
        "rollback_completed": False,
        "result": "planned",
        "ownership": {"installed_files_owner": "target-project", "configuration_owner": "target-project"},
        "deployment_performed": False,
        "target_git_commit_performed": False,
        "target_git_push_performed": False,
        "target_pull_request_created": False,
        "automatic_upgrade_performed": False,
    }


def generate_installation(
    harness_root: pathlib.Path,
    target_root: pathlib.Path,
    adaptation_plan_path: pathlib.Path,
    bootstrap_plan_path: pathlib.Path,
    pilot_evaluation_path: pathlib.Path,
    installation_request_path: pathlib.Path,
    apply_mode: bool = False,
    write_hook=None,
) -> dict:
    """Validate everything, then dry-run or apply. Returns the report.

    Follows a fail-closed bootstrap sequence, because the installation
    request itself carries the pinned harness provenance needed to verify
    the schema sources that validate it:

    1. strict JSON parsing of all four documents (duplicate-key rejection);
    2. minimal shape checking of the request's harness provenance only —
       just enough to know which commit to pin against;
    3. verification of the harness Git identity and exact pinned commit;
    4. byte-for-byte verification of every installer-consumed source
       against that pinned commit (templates, the readiness script and
       schema, and all four input-document schemas);
    5. loading the real schema documents from those verified bytes;
    6. complete schema validation of all four input documents against
       those pinned schemas — never trusting a document's own `$schema`
       string as proof that it is valid;
    7. the existing semantic and cross-document validation, including the
       canonical target base commit rule.
    """
    if sys.platform == "win32":
        _harden_windows_executable_lookup()
    adaptation_data = load_strict_json(adaptation_plan_path)
    bootstrap_data = load_strict_json(bootstrap_plan_path)
    pilot_data = load_strict_json(pilot_evaluation_path)
    request_data = load_strict_json(installation_request_path)

    adaptation_digest = sha256_hex(canonical_json_bytes(adaptation_data))
    bootstrap_digest = sha256_hex(canonical_json_bytes(bootstrap_data))
    pilot_digest = sha256_hex(canonical_json_bytes(pilot_data))
    request_digest = sha256_hex(canonical_json_bytes(request_data))

    try:
        harness_root_resolved = harness_root.resolve()
        target_root_resolved = target_root.resolve()
    except OSError as exc:
        raise InstallerInputError(f"could not resolve a supplied root: {exc}") from exc
    if not harness_root_resolved.is_dir():
        raise InstallerInputError("--harness-root must be an existing directory")
    if not target_root_resolved.is_dir():
        raise InstallerInputError("--target-root must be an existing directory")
    if harness_root_resolved == target_root_resolved:
        raise InstallerInputError("--harness-root and --target-root must not be the same directory")
    if harness_root_resolved in target_root_resolved.parents or target_root_resolved in harness_root_resolved.parents:
        raise InstallerInputError("--harness-root and --target-root must not overlap")

    minimal_harness_source = _minimal_harness_source_shape(request_data)
    _verified_head, verified_bytes = verify_harness_provenance_and_load_sources(
        harness_root_resolved, minimal_harness_source
    )

    adaptation_schema = load_strict_json_bytes(
        verified_bytes[ADAPTATION_SCHEMA_PATH_ON_DISK], ADAPTATION_SCHEMA_PATH_ON_DISK
    )
    bootstrap_schema = load_strict_json_bytes(
        verified_bytes[BOOTSTRAP_SCHEMA_PATH_ON_DISK], BOOTSTRAP_SCHEMA_PATH_ON_DISK
    )
    pilot_schema = load_strict_json_bytes(
        verified_bytes[PILOT_EVALUATION_SCHEMA_PATH_ON_DISK], PILOT_EVALUATION_SCHEMA_PATH_ON_DISK
    )
    request_schema = load_strict_json_bytes(
        verified_bytes[REQUEST_SCHEMA_PATH_ON_DISK], REQUEST_SCHEMA_PATH_ON_DISK
    )

    validate_against_schema("adaptation-plan", adaptation_data, adaptation_schema)
    validate_against_schema("bootstrap-plan", bootstrap_data, bootstrap_schema)
    validate_against_schema("pilot-evaluation", pilot_data, pilot_schema)
    validate_against_schema("installation-request", request_data, request_schema)

    adaptation = validate_adaptation_plan("adaptation-plan", adaptation_data)
    bootstrap = validate_bootstrap_plan("bootstrap-plan", bootstrap_data, adaptation_digest)
    pilot = validate_pilot_evaluation("pilot-evaluation", pilot_data, bootstrap_digest)
    bound_request = validate_installation_request("installation-request", request_data)

    identity_keys = ("repository", "default_branch", "project_kind", "observed_commit")
    _require_identical_mapping(
        "bootstrap-plan.target_project", bootstrap["target_project"],
        "adaptation-plan.target_project", adaptation["target_project"], identity_keys,
    )
    _require_identical_mapping(
        "pilot-evaluation.target_project", pilot["target_project"],
        "adaptation-plan.target_project", adaptation["target_project"], identity_keys,
    )
    _require_identical_mapping(
        "installation-request.target_project", bound_request["target_project"],
        "adaptation-plan.target_project", adaptation["target_project"],
        ("repository", "default_branch", "project_kind"),
    )
    _require_identical_mapping(
        "bootstrap-plan.harness_source", bootstrap["harness_source"],
        "adaptation-plan.harness_source", adaptation["harness_source"], ("repository", "version", "commit"),
    )
    _require_identical_mapping(
        "installation-request.harness_source", bound_request["harness_source"],
        "adaptation-plan.harness_source", adaptation["harness_source"], ("repository", "version", "commit"),
    )

    # Canonical target base commit: `expected_target_base_commit` is the
    # request's only commit field (see `_require_request_target_project`),
    # so it cannot itself diverge from a same-request `observed_commit` —
    # that duplication is structurally impossible. It must still agree with
    # every upstream layer's own `observed_commit`, and with the actual
    # target `HEAD` (checked separately in `verify_target_preconditions`).
    for source_label, source_commit in (
        ("adaptation-plan.target_project.observed_commit", adaptation["target_project"]["observed_commit"]),
        ("bootstrap-plan.target_project.observed_commit", bootstrap["target_project"]["observed_commit"]),
        ("pilot-evaluation.target_project.observed_commit", pilot["target_project"]["observed_commit"]),
    ):
        if bound_request["expected_target_base_commit"] != source_commit:
            raise InstallerInputError(
                f"installation-request.expected_target_base_commit must equal {source_label}"
            )

    if bound_request["source"]["adaptation_plan_sha256"] != adaptation_digest:
        raise InstallerInputError(
            "installation-request.source.adaptation_plan_sha256 does not match the supplied adaptation plan"
        )
    if bound_request["source"]["bootstrap_adoption_plan_sha256"] != bootstrap_digest:
        raise InstallerInputError(
            "installation-request.source.bootstrap_adoption_plan_sha256 does not match the supplied bootstrap plan"
        )
    if bound_request["source"]["pilot_evaluation_sha256"] != pilot_digest:
        raise InstallerInputError(
            "installation-request.source.pilot_evaluation_sha256 does not match the supplied pilot evaluation"
        )

    verify_target_preconditions(target_root_resolved, bound_request)
    validate_project_local_authority(target_root_resolved, bound_request, bound_request["selected_agents"])

    source_digests = {
        "adaptation_plan_sha256": adaptation_digest,
        "bootstrap_adoption_plan_sha256": bootstrap_digest,
        "pilot_evaluation_sha256": pilot_digest,
        "installation_request_sha256": request_digest,
    }

    artifacts = plan_artifacts(verified_bytes, bound_request, adaptation, source_digests)
    report = build_report(bound_request, source_digests, artifacts, apply_mode)

    sources_blocked: List[dict] = []
    if adaptation["blocked"]:
        sources_blocked.append(
            _conflict("source-adaptation-plan-blocked", "adaptation-plan", "the supplied adaptation plan is blocked")
        )
    if bootstrap["blocked"]:
        sources_blocked.append(
            _conflict(
                "source-bootstrap-plan-blocked", "bootstrap-plan",
                "the supplied bootstrap/adoption plan is blocked",
            )
        )
    if pilot["blocked"] or pilot["decision"] != ACCEPTED_PILOT_DECISION:
        sources_blocked.append(
            _conflict(
                "source-pilot-evaluation-not-accepted", "pilot-evaluation",
                "the supplied pilot evaluation is not an accepted evaluation",
            )
        )
    elif pilot["installer_eligibility"] != ELIGIBLE_INSTALLER_ELIGIBILITY:
        sources_blocked.append(
            _conflict(
                "source-pilot-evaluation-not-accepted", "pilot-evaluation",
                "the supplied pilot evaluation does not declare the eligible installer eligibility value",
            )
        )

    conflicts = evaluate_conflicts(target_root_resolved, artifacts, adaptation, sources_blocked)
    report["conflicts"] = conflicts
    report["blocked"] = bool(conflicts)

    if conflicts:
        report["result"] = "blocked"
        return report

    if not apply_mode:
        report["result"] = "planned"
        return report

    if sys.platform == "win32":
        return _apply_installation_windows(
            verified_bytes[READINESS_SCRIPT_PATH], target_root, target_root_resolved, artifacts,
            bound_request["selected_agents"], report, write_hook=write_hook,
        )
    return apply_installation(
        verified_bytes[READINESS_SCRIPT_PATH], target_root, target_root_resolved, artifacts,
        bound_request["selected_agents"], report, write_hook=write_hook,
    )


def render_report(report: dict) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2) + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class _ArgumentParser(argparse.ArgumentParser):
    """Route argument-parsing errors through the expected-error boundary.

    Plain `argparse.ArgumentParser` exits with status 2 on a parsing error,
    which collides with this program's documented exit status 2 (valid
    blocked or rolled-back result).
    """

    def error(self, message: str) -> None:  # type: ignore[override]
        raise InstallerInputError(f"argument error: {message}")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(description="Core-only embedded direct-agent harness installer (dry run by default).")
    parser.add_argument("--harness-root", required=True, type=pathlib.Path)
    parser.add_argument("--target-root", required=True, type=pathlib.Path)
    parser.add_argument("--adaptation-plan", required=True, type=pathlib.Path)
    parser.add_argument("--bootstrap-plan", required=True, type=pathlib.Path)
    parser.add_argument("--pilot-evaluation", required=True, type=pathlib.Path)
    parser.add_argument("--installation-request", required=True, type=pathlib.Path)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Perform the installation. Without this option the installer is a read-only dry run.",
    )
    return parser


def _build_platform_check_arg_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        description="Read-only check of whether --apply can run on this host; accepts no installation input.",
    )
    parser.add_argument("--check-apply-platform", action="store_true", required=True)
    parser.add_argument("--target-root", required=True, type=pathlib.Path)
    return parser


def _main_check_apply_platform(argv: List[str]) -> int:
    try:
        args = _build_platform_check_arg_parser().parse_args(argv)
        result = check_apply_platform(args.target_root)
    except InstallerInputError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0 if result["apply_platform_supported"] else 2


def main(argv: Optional[List[str]] = None) -> int:
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    if "--check-apply-platform" in raw_argv:
        return _main_check_apply_platform(raw_argv)
    try:
        args = _build_arg_parser().parse_args(argv)
        report = generate_installation(
            args.harness_root, args.target_root, args.adaptation_plan, args.bootstrap_plan,
            args.pilot_evaluation, args.installation_request, apply_mode=args.apply,
        )
    except InstallerRollbackError as exc:
        print(str(exc), file=sys.stderr)
        sys.stdout.buffer.write(render_report(exc.report).encode("utf-8"))
        sys.stdout.buffer.flush()
        return 1
    except InstallerInputError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    sys.stdout.buffer.write(render_report(report).encode("utf-8"))
    sys.stdout.buffer.flush()
    if report["result"] in ("blocked", "rolled-back"):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
