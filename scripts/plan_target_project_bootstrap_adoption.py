#!/usr/bin/env python3
"""Read-only target-project bootstrap/adoption dry-run planner.

This program reads exactly two explicitly supplied JSON documents (an
already generated Core-only target-project adaptation dry-run plan, and an explicitly supplied target-project-owned
project-adoption assurance contract) and prints a deterministic bootstrap/
adoption dry-run plan to stdout. It performs no target-project access, no
Git inspection, no command execution, no file write, no directory creation,
and no network access.

This program does not regenerate, import, or invoke
`scripts/plan_core_only_adaptation.py`. It validates the supplied source
adaptation plan directly.

Assurance levels (Lite / Standard / High Assurance) are additive safety
classifications: every level retains the same mandatory Generic Core
baseline (inspected evidence, exact source provenance, protected-resource
review, managed-path review, read-only dry-run, focused validation, broad
validation, explicit diff review, task branch, Draft PR, human approval, no
automatic upgrade, a separately approved pilot before installation). Higher
levels only add controls; no level may remove or weaken a common control.

This program never selects a target installation path, never performs a
pilot, and never installs anything. Target-path selection and the actual
pilot are deferred to a later, separately approved task.

Usage:

    python3 scripts/plan_target_project_bootstrap_adoption.py \
      --adaptation-plan PATH \
      --assurance-contract PATH

Exit status:

    0  valid unblocked bootstrap/adoption plan emitted to stdout
    1  invalid arguments, malformed input, provenance mismatch, identity
       mismatch, contradictory risk signals, unsupported source plan,
       contract violation, or planner failure; no document emitted
    2  valid blocked bootstrap/adoption plan emitted to stdout (an
       under-classified assurance level or a propagated source-plan
       conflict)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys
from typing import Dict, List, Tuple

# `SCHEMA_VERSION` governs only the supplied Core-only
# adaptation-plan input contract, which this change does not touch.
# The assurance contract and the bootstrap/adoption plan output are
# independently versioned below: `mutation_scope` becoming a required
# field on the assurance contract, and the resulting mutation_scope-derived
# applicability semantics on the bootstrap plan, both make a version-1
# document semantically non-interchangeable with the new contract, so both
# are bumped to a distinct version 2 rather than silently reinterpreted.
SCHEMA_VERSION = 1
ASSURANCE_SCHEMA_VERSION = 2
BOOTSTRAP_PLAN_SCHEMA_VERSION = 2

PLAN_MODE = "target-project-bootstrap-adoption"
PLAN_OPERATION = "dry-run"
PLAN_SCHEMA_REF = "../schemas/target-project-bootstrap-adoption-plan.schema.json"

EXPECTED_ASSURANCE_SCHEMA_REF = "../schemas/project-adoption-assurance.schema.json"
EXPECTED_ASSURANCE_MODE = "project-adoption-assurance"

EXPECTED_CORE_ONLY_SCHEMA_REF = "../schemas/core-only-adaptation-plan.schema.json"

MAX_EVIDENCE_ITEMS = 12
MAX_RISK_SIGNAL_ITEMS = 15
MAX_MUTATION_SCOPE_ITEMS = 6
MAX_EVIDENCE_ITEM_CODEPOINTS = 2048

OWNER_NAME_PATTERN = re.compile(r"^[^/\s]+/[^/\s]+$")
MANIFEST_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z]+(\.[0-9A-Za-z]+)*)?$")
COMMIT_SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
PROJECT_KINDS = frozenset({"documentation", "service", "library", "application", "monorepo", "other"})
CONTROL_CHARACTER_PATTERN = re.compile(r"[\x00-\x1f\ufeff]")

# Narrow, repository-specific patterns for the approved manifest/plan/contract
# contract. This is not a general-purpose secret scanner.
SECRET_KEY_PATTERN = re.compile(
    r"(secret|token|password|passwd|api(?:[_ -]?key)|credential|private(?:[_ -]?key)|access(?:[_ -]?key))",
    re.IGNORECASE,
)
COMMAND_KEY_PATTERN = re.compile(r"(command|shell_cmd|exec|script_body)", re.IGNORECASE)
SECRET_VALUE_PATTERN = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|AKIA[0-9A-Z]{16}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]+"
    r"|(?i:bearer)\s+[A-Za-z0-9._-]{10,}"
    r"|(?i:\b(?:TOKEN|PASSWORD|API_KEY|SECRET)\b\s*[:=]\s*\S+)"
)
COMMAND_VALUE_PATTERN = re.compile(r"(command|shell_cmd|exec|script_body)\s*[:=]", re.IGNORECASE)

# Bounded, ECMA-262-portable detection of actual executable command-like
# forms (not merely labelled key/value pairs). Mirrors the stored JSON
# Schema `evidence_item` pattern exactly, so runtime and schema reject the
# same synthetic corpus. This is not a general-purpose shell parser.
_EXECUTABLE_COMMAND_TOOLS = (
    "sudo", "rm", "curl", "wget", "bash", "sh", "python3", "python", "node",
    "npm", "npx", "yarn", "pnpm", "git", "make", "docker", "kubectl",
    "powershell", "pwsh",
)
_EXECUTABLE_COMMAND_TOOL_ALTERNATION = "|".join(_EXECUTABLE_COMMAND_TOOLS)
EXECUTABLE_COMMAND_LEADING_PATTERN = re.compile(rf"^(?:{_EXECUTABLE_COMMAND_TOOL_ALTERNATION})\b")
EXECUTABLE_COMMAND_RELATIVE_SCRIPT_PATTERN = re.compile(r"^\./")
EXECUTABLE_COMMAND_ANYWHERE_PATTERN = re.compile(r"cmd\.exe|[;|]\s*\S|&&\s*\S|`|\$\(")

PREFERENCE_KEYS = (
    "prompt_body_language",
    "agent_report_language",
    "commit_message_language",
    "pr_title_language",
    "shell_environment",
)

# ---------------------------------------------------------------------------
# Risk-signal semantics
# ---------------------------------------------------------------------------

LEVEL_RANK = {"lite": 0, "standard": 1, "high-assurance": 2}
RANK_LEVEL = {rank: level for level, rank in LEVEL_RANK.items()}

LITE_SIGNALS = frozenset({"none-observed", "prototype-only", "non-production"})
STANDARD_SIGNALS = frozenset({"production", "personal-data", "public-service", "deployment-or-infrastructure"})
HIGH_ASSURANCE_SIGNALS = frozenset(
    {
        "financial-activity",
        "automated-trading",
        "payment-processing",
        "health-or-medical-data",
        "regulated-data",
        "safety-critical",
        "privileged-access",
        "database-or-schema-migration",
    }
)
ALL_RISK_SIGNALS = LITE_SIGNALS | STANDARD_SIGNALS | HIGH_ASSURANCE_SIGNALS

SIGNAL_MINIMUM_LEVEL: Dict[str, str] = {}
for _signal in LITE_SIGNALS:
    SIGNAL_MINIMUM_LEVEL[_signal] = "lite"
for _signal in STANDARD_SIGNALS:
    SIGNAL_MINIMUM_LEVEL[_signal] = "standard"
for _signal in HIGH_ASSURANCE_SIGNALS:
    SIGNAL_MINIMUM_LEVEL[_signal] = "high-assurance"

# ---------------------------------------------------------------------------
# Mutation scope: what the CURRENT adoption/pilot actually writes, kept
# strictly separate from `risk_signals` (the target project's own domain
# risk). A target's eventual application risk never disappears from
# `risk_signals`/`selected_level`, but a specific bounded adoption mutation
# may legitimately make some High Assurance controls inapplicable — see
# `PRODUCTION_RELEVANT_MUTATION_CATEGORIES` below. This mapping is the only
# place that decides applicability; it is never left to free-form agent
# assertion (docs/TARGET_PROJECT_ADAPTATION.md 17.6).
# ---------------------------------------------------------------------------

ALL_MUTATION_CATEGORIES = frozenset(
    {
        "governance-documentation",
        "runtime-application-code",
        "dependency-build-configuration",
        "data-schema-migration",
        "deployment-infrastructure",
        "production-access-runtime",
    }
)

# Only a mutation that actually touches deployment/infrastructure or
# production-facing runtime access makes production-readiness/runtime
# controls meaningful. A governance-only (or app-code-only, or
# build-config-only, or migration-only) adoption pilot never deploys
# anything and never touches a running production system, so there is
# nothing for those two controls to truthfully verify.
PRODUCTION_RELEVANT_MUTATION_CATEGORIES = frozenset({"deployment-infrastructure", "production-access-runtime"})

# ---------------------------------------------------------------------------
# Required control / artifact-role / stage sequences
# ---------------------------------------------------------------------------

COMMON_CONTROLS = (
    "source-provenance-pin",
    "project-inspection-evidence",
    "protected-resource-review",
    "managed-path-review",
    "read-only-dry-run",
    "focused-validation",
    "broad-validation",
    "explicit-diff-review",
    "task-branch",
    "draft-pr",
    "human-approval",
    "no-automatic-upgrade",
    "pilot-before-installation",
)
LEVEL_CONTROLS: Dict[str, Tuple[str, ...]] = {
    "lite": COMMON_CONTROLS,
    "standard": COMMON_CONTROLS + ("ci-validation", "external-review", "specialist-review-when-triggered"),
    "high-assurance": COMMON_CONTROLS
    + (
        "ci-validation",
        "external-review",
        "independent-validation-review",
        "security-privacy-review",
        "separation-of-duties",
        "rollback-plan",
        "migration-plan",
        "production-readiness-review",
        "production-runtime-verification",
    ),
}

COMMON_ARTIFACT_ROLES = (
    "repository-rules",
    "tool-entry-adapters",
    "adaptation-record",
    "assurance-record",
    "validation-entrypoint",
    "provenance-record",
)
# `ci-validation-definition` and `external-review-record` are deliberately
# absent from every level's required-artifact set. Both records can only be
# truthfully populated after the Pilot's own branch/commit exists and (for
# external review) after it has actually been pushed and reviewed — neither
# can occur before Pilot acceptance without contradicting the official
# Phase ordering (Investigation -> Adaptation planning -> Pilot planning ->
# Pilot execution -> Pilot evaluation -> Installation preview ->
# Installation; docs/HARNESS_ADOPTION_WALKTHROUGH.md, Phase 3 of
# prompt-engineering/templates/HARNESS_ADOPTION_TEMPLATE.md). CI validation
# and external review remain required *controls* for the adoption as a
# whole (`LEVEL_CONTROLS` still lists `ci-validation`/`external-review`);
# their owner and lifecycle position is the target project's own
# subsequent Git delivery (`core/DELIVERY.md`'s Draft PR mechanism and the
# target's own CI/external-review process), evaluated independently of
# Pilot acceptance, never by weakening or skipping them.
LEVEL_ARTIFACT_ROLES: Dict[str, Tuple[str, ...]] = {
    "lite": COMMON_ARTIFACT_ROLES,
    "standard": COMMON_ARTIFACT_ROLES,
    "high-assurance": COMMON_ARTIFACT_ROLES
    + (
        "independent-validation-record",
        "security-privacy-review-record",
        "rollback-plan",
        "migration-plan",
        "production-verification-record",
    ),
}

COMMON_STAGES = (
    "verify-source-plan",
    "verify-assurance-classification",
    "review-protected-resources",
    "review-managed-paths",
    "prepare-task-branch",
    "run-focused-validation",
    "run-broad-validation",
)
# `prepare-draft-pr`, `run-ci-validation`, and `perform-external-review` are
# deliberately absent from every level's adoption-stage sequence for the
# same phase-ordering reason as above: a required *pre-Pilot-acceptance*
# stage must never depend on an artifact (a pushed branch, an open PR) that
# can only exist after the Pilot itself has executed. See
# `LEVEL_ARTIFACT_ROLES` comment above for the corresponding artifact-role
# omission and where these three now belong instead.
LEVEL_STAGES: Dict[str, Tuple[str, ...]] = {
    "lite": COMMON_STAGES + ("prepare-pilot", "obtain-human-approval"),
    "standard": COMMON_STAGES
    + (
        "perform-triggered-specialist-review",
        "prepare-pilot",
        "obtain-human-approval",
    ),
    "high-assurance": COMMON_STAGES
    + (
        "perform-independent-validation-review",
        "perform-security-privacy-review",
        "review-rollback-plan",
        "review-migration-plan",
        "perform-production-readiness-review",
        "perform-production-runtime-verification",
        "prepare-pilot",
        "obtain-human-approval",
    ),
}

LEVEL_AGENT_POLICY: Dict[str, str] = {
    "lite": "primary-agent-only",
    "standard": "specialists-when-triggered",
    "high-assurance": "independent-specialist-reviews-required",
}

# ---------------------------------------------------------------------------
# Source-plan top-level key contracts (validated directly; never regenerated)
# ---------------------------------------------------------------------------

CORE_ONLY_TOP_LEVEL_KEYS = frozenset(
    {
        "$schema", "schema_version", "mode", "operation", "read_only",
        "source", "harness_source", "target_project", "inspection_evidence",
        "selected_profiles", "preferences", "ownership", "protected_resources",
        "managed_paths", "pilot_write_paths", "planned_actions", "conflicts", "blocked",
        "approval_requirements", "upgrade_policy", "writes_performed",
    }
)
CORE_ONLY_REFRESH_BASELINE_KEYS = frozenset(
    {
        "installation_report_sha256", "previous_harness_source", "artifact_count",
        "retained_target_paths", "added_target_paths",
    }
)
ASSURANCE_TOP_LEVEL_KEYS = frozenset(
    {
        "$schema", "schema_version", "mode", "source", "target_project",
        "selected_level", "risk_signals", "mutation_scope", "classification_evidence",
        "owner", "downgrade_policy", "pilot_policy",
    }
)


class PlannerInputError(Exception):
    """Raised for any deterministic, expected input-contract violation."""


# ---------------------------------------------------------------------------
# Strict JSON loading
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
        raise PlannerInputError(f"{path}: cannot read file: {exc}") from exc
    if raw.startswith(b"\xef\xbb\xbf"):
        raise PlannerInputError(f"{path}: UTF-8 BOM is not allowed")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PlannerInputError(f"{path}: not valid UTF-8: {exc}") from exc
    decoder = json.JSONDecoder(object_pairs_hook=_no_duplicate_keys)
    try:
        data, end_index = decoder.raw_decode(text)
    except (json.JSONDecodeError, ValueError) as exc:
        raise PlannerInputError(f"{path}: invalid JSON: {exc}") from exc
    if text[end_index:].strip():
        raise PlannerInputError(f"{path}: trailing content after JSON document")
    if not isinstance(data, dict):
        raise PlannerInputError(f"{path}: top-level JSON value must be an object")
    return data


def canonical_json_bytes(document: object) -> bytes:
    return json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Shared validation helpers
# ---------------------------------------------------------------------------


def _is_safe_repo_relative_path(value: object) -> bool:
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


def _require_exact_keys(label: str, obj: object, expected_keys: frozenset) -> dict:
    if not isinstance(obj, dict):
        raise PlannerInputError(f"{label} must be an object")
    keys = set(obj.keys())
    if keys != set(expected_keys):
        raise PlannerInputError(f"{label} keys must be exactly {sorted(expected_keys)}, found {sorted(keys)}")
    return obj


def _require_schema_version(label: str, value: object, expected: int = SCHEMA_VERSION) -> int:
    if type(value) is not int or value != expected:
        raise PlannerInputError(f"{label} must be exactly the integer {expected}")
    return value


def _require_owner_name(label: str, value: object) -> str:
    if not isinstance(value, str) or not OWNER_NAME_PATTERN.match(value):
        raise PlannerInputError(f"{label} must be in 'owner/name' form")
    return value


def _require_project_kind(label: str, value: object) -> str:
    if not isinstance(value, str) or value not in PROJECT_KINDS:
        raise PlannerInputError(f"{label} must be a valid project kind")
    return value


def _require_target_project(label: str, value: object) -> dict:
    target = _require_exact_keys(
        label, value, frozenset({"repository", "default_branch", "project_kind", "observed_commit"})
    )
    _require_owner_name(f"{label}.repository", target.get("repository"))
    if not isinstance(target.get("default_branch"), str) or not target["default_branch"]:
        raise PlannerInputError(f"{label}.default_branch must be a non-empty string")
    _require_project_kind(f"{label}.project_kind", target.get("project_kind"))
    if not isinstance(target.get("observed_commit"), str) or not COMMIT_SHA_PATTERN.match(target["observed_commit"]):
        raise PlannerInputError(f"{label}.observed_commit must be exactly 40 lowercase hexadecimal characters")
    return target


def _require_harness_source(label: str, value: object) -> dict:
    harness = _require_exact_keys(label, value, frozenset({"repository", "version", "commit"}))
    _require_owner_name(f"{label}.repository", harness.get("repository"))
    if not isinstance(harness.get("version"), str) or not MANIFEST_VERSION_PATTERN.match(harness["version"]):
        raise PlannerInputError(f"{label}.version must follow the manifest version syntax")
    if not isinstance(harness.get("commit"), str) or not COMMIT_SHA_PATTERN.match(harness["commit"]):
        raise PlannerInputError(f"{label}.commit must be exactly 40 lowercase hexadecimal characters")
    return harness


def _require_refresh_baseline(label: str, value: object) -> dict:
    """Validate the optional refresh provenance emitted by the Core-only planner.

    A first-install plan intentionally has no baseline.  When a baseline is
    present, however, this downstream consumer must validate exactly the same
    closed shape as the authoritative Core-only adaptation-plan schema rather
    than treating it as advisory JSON.
    """
    baseline = _require_exact_keys(label, value, CORE_ONLY_REFRESH_BASELINE_KEYS)
    digest = baseline.get("installation_report_sha256")
    if not isinstance(digest, str) or not SHA256_PATTERN.match(digest):
        raise PlannerInputError(f"{label}.installation_report_sha256 must be exactly 64 lowercase hexadecimal characters")
    _require_harness_source(f"{label}.previous_harness_source", baseline.get("previous_harness_source"))
    count = baseline.get("artifact_count")
    if type(count) is not int or count < 1:
        raise PlannerInputError(f"{label}.artifact_count must be a positive integer")
    paths = _require_unique_safe_paths(f"{label}.retained_target_paths", baseline.get("retained_target_paths"))
    if len(paths) != count:
        raise PlannerInputError(f"{label}.artifact_count must equal retained_target_paths length")
    added = _require_unique_safe_paths(f"{label}.added_target_paths", baseline.get("added_target_paths"))
    if set(added) & set(paths):
        raise PlannerInputError(f"{label}.added_target_paths must not repeat a retained target path")
    return baseline


def _require_unique_safe_paths(label: str, value: object) -> List[str]:
    if not isinstance(value, list):
        raise PlannerInputError(f"{label} must be an array")
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise PlannerInputError(f"{label}[{index}] must be a string")
        if not _is_safe_repo_relative_path(item):
            raise PlannerInputError(f"{label}[{index}] must be a safe repository-relative path")
    if len(set(value)) != len(value):
        raise PlannerInputError(f"{label} must not contain duplicate paths")
    return value


def _path_components(value: str) -> List[str]:
    return [part for part in value.split("/") if part != ""]


def paths_overlap(a: str, b: str) -> bool:
    """True if `a` and `b` share a normalized-component prefix relationship
    (one contains the other), never a bare string-prefix comparison."""
    parts_a = _path_components(a)
    parts_b = _path_components(b)
    shorter, longer = (parts_a, parts_b) if len(parts_a) <= len(parts_b) else (parts_b, parts_a)
    if not shorter:
        return False
    return longer[: len(shorter)] == shorter


def _require_preferences(label: str, value: object) -> dict:
    preferences = _require_exact_keys(label, value, frozenset(PREFERENCE_KEYS))
    for key in PREFERENCE_KEYS:
        if not isinstance(preferences.get(key), str) or not preferences[key]:
            raise PlannerInputError(f"{label}.{key} must be a non-empty string")
    return preferences


def _require_ownership(label: str, value: object) -> dict:
    ownership = _require_exact_keys(label, value, frozenset({"configuration_owner", "rendered_files_owner"}))
    for key in ("configuration_owner", "rendered_files_owner"):
        if ownership.get(key) != "target-project":
            raise PlannerInputError(f"{label}.{key} must be exactly 'target-project'")
    return ownership


def _require_no_protected_managed_overlap(label: str, protected: List[str], managed: List[str]) -> None:
    for protected_path in protected:
        for managed_path in managed:
            if paths_overlap(protected_path, managed_path):
                raise PlannerInputError(
                    f"{label}: protected_resources and managed_paths overlap: "
                    f"{protected_path!r} vs {managed_path!r}"
                )


def _require_planned_actions(
    label: str,
    value: object,
    managed_paths: List[str],
    conflicts: List[dict],
    *,
    refresh_baseline_present: bool = False,
) -> List[dict]:
    if not isinstance(value, list):
        raise PlannerInputError(f"{label} must be an array")
    entries = []
    seen_paths: set = set()
    for index, item in enumerate(value):
        entry = _require_exact_keys(
            f"{label}[{index}]", item, frozenset({"path", "action", "owner", "reason"})
        )
        if not _is_safe_repo_relative_path(entry.get("path")):
            raise PlannerInputError(f"{label}[{index}].path must be a safe repository-relative path")
        if entry.get("action") != "create-managed-path":
            raise PlannerInputError(f"{label}[{index}].action must be exactly 'create-managed-path'")
        if entry.get("owner") != "target-project":
            raise PlannerInputError(f"{label}[{index}].owner must be exactly 'target-project'")
        _require_safe_prose_item(f"{label}[{index}].reason", entry.get("reason"))
        if entry["path"] in seen_paths:
            raise PlannerInputError(f"{label}[{index}].path must not duplicate another planned action's path")
        seen_paths.add(entry["path"])
        if entry["path"] not in managed_paths:
            raise PlannerInputError(f"{label}[{index}].path must belong to managed_paths")
        entries.append(entry)

    conflict_managed_paths = {conflict["managed_path"] for conflict in conflicts}
    if seen_paths & conflict_managed_paths:
        raise PlannerInputError(
            f"{label}: a planned-action path must not also be represented by a source conflict"
        )
    unrepresented = set(managed_paths) - seen_paths - conflict_managed_paths
    # A proven refresh baseline means these paths already exist as the exact
    # previously installed artifact set.  The upstream planner deliberately
    # omits create actions for them; a fresh-install plan never receives this
    # exception and remains subject to the complete representation rule.
    if unrepresented and not refresh_baseline_present:
        raise PlannerInputError(
            f"{label}: every managed path must be represented by either exactly one planned action or at "
            f"least one conflict, missing: {sorted(unrepresented)!r}"
        )

    ordered = sorted(entries, key=lambda item: item["path"])
    if [item["path"] for item in entries] != [item["path"] for item in ordered]:
        raise PlannerInputError(f"{label} must be ordered deterministically by path")
    return entries


def _require_conflicts(label: str, value: object, managed_paths: List[str]) -> List[dict]:
    if not isinstance(value, list):
        raise PlannerInputError(f"{label} must be an array")
    entries = []
    for index, item in enumerate(value):
        entry = _require_exact_keys(
            f"{label}[{index}]", item, frozenset({"managed_path", "observed_path", "reason"})
        )
        if not _is_safe_repo_relative_path(entry.get("managed_path")):
            raise PlannerInputError(f"{label}[{index}].managed_path must be a safe repository-relative path")
        if entry["managed_path"] not in managed_paths:
            raise PlannerInputError(f"{label}[{index}].managed_path must belong to managed_paths")
        if not _is_safe_repo_relative_path(entry.get("observed_path")):
            raise PlannerInputError(f"{label}[{index}].observed_path must be a safe repository-relative path")
        _require_safe_prose_item(f"{label}[{index}].reason", entry.get("reason"))
        entries.append(entry)
    ordered = sorted(entries, key=lambda item: (item["managed_path"], item["observed_path"]))
    if [(item["managed_path"], item["observed_path"]) for item in entries] != [
        (item["managed_path"], item["observed_path"]) for item in ordered
    ]:
        raise PlannerInputError(f"{label} must be ordered deterministically by (managed_path, observed_path)")
    return entries


def _require_approval_requirements(label: str, value: object) -> None:
    approval = _require_exact_keys(
        label, value, frozenset({"require_diff_review", "require_task_branch", "require_draft_pr", "require_human_approval"})
    )
    for key in approval:
        if approval[key] is not True:
            raise PlannerInputError(f"{label}.{key} must be exactly true")


def _require_upgrade_policy(label: str, value: object) -> None:
    upgrade = _require_exact_keys(
        label,
        value,
        frozenset({"automatic", "require_dry_run", "require_diff_review", "require_task_branch", "require_draft_pr"}),
    )
    if upgrade.get("automatic") is not False:
        raise PlannerInputError(f"{label}.automatic must be exactly false")
    for key in ("require_dry_run", "require_diff_review", "require_task_branch", "require_draft_pr"):
        if upgrade[key] is not True:
            raise PlannerInputError(f"{label}.{key} must be exactly true")


# ---------------------------------------------------------------------------
# Source adaptation-plan validation (Core-only)
# ---------------------------------------------------------------------------


def validate_core_only_plan(data: object) -> dict:
    label = "adaptation-plan"
    if not isinstance(data, dict):
        raise PlannerInputError(f"{label} must be an object")
    keys = set(data)
    expected = set(CORE_ONLY_TOP_LEVEL_KEYS)
    if keys not in (expected, expected | {"refresh_baseline"}):
        raise PlannerInputError(
            f"{label} keys must be exactly {sorted(expected)} or that set plus ['refresh_baseline'], "
            f"found {sorted(keys)}"
        )
    plan = data

    if plan.get("$schema") != EXPECTED_CORE_ONLY_SCHEMA_REF:
        raise PlannerInputError(f"{label}.$schema must be exactly {EXPECTED_CORE_ONLY_SCHEMA_REF!r}")
    _require_schema_version(f"{label}.schema_version", plan.get("schema_version"))
    if plan.get("mode") != "core-only":
        raise PlannerInputError(f"{label}.mode must be exactly 'core-only'")
    if plan.get("operation") != "dry-run":
        raise PlannerInputError(f"{label}.operation must be exactly 'dry-run'")
    if plan.get("read_only") is not True:
        raise PlannerInputError(f"{label}.read_only must be exactly true")

    source = _require_exact_keys(
        f"{label}.source", plan.get("source"), frozenset({"adaptation_manifest_sha256", "inspection_snapshot_sha256"})
    )
    for key in ("adaptation_manifest_sha256", "inspection_snapshot_sha256"):
        if not isinstance(source.get(key), str) or not SHA256_PATTERN.match(source[key]):
            raise PlannerInputError(f"{label}.source.{key} must be exactly 64 lowercase hexadecimal characters")

    _require_harness_source(f"{label}.harness_source", plan.get("harness_source"))
    _require_target_project(f"{label}.target_project", plan.get("target_project"))

    evidence = _require_evidence_list(f"{label}.inspection_evidence", plan.get("inspection_evidence"), None)

    if plan.get("selected_profiles") != []:
        raise PlannerInputError(f"{label}.selected_profiles must be exactly an empty array for a Core-only plan")

    _require_preferences(f"{label}.preferences", plan.get("preferences"))
    _require_ownership(f"{label}.ownership", plan.get("ownership"))

    protected_resources = _require_unique_safe_paths(f"{label}.protected_resources", plan.get("protected_resources"))
    managed_paths = _require_unique_safe_paths(f"{label}.managed_paths", plan.get("managed_paths"))
    pilot_write_paths = _require_unique_safe_paths(f"{label}.pilot_write_paths", plan.get("pilot_write_paths"))
    if any(path.endswith("/") for path in pilot_write_paths):
        raise PlannerInputError(f"{label}.pilot_write_paths must contain exact file paths, not directories")
    _require_no_protected_managed_overlap(label, protected_resources, managed_paths)
    _require_no_protected_managed_overlap(label, protected_resources, pilot_write_paths)
    for managed_path in managed_paths:
        for pilot_path in pilot_write_paths:
            if paths_overlap(managed_path, pilot_path):
                raise PlannerInputError(f"{label}: managed_paths and pilot_write_paths overlap")

    if plan.get("blocked") not in (True, False) or type(plan.get("blocked")) is not bool:
        raise PlannerInputError(f"{label}.blocked must be a boolean")
    refresh_baseline_present = "refresh_baseline" in plan
    if refresh_baseline_present:
        baseline = _require_refresh_baseline(f"{label}.refresh_baseline", plan["refresh_baseline"])
        # A refresh may add newly rendered artifacts, but only the ones the
        # plan declares: managed scope must be exactly retained plus
        # declared additions, never wider and never dropping a retained
        # path.
        if set(managed_paths) != set(baseline["retained_target_paths"]) | set(baseline["added_target_paths"]):
            raise PlannerInputError(
                f"{label}.managed_paths must exactly equal refresh_baseline.retained_target_paths plus "
                "refresh_baseline.added_target_paths"
            )
    conflicts = _require_conflicts(f"{label}.conflicts", plan.get("conflicts"), managed_paths)
    if plan["blocked"] != bool(conflicts):
        raise PlannerInputError(f"{label}: blocked must be true if and only if conflicts is non-empty")
    _require_planned_actions(
        f"{label}.planned_actions", plan.get("planned_actions"), managed_paths, conflicts,
        refresh_baseline_present=refresh_baseline_present,
    )

    _require_approval_requirements(f"{label}.approval_requirements", plan.get("approval_requirements"))
    _require_upgrade_policy(f"{label}.upgrade_policy", plan.get("upgrade_policy"))
    if plan.get("writes_performed") is not False:
        raise PlannerInputError(f"{label}.writes_performed must be exactly false")

    return {
        "source_plan_mode": "core-only",
        "harness_source": plan["harness_source"],
        "target_project": plan["target_project"],
        "selected_profiles": [],
        "protected_resources": protected_resources,
        "managed_paths": managed_paths,
        "pilot_write_paths": pilot_write_paths,
        "conflicts": conflicts,
        "blocked": plan["blocked"],
    }


def validate_source_plan(data: object) -> dict:
    label = "adaptation-plan"
    if not isinstance(data, dict):
        raise PlannerInputError(f"{label} must be an object")
    mode = data.get("mode")
    if mode == "core-only":
        return validate_core_only_plan(data)
    raise PlannerInputError(f"{label}.mode must be exactly 'core-only', found {mode!r}")


# ---------------------------------------------------------------------------
# Assurance contract validation
# ---------------------------------------------------------------------------


def _require_safe_prose_item(item_label: str, item: object) -> str:
    """Validate one free-form prose value under the single, shared
    safe-prose boundary: non-empty trimmed single-line string, bounded
    length, no C0/BOM control character, and no secret-, token-, or
    command-like content. This is the one place that boundary is defined;
    every free-form source-plan and classification-evidence prose field in
    this planner reuses it, so a weaker parallel check can never exist for
    any of them. Diagnostics never echo the rejected value itself."""
    if not isinstance(item, str) or not item:
        raise PlannerInputError(f"{item_label} must be a non-empty string")
    if len(item) > MAX_EVIDENCE_ITEM_CODEPOINTS:
        raise PlannerInputError(f"{item_label} must be at most {MAX_EVIDENCE_ITEM_CODEPOINTS} Unicode code points")
    if item != item.strip():
        raise PlannerInputError(f"{item_label} must not have leading or trailing whitespace")
    if "\r" in item or "\n" in item:
        raise PlannerInputError(f"{item_label} must not contain CR or LF")
    if CONTROL_CHARACTER_PATTERN.search(item):
        raise PlannerInputError(f"{item_label} must not contain a NUL, BOM, or other C0 control character")
    if (
        SECRET_KEY_PATTERN.search(item)
        or SECRET_VALUE_PATTERN.search(item)
        or COMMAND_VALUE_PATTERN.search(item)
        or EXECUTABLE_COMMAND_LEADING_PATTERN.search(item)
        or EXECUTABLE_COMMAND_RELATIVE_SCRIPT_PATTERN.search(item)
        or EXECUTABLE_COMMAND_ANYWHERE_PATTERN.search(item)
    ):
        raise PlannerInputError(f"{item_label} must not contain a credential-, token-, secret-, or command-like value")
    return item


def _require_evidence_list(label: str, value: object, max_items: "int | None") -> List[str]:
    if not isinstance(value, list) or not value:
        raise PlannerInputError(f"{label} must be a non-empty array")
    if max_items is not None and len(value) > max_items:
        raise PlannerInputError(f"{label} must contain at most {max_items} items")
    for index, item in enumerate(value):
        _require_safe_prose_item(f"{label}[{index}]", item)
    if len(set(value)) != len(value):
        raise PlannerInputError(f"{label} must not contain duplicate items")
    return list(value)


def _require_risk_signals(label: str, value: object) -> List[str]:
    """Validate `value` under a strict, order-sensitive contract: every
    item's type and membership in the risk-signal enum is validated *before*
    any uniqueness check. `set(value)` on an unvalidated list can raise an
    uncaught `TypeError` for an unhashable item (a JSON object or nested
    array); this function never calls `set(...)` until every item is already
    known to be a valid-enum string, so a malformed input always fails
    through the documented `PlannerInputError` boundary instead of a
    programming-defect traceback."""
    if not isinstance(value, list) or not value:
        raise PlannerInputError(f"{label} must be a non-empty array")
    if len(value) > MAX_RISK_SIGNAL_ITEMS:
        raise PlannerInputError(f"{label} must contain at most {MAX_RISK_SIGNAL_ITEMS} items")
    for index, item in enumerate(value):
        item_label = f"{label}[{index}]"
        if not isinstance(item, str):
            raise PlannerInputError(f"{item_label} must be a string")
        if item not in ALL_RISK_SIGNALS:
            raise PlannerInputError(f"{item_label} must be one of the supported risk signals, found {item!r}")
    # Every item is now a known, validated enum string, so hashing is safe.
    if len(set(value)) != len(value):
        raise PlannerInputError(f"{label} must not contain duplicate items")
    return list(value)


def _require_mutation_scope(label: str, value: object) -> List[str]:
    """Validate the current adoption/pilot's declared mutation scope.

    This is deliberately independent of `risk_signals`: `risk_signals`
    describes the target project's own domain risk (never reduced by this
    field), while `mutation_scope` describes only what THIS adoption's
    approved managed paths actually write. Kept as a closed, planner/
    contract-declared enum rather than free text so an agent cannot invent
    an arbitrary scope to bypass a control."""
    if not isinstance(value, list) or not value:
        raise PlannerInputError(f"{label} must be a non-empty array")
    if len(value) > MAX_MUTATION_SCOPE_ITEMS:
        raise PlannerInputError(f"{label} must contain at most {MAX_MUTATION_SCOPE_ITEMS} items")
    for index, item in enumerate(value):
        item_label = f"{label}[{index}]"
        if not isinstance(item, str):
            raise PlannerInputError(f"{item_label} must be a string")
        if item not in ALL_MUTATION_CATEGORIES:
            raise PlannerInputError(f"{item_label} must be one of the supported mutation categories, found {item!r}")
    if len(set(value)) != len(value):
        raise PlannerInputError(f"{label} must not contain duplicate items")
    return list(value)


def production_controls_applicable(mutation_scope: List[str]) -> bool:
    """True only when the declared mutation scope actually touches
    deployment/infrastructure or production-facing runtime access. This is
    the sole, deterministic basis for waiving production-readiness/
    runtime-verification controls; it is never left to free-form agent
    assertion (docs/TARGET_PROJECT_ADAPTATION.md 17.6)."""
    return bool(PRODUCTION_RELEVANT_MUTATION_CATEGORIES.intersection(mutation_scope))


def compute_minimum_level(risk_signals: List[str]) -> str:
    if "none-observed" in risk_signals and len(risk_signals) > 1:
        raise PlannerInputError("assurance-contract.risk_signals: 'none-observed' must not be combined with any other signal")
    if "prototype-only" in risk_signals and "production" in risk_signals:
        raise PlannerInputError("assurance-contract.risk_signals: 'prototype-only' must not be combined with 'production'")
    if "prototype-only" in risk_signals and any(signal in HIGH_ASSURANCE_SIGNALS for signal in risk_signals):
        raise PlannerInputError(
            "assurance-contract.risk_signals: 'prototype-only' must not be combined with a High Assurance signal"
        )
    if "non-production" in risk_signals and "production" in risk_signals:
        raise PlannerInputError("assurance-contract.risk_signals: 'non-production' must not be combined with 'production'")

    max_rank = max(LEVEL_RANK[SIGNAL_MINIMUM_LEVEL[signal]] for signal in risk_signals)
    return RANK_LEVEL[max_rank]


def validate_assurance_contract(data: object) -> dict:
    label = "assurance-contract"
    contract = _require_exact_keys(label, data, ASSURANCE_TOP_LEVEL_KEYS)

    if contract.get("$schema") != EXPECTED_ASSURANCE_SCHEMA_REF:
        raise PlannerInputError(f"{label}.$schema must be exactly {EXPECTED_ASSURANCE_SCHEMA_REF!r}")
    _require_schema_version(f"{label}.schema_version", contract.get("schema_version"), expected=ASSURANCE_SCHEMA_VERSION)
    if contract.get("mode") != EXPECTED_ASSURANCE_MODE:
        raise PlannerInputError(f"{label}.mode must be exactly {EXPECTED_ASSURANCE_MODE!r}")

    source = _require_exact_keys(f"{label}.source", contract.get("source"), frozenset({"adaptation_plan_sha256"}))
    if not isinstance(source.get("adaptation_plan_sha256"), str) or not SHA256_PATTERN.match(source["adaptation_plan_sha256"]):
        raise PlannerInputError(f"{label}.source.adaptation_plan_sha256 must be exactly 64 lowercase hexadecimal characters")

    target_project = _require_target_project(f"{label}.target_project", contract.get("target_project"))

    selected_level = contract.get("selected_level")
    if selected_level not in LEVEL_RANK:
        raise PlannerInputError(f"{label}.selected_level must be one of {sorted(LEVEL_RANK)}")

    risk_signals = _require_risk_signals(f"{label}.risk_signals", contract.get("risk_signals"))
    mutation_scope = _require_mutation_scope(f"{label}.mutation_scope", contract.get("mutation_scope"))

    classification_evidence = _require_evidence_list(
        f"{label}.classification_evidence", contract.get("classification_evidence"), MAX_EVIDENCE_ITEMS
    )

    if contract.get("owner") != "target-project":
        raise PlannerInputError(f"{label}.owner must be exactly 'target-project'")

    downgrade_policy = _require_exact_keys(
        f"{label}.downgrade_policy",
        contract.get("downgrade_policy"),
        frozenset({"automatic", "allow_below_computed_minimum", "require_human_reclassification"}),
    )
    if downgrade_policy.get("automatic") is not False:
        raise PlannerInputError(f"{label}.downgrade_policy.automatic must be exactly false")
    if downgrade_policy.get("allow_below_computed_minimum") is not False:
        raise PlannerInputError(f"{label}.downgrade_policy.allow_below_computed_minimum must be exactly false")
    if downgrade_policy.get("require_human_reclassification") is not True:
        raise PlannerInputError(f"{label}.downgrade_policy.require_human_reclassification must be exactly true")

    pilot_policy = _require_exact_keys(
        f"{label}.pilot_policy",
        contract.get("pilot_policy"),
        frozenset(
            {
                "required_before_installation", "separate_task_required", "separate_approval_required",
                "target_mutation_allowed", "installer_allowed",
            }
        ),
    )
    for key in ("required_before_installation", "separate_task_required", "separate_approval_required"):
        if pilot_policy.get(key) is not True:
            raise PlannerInputError(f"{label}.pilot_policy.{key} must be exactly true")
    for key in ("target_mutation_allowed", "installer_allowed"):
        if pilot_policy.get(key) is not False:
            raise PlannerInputError(f"{label}.pilot_policy.{key} must be exactly false")

    minimum_required_level = compute_minimum_level(risk_signals)

    return {
        "target_project": target_project,
        "selected_level": selected_level,
        "minimum_required_level": minimum_required_level,
        "risk_signals": list(risk_signals),
        "mutation_scope": list(mutation_scope),
        "classification_evidence": classification_evidence,
    }


# ---------------------------------------------------------------------------
# Cross-validation and plan assembly
# ---------------------------------------------------------------------------


def _sha256_conflict_sort_key(conflict: dict) -> Tuple[str, str]:
    return (conflict["subject"], conflict["reason"])


def generate_plan(adaptation_plan_path: pathlib.Path, assurance_contract_path: pathlib.Path) -> dict:
    adaptation_plan_data = load_strict_json(adaptation_plan_path)
    assurance_contract_data = load_strict_json(assurance_contract_path)

    source_plan = validate_source_plan(adaptation_plan_data)
    assurance = validate_assurance_contract(assurance_contract_data)

    adaptation_plan_digest = sha256_hex(canonical_json_bytes(adaptation_plan_data))
    assurance_contract_digest = sha256_hex(canonical_json_bytes(assurance_contract_data))

    declared_digest = assurance_contract_data["source"]["adaptation_plan_sha256"]
    if declared_digest != adaptation_plan_digest:
        raise PlannerInputError(
            "assurance-contract.source.adaptation_plan_sha256 does not match the supplied adaptation plan's "
            "canonical SHA-256"
        )

    for key in ("repository", "default_branch", "project_kind", "observed_commit"):
        if source_plan["target_project"][key] != assurance["target_project"][key]:
            raise PlannerInputError(
                f"adaptation-plan.target_project.{key} must match assurance-contract.target_project.{key} exactly"
            )

    selected_level = assurance["selected_level"]
    minimum_required_level = assurance["minimum_required_level"]
    classification_sufficient = LEVEL_RANK[selected_level] >= LEVEL_RANK[minimum_required_level]

    conflicts: List[dict] = []
    for source_conflict in source_plan["conflicts"]:
        conflicts.append(
            {
                "code": "source-plan-conflict",
                "source": "adaptation-plan",
                "subject": source_conflict["managed_path"],
                "reason": source_conflict["reason"],
            }
        )
    conflicts.sort(key=_sha256_conflict_sort_key)

    if not classification_sufficient:
        conflicts.append(
            {
                "code": "assurance-level-below-minimum",
                "source": "assurance-contract",
                "subject": selected_level,
                "reason": (
                    f"selected assurance level {selected_level!r} is below the computed minimum required level "
                    f"{minimum_required_level!r} for the supplied risk signals"
                ),
            }
        )

    blocked = bool(conflicts)

    controls = list(LEVEL_CONTROLS[selected_level])
    artifact_roles = list(LEVEL_ARTIFACT_ROLES[selected_level])
    stages = list(LEVEL_STAGES[selected_level])
    mutation_scope = assurance["mutation_scope"]
    production_applicable = production_controls_applicable(mutation_scope)

    # `production-verification-record` is the only artifact role whose
    # applicability depends on the current mutation scope rather than being
    # unconditionally required whenever it is part of the selected level's
    # role set. Every other role in `artifact_roles` is required exactly
    # because the planner already chose to include it for this level.
    PRODUCTION_ONLY_ROLES = frozenset({"production-verification-record"})
    required_artifacts = [
        {
            "role": role,
            "owner": "target-project",
            "required": not (role in PRODUCTION_ONLY_ROLES and not production_applicable),
            "path_state": "unresolved-until-pilot",
            "reason": (
                "target path selection is deferred to a separately approved pilot"
                if not (role in PRODUCTION_ONLY_ROLES and not production_applicable)
                else (
                    "mutation_scope does not include 'deployment-infrastructure' or "
                    "'production-access-runtime', so this Pilot has no production surface for a "
                    "production-verification-record to truthfully evidence"
                )
            ),
        }
        for role in artifact_roles
    ]

    STAGE_REASONS = {
        "verify-source-plan": "the supplied adaptation plan must be verified before any adoption stage proceeds",
        "verify-assurance-classification": "the supplied assurance classification must be verified before any adoption stage proceeds",
        "review-protected-resources": "protected resources declared by the source plan must be reviewed",
        "review-managed-paths": "managed paths declared by the source plan must be reviewed",
        "prepare-task-branch": "a dedicated task branch is required before any change",
        "run-focused-validation": "focused validation is required before broad validation",
        "run-broad-validation": "broad validation is required before review",
        "perform-triggered-specialist-review": "a specialist review is required when triggered at this assurance level",
        "perform-independent-validation-review": "an independent validation review is required at this assurance level",
        "perform-security-privacy-review": "a security and privacy review is required at this assurance level",
        "review-rollback-plan": "a rollback plan is required at this assurance level",
        "review-migration-plan": "a migration plan is required at this assurance level",
        "perform-production-readiness-review": "a production readiness review is required at this assurance level",
        "perform-production-runtime-verification": "production runtime verification is required at this assurance level",
        "prepare-pilot": "a separately approved pilot is required before installation",
        "obtain-human-approval": "human approval is required before any change",
    }
    # `perform-production-readiness-review` and
    # `perform-production-runtime-verification` are the only stages whose
    # applicability depends on the current mutation scope. Every other
    # stage in `stages` is required exactly because the planner already
    # chose to include it for this level.
    PRODUCTION_ONLY_STAGES = frozenset(
        {"perform-production-readiness-review", "perform-production-runtime-verification"}
    )
    PRODUCTION_NOT_APPLICABLE_REASON = (
        "mutation_scope does not include 'deployment-infrastructure' or 'production-access-runtime', "
        "so this Pilot has no production surface for this stage to truthfully verify"
    )
    adoption_stages = [
        {
            "stage": stage,
            "required": not (stage in PRODUCTION_ONLY_STAGES and not production_applicable),
            "status": "not-performed",
            "execution_allowed": False,
            "owner": "target-project",
            "reason": (
                STAGE_REASONS[stage]
                if not (stage in PRODUCTION_ONLY_STAGES and not production_applicable)
                else PRODUCTION_NOT_APPLICABLE_REASON
            ),
        }
        for stage in stages
    ]

    is_high_assurance = selected_level == "high-assurance"
    pilot_requirements = {
        "status": "not-started",
        "required_before_installation": True,
        "separate_task_required": True,
        "separate_approval_required": True,
        "target_repository_selection_required": True,
        "exact_observed_commit_required": True,
        "write_scope_must_be_predeclared": True,
        "diff_review_required": True,
        "installer_allowed": False,
        "target_mutation_allowed": False,
        "rollback_evidence_required": is_high_assurance,
        "production_verification_required": is_high_assurance and production_applicable,
    }

    return {
        "$schema": PLAN_SCHEMA_REF,
        "schema_version": BOOTSTRAP_PLAN_SCHEMA_VERSION,
        "mode": PLAN_MODE,
        "operation": PLAN_OPERATION,
        "read_only": True,
        "source": {
            "adaptation_plan_sha256": adaptation_plan_digest,
            "assurance_contract_sha256": assurance_contract_digest,
        },
        "harness_source": source_plan["harness_source"],
        "target_project": source_plan["target_project"],
        "source_plan_mode": source_plan["source_plan_mode"],
        "selected_profiles": source_plan["selected_profiles"],
        "assurance": {
            "selected_level": selected_level,
            "minimum_required_level": minimum_required_level,
            "classification_sufficient": classification_sufficient,
            "agent_policy": LEVEL_AGENT_POLICY[selected_level],
            "risk_signals": assurance["risk_signals"],
            "mutation_scope": mutation_scope,
            "classification_evidence": assurance["classification_evidence"],
            "owner": "target-project",
        },
        "protected_resources": source_plan["protected_resources"],
        "managed_paths": source_plan["managed_paths"],
        "pilot_write_paths": source_plan["pilot_write_paths"],
        "required_controls": controls,
        "required_artifacts": required_artifacts,
        "adoption_stages": adoption_stages,
        "pilot_requirements": pilot_requirements,
        "conflicts": conflicts,
        "blocked": blocked,
        "approval_requirements": {
            "require_assurance_review": True,
            "require_diff_review": True,
            "require_task_branch": True,
            "require_draft_pr": True,
            "require_human_approval": True,
            "require_pilot_approval": True,
        },
        "target_access_performed": False,
        "writes_performed": False,
        "commands_executed": False,
        "installation_performed": False,
    }


def render_plan(plan: dict) -> str:
    return json.dumps(plan, ensure_ascii=False, indent=2) + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class _ArgumentParser(argparse.ArgumentParser):
    """Route argument-parsing errors through the expected-error boundary.

    Plain `argparse.ArgumentParser` exits with status 2 on a parsing error,
    which collides with this program's documented exit status 2 (valid
    blocked plan). `--help` is unaffected: it exits via `parser.exit()`
    directly, never through `error()`.
    """

    def error(self, message: str) -> None:  # type: ignore[override]
        raise PlannerInputError(f"argument error: {message}")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        description="Read-only target-project bootstrap/adoption dry-run planner."
    )
    parser.add_argument("--adaptation-plan", required=True, type=pathlib.Path)
    parser.add_argument("--assurance-contract", required=True, type=pathlib.Path)
    return parser


def main(argv: List[str] | None = None) -> int:
    try:
        args = _build_arg_parser().parse_args(argv)
        plan = generate_plan(args.adaptation_plan, args.assurance_contract)
    except PlannerInputError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    sys.stdout.buffer.write(render_plan(plan).encode("utf-8"))
    sys.stdout.buffer.flush()
    return 2 if plan["blocked"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
