#!/usr/bin/env python3
"""Read-only target-project pilot evaluator.

This program reads exactly two explicitly supplied JSON documents (an
already generated target-project bootstrap/adoption dry-run plan, and an
explicitly supplied target-project-owned bounded pilot record) and prints a
deterministic pilot evaluation record to stdout. It performs no
target-project access, no Git inspection, no command execution, no file
write, no directory creation, no network access, and no installation.

This program does not perform, simulate, or independently observe a
target-project pilot. The supplied pilot record is treated as a
target-project-owned assertion: this evaluator checks its internal
consistency and its relationship to the supplied bootstrap plan, but it
never verifies that declared commits or files actually exist, and the
emitted `evidence_scope` explicitly records that limitation.

This program does not regenerate, import, or invoke
`scripts/plan_target_project_bootstrap_adoption.py` or
`scripts/validate_harness.py`. It validates both supplied documents
directly.

Usage:

    python3 scripts/evaluate_target_project_pilot.py \
      --bootstrap-plan PATH \
      --pilot-record PATH

Exit status:

    0  valid accepted pilot evaluation emitted to stdout
    1  invalid arguments, malformed input, provenance mismatch, identity
       mismatch, ambiguous duplicate, or contract violation; no document
       emitted
    2  valid blocked pilot evaluation emitted to stdout
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys
from typing import Dict, List, Tuple

# `SCHEMA_VERSION` governs the pilot-record input contract, which did not
# change shape in this round. The bootstrap plan the evaluator consumes
# did change previously (mutation_scope-derived applicability semantics),
# so it is independently versioned as BOOTSTRAP_PLAN_SCHEMA_VERSION -- a
# version-1 bootstrap plan is no longer semantically interchangeable and
# must be rejected, not silently reinterpreted. This evaluator's own
# pilot-evaluation output contract changed shape in this round (added the
# carried-forward-bootstrap-equivalence evidence_scope branch consumed by
# scripts/attest_target_project_pilot_refresh.py), so it is likewise
# independently versioned as PILOT_EVALUATION_SCHEMA_VERSION rather than
# sharing SCHEMA_VERSION with the unrelated pilot-record input contract.
SCHEMA_VERSION = 1
BOOTSTRAP_PLAN_SCHEMA_VERSION = 2
PILOT_EVALUATION_SCHEMA_VERSION = 2

EVALUATION_MODE = "target-project-pilot-evaluation"
EVALUATION_OPERATION = "read-only"
EVALUATION_SCHEMA_REF = "../schemas/target-project-pilot-evaluation.schema.json"

EXPECTED_BOOTSTRAP_SCHEMA_REF = "../schemas/target-project-bootstrap-adoption-plan.schema.json"
EXPECTED_BOOTSTRAP_MODE = "target-project-bootstrap-adoption"
EXPECTED_BOOTSTRAP_OPERATION = "dry-run"

EXPECTED_PILOT_RECORD_SCHEMA_REF = "../schemas/target-project-pilot-record.schema.json"
EXPECTED_PILOT_RECORD_MODE = "target-project-pilot-record"
EXPECTED_PILOT_RECORD_OPERATION = "evidence-record"

MAX_EVIDENCE_ITEM_CODEPOINTS = 2048

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
COMMIT_SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
OWNER_NAME_PATTERN = re.compile(r"^[^/\s]+/[^/\s]+$")
MANIFEST_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z]+(\.[0-9A-Za-z]+)*)?$")
MAX_EVIDENCE_ITEMS = 12
PILOT_ID_PATTERN = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
CONTROL_CHARACTER_PATTERN = re.compile(r"[\x00-\x1f\ufeff]")
PROJECT_KINDS = frozenset({"documentation", "service", "library", "application", "monorepo", "other"})

# Narrow, repository-specific patterns for the approved manifest/plan/contract
# contract. This is not a general-purpose secret scanner. Duplicated
# verbatim from scripts/plan_target_project_bootstrap_adoption.py per the
# "never import between scripts" convention.
SECRET_KEY_PATTERN = re.compile(
    r"(secret|token|password|passwd|api(?:[_ -]?key)|credential|private(?:[_ -]?key)|access(?:[_ -]?key))",
    re.IGNORECASE,
)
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
_EXECUTABLE_COMMAND_TOOLS = (
    "sudo", "rm", "curl", "wget", "bash", "sh", "python3", "python", "node",
    "npm", "npx", "yarn", "pnpm", "git", "make", "docker", "kubectl",
    "powershell", "pwsh",
)
_EXECUTABLE_COMMAND_TOOL_ALTERNATION = "|".join(_EXECUTABLE_COMMAND_TOOLS)
EXECUTABLE_COMMAND_LEADING_PATTERN = re.compile(rf"^(?:{_EXECUTABLE_COMMAND_TOOL_ALTERNATION})\b")
EXECUTABLE_COMMAND_RELATIVE_SCRIPT_PATTERN = re.compile(r"^\./")
EXECUTABLE_COMMAND_ANYWHERE_PATTERN = re.compile(r"cmd\.exe|[;|]\s*\S|&&\s*\S|`|\$\(")

# Bootstrap-plan artifact-role / stage enums this evaluator independently
# enforces (duplicated from the checked-in bootstrap-plan schema contract,
# never imported).
ARTIFACT_ROLE_ENUM = frozenset(
    {
        "adaptation-record", "assurance-record", "ci-validation-definition",
        "external-review-record", "independent-validation-record", "migration-plan",
        "production-verification-record", "provenance-record", "repository-rules",
        "rollback-plan", "security-privacy-review-record", "tool-entry-adapters",
        "validation-entrypoint",
    }
)
STAGE_ID_ENUM = frozenset(
    {
        "obtain-human-approval", "perform-external-review", "perform-independent-validation-review",
        "perform-production-readiness-review", "perform-production-runtime-verification",
        "perform-security-privacy-review", "perform-triggered-specialist-review", "prepare-draft-pr",
        "prepare-pilot", "prepare-task-branch", "review-managed-paths", "review-migration-plan",
        "review-protected-resources", "review-rollback-plan", "run-broad-validation", "run-ci-validation",
        "run-focused-validation", "verify-assurance-classification", "verify-source-plan",
    }
)

# Exact assurance/risk-signal/control/role/stage contract this evaluator
# independently enforces, duplicated verbatim from
# scripts/plan_target_project_bootstrap_adoption.py's version-1 output
# contract (never imported; this script must never regenerate or trust that
# the supplied bootstrap plan was produced by the real planner).
LEVEL_RANK = {"lite": 0, "standard": 1, "high-assurance": 2}
RANK_LEVEL = {rank: level for level, rank in LEVEL_RANK.items()}

LITE_SIGNALS = frozenset({"none-observed", "prototype-only", "non-production"})
STANDARD_SIGNALS = frozenset({"production", "personal-data", "public-service", "deployment-or-infrastructure"})
HIGH_ASSURANCE_SIGNALS = frozenset(
    {
        "financial-activity", "automated-trading", "payment-processing", "health-or-medical-data",
        "regulated-data", "safety-critical", "privileged-access", "database-or-schema-migration",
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

MAX_MUTATION_SCOPE_ITEMS = 6
ALL_MUTATION_CATEGORIES = frozenset(
    {
        "governance-documentation", "runtime-application-code", "dependency-build-configuration",
        "data-schema-migration", "deployment-infrastructure", "production-access-runtime",
    }
)
# Independently re-derived here rather than imported from
# plan_target_project_bootstrap_adoption.py, matching this evaluator's
# existing convention of never trusting the planner's own computation (see
# `compute_minimum_level` below, duplicated for the same reason).
PRODUCTION_RELEVANT_MUTATION_CATEGORIES = frozenset({"deployment-infrastructure", "production-access-runtime"})


def production_controls_applicable(mutation_scope: List[str]) -> bool:
    return bool(PRODUCTION_RELEVANT_MUTATION_CATEGORIES.intersection(mutation_scope))

COMMON_CONTROLS = (
    "source-provenance-pin", "project-inspection-evidence", "protected-resource-review",
    "managed-path-review", "read-only-dry-run", "focused-validation", "broad-validation",
    "explicit-diff-review", "task-branch", "draft-pr", "human-approval",
    "no-automatic-upgrade", "pilot-before-installation",
)
LEVEL_CONTROLS: Dict[str, Tuple[str, ...]] = {
    "lite": COMMON_CONTROLS,
    "standard": COMMON_CONTROLS + ("ci-validation", "external-review", "specialist-review-when-triggered"),
    "high-assurance": COMMON_CONTROLS + (
        "ci-validation", "external-review", "independent-validation-review", "security-privacy-review",
        "separation-of-duties", "rollback-plan", "migration-plan", "production-readiness-review",
        "production-runtime-verification",
    ),
}

COMMON_ARTIFACT_ROLES = (
    "repository-rules", "tool-entry-adapters", "adaptation-record",
    "assurance-record", "validation-entrypoint", "provenance-record",
)
# `ci-validation-definition`/`external-review-record` are deliberately not
# part of any level's required-artifact set — see the matching comment in
# plan_target_project_bootstrap_adoption.py for the phase-ordering
# rationale (they can only be truthfully populated after a Pilot's own
# branch/commit exists and, for external review, after it has been pushed
# and reviewed).
LEVEL_ARTIFACT_ROLES: Dict[str, Tuple[str, ...]] = {
    "lite": COMMON_ARTIFACT_ROLES,
    "standard": COMMON_ARTIFACT_ROLES,
    "high-assurance": COMMON_ARTIFACT_ROLES + (
        "independent-validation-record", "security-privacy-review-record", "rollback-plan",
        "migration-plan", "production-verification-record",
    ),
}
# `production-verification-record` is the only artifact role in
# LEVEL_ARTIFACT_ROLES whose bootstrap-plan `required` flag may legitimately
# be `false`; see `production_controls_applicable` above.
PRODUCTION_ONLY_ARTIFACT_ROLES = frozenset({"production-verification-record"})

COMMON_STAGES = (
    "verify-source-plan", "verify-assurance-classification", "review-protected-resources",
    "review-managed-paths", "prepare-task-branch", "run-focused-validation",
    "run-broad-validation",
)
# `prepare-draft-pr`, `run-ci-validation`, `perform-external-review` are
# deliberately not part of any level's adoption-stage sequence — see the
# matching comment in plan_target_project_bootstrap_adoption.py.
LEVEL_STAGES: Dict[str, Tuple[str, ...]] = {
    "lite": COMMON_STAGES + ("prepare-pilot", "obtain-human-approval"),
    "standard": COMMON_STAGES + (
        "perform-triggered-specialist-review",
        "prepare-pilot", "obtain-human-approval",
    ),
    "high-assurance": COMMON_STAGES + (
        "perform-independent-validation-review",
        "perform-security-privacy-review", "review-rollback-plan", "review-migration-plan",
        "perform-production-readiness-review", "perform-production-runtime-verification",
        "prepare-pilot", "obtain-human-approval",
    ),
}
# The only two stages in LEVEL_STAGES whose bootstrap-plan `required` flag
# may legitimately be `false`; see `production_controls_applicable` above.
PRODUCTION_ONLY_STAGES = frozenset(
    {"perform-production-readiness-review", "perform-production-runtime-verification"}
)

LEVEL_AGENT_POLICY: Dict[str, str] = {
    "lite": "primary-agent-only",
    "standard": "specialists-when-triggered",
    "high-assurance": "independent-specialist-reviews-required",
}

EXPECTED_APPROVAL_REQUIREMENTS = {
    "require_assurance_review": True,
    "require_diff_review": True,
    "require_task_branch": True,
    "require_draft_pr": True,
    "require_human_approval": True,
    "require_pilot_approval": True,
}


def compute_minimum_level(risk_signals: List[str]) -> str:
    """Exact duplicate of the bootstrap planner's contradiction rules and
    minimum-level derivation, so a supplied bootstrap plan's declared
    minimum_required_level can be independently verified rather than
    trusted."""
    if "none-observed" in risk_signals and len(risk_signals) > 1:
        raise EvaluatorInputError(
            "bootstrap-plan.assurance.risk_signals: 'none-observed' must not be combined with any other signal"
        )
    if "prototype-only" in risk_signals and "production" in risk_signals:
        raise EvaluatorInputError(
            "bootstrap-plan.assurance.risk_signals: 'prototype-only' must not be combined with 'production'"
        )
    if "prototype-only" in risk_signals and any(signal in HIGH_ASSURANCE_SIGNALS for signal in risk_signals):
        raise EvaluatorInputError(
            "bootstrap-plan.assurance.risk_signals: 'prototype-only' must not be combined with a High Assurance signal"
        )
    if "non-production" in risk_signals and "production" in risk_signals:
        raise EvaluatorInputError(
            "bootstrap-plan.assurance.risk_signals: 'non-production' must not be combined with 'production'"
        )
    max_rank = max(LEVEL_RANK[SIGNAL_MINIMUM_LEVEL[signal]] for signal in risk_signals)
    return RANK_LEVEL[max_rank]


def _is_safe_repo_relative_path(value: object) -> bool:
    """Exact duplicate of the bootstrap planner's directory-permitting safe
    repository-relative path contract (used for protected_resources and
    managed_paths, which may legitimately end in '/')."""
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


BOOTSTRAP_TOP_LEVEL_KEYS = frozenset(
    {
        "$schema", "schema_version", "mode", "operation", "read_only", "source", "harness_source",
        "target_project", "source_plan_mode", "selected_profiles", "assurance", "protected_resources",
        "managed_paths", "pilot_write_paths", "required_controls", "required_artifacts", "adoption_stages",
        "pilot_requirements", "conflicts", "blocked", "approval_requirements",
        "target_access_performed", "writes_performed", "commands_executed", "installation_performed",
    }
)

PILOT_RECORD_TOP_LEVEL_KEYS = frozenset(
    {
        "$schema", "schema_version", "mode", "operation", "source", "target_project", "pilot_id",
        "task_branch", "base_commit", "result_commit", "artifact_observations", "stage_evidence",
        "diff_review", "human_approval", "rollback_evidence", "production_verification",
        "pilot_writes_performed", "installation_performed", "deployment_performed",
        "production_access_performed", "owner",
    }
)

CONFLICT_CODES = frozenset(
    {
        "source-bootstrap-plan-blocked",
        "artifact-role-missing",
        "artifact-role-extra",
        "artifact-path-outside-managed-scope",
        "artifact-path-protected-overlap",
        "artifact-path-overlap",
        "artifact-observation-failed",
        "stage-missing",
        "stage-extra",
        "stage-order-mismatch",
        "stage-not-passed",
        "diff-review-not-approved",
        "human-approval-not-approved",
        "rollback-evidence-missing",
        "production-verification-missing",
    }
)


class EvaluatorInputError(Exception):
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
        raise EvaluatorInputError(f"{path}: cannot read file: {exc}") from exc
    if raw.startswith(b"\xef\xbb\xbf"):
        raise EvaluatorInputError(f"{path}: UTF-8 BOM is not allowed")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EvaluatorInputError(f"{path}: not valid UTF-8: {exc}") from exc
    decoder = json.JSONDecoder(object_pairs_hook=_no_duplicate_keys)
    try:
        data, end_index = decoder.raw_decode(text)
    except (json.JSONDecodeError, ValueError) as exc:
        raise EvaluatorInputError(f"{path}: invalid JSON: {exc}") from exc
    if text[end_index:].strip():
        raise EvaluatorInputError(f"{path}: trailing content after JSON document")
    if not isinstance(data, dict):
        raise EvaluatorInputError(f"{path}: top-level JSON value must be an object")
    return data


def canonical_json_bytes(document: object) -> bytes:
    return json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Shared validation helpers
# ---------------------------------------------------------------------------


def _require_exact_keys(label: str, obj: object, expected_keys: frozenset) -> dict:
    if not isinstance(obj, dict):
        raise EvaluatorInputError(f"{label} must be an object")
    keys = set(obj.keys())
    if keys != set(expected_keys):
        raise EvaluatorInputError(f"{label} keys must be exactly {sorted(expected_keys)}, found {sorted(keys)}")
    return obj


def _require_schema_version(label: str, value: object, expected: int = SCHEMA_VERSION) -> int:
    if type(value) is not int or value != expected:
        raise EvaluatorInputError(f"{label} must be exactly the integer {expected}")
    return value


def _require_target_project(label: str, value: object) -> dict:
    target = _require_exact_keys(
        label, value, frozenset({"repository", "default_branch", "project_kind", "observed_commit"})
    )
    if not isinstance(target.get("repository"), str) or not OWNER_NAME_PATTERN.match(target["repository"]):
        raise EvaluatorInputError(f"{label}.repository must be in 'owner/name' form")
    if not isinstance(target.get("default_branch"), str) or not target["default_branch"]:
        raise EvaluatorInputError(f"{label}.default_branch must be a non-empty string")
    if target.get("project_kind") not in PROJECT_KINDS:
        raise EvaluatorInputError(f"{label}.project_kind must be a valid project kind")
    if not isinstance(target.get("observed_commit"), str) or not COMMIT_SHA_PATTERN.match(target["observed_commit"]):
        raise EvaluatorInputError(f"{label}.observed_commit must be exactly 40 lowercase hexadecimal characters")
    return target


def _require_harness_source(label: str, value: object) -> dict:
    """Exact duplicate of the bootstrap planner's harness_source contract."""
    harness = _require_exact_keys(label, value, frozenset({"repository", "version", "commit"}))
    if not isinstance(harness.get("repository"), str) or not OWNER_NAME_PATTERN.match(harness["repository"]):
        raise EvaluatorInputError(f"{label}.repository must be in 'owner/name' form")
    if not isinstance(harness.get("version"), str) or not MANIFEST_VERSION_PATTERN.match(harness["version"]):
        raise EvaluatorInputError(f"{label}.version must follow the manifest version syntax")
    if not isinstance(harness.get("commit"), str) or not COMMIT_SHA_PATTERN.match(harness["commit"]):
        raise EvaluatorInputError(f"{label}.commit must be exactly 40 lowercase hexadecimal characters")
    return harness


