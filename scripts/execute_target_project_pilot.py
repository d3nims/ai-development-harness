#!/usr/bin/env python3
"""Bounded target-project pilot executor.

`evaluate_target_project_pilot.py` treats a pilot record as a target-owned
*assertion*: it checks the record's internal consistency but never verifies
that the declared branch, commits, or files actually exist.  This program
closes that gap from the other side.  It performs one bounded pilot in an
explicitly supplied target repository and emits a pilot record whose
observable fields are **observations read back from Git and the filesystem**,
not claims copied from an input.

What this program observes for itself:

- the target's origin identity, base commit, and clean worktree,
- the task branch it creates,
- every artifact it creates, re-read from disk to compute its digest,
- the resulting commit.

What this program can never observe, and therefore never asserts on its own:
external review, CI validation, specialist review, human approval, and the
other stages a person or an external system performs.  Those are carried
verbatim from the supplied pilot plan's `declared_stage_evidence`.  A declared
status is copied exactly as declared and is never upgraded to `passed`.  The
execution report separates `observed_stages` from `declared_stages` so the two
evidence classes are never confused.

The write scope is predeclared: only paths listed in the pilot plan are
created, each must exactly equal a `pilot_write_paths` entry of the bootstrap
plan, must not overlap a declared protected resource, and must not already
exist.  Directories are created only inside a declared managed path.

Dry run is the default; `--apply` is the only write-capable invocation.

Usage:

    python3 scripts/execute_target_project_pilot.py \
      --bootstrap-plan PATH \
      --target-root PATH \
      --pilot-plan PATH \
      [--pilot-record-out PATH] [--apply]

Exit status:

    0  a valid dry-run plan, or a completed pilot
    2  blocked with nothing left behind, or rolled back
    1  invalid input, identity failure, or an unrecoverable failure
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import stat
import subprocess
import sys
from typing import Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import evaluate_target_project_pilot as evaluator  # noqa: E402

SCHEMA_VERSION = 1
EXECUTION_MODE = "target-project-pilot-execution"
PILOT_PLAN_SCHEMA_REF = "../schemas/target-project-pilot-plan.schema.json"
PILOT_PLAN_MODE = "target-project-pilot-plan"
PILOT_PLAN_OPERATION = "pilot-plan"
PILOT_RECORD_SCHEMA_REF = "../schemas/target-project-pilot-record.schema.json"

# The only stages this program performs itself. Everything else is declared.
SELF_OBSERVED_STAGES = ("prepare-task-branch", "prepare-pilot")

PILOT_PLAN_TOP_LEVEL_KEYS = frozenset(
    {
        "$schema",
        "schema_version",
        "mode",
        "operation",
        "source",
        "target_project",
        "pilot_id",
        "task_branch",
        "commit_message",
        "artifact_writes",
        "declared_stage_evidence",
        "diff_review",
        "human_approval",
        "rollback_evidence",
        "production_verification",
        "owner",
    }
)


class PilotExecutionError(ValueError):
    pass


class PilotRollbackError(PilotExecutionError):
    """Raised when the target could not be returned to its pre-pilot state."""

    def __init__(self, message: str, report: dict) -> None:
        super().__init__(message)
        self.report = report


# ---------------------------------------------------------------------------
# Git
# ---------------------------------------------------------------------------


def _resolve_git_executable() -> str:
    """Resolve `git` using only PATH's absolute entries.

    A bare `"git"` argv[0] is searched for by the operating system: on
    POSIX, a `.` or empty `PATH` entry makes that search include the
    process's current directory; on Windows, `CreateProcess` searches the
    current directory before `PATH` regardless of its content. Either way,
    a file literally named `git`/`git.exe` committed inside the target
    repository can run instead of the real Git whenever this program's own
    working directory is inside that target. Resolving to an absolute path
    up front and using it as argv[0] needs no further search.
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
    raise PilotExecutionError("the git executable could not be resolved from absolute PATH entries")


