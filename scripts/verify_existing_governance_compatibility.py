#!/usr/bin/env python3
"""Re-verify one saved existing-governance compatibility attestation."""
from __future__ import annotations

import argparse
import importlib.util
import json
import pathlib
import sys
from typing import Any


SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
ATTESTATION_PATH = SCRIPT_DIR / "attest_existing_governance_compatibility.py"
SPEC = importlib.util.spec_from_file_location("existing_governance_attestation", ATTESTATION_PATH)
assert SPEC and SPEC.loader
attestation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(attestation)


class VerificationError(ValueError):
    """A saved report is malformed or no longer matches observed evidence."""


def _no_duplicate_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise VerificationError("report contains a duplicate JSON key")
        result[key] = value
    return result


def _load_report(path: pathlib.Path) -> dict[str, Any]:
    try:
        report = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicate_object)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VerificationError("report is not strict UTF-8 JSON") from exc
    if not isinstance(report, dict):
        raise VerificationError("report must be a JSON object")
    required = {
        "schema_version", "mode", "read_only", "writes_performed", "target_project",
        "target_owned_governance_sha256", "harness_source", "readiness", "result",
    }
    if set(report) < required or report.get("schema_version") != 1 or report.get("mode") != "existing-governance-compatibility-attestation":
        raise VerificationError("report does not have the expected attestation shape")
    if report.get("read_only") is not True or report.get("writes_performed") is not False:
        raise VerificationError("report does not declare a read-only attestation")
    if report.get("result") != "compatible":
        raise VerificationError("only a compatible report can be re-verified")
    return report


def verify(report_path: pathlib.Path, harness_root: pathlib.Path, target_root: pathlib.Path) -> dict[str, Any]:
    report = _load_report(report_path)
    target = report["target_project"]
    if not isinstance(target, dict) or set(target) != {"repository", "default_branch", "task_branch", "head"}:
        raise VerificationError("report target_project is malformed")
    try:
        observed = attestation.attest(
            harness_root, target_root,
            target_repository=target["repository"], default_branch=target["default_branch"],
            target_task_branch=target["task_branch"], expected_target_head=target["head"],
        )
    except attestation.AttestationError as exc:
        raise VerificationError("current target cannot satisfy the saved attestation") from exc
    for field in ("harness_source", "target_owned_governance_sha256", "readiness", "result"):
        if observed[field] != report[field]:
            raise VerificationError(f"saved report no longer matches current {field}")
    return {"schema_version": 1, "mode": "existing-governance-compatibility-verification", "read_only": True, "writes_performed": False, "result": "verified"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Re-verify a saved existing-governance compatibility attestation.")
    parser.add_argument("--report", required=True, type=pathlib.Path)
    parser.add_argument("--harness-root", required=True, type=pathlib.Path)
    parser.add_argument("--target-root", required=True, type=pathlib.Path)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(verify(args.report, args.harness_root, args.target_root), indent=2, sort_keys=True))
    except (VerificationError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