def _require_evidence_list(label: str, value: object, max_items: "int | None") -> List[str]:
    """Exact duplicate of the bootstrap planner's bounded evidence-list contract."""
    if not isinstance(value, list) or not value:
        raise EvaluatorInputError(f"{label} must be a non-empty array")
    if max_items is not None and len(value) > max_items:
        raise EvaluatorInputError(f"{label} must contain at most {max_items} items")
    for index, item in enumerate(value):
        _require_safe_prose_item(f"{label}[{index}]", item)
    if len(set(value)) != len(value):
        raise EvaluatorInputError(f"{label} must not contain duplicate items")
    return list(value)


def _is_valid_git_branch_name(value: object) -> bool:
    """Pure-Python subset of ``git check-ref-format --branch`` rules."""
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


def _require_safe_prose_item(item_label: str, item: object) -> str:
    """Validate one free-form prose value under the single, shared
    safe-prose boundary. Diagnostics never echo the rejected value."""
    if not isinstance(item, str) or not item:
        raise EvaluatorInputError(f"{item_label} must be a non-empty string")
    if len(item) > MAX_EVIDENCE_ITEM_CODEPOINTS:
        raise EvaluatorInputError(f"{item_label} must be at most {MAX_EVIDENCE_ITEM_CODEPOINTS} Unicode code points")
    if item != item.strip():
        raise EvaluatorInputError(f"{item_label} must not have leading or trailing whitespace")
    if "\r" in item or "\n" in item:
        raise EvaluatorInputError(f"{item_label} must not contain CR or LF")
    if CONTROL_CHARACTER_PATTERN.search(item):
        raise EvaluatorInputError(f"{item_label} must not contain a NUL, BOM, or other C0 control character")
    if (
        SECRET_KEY_PATTERN.search(item)
        or SECRET_VALUE_PATTERN.search(item)
        or COMMAND_VALUE_PATTERN.search(item)
        or EXECUTABLE_COMMAND_LEADING_PATTERN.search(item)
        or EXECUTABLE_COMMAND_RELATIVE_SCRIPT_PATTERN.search(item)
        or EXECUTABLE_COMMAND_ANYWHERE_PATTERN.search(item)
    ):
        raise EvaluatorInputError(f"{item_label} must not contain a credential-, token-, secret-, or command-like value")
    return item


