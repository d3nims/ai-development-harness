#!/usr/bin/env python3
"""Fast path: install or update the Core-only harness in one command.

The detailed path (inspect, adaptation, plan, assurance, bootstrap, pilot
plan, pilot run, evaluation, installation request, install) stays available
for whoever needs that assurance trail. This program covers the common case
with two modes:

* preview (default): writes nothing and prints what would change;
* `--apply`: performs exactly the previewed change.

Everything the hand-written documents used to supply is derived from the
target repository, its existing installation record (if any), and sensible
defaults. The only required input on a fresh install is the project-local
authority document (`--project-local-authority`); on an update every value
is carried forward from the target's own installation record.

It works for targets installed by any earlier version, including records
with no `lifecycle_baseline`. The previous baseline is the record's own
artifact digest list, cross-checked by re-rendering the recorded harness
commit's templates from this repository's Git history. A file is replaced
only when its current content equals one of those baselines (the harness
wrote it and nobody changed it); anything else is a target modification and
is never overwritten.

Safety properties are the existing installer's and lifecycle tools', reused
rather than re-implemented:

* harness provenance is verified byte-for-byte against the pinned commit
  (`install_embedded_harness.verify_harness_provenance_and_load_sources`);
* artifacts and the three records are rendered by the installer's own
  `plan_artifacts`, so the records (including `lifecycle_baseline` and
  `policy_bindings`) have the same shape as a detailed-path installation;
* a fresh install is written by the installer's own all-or-rollback apply
  (Linux, macOS, Windows);
* an update is written by the synchronizer's own all-or-rollback
  transaction (create + atomic replace, readiness verification, exact
  changed-path check, restore on failure), which needs Linux `openat2`;
* symlinks, hard links, and non-regular files are refused, the target must
  be a clean Git worktree on a task branch other than its default branch,
  and nothing is committed, pushed, or upgraded automatically.

Usage:

    python3 scripts/install_or_update_harness.py --target-root PATH \
      [--project-local-authority PATH] [--agents claude,codex] \
      [--default-branch NAME] [--project-kind KIND] \
      [--keep-modified] [--json] [--apply]

Exit status:

    0  valid preview, already current, or a completed install/update
    2  blocked (nothing written) or a failure that was fully rolled back
    1  invalid input or an unrecoverable failure
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import stat
import sys
from typing import Dict, List, Optional, Sequence, Tuple

import install_embedded_harness as installer

MODE = "embedded-harness-fast-path"
SCHEMA_VERSION = 1
RECORD_LEAF = ".ai-harness-installation.json"
ADAPTATION_LEAF = ".ai-harness-adaptation.json"
PROVENANCE_LEAF = ".ai-harness-provenance.json"
RECORD_LEAVES = frozenset({RECORD_LEAF, ADAPTATION_LEAF, PROVENANCE_LEAF})
DEFAULT_PROCEDURE_PATH = "PROJECT_RULES.md"
HARNESS_ROOT_DEFAULT = pathlib.Path(__file__).resolve().parent.parent

# Actions a file can take. Only the last three block.
WRITE_ACTIONS = frozenset({"add", "update"})
BLOCKING_ACTIONS = frozenset({"blocked-modified", "blocked-occupied", "blocked-unsafe"})

_ABSENT = object()
_UNSAFE = object()


class FastPathError(ValueError):
    pass


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _matches(current: bytes, digests: Sequence[Optional[str]]) -> bool:
    """Exact match, or a match after CRLF -> LF (a Windows checkout with
    `core.autocrlf` rewrites line endings without changing content)."""
    wanted = {digest for digest in digests if digest}
    if _sha256(current) in wanted:
        return True
    return b"\r\n" in current and _sha256(current.replace(b"\r\n", b"\n")) in wanted


# ---------------------------------------------------------------------------
# Reading target state
# ---------------------------------------------------------------------------


def _read_leaf_portable(target_root: pathlib.Path, leaf: str):
    """Current bytes of one flat leaf, `_ABSENT`, or `_UNSAFE` (a symlink,
    reparse point, hard link, or anything that is not a regular file)."""
    installer._require_flat_leaf(leaf)
    path = target_root / leaf
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        return _ABSENT
    if installer._is_link(path) or not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        return _UNSAFE
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return _UNSAFE
    try:
        after = os.fstat(fd)
        if not stat.S_ISREG(after.st_mode) or (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
            return _UNSAFE
        with os.fdopen(os.dup(fd), "rb") as handle:
            return handle.read()
    finally:
        os.close(fd)


def _retained_root_reader(root_fd: int):
    """The same question asked through the retained root descriptor (Linux
    `openat2`), used again under the apply lock."""
    def read(leaf: str):
        try:
            fd = installer._openat2(root_fd, leaf, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        except FileNotFoundError:
            return _ABSENT
        except OSError:
            return _UNSAFE
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return _UNSAFE
            chunks, offset = [], 0
            while True:
                chunk = os.pread(fd, 65536, offset)
                if not chunk:
                    return b"".join(chunks)
                chunks.append(chunk)
                offset += len(chunk)
        finally:
            os.close(fd)
    return read


def _load_target_json(target_root: pathlib.Path, leaf: str, *, required_record: Optional[str]) -> Optional[dict]:
    current = _read_leaf_portable(target_root, leaf)
    if current is _ABSENT:
        return None
    if current is _UNSAFE:
        raise FastPathError(f"{leaf} is a symlink or not a regular file; refusing to read it")
    try:
        document = installer.load_strict_json_bytes(current.replace(b"\r\n", b"\n"), leaf)
    except installer.InstallerInputError as exc:
        if required_record is None:
            return None
        raise FastPathError(f"{leaf} is not valid JSON: {exc}") from exc
    if required_record is not None and document.get("record") != required_record:
        raise FastPathError(f"{leaf} is not a Core-only {required_record} record")
    if required_record == "installation":
        for key in ("target_project", "harness_source"):
            if not isinstance(document.get(key), dict):
                raise FastPathError(f"{leaf} has no valid {key}")
    return document


# ---------------------------------------------------------------------------
# Deriving what the hand-written documents used to supply
# ---------------------------------------------------------------------------


def _git(root: pathlib.Path, args: Sequence[str]) -> Tuple[int, str]:
    return installer._run_git(root, list(args))


def _harness_source(harness_root: pathlib.Path) -> Tuple[dict, Dict[str, bytes]]:
    installer._require_git_repository(harness_root, "--harness-root")
    repository = installer._observed_repository_identity(harness_root, "--harness-root")
    head = installer._require_git(harness_root, ["rev-parse", "HEAD"], "--harness-root").strip()
    if not installer.COMMIT_SHA_PATTERN.match(head):
        raise FastPathError("--harness-root HEAD is not a resolvable commit")
    version_bytes = installer._verify_pinned_bytes(harness_root, head, installer.VERSION_FILE_PATH)
    source = {"repository": repository, "version": version_bytes.decode("utf-8").strip(), "commit": head}
    _head, verified = installer.verify_harness_provenance_and_load_sources(harness_root, source)
    return source, verified


def _default_branch(target_root: pathlib.Path, flag: Optional[str], record: Optional[dict]) -> str:
    if flag:
        return flag
    recorded = (record or {}).get("target_project", {}).get("default_branch")
    if installer._is_valid_git_branch_name(recorded):
        return recorded
    code, out = _git(target_root, ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"])
    if code == 0 and out.strip().startswith("origin/"):
        return out.strip()[len("origin/"):]
    existing = [name for name in ("main", "master")
                if _git(target_root, ["rev-parse", "--verify", "--quiet", f"refs/heads/{name}"])[0] == 0]
    if len(existing) == 1:
        return existing[0]
    raise FastPathError("could not tell the target's default branch; pass --default-branch NAME")


def _policy_bindings(record: Optional[dict], notes: List[str]) -> List[dict]:
    """Carry the record's declaration forward; answer any role it does not
    cover with the verifiable default (the installed PROJECT_RULES.md links
    every policy file, which `check_policy_binding_drift.py` re-checks)."""
    kept: List[dict] = []
    declaration = (record or {}).get("policy_bindings")
    if isinstance(declaration, dict) and isinstance(declaration.get("bindings"), list):
        for entry in declaration["bindings"]:
            if isinstance(entry, dict) and entry.get("role") in installer.POLICY_BEARING_ROLES:
                kept.append(entry)
            else:
                notes.append(f"dropped a policy binding for a role this version no longer has: {entry.get('role') if isinstance(entry, dict) else entry!r}")
    covered = {entry["role"] for entry in kept}
    defaulted = sorted(installer.POLICY_BEARING_ROLES - covered)
    if defaulted:
        notes.append(
            f"policy bindings defaulted to 'embedded-in-procedure: {DEFAULT_PROCEDURE_PATH}' for: " + ", ".join(defaulted)
        )
    kept += [{"role": role, "binding": "embedded-in-procedure", "procedure_path": DEFAULT_PROCEDURE_PATH}
             for role in defaulted]
    try:
        return installer._require_policy_bindings("policy_bindings", kept)
    except installer.InstallerInputError as exc:
        raise FastPathError(f"the target's recorded policy bindings are invalid: {exc}") from exc


def _protected_resources(adaptation_record: Optional[dict]) -> List[str]:
    value = (adaptation_record or {}).get("protected_resources", [])
    try:
        return installer._require_safe_path_list("protected_resources", value)
    except installer.InstallerInputError as exc:
        raise FastPathError(f"{ADAPTATION_LEAF} protected_resources are invalid: {exc}") from exc


# ---------------------------------------------------------------------------
# Previous baseline (any earlier version)
# ---------------------------------------------------------------------------


def _render_old_template(text: str, bindings: Dict[str, str]) -> Optional[str]:
    names = set(installer.PLACEHOLDER_PATTERN.findall(text))
    if not names <= set(bindings):
        return None
    return installer.PLACEHOLDER_PATTERN.sub(lambda match: bindings[match.group(1)], text)


def _previous_baseline(
    harness_root: pathlib.Path, record: dict, provenance: Optional[dict]
) -> Tuple[Dict[str, List[str]], dict]:
    """`{leaf: [acceptable previous digests]}` plus a summary.

    The record's own digest list is the first witness. The second is this
    repository's Git history: each recorded template or verbatim file is
    re-rendered at the recorded harness commit with the recorded bindings.
    Either witness proves the harness wrote that exact content.
    """
    baseline = record.get("lifecycle_baseline")
    entries = baseline.get("artifacts") if isinstance(baseline, dict) else None
    source_label = "lifecycle_baseline"
    if not isinstance(entries, list) or not entries:
        entries = record.get("artifacts")
        source_label = "record artifacts (legacy record without lifecycle_baseline)"
    if not isinstance(entries, list) or not entries:
        raise FastPathError(f"{RECORD_LEAF} records no installed artifacts")

    digests: Dict[str, List[str]] = {}
    for entry in entries:
        leaf = entry.get("target_path") if isinstance(entry, dict) else None
        digest = entry.get("sha256") if isinstance(entry, dict) else None
        if not isinstance(leaf, str) or not isinstance(digest, str) or not installer.SHA256_PATTERN.match(digest):
            raise FastPathError(f"{RECORD_LEAF} has an invalid artifact entry")
        installer._require_flat_leaf(leaf)
        digests[leaf] = [digest]

    old_source = record["harness_source"]
    commit = old_source.get("commit")
    bindings = {
        "TARGET_REPOSITORY": (record.get("target_project") or {}).get("repository"),
        "PROJECT_LOCAL_AUTHORITY_PATH": record.get("project_local_authority_path"),
        "HARNESS_REPOSITORY": old_source.get("repository"),
        "HARNESS_VERSION": old_source.get("version"),
        "HARNESS_COMMIT": commit,
    }
    bindings = {key: value for key, value in bindings.items() if isinstance(value, str)}
    sources: Dict[str, str] = {}
    bundle_sources = (provenance or {}).get("bundle_sources")
    for item in bundle_sources if isinstance(bundle_sources, list) else []:
        if isinstance(item, dict) and isinstance(item.get("target_path"), str) and installer._is_safe_repo_relative_path(item.get("source_path")):
            sources[item["target_path"]] = item["source_path"]

    agreed = differed = unavailable = 0
    history_ok = isinstance(commit, str) and bool(installer.COMMIT_SHA_PATTERN.match(commit))
    for leaf in sorted(digests):
        source_path = sources.get(leaf)
        if leaf in RECORD_LEAVES or source_path is None or not history_ok:
            unavailable += leaf not in RECORD_LEAVES
            continue
        try:
            oid = installer._verify_git_tree_entry_is_regular_file(harness_root, commit, source_path)
            raw = installer._git_blob_bytes(harness_root, oid)
        except installer.InstallerInputError:
            unavailable += 1
            continue
        if source_path.endswith(".tmpl"):
            try:
                rendered = _render_old_template(raw.decode("utf-8"), bindings)
            except UnicodeDecodeError:
                rendered = None
            if rendered is None:
                unavailable += 1
                continue
            raw = rendered.encode("utf-8")
        digest = _sha256(raw)
        if digest == digests[leaf][0]:
            agreed += 1
        else:
            differed += 1
            digests[leaf].append(digest)
    summary = {
        "source": source_label,
        "artifact_count": len(digests) + (0 if RECORD_LEAF in digests else 1),
        "from_harness_source": old_source or None,
        "history_check": {"matched": agreed, "differed": differed, "unavailable": unavailable},
    }
    return digests, summary


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def _classify(
    read, planned: Sequence[dict], previous: Dict[str, List[str]], has_record: bool, keep_modified: bool
) -> List[dict]:
    planned_by_leaf = {artifact["target_path"]: artifact for artifact in planned}
    files: List[dict] = []
    for leaf in sorted(set(planned_by_leaf) | set(previous)):
        artifact = planned_by_leaf.get(leaf)
        current = read(leaf)
        entry = {"path": leaf, "current_sha256": _sha256(current) if isinstance(current, bytes) else None}
        if artifact is None:
            entry.update(action="no-longer-managed", reason="this version no longer installs it; left in place")
        elif current is _ABSENT:
            entry.update(action="add", reason="new in this version" if leaf not in previous else "was missing; restored")
        elif current is _UNSAFE:
            entry.update(action="blocked-unsafe", reason="symlink, hard link, or not a regular file; never touched")
        elif _matches(current, [artifact["sha256"]]):
            entry.update(action="current", reason="already this version")
        elif leaf == RECORD_LEAF and has_record:
            entry.update(action="update", reason="installation record")
        elif leaf in previous and _matches(current, previous[leaf]):
            entry.update(action="update", reason="unchanged since the harness installed it")
        elif leaf not in previous:
            entry.update(action="blocked-occupied", reason="a file the harness never installed already exists here")
        elif keep_modified:
            entry.update(action="keep-modified", reason="changed in the target since installation; left as is (--keep-modified)")
        else:
            entry.update(action="blocked-modified", reason="changed in the target since installation; never overwritten")
        files.append(entry)
    # When every content file is already current, the three records are
    # left alone too: they only re-describe the same installation.
    content = [entry for entry in files if entry["path"] not in RECORD_LEAVES]
    if all(entry["action"] in ("current", "no-longer-managed") for entry in content):
        for entry in files:
            if entry["path"] in RECORD_LEAVES and entry["action"] == "update":
                entry.update(action="current", reason="installation record; nothing else changes")
    return files


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def _base_output(apply: bool) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": MODE,
        "operation": "apply" if apply else "preview",
        "kind": None,
        "result": None,
        "harness_source": None,
        "previous": None,
        "target": None,
        "files": [],
        "blockers": [],
        "notes": [],
        "readiness": None,
        "writes_attempted": False,
        "writes_completed": False,
        "rollback_attempted": False,
        "rollback_completed": False,
        "automatic_upgrade_performed": False,
        "target_git_commit_performed": False,
        "target_git_push_performed": False,
        "target_pull_request_created": False,
    }


def run(
    target_root: pathlib.Path,
    harness_root: pathlib.Path = HARNESS_ROOT_DEFAULT,
    project_local_authority: Optional[str] = None,
    agents: Optional[Sequence[str]] = None,
    default_branch: Optional[str] = None,
    project_kind: Optional[str] = None,
    keep_modified: bool = False,
    apply: bool = False,
) -> Tuple[dict, int]:
    if sys.platform == "win32":
        installer._harden_windows_executable_lookup()
    output = _base_output(apply)
    try:
        harness_resolved = harness_root.resolve()
        target_resolved = target_root.resolve()
    except OSError as exc:
        raise FastPathError(f"could not resolve a supplied root: {exc}") from exc
    if not target_resolved.is_dir():
        raise FastPathError("--target-root must be an existing directory")
    if harness_resolved == target_resolved or harness_resolved in target_resolved.parents \
            or target_resolved in harness_resolved.parents:
        raise FastPathError("--harness-root and --target-root must not overlap")

    harness_source, verified_bytes = _harness_source(harness_resolved)
    output["harness_source"] = harness_source

    installer._require_git_repository(target_resolved, "--target-root")
    repository = installer._observed_repository_identity(target_resolved, "--target-root")
    record = _load_target_json(target_resolved, RECORD_LEAF, required_record="installation")
    adaptation_record = _load_target_json(target_resolved, ADAPTATION_LEAF, required_record=None)
    provenance_record = _load_target_json(target_resolved, PROVENANCE_LEAF, required_record=None)
    notes: List[str] = output["notes"]

    if record is not None:
        recorded_repository = (record.get("target_project") or {}).get("repository")
        if recorded_repository != repository:
            raise FastPathError(
                f"{RECORD_LEAF} belongs to {recorded_repository!r}, but this target's origin is {repository!r}"
            )
        previous, summary = _previous_baseline(harness_resolved, record, provenance_record)
        output["previous"] = summary
        output["kind"] = "update" if summary["source"] == "lifecycle_baseline" else "legacy-update"
    else:
        previous = {}
        output["kind"] = "fresh-install"

    authority = project_local_authority or (record or {}).get("project_local_authority_path")
    if not authority:
        raise FastPathError(
            "a fresh install needs --project-local-authority PATH: an existing Markdown file in the target "
            "that holds this project's own rules (for example docs/PROJECT_LOCAL_AUTHORITY.md)"
        )
    if not installer._is_safe_repo_relative_path(authority) or not authority.endswith(".md"):
        raise FastPathError("--project-local-authority must be a safe repository-relative .md path")

    if agents is None:
        recorded_agents = (record or {}).get("selected_agents")
        agents = recorded_agents if isinstance(recorded_agents, list) and recorded_agents else list(installer.SUPPORTED_AGENTS)
    try:
        agents = installer._require_selected_agents("--agents", sorted(set(agents)))
    except installer.InstallerInputError as exc:
        raise FastPathError(str(exc)) from exc

    kind = project_kind or (record or {}).get("target_project", {}).get("project_kind") or "other"
    if kind not in installer.PROJECT_KINDS:
        raise FastPathError(f"--project-kind must be one of {sorted(installer.PROJECT_KINDS)}")
    base_branch = _default_branch(target_resolved, default_branch, record)

    code, branch = _git(target_resolved, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    branch = branch.strip() if code == 0 else ""
    head = installer._require_git(target_resolved, ["rev-parse", "HEAD"], "--target-root").strip()
    clean = not installer.observed_changed_paths(target_resolved)
    output["target"] = {
        "repository": repository, "default_branch": base_branch, "branch": branch or None,
        "head": head, "worktree_clean": clean, "project_kind": kind,
        "project_local_authority_path": authority, "selected_agents": list(agents),
    }
    blockers: List[str] = output["blockers"]
    if not branch:
        blockers.append("the target HEAD is detached; switch to a task branch (git switch -c agent/harness-update)")
    elif branch == base_branch or not installer._is_valid_git_branch_name(branch):
        blockers.append(
            f"the target is on its default branch {base_branch!r}; switch to a task branch first "
            "(git switch -c agent/harness-update) so the change goes through review"
        )
    if not clean:
        blockers.append("the target worktree has uncommitted changes; commit or stash them first")

    bound_request = {
        "harness_source": harness_source,
        "target_project": {"repository": repository, "default_branch": base_branch, "project_kind": kind},
        "target_task_branch": branch or "detached-head",
        "expected_target_base_commit": head,
        "project_local_authority_path": authority,
        "selected_agents": list(agents),
        "policy_bindings": _policy_bindings(record, notes),
    }
    try:
        installer.validate_project_local_authority(target_resolved, bound_request, agents)
    except installer.InstallerInputError as exc:
        raise FastPathError(str(exc).replace("installation-request.project_local_authority_path", "--project-local-authority")) from exc

    protected = _protected_resources(adaptation_record)
    managed_paths = sorted(spec.target for spec in installer._selected_specs(agents))
    request_digest = _sha256(installer.canonical_json_bytes({"mode": MODE, **bound_request}))
    planned = installer.plan_artifacts(
        verified_bytes, bound_request, {"managed_paths": managed_paths, "protected_resources": protected},
        {"fast_path_request_sha256": request_digest},
    )
    rules = next(artifact for artifact in planned if artifact["target_path"] == DEFAULT_PROCEDURE_PATH)
    leaf_by_role = {spec.role: spec.target for spec in installer.ARTIFACT_SPECS}
    for binding in bound_request["policy_bindings"]:
        if binding.get("procedure_path") == DEFAULT_PROCEDURE_PATH and leaf_by_role[binding["role"]].encode() not in rules["content"]:
            raise FastPathError(f"internal: {DEFAULT_PROCEDURE_PATH} does not reference {leaf_by_role[binding['role']]}")
    for artifact in planned:
        if installer._overlaps_protected_resource(artifact["target_path"], protected):
            blockers.append(f"{artifact['target_path']} overlaps a protected resource declared in {ADAPTATION_LEAF}")

    files = _classify(
        lambda leaf: _read_leaf_portable(target_resolved, leaf), planned, previous, record is not None, keep_modified
    )
    output["files"] = files
    file_blocks = [entry for entry in files if entry["action"] in BLOCKING_ACTIONS]
    if any(entry["action"] == "blocked-modified" for entry in file_blocks):
        notes.append(
            "modified files are never overwritten: restore them (git checkout -- FILE) and move project rules "
            f"into {authority}, or rerun with --keep-modified to update everything else and leave them as is"
        )
    kept_rules = next((e for e in files if e["path"] == DEFAULT_PROCEDURE_PATH and e["action"] == "keep-modified"), None)
    if kept_rules is not None:
        kept_text = _read_leaf_portable(target_resolved, DEFAULT_PROCEDURE_PATH)
        unlinked = sorted(
            leaf_by_role[b["role"]] for b in bound_request["policy_bindings"]
            if b.get("procedure_path") == DEFAULT_PROCEDURE_PATH
            and isinstance(kept_text, bytes) and leaf_by_role[b["role"]].encode() not in kept_text
        )
        if unlinked:
            notes.append(
                f"the kept {DEFAULT_PROCEDURE_PATH} does not link " + ", ".join(unlinked)
                + "; add those links yourself (check_policy_binding_drift.py reports them as drifted until then)"
            )
    writes = [entry for entry in files if entry["action"] in WRITE_ACTIONS]

    if file_blocks or blockers:
        output["result"] = "blocked"
        return output, 2
    if not writes:
        output["result"] = "already-current"
        return output, 0
    if not apply:
        output["result"] = "would-change"
        return output, 0
    return _apply(output, target_root, target_resolved, planned, previous, record is not None,
                  keep_modified, files, verified_bytes, agents)


def _apply(output, target_root, target_resolved, planned, previous, has_record, keep_modified,
           files, verified_bytes, agents) -> Tuple[dict, int]:
    by_leaf = {artifact["target_path"]: artifact for artifact in planned}
    readiness_bytes = verified_bytes[installer.READINESS_SCRIPT_PATH]
    adds = [by_leaf[entry["path"]] for entry in files if entry["action"] == "add"]
    updates = [entry for entry in files if entry["action"] == "update"]

    if not updates:
        # Only new files: the installer's own all-or-rollback apply, on every platform it supports.
        report = {"conflicts": [], "blocked": False, "result": "planned", "readiness": None,
                  "concurrency_control": {"acquired": False}, "writes_attempted": False,
                  "writes_completed": False, "rollback_attempted": False, "rollback_completed": False}
        apply_fn = installer._apply_installation_windows if sys.platform == "win32" else installer.apply_installation
        try:
            report = apply_fn(readiness_bytes, target_root, target_resolved, adds, agents, report)
        except installer.InstallerRollbackError as exc:
            _copy_write_state(output, exc.report)
            output["result"] = "rolled-back"
            raise FastPathRollbackError(str(exc), output) from exc
        _copy_write_state(output, report)
        if report["result"] == "installed":
            output["result"] = "installed" if not has_record else "updated"
            return output, 0
        if report["result"] == "blocked":
            output["blockers"].extend(conflict["reason"] for conflict in report["conflicts"])
        output["result"] = report["result"]
        return output, 2

    if not sys.platform.startswith("linux"):
        output["blockers"].append(
            "replacing existing files needs Linux openat2 (same as update_embedded_harness.py); "
            "run --apply from Linux or WSL"
        )
        output["result"] = "blocked"
        return output, 2

    import fcntl
    import synchronize_embedded_harness as sync
    import update_embedded_harness as updater

    root_fd = installer._open_root_directory_fd(target_resolved)
    try:
        try:
            fcntl.flock(root_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            output["blockers"].append("another process holds the target-root lock")
            output["result"] = "blocked"
            return output, 2
        installer._probe_openat2(root_fd)
        updater._require_rename_dir_fd_support()
        if installer.observed_changed_paths_from_retained_root(root_fd):
            output["blockers"].append("the target worktree changed after preview")
            output["result"] = "blocked"
            return output, 2
        # Classify again under the lock through the retained root; nothing
        # may have changed between preview and the first write.
        read = _retained_root_reader(root_fd)
        again = _classify(read, planned, previous, has_record, keep_modified)
        if [(e["path"], e["action"]) for e in again] != [(e["path"], e["action"]) for e in files]:
            output["blockers"].append("target files changed after preview; run the preview again")
            output["result"] = "blocked"
            return output, 2
        adds = [by_leaf[e["path"]] for e in again if e["action"] == "add"]
        replaced = [by_leaf[e["path"]] for e in again if e["action"] == "update"]
        current_digests = {e["path"]: e["current_sha256"] for e in again if e["action"] == "update"}
        state = {"writes_attempted": False, "writes_completed": False, "rollback_attempted": False,
                 "rollback_completed": False, "readiness": None, "result": None}
        try:
            state = sync._apply_synchronization(root_fd, adds, replaced, current_digests, readiness_bytes, agents, state)
        except sync.SynchronizationRollbackError as exc:
            _copy_write_state(output, exc.report)
            output["result"] = "rolled-back"
            raise FastPathRollbackError(str(exc), output) from exc
        _copy_write_state(output, state)
        if state["result"] == "synchronized":
            output["result"] = "updated" if has_record else "installed"
            return output, 0
        output["result"] = "rolled-back"
        return output, 2
    finally:
        os.close(root_fd)


class FastPathRollbackError(FastPathError):
    def __init__(self, message: str, report: dict) -> None:
        super().__init__(message)
        self.report = report


def _copy_write_state(output: dict, state: dict) -> None:
    for key in ("readiness", "writes_attempted", "writes_completed", "rollback_attempted", "rollback_completed"):
        output[key] = state.get(key, output[key])


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

_LABEL = {
    "add": "add", "update": "update", "current": "current", "no-longer-managed": "leave",
    "keep-modified": "keep", "blocked-modified": "BLOCKED", "blocked-occupied": "BLOCKED", "blocked-unsafe": "BLOCKED",
}


def render_text(output: dict) -> str:
    lines: List[str] = []
    source = output.get("harness_source") or {}
    target = output.get("target") or {}
    previous = output.get("previous") or {}
    mode = "preview, nothing written" if output["operation"] == "preview" else "apply"
    lines.append(f"Harness fast path ({mode}): {output.get('kind')}")
    lines.append(f"  target   {target.get('repository')} on {target.get('branch')} (default {target.get('default_branch')})")
    old = previous.get("from_harness_source") or {}
    lines.append(f"  harness  {old.get('version', '-')} -> {source.get('version')} ({str(source.get('commit'))[:7]})")
    if previous:
        check = previous["history_check"]
        lines.append(
            f"  baseline {previous['source']}, {previous['artifact_count']} files; "
            f"git-history check matched {check['matched']}, differed {check['differed']}, unavailable {check['unavailable']}"
        )
    for entry in output["files"]:
        if entry["action"] == "current":
            continue
        lines.append(f"  {_LABEL[entry['action']]:<8} {entry['path']}  ({entry['reason']})")
    current = sum(1 for entry in output["files"] if entry["action"] == "current")
    if current:
        lines.append(f"  current  {current} file(s) already this version")
    for blocker in output["blockers"]:
        lines.append(f"  BLOCKED  {blocker}")
    for note in output["notes"]:
        lines.append(f"  note     {note}")
    counts = {action: sum(1 for e in output["files"] if e["action"] == action) for action in ("add", "update")}
    result = output["result"]
    summary = {
        "would-change": f"would add {counts['add']}, update {counts['update']}. Run again with --apply to write.",
        "already-current": "already current; nothing to do.",
        "blocked": "blocked; nothing was written.",
        "installed": f"installed ({counts['add']} files). Review and commit on your task branch.",
        "updated": f"updated (added {counts['add']}, replaced {counts['update']}). Review and commit on your task branch.",
        "rolled-back": "failed and rolled back; the target is unchanged.",
    }.get(result, str(result))
    lines.append(f"Result: {summary}")
    return "\n".join(lines) + "\n"


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise FastPathError(f"argument error: {message}")


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(description="Install or update the Core-only harness (preview by default).")
    parser.add_argument("--target-root", required=True, type=pathlib.Path)
    parser.add_argument("--harness-root", type=pathlib.Path, default=HARNESS_ROOT_DEFAULT,
                        help="this harness checkout (default: the repository this script is in)")
    parser.add_argument("--project-local-authority", default=None,
                        help="target Markdown file with project rules; required on a fresh install")
    parser.add_argument("--agents", default=None, help="comma-separated: claude,codex (default: recorded, else both)")
    parser.add_argument("--default-branch", default=None)
    parser.add_argument("--project-kind", default=None)
    parser.add_argument("--keep-modified", action="store_true",
                        help="leave target-modified files as they are and update the rest")
    parser.add_argument("--json", action="store_true", help="print the full JSON result instead of text")
    parser.add_argument("--apply", action="store_true", help="write the previewed change")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    try:
        args = _build_arg_parser().parse_args(argv)
        agents = [item.strip() for item in args.agents.split(",") if item.strip()] if args.agents else None
        output, status = run(
            args.target_root, args.harness_root, args.project_local_authority, agents,
            args.default_branch, args.project_kind, args.keep_modified, args.apply,
        )
    except FastPathRollbackError as exc:
        print(str(exc), file=sys.stderr)
        sys.stdout.write(json.dumps(exc.report, ensure_ascii=False, indent=2) + "\n")
        return 1
    except (ValueError, installer.InstallerInputError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    text = json.dumps(output, ensure_ascii=False, indent=2) + "\n" if args.json else render_text(output)
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()
    return status


if __name__ == "__main__":
    raise SystemExit(main())
