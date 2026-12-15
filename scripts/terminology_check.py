#!/usr/bin/env python3
"""Terminology check (Claude Code SessionStart/Stop hook): send wording that is
not a standard developer term back to the agent once, before it reports
completion. Copied verbatim into a target by `install_terminology_check.py`.

SessionStart adds one line of context and records the session baseline: a
snapshot commit of the tracked working tree (`git stash create`, which touches
no ref or file; HEAD when clean) plus the untracked files that already existed.
Stop matches lines added since then (mid-session commits included) and the last
assistant message against the target-owned glossary. Never loops, never fails
closed, always exits 0. Contract: docs/HARNESS_TERMINOLOGY_CHECK.md.

Usage (event payload on stdin): python3 terminology_check.py --target-root PATH
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from typing import List, Optional, Tuple

GLOSSARY_LEAF = ".ai-harness-terminology.tsv"
CHECKER_LEAF = ".ai-harness-terminology_check.py"
IGNORE_MARKER = "terminology-ignore"
STATE_DIR = "ai-harness-terminology"  # inside the Git directory, never a change
STATE_MAX_AGE_SECONDS = 14 * 24 * 3600
MAX_CONSECUTIVE_BLOCKS = 2
MAX_LISTED = 30
MAX_FILE_BYTES = 1024 * 1024
REPORT = "완료 보고"
SKIPPED_NAMES = {GLOSSARY_LEAF, CHECKER_LEAF, "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "go.sum"}
CODE_SPANS = re.compile(r"```.*?(?:```|\Z)|`[^`\n]*`", re.DOTALL)
CONTEXT = (
    "용어 점검: 사용자에게 보이는 모든 문구(UI 문자열, 메시지, 로그, 문서, 주석, 완료 보고)는 순우리말 풀어쓰기가 "
    "아니라 현업 개발자가 쓰는 표준 용어로 씁니다. 용어집: {glossary}{examples}"
)

Hit = Tuple[str, str, str, str]  # (key, location, matched text, preferred term)


def parse_glossary(text: str) -> List[Tuple[str, str, Optional["re.Pattern[str]"]]]:
    """`avoid<TAB>prefer[<TAB>note]` per line, `#` comments; `re:` makes the
    avoid term a regular expression. Malformed lines and regexes that do not
    compile or match the empty string are skipped."""
    entries = []
    for line in text.lstrip("﻿").splitlines():
        fields = [field.strip() for field in line.split("\t")]
        if line.lstrip().startswith("#") or len(fields) < 2 or not fields[0] or not fields[1]:
            continue
        try:
            pattern = re.compile(fields[0][3:]) if fields[0].startswith("re:") else None
        except re.error:
            continue
        if pattern is None or not pattern.search(""):
            entries.append((fields[0], fields[1], pattern))
    return entries


def find_terms(line: str, entries, honor_marker: bool = True) -> List[Tuple[str, str, str]]:
    if honor_marker and IGNORE_MARKER in line:
        return []
    found = []
    for avoid, prefer, pattern in entries:
        match = pattern.search(line) if pattern else (avoid if avoid in line else None)
        if match:
            found.append((avoid, match if isinstance(match, str) else match.group(0), prefer))
    return found


def _git_executable() -> Optional[str]:
    """Only absolute PATH entries: a relative entry, or Windows' current-
    directory-first search, could run a `git` planted in the target."""
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        for name in ("git.exe", "git") if os.name == "nt" else ("git",):
            candidate = os.path.join(entry, name)
            if os.path.isabs(entry) and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


def git(root: pathlib.Path, *args: str) -> Optional[str]:
    """One Git command with fsmonitor, external diff and textconv off, so the
    target's Git configuration cannot name a program to run on every stop."""
    executable = _git_executable()
    if executable is None:
        return None
    env = {key: os.environ[key] for key in ("PATH", "HOME", "SYSTEMROOT", "USERPROFILE") if key in os.environ}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    command = [executable, "-c", "core.fsmonitor=false", "-c", "core.quotePath=false", "-C", str(root), *args]
    try:
        done = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL, env=env, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", errors="replace") if done.returncode == 0 else None