def _is_safe_repo_relative_file_path(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if "\x00" in value:
        return False
    if CONTROL_CHARACTER_PATTERN.search(value):
        return False
    if "\\" in value:
        return False
    if value.startswith("/"):
        return False
    if re.match(r"^[A-Za-z]:[\\/]", value):
        return False
    if value.endswith("/"):
        return False
    if "//" in value:
        return False
    parts = value.split("/")
    if any(part in (".", "..") or part == "" for part in parts):
        return False
    return True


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


def _path_contained_by_any(path: str, containers: List[str]) -> bool:
    path_parts = _path_components(path)
    for container in containers:
        container_parts = _path_components(container)
        if not container_parts:
            continue
        if path_parts[: len(container_parts)] == container_parts:
            return True
    return False


# ---------------------------------------------------------------------------
# Bootstrap plan validation (validated directly; never regenerated)
# ---------------------------------------------------------------------------


def validate_bootstrap_plan(data: object) -> dict:
    label = "bootstrap-plan"
    plan = _require_exact_keys(label, data, BOOTSTRAP_TOP_LEVEL_KEYS)

    if plan.get("$schema") != EXPECTED_BOOTSTRAP_SCHEMA_REF:
        raise EvaluatorInputError(f"{label}.$schema must be exactly {EXPECTED_BOOTSTRAP_SCHEMA_REF!r}")
    _require_schema_version(f"{label}.schema_version", plan.get("schema_version"), expected=BOOTSTRAP_PLAN_SCHEMA_VERSION)
    if plan.get("mode") != EXPECTED_BOOTSTRAP_MODE:
        raise EvaluatorInputError(f"{label}.mode must be exactly {EXPECTED_BOOTSTRAP_MODE!r}")
    if plan.get("operation") != EXPECTED_BOOTSTRAP_OPERATION:
        raise EvaluatorInputError(f"{label}.operation must be exactly {EXPECTED_BOOTSTRAP_OPERATION!r}")
    if plan.get("read_only") is not True:
        raise EvaluatorInputError(f"{label}.read_only must be exactly true")

    source = _require_exact_keys(
        f"{label}.source", plan.get("source"), frozenset({"adaptation_plan_sha256", "assurance_contract_sha256"})
    )
    for key in ("adaptation_plan_sha256", "assurance_contract_sha256"):
        if not isinstance(source.get(key), str) or not SHA256_PATTERN.match(source[key]):
            raise EvaluatorInputError(f"{label}.source.{key} must be exactly 64 lowercase hexadecimal characters")

    _require_harness_source(f"{label}.harness_source", plan.get("harness_source"))
    target_project = _require_target_project(f"{label}.target_project", plan.get("target_project"))

    # The bootstrap planner emits only Core-only plans: the source plan mode
    # is exactly 'core-only' and no profile is ever selected.
    if plan.get("source_plan_mode") != "core-only":
        raise EvaluatorInputError(f"{label}.source_plan_mode must be exactly 'core-only'")
    if plan.get("selected_profiles") != []:
        raise EvaluatorInputError(f"{label}.selected_profiles must be exactly an empty array for source_plan_mode 'core-only'")

    assurance = _require_exact_keys(
        f"{label}.assurance",
        plan.get("assurance"),
        frozenset(
            {
                "selected_level", "minimum_required_level", "classification_sufficient",
                "agent_policy", "risk_signals", "mutation_scope", "classification_evidence", "owner",
            }
        ),
    )
    for key in ("selected_level", "minimum_required_level"):
        if assurance.get(key) not in LEVEL_RANK:
            raise EvaluatorInputError(f"{label}.assurance.{key} must be one of {sorted(LEVEL_RANK)}")
    selected_level = assurance["selected_level"]

    risk_signals = assurance.get("risk_signals")
    if not isinstance(risk_signals, list) or not risk_signals or len(risk_signals) > 15:
        raise EvaluatorInputError(f"{label}.assurance.risk_signals must be a non-empty array of at most 15 items")
    for index, signal in enumerate(risk_signals):
        if not isinstance(signal, str) or signal not in ALL_RISK_SIGNALS:
            raise EvaluatorInputError(f"{label}.assurance.risk_signals[{index}] must be a supported risk signal")
    if len(set(risk_signals)) != len(risk_signals):
        raise EvaluatorInputError(f"{label}.assurance.risk_signals must not contain duplicates")

    mutation_scope = assurance.get("mutation_scope")
    if not isinstance(mutation_scope, list) or not mutation_scope or len(mutation_scope) > MAX_MUTATION_SCOPE_ITEMS:
        raise EvaluatorInputError(
            f"{label}.assurance.mutation_scope must be a non-empty array of at most "
            f"{MAX_MUTATION_SCOPE_ITEMS} items"
        )
    for index, category in enumerate(mutation_scope):
        if not isinstance(category, str) or category not in ALL_MUTATION_CATEGORIES:
            raise EvaluatorInputError(
                f"{label}.assurance.mutation_scope[{index}] must be a supported mutation category"
            )
    if len(set(mutation_scope)) != len(mutation_scope):
        raise EvaluatorInputError(f"{label}.assurance.mutation_scope must not contain duplicates")
    production_applicable = production_controls_applicable(mutation_scope)

    expected_minimum = compute_minimum_level(risk_signals)
    if assurance["minimum_required_level"] != expected_minimum:
        raise EvaluatorInputError(
            f"{label}.assurance.minimum_required_level must equal the level derived from risk_signals "
            f"({expected_minimum!r}), found {assurance['minimum_required_level']!r}"
        )

    expected_sufficient = LEVEL_RANK[selected_level] >= LEVEL_RANK[assurance["minimum_required_level"]]
    if assurance.get("classification_sufficient") is not expected_sufficient:
        raise EvaluatorInputError(
            f"{label}.assurance.classification_sufficient must be exactly "
            f"(selected_level >= minimum_required_level) = {expected_sufficient!r}"
        )

    if assurance.get("agent_policy") != LEVEL_AGENT_POLICY[selected_level]:
        raise EvaluatorInputError(
            f"{label}.assurance.agent_policy must be exactly {LEVEL_AGENT_POLICY[selected_level]!r} "
            f"for selected_level {selected_level!r}"
        )

    classification_evidence = _require_evidence_list(
        f"{label}.assurance.classification_evidence", assurance.get("classification_evidence"), MAX_EVIDENCE_ITEMS
    )
    if assurance.get("owner") != "target-project":
        raise EvaluatorInputError(f"{label}.assurance.owner must be exactly 'target-project'")

    def _require_safe_path_array(sub_label: str, value: object) -> List[str]:
        if not isinstance(value, list):
            raise EvaluatorInputError(f"{sub_label} must be an array")
        for index, item in enumerate(value):
            if not _is_safe_repo_relative_path(item):
                raise EvaluatorInputError(f"{sub_label}[{index}] must be a safe repository-relative path")
        if len(set(value)) != len(value):
            raise EvaluatorInputError(f"{sub_label} must not contain duplicate paths")
        return list(value)

    protected_resources = _require_safe_path_array(f"{label}.protected_resources", plan.get("protected_resources"))
    managed_paths = _require_safe_path_array(f"{label}.managed_paths", plan.get("managed_paths"))
    pilot_write_paths = _require_safe_path_array(f"{label}.pilot_write_paths", plan.get("pilot_write_paths"))
    if any(path.endswith("/") for path in pilot_write_paths):
        raise EvaluatorInputError(f"{label}.pilot_write_paths must contain exact file paths, not directories")
    for protected_path in protected_resources:
        for managed_path in managed_paths:
            if paths_overlap(protected_path, managed_path):
                raise EvaluatorInputError(
                    f"{label}: protected_resources and managed_paths overlap "
                    f"({protected_path!r} vs {managed_path!r})"
                )
        for pilot_path in pilot_write_paths:
            if paths_overlap(protected_path, pilot_path):
                raise EvaluatorInputError(f"{label}: protected_resources and pilot_write_paths overlap")
    for managed_path in managed_paths:
        for pilot_path in pilot_write_paths:
            if paths_overlap(managed_path, pilot_path):
                raise EvaluatorInputError(f"{label}: managed_paths and pilot_write_paths overlap")

    expected_controls = LEVEL_CONTROLS[selected_level]
    required_controls = plan.get("required_controls")
    if required_controls != list(expected_controls):
        raise EvaluatorInputError(
            f"{label}.required_controls must be exactly {list(expected_controls)!r} for selected_level "
            f"{selected_level!r}"
        )

    expected_roles = LEVEL_ARTIFACT_ROLES[selected_level]
    required_artifacts = plan.get("required_artifacts")
    if not isinstance(required_artifacts, list) or len(required_artifacts) != len(expected_roles):
        raise EvaluatorInputError(
            f"{label}.required_artifacts must contain exactly {len(expected_roles)} entries for selected_level "
            f"{selected_level!r}"
        )
    required_roles: List[str] = []
    for index, item in enumerate(required_artifacts):
        entry = _require_exact_keys(
            f"{label}.required_artifacts[{index}]", item,
            frozenset({"role", "owner", "required", "path_state", "reason"}),
        )
        if entry.get("role") != expected_roles[index]:
            raise EvaluatorInputError(
                f"{label}.required_artifacts[{index}].role must be exactly {expected_roles[index]!r} "
                f"(exact order for selected_level {selected_level!r}), found {entry.get('role')!r}"
            )
        if entry.get("owner") != "target-project":
            raise EvaluatorInputError(f"{label}.required_artifacts[{index}].owner must be exactly 'target-project'")
        expected_required = not (
            expected_roles[index] in PRODUCTION_ONLY_ARTIFACT_ROLES and not production_applicable
        )
        if entry.get("required") is not expected_required:
            raise EvaluatorInputError(
                f"{label}.required_artifacts[{index}].required must be exactly {expected_required!r} "
                f"given selected_level {selected_level!r} and mutation_scope {mutation_scope!r}"
            )
        if entry.get("path_state") != "unresolved-until-pilot":
            raise EvaluatorInputError(
                f"{label}.required_artifacts[{index}].path_state must be exactly 'unresolved-until-pilot'"
            )
        _require_safe_prose_item(f"{label}.required_artifacts[{index}].reason", entry.get("reason"))
        if expected_required:
            required_roles.append(entry["role"])

    expected_stages = LEVEL_STAGES[selected_level]
    adoption_stages = plan.get("adoption_stages")
    if not isinstance(adoption_stages, list) or len(adoption_stages) != len(expected_stages):
        raise EvaluatorInputError(
            f"{label}.adoption_stages must contain exactly {len(expected_stages)} entries for selected_level "
            f"{selected_level!r}"
        )
    required_stages: List[str] = []
    for index, item in enumerate(adoption_stages):
        entry = _require_exact_keys(
            f"{label}.adoption_stages[{index}]", item,
            frozenset({"stage", "required", "status", "execution_allowed", "owner", "reason"}),
        )
        if entry.get("stage") != expected_stages[index]:
            raise EvaluatorInputError(
                f"{label}.adoption_stages[{index}].stage must be exactly {expected_stages[index]!r} "
                f"(exact order for selected_level {selected_level!r}), found {entry.get('stage')!r}"
            )
        expected_required = not (
            expected_stages[index] in PRODUCTION_ONLY_STAGES and not production_applicable
        )
        if entry.get("required") is not expected_required:
            raise EvaluatorInputError(
                f"{label}.adoption_stages[{index}].required must be exactly {expected_required!r} "
                f"given selected_level {selected_level!r} and mutation_scope {mutation_scope!r}"
            )
        if entry.get("status") != "not-performed":
            raise EvaluatorInputError(f"{label}.adoption_stages[{index}].status must be exactly 'not-performed'")
        if entry.get("execution_allowed") is not False:
            raise EvaluatorInputError(f"{label}.adoption_stages[{index}].execution_allowed must be exactly false")
        if entry.get("owner") != "target-project":
            raise EvaluatorInputError(f"{label}.adoption_stages[{index}].owner must be exactly 'target-project'")
        _require_safe_prose_item(f"{label}.adoption_stages[{index}].reason", entry.get("reason"))
        if expected_required:
            required_stages.append(entry["stage"])

    pilot_requirements = _require_exact_keys(
        f"{label}.pilot_requirements",
        plan.get("pilot_requirements"),
        frozenset(
            {
                "status", "required_before_installation", "separate_task_required",
                "separate_approval_required", "target_repository_selection_required",
                "exact_observed_commit_required", "write_scope_must_be_predeclared",
                "diff_review_required", "installer_allowed", "target_mutation_allowed",
                "rollback_evidence_required", "production_verification_required",
            }
        ),
    )
    if pilot_requirements.get("status") != "not-started":
        raise EvaluatorInputError(f"{label}.pilot_requirements.status must be exactly 'not-started'")
    for key in (
        "required_before_installation", "separate_task_required", "separate_approval_required",
        "target_repository_selection_required", "exact_observed_commit_required",
        "write_scope_must_be_predeclared", "diff_review_required",
    ):
        if pilot_requirements.get(key) is not True:
            raise EvaluatorInputError(f"{label}.pilot_requirements.{key} must be exactly true")
    for key in ("installer_allowed", "target_mutation_allowed"):
        if pilot_requirements.get(key) is not False:
            raise EvaluatorInputError(f"{label}.pilot_requirements.{key} must be exactly false")
    expected_high_assurance_flag = selected_level == "high-assurance"
    if pilot_requirements.get("rollback_evidence_required") is not expected_high_assurance_flag:
        raise EvaluatorInputError(
            f"{label}.pilot_requirements.rollback_evidence_required must be exactly "
            f"{expected_high_assurance_flag!r} for selected_level {selected_level!r}"
        )
    expected_production_verification_flag = expected_high_assurance_flag and production_applicable
    if pilot_requirements.get("production_verification_required") is not expected_production_verification_flag:
        raise EvaluatorInputError(
            f"{label}.pilot_requirements.production_verification_required must be exactly "
            f"{expected_production_verification_flag!r} for selected_level {selected_level!r} and "
            f"mutation_scope {mutation_scope!r}"
        )

    conflicts_raw = plan.get("conflicts")
    if not isinstance(conflicts_raw, list):
        raise EvaluatorInputError(f"{label}.conflicts must be an array")
    conflicts: List[dict] = []
    for index, item in enumerate(conflicts_raw):
        entry = _require_exact_keys(
            f"{label}.conflicts[{index}]", item, frozenset({"code", "source", "subject", "reason"})
        )
        code = entry.get("code")
        if code == "source-plan-conflict":
            if entry.get("source") != "adaptation-plan":
                raise EvaluatorInputError(f"{label}.conflicts[{index}].source must be exactly 'adaptation-plan'")
            if not _is_safe_repo_relative_path(entry.get("subject")):
                raise EvaluatorInputError(f"{label}.conflicts[{index}].subject must be a safe repository-relative path")
            if entry.get("subject") not in managed_paths:
                raise EvaluatorInputError(f"{label}.conflicts[{index}].subject must be one of bootstrap-plan.managed_paths")
        elif code == "assurance-level-below-minimum":
            if entry.get("source") != "assurance-contract":
                raise EvaluatorInputError(f"{label}.conflicts[{index}].source must be exactly 'assurance-contract'")
            if entry.get("subject") != selected_level:
                raise EvaluatorInputError(
                    f"{label}.conflicts[{index}].subject must be exactly assurance.selected_level "
                    f"({selected_level!r}), found {entry.get('subject')!r}"
                )
        else:
            raise EvaluatorInputError(
                f"{label}.conflicts[{index}].code must be exactly 'source-plan-conflict' or "
                f"'assurance-level-below-minimum'"
            )
        reason = _require_safe_prose_item(f"{label}.conflicts[{index}].reason", entry.get("reason"))
        conflicts.append({"code": code, "source": entry["source"], "subject": entry["subject"], "reason": reason})

    assurance_level_conflicts = [c for c in conflicts if c["code"] == "assurance-level-below-minimum"]
    if expected_sufficient:
        if assurance_level_conflicts:
            raise EvaluatorInputError(
                f"{label}.conflicts must not contain an 'assurance-level-below-minimum' conflict when "
                f"classification_sufficient is true"
            )
    else:
        if len(assurance_level_conflicts) != 1:
            raise EvaluatorInputError(
                f"{label}.conflicts must contain exactly one 'assurance-level-below-minimum' conflict when "
                f"classification_sufficient is false, found {len(assurance_level_conflicts)}"
            )

    if type(plan.get("blocked")) is not bool:
        raise EvaluatorInputError(f"{label}.blocked must be a boolean")
    if plan["blocked"] != bool(conflicts):
        raise EvaluatorInputError(f"{label}: blocked must be true if and only if conflicts is non-empty")
    if not expected_sufficient and not plan["blocked"]:
        raise EvaluatorInputError(
            f"{label}: classification_sufficient is false but blocked is false; a valid bootstrap plan must be "
            f"blocked whenever its classification is insufficient"
        )

    approval_requirements = _require_exact_keys(
        f"{label}.approval_requirements", plan.get("approval_requirements"),
        frozenset(EXPECTED_APPROVAL_REQUIREMENTS.keys()),
    )
    for key, const in EXPECTED_APPROVAL_REQUIREMENTS.items():
        if approval_requirements.get(key) is not const:
            raise EvaluatorInputError(f"{label}.approval_requirements.{key} must be exactly {const!r}")

    for key in ("target_access_performed", "writes_performed", "commands_executed", "installation_performed"):
        if plan.get(key) is not False:
            raise EvaluatorInputError(f"{label}.{key} must be exactly false")

    return {
        "target_project": target_project,
        "assurance": assurance,
        "protected_resources": protected_resources,
        "managed_paths": managed_paths,
        "pilot_write_paths": pilot_write_paths,
        "required_roles": required_roles,
        "required_stages": required_stages,
        "pilot_requirements": pilot_requirements,
        "blocked": plan["blocked"],
        "conflicts": conflicts,
    }


# ---------------------------------------------------------------------------
# Pilot record validation
# ---------------------------------------------------------------------------


def _require_artifact_observations(label: str, value: object) -> List[dict]:
    if not isinstance(value, list) or not value:
        raise EvaluatorInputError(f"{label} must be a non-empty array")
    entries = []
    seen_roles: set = set()
    seen_paths: set = set()
    for index, item in enumerate(value):
        entry = _require_exact_keys(
            f"{label}[{index}]", item,
            frozenset({"role", "target_path", "operation", "content_sha256", "status", "owner"}),
        )
        if entry.get("role") not in ARTIFACT_ROLE_ENUM:
            raise EvaluatorInputError(f"{label}[{index}].role must be a supported artifact role")
        if not _is_safe_repo_relative_file_path(entry.get("target_path")):
            raise EvaluatorInputError(f"{label}[{index}].target_path must be a safe repository-relative file path")
        if entry.get("operation") != "create":
            raise EvaluatorInputError(f"{label}[{index}].operation must be exactly 'create'")
        if not isinstance(entry.get("content_sha256"), str) or not SHA256_PATTERN.match(entry["content_sha256"]):
            raise EvaluatorInputError(f"{label}[{index}].content_sha256 must be exactly 64 lowercase hexadecimal characters")
        if entry.get("status") not in ("observed", "failed"):
            raise EvaluatorInputError(f"{label}[{index}].status must be exactly 'observed' or 'failed'")
        if entry.get("owner") != "target-project":
            raise EvaluatorInputError(f"{label}[{index}].owner must be exactly 'target-project'")
        if entry["role"] in seen_roles:
            raise EvaluatorInputError(f"{label}[{index}].role must not duplicate another observation's role")
        seen_roles.add(entry["role"])
        if entry["target_path"] in seen_paths:
            raise EvaluatorInputError(f"{label}[{index}].target_path must not duplicate another observation's path")
        seen_paths.add(entry["target_path"])
        entries.append(entry)
    return entries


def _require_stage_evidence(label: str, value: object) -> List[dict]:
    if not isinstance(value, list) or not value:
        raise EvaluatorInputError(f"{label} must be a non-empty array")
    entries = []
    seen_stages: set = set()
    for index, item in enumerate(value):
        entry = _require_exact_keys(f"{label}[{index}]", item, frozenset({"stage", "status", "evidence"}))
        if entry.get("stage") not in STAGE_ID_ENUM:
            raise EvaluatorInputError(f"{label}[{index}].stage must be a supported stage")
        if entry.get("status") not in ("passed", "failed", "not-performed"):
            raise EvaluatorInputError(f"{label}[{index}].status must be exactly 'passed', 'failed', or 'not-performed'")
        _require_safe_prose_item(f"{label}[{index}].evidence", entry.get("evidence"))
        if entry["stage"] in seen_stages:
            raise EvaluatorInputError(f"{label}[{index}].stage must not duplicate another stage entry")
        seen_stages.add(entry["stage"])
        entries.append(entry)
    return entries


def _require_review_evidence(label: str, value: object, allowed_statuses: Tuple[str, ...]) -> dict:
    entry = _require_exact_keys(label, value, frozenset({"status", "evidence"}))
    if entry.get("status") not in allowed_statuses:
        raise EvaluatorInputError(f"{label}.status must be one of {list(allowed_statuses)}")
    _require_safe_prose_item(f"{label}.evidence", entry.get("evidence"))
    return entry


def validate_pilot_record(data: object) -> dict:
    label = "pilot-record"
    record = _require_exact_keys(label, data, PILOT_RECORD_TOP_LEVEL_KEYS)

    if record.get("$schema") != EXPECTED_PILOT_RECORD_SCHEMA_REF:
        raise EvaluatorInputError(f"{label}.$schema must be exactly {EXPECTED_PILOT_RECORD_SCHEMA_REF!r}")
    _require_schema_version(f"{label}.schema_version", record.get("schema_version"))
    if record.get("mode") != EXPECTED_PILOT_RECORD_MODE:
        raise EvaluatorInputError(f"{label}.mode must be exactly {EXPECTED_PILOT_RECORD_MODE!r}")
    if record.get("operation") != EXPECTED_PILOT_RECORD_OPERATION:
        raise EvaluatorInputError(f"{label}.operation must be exactly {EXPECTED_PILOT_RECORD_OPERATION!r}")

    source = _require_exact_keys(
        f"{label}.source", record.get("source"), frozenset({"bootstrap_adoption_plan_sha256"})
    )
    if not isinstance(source.get("bootstrap_adoption_plan_sha256"), str) or not SHA256_PATTERN.match(
        source["bootstrap_adoption_plan_sha256"]
    ):
        raise EvaluatorInputError(
            f"{label}.source.bootstrap_adoption_plan_sha256 must be exactly 64 lowercase hexadecimal characters"
        )

    target_project = _require_target_project(f"{label}.target_project", record.get("target_project"))

    pilot_id = record.get("pilot_id")
    if not isinstance(pilot_id, str) or len(pilot_id) > 64 or not PILOT_ID_PATTERN.match(pilot_id):
        raise EvaluatorInputError(f"{label}.pilot_id must be a bounded lowercase slug of at most 64 code points")

    task_branch = record.get("task_branch")
    if not _is_valid_git_branch_name(task_branch):
        raise EvaluatorInputError(f"{label}.task_branch must be a valid bounded Git branch name")

    base_commit = record.get("base_commit")
    if not isinstance(base_commit, str) or not COMMIT_SHA_PATTERN.match(base_commit):
        raise EvaluatorInputError(f"{label}.base_commit must be exactly 40 lowercase hexadecimal characters")
    result_commit = record.get("result_commit")
    if not isinstance(result_commit, str) or not COMMIT_SHA_PATTERN.match(result_commit):
        raise EvaluatorInputError(f"{label}.result_commit must be exactly 40 lowercase hexadecimal characters")

    artifact_observations = _require_artifact_observations(f"{label}.artifact_observations", record.get("artifact_observations"))
    stage_evidence = _require_stage_evidence(f"{label}.stage_evidence", record.get("stage_evidence"))

    diff_review = _require_review_evidence(f"{label}.diff_review", record.get("diff_review"), ("approved", "rejected", "not-performed"))
    human_approval = _require_review_evidence(f"{label}.human_approval", record.get("human_approval"), ("approved", "rejected", "not-performed"))
    rollback_evidence = _require_review_evidence(f"{label}.rollback_evidence", record.get("rollback_evidence"), ("provided", "not-required", "missing"))
    production_verification = _require_review_evidence(f"{label}.production_verification", record.get("production_verification"), ("provided", "not-required", "missing"))

    if record.get("pilot_writes_performed") is not True:
        raise EvaluatorInputError(f"{label}.pilot_writes_performed must be exactly true")
    for key in ("installation_performed", "deployment_performed", "production_access_performed"):
        if record.get(key) is not False:
            raise EvaluatorInputError(f"{label}.{key} must be exactly false")
    if record.get("owner") != "target-project":
        raise EvaluatorInputError(f"{label}.owner must be exactly 'target-project'")

    return {
        "target_project": target_project,
        "pilot_id": pilot_id,
        "task_branch": task_branch,
        "base_commit": base_commit,
        "result_commit": result_commit,
        "artifact_observations": artifact_observations,
        "stage_evidence": stage_evidence,
        "diff_review": diff_review,
        "human_approval": human_approval,
        "rollback_evidence": rollback_evidence,
        "production_verification": production_verification,
    }


# ---------------------------------------------------------------------------
# Cross-validation and evaluation assembly
# ---------------------------------------------------------------------------


def _conflict_sort_key(conflict: dict) -> Tuple[str, str, str]:
    return (conflict["code"], conflict["subject"], conflict["source"])


def _evaluate_artifacts(
    required_roles: List[str],
    protected_resources: List[str],
    pilot_write_paths: List[str],
    observations: List[dict],
) -> Tuple[dict, List[dict]]:
    conflicts: List[dict] = []
    observed_by_role = {obs["role"]: obs for obs in observations}
    observed_roles = [obs["role"] for obs in observations]

    required_set = set(required_roles)
    observed_set = set(observed_roles)

    for role in required_roles:
        if role not in observed_set:
            conflicts.append(
                {
                    "code": "artifact-role-missing",
                    "source": "pilot-record",
                    "subject": role,
                    "reason": f"required artifact role {role!r} has no pilot-record observation",
                }
            )
    for role in observed_roles:
        if role not in required_set:
            conflicts.append(
                {
                    "code": "artifact-role-extra",
                    "source": "pilot-record",
                    "subject": role,
                    "reason": f"pilot-record observation role {role!r} is not among the bootstrap plan's required artifact roles",
                }
            )

    selected_paths: List[dict] = []
    for role in required_roles:
        obs = observed_by_role.get(role)
        if obs is None:
            continue
        selected_paths.append(
            {
                "role": obs["role"],
                "target_path": obs["target_path"],
                "content_sha256": obs["content_sha256"],
                "status": obs["status"],
            }
        )
        if obs["status"] == "failed":
            conflicts.append(
                {
                    "code": "artifact-observation-failed",
                    "source": "pilot-record",
                    "subject": obs["target_path"],
                    "reason": f"artifact observation for role {role!r} has status 'failed'",
                }
            )
        if obs["target_path"] not in pilot_write_paths:
            conflicts.append(
                {
                    "code": "artifact-path-outside-pilot-write-scope",
                    "source": "pilot-record",
                    "subject": obs["target_path"],
                    "reason": "the artifact path identified by subject is not an exact declared Pilot write path",
                }
            )
        for protected_path in protected_resources:
            if paths_overlap(obs["target_path"], protected_path):
                conflicts.append(
                    {
                        "code": "artifact-path-protected-overlap",
                        "source": "pilot-record",
                        "subject": obs["target_path"],
                        "reason": "the artifact path identified by subject overlaps a declared protected resource",
                    }
                )

    for i in range(len(selected_paths)):
        for j in range(i + 1, len(selected_paths)):
            path_a = selected_paths[i]["target_path"]
            path_b = selected_paths[j]["target_path"]
            if paths_overlap(path_a, path_b):
                subject = path_a if path_a <= path_b else path_b
                conflicts.append(
                    {
                        "code": "artifact-path-overlap",
                        "source": "pilot-record",
                        "subject": subject,
                        "reason": "two selected artifact paths overlap; the subject identifies one of the overlapping paths",
                    }
                )

    complete = (
        set(required_roles) == set(observed_roles)
        and all(obs["status"] == "observed" for obs in observations if obs["role"] in required_set)
        and not conflicts
    )
    evaluation = {
        "required_roles": list(required_roles),
        "observed_roles": observed_roles,
        "selected_paths": selected_paths,
        "complete": complete,
    }
    return evaluation, conflicts


def _evaluate_stages(required_stages: List[str], stage_evidence: List[dict]) -> Tuple[dict, List[dict]]:
    conflicts: List[dict] = []
    reported_stages = [item["stage"] for item in stage_evidence]
    status_by_stage = {item["stage"]: item["status"] for item in stage_evidence}

    required_set = set(required_stages)
    reported_set = set(reported_stages)

    for stage in required_stages:
        if stage not in reported_set:
            conflicts.append(
                {
                    "code": "stage-missing",
                    "source": "pilot-record",
                    "subject": stage,
                    "reason": f"required adoption stage {stage!r} has no pilot-record stage evidence",
                }
            )
    for stage in reported_stages:
        if stage not in required_set:
            conflicts.append(
                {
                    "code": "stage-extra",
                    "source": "pilot-record",
                    "subject": stage,
                    "reason": f"pilot-record stage evidence {stage!r} is not among the bootstrap plan's required stages",
                }
            )

    common_required = [stage for stage in required_stages if stage in reported_set]
    common_reported = [stage for stage in reported_stages if stage in required_set]
    if common_required != common_reported:
        subject = next(
            (a for a, b in zip(common_required, common_reported) if a != b),
            common_required[0] if common_required else "unknown",
        )
        conflicts.append(
            {
                "code": "stage-order-mismatch",
                "source": "pilot-record",
                "subject": subject,
                "reason": "pilot-record stage evidence order does not match the bootstrap plan's required stage order",
            }
        )

    passed_stages: List[str] = []
    for stage in required_stages:
        status = status_by_stage.get(stage)
        if status == "passed":
            passed_stages.append(stage)
        elif stage in reported_set:
            conflicts.append(
                {
                    "code": "stage-not-passed",
                    "source": "pilot-record",
                    "subject": stage,
                    "reason": f"required adoption stage {stage!r} has status {status!r}, not 'passed'",
                }
            )

    complete = set(passed_stages) == required_set and not conflicts
    evaluation = {
        "required_stages": list(required_stages),
        "reported_stages": reported_stages,
        "passed_stages": passed_stages,
        "complete": complete,
    }
    return evaluation, conflicts


def _evaluate_reviews(pilot_requirements: dict, pilot: dict) -> Tuple[dict, List[dict]]:
    conflicts: List[dict] = []

    diff_review_approved = pilot["diff_review"]["status"] == "approved"
    if not diff_review_approved:
        conflicts.append(
            {
                "code": "diff-review-not-approved",
                "source": "pilot-record",
                "subject": "diff_review",
                "reason": f"diff_review.status is {pilot['diff_review']['status']!r}, not 'approved'",
            }
        )

    human_approval_approved = pilot["human_approval"]["status"] == "approved"
    if not human_approval_approved:
        conflicts.append(
            {
                "code": "human-approval-not-approved",
                "source": "pilot-record",
                "subject": "human_approval",
                "reason": f"human_approval.status is {pilot['human_approval']['status']!r}, not 'approved'",
            }
        )

    rollback_required = pilot_requirements["rollback_evidence_required"]
    rollback_status = pilot["rollback_evidence"]["status"]
    if rollback_required:
        rollback_satisfied = rollback_status == "provided"
        if not rollback_satisfied:
            conflicts.append(
                {
                    "code": "rollback-evidence-missing",
                    "source": "pilot-record",
                    "subject": "rollback_evidence",
                    "reason": "rollback evidence is required by the bootstrap plan's pilot requirements but was not provided",
                }
            )
    else:
        rollback_satisfied = rollback_status == "not-required"
        if not rollback_satisfied:
            conflicts.append(
                {
                    "code": "rollback-evidence-missing",
                    "source": "pilot-record",
                    "subject": "rollback_evidence",
                    "reason": "rollback evidence status must be 'not-required' when the bootstrap plan does not require it",
                }
            )

    production_required = pilot_requirements["production_verification_required"]
    production_status = pilot["production_verification"]["status"]
    if production_required:
        production_satisfied = production_status == "provided"
        if not production_satisfied:
            conflicts.append(
                {
                    "code": "production-verification-missing",
                    "source": "pilot-record",
                    "subject": "production_verification",
                    "reason": "production verification is required by the bootstrap plan's pilot requirements but was not provided",
                }
            )
    else:
        production_satisfied = production_status == "not-required"
        if not production_satisfied:
            conflicts.append(
                {
                    "code": "production-verification-missing",
                    "source": "pilot-record",
                    "subject": "production_verification",
                    "reason": "production verification status must be 'not-required' when the bootstrap plan does not require it",
                }
            )

    evaluation = {
        "diff_review_approved": diff_review_approved,
        "human_approval_approved": human_approval_approved,
        "rollback_evidence_satisfied": rollback_satisfied,
        "production_verification_satisfied": production_satisfied,
    }
    return evaluation, conflicts


def generate_evaluation(bootstrap_plan_path: pathlib.Path, pilot_record_path: pathlib.Path) -> dict:
    bootstrap_plan_data = load_strict_json(bootstrap_plan_path)
    pilot_record_data = load_strict_json(pilot_record_path)

    bootstrap = validate_bootstrap_plan(bootstrap_plan_data)
    pilot = validate_pilot_record(pilot_record_data)

    bootstrap_plan_digest = sha256_hex(canonical_json_bytes(bootstrap_plan_data))
    pilot_record_digest = sha256_hex(canonical_json_bytes(pilot_record_data))

    declared_digest = pilot_record_data["source"]["bootstrap_adoption_plan_sha256"]
    if declared_digest != bootstrap_plan_digest:
        raise EvaluatorInputError(
            "pilot-record.source.bootstrap_adoption_plan_sha256 does not match the supplied bootstrap plan's "
            "canonical SHA-256"
        )

    for key in ("repository", "default_branch", "project_kind", "observed_commit"):
        if bootstrap["target_project"][key] != pilot["target_project"][key]:
            raise EvaluatorInputError(
                f"pilot-record.target_project.{key} must match bootstrap-plan.target_project.{key} exactly"
            )

    if pilot["task_branch"] == bootstrap["target_project"]["default_branch"]:
        raise EvaluatorInputError(
            "pilot-record.task_branch must differ from bootstrap-plan.target_project.default_branch"
        )

    if pilot["base_commit"] != bootstrap["target_project"]["observed_commit"]:
        raise EvaluatorInputError("pilot-record.base_commit must equal bootstrap-plan.target_project.observed_commit")
    if pilot["result_commit"] == pilot["base_commit"]:
        raise EvaluatorInputError("pilot-record.result_commit must differ from pilot-record.base_commit")

    conflicts: List[dict] = []

    for source_conflict in bootstrap["conflicts"]:
        # source_conflict was already fully validated (exact code/source
        # enum, safe subject, safe-prose reason) by validate_bootstrap_plan;
        # its subject and reason are preserved exactly rather than replaced,
        # so the evaluation output does not discard validated evidence.
        conflicts.append(
            {
                "code": "source-bootstrap-plan-blocked",
                "source": "bootstrap-plan",
                "subject": source_conflict["subject"],
                "reason": source_conflict["reason"],
            }
        )

    artifact_evaluation, artifact_conflicts = _evaluate_artifacts(
        bootstrap["required_roles"], bootstrap["protected_resources"], bootstrap["pilot_write_paths"],
        pilot["artifact_observations"],
    )
    conflicts.extend(artifact_conflicts)

    stage_evaluation, stage_conflicts = _evaluate_stages(bootstrap["required_stages"], pilot["stage_evidence"])
    conflicts.extend(stage_conflicts)

    review_evaluation, review_conflicts = _evaluate_reviews(bootstrap["pilot_requirements"], pilot)
    conflicts.extend(review_conflicts)

    conflicts.sort(key=_conflict_sort_key)

    blocked = bool(conflicts)
    decision = "blocked" if blocked else "accepted"
    installer_eligibility = "not-eligible" if blocked else "eligible-for-separate-installer-task"

    return {
        "$schema": EVALUATION_SCHEMA_REF,
        "schema_version": PILOT_EVALUATION_SCHEMA_VERSION,
        "mode": EVALUATION_MODE,
        "operation": EVALUATION_OPERATION,
        "source": {
            "bootstrap_adoption_plan_sha256": bootstrap_plan_digest,
            "pilot_record_sha256": pilot_record_digest,
        },
        "target_project": bootstrap["target_project"],
        "pilot_id": pilot["pilot_id"],
        "assurance": {
            "selected_level": bootstrap["assurance"]["selected_level"],
            "minimum_required_level": bootstrap["assurance"]["minimum_required_level"],
            "classification_sufficient": bootstrap["assurance"]["classification_sufficient"],
        },
        "pilot_claims": {
            "task_branch": pilot["task_branch"],
            "base_commit": pilot["base_commit"],
            "result_commit": pilot["result_commit"],
            "pilot_writes_performed": True,
            "installation_performed": False,
            "deployment_performed": False,
            "production_access_performed": False,
        },
        "artifact_evaluation": artifact_evaluation,
        "stage_evaluation": stage_evaluation,
        "review_evaluation": review_evaluation,
        "conflicts": conflicts,
        "blocked": blocked,
        "decision": decision,
        "installer_eligibility": installer_eligibility,
        "evidence_scope": {
            "source": "supplied-pilot-record",
            "independently_observed": False,
            "target_state_verified": False,
            "git_state_verified": False,
            "production_runtime_verified": False,
        },
        "target_access_performed": False,
        "writes_performed": False,
        "commands_executed": False,
        "installation_performed": False,
        "owner": "target-project",
    }


def render_evaluation(evaluation: dict) -> str:
    return json.dumps(evaluation, ensure_ascii=False, indent=2) + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class _ArgumentParser(argparse.ArgumentParser):
    """Route argument-parsing errors through the expected-error boundary.

    Plain `argparse.ArgumentParser` exits with status 2 on a parsing error,
    which collides with this program's documented exit status 2 (valid
    blocked evaluation). `--help` is unaffected: it exits via `parser.exit()`
    directly, never through `error()`.
    """

    def error(self, message: str) -> None:  # type: ignore[override]
        raise EvaluatorInputError(f"argument error: {message}")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(description="Read-only target-project pilot evaluator.")
    parser.add_argument("--bootstrap-plan", required=True, type=pathlib.Path)
    parser.add_argument("--pilot-record", required=True, type=pathlib.Path)
    return parser


def main(argv: List[str] | None = None) -> int:
    try:
        args = _build_arg_parser().parse_args(argv)
        evaluation = generate_evaluation(args.bootstrap_plan, args.pilot_record)
    except EvaluatorInputError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    sys.stdout.buffer.write(render_evaluation(evaluation).encode("utf-8"))
    sys.stdout.buffer.flush()
    return 2 if evaluation["blocked"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
