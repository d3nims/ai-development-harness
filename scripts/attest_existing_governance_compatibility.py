#!/usr/bin/env python3
"""Read-only attestation for a target that retains its own governance.

This is intentionally not an installer.  It never renders, overwrites, merges,
or records target files.  Its only job is to bind one clean target task branch
to the existing direct-agent readiness contract and report the digests of the
target-owned governance files that satisfied it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import subprocess
import sys
from typing import Any


REQUIRED_PATHS = (
    "PROJECT_RULES.md",
    "AGENTS.md",
    "CLAUDE.md",
    ".ai-harness-SECURITY_BOUNDARIES.md",
    ".ai-harness-VALIDATION.md",
    ".ai-harness-DELIVERY.md",
)


class AttestationError(ValueError):
    """The supplied repository identity or attestation input is unsafe."""


def _resolve_git_executable() -> str:
    """Resolve `git` using only the real environment's absolute `PATH`
    entries, never a literal `"git"` argv[0].

    A bare `"git"` argv[0] is searched for by the operating system: on
    POSIX, a `.` or empty `PATH` entry makes that search include the
    process's current directory; on Windows, `CreateProcess` searches the
    current directory before `PATH` regardless of its content -- and
    regardless of what `PATH` the *child* is given via `env=`, since that
    only governs the child's own view of `PATH`, not how the OS locates the
    child executable itself. Either way, a file literally named
    `git`/`git.exe` committed inside the target repository can run instead
    of the real Git whenever this program's own working directory is inside
    that target. Resolving to an absolute path up front and using it as
    argv[0] needs no further search.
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
    raise AttestationError("the git executable could not be resolved from absolute PATH entries")


def _git(root: pathlib.Path, *args: str) -> str:
    completed = subprocess.run(
        [_resolve_git_executable(), "-C", str(root), *args],
        check=False,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "GIT_OPTIONAL_LOCKS": "0"},
    )
    if completed.returncode != 0:
        raise AttestationError(f"git {' '.join(args)} failed")
    return completed.stdout


def _git_bytes(root: pathlib.Path, *args: str) -> bytes:
    completed = subprocess.run(
        [_resolve_git_executable(), "-C", str(root), *args],
        check=False,
        capture_output=True,
        env={"PATH": "/usr/bin:/bin", "GIT_OPTIONAL_LOCKS": "0"},
    )
    if completed.returncode != 0:
        raise AttestationError(f"git {' '.join(args)} failed")
    return completed.stdout


def _repository_identity(remote: str) -> str:
    value = remote.strip()
    if value.endswith(".git"):
        value = value[:-4]
    if value.startswith("git@github.com:"):
        value = value.removeprefix("git@github.com:")
    elif value.startswith("https://github.com/"):
        value = value.removeprefix("https://github.com/")
    if value.count("/") != 1 or any(not part for part in value.split("/")):
        raise AttestationError("origin must identify one GitHub owner/repository")
    return value