def _git(target_root: pathlib.Path, *args: str) -> str:
    result = subprocess.run(
        [_resolve_git_executable(), "-C", str(target_root), *args], capture_output=True, text=True
    )
    if result.returncode:
        detail = (result.stderr or result.stdout or "").strip()
        raise PilotExecutionError(f"git {' '.join(args)} failed: {detail}")
    return result.stdout.strip()


def _remote_identity(url: str) -> str:
    value = url.removesuffix(".git")
    if value.startswith("git@") and ":" in value:
        return value.split(":", 1)[1]
    if "://" in value:
        return value.split("://", 1)[1].split("/", 1)[1]
    raise PilotExecutionError("unsupported origin remote identity")


# ---------------------------------------------------------------------------
# Pilot plan
# ---------------------------------------------------------------------------


def _require_review(label: str, value: object, statuses: Tuple[str, ...]) -> dict:
    item = evaluator._require_exact_keys(label, value, frozenset({"status", "evidence"}))
    if item.get("status") not in statuses:
        raise PilotExecutionError(f"{label}.status must be one of {list(statuses)}")
    evaluator._require_safe_prose_item(f"{label}.evidence", item.get("evidence"))
    return {"status": item["status"], "evidence": item["evidence"]}


def validate_pilot_plan(data: object) -> dict:
    label = "pilot-plan"
    plan = evaluator._require_exact_keys(label, data, PILOT_PLAN_TOP_LEVEL_KEYS)

    if plan.get("$schema") != PILOT_PLAN_SCHEMA_REF:
        raise PilotExecutionError(f"{label}.$schema must be exactly {PILOT_PLAN_SCHEMA_REF!r}")
    if plan.get("schema_version") != 1:
        raise PilotExecutionError(f"{label}.schema_version must be exactly 1")
    if plan.get("mode") != PILOT_PLAN_MODE:
        raise PilotExecutionError(f"{label}.mode must be exactly {PILOT_PLAN_MODE!r}")
    if plan.get("operation") != PILOT_PLAN_OPERATION:
        raise PilotExecutionError(f"{label}.operation must be exactly {PILOT_PLAN_OPERATION!r}")
    if plan.get("owner") != "target-project":
        raise PilotExecutionError(f"{label}.owner must be exactly 'target-project'")

    source = evaluator._require_exact_keys(
        f"{label}.source", plan.get("source"), frozenset({"bootstrap_adoption_plan_sha256"})
    )
    if not isinstance(source.get("bootstrap_adoption_plan_sha256"), str) or not evaluator.SHA256_PATTERN.match(
        source["bootstrap_adoption_plan_sha256"]
    ):
        raise PilotExecutionError(f"{label}.source.bootstrap_adoption_plan_sha256 must be a SHA-256 digest")

    target_project = evaluator._require_target_project(f"{label}.target_project", plan.get("target_project"))

    pilot_id = plan.get("pilot_id")
    if not isinstance(pilot_id, str) or len(pilot_id) > 64 or not evaluator.PILOT_ID_PATTERN.match(pilot_id):
        raise PilotExecutionError(f"{label}.pilot_id must be a bounded lowercase slug")

    task_branch = plan.get("task_branch")
    if not evaluator._is_valid_git_branch_name(task_branch):
        raise PilotExecutionError(f"{label}.task_branch must be a valid bounded Git branch name")

    commit_message = plan.get("commit_message")
    if not isinstance(commit_message, str) or not 1 <= len(commit_message) <= 512:
        raise PilotExecutionError(f"{label}.commit_message must be a bounded non-empty string")
    if any(ord(character) < 32 and character != "\n" for character in commit_message):
        raise PilotExecutionError(f"{label}.commit_message must not contain control characters")

    writes = plan.get("artifact_writes")
    if not isinstance(writes, list) or not writes:
        raise PilotExecutionError(f"{label}.artifact_writes must be a non-empty array")
    seen_roles = set()
    seen_paths = set()
    artifact_writes: List[dict] = []
    for index, raw in enumerate(writes):
        item_label = f"{label}.artifact_writes[{index}]"
        item = evaluator._require_exact_keys(item_label, raw, frozenset({"role", "target_path", "content"}))
        if item.get("role") not in evaluator.ARTIFACT_ROLE_ENUM:
            raise PilotExecutionError(f"{item_label}.role is not a supported artifact role")
        if not evaluator._is_safe_repo_relative_file_path(item.get("target_path")):
            raise PilotExecutionError(f"{item_label}.target_path must be a safe repository-relative file path")
        content = item.get("content")
        if not isinstance(content, str) or len(content) > 65536:
            raise PilotExecutionError(f"{item_label}.content must be a bounded string")
        if item["role"] in seen_roles:
            raise PilotExecutionError(f"{item_label}.role is declared more than once")
        if item["target_path"] in seen_paths:
            raise PilotExecutionError(f"{item_label}.target_path is declared more than once")
        seen_roles.add(item["role"])
        seen_paths.add(item["target_path"])
        artifact_writes.append({"role": item["role"], "target_path": item["target_path"], "content": content})

    declared = plan.get("declared_stage_evidence")
    if not isinstance(declared, list):
        raise PilotExecutionError(f"{label}.declared_stage_evidence must be an array")
    declared_stage_evidence: List[dict] = []
    seen_stages = set()
    for index, raw in enumerate(declared):
        item_label = f"{label}.declared_stage_evidence[{index}]"
        item = evaluator._require_exact_keys(item_label, raw, frozenset({"stage", "status", "evidence"}))
        if item.get("stage") not in evaluator.STAGE_ID_ENUM:
            raise PilotExecutionError(f"{item_label}.stage is not a supported adoption stage")
        if item.get("status") not in ("passed", "failed", "not-performed"):
            raise PilotExecutionError(f"{item_label}.status is not supported")
        evaluator._require_safe_prose_item(f"{item_label}.evidence", item.get("evidence"))
        if item["stage"] in SELF_OBSERVED_STAGES:
            raise PilotExecutionError(
                f"{item_label}.stage {item['stage']!r} is performed and observed by this program "
                "and must not be declared"
            )
        if item["stage"] in seen_stages:
            raise PilotExecutionError(f"{item_label}.stage is declared more than once")
        seen_stages.add(item["stage"])
        declared_stage_evidence.append(
            {"stage": item["stage"], "status": item["status"], "evidence": item["evidence"]}
        )

    return {
        "source": {"bootstrap_adoption_plan_sha256": source["bootstrap_adoption_plan_sha256"]},
        "target_project": target_project,
        "pilot_id": pilot_id,
        "task_branch": task_branch,
        "commit_message": commit_message,
        "artifact_writes": artifact_writes,
        "declared_stage_evidence": declared_stage_evidence,
        "diff_review": _require_review(
            f"{label}.diff_review", plan.get("diff_review"), ("approved", "rejected", "not-performed")
        ),
        "human_approval": _require_review(
            f"{label}.human_approval", plan.get("human_approval"), ("approved", "rejected", "not-performed")
        ),
        "rollback_evidence": _require_review(
            f"{label}.rollback_evidence", plan.get("rollback_evidence"), ("provided", "not-required", "missing")
        ),
        "production_verification": _require_review(
            f"{label}.production_verification",
            plan.get("production_verification"),
            ("provided", "not-required", "missing"),
        ),
    }


