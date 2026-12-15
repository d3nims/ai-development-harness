#!/usr/bin/env python3
"""Read-only lifecycle inspection for one installed harness baseline.

The baseline is normally a retained report an earlier successful operation
printed. A target that no longer has that stdout is not therefore
uninspectable: every successful installation and update also leaves durable
evidence inside `.ai-harness-installation.json`, and this program can inspect
from that retained evidence when no report is supplied.

The two baselines are not equally strong, and this program never pretends
otherwise. A supplied report was written outside the target, so it can record
the installation record's own digest. The retained baseline lives inside that
record, and no file can contain its own hash, so inspecting from it leaves
exactly one artifact self-asserted. The report names which baseline was used
and which artifacts, if any, the baseline could not cover.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import subprocess
import sys
from typing import Dict, Iterable, List, Tuple

BASELINE_ATTESTATION_MODE = "embedded-harness-baseline-attestation"
RETAINED_BASELINE_MODE = "durable-core-only-installation-baseline"
INSTALLATION_RECORD_LEAF = ".ai-harness-installation.json"


class LifecycleInputError(ValueError):
    pass


def _strict_json(path: pathlib.Path) -> dict:
    def duplicates(pairs: Iterable[Tuple[str, object]]) -> dict:
        result: Dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise LifecycleInputError(f"{path.name}: duplicate key")
            result[key] = value
        return result
    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=duplicates)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LifecycleInputError(f"{path.name}: invalid JSON") from exc


def _safe_path(value: object) -> str:
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise LifecycleInputError("installation report artifact path is invalid")
    parts = value.split("/")
    if any(part in {"", ".", ".."} or "\x00" in part for part in parts):
        raise LifecycleInputError("installation report artifact path is unsafe")
    return value


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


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
    raise LifecycleInputError("target root must be a readable Git worktree")


def _git(root: pathlib.Path, *args: str) -> str:
    completed = subprocess.run([_resolve_git_executable(), "-C", str(root), *args], capture_output=True, text=True)
    if completed.returncode:
        raise LifecycleInputError("target root must be a readable Git worktree")
    return completed.stdout.strip()


def _remote_identity(url: str) -> str:
    clean = url.removesuffix(".git")
    if clean.startswith("git@") and ":" in clean:
        return clean.split(":", 1)[1]
    if "://" in clean and "/" in clean.split("://", 1)[1]:
        return clean.split("://", 1)[1].split("/", 1)[1]
    raise LifecycleInputError("target origin is not an owner/name remote")


def _artifacts(report: dict) -> tuple[dict, List[dict]]:
    mode = report.get("mode")
    if mode not in {"embedded-harness-installation", "embedded-harness-update", "python-profile-installation", BASELINE_ATTESTATION_MODE, RETAINED_BASELINE_MODE}:
        raise LifecycleInputError("unsupported installation report mode")
    expected_result = "updated" if mode == "embedded-harness-update" else "attested" if mode == BASELINE_ATTESTATION_MODE else "installed"
    if mode == RETAINED_BASELINE_MODE:
        # Retained evidence a past successful operation left inside the
        # target, not a report describing an operation this input performed,
        # so it carries no `writes_completed` of its own. Demanding one here
        # would only be satisfiable by fabricating it.
        if report.get("result") != expected_result:
            raise LifecycleInputError("retained installation baseline does not record a completed installation")
    elif report.get("result") != expected_result or report.get("writes_completed") is not True:
        raise LifecycleInputError("only a successful completed installation or update report is inspectable")
    if mode == "embedded-harness-update":
        for name in ("from_harness_source", "to_harness_source"):
            source = report.get(name)
            if not isinstance(source, dict) or set(source) != {"repository", "version", "commit"}:
                raise LifecycleInputError(f"update report {name} is invalid")
            if not isinstance(source["repository"], str) or not source["repository"]:
                raise LifecycleInputError(f"update report {name} repository is invalid")
            if not isinstance(source["version"], str) or not source["version"]:
                raise LifecycleInputError(f"update report {name} version is invalid")
            if not isinstance(source["commit"], str) or len(source["commit"]) != 40 or any(char not in "0123456789abcdef" for char in source["commit"]):
                raise LifecycleInputError(f"update report {name} commit is invalid")
    if mode == BASELINE_ATTESTATION_MODE:
        if report.get("baseline_kind") != "retained-installation-evidence":
            raise LifecycleInputError("baseline attestation kind is invalid")
        source = report.get("harness_source")
        if not isinstance(source, dict) or set(source) != {"repository", "version", "commit"}:
            raise LifecycleInputError("baseline attestation provenance is invalid")
        retained = report.get("retained_record_sha256")
        if not isinstance(retained, dict) or set(retained) != {"installation", "provenance", "adaptation"}:
            raise LifecycleInputError("baseline attestation retained record evidence is invalid")
        if any(not isinstance(digest, str) or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest) for digest in retained.values()):
            raise LifecycleInputError("baseline attestation retained record evidence is invalid")
    target = report.get("target_project")
    if not isinstance(target, dict) or not isinstance(target.get("repository"), str):
        raise LifecycleInputError("installation report target identity is invalid")
    entries = report.get("planned_artifacts")
    if not isinstance(entries, list) or not entries:
        raise LifecycleInputError("installation report has no planned artifacts")
    results = []
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise LifecycleInputError("installation report artifact is invalid")
        path = _safe_path(entry.get("target_path")); sha = entry.get("sha256")
        role = entry.get("role", entry.get("category", "artifact"))
        if path in seen or not isinstance(role, str) or not role or not isinstance(sha, str) or len(sha) != 64 or any(char not in "0123456789abcdef" for char in sha):
            raise LifecycleInputError("installation report artifact identity is invalid")
        seen.add(path); results.append({"target_path": path, "sha256": sha, "role": role})
    return target, sorted(results, key=lambda value: value["target_path"])


def _retained_baseline(target_root: pathlib.Path) -> dict:
    """Read the durable baseline a successful operation left in the target.

    Returns it in the same shape `_artifacts` consumes, so the retained and
    supplied paths converge on one validation boundary rather than growing a
    second, parallel set of checks that could drift apart.
    """
    record_path = target_root / INSTALLATION_RECORD_LEAF
    if record_path.is_symlink() or not record_path.is_file():
        raise LifecycleInputError(
            f"{INSTALLATION_RECORD_LEAF} is absent or is not a regular file: supply --installation-report"
        )
    record = _strict_json(record_path)
    if record.get("record") != "installation":
        raise LifecycleInputError(f"{INSTALLATION_RECORD_LEAF} is not a Core-only installation record")
    baseline = record.get("lifecycle_baseline")
    if not isinstance(baseline, dict) or baseline.get("mode") != RETAINED_BASELINE_MODE:
        raise LifecycleInputError(
            f"{INSTALLATION_RECORD_LEAF} retains no durable lifecycle baseline: it predates that evidence "
            "and must be inspected from a supplied report or a baseline attestation"
        )
    entries = baseline.get("artifacts")
    if not isinstance(entries, list) or not entries:
        raise LifecycleInputError("retained installation baseline records no artifacts")
    return {
        "mode": RETAINED_BASELINE_MODE,
        "result": baseline.get("result"),
        "target_project": baseline.get("target_project"),
        "planned_artifacts": entries,
    }


def inspect(target_root: pathlib.Path, installation_report: pathlib.Path | None = None) -> dict:
    if installation_report is None:
        report = _retained_baseline(target_root)
    else:
        report = _strict_json(installation_report)
    target, artifacts = _artifacts(report)
    try:
        root_info = target_root.lstat()
    except OSError as exc:
        raise LifecycleInputError("target root is unavailable") from exc
    if not target_root.is_dir() or target_root.is_symlink():
        raise LifecycleInputError("target root must be a real directory")
    if _remote_identity(_git(target_root, "remote", "get-url", "origin")) != target["repository"]:
        raise LifecycleInputError("target origin does not match installation report")
    issues = []
    for artifact in artifacts:
        parts = artifact["target_path"].split("/"); parent = target_root
        unsafe_parent = False
        for component in parts[:-1]:
            parent = parent / component
            try:
                parent_info = parent.lstat()
            except FileNotFoundError:
                issues.append({"code": "managed-artifact-parent-missing", "target_path": artifact["target_path"], "reason": "recorded artifact parent is absent"}); unsafe_parent = True; break
            if parent.is_symlink() or not parent.is_dir():
                issues.append({"code": "managed-artifact-parent-unsafe", "target_path": artifact["target_path"], "reason": "recorded artifact parent is not a real directory"}); unsafe_parent = True; break
        if unsafe_parent:
            continue
        path = parent / parts[-1]
        try:
            info = path.lstat()
        except FileNotFoundError:
            issues.append({"code": "managed-artifact-missing", "target_path": artifact["target_path"], "reason": "recorded installed artifact is absent"}); continue
        if not path.is_file() or path.is_symlink():
            issues.append({"code": "managed-artifact-not-regular-file", "target_path": artifact["target_path"], "reason": "recorded artifact is not a regular non-symlink file"}); continue
        try:
            actual = _sha256(path.read_bytes())
        except OSError:
            issues.append({"code": "managed-artifact-unreadable", "target_path": artifact["target_path"], "reason": "recorded artifact cannot be read"}); continue
        if actual != artifact["sha256"]:
            issues.append({"code": "managed-artifact-digest-drift", "target_path": artifact["target_path"], "reason": "recorded artifact digest differs from installation record"})
    dirty = bool(_git(target_root, "status", "--porcelain=v1"))
    if dirty:
        issues.append({"code": "target-worktree-dirty", "target_path": "<worktree>", "reason": "lifecycle mutation must not proceed from a dirty target worktree"})
    issues.sort(key=lambda item: (item["code"], item["target_path"]))
    healthy = not issues
    # A file cannot contain its own hash, so a baseline read out of the
    # installation record covers every artifact except that record. Naming
    # the gap keeps a weaker baseline from reading as an equally strong one.
    covered = {artifact["target_path"] for artifact in artifacts}
    self_asserted = (
        [INSTALLATION_RECORD_LEAF]
        if installation_report is None and INSTALLATION_RECORD_LEAF not in covered
        else []
    )
    return {"schema_version": 1, "mode": "harness-lifecycle-inspection", "operation": "dry-run", "read_only": True, "target_project": target, "source_installation_mode": report["mode"], "baseline_source": "retained-installation-record" if installation_report is None else "supplied-report", "self_asserted_artifacts": self_asserted, "managed_artifacts": artifacts, "issues": issues, "result": "healthy" if healthy else "drifted", "repair_plan": [] if healthy else [{"action": "require-separate-approved-repair-task", "target_path": issue["target_path"], "reason": issue["reason"]} for issue in issues], "writes_performed": False, "target_git_commit_performed": False, "target_git_push_performed": False, "deployment_performed": False, "production_runtime_verified": False}


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only inspection of installed harness artifacts.")
    parser.add_argument("--target-root", required=True, type=pathlib.Path)
    parser.add_argument(
        "--installation-report", required=False, default=None, type=pathlib.Path,
        help="Retained report from an earlier successful operation. When omitted, the durable baseline "
             "inside the target's installation record is used instead, leaving that record self-asserted.",
    )
    try:
        output = inspect(**vars(parser.parse_args(argv)))
    except LifecycleInputError as exc:
        print(str(exc), file=sys.stderr); return 1
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0 if output["result"] == "healthy" else 2


if __name__ == "__main__":
    raise SystemExit(main())
