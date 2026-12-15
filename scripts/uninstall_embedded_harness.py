#!/usr/bin/env python3
"""Core-only embedded harness uninstall: remove only unmodified artifacts.

This is the first lifecycle stage in this repository that deletes a
previously-and-successfully-installed artifact as its deliberate purpose.
Every other lifecycle stage only ever creates or replaces:

  * `install_embedded_harness.py`'s rollback removes only files the *same*
    invocation just created (tracked by an in-process fd and inode
    identity captured at creation time).
  * `update_embedded_harness.py`'s only `unlink` cleans up its own staging
    leaf; the approved artifact itself is only ever overwritten in place
    via `renameat`, never deleted.
  * `repair_embedded_harness.py` only creates artifacts that are absent; it
    never touches an existing one.

None of those precedents deletes an artifact recorded by a *prior*
completed installation or update. This program does exactly that, so its
contract is deliberately the narrowest and most defensive of the four:

  * an artifact is removed only when its current bytes match, exactly, the
    digest the supplied installation/update report recorded for it -- i.e.
    only when the target has not touched it since installation;
  * an artifact whose current bytes do not match that digest is treated as
    target-owned local modification and blocks the *entire* uninstall
    rather than being removed (all-or-nothing, like update);
  * an artifact that is already absent does not block the operation -- it
    has already reached the goal state (removed) by some other means, and
    treating that as an error would make an already-safe end state look
    like a failure;
  * a symlink, hard-linked file, or otherwise non-regular artifact blocks
    the operation, exactly like update and repair refuse to touch one;
  * preview is the default and never writes; removal happens only under an
    explicit `--apply`.

Unlike install/update/repair, this program needs no `--harness-root` and
replays no approved input chain: it never renders or verifies new harness
bytes, so nothing about the harness source is relevant to it. Its only
inputs are the target and a single previously-produced report recording
what was actually installed.

Every filesystem operation reuses the installer's retained-root `openat2`
authority: reads and the final unlink are bound beneath one retained
target-root descriptor with symlink, magic-link, and escape resolution
refused by the kernel. Removal has no equivalent to update's atomic
`renameat` swap -- there is no single syscall that removes multiple files
atomically -- so every artifact's full bytes are read into memory
immediately before it is unlinked, and if a later artifact in the same run
fails to be removed safely, every artifact already removed in this run is
recreated from its captured bytes, in reverse order, using the installer's
own create-and-verify primitives.

Usage:

    python3 scripts/uninstall_embedded_harness.py \
      --target-root PATH \
      --installation-report PATH \
      [--apply]

Exit status:

    0  nothing to do (`already-uninstalled`), a valid preview
       (`uninstall-planned`), or a completed uninstall (`uninstalled`)
    2  a blocked result with no removals performed, or a controlled
       failure that was rolled back by recreating every artifact this run
       removed (`rolled-back`)
    1  invalid input, identity failure, or an unrecoverable failure. No
       report is printed, except for a rollback that could not be
       completed, where the truthful report is printed and the exit status
       remains 1.

The contract this program implements is owned by
[docs/HARNESS_LIFECYCLE_UNINSTALL.md](../docs/HARNESS_LIFECYCLE_UNINSTALL.md).
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import pathlib
import stat
import sys
from typing import Dict, List, Optional, Sequence, Tuple

import install_embedded_harness as installer

UNINSTALL_MODE = "embedded-harness-uninstall"
UPDATE_MODE = "embedded-harness-update"
BASELINE_ATTESTATION_MODE = "embedded-harness-baseline-attestation"
SYNCHRONIZATION_MODE = "embedded-harness-synchronization"
SCHEMA_VERSION = 1

# Classifications that make removal of an artifact unsafe. Neither one is
# ever removed; both block the whole operation rather than being skipped.
_BLOCKING_CLASSIFICATIONS = frozenset({"unsafe", "locally-modified"})

_CLASSIFICATION_REASONS = {
    "unsafe": "installed artifact is not a regular single-link non-symlink file",
    "locally-modified": "installed artifact was modified after installation and is never removed",
}


class UninstallError(ValueError):
    """Any deterministic, expected uninstall-contract violation."""


class UninstallRollbackError(UninstallError):
    """A controlled rollback (recreation of removed artifacts) could not complete.

    Carries the truthful report so the caller can emit it rather than
    claiming either a successful uninstall or a clean rollback.
    """

    def __init__(self, message: str, report: dict) -> None:
        super().__init__(message)
        self.report = report


# ---------------------------------------------------------------------------
# Previous installation report
# ---------------------------------------------------------------------------


def _validate_attestation_baseline(document: dict) -> None:
    """Validate every attestation field before any uninstall classification.

    Duplicated from `update_embedded_harness.py` rather than imported: no
    lifecycle script in this repository imports another lifecycle script's
    logic, each owns its own narrow, single-purpose copy of the checks it
    needs.
    """
    if document.get("result") != "attested" or document.get("writes_completed") is not True or document.get("baseline_kind") != "retained-installation-evidence":
        raise UninstallError("--installation-report must record a completed baseline attestation")
    source = document.get("harness_source")
    if not isinstance(source, dict) or set(source) != {"repository", "version", "commit"}:
        raise UninstallError("baseline attestation harness provenance is invalid")
    if not isinstance(source["repository"], str) or not source["repository"] or not isinstance(source["version"], str) or not source["version"] or not isinstance(source["commit"], str) or not installer.COMMIT_SHA_PATTERN.match(source["commit"]):
        raise UninstallError("baseline attestation harness provenance is invalid")
    agents = document.get("selected_agents")
    if not isinstance(agents, list) or not agents or any(agent not in installer.SUPPORTED_AGENTS for agent in agents) or len(set(agents)) != len(agents):
        raise UninstallError("baseline attestation selected agents are invalid")
    retained = document.get("retained_record_sha256")
    if not isinstance(retained, dict) or set(retained) != {"installation", "provenance", "adaptation"} or any(not isinstance(digest, str) or not installer.SHA256_PATTERN.match(digest) for digest in retained.values()):
        raise UninstallError("baseline attestation retained record evidence is invalid")


def _load_previous_report(path: pathlib.Path) -> Tuple[dict, Dict[str, dict]]:
    """Load the report recording what is currently actually installed.

    Only a report that actually recorded a completed write is accepted: a
    dry run, a blocked result, or a rolled-back result never established
    any installed digest to remove against. Each entry in the returned
    mapping carries the exact `role`/`sha256` this program needs to
    classify and, if removed, later recreate that artifact.
    """
    document = installer.load_strict_json(path)
    mode = document.get("mode")
    if mode not in (installer.REPORT_MODE, UPDATE_MODE, BASELINE_ATTESTATION_MODE, SYNCHRONIZATION_MODE):
        raise UninstallError(
            "--installation-report must be a Core-only installation, update, synchronization, or "
            "baseline attestation report"
        )
    if mode == installer.REPORT_MODE:
        if document.get("result") != "installed" or document.get("writes_completed") is not True:
            raise UninstallError("--installation-report must record a completed installation")
    elif mode == UPDATE_MODE:
        if document.get("result") != "updated" or document.get("writes_completed") is not True:
            raise UninstallError("--installation-report must record a completed update")
    elif mode == SYNCHRONIZATION_MODE:
        if document.get("result") != "synchronized" or document.get("writes_completed") is not True:
            raise UninstallError("--installation-report must record a completed synchronization")
    else:
        _validate_attestation_baseline(document)

    target_project = document.get("target_project")
    if (
        not isinstance(target_project, dict)
        or not isinstance(target_project.get("repository"), str)
        or not target_project.get("repository")
        or not isinstance(target_project.get("default_branch"), str)
        or not target_project.get("default_branch")
    ):
        raise UninstallError("--installation-report target identity is invalid")

    task_branch = document.get("target_task_branch")
    if not isinstance(task_branch, str) or not task_branch:
        raise UninstallError("--installation-report target task branch is invalid")

    entries = document.get("planned_artifacts")
    if not isinstance(entries, list) or not entries:
        raise UninstallError("--installation-report records no installed artifacts")

    installed: Dict[str, dict] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise UninstallError("--installation-report artifact entry is invalid")
        leaf = entry.get("target_path")
        digest = entry.get("sha256")
        role = entry.get("role")
        if not isinstance(leaf, str) or not isinstance(digest, str) or not isinstance(role, str) or not role:
            raise UninstallError("--installation-report artifact identity is invalid")
        installer._require_flat_leaf(leaf)
        if not installer.SHA256_PATTERN.match(digest):
            raise UninstallError("--installation-report artifact digest is invalid")
        if leaf in installed:
            raise UninstallError("--installation-report records a duplicate artifact path")
        installed[leaf] = {"target_path": leaf, "sha256": digest, "role": role}
    return document, installed


# ---------------------------------------------------------------------------
# Target identity
# ---------------------------------------------------------------------------


def _target_identity(target_root: pathlib.Path, report: dict) -> None:
    """Require the target to be the exact repository and branch the report approved.

    Narrower than update's identity check: there is no separately replayed
    chain to cross-reference, only the one supplied report.
    """
    installer._require_git_repository(target_root, "--target-root")
    observed = installer._observed_repository_identity(target_root, "--target-root")
    approved = report["target_project"]["repository"]
    if observed != approved:
        raise UninstallError("target origin does not match the approved installation report")

    code, _ = installer._run_git(target_root, ["symbolic-ref", "--quiet", "HEAD"])
    if code != 0:
        raise UninstallError("target HEAD is detached; uninstall requires the approved task branch")
    branch = installer._require_git(target_root, ["rev-parse", "--abbrev-ref", "HEAD"], "--target-root").strip()
    if branch != report["target_task_branch"]:
        raise UninstallError("target is not on the approved task branch recorded by the installation report")
    if branch == report["target_project"]["default_branch"]:
        raise UninstallError("uninstall must not run on the target project's default branch")


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def _classify_artifact(root_fd: int, leaf: str, expected_sha256: str) -> str:
    """Classify exactly one artifact against the digest it was installed with."""
    try:
        fd = installer._openat2(root_fd, leaf, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except FileNotFoundError:
        return "already-absent"
    except OSError:
        return "unsafe"
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return "unsafe"
        current = installer._digest_fd(fd)
    finally:
        os.close(fd)
    if current == expected_sha256:
        return "removable"
    return "locally-modified"


def _classify_all(root_fd: int, installed: Dict[str, dict]) -> Tuple[List[dict], List[dict], List[dict]]:
    """Classify every recorded artifact. Returns (entries, removable, blocked)."""
    entries: List[dict] = []
    removable: List[dict] = []
    blocked: List[dict] = []

    for leaf in sorted(installed):
        artifact = installed[leaf]
        classification = _classify_artifact(root_fd, leaf, artifact["sha256"])
        entries.append({
            "target_path": leaf,
            "role": artifact["role"],
            "classification": classification,
            "installed_sha256": artifact["sha256"],
        })
        if classification in _BLOCKING_CLASSIFICATIONS:
            blocked.append({
                "code": f"uninstall-artifact-{classification}",
                "target_path": leaf,
                "reason": _CLASSIFICATION_REASONS[classification],
            })
        elif classification == "removable":
            removable.append(artifact)

    blocked.sort(key=lambda item: (item["code"], item["target_path"]))
    return entries, removable, blocked


# ---------------------------------------------------------------------------
# Removal and restoration
# ---------------------------------------------------------------------------


def _read_artifact_bytes(root_fd: int, leaf: str) -> Tuple[bytes, str]:
    """Read one existing artifact through the retained root, with its digest."""
    fd = installer._openat2(root_fd, leaf, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise UninstallError("an expected artifact is not a regular single-link file")
        chunks: List[bytes] = []
        offset = 0
        while True:
            chunk = os.pread(fd, 65536, offset)
            if not chunk:
                break
            chunks.append(chunk)
            offset += len(chunk)
    finally:
        os.close(fd)
    content = b"".join(chunks)
    return content, installer.sha256_hex(content)


def _delete_one(root_fd: int, leaf: str, expected_sha256: str) -> bytes:
    """Re-verify, read, and remove one artifact through the retained root.

    Bytes are captured in memory before the file is unlinked so a later
    failure elsewhere in the same run can recreate this exact artifact.
    """
    content, digest = _read_artifact_bytes(root_fd, leaf)
    if digest != expected_sha256:
        raise UninstallError("an artifact changed after classification and was not removed")
    os.unlink(leaf, dir_fd=root_fd)
    try:
        leftover_fd = installer._openat2(root_fd, leaf, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except FileNotFoundError:
        pass
    else:
        os.close(leftover_fd)
        raise UninstallError("an artifact still exists immediately after being removed")
    return content


def _restore_deleted(root_fd: int, restored: Sequence[Tuple[str, bytes, str]]) -> Tuple[bool, List[str]]:
    """Recreate every artifact this run removed, in reverse removal order.

    Uses the installer's own create-and-verify primitives verbatim -- the
    mirror image of `update_embedded_harness.py`'s
    `_restore_previous_content`, which replaces bytes back rather than
    recreating an absent file.
    """
    failures: List[str] = []
    tracker = installer._WriteTracker()
    try:
        for leaf, content, sha256 in reversed(list(restored)):
            try:
                installer._write_new_file(root_fd, {"target_path": leaf, "sha256": sha256, "content": content}, tracker)
                installer._verify_retained_artifact(root_fd, tracker.created_files[-1])
            except Exception:  # noqa: BLE001 - rollback must fail closed and stay truthful
                failures.append(f"could not restore the removed content of {leaf}")
                break
    finally:
        tracker.close_all()
    return (not failures), failures


# ---------------------------------------------------------------------------
# Uninstall
# ---------------------------------------------------------------------------


def _build_output(report: dict, entries: Sequence[dict], apply_mode: bool) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": UNINSTALL_MODE,
        "operation": "apply" if apply_mode else "dry-run",
        "dry_run": not apply_mode,
        "installation_scope": installer.INSTALLATION_SCOPE,
        "target_project": report["target_project"],
        "target_task_branch": report["target_task_branch"],
        "source_installation_mode": report["mode"],
        "artifacts": list(entries),
        "removed_artifacts": [],
        "conflicts": [],
        "blocked": False,
        "target_worktree_clean": None,
        "concurrency_control": {"mode": "advisory-exclusive-target-root", "required": True, "acquired": False},
        "writes_attempted": False,
        "writes_completed": False,
        "rollback_attempted": False,
        "rollback_completed": False,
        "result": "uninstall-planned",
        "ownership": {"installed_files_owner": "target-project", "configuration_owner": "target-project"},
        "target_git_commit_performed": False,
        "target_git_push_performed": False,
        "target_pull_request_created": False,
        "deployment_performed": False,
    }


def _apply_uninstall(root_fd: int, removable: Sequence[dict], output: dict) -> dict:
    """Remove every removable artifact, then verify or restore entirely."""
    restored: List[Tuple[str, bytes, str]] = []
    output["writes_attempted"] = True
    failure_reason: Optional[str] = None

    try:
        for artifact in removable:
            leaf = artifact["target_path"]
            content = _delete_one(root_fd, leaf, artifact["sha256"])
            restored.append((leaf, content, artifact["sha256"]))

        expected = sorted(artifact["target_path"] for artifact in removable)
        if installer.observed_changed_paths_from_retained_root(root_fd) != expected:
            failure_reason = "changed target paths do not match the removed artifact set exactly"
    except Exception as exc:  # noqa: BLE001 - every ordinary failure restores removed artifacts
        failure_reason = str(exc) if isinstance(exc, UninstallError) else f"uninstall failed ({type(exc).__name__})"

    if failure_reason is None:
        output["writes_completed"] = True
        output["removed_artifacts"] = expected
        output["result"] = "uninstalled"
        return output

    output["writes_completed"] = False
    output["rollback_attempted"] = True
    completed, _failures = _restore_deleted(root_fd, restored)
    output["rollback_completed"] = completed
    output["result"] = "rolled-back"
    if not completed:
        raise UninstallRollbackError(
            f"uninstall failed and the removed artifacts could not be fully restored: {failure_reason}", output
        )
    return output


def uninstall(target_root: pathlib.Path, installation_report: pathlib.Path, apply: bool = False) -> Tuple[dict, int]:
    report, installed = _load_previous_report(installation_report)
    _target_identity(target_root, report)

    root_fd = installer._open_root_directory_fd(target_root.resolve())
    try:
        entries, removable, blocked = _classify_all(root_fd, installed)
        output = _build_output(report, entries, apply)

        if blocked:
            output["conflicts"] = blocked
            output["blocked"] = True
            output["result"] = "blocked"
            return output, 2
        if not removable:
            output["result"] = "already-uninstalled"
            return output, 0
        if not apply:
            return output, 0

        # From here on uninstall actually removes files, so every remaining
        # precondition is enforced under the exclusive lock.
        try:
            fcntl.flock(root_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            output["conflicts"] = [{
                "code": "target-root-concurrency-conflict",
                "target_path": "<target-root>",
                "reason": "the cooperative exclusive target-root lock could not be acquired",
            }]
            output["blocked"] = True
            output["result"] = "blocked"
            return output, 2
        output["concurrency_control"]["acquired"] = True
        installer._probe_openat2(root_fd)

        clean = not installer.observed_changed_paths_from_retained_root(root_fd)
        output["target_worktree_clean"] = clean
        if not clean:
            output["conflicts"] = [{
                "code": "target-worktree-dirty",
                "target_path": "<worktree>",
                "reason": "uninstall must not proceed from a dirty target worktree",
            }]
            output["blocked"] = True
            output["result"] = "blocked"
            return output, 2

        # Re-classify under the lock: nothing may have changed between the
        # preview scan above and the first removal below.
        entries, removable, blocked = _classify_all(root_fd, installed)
        output["artifacts"] = entries
        if blocked:
            output["conflicts"] = blocked
            output["blocked"] = True
            output["result"] = "blocked"
            return output, 2
        if not removable:
            output["result"] = "already-uninstalled"
            return output, 0

        output = _apply_uninstall(root_fd, removable, output)
        return output, 0 if output["result"] == "uninstalled" else 2
    finally:
        os.close(root_fd)


def render_output(output: dict) -> str:
    return json.dumps(output, ensure_ascii=False, indent=2) + "\n"


class _ArgumentParser(argparse.ArgumentParser):
    """Route argument errors away from this program's exit-status contract."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise UninstallError(f"argument error: {message}")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(description="Core-only embedded harness uninstall (preview by default).")
    parser.add_argument("--target-root", required=True, type=pathlib.Path)
    parser.add_argument("--installation-report", required=True, type=pathlib.Path)
    parser.add_argument(
        "--apply", action="store_true",
        help="Remove verified-unmodified artifacts. Without this option uninstall is a read-only preview.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    try:
        arguments = vars(_build_arg_parser().parse_args(argv))
        output, status = uninstall(**{key.replace("-", "_"): value for key, value in arguments.items()})
    except UninstallRollbackError as exc:
        print(str(exc), file=sys.stderr)
        sys.stdout.write(render_output(exc.report))
        return 1
    except (UninstallError, installer.InstallerInputError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    sys.stdout.write(render_output(output))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
