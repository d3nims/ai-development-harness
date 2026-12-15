#!/usr/bin/env python3
"""Read-only target-project inspection executor.

This program produces the inspection snapshot document that
`docs/TARGET_PROJECT_ADAPTATION.md` section 12 describes as supplied by "a
separately approved inspection process". It is that process's first
concrete, bounded implementation: given a local Git checkout of a target
project, it observes a small set of facts directly from Git and prints a
`schemas/target-project-inspection.schema.json`-conformant document to
stdout.

The snapshot's `default_branch` and `project_kind` require judgment this
program does not attempt to automate; both are supplied explicitly by the
caller and echoed back verbatim, never inferred.

This program is read-only and local-only:

- it runs only `git` subcommands against `--target-root` (never `shell=True`,
  never a network operation such as `git fetch`/`git ls-remote`),
- it never reads the *content* of any tracked file, only tracked path names
  and Git metadata (remote URL, HEAD commit, worktree cleanliness),
- it never writes to `--target-root`,
- it performs no rendering, planning, installation, or upgrade.

`inspection_evidence` entries are built only from directly observed facts
(the resolved `origin` remote, the observed HEAD commit, worktree
cleanliness, tracked-file count, and presence of a fixed allow-list of
well-known marker paths). They never contain file content, commands,
credentials, or secrets.

Usage:

    python3 scripts/inspect_target_project.py \
      --target-root PATH \
      --project-kind {documentation,service,library,application,monorepo,other} \
      --default-branch NAME

Exit status:

    0  valid snapshot emitted to stdout
    1  invalid input, target is not an inspectable Git repository, or a
       required Git fact could not be observed; nothing emitted to stdout
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
from typing import List

SCHEMA_VERSION = 1
SCHEMA_REF = "../schemas/target-project-inspection.schema.json"

PROJECT_KINDS = frozenset({"documentation", "service", "library", "application", "monorepo", "other"})
COMMIT_SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
REPOSITORY_PATTERN = re.compile(r"^[^/\s]+/[^/\s]+$")
UNSAFE_PATH_PATTERN = re.compile(r"(^/|^[A-Za-z]:/|//|\\|(^|/)\.\.?(/|$)|\x00)")
ORIGIN_URL_PATTERN = re.compile(r"[:/]([^/:\s]+)/([^/\s]+?)(?:\.git)?/?$")

MARKER_PATHS = (
    "README.md",
    "PROJECT_RULES.md",
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "go.mod",
    "Cargo.toml",
    "pom.xml",
    "Gemfile",
    "composer.json",
)
MARKER_DIRECTORY_PREFIXES = (".github/workflows/",)


class InspectionInputError(ValueError):
    pass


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
    raise InspectionInputError("git executable not found")


def _run_git(target_root: pathlib.Path, *args: str) -> str:
    try:
        completed = subprocess.run(
            [_resolve_git_executable(), "-C", str(target_root), *args],
            capture_output=True,
            text=True,
            check=True,
        )
    except FileNotFoundError as exc:
        raise InspectionInputError("git executable not found") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise InspectionInputError(f"git {' '.join(args)} failed: {detail}") from exc
    return completed.stdout.strip()


def _resolve_target_root(raw_target_root: pathlib.Path) -> pathlib.Path:
    try:
        target_root = raw_target_root.resolve(strict=True)
    except OSError as exc:
        raise InspectionInputError(f"--target-root does not exist: {raw_target_root}") from exc
    if not target_root.is_dir():
        raise InspectionInputError(f"--target-root is not a directory: {target_root}")
    return target_root


def _observed_repository(target_root: pathlib.Path) -> str:
    origin_url = _run_git(target_root, "remote", "get-url", "origin")
    match = ORIGIN_URL_PATTERN.search(origin_url)
    if match is None:
        raise InspectionInputError(f"cannot parse owner/repo from origin remote URL: {origin_url!r}")
    repository = f"{match.group(1)}/{match.group(2)}"
    if not REPOSITORY_PATTERN.match(repository):
        raise InspectionInputError(f"resolved repository does not match required shape: {repository!r}")
    return repository


def _observed_commit(target_root: pathlib.Path) -> str:
    commit = _run_git(target_root, "rev-parse", "HEAD")
    if not COMMIT_SHA_PATTERN.match(commit):
        raise InspectionInputError(f"observed HEAD is not a 40-hex-character commit: {commit!r}")
    return commit


def _worktree_is_clean(target_root: pathlib.Path) -> bool:
    status = _run_git(target_root, "status", "--porcelain")
    return status == ""


def _observed_paths(target_root: pathlib.Path) -> List[str]:
    listing = _run_git(target_root, "ls-files", "-z")
    paths = sorted({entry for entry in listing.split("\0") if entry})
    for path in paths:
        if UNSAFE_PATH_PATTERN.search(path):
            raise InspectionInputError(f"tracked path fails safety pattern, refusing to emit: {path!r}")
    return paths


def _inspection_evidence(repository: str, commit: str, worktree_clean: bool, observed_paths: List[str]) -> List[str]:
    evidence = [
        f"target repository resolved from git remote 'origin': {repository}",
        f"observed HEAD commit: {commit}",
        "target worktree is clean" if worktree_clean else "target worktree has uncommitted changes",
        f"tracked file count: {len(observed_paths)}",
    ]
    observed_set = set(observed_paths)
    for marker in MARKER_PATHS:
        if marker in observed_set:
            evidence.append(f"path present: {marker}")
    for prefix in MARKER_DIRECTORY_PREFIXES:
        if any(path.startswith(prefix) for path in observed_paths):
            evidence.append(f"path present: {prefix}*")
    return evidence


def generate_snapshot(target_root_raw: pathlib.Path, project_kind: str, default_branch: str) -> dict:
    if project_kind not in PROJECT_KINDS:
        raise InspectionInputError(f"--project-kind must be one of {sorted(PROJECT_KINDS)}, got {project_kind!r}")
    if not default_branch:
        raise InspectionInputError("--default-branch must not be empty")

    target_root = _resolve_target_root(target_root_raw)
    if _run_git(target_root, "rev-parse", "--is-inside-work-tree") != "true":
        raise InspectionInputError(f"--target-root is not a Git working tree: {target_root}")

    repository = _observed_repository(target_root)
    commit = _observed_commit(target_root)
    worktree_clean = _worktree_is_clean(target_root)
    observed_paths = _observed_paths(target_root)
    evidence = _inspection_evidence(repository, commit, worktree_clean, observed_paths)

    return {
        "$schema": SCHEMA_REF,
        "schema_version": SCHEMA_VERSION,
        "target_project": {
            "repository": repository,
            "default_branch": default_branch,
            "project_kind": project_kind,
            "observed_commit": commit,
        },
        "inspection_evidence": evidence,
        "observed_paths": observed_paths,
    }


def render_snapshot(snapshot: dict) -> str:
    return json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise InspectionInputError(f"argument error: {message}")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(description="Read-only target-project inspection executor.")
    parser.add_argument("--target-root", required=True, type=pathlib.Path)
    parser.add_argument("--project-kind", required=True, choices=sorted(PROJECT_KINDS))
    parser.add_argument("--default-branch", required=True, type=str)
    return parser


def main(argv: List[str] | None = None) -> int:
    try:
        args = _build_arg_parser().parse_args(argv)
        snapshot = generate_snapshot(args.target_root, args.project_kind, args.default_branch)
    except InspectionInputError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    sys.stdout.buffer.write(render_snapshot(snapshot).encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
