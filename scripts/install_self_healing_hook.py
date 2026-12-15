#!/usr/bin/env python3
"""Add-on: install the self-healing loop gate and its two hook entries.

Two artifacts this program creates, and only these two:

  * `.ai-harness-self_healing_gate.py` -- a verbatim copy of
    `self_healing_gate.py` as committed at `--harness-root`, placed in the
    target so the hooks can run it without a harness checkout;
  * one `SessionStart` and one `Stop` hook entry in `.claude/settings.json`,
    both running that copy with the operator-declared validation command.

Like `install_version_notification_hook.py`, this is deliberately outside
`install_embedded_harness.py`'s fixed 19-artifact write surface: it adds an
executable that runs the target's own validation command automatically at
the end of every agent turn that changed the tree, a materially different
risk profile from any flat policy document the Core-only installer places.
A target receives it only through an explicit `--apply` of this program.

It reuses that installer's provenance chain and transaction unchanged
rather than re-implementing them: the target's retained `harness_source`
must be usable, `--harness-root` must identify as that repository on the
trusted host, the copied bytes come from `git show <resolved HEAD>:...`,
and the script and configuration are written as one create/compare-and-
swap/rollback transaction under the cooperative target-root lock. What is
local here is only what differs: the validation command, two hook events
instead of one, and the requirement that the target is a Git work tree
(the gate fingerprints the tree through Git).

What this program will and will not do:

  * it only ever ADDS the script file and the two hook entries; no other
    file, key, hook, or value is altered, reordered, or removed;
  * it refuses when the script already exists or either event already
    runs it, rather than duplicating or silently overwriting;
  * it never creates `.claude/`;
  * it never follows a symlink at any component it writes through;
  * it bakes only the operator's own validation command and two bounded
    numbers into the hook, shell-quoted on POSIX and as an exec-form
    argument vector on Windows; no machine path, remote URL, or credential.

The contract this program implements is owned by
[docs/HARNESS_SELF_HEALING_LOOP.md](../docs/HARNESS_SELF_HEALING_LOOP.md).

Usage:
    python3 scripts/install_self_healing_hook.py --harness-root PATH --target-root PATH \\
        --validation-command "CMD"
    python3 scripts/install_self_healing_hook.py --harness-root PATH --target-root PATH \\
        --validation-command "CMD" --apply
"""
from __future__ import annotations

import argparse
import json
import pathlib
import shlex
import sys
from typing import List, Optional, Tuple

import install_policy_binding_hook as policy_hook
import install_version_notification_hook as version_hook
import self_healing_gate as gate

MODE = "self-healing-loop-hook-installation"
AGENT_CONFIG_DIR = policy_hook.AGENT_CONFIG_DIR
AGENT_CONFIG_LEAF = policy_hook.AGENT_CONFIG_LEAF
HOOK_EVENTS = ("SessionStart", "Stop")

GATE_SOURCE = "scripts/self_healing_gate.py"
GATE_LEAF = ".ai-harness-self_healing_gate.py"

# Headroom over the validation timeout for interpreter start, the Git
# fingerprint and state I/O, so the gate's own timeout handling (which
# reports "not verified") always fires before the platform cancels the
# hook outright.
HOOK_TIMEOUT_HEADROOM_SECONDS = 60

LABEL = "self-healing loop hook"


class SelfHealingHookInstallError(ValueError):
    pass


def hook_command(
    validation_command: str,
    validation_timeout: int,
    max_failures: int,
    python_command: str = policy_hook.POSIX_PYTHON_COMMAND,
) -> str:
    return (
        python_command + ' "${CLAUDE_PROJECT_DIR}/' + GATE_LEAF + '" '
        '--target-root "${CLAUDE_PROJECT_DIR}" '
        f"--validation-timeout {validation_timeout} "
        f"--max-consecutive-failures {max_failures} "
        f"--validation-command {shlex.quote(validation_command)}"
    )


def hook_arguments(validation_command: str, validation_timeout: int, max_failures: int) -> List[str]:
    """The gate's argument vector, unquoted: what `hook_command` encodes."""
    return [
        "${CLAUDE_PROJECT_DIR}/" + GATE_LEAF,
        "--target-root", "${CLAUDE_PROJECT_DIR}",
        "--validation-timeout", str(validation_timeout),
        "--max-consecutive-failures", str(max_failures),
        "--validation-command", validation_command,
    ]


def hook_handler(
    validation_command: str,
    validation_timeout: int,
    max_failures: int,
    python_command: str = policy_hook.POSIX_PYTHON_COMMAND,
) -> dict:
    """Shell form on POSIX. On Windows exec form (`args`), so no shell
    re-parses the validation command: without Git Bash the hook shell is
    PowerShell, and Windows PowerShell 5.1 drops embedded double quotes from
    arguments it passes to a native program."""
    if not policy_hook._is_windows():
        return {"type": "command", "command": hook_command(validation_command, validation_timeout, max_failures, python_command)}
    executable, *extra = python_command.split()
    return {
        "type": "command",
        "command": executable,
        "args": extra + hook_arguments(validation_command, validation_timeout, max_failures),
    }


