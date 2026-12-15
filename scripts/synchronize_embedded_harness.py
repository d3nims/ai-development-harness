#!/usr/bin/env python3
"""Core-only embedded harness synchronization: bring an old installation's
artifact set, not only its content, up to the current harness version.

The Embedded Harness's artifact set is not fixed. It grew twice in this
repository's own history (13 -> 15 -> 19 artifacts). A target installed
before either growth is stuck: `update_embedded_harness.py` replaces
existing artifacts but blocks the instant a newer harness version adds one
(`added` is a blocking classification there); `repair_embedded_harness.py`
creates missing artifacts but blocks the instant any existing artifact's
content has drifted from the previous installation digest. Since the three
installation records (`.ai-harness-adaptation.json`,
`.ai-harness-provenance.json`, `.ai-harness-installation.json`) fingerprint
the approved document chain, their content changes on essentially every
version bump -- so an old target needing new artifacts also needs existing
ones replaced, and neither existing tool alone can move it forward in either
order.

This program is not a sixth new lifecycle primitive. It is update's replace
capability and repair's create capability applied together as one
all-or-nothing transaction, reusing both programs' already-verified
low-level code rather than re-implementing it:

  * classification per artifact is `update_embedded_harness.py`'s own
    `_classify_artifact`, unchanged;
  * the one behavioural difference is that `added` is removed from the
    blocking set and is created instead of rejected;
  * `locally-modified`, `missing`, `unsafe`, and `removed` remain blocking,
    exactly as they are for update and repair today. Nothing this program
    does relaxes the rule that target-modified content is never overwritten,
    that an artifact accidentally absent from an old baseline is repair's
    job rather than this program's, or that removing an artifact the newer
    harness no longer renders is a separate, not-yet-approved operation.

The contract this program implements is owned by
[docs/HARNESS_LIFECYCLE_SYNCHRONIZATION.md](../docs/HARNESS_LIFECYCLE_SYNCHRONIZATION.md).

Usage:

    python3 scripts/synchronize_embedded_harness.py \
      --harness-root PATH \
      --target-root PATH \
      --adaptation-plan PATH \
      --bootstrap-plan PATH \
      --pilot-evaluation PATH \
      --installation-request PATH \
      [--installation-report PATH] \
      [--apply]

Exit status:

    0  nothing to do (`already-current`), a valid preview
       (`synchronization-planned`), or a completed synchronization
       (`synchronized`)
    2  a blocked result with no remaining writes, or a controlled failure
       that was rolled back to the previous content (`rolled-back`)
    1  invalid input, identity failure, or an unrecoverable failure
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import pathlib
import sys
from typing import Dict, List, Optional, Sequence, Tuple

import install_embedded_harness as installer
import update_embedded_harness as updater

SYNC_MODE = "embedded-harness-synchronization"
SCHEMA_VERSION = 1

RETAINED_BASELINE_MODE = "durable-core-only-installation-baseline"
INSTALLATION_RECORD_LEAF = ".ai-harness-installation.json"

# `added` is deliberately absent here: it is the one classification this
# program treats as a create action instead of a block. Every other
# classification carries forward update's existing meaning unchanged.
# `added-path-occupied` exists only in this module -- update never needs it,
# because update always blocks on `added` regardless of what occupies the
# path.
BLOCKING_CLASSIFICATIONS = frozenset(
    {"missing", "unsafe", "locally-modified", "removed", "added-path-occupied"}
)

_CLASSIFICATION_REASONS = {
    "missing": "installed artifact is absent; creating a previously known artifact is repair's job",
    "unsafe": "installed artifact is not a regular single-link non-symlink file",
    "locally-modified": "installed artifact was modified after installation and is never overwritten",
    "removed": "the newer harness source no longer renders this artifact; removal is a separate approved task",
    "added-path-occupied": (
        "the newer harness source introduces this artifact, but the target already has a file at "
        "this path that the retained baseline never owned; it is never overwritten or claimed"
    ),
}


class SynchronizationError(ValueError):
    pass


class SynchronizationRollbackError(SynchronizationError):
    def __init__(self, message: str, report: dict) -> None:
        super().__init__(message)
        self.report = report


# ---------------------------------------------------------------------------
# Previous baseline (supplied report, or the target's own retained evidence)
# ---------------------------------------------------------------------------


def _retained_baseline_document(target_root: pathlib.Path) -> dict:
    """Read the durable baseline a successful installation or update left
    inside the target itself, in the same shape a supplied report has.

    This mirrors `inspect_harness_lifecycle.py`'s retained-baseline path,
    but also carries `harness_source` and `selected_agents`, which
    synchronization needs and plain lifecycle inspection does not.
    """
    record_path = target_root / INSTALLATION_RECORD_LEAF
    if record_path.is_symlink() or not record_path.is_file():
        raise SynchronizationError(
            f"{INSTALLATION_RECORD_LEAF} is absent or is not a regular file: supply --installation-report"
        )
    record = installer.load_strict_json(record_path)
    if record.get("record") != "installation":
        raise SynchronizationError(f"{INSTALLATION_RECORD_LEAF} is not a Core-only installation record")
    baseline = record.get("lifecycle_baseline")
    if not isinstance(baseline, dict) or baseline.get("mode") != RETAINED_BASELINE_MODE:
        raise SynchronizationError(
            f"{INSTALLATION_RECORD_LEAF} retains no durable lifecycle baseline: it predates that evidence "
            "and must be supplied via --installation-report"
        )
    if baseline.get("result") != "installed":
        raise SynchronizationError("retained installation baseline does not record a completed installation")
    source = baseline.get("harness_source")
    if not isinstance(source, dict) or set(source) != {"repository", "version", "commit"}:
        raise SynchronizationError("retained installation baseline harness provenance is invalid")
    agents = baseline.get("selected_agents")
    if (
        not isinstance(agents, list) or not agents
        or any(agent not in installer.SUPPORTED_AGENTS for agent in agents)
        or len(set(agents)) != len(agents)
    ):
        raise SynchronizationError("retained installation baseline selected agents are invalid")
    entries = baseline.get("artifacts")
    if not isinstance(entries, list) or not entries:
        raise SynchronizationError("retained installation baseline records no artifacts")
    return {
        "mode": RETAINED_BASELINE_MODE,
        "result": "installed",
        "harness_source": source,
        "target_project": baseline.get("target_project"),
        "selected_agents": agents,
        "planned_artifacts": entries,
    }


def _installed_from_entries(entries: object, label: str) -> Dict[str, str]:
    """Extract `{target_path: sha256}` from a `planned_artifacts`-shaped
    list, with the same per-entry validation `update_embedded_harness.py`
    applies to a supplied report."""
    if not isinstance(entries, list) or not entries:
        raise SynchronizationError(f"{label} records no installed artifacts")
    installed: Dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise SynchronizationError(f"{label} artifact entry is invalid")
        leaf = entry.get("target_path")
        digest = entry.get("sha256")
        if not isinstance(leaf, str) or not isinstance(digest, str):
            raise SynchronizationError(f"{label} artifact identity is invalid")
        installer._require_flat_leaf(leaf)
        if not installer.SHA256_PATTERN.match(digest):
            raise SynchronizationError(f"{label} artifact digest is invalid")
        if leaf in installed:
            raise SynchronizationError(f"{label} records a duplicate artifact path")
        installed[leaf] = digest
    return installed


def _load_previous_sync_report(installation_report: pathlib.Path) -> Tuple[dict, Dict[str, str]]:
    """Accept a previous *successful synchronization* report the same way
    `update_embedded_harness.py`'s own loader accepts an installation,
    update, or baseline-attestation report.

    Without this, a target synchronized once could never be synchronized
    again by supplying its own output as the next round's
    `--installation-report`: `updater._load_previous_report` only
    recognizes the three report kinds that predate this program.
    """
    document = installer.load_strict_json(installation_report)
    if document.get("result") != "synchronized" or document.get("writes_completed") is not True:
        raise SynchronizationError("--installation-report must record a completed synchronization")
    target_project = document.get("target_project")
    if not isinstance(target_project, dict) or not isinstance(target_project.get("repository"), str):
        raise SynchronizationError("--installation-report target identity is invalid")
    installed = _installed_from_entries(document.get("planned_artifacts"), "--installation-report")
    return document, installed


def _load_previous_report(
    installation_report: Optional[pathlib.Path], target_root: pathlib.Path
) -> Tuple[dict, Dict[str, str]]:
    """Load the previous baseline, from a supplied report when given, or
    from the target's own retained evidence otherwise.

    No file can contain its own hash, so the retained path leaves
    `.ai-harness-installation.json` itself unverified against this baseline
    -- it is still checked for existence and regular-file safety by
    classification below, exactly like every other artifact, but its digest
    is not cross-checked against a baseline it is the source of.
    """
    if installation_report is not None:
        mode = installer.load_strict_json(installation_report).get("mode")
        if mode == SYNC_MODE:
            return _load_previous_sync_report(installation_report)
        return updater._load_previous_report(installation_report)
    document = _retained_baseline_document(target_root)
    installed = _installed_from_entries(document["planned_artifacts"], "retained installation baseline")
    # No file can contain its own hash, so the retained baseline's own
    # `artifacts` list never includes an entry for the record holding it
    # (confirmed against `install_embedded_harness.py`'s own construction of
    # `lifecycle_baseline`). Without an `old_digest` for that one leaf,
    # classification would see `old_digest is None` and treat the record --
    # which already exists -- as `added`, and a create with `O_CREAT|O_EXCL`
    # would then fail against a file that is already there. Its own current
    # bytes are read here and used as its retained baseline, so it always
    # classifies as `updatable` (its rendered content changes on every
    # synchronization that changes anything else) or `already-current`
    # (when nothing does), never `added`.
    record_bytes = (target_root / INSTALLATION_RECORD_LEAF).read_bytes()
    installed[INSTALLATION_RECORD_LEAF] = installer.sha256_hex(record_bytes)
    return document, installed


def _previous_source(previous_report: dict) -> Optional[dict]:
    if previous_report.get("mode") in (installer.REPORT_MODE, updater.BASELINE_ATTESTATION_MODE, RETAINED_BASELINE_MODE):
        return previous_report.get("harness_source")
    return previous_report.get("to_harness_source")


def _rendered_target_paths(planned: Sequence[dict]) -> set:
    """The exact set of target paths this replay renders, validated."""
    paths: List[str] = []
    for artifact in planned:
        if not isinstance(artifact, dict) or not isinstance(artifact.get("target_path"), str):
            raise SynchronizationError("replayed artifact path is invalid")
        paths.append(artifact["target_path"])
    if len(paths) != len(set(paths)):
        raise SynchronizationError("replayed artifacts repeat a target path")
    return set(paths)


def _verify_replayed_paths_within_managed_scope(adaptation_plan: pathlib.Path, planned: Sequence[dict]) -> None:
    """Every path this replay renders must be inside the plan's approved
    managed scope -- for every plan, refresh-aware or not.

    `updater._replay_approved_chain` neutralizes the installer's
    `evaluate_conflicts` wholesale, which is right for the one check that
    motivates it (an already-present managed file is the normal state of any
    refresh, not a conflict) and wrong for another check it throws out with
    it: `target-path-outside-managed-scope`. Update never noticed the loss,
    because update creates nothing -- an unmanaged rendered path simply
    classifies as `added` and blocks. Synchronization creates, so without
    this the bypass would let a plan's narrower managed scope be silently
    exceeded: the replay renders the path anyway, classification calls it
    `added`, and `--apply` writes a file the approved scope never covered.

    Scope coverage is the installer's own `_is_covered_by_managed_path`,
    unchanged, so "covered" means here exactly what it means at install
    time.
    """
    plan = installer.load_strict_json(adaptation_plan)
    managed_paths = plan.get("managed_paths")
    if not isinstance(managed_paths, list) or any(not isinstance(path, str) for path in managed_paths):
        raise SynchronizationError("adaptation plan managed paths are invalid")
    outside = sorted(
        path for path in _rendered_target_paths(planned)
        if not installer._is_covered_by_managed_path(path, managed_paths)
    )
    if outside:
        raise SynchronizationError(
            "replayed artifacts fall outside the plan's approved managed scope: " + ", ".join(outside)
        )


def _verify_refresh_plan_binding(
    adaptation_plan: pathlib.Path, previous_report: dict, installed: Dict[str, str], planned: Sequence[dict]
) -> None:
    """Bind a refresh-aware plan to the retained baseline, permitting only
    the growth the plan itself declares.

    `update_embedded_harness.py`'s equivalent requires the plan's managed
    scope to equal the retained set exactly, which is correct for update --
    it never creates anything. Synchronization does create, so the equality
    is relaxed in exactly one direction, and only against a declaration the
    plan is carrying: `added_target_paths`. That declaration is checked
    three ways, so a wider managed scope can never be smuggled in by a plan
    that merely asserts one:

    * every retained path must still be managed (dropping one would be a
      removal, which no approved contract performs);
    * the declared additions must equal exactly the managed paths that are
      not retained -- the plan's own arithmetic has to hold;
    * the declared additions must equal exactly the paths this replay
      renders beyond the retained set -- that set is precisely what
      classification will call `added` and `--apply` will create, so
      equality here is what makes the declaration a complete account of the
      growth rather than a lower bound on it. A subset check would accept a
      plan that simply omits a newly rendered artifact from both its
      managed scope and its declaration, while the replay renders and the
      apply creates it regardless.
    """
    plan = installer.load_strict_json(adaptation_plan)
    baseline = plan.get("refresh_baseline")
    if baseline is None:
        return
    expected_keys = {
        "installation_report_sha256", "previous_harness_source", "artifact_count",
        "retained_target_paths", "added_target_paths",
    }
    if not isinstance(baseline, dict) or set(baseline) != expected_keys:
        raise SynchronizationError("refresh adaptation plan baseline is invalid")
    digest = baseline.get("installation_report_sha256")
    if not isinstance(digest, str) or digest != installer.sha256_hex(installer.canonical_json_bytes(previous_report)):
        raise SynchronizationError("refresh adaptation plan does not bind the supplied installation report")
    if baseline.get("previous_harness_source") != _previous_source(previous_report):
        raise SynchronizationError("refresh adaptation plan baseline provenance does not match the supplied baseline")
    if baseline.get("artifact_count") != len(installed):
        raise SynchronizationError("refresh adaptation plan baseline artifact count does not match the supplied baseline")

    retained_paths = baseline.get("retained_target_paths")
    added_paths = baseline.get("added_target_paths")
    for value in (retained_paths, added_paths):
        if not isinstance(value, list) or any(not isinstance(path, str) for path in value) or len(value) != len(set(value)):
            raise SynchronizationError("refresh adaptation plan baseline target paths are invalid")
    if set(retained_paths) != set(installed):
        raise SynchronizationError("refresh adaptation plan does not preserve the exact retained artifact path set")

    managed_paths = plan.get("managed_paths")
    if not isinstance(managed_paths, list) or any(not isinstance(path, str) for path in managed_paths) or len(managed_paths) != len(set(managed_paths)):
        raise SynchronizationError("refresh adaptation plan managed paths are invalid")
    if not set(installed) <= set(managed_paths):
        raise SynchronizationError("refresh adaptation plan drops a proven retained artifact target path")
    if set(added_paths) != set(managed_paths) - set(installed):
        raise SynchronizationError(
            "refresh adaptation plan's declared additions do not equal its managed paths beyond the retained set"
        )
    rendered = _rendered_target_paths(planned)
    if set(added_paths) != rendered - set(installed):
        raise SynchronizationError(
            "refresh adaptation plan's declared additions do not equal the target paths this harness "
            "version renders beyond the retained set"
        )


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def _path_occupied(root_fd: int, leaf: str) -> bool:
    """Whether anything at all currently occupies `leaf`.

    Any outcome other than "nothing exists here" counts as occupied,
    including a symlink or a permission failure: this is a pre-write safety
    probe, not a classification of what the occupant is, so it must never
    treat "could not confirm it's vacant" as "vacant".
    """
    try:
        fd = installer._openat2(root_fd, leaf, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    os.close(fd)
    return True


def _classify_all(
    root_fd: int, planned: Sequence[dict], installed: Dict[str, str]
) -> Tuple[List[dict], List[dict], List[dict], List[dict]]:
    """Classify every artifact on both sides. Returns (entries, added, updatable, blocked).

    Reuses `update_embedded_harness.py`'s own per-artifact classification
    unchanged -- the digest comparison that decides `already-current` /
    `updatable` / `locally-modified` / `missing` / `unsafe` is exactly the
    same question update already answers correctly. The only difference
    here is which bucket `added` lands in.

    `update._classify_artifact` never inspects the filesystem for `added`,
    because update always blocks on it regardless of what is there. This
    function does inspect it: `added` means only that the leaf is absent
    from the *retained baseline*, not that the path is vacant on disk. A
    target-owned file the baseline never knew about -- for example, one
    this same path collided with before the newer harness version ever
    introduced it -- would otherwise pass preview as ordinary creatable
    work and only fail once `--apply` reaches `O_CREAT | O_EXCL`, instead of
    being surfaced as a conflict up front like every other unmanaged
    overlap in this harness.
    """
    planned_by_leaf = {artifact["target_path"]: artifact for artifact in planned}
    entries: List[dict] = []
    added: List[dict] = []
    updatable: List[dict] = []
    blocked: List[dict] = []

    for leaf in sorted(set(planned_by_leaf) | set(installed)):
        artifact = planned_by_leaf.get(leaf)
        new_digest = artifact["sha256"] if artifact is not None else None
        old_digest = installed.get(leaf)
        classification = updater._classify_artifact(root_fd, leaf, old_digest, new_digest)
        if classification == "added" and _path_occupied(root_fd, leaf):
            classification = "added-path-occupied"
        entry = {
            "target_path": leaf,
            "classification": classification,
            "installed_sha256": old_digest,
            "planned_sha256": new_digest,
        }
        entries.append(entry)
        if classification in BLOCKING_CLASSIFICATIONS:
            blocked.append({
                "code": f"synchronization-artifact-{classification}",
                "target_path": leaf,
                "reason": _CLASSIFICATION_REASONS[classification],
            })
        elif classification == "updatable":
            updatable.append(artifact)  # type: ignore[arg-type]
        elif classification == "added":
            added.append(artifact)  # type: ignore[arg-type]

    blocked.sort(key=lambda item: (item["code"], item["target_path"]))
    return entries, added, updatable, blocked


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------


def _build_output(plan_report: dict, previous_report: dict, entries: Sequence[dict], apply_mode: bool) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": SYNC_MODE,
        "operation": "apply" if apply_mode else "dry-run",
        "dry_run": not apply_mode,
        "installation_scope": installer.INSTALLATION_SCOPE,
        "target_project": plan_report["target_project"],
        "target_task_branch": plan_report["target_task_branch"],
        "from_harness_source": _previous_source(previous_report),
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
        "result": "synchronization-planned",
        "ownership": {"installed_files_owner": "target-project", "configuration_owner": "target-project"},
        "deployment_performed": False,
        "target_git_commit_performed": False,
        "target_git_push_performed": False,
        "target_pull_request_created": False,
        "automatic_upgrade_performed": False,
    }


def _apply_synchronization(
    root_fd: int,
    added: Sequence[dict],
    updatable: Sequence[dict],
    installed: Dict[str, str],
    readiness_script_bytes: bytes,
    selected_agents: Sequence[str],
    output: dict,
) -> dict:
    """Create every added artifact and replace every updatable one as one
    all-or-nothing transaction, then verify or restore entirely.

    A failure anywhere in either loop rolls back both: newly created
    artifacts are unlinked (repair's own `_WriteTracker.rollback`) and
    replaced artifacts are restored to their exact previous bytes (update's
    own `_restore_previous_content`). Neither path is reachable without the
    other having also been attempted, so there is no state where some
    artifacts were added or replaced and the rest silently were not.
    """
    tracker = installer._WriteTracker()
    replaced: List[updater._ReplacedArtifact] = []
    output["writes_attempted"] = True
    failure_reason: Optional[str] = None

    try:
        for artifact in added:
            installer._write_new_file(root_fd, artifact, tracker)

        for artifact in updatable:
            leaf = artifact["target_path"]
            previous_content, previous_sha256 = updater._read_artifact_bytes(root_fd, leaf)
            if previous_sha256 != installed[leaf]:
                raise SynchronizationError("an artifact changed after classification and was not replaced")
            updater._atomically_replace(root_fd, leaf, artifact["content"], artifact["sha256"])
            replaced.append(updater._ReplacedArtifact(leaf, previous_content, previous_sha256, artifact["sha256"]))

        for item in tracker.created_files:
            installer._verify_retained_artifact(root_fd, item)
        for artifact in replaced:
            updater._verify_replaced_artifact(root_fd, artifact.leaf, artifact.new_sha256)

        readiness = installer.run_readiness_check(readiness_script_bytes, pathlib.Path(f"/proc/self/fd/{root_fd}"))
        output["readiness"] = readiness
        if readiness["result"] != "READY":
            failure_reason = "post-synchronization readiness verification did not report READY"
        else:
            for agent in installer.SUPPORTED_AGENTS:
                ready = readiness[f"{agent}_ready"]
                if agent in selected_agents and not ready:
                    failure_reason = f"selected agent {agent!r} is not reported ready after synchronization"
                    break
                if agent not in selected_agents and ready:
                    failure_reason = f"unselected agent {agent!r} is falsely reported ready after synchronization"
                    break

        if failure_reason is None:
            expected = sorted([artifact["target_path"] for artifact in added] + [artifact["target_path"] for artifact in updatable])
            if installer.observed_changed_paths_from_retained_root(root_fd) != expected:
                failure_reason = "changed target paths do not match the added-or-updated artifact set exactly"
    except Exception as exc:  # noqa: BLE001 - every ordinary post-write failure rolls back both write kinds
        if isinstance(exc, (SynchronizationError, installer.InstallerInputError, updater.UpdateError)):
            failure_reason = str(exc)
        else:
            failure_reason = f"synchronization failed ({type(exc).__name__})"

    if failure_reason is None:
        tracker.close_all()
        output["writes_completed"] = True
        output["result"] = "synchronized"
        return output

    output["writes_completed"] = False
    output["rollback_attempted"] = True
    replace_completed, _replace_failures = updater._restore_previous_content(root_fd, replaced)
    create_completed, _create_failures = tracker.rollback(root_fd)
    output["rollback_completed"] = replace_completed and create_completed
    output["result"] = "rolled-back"
    if not output["rollback_completed"]:
        raise SynchronizationRollbackError(
            f"synchronization failed and target content could not be fully restored: {failure_reason}", output
        )
    return output


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


def synchronize(
    harness_root: pathlib.Path,
    target_root: pathlib.Path,
    adaptation_plan: pathlib.Path,
    bootstrap_plan: pathlib.Path,
    pilot_evaluation: pathlib.Path,
    installation_request: pathlib.Path,
    installation_report: Optional[pathlib.Path] = None,
    apply: bool = False,
) -> Tuple[dict, int]:
    plan_report, planned, readiness_script_bytes, selected_agents = updater._replay_approved_chain(
        harness_root, target_root, adaptation_plan, bootstrap_plan, pilot_evaluation, installation_request,
    )
    previous_report, installed = _load_previous_report(installation_report, target_root)
    # Deliberately not `updater._verify_refresh_plan_binding`: that one
    # requires the plan's managed scope to equal the retained set exactly,
    # which is right for update and impossible for a growing artifact set.
    # The local variant permits only the growth the plan declares, and
    # verifies that declaration against both arithmetic and the replay.
    _verify_refresh_plan_binding(adaptation_plan, previous_report, installed, planned)
    # Ordered after the refresh binding so a refresh-specific defect is
    # reported with its own diagnosis rather than as a bare scope violation.
    # This restores the one ownership check the approved-chain replay's
    # `evaluate_conflicts` bypass throws away, and it applies to every plan:
    # creating outside the approved managed scope is never allowed, whether
    # or not the plan carries a refresh baseline.
    _verify_replayed_paths_within_managed_scope(adaptation_plan, planned)
    updater._verify_target_identity(target_root, plan_report, previous_report)

    root_fd = installer._open_root_directory_fd(target_root.resolve())
    try:
        entries, added, updatable, blocked = _classify_all(root_fd, planned, installed)
        output = _build_output(plan_report, previous_report, entries, apply)

        if blocked:
            output["conflicts"] = blocked
            output["blocked"] = True
            output["result"] = "blocked"
            return output, 2
        if not added and not updatable:
            output["result"] = "already-current"
            return output, 0
        if not apply:
            return output, 0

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
        updater._require_rename_dir_fd_support()

        clean = not installer.observed_changed_paths_from_retained_root(root_fd)
        output["target_worktree_clean"] = clean
        if not clean:
            output["conflicts"] = [{
                "code": "target-worktree-dirty",
                "target_path": "<worktree>",
                "reason": "synchronization must not proceed from a dirty target worktree",
            }]
            output["blocked"] = True
            output["result"] = "blocked"
            return output, 2

        # Re-classify under the lock: nothing may have changed between the
        # preview scan above and the first write below.
        entries, added, updatable, blocked = _classify_all(root_fd, planned, installed)
        output["artifacts"] = entries
        if blocked:
            output["conflicts"] = blocked
            output["blocked"] = True
            output["result"] = "blocked"
            return output, 2
        if not added and not updatable:
            output["result"] = "already-current"
            return output, 0

        output = _apply_synchronization(
            root_fd, added, updatable, installed, readiness_script_bytes, selected_agents, output
        )
        return output, 0 if output["result"] == "synchronized" else 2
    finally:
        os.close(root_fd)


def render_output(output: dict) -> str:
    return json.dumps(output, ensure_ascii=False, indent=2) + "\n"


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise SynchronizationError(f"argument error: {message}")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(description="Core-only embedded harness synchronization (preview by default).")
    for name in (
        "harness-root", "target-root", "adaptation-plan", "bootstrap-plan",
        "pilot-evaluation", "installation-request",
    ):
        parser.add_argument("--" + name, required=True, type=pathlib.Path)
    parser.add_argument(
        "--installation-report", required=False, default=None, type=pathlib.Path,
        help="Previous installation, update, or synchronization report. When omitted, the durable "
             "baseline inside the target's own installation record is used instead.",
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="Create added artifacts and replace unmodified existing ones. Without this option the "
             "run is a read-only preview.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    try:
        arguments = vars(_build_arg_parser().parse_args(argv))
        output, status = synchronize(**{key.replace("-", "_"): value for key, value in arguments.items()})
    except SynchronizationRollbackError as exc:
        print(str(exc), file=sys.stderr)
        sys.stdout.write(render_output(exc.report))
        return 1
    except (SynchronizationError, installer.InstallerInputError, updater.UpdateError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    sys.stdout.write(render_output(output))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
