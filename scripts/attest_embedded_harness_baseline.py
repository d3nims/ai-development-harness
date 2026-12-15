#!/usr/bin/env python3
"""Recover a truthful Core-only lifecycle baseline from retained evidence.

This is deliberately an attestation, not a reconstructed historical install
report.  It is used only for pre-durable installations which retained the
three installer records but not the installer's stdout report.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import stat
import subprocess
import sys
from typing import Iterable

import install_embedded_harness as installer

MODE = "embedded-harness-baseline-attestation"


class BaselineAttestationError(ValueError):
    pass


def _strict_json(path: pathlib.Path) -> dict:
    def pairs(values: Iterable[tuple[str, object]]) -> dict:
        output: dict = {}
        for key, value in values:
            if key in output:
                raise BaselineAttestationError(f"{path.name}: duplicate key")
            output[key] = value
        return output
    try:
        value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BaselineAttestationError(f"{path.name}: invalid JSON") from exc
    if not isinstance(value, dict):
        raise BaselineAttestationError(f"{path.name}: object required")
    return value


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _safe_record(path: pathlib.Path) -> None:
    """Reject a baseline record before following or hashing it."""
    try:
        info = path.lstat()
    except OSError as exc:
        raise BaselineAttestationError(f"{path.name}: retained record is unavailable") from exc
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_nlink != 1:
        raise BaselineAttestationError(f"{path.name}: retained record is unsafe")


def _resolve_git_executable() -> str:
    """Resolve `git` using only PATH's absolute entries (see
    `install_embedded_harness._resolve_git_executable`'s docstring for why a
    bare `"git"` argv[0] is unsafe here), translating a resolution failure
    into this script's own error type so `main` keeps reporting a clean
    diagnostic instead of an uncaught traceback."""
    try:
        return installer._resolve_git_executable()
    except installer.InstallerInputError as exc:
        raise BaselineAttestationError(str(exc)) from exc


def _remote(root: pathlib.Path) -> str:
    completed = subprocess.run(
        [_resolve_git_executable(), "-C", str(root), "remote", "get-url", "origin"], capture_output=True, text=True
    )
    if completed.returncode:
        raise BaselineAttestationError("target root must be a readable Git worktree")
    url = completed.stdout.strip().removesuffix(".git")
    if url.startswith("git@") and ":" in url:
        return url.split(":", 1)[1]
    if "://" in url and "/" in url.split("://", 1)[1]:
        return url.split("://", 1)[1].split("/", 1)[1]
    raise BaselineAttestationError("target origin is not an owner/name remote")


def _clean(root: pathlib.Path) -> None:
    completed = subprocess.run(
        [_resolve_git_executable(), "-C", str(root), "status", "--porcelain=v1"], capture_output=True, text=True
    )
    if completed.returncode or completed.stdout:
        raise BaselineAttestationError("legacy baseline requires a clean target worktree")


def _source(value: object) -> dict:
    if not isinstance(value, dict) or set(value) != {"repository", "version", "commit"}:
        raise BaselineAttestationError("retained Harness provenance is invalid")
    if not isinstance(value["repository"], str) or not value["repository"] or not isinstance(value["version"], str) or not value["version"]:
        raise BaselineAttestationError("retained Harness provenance is invalid")
    commit = value["commit"]
    if not isinstance(commit, str) or len(commit) != 40 or any(ch not in "0123456789abcdef" for ch in commit):
        raise BaselineAttestationError("retained Harness provenance is invalid")
    return value


def _verify_commit(harness_root: pathlib.Path, source: dict) -> None:
    git_executable = _resolve_git_executable()
    verified = subprocess.run(
        [git_executable, "-C", str(harness_root), "cat-file", "-e", source["commit"] + "^{commit}"],
        capture_output=True,
    )
    if verified.returncode:
        raise BaselineAttestationError("retained Harness commit is unavailable")
    version = subprocess.run(
        [git_executable, "-C", str(harness_root), "show", f"{source['commit']}:VERSION"],
        capture_output=True, text=True,
    )
    if version.returncode or version.stdout.strip() != source["version"]:
        raise BaselineAttestationError("retained Harness version/commit provenance is invalid")


def attest(harness_root: pathlib.Path, target_root: pathlib.Path) -> dict:
    """Return a baseline attestation only after every retained fact agrees."""
    if not target_root.is_dir() or target_root.is_symlink():
        raise BaselineAttestationError("target root must be a real directory")
    _clean(target_root)
    installation_path = target_root / ".ai-harness-installation.json"
    provenance_path = target_root / ".ai-harness-provenance.json"
    adaptation_path = target_root / ".ai-harness-adaptation.json"
    _safe_record(installation_path)
    installation = _strict_json(installation_path)
    provenance = _strict_json(provenance_path)
    adaptation = _strict_json(adaptation_path)
    if installation.get("record") != "installation" or provenance.get("record") != "provenance" or adaptation.get("record") != "adaptation":
        raise BaselineAttestationError("retained installation records have invalid kinds")
    source = _source(installation.get("harness_source"))
    if _source(provenance.get("harness_source")) != source:
        raise BaselineAttestationError("installation/provenance Harness sources disagree")
    _verify_commit(harness_root, source)
    target = installation.get("target_project")
    if not isinstance(target, dict) or target.get("repository") != _remote(target_root):
        raise BaselineAttestationError("retained target identity does not match origin")
    if adaptation.get("target_project") != target:
        raise BaselineAttestationError("installation/adaptation target identities disagree")
    selected = installation.get("selected_agents")
    if not isinstance(selected, list) or not selected or any(item not in {"claude", "codex"} for item in selected) or len(set(selected)) != len(selected):
        raise BaselineAttestationError("retained selected agents are invalid")
    if adaptation.get("installation_scope") != "core-only" or installation.get("installation_scope") != "core-only" or adaptation.get("selected_agents") != selected:
        raise BaselineAttestationError("retained Core-only scope/agents disagree")
    expected = {(spec.role, spec.target) for spec in installer._selected_specs(selected)}
    # The record cannot hash itself; it is bound by this newly emitted external
    # attestation and all other retained artifact digests are independently
    # recorded by the legacy installation record.
    expected_without_self = expected - {("installation-record", ".ai-harness-installation.json")}
    entries = installation.get("artifacts")
    if not isinstance(entries, list):
        raise BaselineAttestationError("retained installation artifacts are invalid")
    seen: set[tuple[str, str]] = set(); paths: set[str] = set(); artifacts: list[dict] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise BaselineAttestationError("retained installation artifact is invalid")
        role, path, digest = entry.get("role"), entry.get("target_path"), entry.get("sha256")
        if not isinstance(role, str) or not isinstance(path, str) or not isinstance(digest, str) or len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            raise BaselineAttestationError("retained installation artifact identity is invalid")
        if (role, path) in seen or path in paths:
            raise BaselineAttestationError("retained installation artifact identity is duplicated")
        seen.add((role, path)); paths.add(path)
        if (role, path) not in expected_without_self:
            raise BaselineAttestationError("retained installation artifact mapping is not authoritative")
        candidate = target_root / path
        try:
            info = candidate.lstat()
        except OSError as exc:
            raise BaselineAttestationError("retained installation artifact is missing") from exc
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_nlink != 1:
            raise BaselineAttestationError("retained installation artifact is unsafe")
        if _sha256(candidate.read_bytes()) != digest:
            raise BaselineAttestationError("retained installation artifact digest drift")
        artifacts.append({"role": role, "target_path": path, "sha256": digest})
    if seen != expected_without_self:
        raise BaselineAttestationError("retained installation artifact set is incomplete")
    # Ensure record/provenance themselves are exactly the retained artifact
    # bytes, then bind the otherwise-unhashable installation record externally.
    artifacts.append({"role": "installation-record", "target_path": ".ai-harness-installation.json", "sha256": _sha256(installation_path.read_bytes())})
    artifacts.sort(key=lambda item: item["target_path"])
    if len(artifacts) != len(expected):
        raise BaselineAttestationError("retained Core-only artifact count is invalid")
    return {
        "schema_version": 1, "mode": MODE, "operation": "attest", "result": "attested",
        "writes_completed": True, "baseline_kind": "retained-installation-evidence",
        "harness_source": source, "target_project": target, "selected_agents": selected,
        "planned_artifacts": artifacts,
        "retained_record_sha256": {"installation": _sha256(installation_path.read_bytes()), "provenance": _sha256(provenance_path.read_bytes()), "adaptation": _sha256(adaptation_path.read_bytes())},
    }


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32":
        # Only the installer's apply is supported on Windows; this script runs
        # Git by name without the installer's executable-lookup hardening.
        print("attest_embedded_harness_baseline.py is not supported on Windows", file=sys.stderr)
        return 1
    parser = argparse.ArgumentParser(description="Attest a legacy Core-only lifecycle baseline.")
    parser.add_argument("--harness-root", required=True, type=pathlib.Path)
    parser.add_argument("--target-root", required=True, type=pathlib.Path)
    parser.add_argument("--output", type=pathlib.Path, help="write the successful attestation JSON to this new file")
    try:
        args = parser.parse_args(argv)
        report = attest(args.harness_root, args.target_root)
        rendered = json.dumps(report, ensure_ascii=False, sort_keys=True) + "\n"
        if args.output is None:
            print(rendered, end="")
        else:
            # A recovery report must never overwrite an existing record; a
            # caller must choose a fresh evidence path for every attestation.
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC
            try:
                fd = os.open(args.output, flags, 0o600)
            except OSError as exc:
                raise BaselineAttestationError("attestation output path is unavailable") from exc
            try:
                raw = rendered.encode("utf-8"); offset = 0
                while offset < len(raw):
                    written = os.write(fd, raw[offset:])
                    if written <= 0:
                        raise BaselineAttestationError("attestation output write failed")
                    offset += written
                os.fsync(fd)
            finally:
                os.close(fd)
        return 0
    except BaselineAttestationError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