# ---------------------------------------------------------------------------
# Write-scope checks
# ---------------------------------------------------------------------------


def _check_write_scope(bootstrap: dict, pilot_plan: dict) -> List[dict]:
    """Refuse any write the bootstrap plan did not authorise."""
    conflicts: List[dict] = []
    paths = [item["target_path"] for item in pilot_plan["artifact_writes"]]

    for item in pilot_plan["artifact_writes"]:
        path = item["target_path"]
        if path not in bootstrap["pilot_write_paths"]:
            conflicts.append(
                {
                    "code": "artifact-path-outside-pilot-write-scope",
                    "subject": path,
                    "reason": "the declared write path is not an exact declared Pilot write path of the bootstrap plan",
                }
            )
        for protected in bootstrap["protected_resources"]:
            if evaluator.paths_overlap(path, protected):
                conflicts.append(
                    {
                        "code": "artifact-path-protected-overlap",
                        "subject": path,
                        "reason": "the declared write path overlaps a declared protected resource",
                    }
                )

    for i in range(len(paths)):
        for j in range(i + 1, len(paths)):
            if evaluator.paths_overlap(paths[i], paths[j]):
                conflicts.append(
                    {
                        "code": "artifact-path-overlap",
                        "subject": min(paths[i], paths[j]),
                        "reason": "two declared write paths overlap",
                    }
                )

    declared_roles = {item["role"] for item in pilot_plan["artifact_writes"]}
    for role in bootstrap["required_roles"]:
        if role not in declared_roles:
            conflicts.append(
                {
                    "code": "artifact-role-missing",
                    "subject": role,
                    "reason": "the bootstrap plan requires this artifact role but the pilot plan declares no write for it",
                }
            )
    for role in sorted(declared_roles):
        if role not in set(bootstrap["required_roles"]):
            conflicts.append(
                {
                    "code": "artifact-role-extra",
                    "subject": role,
                    "reason": "the pilot plan declares a write for a role the bootstrap plan does not require",
                }
            )

    required_declared = set(bootstrap["required_stages"]) - set(SELF_OBSERVED_STAGES)
    supplied = {item["stage"] for item in pilot_plan["declared_stage_evidence"]}
    for stage in sorted(required_declared - supplied):
        conflicts.append(
            {
                "code": "stage-evidence-missing",
                "subject": stage,
                "reason": "the bootstrap plan requires this stage but the pilot plan declares no evidence for it",
            }
        )
    conflicts.sort(key=lambda item: (item["code"], item["subject"]))
    return conflicts