def _untracked(root: pathlib.Path) -> Optional[List[str]]:
    out = git(root, "ls-files", "-z", "--others", "--exclude-standard")
    return None if out is None else [name for name in out.split("\0") if name]


def take_baseline(root: pathlib.Path) -> Optional[dict]:
    commit = (git(root, "stash", "create") or git(root, "rev-parse", "-q", "--verify", "HEAD") or "").strip()
    if not commit:  # no commit yet: everything tracked counts as added
        commit = (git(root, "hash-object", "-t", "tree", "--stdin") or "").strip()
    untracked = _untracked(root)
    return {"commit": commit, "untracked": untracked} if commit and untracked is not None else None


def added_lines(root: pathlib.Path, baseline: dict) -> Optional[List[Tuple[str, int, str]]]:
    """(path, line number, text) for every line added since the baseline.
    Binary files have no `+` lines in a diff and are skipped when untracked."""
    diff = git(root, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "-U0",
               baseline["commit"], "--")
    untracked = _untracked(root)
    if diff is None or untracked is None:
        return None
    lines, path, number, header = [], None, 0, False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            path, header = None, True
        elif header and line.startswith("+++ "):
            path = None if line[4:] == "/dev/null" else line[4:].strip('"')[2:]
        elif line.startswith("@@"):
            number, header = int(re.match(r"@@ -\S+ \+(\d+)", line).group(1)), False
        elif line.startswith("+") and path and not header:
            lines.append((path, number, line[1:]))
            number += 1
    for path in sorted(set(untracked) - set(baseline["untracked"])):
        file = root / path
        if file.is_symlink() or not file.is_file() or file.stat().st_size > MAX_FILE_BYTES:
            continue
        data = file.read_bytes()
        if b"\0" not in data:
            text = data.decode("utf-8", errors="replace")
            lines.extend((path, number, line) for number, line in enumerate(text.splitlines(), 1))
    names = [line[0].rsplit("/", 1)[-1] for line in lines]  # lockfiles and the glossary are not prose
    return [line for line, name in zip(lines, names) if name not in SKIPPED_NAMES and not name.endswith(".lock")]


def collect_hits(root: pathlib.Path, baseline: Optional[dict], message: object, entries) -> Optional[List[Hit]]:
    hits: List[Hit] = []
    if baseline is not None:
        lines = added_lines(root, baseline)
        if lines is None:
            return None
        for path, number, text in lines:
            for avoid, matched, prefer in find_terms(text, entries):
                hits.append((f"{path}\0{avoid}\0{text.strip()}", f"{path}:{number}", matched, prefer))
    if isinstance(message, str):
        seen = set()
        for line in CODE_SPANS.sub(" ", message).splitlines():
            for avoid, matched, prefer in find_terms(line, entries, honor_marker=False):
                if avoid not in seen:
                    seen.add(avoid)
                    hits.append((f"{REPORT}\0{avoid}", REPORT, matched, prefer))
    return hits


def _listing(hits: List[Hit], limit: int = MAX_LISTED) -> str:
    rows = [f'{location}  "{matched}" → {prefer}' for _, location, matched, prefer in hits[:limit]]
    rows += [f"… 외 {len(hits) - limit}건"] if len(hits) > limit else []
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", "\n".join(rows))


