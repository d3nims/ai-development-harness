#!/usr/bin/env python3
"""Read-only observability engagement signal for one target repository.

Structural readiness (`scripts/check_target_agent_readiness.py`) can only
verify that the installed policy documents are linked and marked correctly.
It cannot verify that any of them are actually being exercised in practice --
a target can be structurally `READY` while every optional layer has been
silently dormant since installation. This program closes that specific gap
for exactly one layer: task-run observability
(`scripts/record_task_run.py`).

It reports three purely mechanical facts -- the local opt-in mode, how many
task-run records exist in the target's Git-private storage, and when the
most recent one was recorded -- and renders no verdict. Whether a given
count or gap is a problem is a judgment call for whoever reads the report,
not something this program decides; it never returns a non-zero exit status
for what it observes, only for invalid input or an unusable environment.

This program is operator-side tooling, run from a harness source checkout
against a target, exactly like `scripts/inspect_harness_lifecycle.py`. It is
not one of the 19 artifacts `scripts/install_embedded_harness.py` installs
into a target, and installing the Core-only harness does not require it.

Usage:
    python3 scripts/inspect_task_run_activity.py --target-root PATH
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import sys
from typing import List, Optional

import record_task_run as recorder

MODE = "harness-task-run-activity"


class ActivityInputError(ValueError):
    pass


def _most_recent_timestamp(raw_values: List[str]) -> Optional[str]:
    """Return whichever of `raw_values` is chronologically latest, or
    `None` if none parse as a valid ISO-8601 UTC timestamp.

    Plain string comparison is not safe here: the schema-allowed fractional
    -seconds component has variable digit width (`.5Z` vs `.095Z`), so a
    shorter fraction is not always the lexicographically smaller one even
    when it is chronologically earlier. Parsing into `datetime` normalizes
    that away.
    """
    best: Optional[datetime.datetime] = None
    best_raw: Optional[str] = None
    for raw in raw_values:
        if not isinstance(raw, str) or not raw.endswith("Z"):
            continue
        try:
            parsed = datetime.datetime.fromisoformat(raw[:-1] + "+00:00")
        except ValueError:
            continue
        if best is None or parsed > best:
            best, best_raw = parsed, raw
    return best_raw


def inspect(target_root: pathlib.Path) -> dict:
    root = str(target_root)
    if not target_root.is_dir():
        raise ActivityInputError("target root must be an existing directory")
    try:
        recording_mode = recorder.recording_mode(root)
        storage_dir = recorder.storage_directory(root)
    except recorder.RecorderEnvironmentError as exc:
        raise ActivityInputError(str(exc)) from exc

    record_count = 0
    finished_or_started: List[str] = []
    try:
        entries = os.listdir(storage_dir)
    except FileNotFoundError:
        entries = []
    except OSError as exc:
        raise ActivityInputError(f"cannot list task-run storage directory: {exc}") from exc

    for name in entries:
        if not name.endswith(".json"):
            continue
        record_count += 1
        try:
            with open(os.path.join(storage_dir, name), "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            # A record this program cannot parse still counts as evidence
            # something was written, but contributes nothing to the
            # most-recent-timestamp computation below.
            continue
        if not isinstance(data, dict):
            continue
        timing = data.get("timing")
        if isinstance(timing, dict):
            for key in ("finished_at", "started_at"):
                value = timing.get(key)
                if isinstance(value, str):
                    finished_or_started.append(value)
                    break

    return {
        "schema_version": 1,
        "mode": MODE,
        "operation": "read-only",
        "target_root": root,
        "recording_mode": recording_mode,
        "record_count": record_count,
        "most_recent_recorded_at": _most_recent_timestamp(finished_or_started),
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
    args = _build_arg_parser().parse_args(argv)
    if args.target_root is None:
        print("invalid input: --target-root is required", file=sys.stderr)
        return 1
    try:
        report = inspect(args.target_root)
    except ActivityInputError as exc:
        print(f"invalid input: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(render_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
