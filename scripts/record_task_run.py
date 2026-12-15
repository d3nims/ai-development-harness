#!/usr/bin/env python3
"""Deterministic, standard-library-only harness task-run recorder.

This program writes a single privacy-safe task-run record (matching
`schemas/harness-task-run-record.schema.json`) to a local, untracked,
Git-private storage location. It performs no network access, invokes no
LLM, invokes no subagent, and never reads application source content.

Recording is opt-in per repository. It is a no-op unless the local Git
config key `ai-harness.observability.mode` is exactly `local-summary`
(analogous to the existing `core.hooksPath` opt-in used by the local
pre-push guard). The default is `off`: no record is read or written.

Usage (source repository):

    python3 scripts/record_task_run.py --root PATH --record PATH

Usage (installed flat layout):

    python3 .ai-harness-record_task_run.py --root PATH --record PATH
    python3 .ai-harness-record_task_run.py --root PATH --record -   # read stdin

Exit status:

    0  recorded, or intentionally skipped because recording is off
    1  invalid usage or a structurally invalid record (rejected by schema)
    2  environment/storage failure (not a Git repository, write failure)

A telemetry recording failure (exit 2) never represents a failure of the
underlying development task itself; callers must not treat this program's
non-zero exit as a product-task failure.
"""

from __future__ import annotations

import argparse
import contextlib
from decimal import Decimal, DecimalException
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from typing import Dict, List

@contextlib.contextmanager
def unlimited_int_str_digits():
    """Temporarily remove Python 3.11+'s default int<->str conversion
    digit limit, scoped to exactly the one JSON parse or serialization
    call this wraps, and always restored afterward -- including when the
    wrapped call raises.

    The task-run schema intentionally places no upper bound on its
    non-negative integer fields (loop/subagent/token counts). Python
    3.11+ enforces a default 4300-digit limit
    (`sys.set_int_max_str_digits`) on int<->str conversion in *both*
    directions -- parsing a JSON integer literal into a Python `int`, and
    serializing a Python `int` back into JSON text -- as a guard against
    quadratic-time int<->str conversion abuse. A schema-valid record
    carrying a larger integer would otherwise raise `ValueError` while
    loading, while rendering an evaluator report, or while persisting a
    record, even though the value itself is entirely valid input. The
    limit is enforced at conversion time, not at object-construction
    time, so an already-parsed huge integer still needs this scope again
    around a later serialization of that same value. Widening the limit
    for the whole process (for example, as an import-time side effect)
    would remove this guard for unrelated code this process might run;
    this context manager instead removes it only around the exact
    statement it wraps, then restores whatever limit was configured
    before -- even if that statement raised.

    On Python versions before 3.11, `sys.set_int_max_str_digits` does not
    exist and no such limit is enforced in the first place, so this is a
    no-op there.
    """
    set_limit = getattr(sys, "set_int_max_str_digits", None)
    get_limit = getattr(sys, "get_int_max_str_digits", None)
    if set_limit is None or get_limit is None:
        yield
        return
    previous = get_limit()
    set_limit(0)
    try:
        yield
    finally:
        set_limit(previous)


def _resolve_schema_ref(source_relative: str, installed_filename: str) -> str:
    """Resolve this script's own `$schema` reference for whichever physical
    layout it is actually running from.

    The Embedded Harness installer installs this script *verbatim*
    (byte-identical to the Harness source), so a fixed string constant
    cannot correctly describe both the source tree (`schemas/...` two
    directories above `scripts/`) and a flat installed layout (a
    `.ai-harness-`-prefixed schema file installed as a sibling of this
    script at the target repository root). The correct reference is
    derived at import time from what actually exists on disk next to this
    file, never hard-coded per layout and never guessed from a
    target-project-specific path.

    The installed sibling is checked first: an embedded target repository
    could coincidentally have a `schemas/...` path resolvable from
    `source_relative` (e.g. an unrelated directory two levels above this
    script's installed location), which must never be preferred over the
    actual installed schema sitting right beside this file.
    """
    own_dir = os.path.dirname(os.path.abspath(__file__))
    if os.path.isfile(os.path.join(own_dir, installed_filename)):
        return installed_filename
    if os.path.isfile(os.path.normpath(os.path.join(own_dir, source_relative))):
        return source_relative
    return source_relative


