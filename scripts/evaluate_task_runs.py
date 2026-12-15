#!/usr/bin/env python3
"""Deterministic, standard-library-only local evaluation of task-run records.

This program reads previously recorded task-run records (each matching
`schemas/harness-task-run-record.schema.json`) and produces a deterministic
JSON aggregate report to stdout. It performs no network access, invokes no
LLM, and reads no application source content — only the closed fields of
each record.

Usage (source repository):

    python3 scripts/evaluate_task_runs.py --records-dir PATH

Usage (installed flat layout):

    python3 .ai-harness-evaluate_task_runs.py --records-dir PATH
    python3 .ai-harness-evaluate_task_runs.py --root PATH

Exit status:

    0  a report was produced (even if zero valid records were found)
    1  invalid usage
"""

from __future__ import annotations

import argparse
import glob
import importlib.util
import json
import os
import statistics
import sys
from fractions import Fraction
from typing import Dict, List, Optional


def _load_recorder_module():
    """Load the sibling recorder module by file location rather than by
    package-style import name.

    A plain `import record_task_run` (even with the script's own directory
    added to `sys.path`) only works in the Harness source tree, where the
    sibling file is literally named `record_task_run.py`. The Embedded
    Harness installer installs both this evaluator and the recorder
    *verbatim*, renaming them in lockstep to `.ai-harness-evaluate_task_runs.py`
    / `.ai-harness-record_task_run.py` -- a name Python's `import` statement
    cannot resolve at all (it is not a legal module identifier). Deriving
    the sibling's filename from this script's own `__file__` via the same
    substring substitution the installer applies keeps this working in both
    layouts without hard-coding either filename or duplicating the recorder
    implementation.
    """
    own_path = os.path.abspath(__file__)
    own_dir = os.path.dirname(own_path)
    sibling_name = os.path.basename(own_path).replace("evaluate_task_runs", "record_task_run")
    sibling_path = os.path.join(own_dir, sibling_name)
    spec = importlib.util.spec_from_file_location("record_task_run", sibling_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot locate the recorder module at {sibling_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


recorder = _load_recorder_module()

RISK_CLASSES = ("quick", "standard", "high-risk-ambiguous")
LOGICAL_GATE_VALUES = ("none", "lightweight", "independent")
TOKEN_OBSERVED_STATUSES = frozenset({"observed", "tool-reported"})


def _load_valid_records(records_dir: str) -> "tuple[List[Dict[str, object]], int]":
    by_task_id: "Dict[object, List[Dict[str, object]]]" = {}
    task_id_order: List[object] = []
    rejected = 0
    for path in sorted(glob.glob(os.path.join(records_dir, "*.json"))):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                with recorder.unlimited_int_str_digits():
                    data = json.load(handle, parse_float=recorder._parse_json_float)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, MemoryError):
            # `UnicodeDecodeError` (raised while decoding invalid UTF-8
            # bytes, before `json.load` ever runs) is not an `OSError` and
            # was previously uncaught, letting one malformed local
            # telemetry file crash the whole evaluation with a traceback.
            rejected += 1
            continue
        if recorder.validate_record(data):
            rejected += 1
            continue
        task_id = data["task_id"]
        if task_id not in by_task_id:
            by_task_id[task_id] = []
            task_id_order.append(task_id)
        by_task_id[task_id].append(data)

    # core/OBSERVABILITY.md: one task is exactly one immutable record
    # file; a same-`task_id` rewrite is rejected at write time. A second
    # schema-valid file carrying an already-accepted `task_id` (a copy, a
    # rename, or any other duplicate) must not silently double-count that
    # one logical task in aggregation. There is no established authority
    # for which of two *conflicting* duplicates (differing measurements
    # under the same `task_id`) is the genuine one -- preferring
    # whichever sorts first by filename would let a renamed or corrupted
    # copy silently outrank the recorder-created `<task_id>.json` and
    # control the reported rates and medians. Every record in an
    # ambiguous group is rejected instead, not just the extras.
    records: List[Dict[str, object]] = []
    for task_id in task_id_order:
        group = by_task_id[task_id]
        if len(group) == 1:
            records.append(group[0])
        else:
            rejected += len(group)
    return records, rejected


def _rate(numerator: int, denominator: int) -> Optional[float]:
    if denominator == 0:
        return None
    return round(numerator / denominator, 4)


def _median_or_none(values: List[float]) -> Optional[float]:
    """Median of `values`, tolerating schema-valid but arbitrarily large
    non-negative integers (the task-run schema places no upper bound on
    them).

    `statistics.median` itself raises `OverflowError` for an even-length
    input once the two middle values are large enough that Python's exact
    integer `(a + b) / 2` true-division cannot fit the result in a finite
    IEEE-754 double -- `10**1000` already exceeds a double's range. The
    median is instead computed directly: an odd-length input's middle
    value is returned exactly, with no arithmetic and so no possible
    overflow; an even-length input's two middle values are exactly
    averaged via `Fraction` (arbitrary-precision, cannot overflow) and
    only then converted to the ordinary rounded float this function has
    always returned for representable values. If that final conversion
    would itself overflow: an exact whole-number average (the `Fraction`
    reduced to a denominator of 1) is returned as the same plain integer
    it always was -- still lossless. A genuine half-integer average (the
    two middle values summed to an odd number, so the `Fraction`'s
    denominator is exactly 2) has no finite `float` able to represent it
    at this magnitude at all; silently flooring away its exact `.5` would
    report a value that is not merely imprecise but numerically wrong, so
    the exact decimal string is returned for that one case instead --
    never a crash, and never a silently incorrect number.
    """
    if not values:
        return None
    ordered = sorted(values)
    count = len(ordered)
    if count % 2 == 1:
        return round(ordered[count // 2], 4)
    median = Fraction(ordered[count // 2 - 1] + ordered[count // 2], 2)
    try:
        return round(float(median), 4)
    except OverflowError:
        if median.denominator == 1:
            return median.numerator
        # Formatting the whole-number part into the `".5"` string is
        # itself an int -> str conversion, exactly like the JSON
        # parse/serialization boundaries this same helper protects --
        # without this scope, a schema-valid pair of consecutive integers
        # this large would still crash here even though loading already
        # succeeded.
        with recorder.unlimited_int_str_digits():
            return f"{median.numerator // median.denominator}.5"


def _risk_class_summary(records: List[Dict[str, object]]) -> Dict[str, object]:
    task_count = len(records)
    if task_count == 0:
        return {
            "task_count": 0,
            "first_pass_success_rate": None,
            "median_validation_corrections": None,
            "reviewer_must_fix_rate": None,
            "reframe_rate": None,
            "human_gate_rate": None,
            "total_focused_validation_runs": 0,
            "total_broad_validation_runs": 0,
            "median_physical_subagent_count": None,
        }
    first_pass = sum(1 for r in records if r["result"]["first_pass_success"] is True)
    must_fix = sum(1 for r in records if r["loops"]["reviewer_must_fix"] > 0)
    reframed = sum(1 for r in records if r["loops"]["reframes"] > 0)
    human_gated = sum(1 for r in records if r["routing"]["human_gate"] != "not-used")
    return {
        "task_count": task_count,
        "first_pass_success_rate": _rate(first_pass, task_count),
        "median_validation_corrections": _median_or_none(
            [r["loops"]["validation_corrections"] for r in records]
        ),
        "reviewer_must_fix_rate": _rate(must_fix, task_count),
        "reframe_rate": _rate(reframed, task_count),
        "human_gate_rate": _rate(human_gated, task_count),
        "total_focused_validation_runs": sum(r["validation"]["focused_runs"] for r in records),
        "total_broad_validation_runs": sum(r["validation"]["broad_runs"] for r in records),
        "median_physical_subagent_count": _median_or_none(
            [r["execution_topology"]["physical_subagent_count"] for r in records]
        ),
    }


def _by_risk_class(records: List[Dict[str, object]]) -> Dict[str, object]:
    return {
        risk_class: _risk_class_summary([r for r in records if r["routing"]["initial_classification"] == risk_class])
        for risk_class in RISK_CLASSES
    }


def _token_usage_summary(records: List[Dict[str, object]]) -> Dict[str, object]:
    observed = [r["usage"] for r in records if r["usage"]["token_usage_status"] in TOKEN_OBSERVED_STATUSES]
    summary: Dict[str, object] = {"coverage": {}}
    for field, out_key in (
        ("input_tokens", "median_input_tokens"),
        ("output_tokens", "median_output_tokens"),
        ("total_tokens", "median_total_tokens"),
        ("cache_read_tokens", "median_cache_read_tokens"),
        ("cache_write_tokens", "median_cache_write_tokens"),
    ):
        values = [usage[field] for usage in observed if field in usage]
        summary[out_key] = _median_or_none(values)
        summary["coverage"][field] = {"contributing": len(values), "total": len(records)}
    return summary


def _gate_comparison(records: List[Dict[str, object]]) -> Dict[str, object]:
    comparison: Dict[str, object] = {}
    for gate_field in ("architect_gate", "reviewer_gate"):
        per_value: Dict[str, object] = {}
        for value in LOGICAL_GATE_VALUES:
            subset = [r for r in records if r["routing"][gate_field] == value]
            first_pass = sum(1 for r in subset if r["result"]["first_pass_success"] is True)
            per_value[value] = {
                "task_count": len(subset),
                "first_pass_success_rate": _rate(first_pass, len(subset)),
            }
        comparison[gate_field] = per_value
    return comparison


def _by_harness_commit(records: List[Dict[str, object]]) -> Dict[str, object]:
    by_commit: Dict[str, List[Dict[str, object]]] = {}
    for record in records:
        commit = record["harness"]["commit"]
        by_commit.setdefault(commit, []).append(record)
    result: Dict[str, object] = {}
    for commit in sorted(by_commit):
        subset = by_commit[commit]
        first_pass = sum(1 for r in subset if r["result"]["first_pass_success"] is True)
        result[commit] = {
            "task_count": len(subset),
            "first_pass_success_rate": _rate(first_pass, len(subset)),
        }
    return result


def evaluate(records_dir: str) -> Dict[str, object]:
    records, rejected = _load_valid_records(records_dir)
    return {
        "schema_version": 1,
        "mode": "harness-task-run-evaluation",
        "records_considered": len(records),
        "records_rejected": rejected,
        "by_risk_class": _by_risk_class(records),
        "token_usage": _token_usage_summary(records),
        "gate_comparison": _gate_comparison(records),
        "by_harness_commit": _by_harness_commit(records),
        "note": (
            "Associations only; no causal claims. Small-sample groups should not "
            "be treated as conclusive, and unavailable token records are never "
            "counted as zero — see token_usage.coverage."
        ),
    }


def render(report: Dict[str, object]) -> str:
    with recorder.unlimited_int_str_digits():
        return json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--records-dir", help="directory containing task-run record JSON files")
    group.add_argument("--root", help="repository root; resolves the Git-private storage directory")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1

    if args.records_dir is not None:
        records_dir = args.records_dir
    else:
        if not os.path.isdir(args.root):
            print(f"error: --root is not a directory: {args.root}", file=sys.stderr)
            return 1
        try:
            records_dir = recorder.storage_directory(args.root)
        except recorder.RecorderEnvironmentError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    if not os.path.isdir(records_dir):
        sys.stdout.write(render(
            {
                "schema_version": 1,
                "mode": "harness-task-run-evaluation",
                "records_considered": 0,
                "records_rejected": 0,
                "by_risk_class": _by_risk_class([]),
                "token_usage": _token_usage_summary([]),
                "gate_comparison": _gate_comparison([]),
                "by_harness_commit": {},
                "note": "No local records directory found; nothing has been recorded yet.",
            }
        ))
        return 0

    sys.stdout.write(render(evaluate(records_dir)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
