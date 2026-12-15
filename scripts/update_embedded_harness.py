#!/usr/bin/env python3
"""Core-only embedded harness update: replace only unmodified artifacts.

This is the lifecycle stage after installation and missing-artifact repair.
Repair only creates files that are absent; this program replaces files that
already exist with the content a newer approved harness source renders.
That is strictly higher risk, so the contract is deliberately narrower than
repair's:

  * an artifact is replaced only when its current bytes match, exactly, the
    digest the previous installation report recorded for it — i.e. only
    when the target has not touched it since installation;
  * an artifact whose current bytes match neither the previously installed
    digest nor the newly planned digest is treated as target-owned local
    modification and blocks the whole update rather than being overwritten;
  * a missing artifact blocks the update (creating it is repair's job, not
    update's);
  * an added or removed artifact between the two harness versions blocks the
    update (v1 replaces in place only);
  * preview is the default and never writes; replacement happens only under
    an explicit `--apply`.

The approved input chain (adaptation plan, bootstrap/adoption plan, pilot
evaluation, installation request) is replayed through the real installer,
so the newer harness source is subjected to exactly the same complete
schema validation and byte-for-byte pinned-commit provenance verification
that an initial installation performs. The rendered artifact content and
digests this program compares against are the installer's own, never a
re-implementation.

Every filesystem operation reuses the installer's retained-root `openat2`
authority: writes are bound beneath one retained target-root descriptor
with symlink, magic-link, and escape resolution refused by the kernel.
Replacement is atomic per artifact (write a staging leaf, `fsync`, then
`renameat` over the approved leaf), and the pre-replacement bytes of every
artifact are held in memory so a failure at any later point restores the
exact previous content.

Usage:

    python3 scripts/update_embedded_harness.py \
      --harness-root PATH \
      --target-root PATH \
      --adaptation-plan PATH \
      --bootstrap-plan PATH \
      --pilot-evaluation PATH \
      --installation-request PATH \
      --installation-report PATH \
      [--apply]

Exit status:

    0  nothing to do (`already-current`), a valid preview
       (`update-planned`), or a completed update (`updated`)
    2  a blocked result with no remaining writes, or a controlled failure
       that was rolled back to the previous content (`rolled-back`)
    1  invalid input, identity failure, or an unrecoverable failure. No
       report is printed, except for a rollback that could not be
       completed, where the truthful report is printed and the exit status
       remains 1.

The contract this program implements is owned by
[docs/HARNESS_LIFECYCLE_UPDATE.md](../docs/HARNESS_LIFECYCLE_UPDATE.md).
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
BASELINE_ATTESTATION_MODE = "embedded-harness-baseline-attestation"

UPDATE_MODE = "embedded-harness-update"
SCHEMA_VERSION = 1

# Staging leaves live in the same directory as the artifact they replace, so
# `renameat` is a same-directory atomic swap. The prefix keeps them inside
# the managed flat namespace and makes an interrupted run's leftovers
# obvious rather than anonymous.
STAGING_LEAF_PREFIX = ".ai-harness-update-staging-"

# Classifications that make an update impossible. Each one is reported with
# the exact artifact it applies to; none of them is ever overwritten.
BLOCKING_CLASSIFICATIONS = frozenset(
    {"missing", "unsafe", "locally-modified", "added", "removed"}
)


class UpdateError(ValueError):
    """Any deterministic, expected update-contract violation."""


class UpdateRollbackError(UpdateError):
    """A controlled rollback to the previous content could not complete.

    Carries the truthful report so the caller can emit it rather than
    claiming either a successful update or a clean rollback.
    """

    def __init__(self, message: str, report: dict) -> None:
        super().__init__(message)
        self.report = report


# ---------------------------------------------------------------------------
# Approved-chain replay (new harness source)
# ---------------------------------------------------------------------------


def _replay_approved_chain(
    harness_root: pathlib.Path,
    target_root: pathlib.Path,
    adaptation_plan: pathlib.Path,
    bootstrap_plan: pathlib.Path,
    pilot_evaluation: pathlib.Path,
    installation_request: pathlib.Path,
) -> Tuple[dict, List[dict], bytes, List[str]]:
    """Re-run the installer's full validation and rendering, without writes.

    The installer's own `generate_installation` performs strict JSON
    parsing, complete real-schema validation of all four documents, harness
    Git identity and exact pinned-commit verification, byte-for-byte pinned
    source verification, and deterministic artifact rendering. Reusing it
    means this program can never drift from those guarantees.

    Two installer steps are deliberately neutralized for the update
    lifecycle, and only these two:

    * `verify_target_preconditions` — it requires the target `HEAD` to equal
      the chain's `expected_target_base_commit` and the worktree to be
      clean. That is the correct rule for a first installation, but by
      definition an already-installed target has moved past that commit.
      This program performs its own target identity check instead (origin
      match, approved non-default task branch) and enforces the clean
      worktree requirement itself before any write.
    * `evaluate_conflicts` — it reports every already-present artifact as a
      `target-path-conflict`, which is exactly the normal state for an
      update. This program performs its own per-artifact classification
      instead, which is strictly stricter: it additionally requires each
      artifact's current bytes to match the previously installed digest.

    `apply_installation` is replaced by a capture that records the plan and
    returns without touching the target, so no installer write path is ever
    reachable from here.
    """
    captured: Dict[str, object] = {}

    def capture_apply(readiness_script_bytes, _target, _resolved, artifacts, selected_agents, report, write_hook=None):
        captured["readiness_script_bytes"] = readiness_script_bytes
        captured["artifacts"] = list(artifacts)
        captured["selected_agents"] = list(selected_agents)
        return report

    original_preconditions = installer.verify_target_preconditions
    original_conflicts = installer.evaluate_conflicts
    original_apply = installer.apply_installation
    try:
        installer.verify_target_preconditions = lambda _root, _request: None
        installer.evaluate_conflicts = lambda _root, _artifacts, _adaptation, _blocked: []
        installer.apply_installation = capture_apply
        report = installer.generate_installation(
            harness_root, target_root, adaptation_plan, bootstrap_plan,
            pilot_evaluation, installation_request, apply_mode=True,
        )
    finally:
        installer.verify_target_preconditions = original_preconditions
        installer.evaluate_conflicts = original_conflicts
        installer.apply_installation = original_apply

    if "artifacts" not in captured:
        raise UpdateError("approved Core-only artifact plan could not be generated")
    return (
        report,
        captured["artifacts"],  # type: ignore[return-value]
        captured["readiness_script_bytes"],  # type: ignore[return-value]
        captured["selected_agents"],  # type: ignore[return-value]
    )


# ---------------------------------------------------------------------------
# Previous installation report (old digests)
# ---------------------------------------------------------------------------


def _validate_attestation_baseline(document: dict) -> None:
    """Validate every attestation field before any update classification."""
    if document.get("result") != "attested" or document.get("writes_completed") is not True or document.get("baseline_kind") != "retained-installation-evidence":
        raise UpdateError("--installation-report must record a completed baseline attestation")
    source = document.get("harness_source")
    if not isinstance(source, dict) or set(source) != {"repository", "version", "commit"}:
        raise UpdateError("baseline attestation harness provenance is invalid")
    if not isinstance(source["repository"], str) or not source["repository"] or not isinstance(source["version"], str) or not source["version"] or not isinstance(source["commit"], str) or not installer.COMMIT_SHA_PATTERN.match(source["commit"]):
        raise UpdateError("baseline attestation harness provenance is invalid")
    agents = document.get("selected_agents")
    if not isinstance(agents, list) or not agents or any(agent not in installer.SUPPORTED_AGENTS for agent in agents) or len(set(agents)) != len(agents):
        raise UpdateError("baseline attestation selected agents are invalid")
    retained = document.get("retained_record_sha256")
    if not isinstance(retained, dict) or set(retained) != {"installation", "provenance", "adaptation"} or any(not isinstance(digest, str) or not installer.SHA256_PATTERN.match(digest) for digest in retained.values()):
        raise UpdateError("baseline attestation retained record evidence is invalid")


def _load_previous_report(path: pathlib.Path) -> Tuple[dict, Dict[str, str]]:
    """Load the previous successful installation/update report.

    Only a report that actually recorded a completed write is accepted: a
    dry run, a blocked result, or a rolled-back result never established
    any installed digest to compare against.
    """
    document = installer.load_strict_json(path)
    mode = document.get("mode")
    if mode not in (installer.REPORT_MODE, UPDATE_MODE, BASELINE_ATTESTATION_MODE):
        raise UpdateError("--installation-report must be a Core-only installation, update, or baseline attestation report")
    if mode == installer.REPORT_MODE:
        if document.get("result") != "installed" or document.get("writes_completed") is not True:
            raise UpdateError("--installation-report must record a completed installation")
    elif mode == UPDATE_MODE:
        if document.get("result") != "updated" or document.get("writes_completed") is not True:
            raise UpdateError("--installation-report must record a completed update")
    else:
        _validate_attestation_baseline(document)

    target_project = document.get("target_project")
    if not isinstance(target_project, dict) or not isinstance(target_project.get("repository"), str):
        raise UpdateError("--installation-report target identity is invalid")

    entries = document.get("planned_artifacts")
    if not isinstance(entries, list) or not entries:
        raise UpdateError("--installation-report records no installed artifacts")

    installed: Dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise UpdateError("--installation-report artifact entry is invalid")
        leaf = entry.get("target_path")
        digest = entry.get("sha256")
        if not isinstance(leaf, str) or not isinstance(digest, str):
            raise UpdateError("--installation-report artifact identity is invalid")
        installer._require_flat_leaf(leaf)
        if not installer.SHA256_PATTERN.match(digest):
            raise UpdateError("--installation-report artifact digest is invalid")
        if leaf in installed:
            raise UpdateError("--installation-report records a duplicate artifact path")
        installed[leaf] = digest
    return document, installed


def _verify_refresh_plan_binding(adaptation_plan: pathlib.Path, previous_report: dict, installed: Dict[str, str]) -> None:
    """Bind a refresh-aware planner result to the exact retained baseline.

    Legacy initial-install plans intentionally have no refresh marker.  A
    planner that did suppress existing-path conflicts, however, must carry
    the canonical digest of the exact report the updater is about to trust.
    This keeps the planner and the real replacement path in one provenance
    chain rather than making refresh handling an advisory-only helper.
    """
    plan = installer.load_strict_json(adaptation_plan)
    baseline = plan.get("refresh_baseline")
    if baseline is None:
        return
    if not isinstance(baseline, dict) or set(baseline) != {"installation_report_sha256", "previous_harness_source", "artifact_count", "retained_target_paths", "added_target_paths"}:
        raise UpdateError("refresh adaptation plan baseline is invalid")
    # Update replaces in place and has never created an artifact. A plan that
    # declares newly rendered paths belongs to synchronization, and silently
    # ignoring that declaration here would let update proceed against a plan
    # whose managed scope is wider than anything update can carry out.
    added_paths = baseline.get("added_target_paths")
    if not isinstance(added_paths, list) or any(not isinstance(path, str) for path in added_paths):
        raise UpdateError("refresh adaptation plan baseline is invalid")
    if added_paths:
        raise UpdateError(
            "refresh adaptation plan permits artifact-set growth; adding newly rendered artifacts is "
            "synchronization's contract, not update's"
        )
    digest = baseline.get("installation_report_sha256")
    if not isinstance(digest, str) or digest != installer.sha256_hex(installer.canonical_json_bytes(previous_report)):
        raise UpdateError("refresh adaptation plan does not bind the supplied installation report")
    source = previous_report.get("harness_source") if previous_report.get("mode") in (installer.REPORT_MODE, BASELINE_ATTESTATION_MODE) else previous_report.get("to_harness_source")
    if baseline.get("previous_harness_source") != source or baseline.get("artifact_count") != len(installed):
        raise UpdateError("refresh adaptation plan baseline provenance does not match the supplied installation report")
    retained_paths = baseline.get("retained_target_paths")
    if not isinstance(retained_paths, list) or any(not isinstance(path, str) for path in retained_paths) or len(retained_paths) != len(set(retained_paths)) or set(retained_paths) != set(installed):
        raise UpdateError("refresh adaptation plan does not preserve the exact retained artifact path set")
    managed_paths = plan.get("managed_paths")
    if not isinstance(managed_paths, list) or any(not isinstance(path, str) for path in managed_paths):
        raise UpdateError("refresh adaptation plan managed paths are invalid")
    if len(managed_paths) != len(set(managed_paths)) or set(managed_paths) != set(installed):
        raise UpdateError("refresh adaptation plan does not preserve the exact retained artifact path set")


def _verify_replayed_refresh_paths(planned: Sequence[dict], installed: Dict[str, str]) -> None:
    """Defend the installer-conflict bypass with the retained exact paths.

    The approved-chain replay intentionally bypasses first-install conflict
    reporting because a refresh normally finds every managed file present.
    Before that bypass can have any effect, the rendered artifact paths must
    independently be exactly the report-bound paths -- overlap is never an
    ownership grant.
    """
    paths: List[str] = []
    for artifact in planned:
        if not isinstance(artifact, dict) or not isinstance(artifact.get("target_path"), str):
            raise UpdateError("replayed refresh artifact path is invalid")
        paths.append(artifact["target_path"])
    if len(paths) != len(set(paths)) or set(paths) != set(installed):
        raise UpdateError("replayed refresh artifacts do not preserve the exact retained artifact path set")


# ---------------------------------------------------------------------------
# Target identity
# ---------------------------------------------------------------------------


def _verify_target_identity(target_root: pathlib.Path, plan_report: dict, previous_report: dict) -> None:
    """Require one consistent target across both the chain and the report."""
    installer._require_git_repository(target_root, "--target-root")
    observed = installer._observed_repository_identity(target_root, "--target-root")
    approved = plan_report["target_project"]["repository"]
    if observed != approved:
        raise UpdateError("target origin does not match the approved request")
    if previous_report["target_project"].get("repository") != approved:
        raise UpdateError("--installation-report target origin does not match the approved request")

    code, _ = installer._run_git(target_root, ["symbolic-ref", "--quiet", "HEAD"])
    if code != 0:
        raise UpdateError("target HEAD is detached; update requires the approved task branch")
    branch = installer._require_git(target_root, ["rev-parse", "--abbrev-ref", "HEAD"], "--target-root").strip()
    if branch != plan_report["target_task_branch"]:
        raise UpdateError("target is not on the approved task branch")
    if branch == plan_report["target_project"]["default_branch"]:
        raise UpdateError("update must not run on the target project's default branch")


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def _classify_artifact(root_fd: int, leaf: str, old_digest: Optional[str], new_digest: Optional[str]) -> str:
    """Classify exactly one artifact against both digests.

    `old_digest` is None when the artifact is newly introduced by the newer
    harness version; `new_digest` is None when the newer version no longer
    renders it. Both are out of scope for v1 and block.
    """
    if new_digest is None:
        return "removed"
    if old_digest is None:
        return "added"
    try:
        fd = installer._openat2(root_fd, leaf, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unsafe"
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return "unsafe"
        current = installer._digest_fd(fd)
    finally:
        os.close(fd)
    if current == new_digest:
        return "already-current"
    if current == old_digest:
        return "updatable"
    return "locally-modified"


_CLASSIFICATION_REASONS = {
    "missing": "installed artifact is absent; creating it is a separate approved repair task",
    "unsafe": "installed artifact is not a regular single-link non-symlink file",
    "locally-modified": "installed artifact was modified after installation and is never overwritten",
    "added": "the newer harness source adds this artifact; update replaces existing artifacts only",
    "removed": "the newer harness source no longer renders this artifact; removal is a separate approved task",
}


def _classify_all(
    root_fd: int, planned: Sequence[dict], installed: Dict[str, str]
) -> Tuple[List[dict], List[dict], List[dict]]:
    """Classify every artifact on both sides. Returns (entries, updatable, blocked)."""
    planned_by_leaf = {artifact["target_path"]: artifact for artifact in planned}
    entries: List[dict] = []
    updatable: List[dict] = []
    blocked: List[dict] = []

    for leaf in sorted(set(planned_by_leaf) | set(installed)):
        artifact = planned_by_leaf.get(leaf)
        new_digest = artifact["sha256"] if artifact is not None else None
        old_digest = installed.get(leaf)
        classification = _classify_artifact(root_fd, leaf, old_digest, new_digest)
        entry = {
            "target_path": leaf,
            "classification": classification,
            "installed_sha256": old_digest,
            "planned_sha256": new_digest,
        }
        entries.append(entry)
        if classification in BLOCKING_CLASSIFICATIONS:
            blocked.append({
                "code": f"update-artifact-{classification}",
                "target_path": leaf,
                "reason": _CLASSIFICATION_REASONS[classification],
            })
        elif classification == "updatable":
            updatable.append(artifact)  # type: ignore[arg-type]

    blocked.sort(key=lambda item: (item["code"], item["target_path"]))
    return entries, updatable, blocked


# ---------------------------------------------------------------------------
# Atomic replacement and restoration
# ---------------------------------------------------------------------------


def _require_rename_dir_fd_support() -> None:
    if os.rename not in os.supports_dir_fd:
        raise UpdateError(
            "this platform cannot rename relative to a directory descriptor; "
            "refusing an unsafe absolute-path fallback"
        )


class _ReplacedArtifact:
    """One completed in-place replacement, with the exact bytes it replaced."""

    __slots__ = ("leaf", "previous_content", "previous_sha256", "new_sha256")

    def __init__(self, leaf: str, previous_content: bytes, previous_sha256: str, new_sha256: str) -> None:
        self.leaf = leaf
        self.previous_content = previous_content
        self.previous_sha256 = previous_sha256
        self.new_sha256 = new_sha256


def _read_artifact_bytes(root_fd: int, leaf: str) -> Tuple[bytes, str]:
    """Read one existing artifact through the retained root, with its digest."""
    fd = installer._openat2(root_fd, leaf, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise UpdateError("an expected artifact is not a regular single-link file")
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


def _atomically_replace(root_fd: int, leaf: str, content: bytes, expected_sha256: str) -> None:
    """Stage `content` beside `leaf`, then atomically rename over it.

    The staging leaf is created with `O_CREAT | O_EXCL` through the same
    retained-root `openat2` authority, so it can neither follow a symlink
    nor land outside the target root. `renameat` between two flat leaves
    under that one retained descriptor replaces the artifact atomically:
    a concurrent reader observes either the whole previous file or the whole
    new one, never a partial write.
    """
    staging_leaf = STAGING_LEAF_PREFIX + leaf
    installer._require_flat_leaf(staging_leaf)
    try:
        staging_fd = installer._openat2(
            root_fd, staging_leaf,
            os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o644,
        )
    except FileExistsError as exc:
        raise UpdateError(f"a leftover update staging file already occupies {staging_leaf}") from exc
    except OSError as exc:
        raise UpdateError(f"could not create an update staging file: {exc.strerror}") from exc

    staged = False
    try:
        installer._write_all(staging_fd, content)
        if installer._digest_fd(staging_fd) != expected_sha256:
            raise UpdateError("a staged artifact does not match its planned content digest")
        try:
            os.rename(staging_leaf, leaf, src_dir_fd=root_fd, dst_dir_fd=root_fd)
        except OSError as exc:
            raise UpdateError(f"could not atomically replace an approved artifact: {exc.strerror}") from exc
        staged = True
    finally:
        os.close(staging_fd)
        if not staged:
            try:
                os.unlink(staging_leaf, dir_fd=root_fd)
            except OSError:
                # Best effort: the staging leaf never replaced the artifact,
                # so the target's installed content is already intact.
                pass


def _verify_replaced_artifact(root_fd: int, leaf: str, expected_sha256: str) -> None:
    fd = installer._openat2(root_fd, leaf, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise UpdateError("a replaced artifact is not a regular file")
        if info.st_nlink != 1:
            raise UpdateError("a replaced artifact has an unexpected hard link")
        if installer._digest_fd(fd) != expected_sha256:
            raise UpdateError("a replaced artifact does not match its planned content digest")
    finally:
        os.close(fd)


def _restore_previous_content(root_fd: int, replaced: Sequence[_ReplacedArtifact]) -> Tuple[bool, List[str]]:
    """Put back the exact pre-update bytes of every replaced artifact."""
    failures: List[str] = []
    for artifact in reversed(list(replaced)):
        try:
            _atomically_replace(root_fd, artifact.leaf, artifact.previous_content, artifact.previous_sha256)
            _verify_replaced_artifact(root_fd, artifact.leaf, artifact.previous_sha256)
        except Exception:  # noqa: BLE001 - rollback must fail closed and stay truthful
            failures.append(f"could not restore the previous content of {artifact.leaf}")
    return (not failures), failures


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------


def _build_output(
    plan_report: dict, previous_report: dict, entries: Sequence[dict], apply_mode: bool
) -> dict:
    previous_source = (
        previous_report.get("harness_source")
        if previous_report.get("mode") in (installer.REPORT_MODE, BASELINE_ATTESTATION_MODE)
        else previous_report.get("to_harness_source")
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": UPDATE_MODE,
        "operation": "apply" if apply_mode else "dry-run",
        "dry_run": not apply_mode,
        "installation_scope": installer.INSTALLATION_SCOPE,
        "target_project": plan_report["target_project"],
        "target_task_branch": plan_report["target_task_branch"],
        "from_harness_source": previous_source,
        "to_harness_source": plan_report["harness_source"],
        "selected_agents": list(plan_report["selected_agents"]),
        "artifacts": list(entries),
        "planned_artifacts": list(plan_report["planned_artifacts"]),
        "conflicts": [],
        "blocked": False,
        "target_worktree_clean": None,
        "concurrency_control": {"mode": "advisory-exclusive-target-root", "required": True, "acquired": False},
        "readiness": None,
        "writes_attempted": False,
        "writes_completed": False,
        "rollback_attempted": False,
        "rollback_completed": False,
        "result": "update-planned",
        "ownership": {"installed_files_owner": "target-project", "configuration_owner": "target-project"},
        "deployment_performed": False,
        "target_git_commit_performed": False,
        "target_git_push_performed": False,
        "target_pull_request_created": False,
        "automatic_upgrade_performed": False,
    }


def _apply_update(
    root_fd: int,
    updatable: Sequence[dict],
    installed: Dict[str, str],
    readiness_script_bytes: bytes,
    selected_agents: Sequence[str],
    output: dict,
) -> dict:
    """Replace every updatable artifact, then verify or restore entirely."""
    replaced: List[_ReplacedArtifact] = []
    output["writes_attempted"] = True
    failure_reason: Optional[str] = None

    try:
        for artifact in updatable:
            leaf = artifact["target_path"]
            previous_content, previous_sha256 = _read_artifact_bytes(root_fd, leaf)
            if previous_sha256 != installed[leaf]:
                raise UpdateError("an artifact changed after classification and was not replaced")
            _atomically_replace(root_fd, leaf, artifact["content"], artifact["sha256"])
            replaced.append(_ReplacedArtifact(leaf, previous_content, previous_sha256, artifact["sha256"]))

        for artifact in replaced:
            _verify_replaced_artifact(root_fd, artifact.leaf, artifact.new_sha256)

        readiness = installer.run_readiness_check(readiness_script_bytes, pathlib.Path(f"/proc/self/fd/{root_fd}"))
        output["readiness"] = readiness
        if readiness["result"] != "READY":
            failure_reason = "post-update readiness verification did not report READY"
        else:
            for agent in installer.SUPPORTED_AGENTS:
                ready = readiness[f"{agent}_ready"]
                if agent in selected_agents and not ready:
                    failure_reason = f"selected agent {agent!r} is not reported ready after the update"
                    break
                if agent not in selected_agents and ready:
                    failure_reason = f"unselected agent {agent!r} is falsely reported ready after the update"
                    break

        if failure_reason is None:
            expected = sorted(artifact.leaf for artifact in replaced)
            if installer.observed_changed_paths_from_retained_root(root_fd) != expected:
                failure_reason = "changed target paths do not match the replaced artifact set exactly"
    except Exception as exc:  # noqa: BLE001 - every ordinary failure restores previous content
        failure_reason = str(exc) if isinstance(exc, UpdateError) else f"update failed ({type(exc).__name__})"

    if failure_reason is None:
        output["writes_completed"] = True
        output["result"] = "updated"
        return output

    output["writes_completed"] = False
    output["rollback_attempted"] = True
    completed, _failures = _restore_previous_content(root_fd, replaced)
    output["rollback_completed"] = completed
    output["result"] = "rolled-back"
    if not completed:
        raise UpdateRollbackError(
            f"update failed and the previous content could not be fully restored: {failure_reason}", output
        )
    return output


def update(
    harness_root: pathlib.Path,
    target_root: pathlib.Path,
    adaptation_plan: pathlib.Path,
    bootstrap_plan: pathlib.Path,
    pilot_evaluation: pathlib.Path,
    installation_request: pathlib.Path,
    installation_report: pathlib.Path,
    apply: bool = False,
) -> Tuple[dict, int]:
    plan_report, planned, readiness_script_bytes, selected_agents = _replay_approved_chain(
        harness_root, target_root, adaptation_plan, bootstrap_plan, pilot_evaluation, installation_request,
    )
    previous_report, installed = _load_previous_report(installation_report)
    _verify_refresh_plan_binding(adaptation_plan, previous_report, installed)
    if installer.load_strict_json(adaptation_plan).get("refresh_baseline") is not None:
        _verify_replayed_refresh_paths(planned, installed)
    _verify_target_identity(target_root, plan_report, previous_report)

    root_fd = installer._open_root_directory_fd(target_root.resolve())
    try:
        entries, updatable, blocked = _classify_all(root_fd, planned, installed)
        output = _build_output(plan_report, previous_report, entries, apply)

        if blocked:
            output["conflicts"] = blocked
            output["blocked"] = True
            output["result"] = "blocked"
            return output, 2
        if not updatable:
            output["result"] = "already-current"
            return output, 0
        if not apply:
            return output, 0

        # From here on the update actually writes, so every remaining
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
        _require_rename_dir_fd_support()

        clean = not installer.observed_changed_paths_from_retained_root(root_fd)
        output["target_worktree_clean"] = clean
        if not clean:
            output["conflicts"] = [{
                "code": "target-worktree-dirty",
                "target_path": "<worktree>",
                "reason": "update must not proceed from a dirty target worktree",
            }]
            output["blocked"] = True
            output["result"] = "blocked"
            return output, 2

        # Re-classify under the lock: nothing may have changed between the
        # preview scan above and the first replacement below.
        entries, updatable, blocked = _classify_all(root_fd, planned, installed)
        output["artifacts"] = entries
        if blocked:
            output["conflicts"] = blocked
            output["blocked"] = True
            output["result"] = "blocked"
            return output, 2
        if not updatable:
            output["result"] = "already-current"
            return output, 0

        output = _apply_update(root_fd, updatable, installed, readiness_script_bytes, selected_agents, output)
        return output, 0 if output["result"] == "updated" else 2
    finally:
        os.close(root_fd)


def render_output(output: dict) -> str:
    return json.dumps(output, ensure_ascii=False, indent=2) + "\n"


class _ArgumentParser(argparse.ArgumentParser):
    """Route argument errors away from this program's exit-status contract."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise UpdateError(f"argument error: {message}")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(description="Core-only embedded harness update (preview by default).")
    for name in (
        "harness-root", "target-root", "adaptation-plan", "bootstrap-plan",
        "pilot-evaluation", "installation-request", "installation-report",
    ):
        parser.add_argument("--" + name, required=True, type=pathlib.Path)
    parser.add_argument(
        "--apply", action="store_true",
        help="Replace unmodified artifacts. Without this option the update is a read-only preview.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    try:
        arguments = vars(_build_arg_parser().parse_args(argv))
        output, status = update(**{key.replace("-", "_"): value for key, value in arguments.items()})
    except UpdateRollbackError as exc:
        print(str(exc), file=sys.stderr)
        sys.stdout.write(render_output(exc.report))
        return 1
    except (UpdateError, installer.InstallerInputError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    sys.stdout.write(render_output(output))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