RECORD_SCHEMA_REF_SOURCE = "../schemas/harness-task-run-record.schema.json"
RECORD_SCHEMA_REF_INSTALLED = ".ai-harness-task-run-record.schema.json"
RECORD_SCHEMA_REFS = (RECORD_SCHEMA_REF_SOURCE, RECORD_SCHEMA_REF_INSTALLED)
RECORD_SCHEMA_REF = _resolve_schema_ref(RECORD_SCHEMA_REF_SOURCE, RECORD_SCHEMA_REF_INSTALLED)
RECORD_MODE = "harness-task-run-record"
RECORD_OPERATION = "task-run-record"
OBSERVABILITY_MODE_CONFIG_KEY = "ai-harness.observability.mode"
ENABLED_MODE_VALUE = "local-summary"
GIT_PRIVATE_SUBPATH = "ai-harness/task-runs"

_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_OPAQUE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_TIMESTAMP_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$")

_RISK_CLASSES = frozenset({"quick", "standard", "high-risk-ambiguous"})
_LOGICAL_GATES = frozenset({"none", "lightweight", "independent"})
_HUMAN_GATES = frozenset({"not-used", "requested-pending", "requested-completed"})
_VALIDATION_STATUSES = frozenset(
    {"passed", "failed", "unavailable", "not-applicable", "skipped-with-reason", "not-run"}
)
_OUTCOMES = frozenset(
    {
        "completed",
        "blocked",
        "needs-user-decision",
        "manual-verification-pending",
        "validation-failed",
        "review-must-fix",
        "other",
    }
)
_TOOL_FAMILIES = frozenset({"claude-code", "codex", "other"})
_TOKEN_STATUSES = frozenset({"observed", "tool-reported", "unavailable"})

_TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens")


class RecordValidationError(Exception):
    """Raised when a supplied task-run record fails the closed field contract."""


class RecorderEnvironmentError(Exception):
    """Raised when the local storage boundary cannot be resolved or written."""


def _nonneg_int(container: Dict[str, object], key: str, path: str, errors: List[str]) -> None:
    """Validate `container[key]` as a non-negative integer using JSON
    Schema `type: integer` semantics -- which accept any JSON number with
    no fractional part, not only a literal written without a decimal
    point or exponent. Decimal/exponent lexemes remain exact ``Decimal``
    values until this field-specific check, so a non-integral value cannot
    be rounded into an integer by a binary-float conversion first.

    An accepted Decimal or float is normalized in place to the exact Python
    `int` it represents. Every later consumer (persistence, evaluator
    aggregation/median) then sees one canonical type regardless of which
    numeric literal form happened to appear in the input JSON.
    Every later consumer (persistence, evaluator aggregation/median) then
    sees one canonical type regardless of which numeric literal form
    happened to appear in the input JSON; leaving a float in place could
    otherwise reintroduce the float precision/overflow issues already
    fixed for the arbitrarily-large-integer boundary once such a value
    reaches aggregation.
    """
    value = container.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        errors.append(f"{path}: must be a non-negative integer")
        return
    if isinstance(value, Decimal):
        value = _exact_decimal_int_or_none(value)
        if value is None:
            errors.append(f"{path}: must be a non-negative integer")
            return
        container[key] = value
    elif isinstance(value, float):
        if not value.is_integer():
            errors.append(f"{path}: must be a non-negative integer")
            return
        value = int(value)
        container[key] = value
    if value < 0:
        errors.append(f"{path}: must be a non-negative integer")