IS_WINDOWS = os.name == "nt"
# Mirrors install_embedded_harness's Windows leaf rules. Win32 path parsing
# resolves reserved device names regardless of extension ("NUL.md"), and ":"
# names an alternate data stream that also materialises its backing file, so
# one declared path would make two filesystem changes rollback cannot see.
_WINDOWS_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{prefix}{digit}" for prefix in ("COM", "LPT") for digit in "0123456789¹²³"}
)
_WINDOWS_FORBIDDEN_CHARACTERS = frozenset('<>:"|?*')


def _is_plain_windows_name(name: str) -> bool:
    return not (
        any(char in _WINDOWS_FORBIDDEN_CHARACTERS or ord(char) < 0x20 for char in name)
        or name.endswith((".", " "))
        or name.split(".", 1)[0].rstrip(" ").upper() in _WINDOWS_RESERVED_STEMS
    )


def _is_link_or_reparse_point(path: pathlib.Path) -> bool:
    """True for a symlink, or on Windows any reparse point (a junction
    included), at `path` itself without following it; False if absent."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(getattr(info, "st_file_attributes", 0) & reparse_flag)


def _check_existing_paths(target_root: pathlib.Path, pilot_plan: dict) -> List[dict]:
    conflicts: List[dict] = []
    for item in pilot_plan["artifact_writes"]:
        parts = pathlib.PurePosixPath(item["target_path"]).parts
        if IS_WINDOWS and not all(_is_plain_windows_name(part) for part in parts):
            conflicts.append(
                {
                    "code": "target-path-conflict",
                    "subject": item["target_path"],
                    "reason": "a declared path component is not a plain Windows file name "
                    "(alternate data stream, reserved device name, forbidden character, or trailing dot or space)",
                }
            )
            continue
        # Artifact creation follows any link in a parent directory on every
        # platform (O_NOFOLLOW guards only the leaf), so a linked parent could
        # redirect the write outside the target. Refuse it before any write.
        parent = target_root
        linked_parent = False
        for part in pathlib.PurePosixPath(item["target_path"]).parent.parts:
            parent = parent / part
            if _is_link_or_reparse_point(parent):
                linked_parent = True
                break
        if linked_parent:
            conflicts.append(
                {
                    "code": "target-path-conflict",
                    "subject": item["target_path"],
                    "reason": "a symlink, junction, or other reparse point occupies a parent directory of the declared pilot path",
                }
            )
            continue
        candidate = target_root / item["target_path"]
        # lexists sees the directory entry itself, so a dangling symlink and,
        # on Windows, a dangling junction (which Path.is_symlink misses) both
        # count as occupied. exists() alone follows the link and reports False.
        if os.path.lexists(candidate):
            conflicts.append(
                {
                    "code": "target-path-conflict",
                    "subject": item["target_path"],
                    "reason": "an existing file, directory, or symlink occupies the declared pilot path",
                }
            )
    return conflicts


def _verify_target_identity(target_root: pathlib.Path, bootstrap: dict, pilot_plan: dict) -> None:
    if _remote_identity(_git(target_root, "remote", "get-url", "origin")) != bootstrap["target_project"]["repository"]:
        raise PilotExecutionError("target origin does not match the bootstrap plan's target project")
    if pilot_plan["target_project"] != bootstrap["target_project"]:
        raise PilotExecutionError("pilot-plan.target_project does not match bootstrap-plan.target_project")
    head = _git(target_root, "rev-parse", "HEAD")
    if head != bootstrap["target_project"]["observed_commit"]:
        raise PilotExecutionError(
            "target HEAD does not equal bootstrap-plan.target_project.observed_commit; "
            "the pilot must start from the inspected commit"
        )
    if pilot_plan["task_branch"] == bootstrap["target_project"]["default_branch"]:
        raise PilotExecutionError("pilot-plan.task_branch must not be the target's default branch")


# ---------------------------------------------------------------------------
# Stage evidence assembly
# ---------------------------------------------------------------------------


def _observed_stage_evidence(stage: str, pilot_plan: dict, result: dict) -> dict:
    if stage == "prepare-task-branch":
        return {
            "stage": stage,
            "status": "passed",
            "evidence": f"observed task branch {pilot_plan['task_branch']} created from base commit {result['base_commit']}",
        }
    return {
        "stage": stage,
        "status": "passed",
        "evidence": (
            f"observed {len(result['artifact_observations'])} predeclared artifact(s) created and "
            f"committed as {result['result_commit']}"
        ),
    }


def _assemble_stage_evidence(bootstrap: dict, pilot_plan: dict, result: dict) -> List[dict]:
    """Emit stage evidence in the bootstrap plan's required order.

    Self-performed stages carry observed evidence; every other stage carries
    the target's declaration verbatim.
    """
    declared_by_stage = {item["stage"]: item for item in pilot_plan["declared_stage_evidence"]}
    evidence: List[dict] = []
    for stage in bootstrap["required_stages"]:
        if stage in SELF_OBSERVED_STAGES:
            evidence.append(_observed_stage_evidence(stage, pilot_plan, result))
        elif stage in declared_by_stage:
            evidence.append(dict(declared_by_stage[stage]))
    return evidence


def _build_pilot_record(bootstrap: dict, pilot_plan: dict, result: dict) -> dict:
    return {
        "$schema": PILOT_RECORD_SCHEMA_REF,
        "schema_version": 1,
        "mode": "target-project-pilot-record",
        "operation": "evidence-record",
        "source": {"bootstrap_adoption_plan_sha256": pilot_plan["source"]["bootstrap_adoption_plan_sha256"]},
        "target_project": dict(bootstrap["target_project"]),
        "pilot_id": pilot_plan["pilot_id"],
        "task_branch": pilot_plan["task_branch"],
        "base_commit": result["base_commit"],
        "result_commit": result["result_commit"],
        "artifact_observations": list(result["artifact_observations"]),
        "stage_evidence": _assemble_stage_evidence(bootstrap, pilot_plan, result),
        "diff_review": dict(pilot_plan["diff_review"]),
        "human_approval": dict(pilot_plan["human_approval"]),
        "rollback_evidence": dict(pilot_plan["rollback_evidence"]),
        "production_verification": dict(pilot_plan["production_verification"]),
        "pilot_writes_performed": True,
        "installation_performed": False,
        "deployment_performed": False,
        "production_access_performed": False,
        "owner": "target-project",
    }


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _build_report(bootstrap: dict, pilot_plan: dict, apply_mode: bool) -> dict:
    declared_stages = [
        stage
        for stage in bootstrap["required_stages"]
        if stage not in SELF_OBSERVED_STAGES
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": EXECUTION_MODE,
        "operation": "apply" if apply_mode else "dry-run",
        "dry_run": not apply_mode,
        "source": {"bootstrap_adoption_plan_sha256": pilot_plan["source"]["bootstrap_adoption_plan_sha256"]},
        "target_project": dict(bootstrap["target_project"]),
        "pilot_id": pilot_plan["pilot_id"],
        "task_branch": pilot_plan["task_branch"],
        "planned_writes": [
            {"role": item["role"], "target_path": item["target_path"]}
            for item in pilot_plan["artifact_writes"]
        ],
        "evidence_scope": {
            "observed_stages": [s for s in bootstrap["required_stages"] if s in SELF_OBSERVED_STAGES],
            "declared_stages": declared_stages,
            "note": (
                "observed_stages were performed and read back by this program; declared_stages are "
                "target-project assertions carried verbatim and never upgraded"
            ),
        },
        "conflicts": [],
        "blocked": False,
        "writes_attempted": False,
        "writes_completed": False,
        "rollback_attempted": False,
        "rollback_completed": False,
        "result": "pilot-planned",
        "pilot_record": None,
        "installation_performed": False,
        "target_git_push_performed": False,
        "target_pull_request_created": False,
        "deployment_performed": False,
        "production_access_performed": False,
        "owner": "target-project",
    }


def _blocked(report: dict, conflicts: List[dict]) -> Tuple[dict, int]:
    report["conflicts"] = conflicts
    report["blocked"] = True
    report["result"] = "blocked"
    return report, 2


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------


def _exclusive_create_flags() -> int:
    """Flags for creating one pilot artifact that must not already exist.

    Windows has no ``O_NOFOLLOW`` or ``O_CLOEXEC``. There ``O_CREAT | O_EXCL``
    maps to ``CreateFile(CREATE_NEW)``, which refuses a leaf that already
    exists. How it treats a *dangling* symlink or junction at the leaf is not
    something this program relies on: ``_check_existing_paths`` refuses any
    directory entry at a declared path, links included, before the first
    write. ``O_BINARY`` keeps the written bytes exactly as declared (no newline
    translation) and ``O_NOINHERIT`` keeps the descriptor out of child
    processes, the Windows counterpart of ``O_CLOEXEC``.
    """
    if os.name == "nt":
        return os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_BINARY | os.O_NOINHERIT
    return os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC


def _create_artifacts(
    target_root: pathlib.Path,
    pilot_plan: dict,
    created_files: List[pathlib.Path],
    created_dirs: List[pathlib.Path],
) -> List[dict]:
    """Create each predeclared artifact and read it back to observe its digest.

    `created_files` and `created_dirs` are the caller's lists, appended to as
    each item is made, so a failure part-way through still leaves rollback a
    complete account of what exists."""
    observations: List[dict] = []
    for item in pilot_plan["artifact_writes"]:
        destination = target_root / item["target_path"]
        current = target_root
        for part in pathlib.PurePosixPath(item["target_path"]).parent.parts:
            current = current / part
            if not current.exists():
                current.mkdir()
                created_dirs.append(current)
        payload = item["content"].encode("utf-8")
        fd = os.open(destination, _exclusive_create_flags(), 0o644)
        created_files.append(destination)
        try:
            offset = 0
            while offset < len(payload):
                offset += os.write(fd, payload[offset:])
            os.fsync(fd)
        finally:
            os.close(fd)
        observed = destination.read_bytes()
        observations.append(
            {
                "role": item["role"],
                "target_path": item["target_path"],
                "operation": "create",
                "content_sha256": evaluator.sha256_hex(observed),
                "status": "observed",
                "owner": "target-project",
            }
        )
    return observations


def _rollback(
    target_root: pathlib.Path,
    original_branch: str,
    base_commit: str,
    task_branch: Optional[str],
    created_files: Sequence[pathlib.Path],
    created_dirs: Sequence[pathlib.Path],
    committed: bool,
) -> Tuple[bool, List[str]]:
    """Return the target to its pre-pilot state, touching only what we made."""
    failures: List[str] = []
    if committed:
        try:
            _git(target_root, "reset", "--hard", base_commit)
        except PilotExecutionError:
            failures.append("git reset to base commit")
    for path in reversed(list(created_files)):
        try:
            if path.exists() or path.is_symlink():
                path.unlink()
        except OSError:
            failures.append(str(path))
    for directory in reversed(list(created_dirs)):
        try:
            if directory.exists() and not any(directory.iterdir()):
                directory.rmdir()
        except OSError:
            failures.append(str(directory))
    if task_branch:
        try:
            if _git(target_root, "branch", "--show-current") == task_branch:
                _git(target_root, "checkout", "-q", original_branch)
            _git(target_root, "branch", "-q", "-D", task_branch)
        except PilotExecutionError:
            failures.append(f"remove task branch {task_branch}")
    return (not failures), failures


def _apply_pilot(
    target_root: pathlib.Path, bootstrap: dict, pilot_plan: dict, report: dict
) -> Tuple[dict, int]:
    report["writes_attempted"] = True
    original_branch = _git(target_root, "branch", "--show-current")
    base_commit = _git(target_root, "rev-parse", "HEAD")
    task_branch = pilot_plan["task_branch"]

    existing = _git(target_root, "branch", "--list", task_branch)
    if existing:
        report["writes_attempted"] = False
        return _blocked(
            report,
            [
                {
                    "code": "task-branch-exists",
                    "subject": task_branch,
                    "reason": "the declared pilot task branch already exists; choose an unused branch",
                }
            ],
        )

    created_files: List[pathlib.Path] = []
    created_dirs: List[pathlib.Path] = []
    branch_created = False
    committed = False
    try:
        _git(target_root, "checkout", "-q", "-b", task_branch)
        branch_created = True

        observations = _create_artifacts(target_root, pilot_plan, created_files, created_dirs)

        _git(target_root, "add", "--", *[item["target_path"] for item in pilot_plan["artifact_writes"]])
        _git(target_root, "commit", "-q", "-m", pilot_plan["commit_message"])
        committed = True
        result_commit = _git(target_root, "rev-parse", "HEAD")

        if result_commit == base_commit:
            raise PilotExecutionError("the pilot commit did not advance HEAD")
        if _git(target_root, "status", "--porcelain=v1"):
            raise PilotExecutionError("the target worktree is not clean after the pilot commit")

        committed_paths = set(
            _git(target_root, "diff", "--name-only", f"{base_commit}..{result_commit}").splitlines()
        )
        if committed_paths != {item["target_path"] for item in pilot_plan["artifact_writes"]}:
            raise PilotExecutionError("the pilot commit does not contain exactly the predeclared write scope")

        result = {
            "base_commit": base_commit,
            "result_commit": result_commit,
            "artifact_observations": observations,
        }
        record = _build_pilot_record(bootstrap, pilot_plan, result)
    except BaseException as exc:
        report["rollback_attempted"] = True
        completed, failures = _rollback(
            target_root,
            original_branch,
            base_commit,
            task_branch if branch_created else None,
            created_files,
            created_dirs,
            committed,
        )
        report["rollback_completed"] = completed
        report["result"] = "rolled-back"
        report["blocked"] = True
        report["conflicts"] = [
            {
                "code": "pilot-execution-failed",
                "subject": failures[0] if failures else task_branch,
                "reason": str(exc),
            }
        ]
        if not completed:
            raise PilotRollbackError("the target could not be returned to its pre-pilot state", report) from exc
        return report, 2

    report["writes_completed"] = True
    report["result"] = "pilot-performed"
    report["pilot_record"] = record
    return report, 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def execute(
    bootstrap_plan: pathlib.Path,
    target_root: pathlib.Path,
    pilot_plan_path: pathlib.Path,
    apply: bool = False,
) -> Tuple[dict, int]:
    bootstrap_data = evaluator.load_strict_json(bootstrap_plan)
    bootstrap = evaluator.validate_bootstrap_plan(bootstrap_data)
    if bootstrap["blocked"]:
        raise PilotExecutionError("--bootstrap-plan is blocked; a blocked plan authorises no pilot")

    pilot_plan = validate_pilot_plan(evaluator.load_strict_json(pilot_plan_path))
    bootstrap_digest = evaluator.sha256_hex(evaluator.canonical_json_bytes(bootstrap_data))
    if pilot_plan["source"]["bootstrap_adoption_plan_sha256"] != bootstrap_digest:
        raise PilotExecutionError(
            "pilot-plan.source.bootstrap_adoption_plan_sha256 does not match the supplied bootstrap plan"
        )

    if not target_root.is_dir():
        raise PilotExecutionError(f"--target-root is not a directory: {target_root}")
    _verify_target_identity(target_root, bootstrap, pilot_plan)

    report = _build_report(bootstrap, pilot_plan, apply)

    conflicts = _check_write_scope(bootstrap, pilot_plan) + _check_existing_paths(target_root, pilot_plan)
    if conflicts:
        return _blocked(report, conflicts)

    if _git(target_root, "status", "--porcelain=v1"):
        return _blocked(
            report,
            [
                {
                    "code": "target-worktree-dirty",
                    "subject": bootstrap["target_project"]["repository"],
                    "reason": "a pilot requires a clean target worktree",
                }
            ],
        )

    if not apply:
        return report, 0
    return _apply_pilot(target_root, bootstrap, pilot_plan, report)


def render_report(report: dict) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2) + "\n"


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise PilotExecutionError(f"argument error: {message}")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(description="Perform one bounded, predeclared target-project pilot.")
    parser.add_argument("--bootstrap-plan", required=True, type=pathlib.Path)
    parser.add_argument("--target-root", required=True, type=pathlib.Path)
    parser.add_argument("--pilot-plan", required=True, type=pathlib.Path)
    parser.add_argument("--pilot-record-out", type=pathlib.Path)
    parser.add_argument("--apply", action="store_true")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    try:
        args = _build_arg_parser().parse_args(argv)
        report, status = execute(args.bootstrap_plan, args.target_root, args.pilot_plan, args.apply)
    except PilotRollbackError as exc:
        sys.stdout.buffer.write(render_report(exc.report).encode("utf-8"))
        sys.stdout.buffer.flush()
        print(str(exc), file=sys.stderr)
        return 1
    except (PilotExecutionError, evaluator.EvaluatorInputError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.pilot_record_out is not None and report["pilot_record"] is not None:
        args.pilot_record_out.write_bytes(
            (json.dumps(report["pilot_record"], ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        )
    sys.stdout.buffer.write(render_report(report).encode("utf-8"))
    sys.stdout.buffer.flush()
    return status


if __name__ == "__main__":
    raise SystemExit(main())