def _hook_group(handler: dict, validation_timeout: int) -> dict:
    return {"hooks": [{**handler, "timeout": validation_timeout + HOOK_TIMEOUT_HEADROOM_SECONDS}]}


def _groups(document: dict, event: str) -> List[dict]:
    hooks = document.get("hooks")
    if hooks is None:
        return []
    if not isinstance(hooks, dict):
        raise SelfHealingHookInstallError("existing configuration has a 'hooks' value that is not an object")
    groups = hooks.get(event, [])
    if groups is None:
        return []
    if not isinstance(groups, list):
        raise SelfHealingHookInstallError(f"existing configuration has a '{event}' value that is not an array")
    return groups


def _handlers(groups: List[dict]) -> List[dict]:
    found = []
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            continue
        found.extend(handler for handler in group["hooks"] if isinstance(handler, dict))
    return found


def _handler_strings(handler: dict) -> List[str]:
    args = handler.get("args")
    strings = [handler.get("command")] + (args if isinstance(args, list) else [])
    return [value for value in strings if isinstance(value, str)]


def _runs_gate(document: dict, event: str) -> bool:
    """Any handler that runs the gate, in either form and whatever its
    arguments: a second copy with a different validation command is still a
    duplicate."""
    return any(
        GATE_LEAF in value for handler in _handlers(_groups(document, event)) for value in _handler_strings(handler)
    )


def _has_handler(document: dict, event: str, handler: dict) -> bool:
    return any(
        found.get("command") == handler["command"] and found.get("args") == handler.get("args")
        for found in _handlers(_groups(document, event))
    )


def _require_git_work_tree(target_root: pathlib.Path) -> None:
    code, stdout = version_hook._run_git_bytes(target_root, ["rev-parse", "--is-inside-work-tree"])
    if code != 0 or stdout.strip() != b"true":
        raise SelfHealingHookInstallError(
            "the target is not a Git work tree: the gate detects changes through Git and would never run"
        )