def _exact_decimal_int_or_none(value: Decimal) -> object:
    """Return an exact ``int`` for a finite integral Decimal, else ``None``.

    Decimal's exponent and integer conversion operations can reject values
    outside the implementation's representable range or exhaust available
    memory for an astronomically expanded exponent. Such input is invalid at
    this boundary; it must not escape as a traceback or become a rounded
    value. No numeric upper bound is introduced: any value that Python can
    represent exactly remains accepted.
    """
    try:
        if not value.is_finite() or value != value.to_integral_value():
            return None
        with unlimited_int_str_digits():
            return int(value)
    except (DecimalException, OverflowError, ValueError, MemoryError):
        return None


def _normalize_schema_version(container: Dict[str, object], errors: List[str]) -> None:
    """Accept only JSON-Schema-integral spellings of schema version ``1``.

    ``json.loads(..., parse_float=_parse_json_float)`` intentionally keeps
    decimal/exponent lexemes exact until a field-specific contract can decide
    whether they are integral.  Unlike a comparison alone, this also replaces
    an accepted ``Decimal('1.0')`` or ``Decimal('1e0')`` with the canonical
    Python ``int`` before the record can reach ``json.dumps``.
    """
    value = container.get("schema_version")
    if isinstance(value, bool):
        errors.append("$.schema_version: must be exactly 1")
        return
    if isinstance(value, Decimal):
        value = _exact_decimal_int_or_none(value)
        if value is None:
            errors.append("$.schema_version: must be exactly 1")
            return
        container["schema_version"] = value
    elif isinstance(value, float):
        if not value.is_integer():
            errors.append("$.schema_version: must be exactly 1")
            return
        value = int(value)
        container["schema_version"] = value
    if not isinstance(value, int) or value != 1:
        errors.append("$.schema_version: must be exactly 1")


def _parse_json_float(raw: str) -> Decimal:
    """Parse a JSON decimal/exponent token without binary-float loss.

    JSON Schema defines ``integer`` by mathematical value, not spelling, so
    ``1.0`` and ``1e0`` are integers just as ``1`` is.  The stdlib JSON
    decoder normally turns both forms into binary ``float`` values, which
    loses fractional information before an integer field is validated.
    Returning an exact Decimal defers normalization until the receiving
    field's contract is known. ``json`` calls this only for syntactically
    valid JSON number tokens.
    """
    try:
        return Decimal(raw)
    except (DecimalException, ValueError, MemoryError) as exc:
        raise ValueError("JSON number cannot be represented safely") from exc


def _require_object(value: object, path: str, errors: List[str]) -> Dict[str, object]:
    if not isinstance(value, dict):
        errors.append(f"{path}: must be an object")
        return {}
    return value


def _check_unknown(obj: Dict[str, object], allowed: frozenset, path: str, errors: List[str]) -> None:
    unknown = sorted(set(obj.keys()) - allowed)
    if unknown:
        errors.append(f"{path}: contains fields not permitted by the schema: {unknown}")


