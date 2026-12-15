#!/usr/bin/env python3
"""Read-only drift check for declared policy bindings.

`scripts/check_target_agent_readiness.py` proves an installed policy document
is linked and marked correctly. It cannot prove the document is ever actually
exercised, and a structurally healthy target whose policies nothing consults
looks exactly like a working one.

The installation request answers, per policy-bearing role, where that policy
will be exercised, and the installer retains those answers inside
`.ai-harness-installation.json`. This program re-checks each retained answer
against the target's current state and reports, per role, whether the
declared binding is still real.

It renders no fix. Whether a mismatch means the wiring should be restored or
the declaration should be corrected is a judgement; a tool that decided it
would simply legitimize whichever answer it happened to prefer.

Usage:
    python3 scripts/check_policy_binding_drift.py --target-root PATH
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
from typing import Dict, List, Optional

import install_embedded_harness as installer

MODE = "harness-policy-binding-drift"
INSTALLATION_RECORD_LEAF = ".ai-harness-installation.json"

# Agent hook configuration is owned by the target project, never installed by
# this harness, and each agent vendor shapes it differently. These are the
# locations a declared hook event may legitimately live in; the check below
# is deliberately coarse about the shape inside them.
HOOK_CONFIG_LEAVES = (
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".codex/config.json",
)


class BindingCheckError(ValueError):
    pass


def _run_git(target_root: pathlib.Path, *args: str) -> Optional[str]:
    """One fixed-argument, non-shell, network-free Git read, or `None` when
    Git failed, was absent, or reported a non-zero status."""
    clean_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        completed = subprocess.run(
            [installer._resolve_git_executable(), "-C", str(target_root), *args],
            capture_output=True, text=True, timeout=10, env=clean_env,
        )
    except (OSError, subprocess.TimeoutExpired, installer.InstallerInputError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def _contained_existing_file(target_root: pathlib.Path, relative: str) -> Optional[pathlib.Path]:
    """Resolve `relative` under `target_root` and return it only when it is an
    existing regular file that stays inside the resolved root.

    A declared procedure path that escapes the target through a symlink is
    treated as absent rather than followed: this program reads whatever the
    declaration names, so the declaration must not be able to point it
    outside the repository it is describing.
    """
    root = target_root.resolve()
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    return candidate


def _json_contains_token(node: object, token: str) -> bool:
    """Whether `token` appears as an object key or string value anywhere in a
    parsed configuration document."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == token or _json_contains_token(value, token):
                return True
        return False
    if isinstance(node, list):
        return any(_json_contains_token(item, token) for item in node)
    return node == token


def _hook_event_configured(target_root: pathlib.Path, hook_event: str) -> bool:
    for leaf in HOOK_CONFIG_LEAVES:
        path = _contained_existing_file(target_root, leaf)
        if path is None:
            continue
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            # An unparseable agent config is still the target's own file;
            # fall back to a textual look rather than claiming the declared
            # hook is absent on a formatting technicality.
            if hook_event in raw:
                return True
            continue
        if _json_contains_token(parsed, hook_event):
            return True
    return False


def _exemption_still_true(target_root: pathlib.Path, reason_code: str) -> bool:
    if reason_code == "no-git-repository":
        return _run_git(target_root, "rev-parse", "--is-inside-work-tree") != "true"
    if reason_code == "no-git-remote":
        return _run_git(target_root, "remote", "get-url", "origin") is None
    if reason_code == "no-automated-validation":
        workflows = _contained_directory(target_root, ".github/workflows")
        return workflows is None or not any(entry.is_file() for entry in workflows.iterdir())
    raise BindingCheckError(f"unsupported exemption reason code {reason_code!r}")


def _contained_directory(target_root: pathlib.Path, relative: str) -> Optional[pathlib.Path]:
    root = target_root.resolve()
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    if not candidate.is_dir():
        return None
    return candidate


def _installed_leaf_by_role() -> Dict[str, str]:
    """Role to installed target filename, taken from the installer's own
    artifact table so the two can never disagree."""
    return {spec.role: spec.target for spec in installer.ARTIFACT_SPECS}


