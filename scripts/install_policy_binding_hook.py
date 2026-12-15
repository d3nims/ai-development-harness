#!/usr/bin/env python3
"""Add one target-owned session-start hook that runs the installed readiness checker.

A policy document only changes behaviour if something makes it be read. The
strongest available mechanism is an execution-time hook, because it does not
depend on anyone remembering. This program adds exactly one such hook to the
target's own agent configuration.

It is deliberately not part of `install_embedded_harness.py`. That installer
creates flat, previously absent leaves and never touches a file the target
authored; `.claude/settings.json` is target-owned, usually already exists, and
is nested. Modifying it is a different operation with a different risk profile,
so it gets its own contract, its own explicit `--apply`, and its own doc.

What this program will and will not do:

  * it only ever ADDS a hook entry; no other key, hook, or value in the
    configuration is altered, reordered, or removed;
  * it refuses when a session-start hook running this checker already exists,
    rather than duplicating or silently rewriting it;
  * it never creates `.claude/`; a target that has not adopted an agent
    configuration directory is not one this program should invent one for;
  * it never follows a symlink at any component it writes through;
  * it holds the exact previous bytes in memory and restores them if the
    post-write verification fails.

The hook command runs the readiness checker that Core-only installation
already places in the target, so the hook needs no harness checkout and no
absolute machine-specific path.

Windows: the hook's interpreter is not `python3` there, because on a stock
Windows machine that name is the Microsoft Store installer stub (exit 9009),
not Python. This program instead runs each of `python` and `py -3` (resolved
from absolute PATH entries only) and writes the first that actually reports
Python 3 into the hook; it refuses when neither does. Claude Code substitutes
`${CLAUDE_PROJECT_DIR}` itself before handing the command to Git Bash or
PowerShell, so the rest of the command is the same on every platform.

Usage:
    python3 scripts/install_policy_binding_hook.py --target-root PATH
    python3 scripts/install_policy_binding_hook.py --target-root PATH --apply
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import stat
import subprocess
import sys
from typing import List, Optional, Tuple

MODE = "harness-policy-binding-hook-installation"
HOOK_EVENT = "SessionStart"
AGENT_CONFIG_DIR = ".claude"
AGENT_CONFIG_LEAF = "settings.json"
READINESS_LEAF = ".ai-harness-check_target_agent_readiness.py"

# Verified against the official hook configuration reference: event names live
# under a top-level "hooks" object, each event holds matcher groups, and each
# group holds its handlers in an inner "hooks" array. Two other sources on a
# developer machine (a bundled plugin skill and a general assistant) both
# described a flatter shape that would have produced a hook that never fires,
# so this nesting is pinned here deliberately rather than inferred.
HOOK_ARGUMENTS = '"${CLAUDE_PROJECT_DIR}/' + READINESS_LEAF + '" --target-root "${CLAUDE_PROJECT_DIR}"'

POSIX_PYTHON_COMMAND = "python3"
# Tried in order on Windows; see the module docstring.
WINDOWS_PYTHON_COMMANDS = ("python", "py -3")
KNOWN_PYTHON_COMMANDS = (POSIX_PYTHON_COMMAND,) + WINDOWS_PYTHON_COMMANDS

HOOK_COMMAND = POSIX_PYTHON_COMMAND + " " + HOOK_ARGUMENTS


class HookInstallError(ValueError):
    pass


def _is_windows() -> bool:
    return os.name == "nt"


def _is_link(path: pathlib.Path) -> bool:
    """A symlink, or on Windows any reparse point: a junction redirects a
    path like a symlink but `Path.is_symlink()` does not report it."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def create_new_file_flags() -> int:
    """`O_CREAT | O_EXCL | O_WRONLY` plus the platform's no-inherit and
    no-follow bits. Windows has neither `O_CLOEXEC` nor `O_NOFOLLOW`
    (referencing them raises AttributeError there); `O_NOINHERIT` is its
    close-on-exec, `O_BINARY` stops newline translation, and links are
    refused by `_contained` before any write instead."""
    if _is_windows():
        return os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_BINARY | os.O_NOINHERIT
    return os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW


def _resolve_on_absolute_path(name: str) -> Optional[str]:
    """Resolve `name` from absolute PATH entries only, so a `.` or empty
    entry (or Windows' current-directory-first search) cannot pick up a
    program planted in the target."""
    names = (name + ".exe", name) if _is_windows() else (name,)
    for entry in (os.environ.get("PATH") or "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        for candidate_name in names:
            candidate = os.path.join(entry, candidate_name)
            if os.path.isfile(candidate):
                return candidate
    return None


def _runs_python3(command: str) -> bool:
    executable, *extra = command.split()
    resolved = _resolve_on_absolute_path(executable)
    if resolved is None:
        return False
    try:
        completed = subprocess.run(
            [resolved, *extra, "-c", "import sys; sys.stdout.write(str(sys.version_info[0]))"],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0 and completed.stdout.strip() == b"3"


def hook_python_command() -> str:
    """The interpreter command a hook should start with on this platform."""
    if not _is_windows():
        return POSIX_PYTHON_COMMAND
    for command in WINDOWS_PYTHON_COMMANDS:
        if _runs_python3(command):
            return command
    raise HookInstallError(
        "no Python 3 command for the hook was found on PATH (tried "
        + ", ".join(repr(command) for command in WINDOWS_PYTHON_COMMANDS)
        + "); a 'python' that only opens the Microsoft Store does not count"
    )


def is_hook_command(command: object, arguments: str) -> bool:
    """True when `command` runs `arguments` under any interpreter this
    program family writes, so a hook installed on one platform is still
    recognized as a duplicate on another."""
    return isinstance(command, str) and any(command == f"{python} {arguments}" for python in KNOWN_PYTHON_COMMANDS)


def _contained(target_root: pathlib.Path, *parts: str) -> pathlib.Path:
    """Join `parts` under `target_root`, refusing any symlinked component.

    Resolution is checked component by component rather than only at the end:
    a symlinked `.claude` directory would otherwise let a write land outside
    the repository this program was pointed at.
    """
    current = target_root
    for part in parts:
        current = current / part
        if _is_link(current):
            raise HookInstallError(f"{part} is a symlink; refusing to write through it")
    resolved_root = target_root.resolve()
    try:
        current.resolve().relative_to(resolved_root)
    except ValueError as exc:
        raise HookInstallError("configuration path escapes the target root") from exc
    return current


def _hook_group(command: str) -> dict:
    """One matcher group holding this program's single handler.

    `matcher` is omitted deliberately: the reference states an absent matcher
    activates the group on every occurrence of the event, which is what a
    session-start readiness gate wants, and omitting it avoids encoding a
    wildcard whose spelling could differ between versions.
    """
    return {"hooks": [{"type": "command", "command": command}]}


def _existing_groups(document: dict) -> List[dict]:
    hooks = document.get("hooks")
    if hooks is None:
        return []
    if not isinstance(hooks, dict):
        raise HookInstallError("existing configuration has a 'hooks' value that is not an object")
    groups = hooks.get(HOOK_EVENT, [])
    if not isinstance(groups, list):
        raise HookInstallError(f"existing configuration has a '{HOOK_EVENT}' value that is not an array")
    return groups


def _already_installed(groups: List[dict]) -> bool:
    for group in groups:
        if not isinstance(group, dict):
            continue
        handlers = group.get("hooks")
        if not isinstance(handlers, list):
            continue
        for handler in handlers:
            if isinstance(handler, dict) and is_hook_command(handler.get("command"), HOOK_ARGUMENTS):
                return True
    return False


def _plan(target_root: pathlib.Path) -> Tuple[Optional[bytes], str, dict]:
    """Return the current bytes (or None when absent), the rendered next
    document, and a machine-readable summary of what would change."""
    readiness = target_root / READINESS_LEAF
    if not readiness.is_file() or _is_link(readiness):
        raise HookInstallError(
            f"{READINESS_LEAF} is not installed in this target: the hook would reference a command "
            "that does not exist"
        )
    config_dir = _contained(target_root, AGENT_CONFIG_DIR)
    if not config_dir.is_dir():
        raise HookInstallError(
            f"{AGENT_CONFIG_DIR}/ does not exist: this program never creates an agent configuration "
            "directory the target has not adopted"
        )
    config_path = _contained(target_root, AGENT_CONFIG_DIR, AGENT_CONFIG_LEAF)

    if config_path.exists():
        if not config_path.is_file():
            raise HookInstallError(f"{AGENT_CONFIG_DIR}/{AGENT_CONFIG_LEAF} is not a regular file")
        previous = config_path.read_bytes()
        try:
            document = json.loads(previous.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HookInstallError(
                f"{AGENT_CONFIG_DIR}/{AGENT_CONFIG_LEAF} is not readable JSON; refusing to rewrite a "
                "target-owned file this program cannot parse"
            ) from exc
        if not isinstance(document, dict):
            raise HookInstallError(f"{AGENT_CONFIG_DIR}/{AGENT_CONFIG_LEAF} is not a JSON object")
    else:
        previous, document = None, {}

    groups = _existing_groups(document)
    if _already_installed(groups):
        raise HookInstallError(
            f"a {HOOK_EVENT} hook running the installed readiness checker is already configured"
        )

    # Mutate a copy so a failure anywhere below cannot leave a half-edited
    # structure behind, and so key order of untouched keys is preserved.
    updated = json.loads(json.dumps(document))
    updated.setdefault("hooks", {}).setdefault(HOOK_EVENT, [])
    command = hook_python_command() + " " + HOOK_ARGUMENTS
    updated["hooks"][HOOK_EVENT] = list(groups) + [_hook_group(command)]
    rendered = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"

    summary = {
        "configuration_path": f"{AGENT_CONFIG_DIR}/{AGENT_CONFIG_LEAF}",
        "configuration_existed": previous is not None,
        "hook_event": HOOK_EVENT,
        "hook_command": command,
        "existing_groups_preserved": len(groups),
        "top_level_keys_preserved": sorted(key for key in document if key != "hooks"),
    }
    return previous, rendered, summary


def _write_atomically(config_path: pathlib.Path, rendered: str) -> None:
    staging = config_path.with_name(f".{config_path.name}.ai-harness-staging")
    fd = os.open(staging, create_new_file_flags(), 0o600)
    try:
        # newline="" keeps "\n" on Windows too, so the bytes on disk are
        # exactly the rendered text callers later compare against.
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        staging.unlink(missing_ok=True)
        raise
    os.replace(staging, config_path)


def install(target_root: pathlib.Path, apply_mode: bool = False) -> dict:
    if not target_root.is_dir():
        raise HookInstallError("target root must be an existing directory")
    previous, rendered, summary = _plan(target_root)
    config_path = _contained(target_root, AGENT_CONFIG_DIR, AGENT_CONFIG_LEAF)

    report = {
        "schema_version": 1,
        "mode": MODE,
        "operation": "apply" if apply_mode else "dry-run",
        "dry_run": not apply_mode,
        "target_root": str(target_root),
        **summary,
        "writes_performed": False,
        "rollback_performed": False,
        "result": "hook-planned",
    }
    if not apply_mode:
        return report

    _write_atomically(config_path, rendered)
    report["writes_performed"] = True
    try:
        written = json.loads(config_path.read_text(encoding="utf-8"))
        if not _already_installed(_existing_groups(written)):
            raise HookInstallError("post-write verification did not find the hook that was just written")
    except BaseException:
        # Restore the exact previous bytes rather than leaving a target-owned
        # file in a state this program cannot vouch for.
        if previous is None:
            config_path.unlink(missing_ok=True)
        else:
            _write_atomically(config_path, previous.decode("utf-8"))
        report["rollback_performed"] = True
        report["result"] = "rolled-back"
        raise HookInstallError("hook installation failed verification and was rolled back")

    report["result"] = "hook-installed"
    return report


def render_report(report: dict) -> str:
    return json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n"


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target-root", required=False, default=None, type=pathlib.Path)
    parser.add_argument(
        "--apply", action="store_true",
        help="Add the hook. Without this option the run is a read-only preview.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    if args.target_root is None:
        print("invalid input: --target-root is required", file=sys.stderr)
        return 1
    try:
        report = install(args.target_root, apply_mode=args.apply)
    except HookInstallError as exc:
        print(f"invalid input: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(render_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