def validate_record(data: object) -> List[str]:
    """Return a list of validation error strings (empty means valid).

    This hand-written validator enforces exactly the closed field set of
    `schemas/harness-task-run-record.schema.json`. It never accepts a free-text
    field beyond the bounded, pattern-constrained identifiers defined below,
    so a raw prompt, source snippet, or log line is structurally rejected
    rather than filtered.
    """
    errors: List[str] = []
    top = _require_object(data, "$", errors)
    if errors:
        # `_require_object` already reported that `data` is not an object at
        # all; `top` is its `{}` fallback sentinel, not a genuine (if empty)
        # record. Checking `errors` here (rather than the truthiness of
        # `top`) is what lets a truly empty object `{}` fall through to the
        # missing-required-property checks below instead of being
        # indistinguishable from that fallback and reported as valid.
        return errors

    allowed_top = frozenset(
        {
            "$schema", "schema_version", "mode", "operation", "task_id", "harness",
            "target", "agent", "routing", "execution_topology", "loops",
            "context_efficiency", "validation", "result", "usage", "timing",
        }
    )
    _check_unknown(top, allowed_top, "$", errors)

    required_top = (
        "$schema", "schema_version", "mode", "operation", "task_id", "harness",
        "routing", "execution_topology", "loops", "validation", "result", "usage",
    )
    for key in required_top:
        if key not in top:
            errors.append(f"$: missing required property {key!r}")

    if top.get("$schema") not in RECORD_SCHEMA_REFS:
        errors.append(f"$.$schema: must be one of {list(RECORD_SCHEMA_REFS)!r}")
    _normalize_schema_version(top, errors)
    if top.get("mode") != RECORD_MODE:
        errors.append(f"$.mode: must be exactly {RECORD_MODE!r}")
    if top.get("operation") != RECORD_OPERATION:
        errors.append(f"$.operation: must be exactly {RECORD_OPERATION!r}")

    task_id = top.get("task_id")
    if not isinstance(task_id, str) or not (1 <= len(task_id) <= 128) or not _OPAQUE_ID_RE.match(task_id):
        errors.append("$.task_id: must be a bounded opaque lowercase identifier")

    if "harness" in top:
        harness = _require_object(top["harness"], "$.harness", errors)
        _check_unknown(harness, frozenset({"commit", "version"}), "$.harness", errors)
        commit = harness.get("commit")
        if commit is None:
            errors.append("$.harness.commit: missing required property")
        elif not isinstance(commit, str) or not _COMMIT_SHA_RE.match(commit):
            errors.append("$.harness.commit: must be a 40-hex-character commit SHA")
        if "version" in harness:
            version = harness["version"]
            if not isinstance(version, str) or not (1 <= len(version) <= 64) or not _VERSION_RE.match(version):
                errors.append("$.harness.version: must be a bounded safe version string")

    if "target" in top:
        target = _require_object(top["target"], "$.target", errors)
        _check_unknown(target, frozenset({"repository"}), "$.target", errors)
        if "repository" in target:
            repo = target["repository"]
            if not isinstance(repo, str) or not (1 <= len(repo) <= 200) or not _REPOSITORY_RE.match(repo):
                errors.append("$.target.repository: must be a bounded 'owner/repo'-shaped identifier")

    if "agent" in top:
        agent = _require_object(top["agent"], "$.agent", errors)
        _check_unknown(agent, frozenset({"tool", "model"}), "$.agent", errors)
        if "tool" in agent and agent["tool"] not in _TOOL_FAMILIES:
            errors.append(f"$.agent.tool: must be one of {sorted(_TOOL_FAMILIES)}")
        if "model" in agent:
            model = agent["model"]
            if not isinstance(model, str) or not (1 <= len(model) <= 128) or not _MODEL_RE.match(model):
                errors.append("$.agent.model: must be a bounded safe model identifier")

    if "routing" in top:
        routing = _require_object(top["routing"], "$.routing", errors)
        required_routing = frozenset(
            {
                "initial_classification", "final_classification", "classification_escalations",
                "classification_deescalations", "architect_gate", "reviewer_gate", "human_gate",
            }
        )
        _check_unknown(routing, required_routing, "$.routing", errors)
        for key in required_routing:
            if key not in routing:
                errors.append(f"$.routing: missing required property {key!r}")
        if routing.get("initial_classification") not in _RISK_CLASSES:
            errors.append(f"$.routing.initial_classification: must be one of {sorted(_RISK_CLASSES)}")
        if routing.get("final_classification") not in _RISK_CLASSES:
            errors.append(f"$.routing.final_classification: must be one of {sorted(_RISK_CLASSES)}")
        _nonneg_int(routing, "classification_escalations", "$.routing.classification_escalations", errors)
        _nonneg_int(routing, "classification_deescalations", "$.routing.classification_deescalations", errors)
        if routing.get("architect_gate") not in _LOGICAL_GATES:
            errors.append(f"$.routing.architect_gate: must be one of {sorted(_LOGICAL_GATES)}")
        if routing.get("reviewer_gate") not in _LOGICAL_GATES:
            errors.append(f"$.routing.reviewer_gate: must be one of {sorted(_LOGICAL_GATES)}")
        if routing.get("human_gate") not in _HUMAN_GATES:
            errors.append(f"$.routing.human_gate: must be one of {sorted(_HUMAN_GATES)}")

    if "execution_topology" in top:
        topo = _require_object(top["execution_topology"], "$.execution_topology", errors)
        required_topo = frozenset(
            {"primary_agent_invocations", "physical_subagent_count", "independent_reviewer_invocations"}
        )
        _check_unknown(topo, required_topo, "$.execution_topology", errors)
        for key in required_topo:
            if key not in topo:
                errors.append(f"$.execution_topology: missing required property {key!r}")
            else:
                _nonneg_int(topo, key, f"$.execution_topology.{key}", errors)

    if "loops" in top:
        loops = _require_object(top["loops"], "$.loops", errors)
        required_loops = frozenset(
            {"validation_corrections", "reviewer_must_fix", "reframes", "tool_failure_escalations"}
        )
        _check_unknown(loops, required_loops, "$.loops", errors)
        for key in required_loops:
            if key not in loops:
                errors.append(f"$.loops: missing required property {key!r}")
            else:
                _nonneg_int(loops, key, f"$.loops.{key}", errors)

    if "context_efficiency" in top:
        ctx = _require_object(top["context_efficiency"], "$.context_efficiency", errors)
        allowed_ctx = frozenset(
            {
                "authority_documents_inspected", "project_files_inspected",
                "large_log_expansions", "scope_expansions",
            }
        )
        _check_unknown(ctx, allowed_ctx, "$.context_efficiency", errors)
        for key in allowed_ctx:
            if key in ctx:
                _nonneg_int(ctx, key, f"$.context_efficiency.{key}", errors)

    if "validation" in top:
        validation = _require_object(top["validation"], "$.validation", errors)
        required_validation = frozenset(
            {"focused_runs", "broad_runs", "final_focused_status", "final_broad_status"}
        )
        _check_unknown(validation, required_validation, "$.validation", errors)
        for key in ("focused_runs", "broad_runs"):
            if key not in validation:
                errors.append(f"$.validation: missing required property {key!r}")
            else:
                _nonneg_int(validation, key, f"$.validation.{key}", errors)
        for key in ("final_focused_status", "final_broad_status"):
            if key not in validation:
                errors.append(f"$.validation: missing required property {key!r}")
            elif validation.get(key) not in _VALIDATION_STATUSES:
                errors.append(f"$.validation.{key}: must be one of {sorted(_VALIDATION_STATUSES)}")

    if "result" in top:
        result = _require_object(top["result"], "$.result", errors)
        allowed_result = frozenset({"outcome", "first_pass_success", "files_changed"})
        _check_unknown(result, allowed_result, "$.result", errors)
        if "outcome" not in result:
            errors.append("$.result: missing required property 'outcome'")
        elif result.get("outcome") not in _OUTCOMES:
            errors.append(f"$.result.outcome: must be one of {sorted(_OUTCOMES)}")
        if "first_pass_success" not in result:
            errors.append("$.result: missing required property 'first_pass_success'")
        elif not isinstance(result.get("first_pass_success"), bool):
            errors.append("$.result.first_pass_success: must be a boolean")
        if "files_changed" in result:
            _nonneg_int(result, "files_changed", "$.result.files_changed", errors)

    if "usage" in top:
        usage = _require_object(top["usage"], "$.usage", errors)
        allowed_usage = frozenset({"token_usage_status", *_TOKEN_FIELDS})
        _check_unknown(usage, allowed_usage, "$.usage", errors)
        if "token_usage_status" not in usage:
            errors.append("$.usage: missing required property 'token_usage_status'")
        elif usage.get("token_usage_status") not in _TOKEN_STATUSES:
            errors.append(f"$.usage.token_usage_status: must be one of {sorted(_TOKEN_STATUSES)}")
        for key in _TOKEN_FIELDS:
            if key in usage:
                _nonneg_int(usage, key, f"$.usage.{key}", errors)
        if usage.get("token_usage_status") == "unavailable":
            present_token_fields = sorted(set(usage.keys()) & set(_TOKEN_FIELDS))
            if present_token_fields:
                errors.append(
                    "$.usage: token count fields must be absent when token_usage_status is "
                    f"'unavailable', found {present_token_fields}"
                )

    if "timing" in top:
        timing = _require_object(top["timing"], "$.timing", errors)
        allowed_timing = frozenset({"started_at", "finished_at", "elapsed_seconds"})
        _check_unknown(timing, allowed_timing, "$.timing", errors)
        for key in ("started_at", "finished_at"):
            if key in timing:
                value = timing[key]
                if not isinstance(value, str) or not _TIMESTAMP_RE.match(value):
                    errors.append(f"$.timing.{key}: must be an ISO-8601 UTC timestamp ending in 'Z'")
        if "elapsed_seconds" in timing:
            value = timing["elapsed_seconds"]
            # `value < 0` alone is insufficient: NaN satisfies no ordering
            # comparison (so `NaN < 0` is False) and +Infinity is
            # non-negative, so both would otherwise pass unrejected and
            # then serialize as non-standard, non-interoperable JSON
            # tokens. `math.isfinite` rejects NaN and +/-Infinity while
            # still accepting every ordinary finite number -- but it is
            # only meaningful for `float`: an arbitrary-precision `int`
            # (e.g. a schema-valid 10**1000) is always finite, and passing
            # one to `math.isfinite` raises `OverflowError` while it tries
            # to convert it to a C double, so the finiteness check is
            # applied only when `value` is actually a `float`.
            if (
                not isinstance(value, (int, float, Decimal))
                or isinstance(value, bool)
                or (isinstance(value, float) and not math.isfinite(value))
                or (isinstance(value, Decimal) and not value.is_finite())
                or value < 0
            ):
                errors.append("$.timing.elapsed_seconds: must be a finite non-negative number")

    if isinstance(top.get("loops"), dict) and isinstance(top.get("result"), dict):
        loops = top["loops"]
        result = top["result"]
        correction_loop_fields = ("validation_corrections", "reviewer_must_fix", "reframes")
        occurred = [
            field for field in correction_loop_fields
            if isinstance(loops.get(field), int) and not isinstance(loops.get(field), bool) and loops[field] > 0
        ]
        if occurred and result.get("first_pass_success") is True:
            errors.append(
                "$.result.first_pass_success: cannot be true while a correction loop occurred "
                f"({occurred}); core/OBSERVABILITY.md defines first-pass success as reaching "
                "completion without a correction loop"
            )

    return errors