def _required_file_digest(target_root: pathlib.Path, relative_path: str) -> str:
    path = target_root / relative_path
    if path.is_symlink() or not path.is_file():
        raise AttestationError(f"required target-owned governance file is missing or unsafe: {relative_path}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _harness_source(harness_root: pathlib.Path) -> dict[str, str]:
    """Describe the exact local source that performed this read-only check."""
    repository = _repository_identity(_git(harness_root, "remote", "get-url", "origin"))
    commit = _git(harness_root, "rev-parse", "HEAD").strip()
    if len(commit) != 40 or any(char not in "0123456789abcdef" for char in commit):
        raise AttestationError("harness HEAD is not a lowercase 40-character commit")
    version_path = harness_root / "VERSION"
    if version_path.is_symlink() or not version_path.is_file():
        raise AttestationError("harness VERSION is missing or unsafe")
    version = version_path.read_text(encoding="utf-8").strip()
    if not version:
        raise AttestationError("harness VERSION is empty")
    readiness_path = harness_root / "scripts" / "check_target_agent_readiness.py"
    if readiness_path.is_symlink() or not readiness_path.is_file():
        raise AttestationError("harness readiness implementation is missing or unsafe")
    readiness_bytes = readiness_path.read_bytes()
    pinned_readiness = _git_bytes(harness_root, "show", f"{commit}:scripts/check_target_agent_readiness.py")
    if readiness_bytes != pinned_readiness:
        raise AttestationError("harness readiness implementation does not match its declared commit")
    return {
        "repository": repository,
        "version": version,
        "commit": commit,
        "readiness_sha256": hashlib.sha256(readiness_bytes).hexdigest(),
    }


def _load_readiness(harness_root: pathlib.Path):
    readiness_path = harness_root / "scripts" / "check_target_agent_readiness.py"
    if readiness_path.is_symlink() or not readiness_path.is_file():
        raise AttestationError("harness readiness implementation is missing or unsafe")
    namespace: dict[str, Any] = {
        "__name__": "_existing_governance_attestation_readiness",
        "__file__": str(readiness_path),
    }
    try:
        exec(compile(readiness_path.read_bytes(), str(readiness_path), "exec"), namespace)  # noqa: S102
    except Exception as exc:  # noqa: BLE001
        raise AttestationError("harness readiness implementation could not be loaded") from exc
    check = namespace.get("check_target_readiness")
    if not callable(check):
        raise AttestationError("harness readiness implementation has no check_target_readiness")
    return check


def attest(
    harness_root: pathlib.Path,
    target_root: pathlib.Path,
    *,
    target_repository: str,
    default_branch: str,
    target_task_branch: str,
    expected_target_head: str,
) -> dict[str, Any]:
    """Return a no-write compatibility report or raise for invalid inputs."""
    if not default_branch or not target_task_branch or target_task_branch == default_branch:
        raise AttestationError("target_task_branch must be a non-default branch")
    if len(expected_target_head) != 40 or any(char not in "0123456789abcdef" for char in expected_target_head):
        raise AttestationError("expected_target_head must be a lowercase 40-character commit")
    if _repository_identity(_git(target_root, "remote", "get-url", "origin")) != target_repository:
        raise AttestationError("target origin does not match target_repository")
    if _git(target_root, "rev-parse", "--abbrev-ref", "HEAD").strip() != target_task_branch:
        raise AttestationError("target is not on the approved target_task_branch")
    if _git(target_root, "rev-parse", "HEAD").strip() != expected_target_head:
        raise AttestationError("target HEAD does not match expected_target_head")
    if _git(target_root, "status", "--porcelain=v1", "--untracked-files=all").strip():
        raise AttestationError("target worktree is not clean")

    harness_source = _harness_source(harness_root)
    digests = {path: _required_file_digest(target_root, path) for path in REQUIRED_PATHS}
    readiness = _load_readiness(harness_root)(target_root)
    if not isinstance(readiness, dict):
        raise AttestationError("harness readiness returned an unsafe result")
    compatible = readiness.get("result") == "READY" and readiness.get("codex_ready") is True and readiness.get("claude_ready") is True
    return {
        "schema_version": 1,
        "mode": "existing-governance-compatibility-attestation",
        "read_only": True,
        "writes_performed": False,
        "target_git_commit_performed": False,
        "target_git_push_performed": False,
        "target_pull_request_created": False,
        "deployment_performed": False,
        "harness_source": harness_source,
        "target_project": {
            "repository": target_repository,
            "default_branch": default_branch,
            "task_branch": target_task_branch,
            "head": expected_target_head,
        },
        "target_owned_governance_sha256": digests,
        "readiness": {
            "result": readiness.get("result"),
            "codex_ready": readiness.get("codex_ready") is True,
            "claude_ready": readiness.get("claude_ready") is True,
        },
        "result": "compatible" if compatible else "blocked",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Attest an existing target governance compatibility layout without writes.")
    parser.add_argument("--harness-root", required=True, type=pathlib.Path)
    parser.add_argument("--target-root", required=True, type=pathlib.Path)
    parser.add_argument("--target-repository", required=True)
    parser.add_argument("--default-branch", required=True)
    parser.add_argument("--target-task-branch", required=True)
    parser.add_argument("--expected-target-head", required=True)
    args = parser.parse_args(argv)
    try:
        report = attest(
            args.harness_root, args.target_root, target_repository=args.target_repository,
            default_branch=args.default_branch, target_task_branch=args.target_task_branch,
            expected_target_head=args.expected_target_head,
        )
    except (AttestationError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["result"] == "compatible" else 2


if __name__ == "__main__":
    raise SystemExit(main())