def decide(state: dict, hits: List[Hit]) -> Optional[dict]:
    """Block on hits not listed by the previous block, at most
    MAX_CONSECUTIVE_BLOCKS times in a row; otherwise warn once. File hits
    warned about are acknowledged for the session (they stay in the diff);
    report hits are not (every turn writes a new report)."""
    hits = [hit for hit in hits if hit[0] not in state["ack"]]
    keys = [hit[0] for hit in hits]
    if not hits:
        state.update(last=[], blocks=0)
        return None
    if set(keys) <= set(state["last"]) or state["blocks"] >= MAX_CONSECUTIVE_BLOCKS:
        state["ack"] += [key for key in keys if not key.startswith(REPORT + "\0")]
        state.update(last=[], blocks=0)
        return {"systemMessage": f"용어 점검: 표준이 아닌 표현 {len(hits)}건이 남았습니다(한 번 알린 뒤라 막지 않음).\n{_listing(hits, 5)}"}
    state.update(last=keys, blocks=state["blocks"] + 1)
    return {"decision": "block", "reason": (
        "용어 점검: 이번 세션에서 추가한 문구나 완료 보고에 표준이 아닌 표현이 있습니다. 현업 개발자가 쓰는 표준 "
        f"용어로 수정한 뒤 다시 마무리하세요. 파일에 일부러 쓴 표현이면 그 줄에 `{IGNORE_MARKER}`를 남기고, 완료 보고는 표현을 수정합니다.\n\n"
        f"{_listing(hits)}\n\n(용어집: {GLOSSARY_LEAF})"
    )}


def _load(path: pathlib.Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = None
    return {"baseline": None, "last": [], "ack": [], "blocks": 0, **(state if isinstance(state, dict) else {})}


def _save(path: pathlib.Path, state: dict) -> None:
    path.parent.mkdir(exist_ok=True)
    staging = path.with_name(f".{path.name}.{os.getpid()}")
    staging.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.replace(staging, path)


def handle(payload: dict, root: pathlib.Path) -> Optional[dict]:
    event, session_id = payload.get("hook_event_name"), payload.get("session_id")
    glossary = root / GLOSSARY_LEAF
    usable = glossary.is_file() and not glossary.is_symlink()
    entries = parse_glossary(glossary.read_bytes().decode("utf-8", errors="replace")) if usable else []
    output = None
    if event == "SessionStart":
        examples = ", ".join(f"{avoid}→{prefer}" for avoid, prefer, pattern in entries[:12] if not pattern)
        context = CONTEXT.format(glossary=GLOSSARY_LEAF, examples=f" (예: {examples})" if examples else "")
        output = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
    elif event != "Stop" or payload.get("permission_mode") == "plan":
        return None
    git_dir = (git(root, "rev-parse", "--absolute-git-dir") or "").strip()
    if not git_dir or not isinstance(session_id, str) or not session_id:
        return output
    path = pathlib.Path(git_dir) / STATE_DIR / (hashlib.sha256(session_id.encode()).hexdigest()[:24] + ".json")
    state = _load(path)
    if event == "SessionStart":
        for old in path.parent.glob("*.json") if path.parent.is_dir() else []:
            if time.time() - old.stat().st_mtime > STATE_MAX_AGE_SECONDS:
                old.unlink(missing_ok=True)
        if state["baseline"] is None:  # a resumed or compacted session keeps its baseline
            state["baseline"] = take_baseline(root)
            _save(path, state)
        return output
    if not entries:
        return None
    baseline = state["baseline"]
    if baseline is None:  # installed mid-session: adopt the tree, never report lines of unknown origin
        state["baseline"] = take_baseline(root)
    hits = collect_hits(root, baseline, payload.get("last_assistant_message"), entries)
    if hits is None:
        return {"systemMessage": "용어 점검: Git으로 이번 세션의 변경을 읽지 못해 점검하지 않았습니다."}
    output = decide(state, hits)
    _save(path, state)
    return output


def main(argv: Optional[List[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        raw = getattr(sys.stdin, "buffer", None)
        data = raw.read() if raw else sys.stdin.read().encode()
        payload = json.loads(data.decode("utf-8", errors="replace") or "{}")
        if len(argv) != 2 or argv[0] != "--target-root" or not os.path.isdir(argv[1]):
            raise ValueError("--target-root PATH is required")
        output = handle(payload, pathlib.Path(argv[1])) if isinstance(payload, dict) else None
    except Exception as exc:  # never fail closed into a trapped session
        output = {"systemMessage": f"용어 점검: 오류({type(exc).__name__})로 점검하지 못했습니다."}
    if output is not None:
        sys.stdout.write(json.dumps(output, ensure_ascii=True) + "\n")  # ASCII: safe on any Windows console
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