def _render_json_number_preserving_decimals(value: object) -> str:
    """Render closed record data without converting accepted Decimal numbers.

    The record contract permits exactly one non-integer JSON number field.
    Decimal's canonical string is valid JSON number syntax and preserves its
    mathematical value without a binary-float round trip.
    """
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("non-finite Decimal")
        return str(value)
    if isinstance(value, dict):
        return "{" + ",".join(
            json.dumps(str(key), ensure_ascii=False) + ":" + _render_json_number_preserving_decimals(value[key])
            for key in sorted(value)
        ) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_render_json_number_preserving_decimals(item) for item in value) + "]"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _contains_decimal(value: object) -> bool:
    if isinstance(value, Decimal):
        return True
    if isinstance(value, dict):
        return any(_contains_decimal(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_decimal(item) for item in value)
    return False


def _clean_git_env() -> Dict[str, str]:
    """A copy of this process's environment with `GIT_*`-prefixed
    variables removed.

    `GIT_DIR` and `GIT_WORK_TREE` (among other `GIT_*` repository-routing
    variables) override Git's own repository discovery and take priority
    over `-C <root>` -- an inherited value (for example, from a Git hook
    invocation environment) could redirect every Git subprocess call in
    this module to a repository other than `root`, reading that other
    repository's observability opt-in, resolving its private storage
    path, or writing the task-run record into it. Stripping them keeps
    every call's result dependent only on the explicitly supplied `root`.
    """
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def _run_git(root: str, *args: str) -> str:
    completed = _run_git_process(root, *args)
    if completed.returncode != 0:
        raise RecorderEnvironmentError(
            f"git {' '.join(args)} failed: {completed.stderr.strip() or 'no error output'}"
        )
    return completed.stdout.strip()


def _resolve_git_executable() -> str:
    """Resolve `git` using only PATH's absolute entries.

    A bare `"git"` argv[0] is searched for by the operating system: on
    POSIX, a `.` or empty `PATH` entry makes that search include the
    process's current directory; on Windows, `CreateProcess` searches the
    current directory before `PATH` regardless of its content. Either way,
    a file literally named `git`/`git.exe` committed inside the target
    repository can run instead of the real Git whenever this program's own
    working directory is inside that target. Resolving to an absolute path
    up front and using it as argv[0] needs no further search.
    """
    search_path = os.environ.get("PATH") or os.defpath
    names = ("git.exe", "git") if os.name == "nt" else ("git",)
    for entry in search_path.split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        for name in names:
            candidate = os.path.join(entry, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    raise RecorderEnvironmentError("the git executable could not be resolved from absolute PATH entries")


def _run_git_process(root: str, *args: str) -> subprocess.CompletedProcess:
    """Run the fixed local Git command, translating launch/timeout failures."""
    try:
        return subprocess.run(
            [_resolve_git_executable(), "-C", root, *args], capture_output=True, text=True, timeout=10,
            env=_clean_git_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RecorderEnvironmentError(f"git {' '.join(args)} could not run: {exc}") from exc


def recording_mode(root: str) -> str:
    """Read the local, non-shared, non-network Git config opt-in flag.

    `--local` restricts the read to this repository's own `.git/config`
    (shared across linked worktrees of the same repository, but never
    machine-global or system-wide). A plain `git config --get` would
    silently inherit an unrelated global or system `--global`/`--system`
    value, which would make recording turn itself on for a repository that
    never opted in locally — the opposite of the target-project-owned,
    non-shared opt-in this policy requires. Returns `local-summary` only
    when explicitly set to exactly that value in this repository's own
    config; any other value, or an unset key, is treated as `off`. Reading
    Git config is local and network-free.

    `git config --local --get <key>` exits `1` specifically when this
    fixed, always-syntactically-valid key is simply absent from the
    repository's own config -- the expected, common "opted out" case, not
    an environment failure. Any other non-zero exit (for example, `root`
    is not a Git repository at all) is a genuine environment failure and
    must not be silently reported as "off": a non-Git directory is not the
    same thing as a Git repository that has not opted in.
    """
    completed = _run_git_process(root, "config", "--local", "--get", OBSERVABILITY_MODE_CONFIG_KEY)
    if completed.returncode == 0:
        value = completed.stdout.strip()
        return value if value == ENABLED_MODE_VALUE else "off"
    if completed.returncode == 1:
        return "off"
    raise RecorderEnvironmentError(
        f"git config --local --get {OBSERVABILITY_MODE_CONFIG_KEY} failed: "
        f"{completed.stderr.strip() or 'no error output'}"
    )

def storage_directory(root: str) -> str:
    """Resolve the Git-private storage directory as an absolute path.

    `git -C <root> rev-parse --git-path <subpath>` prints a path relative to
    `<root>`, not relative to this process's own working directory. Joining
    it against the caller's cwd instead of `root` would silently resolve to
    the wrong location whenever this program is invoked from outside
    `root`; `os.path.join` correctly keeps an already-absolute result
    (e.g. a relocated `GIT_DIR`) as-is.
    """
    raw = _run_git(root, "rev-parse", "--git-path", GIT_PRIVATE_SUBPATH)
    return raw if os.path.isabs(raw) else os.path.normpath(os.path.join(os.path.abspath(root), raw))


def write_record(root: str, data: Dict[str, object]) -> str:
    """Atomically publish one immutable record file with no-clobber
    semantics that stay correct under concurrent same-`task_id` writers.

    A separate existence check followed by `os.replace` is not atomic:
    `os.replace` always silently succeeds even when the destination
    already exists, so two writers that both observe a missing file before
    either publishes could let the second writer's `os.replace` silently
    overwrite the first writer's already-published record. `os.link` is
    used for the publish step instead: linking a new name to an
    already-existing destination is a single, kernel-arbitrated operation
    that atomically fails with `FileExistsError` for every writer but the
    one that wins, so there is no window in which two writers can both
    believe they are the first to create the same name.
    """
    directory = storage_directory(root)
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as exc:
        raise RecorderEnvironmentError(f"cannot create local storage directory: {exc}") from exc

    target_path = os.path.join(directory, f"{data['task_id']}.json")
    try:
        # `allow_nan=False` is a last-resort guarantee at the write
        # boundary itself: `validate_record` is expected to have already
        # rejected any non-finite `elapsed_seconds` before this function is
        # ever called, but this ensures a stored record can never contain
        # the non-standard, non-interoperable `NaN`/`Infinity`/`-Infinity`
        # tokens even if that earlier gate were ever bypassed.
        with unlimited_int_str_digits():
            payload = (
                _render_json_number_preserving_decimals(data)
                if _contains_decimal(data)
                else json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            ) + "\n"
    except ValueError as exc:
        raise RecorderEnvironmentError(f"record contains a non-finite numeric value: {exc}") from exc
    fd, tmp_path = tempfile.mkstemp(prefix=".task-run-", suffix=".json.tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(tmp_path, target_path)
    except FileExistsError as exc:
        raise RecorderEnvironmentError(f"a record for this task_id already exists: {target_path}") from exc
    except OSError as exc:
        raise RecorderEnvironmentError(f"cannot write record file: {exc}") from exc
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
    return target_path


def _reject_non_finite_json_constant(token: str) -> None:
    """`json.loads` calls this for the non-standard `NaN`/`Infinity`/
    `-Infinity` literal tokens it otherwise accepts by default. Rejecting
    them here means a record spelling out one of these tokens is refused as
    invalid input at the parsing boundary itself, before it can ever become
    a Python float that a later numeric-only check (`value < 0`) would fail
    to catch.
    """
    raise ValueError(f"{token} is not a standard, interoperable JSON numeric value")


def _load_input(record_arg: str) -> object:
    try:
        if record_arg == "-":
            raw = sys.stdin.read()
        else:
            with open(record_arg, "r", encoding="utf-8") as handle:
                raw = handle.read()
        with unlimited_int_str_digits():
            return json.loads(
                raw,
                parse_float=_parse_json_float,
                parse_constant=_reject_non_finite_json_constant,
            )
    except (json.JSONDecodeError, ValueError) as exc:
        # Invalid UTF-8 bytes raise `UnicodeDecodeError` while reading the
        # file (or stdin), before `json.loads` ever runs. It is a
        # `ValueError` subclass, so moving the read inside this `try`
        # routes it through the same concise invalid-record diagnostic as
        # any other malformed input, instead of an uncaught traceback.
        raise RecordValidationError(f"record is not valid JSON: {exc}") from exc


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, help="repository root to resolve Git-private storage under")
    parser.add_argument("--record", required=True, help="path to a task-run record JSON document, or '-' for stdin")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1

    if not os.path.isdir(args.root):
        print(f"error: --root is not a directory: {args.root}", file=sys.stderr)
        return 1

    try:
        mode = recording_mode(args.root)
    except RecorderEnvironmentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if mode != ENABLED_MODE_VALUE:
        print("skipped: local task-run recording is off (ai-harness.observability.mode != local-summary)")
        return 0

    try:
        data = _load_input(args.record)
    except (RecordValidationError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    errors = validate_record(data)
    if errors:
        for line in errors:
            print(f"error: {line}", file=sys.stderr)
        return 1

    try:
        written_path = write_record(args.root, data)
    except RecorderEnvironmentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(f"recorded: {written_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
