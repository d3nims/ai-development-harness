#!/usr/bin/env python3
"""Read-only Core-only target-project dry-run adaptation planner.

This program reads exactly two supplied JSON documents (a Core-only
target-project adaptation manifest and a target-project inspection snapshot
produced by a separately approved inspection process) and prints a
deterministic dry-run plan to stdout. It performs no target-project access,
no rendering, no installation, no network access, no command execution, and
no persistent write of any kind. The inspection snapshot is data supplied by
the caller; this program never inspects a target repository itself.

Usage:

    python3 scripts/plan_core_only_adaptation.py \
      --adaptation-manifest PATH \
      --inspection-snapshot PATH

Exit status:

    0  valid unblocked plan emitted to stdout
    1  invalid input or contract violation; no plan emitted
    2  valid blocked plan emitted to stdout
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys
from typing import Dict, List, Tuple

BASELINE_ATTESTATION_MODE = "embedded-harness-baseline-attestation"

SCHEMA_VERSION = 1
PLAN_MODE = "core-only"
PLAN_OPERATION = "dry-run"
PLAN_SCHEMA_REF = "../schemas/core-only-adaptation-plan.schema.json"

OWNER_NAME_PATTERN = re.compile(r"^[^/\s]+/[^/\s]+$")
MANIFEST_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z]+(\.[0-9A-Za-z]+)*)?$")
COMMIT_SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
PROJECT_KINDS = frozenset({"documentation", "service", "library", "application", "monorepo", "other"})

ADAPTATION_TOP_LEVEL_KEYS = frozenset(
    {
        "$schema",
        "schema_version",
        "harness_source",
        "target_project",
        "inspection_evidence",
        "selected_profiles",
        "preferences",
        "ownership",
        "protected_resources",
        "managed_paths",
        "pilot_write_paths",
        "upgrade_policy",
    }
)
SNAPSHOT_TOP_LEVEL_KEYS = frozenset(
    {"$schema", "schema_version", "target_project", "inspection_evidence", "observed_paths"}
)
PREFERENCE_KEYS = (
    "prompt_body_language",
    "agent_report_language",
    "commit_message_language",
    "pr_title_language",
    "shell_environment",
)

# The embedded Core-only bundle has a deliberately fixed role/path layout.
# A refresh baseline is allowed to suppress an observed-path collision only
# when the retained installation evidence proves this exact layout; a name
# such as ``.ai-harness-anything`` is never enough.
_FIXED_ARTIFACTS = (
    ("repository-rules", "PROJECT_RULES.md"),
    ("codex-entry-adapter", "AGENTS.md"),
    ("claude-entry-adapter", "CLAUDE.md"),
    ("ownership-record", ".ai-harness-OWNERSHIP.md"),
    ("security-boundaries", ".ai-harness-SECURITY_BOUNDARIES.md"),
    ("validation-policy", ".ai-harness-VALIDATION.md"),
    ("delivery-policy", ".ai-harness-DELIVERY.md"),
    ("failure-policy", ".ai-harness-FAILURE.md"),
    ("context-efficiency-policy", ".ai-harness-CONTEXT_EFFICIENCY.md"),
    ("workflow-routing-policy", ".ai-harness-WORKFLOW_ROUTING.md"),
    ("observability-policy", ".ai-harness-OBSERVABILITY.md"),
    ("task-run-schema", ".ai-harness-task-run-record.schema.json"),
    ("task-run-recorder", ".ai-harness-record_task_run.py"),
    ("task-run-evaluator", ".ai-harness-evaluate_task_runs.py"),
    ("validation-entrypoint", ".ai-harness-check_target_agent_readiness.py"),
    ("readiness-schema", ".ai-harness-target-project-agent-readiness.schema.json"),
    ("adaptation-record", ".ai-harness-adaptation.json"),
    ("provenance-record", ".ai-harness-provenance.json"),
    ("installation-record", ".ai-harness-installation.json"),
)

# Narrow, repository-specific patterns for the approved manifest/snapshot
# contract. This is not a general-purpose secret scanner.
SECRET_KEY_PATTERN = re.compile(
    r"(secret|token|password|passwd|api[_-]?key|credential|private[_-]?key|access[_-]?key)",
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
_COMMAND_TOOL_NAMES = (
    "sudo", "rm", "curl", "wget", "bash", "sh", "python3", "python", "node",
    "npm", "npx", "yarn", "pnpm", "git", "make", "docker", "kubectl",
    "powershell", "pwsh",
)
_COMMAND_TOOL_ALTERNATION = "|".join(_COMMAND_TOOL_NAMES)
COMMAND_VALUE_PATTERN = re.compile(
    rf"^\s*(?:{_COMMAND_TOOL_ALTERNATION})\b"
    r"|^\s*cmd\.exe\b"
    r"|^\s*\./"
    r"|[;&|]{1,2}\s*\S"
    r"|`[^`]*`"
    r"|\$\([^)]*\)"
)


class PlannerInputError(Exception):
    """Raised for any deterministic, expected input-contract violation."""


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
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except (json.JSONDecodeError, ValueError) as exc:
        raise PlannerInputError(f"{path}: invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise PlannerInputError(f"{path}: top-level JSON value must be an object")
    return data


def canonical_json_bytes(document: object) -> bytes:
    return json.dumps(
        document,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_safe_repo_relative_path(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if "\x00" in value:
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


def _path_components(value: str) -> List[str]:
    return [part for part in value.split("/") if part != ""]


def paths_overlap(a: str, b: str) -> bool:
    parts_a = _path_components(a)
    parts_b = _path_components(b)
    shorter, longer = (parts_a, parts_b) if len(parts_a) <= len(parts_b) else (parts_b, parts_a)
    if not shorter:
        return False
    return longer[: len(shorter)] == shorter


def _walk_for_secrets_and_commands(value: object, path_parts: List[str], findings: List[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            location = ".".join(path_parts + [str(key)])
            if SECRET_KEY_PATTERN.search(str(key)):
                findings.append(f"{location} (secret-like key)")
            if COMMAND_KEY_PATTERN.search(str(key)):
                findings.append(f"{location} (command-like key)")
            _walk_for_secrets_and_commands(item, path_parts + [str(key)], findings)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _walk_for_secrets_and_commands(item, path_parts + [f"[{index}]"], findings)
    elif isinstance(value, str):
        location = ".".join(path_parts) if path_parts else "<root>"
        if SECRET_VALUE_PATTERN.search(value):
            findings.append(f"{location} (secret-like value)")
        if COMMAND_VALUE_PATTERN.search(value):
            findings.append(f"{location} (command-like value)")


def _require_no_secrets_or_commands(label: str, data: object) -> None:
    findings: List[str] = []
    _walk_for_secrets_and_commands(data, [], findings)
    if findings:
        raise PlannerInputError(f"{label}: {findings[0]}")


def _require_exact_keys(label: str, obj: object, expected_keys: frozenset) -> dict:
    if not isinstance(obj, dict):
        raise PlannerInputError(f"{label} must be an object")
    keys = set(obj.keys())
    if keys != set(expected_keys):
        raise PlannerInputError(
            f"{label} keys must be exactly {sorted(expected_keys)}, found {sorted(keys)}"
        )
    return obj


def _require_unique_non_empty_strings(label: str, value: object) -> List[str]:
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and item for item in value):
        raise PlannerInputError(f"{label} must be a non-empty array of non-empty strings")
    if len(set(value)) != len(value):
        raise PlannerInputError(f"{label} must contain unique strings")
    return value


def _require_unique_safe_paths(label: str, value: object) -> List[str]:
    if not isinstance(value, list):
        raise PlannerInputError(f"{label} must be an array of strings")
    string_items = [item for item in value if isinstance(item, str)]
    if len(string_items) != len(value):
        raise PlannerInputError(f"{label} must contain only string paths")
    if len(set(value)) != len(value):
        raise PlannerInputError(f"{label} must not contain duplicate paths")
    for item in value:
        if not _is_safe_repo_relative_path(item):
            raise PlannerInputError(f"{label} contains an unsafe path: {item!r}")
    return value


def _require_string(label: str, value: object) -> str:
    """Require an actual `str`, never coercing arbitrary JSON via `str(...)`."""
    if not isinstance(value, str):
        raise PlannerInputError(f"{label} must be a string")
    return value


def _require_owner_name(label: str, value: object) -> str:
    text = _require_string(label, value)
    if not OWNER_NAME_PATTERN.match(text):
        raise PlannerInputError(f"{label} must be in 'owner/name' form")
    return text


def _require_project_kind(label: str, value: object) -> str:
    text = _require_string(label, value)
    if text not in PROJECT_KINDS:
        raise PlannerInputError(f"{label} must be a valid project kind")
    return text


def _require_schema_version(label: str, value: object) -> int:
    """Require the exact Python `int` value `1`.

    `bool` is a subclass of `int` in Python (`True == 1`), so a plain
    `value != SCHEMA_VERSION` comparison would silently accept
    `"schema_version": true`. `type(value) is int` rejects `bool` (and
    `float`, `str`, `None`, arrays, and objects) before the value comparison.
    """
    if type(value) is not int or value != SCHEMA_VERSION:
        raise PlannerInputError(f"{label} must be exactly the integer {SCHEMA_VERSION}")
    return value


def validate_adaptation_manifest(data: object) -> dict:
    label = "adaptation-manifest"
    manifest = _require_exact_keys(label, data, ADAPTATION_TOP_LEVEL_KEYS)

    if not isinstance(manifest.get("$schema"), str) or not manifest["$schema"]:
        raise PlannerInputError(f"{label}: '$schema' must be a non-empty string")
    _require_schema_version(f"{label}.schema_version", manifest.get("schema_version"))

    harness_source = _require_exact_keys(
        f"{label}.harness_source", manifest.get("harness_source"), frozenset({"repository", "version", "commit"})
    )
    _require_owner_name(f"{label}.harness_source.repository", harness_source.get("repository"))
    if not isinstance(harness_source.get("version"), str) or not MANIFEST_VERSION_PATTERN.match(
        harness_source["version"]
    ):
        raise PlannerInputError(f"{label}.harness_source.version must follow the manifest version syntax")
    if not isinstance(harness_source.get("commit"), str) or not COMMIT_SHA_PATTERN.match(harness_source["commit"]):
        raise PlannerInputError(f"{label}.harness_source.commit must be exactly 40 lowercase hexadecimal characters")

    target_project = _require_exact_keys(
        f"{label}.target_project",
        manifest.get("target_project"),
        frozenset({"repository", "default_branch", "project_kind"}),
    )
    _require_owner_name(f"{label}.target_project.repository", target_project.get("repository"))
    if not isinstance(target_project.get("default_branch"), str) or not target_project["default_branch"]:
        raise PlannerInputError(f"{label}.target_project.default_branch must be a non-empty string")
    _require_project_kind(f"{label}.target_project.project_kind", target_project.get("project_kind"))

    _require_unique_non_empty_strings(f"{label}.inspection_evidence", manifest.get("inspection_evidence"))

    selected_profiles = manifest.get("selected_profiles")
    if selected_profiles != []:
        raise PlannerInputError(
            f"{label}.selected_profiles must be exactly an empty array for Core-only planning"
        )

    preferences = _require_exact_keys(f"{label}.preferences", manifest.get("preferences"), frozenset(PREFERENCE_KEYS))
    for key in PREFERENCE_KEYS:
        if not isinstance(preferences.get(key), str) or not preferences[key]:
            raise PlannerInputError(f"{label}.preferences.{key} must be a non-empty string")

    ownership = _require_exact_keys(
        f"{label}.ownership", manifest.get("ownership"), frozenset({"configuration_owner", "rendered_files_owner"})
    )
    for key in ("configuration_owner", "rendered_files_owner"):
        if ownership.get(key) != "target-project":
            raise PlannerInputError(f"{label}.ownership.{key} must be exactly 'target-project'")

    protected = _require_unique_safe_paths(f"{label}.protected_resources", manifest.get("protected_resources"))
    managed = _require_unique_safe_paths(f"{label}.managed_paths", manifest.get("managed_paths"))
    pilot_write_paths = _require_unique_safe_paths(f"{label}.pilot_write_paths", manifest.get("pilot_write_paths"))
    if any(path.endswith("/") for path in pilot_write_paths):
        raise PlannerInputError(f"{label}.pilot_write_paths must contain exact file paths, not directories")
    for protected_path in protected:
        for managed_path in managed:
            if paths_overlap(protected_path, managed_path):
                raise PlannerInputError(
                    f"{label}: protected_resources and managed_paths overlap: "
                    f"{protected_path!r} vs {managed_path!r}"
                )
        for pilot_path in pilot_write_paths:
            if paths_overlap(protected_path, pilot_path):
                raise PlannerInputError(f"{label}: protected_resources and pilot_write_paths overlap")
    for managed_path in managed:
        for pilot_path in pilot_write_paths:
            if paths_overlap(managed_path, pilot_path):
                raise PlannerInputError(f"{label}: managed_paths and pilot_write_paths overlap")

    upgrade_policy = _require_exact_keys(
        f"{label}.upgrade_policy",
        manifest.get("upgrade_policy"),
        frozenset({"automatic", "require_dry_run", "require_diff_review", "require_task_branch", "require_draft_pr"}),
    )
    if upgrade_policy.get("automatic") is not False:
        raise PlannerInputError(f"{label}.upgrade_policy.automatic must be exactly false")
    for key in ("require_dry_run", "require_diff_review", "require_task_branch", "require_draft_pr"):
        if upgrade_policy.get(key) is not True:
            raise PlannerInputError(f"{label}.upgrade_policy.{key} must be exactly true")

    _require_no_secrets_or_commands(label, manifest)
    return manifest


def validate_inspection_snapshot(data: object) -> dict:
    label = "inspection-snapshot"
    snapshot = _require_exact_keys(label, data, SNAPSHOT_TOP_LEVEL_KEYS)

    if not isinstance(snapshot.get("$schema"), str) or not snapshot["$schema"]:
        raise PlannerInputError(f"{label}: '$schema' must be a non-empty string")
    _require_schema_version(f"{label}.schema_version", snapshot.get("schema_version"))

    target_project = _require_exact_keys(
        f"{label}.target_project",
        snapshot.get("target_project"),
        frozenset({"repository", "default_branch", "project_kind", "observed_commit"}),
    )
    _require_owner_name(f"{label}.target_project.repository", target_project.get("repository"))
    if not isinstance(target_project.get("default_branch"), str) or not target_project["default_branch"]:
        raise PlannerInputError(f"{label}.target_project.default_branch must be a non-empty string")
    _require_project_kind(f"{label}.target_project.project_kind", target_project.get("project_kind"))
    if not isinstance(target_project.get("observed_commit"), str) or not COMMIT_SHA_PATTERN.match(
        target_project["observed_commit"]
    ):
        raise PlannerInputError(
            f"{label}.target_project.observed_commit must be exactly 40 lowercase hexadecimal characters"
        )

    _require_unique_non_empty_strings(f"{label}.inspection_evidence", snapshot.get("inspection_evidence"))
    _require_unique_safe_paths(f"{label}.observed_paths", snapshot.get("observed_paths"))

    _require_no_secrets_or_commands(label, snapshot)
    return snapshot


def validate_identity_match(manifest: dict, snapshot: dict) -> None:
    manifest_project = manifest["target_project"]
    snapshot_project = snapshot["target_project"]
    if manifest_project["repository"] != snapshot_project["repository"]:
        raise PlannerInputError(
            "adaptation-manifest and inspection-snapshot target_project.repository must match exactly"
        )
    if manifest_project["default_branch"] != snapshot_project["default_branch"]:
        raise PlannerInputError(
            "adaptation-manifest and inspection-snapshot target_project.default_branch must match exactly"
        )
    if manifest_project["project_kind"] != snapshot_project["project_kind"]:
        raise PlannerInputError(
            "adaptation-manifest and inspection-snapshot target_project.project_kind must match exactly"
        )
    if manifest["inspection_evidence"] != snapshot["inspection_evidence"]:
        raise PlannerInputError(
            "adaptation-manifest and inspection-snapshot inspection_evidence must match exactly, "
            "including order"
        )


def _refresh_baseline(
    report_path: pathlib.Path, lifecycle_path: pathlib.Path, snapshot: dict,
    permit_growth: bool = False,
) -> dict:
    """Validate the read-only evidence that makes an existing artifact owned.

    The planner deliberately has no target-root access.  The lifecycle
    inspection is the authoritative read-only observation of the target's
    actual bytes; the retained report binds those bytes to the prior
    installation.  Both are required so a filename or a user assertion can
    never turn an unmanaged collision into an update candidate.

    `permit_growth` relaxes exactly one thing: the retained role/path set may
    be a *subset* of what this harness version renders, which is what an
    installation performed before the artifact set grew looks like.  It never
    relaxes the other direction -- a retained pair this harness does not
    render at all is still rejected, so a renamed or removed artifact, or a
    forged pair, cannot enter through this door.  Claiming fewer artifacts
    only ever grants *fewer* ownership exceptions, never more.
    """
    report = load_strict_json(report_path)
    lifecycle = load_strict_json(lifecycle_path)
    if report.get("mode") not in ("embedded-harness-installation", "embedded-harness-update", BASELINE_ATTESTATION_MODE):
        raise PlannerInputError("refresh baseline must be a completed Core-only installation or update report")
    if report.get("result") not in ("installed", "updated", "attested") or report.get("writes_completed") is not True:
        raise PlannerInputError("refresh baseline must record completed installed artifacts")
    target = report.get("target_project")
    if not isinstance(target, dict) or any(target.get(key) != snapshot["target_project"].get(key) for key in ("repository", "default_branch", "project_kind")):
        raise PlannerInputError("refresh baseline target identity must match inspection snapshot")
    source = report.get("harness_source") if report.get("mode") in ("embedded-harness-installation", BASELINE_ATTESTATION_MODE) else report.get("to_harness_source")
    if not isinstance(source, dict) or not isinstance(source.get("repository"), str) or not isinstance(source.get("version"), str) or not isinstance(source.get("commit"), str) or not COMMIT_SHA_PATTERN.match(source["commit"]):
        raise PlannerInputError("refresh baseline harness provenance is invalid")
    entries = report.get("planned_artifacts")
    if not isinstance(entries, list):
        raise PlannerInputError("refresh baseline records no installed artifacts")
    pairs = set()
    digests = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise PlannerInputError("refresh baseline artifact entry is invalid")
        role, path, digest = entry.get("role"), entry.get("target_path"), entry.get("sha256")
        if not isinstance(role, str) or not _is_safe_repo_relative_path(path) or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise PlannerInputError("refresh baseline artifact identity is invalid")
        if (role, path) in pairs or path in digests:
            raise PlannerInputError("refresh baseline artifact roles and paths must be unique")
        pairs.add((role, path)); digests[path] = digest
    selected = report.get("selected_agents")
    if not isinstance(selected, list) or not selected or any(agent not in ("claude", "codex") for agent in selected) or len(set(selected)) != len(selected):
        raise PlannerInputError("refresh baseline selected_agents is invalid")
    expected = set(_FIXED_ARTIFACTS)
    if "codex" in selected:
        expected.add(("codex-entry-adapter", "AGENTS.md"))
    if "claude" in selected:
        expected.add(("claude-entry-adapter", "CLAUDE.md"))
    # The two optional entry adapters are included above only when selected.
    expected -= {("codex-entry-adapter", "AGENTS.md"), ("claude-entry-adapter", "CLAUDE.md")}
    if "codex" in selected:
        expected.add(("codex-entry-adapter", "AGENTS.md"))
    if "claude" in selected:
        expected.add(("claude-entry-adapter", "CLAUDE.md"))
    if permit_growth:
        if not pairs or not pairs <= expected:
            raise PlannerInputError(
                "refresh baseline does not prove the authoritative Core-only role/target_path mapping: "
                "every retained role and target_path must be one this harness version still renders"
            )
    elif pairs != expected:
        raise PlannerInputError("refresh baseline does not prove the authoritative Core-only role/target_path mapping")
    if lifecycle.get("mode") != "harness-lifecycle-inspection" or lifecycle.get("result") != "healthy" or lifecycle.get("issues") != [] or lifecycle.get("target_project") != target:
        raise PlannerInputError("refresh lifecycle inspection must be healthy and match the retained installation evidence")
    observed = lifecycle.get("managed_artifacts")
    if not isinstance(observed, list):
        raise PlannerInputError("refresh lifecycle inspection has no managed artifact evidence")
    observed_digests = {item.get("target_path"): item.get("sha256") for item in observed if isinstance(item, dict)}
    if observed_digests != digests:
        raise PlannerInputError("refresh lifecycle inspection digests do not match retained installation evidence")
    return {
        "installation_report_sha256": sha256_hex(canonical_json_bytes(report)),
        "previous_harness_source": {"repository": source["repository"], "version": source["version"], "commit": source["commit"]},
        "artifact_count": len(digests),
        "managed_paths": sorted(digests),
    }


def build_plan(
    manifest: dict, snapshot: dict, manifest_digest: str, snapshot_digest: str,
    refresh_baseline: dict | None = None, permit_growth: bool = False,
) -> dict:
    managed_paths: List[str] = list(manifest["managed_paths"])
    observed_paths: List[str] = list(snapshot["observed_paths"])

    planned_actions: List[Dict[str, str]] = []
    conflicts: List[Dict[str, str]] = []
    retained_paths = set(refresh_baseline["managed_paths"]) if refresh_baseline else set()
    if refresh_baseline is not None and permit_growth:
        # Growth may only add. Dropping a path the baseline proved owned is a
        # removal, which no approved contract performs, so it stays a
        # conflict exactly as it was before this option existed.
        dropped = sorted(retained_paths - set(managed_paths))
        if dropped:
            conflicts.append({
                "managed_path": dropped[0], "observed_path": dropped[0],
                "reason": "refresh managed paths must retain every proven artifact target path",
            })
    elif refresh_baseline is not None and set(managed_paths) != retained_paths:
        missing = sorted(retained_paths - set(managed_paths))
        unexpected = sorted(set(managed_paths) - retained_paths)
        subject = missing[0] if missing else unexpected[0]
        conflicts.append({"managed_path": subject, "observed_path": subject, "reason": "refresh managed paths must exactly equal retained artifact target paths"})
    for managed_path in managed_paths:
        overlapping = [observed for observed in observed_paths if paths_overlap(managed_path, observed)]
        # Overlap identifies a possible collision, never ownership.  Only
        # the exact provenance-verified artifact path may receive the
        # refresh exception; parent, child, prefix-lookalike, and similarly
        # named paths remain ordinary conflicts.
        exact_retained_ownership = managed_path in retained_paths
        if refresh_baseline is not None and not exact_retained_ownership and not permit_growth:
            conflicts.append(
                {
                    "managed_path": managed_path,
                    "observed_path": overlapping[0] if overlapping else managed_path,
                    "reason": "refresh managed path is not an exact retained artifact target_path",
                }
            )
            continue
        unmanaged_overlaps = [
            observed for observed in overlapping
            if not (exact_retained_ownership and observed == managed_path)
        ]
        if unmanaged_overlaps:
            for observed_path in unmanaged_overlaps:
                conflicts.append(
                    {
                        "managed_path": managed_path,
                        "observed_path": observed_path,
                        "reason": "managed path overlaps an inspected snapshot path",
                    }
                )
        elif exact_retained_ownership:
            # A proven existing artifact is neither a first-install create
            # action nor a collision.  The explicit refresh_baseline field
            # records why it was omitted from both lists.
            continue
        else:
            planned_actions.append(
                {
                    "path": managed_path,
                    "action": "create-managed-path",
                    "owner": "target-project",
                    "reason": "managed path is absent from the inspected snapshot",
                }
            )

    planned_actions.sort(key=lambda item: item["path"])
    conflicts.sort(key=lambda item: (item["managed_path"], item["observed_path"]))
    blocked = len(conflicts) > 0

    harness_source = manifest["harness_source"]
    target_project = snapshot["target_project"]
    preferences = manifest["preferences"]
    ownership = manifest["ownership"]
    upgrade_policy = manifest["upgrade_policy"]

    output = {
        "$schema": PLAN_SCHEMA_REF,
        "schema_version": SCHEMA_VERSION,
        "mode": PLAN_MODE,
        "operation": PLAN_OPERATION,
        "read_only": True,
        "source": {
            "adaptation_manifest_sha256": manifest_digest,
            "inspection_snapshot_sha256": snapshot_digest,
        },
        "harness_source": {
            "repository": harness_source["repository"],
            "version": harness_source["version"],
            "commit": harness_source["commit"],
        },
        "target_project": {
            "repository": target_project["repository"],
            "default_branch": target_project["default_branch"],
            "project_kind": target_project["project_kind"],
            "observed_commit": target_project["observed_commit"],
        },
        "inspection_evidence": list(manifest["inspection_evidence"]),
        "selected_profiles": [],
        "preferences": {key: preferences[key] for key in PREFERENCE_KEYS},
        "ownership": {
            "configuration_owner": ownership["configuration_owner"],
            "rendered_files_owner": ownership["rendered_files_owner"],
        },
        "protected_resources": list(manifest["protected_resources"]),
        "managed_paths": list(manifest["managed_paths"]),
        "pilot_write_paths": list(manifest["pilot_write_paths"]),
        "planned_actions": planned_actions,
        "conflicts": conflicts,
        "blocked": blocked,
        "approval_requirements": {
            "require_diff_review": True,
            "require_task_branch": True,
            "require_draft_pr": True,
            "require_human_approval": True,
        },
        "upgrade_policy": {
            "automatic": upgrade_policy["automatic"],
            "require_dry_run": upgrade_policy["require_dry_run"],
            "require_diff_review": upgrade_policy["require_diff_review"],
            "require_task_branch": upgrade_policy["require_task_branch"],
            "require_draft_pr": upgrade_policy["require_draft_pr"],
        },
        "writes_performed": False,
    }
    if refresh_baseline is not None:
        output["refresh_baseline"] = {key: refresh_baseline[key] for key in ("installation_report_sha256", "previous_harness_source", "artifact_count")}
        output["refresh_baseline"]["retained_target_paths"] = list(refresh_baseline["managed_paths"])
        # Growth is recorded, never merely implied. A consumer checks this
        # declared list against its own arithmetic and against what it
        # independently renders, so "the plan permitted new paths" is an
        # auditable claim rather than something inferred from a count.
        output["refresh_baseline"]["added_target_paths"] = (
            sorted(set(managed_paths) - retained_paths) if permit_growth else []
        )
    return output


def render_plan(plan: dict) -> str:
    return json.dumps(plan, ensure_ascii=False, indent=2) + "\n"


def generate_plan(adaptation_manifest_path: pathlib.Path, inspection_snapshot_path: pathlib.Path, previous_installation_report: pathlib.Path | None = None, lifecycle_inspection: pathlib.Path | None = None, permit_artifact_set_growth: bool = False) -> dict:
    manifest = load_strict_json(adaptation_manifest_path)
    snapshot = load_strict_json(inspection_snapshot_path)
    validate_adaptation_manifest(manifest)
    validate_inspection_snapshot(snapshot)
    validate_identity_match(manifest, snapshot)
    manifest_digest = sha256_hex(canonical_json_bytes(manifest))
    snapshot_digest = sha256_hex(canonical_json_bytes(snapshot))
    if (previous_installation_report is None) != (lifecycle_inspection is None):
        raise PlannerInputError("refresh planning requires both previous installation report and lifecycle inspection")
    if permit_artifact_set_growth and previous_installation_report is None:
        raise PlannerInputError(
            "artifact-set growth is only meaningful for a refresh: supply the previous installation "
            "report and lifecycle inspection as well"
        )
    baseline = (
        None if previous_installation_report is None
        else _refresh_baseline(previous_installation_report, lifecycle_inspection, snapshot, permit_artifact_set_growth)
    )
    return build_plan(manifest, snapshot, manifest_digest, snapshot_digest, baseline, permit_artifact_set_growth)


class _ArgumentParser(argparse.ArgumentParser):
    """Route argument-parsing errors through the expected-error boundary.

    Plain `argparse.ArgumentParser` exits with status 2 on a parsing error,
    which collides with this planner's documented exit status 2 (valid
    blocked plan). `--help` is unaffected: it exits via `parser.exit()`
    directly, never through `error()`.
    """

    def error(self, message: str) -> None:  # type: ignore[override]
        raise PlannerInputError(f"argument error: {message}")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        description="Read-only Core-only target-project dry-run adaptation planner."
    )
    parser.add_argument("--adaptation-manifest", required=True, type=pathlib.Path)
    parser.add_argument("--inspection-snapshot", required=True, type=pathlib.Path)
    parser.add_argument("--previous-installation-report", type=pathlib.Path)
    parser.add_argument("--lifecycle-inspection", type=pathlib.Path)
    parser.add_argument(
        "--permit-artifact-set-growth", action="store_true",
        help="Allow the retained artifact set to be a subset of what this harness version renders, "
             "planning the newly rendered paths as ordinary create actions. Without this option a "
             "refresh must match the retained set exactly.",
    )
    return parser


def main(argv: List[str] | None = None) -> int:
    try:
        args = _build_arg_parser().parse_args(argv)
        plan = generate_plan(
            args.adaptation_manifest, args.inspection_snapshot, args.previous_installation_report,
            args.lifecycle_inspection, args.permit_artifact_set_growth,
        )
    except PlannerInputError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    # Write explicit UTF-8 bytes rather than `sys.stdout.write(...)`, whose
    # encoding follows the process's (possibly ASCII-restricted) configured
    # text encoding and can raise UnicodeEncodeError for valid non-ASCII
    # manifest/snapshot content (e.g. under PYTHONIOENCODING=ascii).
    sys.stdout.buffer.write(render_plan(plan).encode("utf-8"))
    sys.stdout.buffer.flush()
    return 2 if plan["blocked"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