def _load_declaration(target_root: pathlib.Path) -> List[dict]:
    record_path = _contained_existing_file(target_root, INSTALLATION_RECORD_LEAF)
    if record_path is None:
        raise BindingCheckError(
            f"{INSTALLATION_RECORD_LEAF} is absent or is not a regular file inside the target root"
        )
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BindingCheckError(f"{INSTALLATION_RECORD_LEAF} is not readable JSON") from exc
    if not isinstance(record, dict) or record.get("record") != "installation":
        raise BindingCheckError(f"{INSTALLATION_RECORD_LEAF} is not a Core-only installation record")
    declaration = record.get("policy_bindings")
    if not isinstance(declaration, dict) or declaration.get("mode") != "declared-policy-binding-set":
        raise BindingCheckError(
            f"{INSTALLATION_RECORD_LEAF} retains no policy binding declaration: it predates this "
            "contract and must be refreshed by a supported lifecycle operation before bindings can "
            "be checked"
        )
    bindings = declaration.get("bindings")
    if not isinstance(bindings, list) or not bindings:
        raise BindingCheckError(f"{INSTALLATION_RECORD_LEAF} retains an empty policy binding declaration")
    return bindings


def _evaluate(target_root: pathlib.Path, binding: dict, installed_leaf: Dict[str, str]) -> dict:
    role = binding.get("role")
    kind = binding.get("binding")
    result = {"role": role, "binding": kind}

    if kind == "reviewer-asserted":
        result["status"] = "unverifiable"
        result["detail"] = "reviewer assertion carries no mechanically re-checkable claim"
        return result

    if kind == "embedded-in-procedure":
        procedure_path = binding.get("procedure_path")
        result["subject"] = procedure_path
        document = None if not isinstance(procedure_path, str) else _contained_existing_file(
            target_root, procedure_path
        )
        if document is None:
            result["status"] = "drifted"
            result["detail"] = "declared procedure document is absent, unreadable, or escapes the target root"
            return result
        leaf = installed_leaf.get(role)
        try:
            text = document.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            result["status"] = "drifted"
            result["detail"] = "declared procedure document could not be read as UTF-8 text"
            return result
        if leaf is None or leaf not in text:
            result["status"] = "drifted"
            result["detail"] = "declared procedure document no longer references this policy artifact"
            return result
        result["status"] = "honored"
        result["detail"] = "declared procedure document references this policy artifact"
        return result

    if kind == "enforced-by-hook":
        hook_event = binding.get("hook_event")
        result["subject"] = hook_event
        if not isinstance(hook_event, str) or not _hook_event_configured(target_root, hook_event):
            result["status"] = "drifted"
            result["detail"] = "no target-owned agent configuration names the declared hook event"
            return result
        result["status"] = "honored"
        result["detail"] = "a target-owned agent configuration names the declared hook event"
        return result

    if kind == "not-applicable":
        reason_code = binding.get("reason_code")
        result["subject"] = reason_code
        try:
            still_true = _exemption_still_true(target_root, reason_code)
        except BindingCheckError:
            result["status"] = "drifted"
            result["detail"] = "declared exemption reason is not one this contract can re-check"
            return result
        if not still_true:
            result["status"] = "stale-exemption"
            result["detail"] = "the condition this exemption relied on is no longer true"
            return result
        result["status"] = "honored"
        result["detail"] = "the condition this exemption relied on still holds"
        return result

    result["status"] = "drifted"
    result["detail"] = "retained declaration uses an unsupported binding kind"
    return result


def check(target_root: pathlib.Path) -> dict:
    if not target_root.is_dir():
        raise BindingCheckError("target root must be an existing directory")
    bindings = _load_declaration(target_root)
    installed_leaf = _installed_leaf_by_role()
    evaluated = sorted(
        (_evaluate(target_root, binding, installed_leaf) for binding in bindings),
        key=lambda item: str(item.get("role")),
    )
    unresolved = [item for item in evaluated if item["status"] in {"drifted", "stale-exemption"}]
    return {
        "schema_version": 1,
        "mode": MODE,
        "operation": "read-only",
        "target_root": str(target_root),
        "bindings": evaluated,
        "result": "drifted" if unresolved else "honored",
        "read_only": True,
        "writes_performed": False,
    }


def render_report(report: dict) -> str:
    return json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n"


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target-root", required=False, default=None, type=pathlib.Path)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    if sys.platform == "win32":
        # Only the installer's apply is supported on Windows; this script runs
        # Git by name without the installer's executable-lookup hardening.
        print("check_policy_binding_drift.py is not supported on Windows", file=sys.stderr)
        return 1
    args = _build_arg_parser().parse_args(argv)
    if args.target_root is None:
        print("invalid input: --target-root is required", file=sys.stderr)
        return 1
    try:
        report = check(args.target_root)
    except BindingCheckError as exc:
        print(f"invalid input: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(render_report(report))
    return 0 if report["result"] == "honored" else 2


if __name__ == "__main__":
    raise SystemExit(main())
