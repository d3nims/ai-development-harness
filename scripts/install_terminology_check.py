#!/usr/bin/env python3
"""Add-on: install the terminology check (`.ai-harness-terminology_check.py`, a
copy of `scripts/terminology_check.py` as committed at `--harness-root`), the
starter glossary `.ai-harness-terminology.tsv` only when absent (the target owns
it; never overwritten), and SessionStart/Stop hook entries added next to any
existing hooks. Dry-run by default, `--apply` writes, a rerun writes nothing.
Reuses the version-notification add-on's provenance chain and create/compare-
and-swap/rollback transaction. Contract: docs/HARNESS_TERMINOLOGY_CHECK.md.

Usage: python3 scripts/install_terminology_check.py --harness-root PATH --target-root PATH [--apply]
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
from typing import List, Optional

import install_policy_binding_hook as policy_hook
import install_self_healing_hook as healing_hook
import install_version_notification_hook as version_hook
import terminology_check as checker

MODE = "terminology-check-hook-installation"
HOOK_EVENTS = ("SessionStart", "Stop")
CHECKER_SOURCE = "scripts/terminology_check.py"
HOOK_TIMEOUT_SECONDS = 60

STARTER_GLOSSARY = """\
# 용어 점검 용어집. 이 프로젝트가 소유하며 필요한 항목을 직접 추가합니다.
# 한 줄에 한 항목: 피할 표현<TAB>표준 용어. '#'으로 시작하는 줄은 주석입니다.
# 피할 표현은 문자열 포함 여부로 찾고, 앞에 re: 를 붙이면 Python 정규식입니다(예: re:시험\\s*돌려).
# 일부러 쓴 표현이면 그 줄에 terminology-ignore 를 적습니다.
읽어보기\t조회 또는 분석
살펴보기\t검토 또는 분석
고치기\t수정
시험 돌리기\t테스트 실행
내 PC\t로컬
이 PC\t로컬
내 컴퓨터\t로컬
찾아보기\t검색
다 했어요\t완료
내려받기\t다운로드
꾸러미\t패키지
"""


def hook_handler(python_command: str = policy_hook.POSIX_PYTHON_COMMAND) -> dict:
    """Shell form on POSIX; exec form on Windows so no shell re-parses the path."""
    args = ["${CLAUDE_PROJECT_DIR}/" + checker.CHECKER_LEAF, "--target-root", "${CLAUDE_PROJECT_DIR}"]
    if not policy_hook._is_windows():
        return {"type": "command", "command": f'{python_command} "{args[0]}" --target-root "{args[2]}"'}
    executable, *extra = python_command.split()
    return {"type": "command", "command": executable, "args": extra + args}


def _runs_checker(document: dict) -> bool:
    return any(
        checker.CHECKER_LEAF in value
        for event in HOOK_EVENTS
        for handler in healing_hook._handlers(healing_hook._groups(document, event))
        for value in healing_hook._handler_strings(handler)
    )


def _regular_or_absent(path: pathlib.Path) -> bool:
    if policy_hook._is_link(path) or (path.exists() and not path.is_file()):
        raise ValueError(f"{path.name} exists but is not a regular file")
    return path.exists()


def _plan(harness_root: pathlib.Path, target_root: pathlib.Path, handler: dict, trusted_host: str) -> dict:
    if not harness_root.is_dir() or not target_root.is_dir():
        raise ValueError("--harness-root and --target-root must be existing directories")
    code, out = version_hook._run_git_bytes(target_root, ["rev-parse", "--is-inside-work-tree"])
    if code != 0 or out.strip() != b"true":
        raise ValueError("the target is not a Git work tree: the check finds this session's added lines through Git")
    installed = version_hook._require_usable_core_installation(target_root)
    script_bytes, commit = version_hook._read_committed_source_bytes(
        harness_root, installed["repository"], trusted_host, source_path=CHECKER_SOURCE
    )
    script = policy_hook._contained(target_root, checker.CHECKER_LEAF)
    glossary_exists = _regular_or_absent(policy_hook._contained(target_root, checker.GLOSSARY_LEAF))
    previous, document = healing_hook._read_config(target_root)
    hooked = all(healing_hook._has_handler(document, event, handler) for event in HOOK_EVENTS)
    if _regular_or_absent(script):
        if not (hooked and script.read_bytes() == script_bytes):
            raise ValueError(f"{checker.CHECKER_LEAF} exists but this installation is not complete or not current; "
                             "remove it and the hook entries that run it, then retry")
        rendered = None
    elif _runs_checker(document):
        raise ValueError(f"a hook running {checker.CHECKER_LEAF} is already configured; remove it, then retry")
    else:
        updated = json.loads(json.dumps(document))
        updated["hooks"] = updated["hooks"] if isinstance(updated.get("hooks"), dict) else {}
        for event in HOOK_EVENTS:
            group = {"hooks": [{**handler, "timeout": HOOK_TIMEOUT_SECONDS}]}
            updated["hooks"][event] = list(healing_hook._groups(document, event)) + [group]
        rendered = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"
    return {
        "script_bytes": script_bytes, "previous": previous, "rendered": rendered, "glossary_exists": glossary_exists,
        "summary": {
            "checker_script_path": checker.CHECKER_LEAF, "glossary_path": checker.GLOSSARY_LEAF,
            "glossary_existed": glossary_exists, "harness_root_commit": commit,
            "configuration_path": ".claude/settings.json", "hook_events": list(HOOK_EVENTS),
            "hook_handler": handler,
            "existing_groups_preserved": {event: len(healing_hook._groups(document, event)) for event in HOOK_EVENTS},
        },
    }


def _result(plan: dict) -> str:
    if plan["rendered"]:
        return "hook-planned"
    return "already-installed" if plan["glossary_exists"] else "glossary-planned"


def install(harness_root: pathlib.Path, target_root: pathlib.Path, apply_mode: bool = False,
            trusted_host: str = version_hook.EXPECTED_HARNESS_HOST) -> dict:
    handler = hook_handler(policy_hook.hook_python_command())
    plan = _plan(harness_root, target_root, handler, trusted_host)
    report = {
        "schema_version": 1, "mode": MODE, "operation": "apply" if apply_mode else "dry-run",
        "target_root": str(target_root), **plan["summary"], "glossary_created": False,
        "writes_performed": False, "rollback_performed": False, "result": _result(plan),
    }
    if not apply_mode or report["result"] == "already-installed":
        return report
    lock = version_hook._acquire_target_lock(target_root)
    try:
        plan = _plan(harness_root, target_root, handler, trusted_host)  # re-plan under the lock
        report.update(plan["summary"], result=_result(plan))
        glossary = policy_hook._contained(target_root, checker.GLOSSARY_LEAF)
        try:
            if not plan["glossary_exists"]:
                fd = version_hook._create_new_file(glossary)  # exclusive: never overwrites
                report.update(glossary_created=True, writes_performed=True)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(STARTER_GLOSSARY.encode("utf-8"))
            if plan["rendered"] is None:
                report["result"] = "glossary-created" if report["glossary_created"] else "already-installed"
                return report
            return version_hook._apply(
                policy_hook._contained(target_root, checker.CHECKER_LEAF),
                policy_hook._contained(target_root, ".claude", "settings.json"),
                plan["script_bytes"], plan["previous"], plan["rendered"], report,
                is_installed=lambda doc: all(healing_hook._has_handler(doc, e, handler) for e in HOOK_EVENTS),
                label="terminology check hook",
            )
        except BaseException:
            if report["glossary_created"]:  # a failed install leaves nothing behind
                glossary.unlink(missing_ok=True)
                report["glossary_created"] = False
            raise
    finally:
        version_hook._release_target_lock(lock)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--harness-root", required=True, type=pathlib.Path)
    parser.add_argument("--target-root", required=True, type=pathlib.Path)
    parser.add_argument("--trusted-host", default=version_hook.EXPECTED_HARNESS_HOST)
    parser.add_argument("--apply", action="store_true", help="Write. Without it the run is a read-only preview.")
    args = parser.parse_args(argv)
    try:
        report = install(args.harness_root, args.target_root, args.apply, args.trusted_host.strip().lower())
    except (ValueError, OSError) as exc:  # every installer error class is a ValueError
        print(f"invalid input: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
