#!/usr/bin/env python3
"""Add-on: install the version-check script and its session-start hook.

Two artifacts this program creates, and only these two:

  * `.ai-harness-check_harness_version.py` -- a verbatim copy of
    `check_harness_version.py` from `--harness-root`, placed in the target
    so a hook can run it without a harness checkout at session time;
  * one `SessionStart` hook entry in `.claude/settings.json` that runs it
    in `--hook-mode`.

It is deliberately not part of `install_embedded_harness.py`'s fixed
19-artifact write surface, for the same reason
`install_policy_binding_hook.py` is not: this operation performs network
access at session-start time, a materially different risk profile from
every artifact the Core-only installer places, none of which ever reaches
the network. Folding a network-performing artifact into the always-on
installer would make that boundary an installer-wide claim this program
would then be responsible for keeping true; keeping it a separate,
explicitly-run add-on keeps the boundary exactly where it already is.

It follows `install_policy_binding_hook.py`'s own discipline and reuses
its purely structural, command-independent helpers (`_contained`,
`HOOK_EVENT`) rather than re-implementing them; the parts that differ --
the hook's own command text, copying a second file into the target with
its own create-and-rollback transaction, and the checks below that have
no equivalent in the policy-binding hook -- are implemented locally. This
program deliberately does **not** reuse `policy_hook._write_atomically`
for its own writes to `.claude/settings.json`, even though that function
is otherwise purely structural: see `_write_config_atomically`'s own
docstring for why sharing its fixed staging-file name across two
independent, uncoordinated writers to the very same file turned out to
be a real, recurring source of ownership-attribution bugs across several
rounds of review, not merely a theoretical one.

Copying a new executable into the target that then runs automatically on
every session start is a higher-stakes write than anything
`install_policy_binding_hook.py` does (which only ever references an
artifact the Core-only installer already placed and verified). Three
checks follow from that, none of which is optional:

  * `--harness-root`'s own `remote.origin.url` is compared against the
    target's retained `harness_source.repository` before any byte from it
    is trusted (`_verify_harness_root_identity`), using the installer's
    own `owner/name` derivation unchanged. Without this, an unrelated or
    substituted checkout that merely happens to contain a file at
    `scripts/check_harness_version.py` would still pass;
  * the script is read via `git show HEAD:scripts/check_harness_version.py`
    at that now-identity-verified `--harness-root`, never via a plain
    filesystem read, so an accidentally modified or uncommitted working
    tree can never be copied into the target and executed there;
  * the target's retained installation record is read through the same
    parser the installed script itself will use
    (`check_harness_version._read_installed_harness_source`), not merely
    checked for existence, so this program never installs a hook that is
    structurally present yet permanently unable to report anything (see
    `_require_usable_core_installation`).

What this program will and will not do:

  * it only ever ADDS the script file and the hook entry; no other file,
    key, hook, or value is altered, reordered, or removed;
  * it refuses when either artifact already exists, rather than duplicating
    or silently overwriting one;
  * it refuses when the target has no completed Core-only installation, or
    one whose retained record cannot yield a usable `harness_source` (see
    above): this add-on assumes a base installation already exists, the
    same way the policy-binding hook assumes the readiness checker already
    exists;
  * it never creates `.claude/`, the same restraint the policy-binding
    hook installer applies;
  * it never follows a symlink at any component it writes through;
  * it never bakes a remote URL, credential, or anything operator- or
    machine-specific into the hook command. The hook always runs
    `check_harness_version.py` with only `--target-root` and
    `--hook-mode`; that script derives its own default remote URL from the
    target's own installed identity at run time. An operator who wants a
    non-default `--remote-url` adds it to the hook command by hand, as a
    deliberate choice this program does not automate;
  * on any failure partway through *this invocation's own* writes, both
    artifacts it wrote are rolled back together: this is one transaction,
    not two independent writes. It never undoes a write it did not itself
    perform -- if the script creation step fails because a concurrent
    invocation already created it, this invocation touches the
    configuration file only if it had reached its own write of that file,
    never restoring a stale snapshot over another invocation's success.

The contract this program implements is owned by
[docs/HARNESS_VERSION_NOTIFICATION.md](../docs/HARNESS_VERSION_NOTIFICATION.md).

Usage:
    python3 scripts/install_version_notification_hook.py --harness-root PATH --target-root PATH
    python3 scripts/install_version_notification_hook.py --harness-root PATH --target-root PATH --apply
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
from typing import Callable, Dict, List, Optional, Tuple

import check_harness_version as version_checker
import install_embedded_harness as installer
import install_policy_binding_hook as policy_hook

if os.name != "nt":
    import fcntl

MODE = "harness-version-notification-hook-installation"
AGENT_CONFIG_DIR = policy_hook.AGENT_CONFIG_DIR
AGENT_CONFIG_LEAF = policy_hook.AGENT_CONFIG_LEAF
HOOK_EVENT = policy_hook.HOOK_EVENT

VERSION_CHECK_SOURCE = "scripts/check_harness_version.py"
VERSION_CHECK_LEAF = ".ai-harness-check_harness_version.py"
INSTALLATION_RECORD_LEAF = ".ai-harness-installation.json"

# A generous multiple of the version-checker's own default 5-second network
# timeout, bounding the whole hook invocation (process start, JSON parsing,
# and the network call together) far below the platform's 600-second
# per-command default, so a stuck hook cannot silently stall a session
# start for minutes.
HOOK_TIMEOUT_SECONDS = 20

HOOK_ARGUMENTS = '"${CLAUDE_PROJECT_DIR}/' + VERSION_CHECK_LEAF + '" --target-root "${CLAUDE_PROJECT_DIR}" --hook-mode'
# The POSIX command; on Windows the interpreter comes from
# `policy_hook.hook_python_command()` instead.
HOOK_COMMAND = policy_hook.POSIX_PYTHON_COMMAND + " " + HOOK_ARGUMENTS


class VersionHookInstallError(ValueError):
    pass


def _hook_group(command: str) -> dict:
    return {"hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT_SECONDS}]}


def _already_installed(groups: List[dict]) -> bool:
    for group in groups:
        if not isinstance(group, dict):
            continue
        handlers = group.get("hooks")
        if not isinstance(handlers, list):
            continue
        for handler in handlers:
            if isinstance(handler, dict) and policy_hook.is_hook_command(handler.get("command"), HOOK_ARGUMENTS):
                return True
    return False


def _require_usable_core_installation(target_root: pathlib.Path) -> Dict[str, str]:
    """Refuse rather than install a hook that would run forever and never
    have anything to say, and return the retained `harness_source` so the
    caller can bind the rest of this operation to it.

    Mere existence of `.ai-harness-installation.json` is not enough: a
    record written before `lifecycle_baseline` existed in this repository's
    own history has no `harness_source` the version checker can read, so
    `check_harness_version.py` would silently and permanently report
    `check-unavailable` -- installed, wired, and running every session, yet
    never once able to do the one thing it exists for. This reuses the
    version checker's own reader (the same function the installed script
    itself will call) so "the precondition this program checks" and "the
    condition the hook actually needs" can never drift apart.
    """
    record_path = target_root / INSTALLATION_RECORD_LEAF
    if policy_hook._is_link(record_path) or not record_path.is_file():
        raise VersionHookInstallError(
            f"{INSTALLATION_RECORD_LEAF} is absent from this target: a completed Core-only installation "
            "is a precondition for this add-on"
        )
    installed = version_checker._read_installed_harness_source(target_root)
    if installed is None:
        raise VersionHookInstallError(
            f"{INSTALLATION_RECORD_LEAF} does not carry a usable retained harness_source (it likely predates "
            "the durable lifecycle baseline): run scripts/synchronize_embedded_harness.py against this target "
            "first, then retry this add-on"
        )
    return installed


def _run_git_bytes(repo_root: pathlib.Path, args: List[str]) -> Tuple[int, bytes]:
    """Run one fixed-argument, read-only Git command, returning raw stdout
    bytes rather than decoded text -- the source this program copies is
    arbitrary script content, not necessarily strict UTF-8, and byte-exact
    fidelity to what Git itself considers committed matters more here than
    text decoding does."""
    try:
        completed = subprocess.run(
            [installer._resolve_git_executable(), "-C", str(repo_root), *args],
            capture_output=True,
            check=False,
            env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, ValueError, installer.InstallerInputError) as exc:
        raise VersionHookInstallError(f"git {' '.join(args)}: could not be executed: {exc}") from exc
    return completed.returncode, completed.stdout


EXPECTED_HARNESS_HOST = "github.com"


def _remote_host_from_url(url: str) -> Optional[str]:
    """Extract just the host component of a Git remote URL.

    `installer.repository_identity_from_remote_url` (reused unchanged for
    the owner/name comparison below) deliberately discards scheme and host
    everywhere else in this harness -- `harness_source.repository` itself
    is never allowed to carry either, for credential-safety reasons
    unrelated to this check. That means a value like
    `https://attacker.example/<real-owner>/<real-repo>.git` derives the
    exact same owner/name identity as the real repository while pointing
    at an entirely different host, and the owner/name comparison alone
    cannot tell the two apart. This is a narrow, local addition scoped to
    this one check; it does not change what `harness_source.repository`
    itself ever records or accepts.
    """
    text = url.strip()
    if "://" in text:
        authority = text.split("://", 1)[1].split("/", 1)[0]
    elif ":" in text and "/" in text:
        head, _, _tail = text.partition(":")
        if "/" in head:
            return None
        authority = head
    else:
        return None
    authority = authority.rsplit("@", 1)[-1]
    host = authority.split(":", 1)[0].strip().lower()
    return host or None


def _verify_harness_root_identity(harness_root: pathlib.Path, expected_repository: str, trusted_host: str) -> None:
    """Require `--harness-root`'s own `remote.origin.url` to identify the
    exact repository the target's retained `harness_source.repository`
    names, using the installer's own `owner/name` derivation
    (`repository_identity_from_remote_url`) unchanged, plus the host that
    derivation alone cannot check (see `_remote_host_from_url`).

    Without this, reading through `git show HEAD:...` proves only that the
    copied bytes are *some* checkout's actual committed content -- not that
    the checkout is the harness the target is paired with. An unrelated or
    substituted repository that happens to contain a file at
    `scripts/check_harness_version.py` would otherwise pass, and its
    committed bytes would become code this program installs to run
    automatically on every SessionStart.

    `trusted_host` defaults to `EXPECTED_HARNESS_HOST` ("github.com"), the
    same assumption `check_harness_version.py`'s own default remote URL
    already makes, because `harness_source` never records a host at all --
    there is no retained ground truth to compare against beyond "the host
    this whole feature already assumes." An operator whose harness is
    genuinely hosted elsewhere supplies `--trusted-host` explicitly (see
    `main`): without an override here, that operator's harness could never
    pass this check at all, which would make the documented
    non-GitHub-host workaround for the *network* check
    (docs/HARNESS_VERSION_NOTIFICATION.md) permanently unreachable, since
    the add-on could never be installed in the first place.
    """
    code, stdout = _run_git_bytes(harness_root, ["config", "--get", "remote.origin.url"])
    if code != 0 or not stdout.strip():
        raise VersionHookInstallError(
            "--harness-root has no 'remote.origin.url' configured; its identity cannot be verified "
            "against the target's retained harness_source.repository"
        )
    try:
        remote_url = stdout.decode("utf-8", errors="strict").strip()
    except UnicodeDecodeError as exc:
        raise VersionHookInstallError("--harness-root's remote.origin.url is not valid UTF-8") from exc
    host = _remote_host_from_url(remote_url)
    if host != trusted_host:
        raise VersionHookInstallError(
            f"--harness-root's remote host ({host!r}) is not the trusted host ({trusted_host!r}); pass "
            "--trusted-host explicitly if this harness is genuinely hosted elsewhere"
        )
    identity = installer.repository_identity_from_remote_url(remote_url)
    if identity is None or identity != expected_repository:
        raise VersionHookInstallError(
            "--harness-root's repository identity does not match the target's retained "
            "harness_source.repository"
        )


def _read_committed_source_bytes(
    harness_root: pathlib.Path,
    expected_repository: str,
    trusted_host: str,
    source_path: str = VERSION_CHECK_SOURCE,
) -> Tuple[bytes, str]:
    """Read `check_harness_version.py` exactly as committed at
    `--harness-root`'s current `HEAD`, from a checkout first bound to the
    target's own recorded harness identity, never the raw working-tree
    file of an unverified one.

    This program adds a new executable to the target that runs
    automatically on every session start, a materially higher-stakes write
    than referencing an artifact the Core-only installer already verified
    (which is all `install_policy_binding_hook.py` ever does). Reading
    through `git show <commit>:<path>` instead of a plain filesystem read
    closes the gap where an accidentally modified, uncommitted working
    tree at `--harness-root` would otherwise be copied verbatim into the
    target and then executed there every session; `_verify_harness_root_identity`
    closes the companion gap where `--harness-root` points at a checkout
    with the right file but the wrong repository entirely. Neither check
    verifies that `HEAD` itself points at a trustworthy commit within the
    correct repository -- `--harness-root` remains the same operator
    -supplied trust anchor every other program in this repository that
    takes it already relies on, once its identity is confirmed.

    `HEAD` is resolved to an exact commit hash once and that hash, not the
    symbolic ref, is what `git show` reads: two separate calls each
    independently resolving `HEAD` could observe two different commits if
    `--harness-root`'s checkout advances (or is re-checked-out) between
    them, in which case the reported provenance (`harness_root_commit`)
    would name a different commit than the one the installed bytes
    actually came from. A resolved hash is immutable, so pinning to it
    makes the two reads reference the same content by construction.

    `source_path` lets another add-on that copies a different committed
    script (install_self_healing_hook.py) reuse this exact provenance chain
    instead of re-implementing it.
    """
    code, _ = _run_git_bytes(harness_root, ["rev-parse", "--is-inside-work-tree"])
    if code != 0:
        raise VersionHookInstallError("--harness-root is not a Git repository work tree")
    _verify_harness_root_identity(harness_root, expected_repository, trusted_host)
    commit_code, commit_stdout = _run_git_bytes(harness_root, ["rev-parse", "HEAD"])
    if commit_code != 0:
        raise VersionHookInstallError("--harness-root HEAD could not be resolved")
    commit = commit_stdout.decode("ascii", errors="strict").strip()
    if not version_checker.COMMIT_PATTERN.fullmatch(commit):
        raise VersionHookInstallError("--harness-root HEAD did not resolve to a plain commit hash")

    code, stdout = _run_git_bytes(harness_root, ["show", f"{commit}:{source_path}"])
    if code != 0:
        raise VersionHookInstallError(
            f"--harness-root's resolved commit does not contain {source_path}"
        )
    return stdout, commit


def _plan(
    harness_root: pathlib.Path, target_root: pathlib.Path, trusted_host: str = EXPECTED_HARNESS_HOST
) -> Tuple[bytes, Optional[bytes], str, dict]:
    """Return (script_bytes, previous_config_bytes_or_None, rendered_config, summary)."""
    if not harness_root.is_dir():
        raise VersionHookInstallError("--harness-root must be an existing directory")

    # The target's retained identity is established before any byte from
    # --harness-root is trusted, so the read below can be bound to it.
    installed = _require_usable_core_installation(target_root)
    script_bytes, harness_root_commit = _read_committed_source_bytes(
        harness_root, installed["repository"], trusted_host
    )

    script_target = policy_hook._contained(target_root, VERSION_CHECK_LEAF)
    if script_target.exists() or policy_hook._is_link(script_target):
        raise VersionHookInstallError(f"{VERSION_CHECK_LEAF} already exists in this target")

    config_dir = policy_hook._contained(target_root, AGENT_CONFIG_DIR)
    if not config_dir.is_dir():
        raise VersionHookInstallError(
            f"{AGENT_CONFIG_DIR}/ does not exist: this program never creates an agent configuration "
            "directory the target has not adopted"
        )
    config_path = policy_hook._contained(target_root, AGENT_CONFIG_DIR, AGENT_CONFIG_LEAF)

    if config_path.exists():
        if not config_path.is_file():
            raise VersionHookInstallError(f"{AGENT_CONFIG_DIR}/{AGENT_CONFIG_LEAF} is not a regular file")
        previous = config_path.read_bytes()
        try:
            document = json.loads(previous.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VersionHookInstallError(
                f"{AGENT_CONFIG_DIR}/{AGENT_CONFIG_LEAF} is not readable JSON; refusing to rewrite a "
                "target-owned file this program cannot parse"
            ) from exc
        if not isinstance(document, dict):
            raise VersionHookInstallError(f"{AGENT_CONFIG_DIR}/{AGENT_CONFIG_LEAF} is not a JSON object")
    else:
        previous, document = None, {}

    groups = policy_hook._existing_groups(document)
    if _already_installed(groups):
        raise VersionHookInstallError(
            f"a {HOOK_EVENT} hook running the version-check script is already configured"
        )

    updated = json.loads(json.dumps(document))
    # `policy_hook._existing_groups` already confirmed `document["hooks"]`
    # is either absent, explicitly `null`, or a dict -- anything else
    # raised before this point. `dict.setdefault` only fills in a *missing*
    # key, though: an explicit `"hooks": null` is present, so
    # `updated.setdefault("hooks", {})` would return that same `None`
    # unchanged, and the chained `.setdefault(HOOK_EVENT, [])` on it would
    # raise `AttributeError` -- an unhandled crash `main()` does not
    # recognize, rather than a plan or a clean refusal. Normalizing both
    # "absent" and "explicitly null" to `{}` here treats them the same way
    # `_existing_groups` already does, so this code can safely assume a
    # dict from here on.
    if not isinstance(updated.get("hooks"), dict):
        updated["hooks"] = {}
    updated["hooks"].setdefault(HOOK_EVENT, [])
    command = policy_hook.hook_python_command() + " " + HOOK_ARGUMENTS
    updated["hooks"][HOOK_EVENT] = list(groups) + [_hook_group(command)]
    rendered = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"

    summary = {
        "version_check_script_path": VERSION_CHECK_LEAF,
        "harness_root_commit": harness_root_commit,
        "configuration_path": f"{AGENT_CONFIG_DIR}/{AGENT_CONFIG_LEAF}",
        "configuration_existed": previous is not None,
        "hook_event": HOOK_EVENT,
        "hook_command": command,
        "existing_groups_preserved": len(groups),
        "top_level_keys_preserved": sorted(key for key in document if key != "hooks"),
    }
    return script_bytes, previous, rendered, summary


def _acquire_target_lock(target_root: pathlib.Path) -> object:
    """Acquire a non-blocking advisory exclusive lock on the target root,
    open for the duration of this invocation's entire write section.

    This is the same cooperative mechanism `update_embedded_harness.py`
    and `synchronize_embedded_harness.py` already use
    (`fcntl.flock(root_fd, LOCK_EX | LOCK_NB)`) to serialize concurrent
    lifecycle operations against one target. Earlier fixes in this program
    narrowed specific read-then-write races (the script-creation race, the
    configuration compare-and-swap) without ever making them atomic on
    their own -- a plain filesystem read followed by a later, independent
    write can never be atomic by construction, no matter how carefully the
    gap between them is minimized. Holding this lock across that entire
    gap, for every program in this repository that honors the same
    convention, is what actually closes it, rather than shrinking it.

    On Windows, where a directory cannot be `flock`ed, this takes the
    Core-only installer's own named mutex keyed on the root's file ID
    instead, so it serializes against that installer the same way the POSIX
    lock does. Release with `_release_target_lock`.
    """
    if os.name == "nt":
        return _acquire_windows_target_lock(target_root)
    fd = os.open(str(target_root), os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        raise VersionHookInstallError(
            "the cooperative exclusive target-root lock could not be acquired: another lifecycle "
            "operation may be in progress against this target"
        ) from exc
    return fd


def _acquire_windows_target_lock(target_root: pathlib.Path) -> Tuple[int, int]:
    refused = VersionHookInstallError(
        "the cooperative exclusive target-root lock could not be acquired: another lifecycle "
        "operation may be in progress against this target"
    )
    try:
        root_handle = installer._win_open_root_directory(target_root.resolve())
    except (OSError, installer.InstallerInputError) as exc:
        raise refused from exc
    try:
        mutex = installer._win_acquire_root_lock(installer._win_file_identity(root_handle))
    except OSError as exc:
        installer._win_close(root_handle)
        raise refused from exc
    if mutex is None:
        installer._win_close(root_handle)
        raise refused
    return mutex, root_handle


def _release_target_lock(lock: object) -> None:
    if isinstance(lock, tuple):
        mutex, root_handle = lock
        installer._win_release_root_lock(mutex)
        installer._win_close(root_handle)
    else:
        os.close(lock)  # type: ignore[arg-type]


def install(
    harness_root: pathlib.Path,
    target_root: pathlib.Path,
    apply_mode: bool = False,
    trusted_host: str = EXPECTED_HARNESS_HOST,
) -> dict:
    if not target_root.is_dir():
        raise VersionHookInstallError("target root must be an existing directory")
    script_bytes, previous_config, rendered_config, summary = _plan(harness_root, target_root, trusted_host)
    script_target = policy_hook._contained(target_root, VERSION_CHECK_LEAF)
    config_path = policy_hook._contained(target_root, AGENT_CONFIG_DIR, AGENT_CONFIG_LEAF)

    report = {
        "schema_version": 1,
        "mode": MODE,
        "operation": "apply" if apply_mode else "dry-run",
        "dry_run": not apply_mode,
        "harness_root": str(harness_root),
        "target_root": str(target_root),
        **summary,
        "writes_performed": False,
        "rollback_performed": False,
        "result": "hook-planned",
    }
    if not apply_mode:
        return report

    lock = _acquire_target_lock(target_root)
    try:
        # Every precondition `_plan()` just checked was read before this
        # lock was held, so none of it may still be true by the time the
        # lock is acquired: a cooperating operation (an uninstall removing
        # `.ai-harness-installation.json` without touching
        # `.claude/settings.json`, for instance) could complete entirely
        # in that window. The configuration compare-and-swap inside
        # `_apply` only re-checks the one file it is about to write --
        # not preconditions like "a usable Core-only installation still
        # exists" or "--harness-root still resolves to the same identity".
        # Re-running the whole plan now, under the lock, and using only
        # this result for the actual writes is the same "re-classify
        # under the lock" discipline `synchronize_embedded_harness.py`
        # already applies for exactly this reason.
        script_bytes, previous_config, rendered_config, summary = _plan(harness_root, target_root, trusted_host)
        report.update(summary)
        return _apply(script_target, config_path, script_bytes, previous_config, rendered_config, report)
    finally:
        _release_target_lock(lock)


def _apply(
    script_target: pathlib.Path,
    config_path: pathlib.Path,
    script_bytes: bytes,
    previous_config: Optional[bytes],
    rendered_config: str,
    report: dict,
    is_installed: Optional[Callable[[dict], bool]] = None,
    label: str = "version-notification hook",
) -> dict:
    # `is_installed` and `label` let install_self_healing_hook.py run its own
    # two-artifact transaction through this same create/compare-and-swap/
    # rollback sequence rather than a second copy of it; the defaults are
    # this program's own hook check and wording.
    if is_installed is None:
        def is_installed(document: dict) -> bool:
            return _already_installed(policy_hook._existing_groups(document))

    # One transaction: create the script, then rewrite the config. A failure
    # anywhere from here on rolls back whichever of the two already
    # succeeded, so there is no state where the hook references a script
    # that was never written, or a script sits unreferenced by any hook.
    # The whole of this runs under the caller's exclusive target-root lock,
    # so the compare-and-swap below is genuinely atomic against any other
    # cooperating program, not merely narrowed.
    script_written = False
    config_write_attempted = False
    try:
        script_fd = _create_new_file(script_target)
        # Ownership of cleanup passes to the outer rollback the instant
        # the path exists on disk, not after the body below also finishes
        # writing -- see `_create_new_file`'s docstring for why.
        script_written = True
        with os.fdopen(script_fd, "wb") as handle:
            handle.write(script_bytes)
            handle.flush()
            os.fsync(handle.fileno())

        # Compare-and-swap against the plan-time snapshot: `_plan()` read
        # `previous_config` before any write in this call happened, and
        # `rendered_config` was computed from it. If something else --
        # another process, a human editor -- changed the file in the
        # window since, writing `rendered_config` anyway would silently
        # discard that change while still reporting `hook-installed`. This
        # converts that silent loss into a loud refusal instead; nothing
        # about the target-owned file is overwritten without this
        # invocation first confirming it still matches what it planned
        # against.
        current_config_bytes = config_path.read_bytes() if config_path.exists() else None
        if current_config_bytes != previous_config:
            raise VersionHookInstallError(
                f"{AGENT_CONFIG_DIR}/{AGENT_CONFIG_LEAF} changed since this operation was planned; rerun "
                "to plan and apply against its current content"
            )

        config_write_attempted = True
        _write_config_atomically(config_path, rendered_config)
        report["writes_performed"] = True

        if script_target.read_bytes() != script_bytes:
            raise VersionHookInstallError(f"post-write verification of the {label} script failed")
        written_config = json.loads(config_path.read_text(encoding="utf-8"))
        if not is_installed(written_config):
            raise VersionHookInstallError("post-write verification did not find the hook that was just written")
    except BaseException:
        # Script cleanup happens first and unconditionally, before the
        # config restoration attempt below, which can itself fail: if a
        # first config write left a stale staging file behind (an unusual
        # `os.replace` failure), `_write_atomically`'s own `O_CREAT|O_EXCL`
        # staging create would raise trying to restore the config. Ordering
        # the script's removal before that attempt means such a failure can
        # never prevent it -- the alternative order could leave the copied
        # script behind even though this program believes it rolled back.
        #
        # Config is restored only when THIS invocation actually attempted
        # its own config write (`config_write_attempted`), not merely
        # whenever something failed. `_write_new_file`'s `O_CREAT|O_EXCL`
        # can fail because a concurrent invocation already created the
        # script and successfully wrote its own hook entry; in that case
        # `script_written` is correctly left False (the script is not
        # ours to remove), but `previous_config` is this invocation's
        # stale pre-run snapshot -- restoring it would overwrite the other
        # invocation's successful, unrelated write with old content, and
        # leave its script orphaned with no hook referencing it. Only ever
        # undo a config write this invocation itself performed.
        #
        # Both cleanup actions are attempted independently and their
        # failures aggregated, rather than letting either raise straight
        # out of this handler: an unlink that raises something other than
        # `FileNotFoundError` (permissions, a filesystem gone read-only
        # after the config write already succeeded) would otherwise skip
        # the config-restoration attempt entirely and escape as a raw,
        # uncaught exception type `main()` does not recognize -- silently
        # leaving both the hook and the copied script installed while
        # reporting nothing about it.
        script_removed = True
        if script_written:
            try:
                script_target.unlink(missing_ok=True)
            except OSError:
                script_removed = False
        config_restored = True
        if config_write_attempted:
            # `_write_config_atomically` (unlike `policy_hook`'s shared
            # convention -- see its own docstring) never leaves a staging
            # file behind on any failure of its own, so there is nothing
            # left for this rollback to separately clean up on that front.
            #
            # What remains is a different hazard `_write_config_atomically`
            # does not and cannot close on its own: an uncoordinated writer
            # (again, `install_policy_binding_hook.py`, honoring no lock
            # this program holds) could have legitimately replaced
            # `config_path` with its own successful, unrelated change in
            # the window between this invocation's own forward write and
            # this rollback -- for instance because that writer's own
            # verification of *its* change happened to race against this
            # program's post-write verification failing for an unrelated
            # reason. Restoring `previous_config` unconditionally in that
            # case would silently destroy that other writer's successful
            # change. Comparing the current bytes against exactly what
            # this invocation itself last wrote (`rendered_config`) before
            # ever restoring anything is what tells the two cases apart:
            # only if the file still holds this invocation's own content
            # is it safe to assume nothing else has touched it since.
            try:
                current_bytes = config_path.read_bytes() if config_path.exists() else None
                if current_bytes == previous_config:
                    # This invocation's own forward write never actually
                    # took effect (it failed before or during its own
                    # `os.replace`) -- the file already holds exactly what
                    # it held before this invocation touched anything.
                    # Nothing to restore.
                    pass
                elif current_bytes == rendered_config.encode("utf-8"):
                    # Still exactly what this invocation itself wrote, so
                    # nothing else has touched it since -- safe to restore.
                    if previous_config is None:
                        config_path.unlink(missing_ok=True)
                    else:
                        _write_config_atomically(config_path, previous_config.decode("utf-8"))
                else:
                    # Neither: some uncoordinated writer's own legitimate
                    # change landed in between. Restoring this invocation's
                    # snapshot over it would destroy that change.
                    config_restored = False
            except OSError:
                config_restored = False
        report["rollback_performed"] = script_removed and config_restored
        report["result"] = "rolled-back" if report["rollback_performed"] else "rollback-incomplete"
        if not report["rollback_performed"]:
            raise VersionHookInstallError(
                f"{label} installation failed and could not be fully rolled back "
                f"(script removed: {script_removed}, configuration restored: {config_restored})"
            )
        raise VersionHookInstallError(f"{label} installation failed verification and was rolled back")

    report["result"] = "hook-installed"
    return report


def _create_new_file(path: pathlib.Path) -> int:
    """Create `path` from nothing and return the open fd, refusing to
    overwrite (or follow a symlink at) anything already there. A
    brand-new create needs no staging-then-rename dance -- that
    discipline exists to make *replacing* existing content atomically
    visible, a different concern from this one-time creation -- so this
    mirrors the installer's own `O_CREAT | O_EXCL` create path directly.

    Deliberately split from writing the body (see `_apply`): the instant
    this call returns, `path` exists on disk, whether or not the body is
    ever successfully written to it. A caller that only marks the path as
    "its responsibility to clean up" after the write, flush, and fsync all
    additionally succeed can end up owning nothing if any of those steps
    fails -- if a subsequent cleanup attempt inside the same helper then
    also fails, the path is left on disk with no code left that still
    believes it needs removing. Marking ownership immediately after this
    call returns, before attempting to write anything, closes that gap by
    construction: cleanup is then always the already-independently-robust
    outer rollback in `_apply`, never a second, narrower cleanup path
    nested inside this one.
    """
    try:
        return os.open(path, policy_hook.create_new_file_flags(), 0o644)
    except FileExistsError as exc:
        raise VersionHookInstallError(f"{path.name} already exists in this target") from exc


def _write_config_atomically(config_path: pathlib.Path, rendered: str) -> None:
    """Atomically replace `config_path`'s content via a staging path
    unique to this call, never `policy_hook._write_atomically`'s shared,
    fixed-name convention (`.<name>.ai-harness-staging`).

    `install_policy_binding_hook.py` writes to this very same
    `.claude/settings.json`, through that same shared, fixed staging name,
    and honors no lock this program holds. Across several rounds of
    review this repeatedly turned out to matter in practice, not only in
    theory: a `check-then-act` gap around that shared name (even one
    narrowed to the instant before this program's own write) could still
    let an uncoordinated writer's in-flight staging file be mistaken for
    this invocation's own and deleted out from under it, or leave this
    invocation's own staging file behind for a *future* invocation to
    misattribute the same way, because a failure between creating the
    staging file and `os.replace`-ing it onto the final path was not
    guaranteed to be cleaned up at all. A staging name unique to this call
    (process id plus a random token) removes the ownership-attribution
    question entirely rather than continuing to narrow it, and wrapping
    `os.replace` itself in the same cleanup this function's own staging
    write already had closes the second half of that gap: no failure this
    function can raise -- writing the staging file, or replacing the final
    path with it -- can ever leave that staging file behind for anything
    else to find.

    The final swap onto `config_path` is still a single atomic
    `os.replace()` against a name both writers share, which is inherent to
    two independent, uncoordinated writers updating the same file at all;
    whichever `os.replace()` lands last wins, the same "last write wins"
    outcome any unsynchronized concurrent writers to a shared file already
    have. `_apply`'s own compare-current-before-restoring check (see its
    rollback) is what protects against that specific case turning into
    this program's rollback silently destroying a writer that won that
    race after this program's own forward write already succeeded.
    """
    staging = config_path.with_name(f".{config_path.name}.ai-harness-staging-{os.getpid()}-{os.urandom(8).hex()}")
    fd = os.open(staging, policy_hook.create_new_file_flags(), 0o600)
    try:
        # newline="" keeps "\n" on Windows, so `_apply`'s byte comparisons
        # against `rendered` hold there too.
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging, config_path)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise


def render_report(report: dict) -> str:
    return json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n"


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--harness-root", required=False, default=None, type=pathlib.Path)
    parser.add_argument("--target-root", required=False, default=None, type=pathlib.Path)
    parser.add_argument(
        "--trusted-host", required=False, default=EXPECTED_HARNESS_HOST,
        help=f"Host --harness-root's remote must identify as, for the same reason and with the same "
             f"GitHub-hosting default ({EXPECTED_HARNESS_HOST!r}) check_harness_version.py's own default "
             "remote URL assumes: harness_source never records a host. Supply this explicitly only when "
             "the harness is genuinely hosted elsewhere.",
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="Create the script and add the hook. Without this option the run is a read-only preview.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    if args.harness_root is None:
        print("invalid input: --harness-root is required", file=sys.stderr)
        return 1
    if args.target_root is None:
        print("invalid input: --target-root is required", file=sys.stderr)
        return 1
    trusted_host = args.trusted_host.strip().lower() if args.trusted_host else ""
    if not trusted_host:
        print("invalid input: --trusted-host must not be blank", file=sys.stderr)
        return 1
    try:
        report = install(args.harness_root, args.target_root, apply_mode=args.apply, trusted_host=trusted_host)
    except (VersionHookInstallError, policy_hook.HookInstallError) as exc:
        # `_contained`, reused as-is from `install_policy_binding_hook.py`,
        # raises its own module's exception type for a symlinked path
        # component; every other refusal in this program raises the local
        # type. Both are equally "invalid input" from this CLI's contract.
        print(f"invalid input: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(render_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