def _read_config(target_root: pathlib.Path) -> Tuple[Optional[bytes], dict]:
    """(previous bytes or None, parsed document) of `.claude/settings.json`,
    refusing a missing `.claude/` or a file this program cannot parse. Shared
    with install_terminology_check.py."""
    config_dir = policy_hook._contained(target_root, AGENT_CONFIG_DIR)
    if not config_dir.is_dir():
        raise SelfHealingHookInstallError(
            f"{AGENT_CONFIG_DIR}/ does not exist: this program never creates an agent configuration "
            "directory the target has not adopted"
        )
    config_path = policy_hook._contained(target_root, AGENT_CONFIG_DIR, AGENT_CONFIG_LEAF)
    if not config_path.exists():
        return None, {}
    if not config_path.is_file():
        raise SelfHealingHookInstallError(f"{AGENT_CONFIG_DIR}/{AGENT_CONFIG_LEAF} is not a regular file")
    previous = config_path.read_bytes()
    try:
        document = json.loads(previous.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SelfHealingHookInstallError(
            f"{AGENT_CONFIG_DIR}/{AGENT_CONFIG_LEAF} is not readable JSON; refusing to rewrite a "
            "target-owned file this program cannot parse"
        ) from exc
    if not isinstance(document, dict):
        raise SelfHealingHookInstallError(f"{AGENT_CONFIG_DIR}/{AGENT_CONFIG_LEAF} is not a JSON object")
    return previous, document


def _plan(
    harness_root: pathlib.Path,
    target_root: pathlib.Path,
    handler: dict,
    validation_timeout: int,
    trusted_host: str,
) -> Tuple[bytes, Optional[bytes], str, dict]:
    """Return (script_bytes, previous_config_bytes_or_None, rendered_config, summary)."""
    if not harness_root.is_dir():
        raise SelfHealingHookInstallError("--harness-root must be an existing directory")
    _require_git_work_tree(target_root)
    installed = version_hook._require_usable_core_installation(target_root)
    script_bytes, harness_root_commit = version_hook._read_committed_source_bytes(
        harness_root, installed["repository"], trusted_host, source_path=GATE_SOURCE
    )

    script_target = policy_hook._contained(target_root, GATE_LEAF)
    if script_target.exists() or policy_hook._is_link(script_target):
        raise SelfHealingHookInstallError(f"{GATE_LEAF} already exists in this target")

    previous, document = _read_config(target_root)

    preserved = {}
    for event in HOOK_EVENTS:
        if _runs_gate(document, event):
            raise SelfHealingHookInstallError(f"a {event} hook running the self-healing gate is already configured")
        preserved[event] = len(_groups(document, event))

    updated = json.loads(json.dumps(document))
    if not isinstance(updated.get("hooks"), dict):
        updated["hooks"] = {}
    for event in HOOK_EVENTS:
        updated["hooks"][event] = list(_groups(document, event)) + [_hook_group(handler, validation_timeout)]
    rendered = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"

    summary = {
        "gate_script_path": GATE_LEAF,
        "harness_root_commit": harness_root_commit,
        "configuration_path": f"{AGENT_CONFIG_DIR}/{AGENT_CONFIG_LEAF}",
        "configuration_existed": previous is not None,
        "hook_events": list(HOOK_EVENTS),
        "hook_command": handler["command"],
        **({"hook_args": handler["args"]} if "args" in handler else {}),
        "existing_groups_preserved": preserved,
        "top_level_keys_preserved": sorted(key for key in document if key != "hooks"),
    }
    return script_bytes, previous, rendered, summary


def install(
    harness_root: pathlib.Path,
    target_root: pathlib.Path,
    validation_command: str,
    validation_timeout: int = gate.DEFAULT_VALIDATION_TIMEOUT,
    max_failures: int = gate.DEFAULT_MAX_CONSECUTIVE_FAILURES,
    apply_mode: bool = False,
    trusted_host: str = version_hook.EXPECTED_HARNESS_HOST,
) -> dict:
    if not target_root.is_dir():
        raise SelfHealingHookInstallError("target root must be an existing directory")
    try:
        gate.validate_validation_command(validation_command)
        gate.validate_timeout(validation_timeout)
        gate.validate_max_failures(max_failures)
    except gate.GateConfigError as exc:
        raise SelfHealingHookInstallError(str(exc)) from exc
    handler = hook_handler(validation_command, validation_timeout, max_failures, policy_hook.hook_python_command())

    def plan() -> Tuple[bytes, Optional[bytes], str, dict]:
        return _plan(harness_root, target_root, handler, validation_timeout, trusted_host)

    script_bytes, previous_config, rendered_config, summary = plan()
    report = {
        "schema_version": 1,
        "mode": MODE,
        "operation": "apply" if apply_mode else "dry-run",
        "dry_run": not apply_mode,
        "harness_root": str(harness_root),
        "target_root": str(target_root),
        "validation_command": validation_command,
        "validation_timeout_seconds": validation_timeout,
        "max_consecutive_failures": max_failures,
        **summary,
        "writes_performed": False,
        "rollback_performed": False,
        "result": "hook-planned",
    }
    if not apply_mode:
        return report

    script_target = policy_hook._contained(target_root, GATE_LEAF)
    config_path = policy_hook._contained(target_root, AGENT_CONFIG_DIR, AGENT_CONFIG_LEAF)
    lock = version_hook._acquire_target_lock(target_root)
    try:
        # Re-plan under the lock, as install_version_notification_hook.py
        # does: nothing read before the lock was held may still be true.
        script_bytes, previous_config, rendered_config, summary = plan()
        report.update(summary)
        return version_hook._apply(
            script_target,
            config_path,
            script_bytes,
            previous_config,
            rendered_config,
            report,
            is_installed=lambda document: all(_has_handler(document, e, handler) for e in HOOK_EVENTS),
            label=LABEL,
        )
    finally:
        version_hook._release_target_lock(lock)


def render_report(report: dict) -> str:
    return json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n"


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--harness-root", required=False, default=None, type=pathlib.Path)
    parser.add_argument("--target-root", required=False, default=None, type=pathlib.Path)
    parser.add_argument(
        "--validation-command", required=False, default=None,
        help="The target's own validation command, run through the shell in the target root "
             "(for example \"python3 -m pytest -q\").",
    )
    parser.add_argument("--validation-timeout", type=int, default=gate.DEFAULT_VALIDATION_TIMEOUT)
    parser.add_argument("--max-consecutive-failures", type=int, default=gate.DEFAULT_MAX_CONSECUTIVE_FAILURES)
    parser.add_argument("--trusted-host", required=False, default=version_hook.EXPECTED_HARNESS_HOST)
    parser.add_argument(
        "--apply", action="store_true",
        help="Create the script and add the hooks. Without this option the run is a read-only preview.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    for name in ("harness_root", "target_root", "validation_command"):
        if getattr(args, name) is None:
            print(f"invalid input: --{name.replace('_', '-')} is required", file=sys.stderr)
            return 1
    trusted_host = args.trusted_host.strip().lower() if args.trusted_host else ""
    if not trusted_host:
        print("invalid input: --trusted-host must not be blank", file=sys.stderr)
        return 1
    try:
        report = install(
            args.harness_root,
            args.target_root,
            args.validation_command,
            validation_timeout=args.validation_timeout,
            max_failures=args.max_consecutive_failures,
            apply_mode=args.apply,
            trusted_host=trusted_host,
        )
    except (SelfHealingHookInstallError, version_hook.VersionHookInstallError, policy_hook.HookInstallError) as exc:
        print(f"invalid input: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(render_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
