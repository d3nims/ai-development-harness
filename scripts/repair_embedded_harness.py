#!/usr/bin/env python3
"""Repair only missing Core-only artifacts after replaying the full input chain."""
from __future__ import annotations

import argparse
import errno
import fcntl
import json
import os
import pathlib
import stat
import sys

import install_embedded_harness as installer


class RepairError(ValueError):
    pass


def _planned_artifacts(harness: pathlib.Path, target: pathlib.Path, adaptation: pathlib.Path, bootstrap: pathlib.Path, pilot: pathlib.Path, request: pathlib.Path) -> tuple[dict, list[dict]]:
    """Reuse the installation parser/provenance renderer without permitting writes."""
    captured: dict = {}
    original_preconditions, original_conflicts, original_apply = installer.verify_target_preconditions, installer.evaluate_conflicts, installer.apply_installation
    try:
        installer.verify_target_preconditions = lambda _root, _request: None
        installer.evaluate_conflicts = lambda _root, _artifacts, _adaptation, _blocked: []
        def capture(_readiness, _target, _resolved, artifacts, _agents, report, write_hook=None):
            captured["artifacts"] = list(artifacts); return report
        installer.apply_installation = capture
        report = installer.generate_installation(harness, target, adaptation, bootstrap, pilot, request, apply_mode=True)
    finally:
        installer.verify_target_preconditions, installer.evaluate_conflicts, installer.apply_installation = original_preconditions, original_conflicts, original_apply
    if "artifacts" not in captured:
        raise RepairError("approved Core-only artifact plan could not be generated")
    return report, captured["artifacts"]


def _target_identity(target: pathlib.Path, report: dict) -> None:
    installer._require_git_repository(target, "--target-root")
    if installer._observed_repository_identity(target, "--target-root") != report["target_project"]["repository"]:
        raise RepairError("target origin does not match the approved request")
    branch = installer._require_git(target, ["rev-parse", "--abbrev-ref", "HEAD"], "--target-root").strip()
    if branch != report["target_task_branch"] or branch == report["target_project"]["default_branch"]:
        raise RepairError("target is not on the approved non-default task branch")


def _missing_or_conflicts(root_fd: int, artifacts: list[dict]) -> tuple[list[dict], list[dict]]:
    missing, conflicts = [], []
    for artifact in artifacts:
        leaf = artifact["target_path"]
        try:
            fd = installer._openat2(root_fd, leaf, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        except FileNotFoundError:
            missing.append(artifact); continue
        except OSError:
            conflicts.append({"code": "repair-artifact-unsafe", "target_path": leaf}); continue
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or installer._digest_fd(fd) != artifact["sha256"]:
                conflicts.append({"code": "repair-artifact-drift", "target_path": leaf})
        finally: os.close(fd)
    return missing, conflicts


def repair(harness_root: pathlib.Path, target_root: pathlib.Path, adaptation_plan: pathlib.Path, bootstrap_plan: pathlib.Path, pilot_evaluation: pathlib.Path, installation_request: pathlib.Path, apply: bool = False) -> tuple[dict, int]:
    report, artifacts = _planned_artifacts(harness_root, target_root, adaptation_plan, bootstrap_plan, pilot_evaluation, installation_request)
    _target_identity(target_root, report); root = installer._open_root_directory_fd(target_root.resolve())
    try:
        missing, conflicts = _missing_or_conflicts(root, artifacts)
        output = {"mode": "embedded-harness-repair", "operation": "apply" if apply else "dry-run", "missing_artifacts": [{"target_path": a["target_path"], "sha256": a["sha256"]} for a in missing], "conflicts": conflicts, "writes_performed": False, "result": "blocked" if conflicts else "repair-planned" if missing else "healthy"}
        if conflicts or not missing or not apply: return output, 2 if conflicts else 0
        fcntl.flock(root, fcntl.LOCK_EX | fcntl.LOCK_NB); installer._probe_openat2(root)
        missing, conflicts = _missing_or_conflicts(root, artifacts)
        if conflicts: output.update(conflicts=conflicts, result="blocked"); return output, 2
        tracker = installer._WriteTracker()
        try:
            for artifact in missing: installer._write_new_file(root, artifact, tracker)
            for item in tracker.created_files: installer._verify_retained_artifact(root, item)
            tracker.close_all(); output.update(writes_performed=True, result="repaired"); return output, 0
        except Exception:
            tracker.rollback(root); output.update(writes_performed=True, result="rolled-back"); return output, 2
    finally: os.close(root)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser();
    for name in ("harness-root", "target-root", "adaptation-plan", "bootstrap-plan", "pilot-evaluation", "installation-request"): parser.add_argument("--" + name, required=True, type=pathlib.Path)
    parser.add_argument("--apply", action="store_true")
    try: result, status = repair(**{key.replace("-", "_"): value for key, value in vars(parser.parse_args(argv)).items()})
    except (RepairError, installer.InstallerInputError, OSError) as exc: print(str(exc), file=sys.stderr); return 1
    print(json.dumps(result, ensure_ascii=False, indent=2)); return status


if __name__ == "__main__": raise SystemExit(main())
