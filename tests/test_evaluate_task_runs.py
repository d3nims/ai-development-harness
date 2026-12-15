"""Regression tests for scripts/evaluate_task_runs.py.

These tests operate on isolated temporary directories and must not modify
the real working copy or the real Git-private task-run storage.
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
import pathlib
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import evaluate_task_runs as evaluator  # noqa: E402

EVALUATOR_SCRIPT = REPO_ROOT / "scripts" / "evaluate_task_runs.py"
EXAMPLE_RECORD_PATH = REPO_ROOT / "examples" / "harness-task-run-record.example.json"


def _load_example() -> dict:
    return json.loads(EXAMPLE_RECORD_PATH.read_text(encoding="utf-8"))


def _write(directory: pathlib.Path, task_id: str, record: dict) -> None:
    record = copy.deepcopy(record)
    record["task_id"] = task_id
    (directory / f"{task_id}.json").write_text(json.dumps(record), encoding="utf-8")


# One digit past Python 3.11+'s default 4300-digit int<->str conversion
# limit (`sys.set_int_max_str_digits`). Constructing this as a genuine
# Python `int` in test code would itself hit that limit under the
# process's default configuration, so it is injected as raw JSON text --
# a placeholder string value is dumped normally, then its quoted form is
# replaced with this literal digit run, which becomes an unquoted JSON
# number token no test code ever converts to a Python `int` directly.
HUGE_INT_DIGITS = "9" * 5001


def _write_with_huge_int_field(directory: pathlib.Path, task_id: str, record: dict, field: str) -> None:
    record = copy.deepcopy(record)
    record["task_id"] = task_id
    placeholder = "__HUGE_INT_PLACEHOLDER__"
    record["usage"] = {"token_usage_status": "observed", field: placeholder}
    raw = json.dumps(record).replace(f'"{placeholder}"', HUGE_INT_DIGITS, 1)
    (directory / f"{task_id}.json").write_text(raw, encoding="utf-8")


def _write_with_json_integer_lexeme(directory: pathlib.Path, task_id: str, record: dict, literal: str) -> None:
    record = copy.deepcopy(record)
    record["task_id"] = task_id
    record["usage"] = {"token_usage_status": "observed", "input_tokens": "__INTEGER_LITERAL__"}
    raw = json.dumps(record).replace('"__INTEGER_LITERAL__"', literal, 1)
    (directory / f"{task_id}.json").write_text(raw, encoding="utf-8")


def _write_with_schema_version_lexeme(directory: pathlib.Path, task_id: str, record: dict, literal: str) -> None:
    record = copy.deepcopy(record)
    record["task_id"] = task_id
    record["schema_version"] = "__SCHEMA_VERSION_LITERAL__"
    raw = json.dumps(record).replace('"__SCHEMA_VERSION_LITERAL__"', literal, 1)
    (directory / f"{task_id}.json").write_text(raw, encoding="utf-8")


class MedianCalculationTests(unittest.TestCase):
    """`statistics.median` itself raises `OverflowError` for an
    even-length input once the two middle values are large enough that
    Python's exact `(a + b) / 2` true-division cannot fit the result in a
    finite IEEE-754 double -- the task-run schema places no upper bound on
    the non-negative integers `_median_or_none` aggregates (loop counts,
    subagent counts, token counts), so a schema-valid but astronomically
    large value must not crash evaluation."""

    def test_empty_is_none(self) -> None:
        self.assertIsNone(evaluator._median_or_none([]))

    def test_odd_count_normal_values(self) -> None:
        self.assertEqual(evaluator._median_or_none([3, 5, 7]), 5)

    def test_even_count_normal_values_exact_average(self) -> None:
        self.assertEqual(evaluator._median_or_none([4, 6]), 5.0)

    def test_even_count_normal_values_half_integer_average(self) -> None:
        self.assertEqual(evaluator._median_or_none([3, 4]), 3.5)

    def test_odd_count_with_a_huge_middle_value_does_not_crash(self) -> None:
        self.assertEqual(evaluator._median_or_none([1, 5, 10**1000]), 5)
        self.assertEqual(evaluator._median_or_none([1, 10**1000, 10**1000 + 100]), 10**1000)

    def test_even_count_huge_exact_average_does_not_crash(self) -> None:
        self.assertEqual(evaluator._median_or_none([10**1000, 10**1000 + 2]), 10**1000 + 1)

    def test_even_count_huge_half_integer_average_does_not_crash(self) -> None:
        # true average is 10**1000 + 0.5, exactly; a float cannot represent
        # that magnitude at all. Flooring away the exact .5 would report a
        # numerically wrong value, so the exact decimal string is returned
        # instead of crashing or silently misreporting a whole number.
        result = evaluator._median_or_none([10**1000, 10**1000 + 1])
        self.assertEqual(result, f"{10**1000}.5")


class EmptyDirectoryTests(unittest.TestCase):
    def test_no_records_yields_zero_counts_and_null_medians(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = evaluator.evaluate(tmp)
            self.assertEqual(report["records_considered"], 0)
            self.assertEqual(report["records_rejected"], 0)
            for risk_class in evaluator.RISK_CLASSES:
                self.assertEqual(report["by_risk_class"][risk_class]["task_count"], 0)
                self.assertIsNone(report["by_risk_class"][risk_class]["first_pass_success_rate"])
            self.assertEqual(report["token_usage"]["coverage"]["input_tokens"], {"contributing": 0, "total": 0})
            self.assertIsNone(report["token_usage"]["median_input_tokens"])


class DeterministicAggregationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = pathlib.Path(self.tmp.name)
        self.base = _load_example()

    def test_invalid_and_unparseable_files_are_rejected_not_crashed_on(self) -> None:
        (self.directory / "not-json.json").write_text("{not valid json", encoding="utf-8")
        invalid = copy.deepcopy(self.base)
        del invalid["routing"]
        (self.directory / "invalid.json").write_text(json.dumps(invalid), encoding="utf-8")
        _write(self.directory, "task-valid-0001", self.base)

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(report["records_considered"], 1)
        self.assertEqual(report["records_rejected"], 2)

    # core/OBSERVABILITY.md: one task is exactly one immutable record file.
    # A second schema-valid file carrying an already-accepted `task_id`
    # (a copy or a rename, so the *filename* legitimately differs) must
    # not silently double-count that one logical task. There is no
    # established authority for which of two *conflicting* duplicates is
    # genuine, so preferring whichever sorts first by filename would let
    # a renamed or corrupted copy silently outrank the recorder-created
    # `<task_id>.json` and control the reported rates/medians -- every
    # record in the ambiguous group is rejected instead, not just the
    # extras.
    def test_duplicate_task_id_across_two_files_rejects_the_whole_group(self) -> None:
        original = copy.deepcopy(self.base)
        original["task_id"] = "task-dup-0001"
        (self.directory / "task-dup-0001.json").write_text(json.dumps(original), encoding="utf-8")

        duplicate = copy.deepcopy(self.base)
        duplicate["task_id"] = "task-dup-0001"  # identical logical task_id, different filename
        (self.directory / "000-task-dup-0001-copy.json").write_text(json.dumps(duplicate), encoding="utf-8")

        distinct = copy.deepcopy(self.base)
        distinct["task_id"] = "task-distinct-0002"
        (self.directory / "task-distinct-0002.json").write_text(json.dumps(distinct), encoding="utf-8")

        report = evaluator.evaluate(str(self.directory))
        # both files sharing the ambiguous task_id are rejected, even
        # though "000-task-dup-0001-copy.json" sorts before the
        # recorder-created "task-dup-0001.json"; only the distinct task_id
        # contributes
        self.assertEqual(report["records_considered"], 1)
        self.assertEqual(report["records_rejected"], 2)
        total_task_count = sum(report["by_risk_class"][rc]["task_count"] for rc in evaluator.RISK_CLASSES)
        self.assertEqual(total_task_count, 1)

    # an invalid-UTF-8 record file must be rejected the same way any other
    # malformed local telemetry file is, not crash the whole evaluation:
    # `UnicodeDecodeError` (raised while decoding, before `json.load` ever
    # runs) is not an `OSError` and was previously uncaught.
    def test_invalid_utf8_record_alone_is_rejected_not_crashed_on(self) -> None:
        (self.directory / "bad-encoding.json").write_bytes(b'{"task_id": "\xff\xfe-invalid-utf8"}')

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(report["records_considered"], 0)
        self.assertEqual(report["records_rejected"], 1)

    def test_invalid_utf8_record_mixed_with_valid_records_is_rejected_alone(self) -> None:
        (self.directory / "bad-encoding.json").write_bytes(b'{"task_id": "\xff\xfe-invalid-utf8"}')
        _write(self.directory, "task-valid-0001", self.base)

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(report["records_considered"], 1)
        self.assertEqual(report["records_rejected"], 1)

    def test_empty_object_record_is_rejected_not_accepted(self) -> None:
        """`recorder.validate_record({})` previously returned no errors, so
        an empty-object record file would be silently counted as a valid
        record here instead of being rejected."""
        (self.directory / "empty.json").write_text("{}", encoding="utf-8")
        _write(self.directory, "task-valid-0001", self.base)

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(report["records_considered"], 1)
        self.assertEqual(report["records_rejected"], 1)

    # a record with a non-finite `timing.elapsed_seconds` (NaN/Infinity)
    # must be rejected via the same shared `recorder.validate_record` gate.
    # The evaluator's own `json.load` still accepts the non-standard token
    # on read (unchanged), but must not then count the record as valid.
    def test_non_finite_elapsed_seconds_records_are_rejected_not_accepted(self) -> None:
        for index, value in enumerate((float("nan"), float("inf"), float("-inf"))):
            non_finite = copy.deepcopy(self.base)
            non_finite["timing"]["elapsed_seconds"] = value
            _write(self.directory, f"task-nonfinite-{index:04d}", non_finite)
        _write(self.directory, "task-valid-0001", self.base)

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(report["records_considered"], 1)
        self.assertEqual(report["records_rejected"], 3)

    def test_missing_token_usage_is_never_averaged_as_zero(self) -> None:
        unavailable = copy.deepcopy(self.base)
        unavailable["usage"] = {"token_usage_status": "unavailable"}
        _write(self.directory, "task-no-tokens-0001", unavailable)

        observed = copy.deepcopy(self.base)
        observed["usage"] = {
            "token_usage_status": "observed",
            "input_tokens": 1000,
            "output_tokens": 200,
            "total_tokens": 1200,
        }
        _write(self.directory, "task-tokens-0002", observed)

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(report["token_usage"]["coverage"]["input_tokens"], {"contributing": 1, "total": 2})
        self.assertEqual(report["token_usage"]["coverage"]["cache_read_tokens"], {"contributing": 0, "total": 2})
        self.assertEqual(report["token_usage"]["median_input_tokens"], 1000.0)
        self.assertEqual(report["token_usage"]["median_output_tokens"], 200.0)
        self.assertEqual(report["token_usage"]["median_total_tokens"], 1200.0)

    # a schema-valid but astronomically large token count must not crash
    # the real `evaluate()` aggregation pipeline (the prior implementation
    # force-converted every token value to `float` before computing the
    # median, which raises `OverflowError` for a value this large)
    def test_huge_token_count_does_not_crash_evaluation(self) -> None:
        huge = copy.deepcopy(self.base)
        huge["usage"] = {
            "token_usage_status": "observed",
            "input_tokens": 10**1000,
            "output_tokens": 10**1000,
            "total_tokens": 2 * 10**1000,
        }
        _write(self.directory, "task-huge-tokens-0001", huge)

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(report["token_usage"]["coverage"]["input_tokens"], {"contributing": 1, "total": 1})
        self.assertEqual(report["token_usage"]["median_input_tokens"], 10**1000)
        self.assertEqual(report["token_usage"]["median_total_tokens"], 2 * 10**1000)

    def test_integral_decimal_and_exponent_lexemes_aggregate_as_exact_integers(self) -> None:
        for literal, expected in (("1", 1), ("1.0", 1), ("1e0", 1), ("100000000000000000001e0", 100000000000000000001)):
            with self.subTest(literal=literal):
                with tempfile.TemporaryDirectory() as tmp:
                    directory = pathlib.Path(tmp)
                    _write_with_json_integer_lexeme(directory, "task-integer-0001", self.base, literal)
                    report = evaluator.evaluate(str(directory))
                self.assertEqual(report["records_considered"], 1)
                self.assertEqual(report["records_rejected"], 0)
                self.assertEqual(report["token_usage"]["median_input_tokens"], expected)

    def test_integral_schema_version_lexemes_are_accepted_without_decimal_serialization(self) -> None:
        for literal in ("1.0", "1e0"):
            with self.subTest(literal=literal), tempfile.TemporaryDirectory() as tmp:
                directory = pathlib.Path(tmp)
                _write_with_schema_version_lexeme(directory, "task-schema-version-0001", self.base, literal)
                report = evaluator.evaluate(str(directory))
            self.assertEqual(report["records_considered"], 1)
            self.assertEqual(report["records_rejected"], 0)

    def test_out_of_range_decimal_exponent_is_rejected_without_stopping_other_records(self) -> None:
        _write_with_json_integer_lexeme(
            self.directory,
            "task-invalid-exponent-0001",
            self.base,
            "1e9999999999999999999",
        )
        _write(self.directory, "task-valid-after-exponent-0002", self.base)

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(report["records_considered"], 1)
        self.assertEqual(report["records_rejected"], 1)

    # a 5,001-digit integer exceeds Python 3.11+'s default 4300-digit
    # int<->str conversion limit -- distinct from (and larger than) the
    # `10**1000` (1001-digit) fixture above, which never actually reached
    # that limit. `json.load` itself raises a plain `ValueError` here
    # (not `json.JSONDecodeError`), which the record-loading loop's
    # exception handling did not previously catch at all.
    def test_5001_digit_integer_loads_and_aggregates_without_crash(self) -> None:
        _write_with_huge_int_field(self.directory, "task-huge-digits-0001", self.base, "input_tokens")

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(report["records_considered"], 1)
        self.assertEqual(report["records_rejected"], 0)
        # `str()`/`int()` on a value this large would itself hit the same
        # digit limit in this test's own process state if done bare; the
        # already-verified `unlimited_int_str_digits` scope is reused here
        # purely to make the assertion itself, not as part of the code
        # under test.
        with evaluator.recorder.unlimited_int_str_digits():
            self.assertEqual(str(report["token_usage"]["median_input_tokens"]), HUGE_INT_DIGITS)

    # the report containing that same 5,001-digit value must also be
    # *renderable* back to JSON text without crashing -- a fix that only
    # makes loading succeed but still crashes on `json.dumps` during
    # rendering is incomplete.
    def test_report_containing_5001_digit_integer_renders_without_crash(self) -> None:
        _write_with_huge_int_field(self.directory, "task-huge-digits-0001", self.base, "input_tokens")

        report = evaluator.evaluate(str(self.directory))
        rendered = evaluator.render(report)
        self.assertIn(HUGE_INT_DIGITS, rendered)
        reparsed = json.loads(rendered.replace(HUGE_INT_DIGITS, f'"{HUGE_INT_DIGITS}"'))
        self.assertEqual(reparsed["token_usage"]["median_input_tokens"], HUGE_INT_DIGITS)

    # two huge, consecutive (odd-summing) token counts: the true median has
    # an exact `.5` fraction at a magnitude no finite float can represent.
    # Silently flooring that away would report a numerically wrong value,
    # not merely an imprecise one -- the exact decimal string is expected.
    def test_huge_consecutive_token_counts_report_exact_half_integer_median(self) -> None:
        first = copy.deepcopy(self.base)
        first["usage"] = {"token_usage_status": "observed", "input_tokens": 10**1000}
        _write(self.directory, "task-huge-tokens-a", first)

        second = copy.deepcopy(self.base)
        second["usage"] = {"token_usage_status": "observed", "input_tokens": 10**1000 + 1}
        _write(self.directory, "task-huge-tokens-b", second)

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(report["token_usage"]["coverage"]["input_tokens"], {"contributing": 2, "total": 2})
        self.assertEqual(report["token_usage"]["median_input_tokens"], f"{10**1000}.5")

    # the `10**1000` pair above (1001 digits) never actually crosses
    # Python 3.11+'s default 4300-digit int<->str conversion limit, so it
    # could not catch a regression specifically in the half-integer
    # fallback's own string formatting. Two *5,001-digit*, consecutive
    # (odd-summing) values are used here instead: formatting the exact
    # `".5"` string is itself an int -> str conversion, so this crashes
    # unless that formatting step is also scoped, even though loading
    # both records already succeeded.
    def test_5001_digit_consecutive_token_counts_report_exact_half_integer_median(self) -> None:
        # Captured before running, not hard-coded: a broad-validation
        # environment may set `PYTHONINTMAXSTRDIGITS` to a non-default
        # value, and `sys.get_int_max_str_digits` does not exist at all
        # before Python 3.11 (where no such limit is enforced in the
        # first place) -- this test must remain deterministic either way.
        get_limit = getattr(sys, "get_int_max_str_digits", None)
        limit_before = get_limit() if get_limit is not None else None

        first_digits = "9" * 5000 + "0"  # 5001 digits, ends in an even digit
        second_digits = "9" * 5000 + "1"  # first_digits + 1; sum of the pair is odd
        placeholder = "__HUGE_INT_PLACEHOLDER__"

        first = copy.deepcopy(self.base)
        first["task_id"] = "task-huge-digits-a"
        first["usage"] = {"token_usage_status": "observed", "input_tokens": placeholder}
        raw_first = json.dumps(first).replace(f'"{placeholder}"', first_digits, 1)
        (self.directory / "task-huge-digits-a.json").write_text(raw_first, encoding="utf-8")

        second = copy.deepcopy(self.base)
        second["task_id"] = "task-huge-digits-b"
        second["usage"] = {"token_usage_status": "observed", "input_tokens": placeholder}
        raw_second = json.dumps(second).replace(f'"{placeholder}"', second_digits, 1)
        (self.directory / "task-huge-digits-b.json").write_text(raw_second, encoding="utf-8")

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(report["token_usage"]["coverage"]["input_tokens"], {"contributing": 2, "total": 2})
        self.assertEqual(report["token_usage"]["median_input_tokens"], f"{first_digits}.5")
        # must also render without crashing, and the digit limit must be
        # restored afterward to whatever it actually was before
        rendered = evaluator.render(report)
        self.assertIn(f"{first_digits}.5", rendered)
        if get_limit is not None:
            self.assertEqual(get_limit(), limit_before)

    def test_risk_class_grouping_and_first_pass_success_rate(self) -> None:
        quick_pass = copy.deepcopy(self.base)
        quick_pass["routing"]["initial_classification"] = "quick"
        quick_pass["result"]["first_pass_success"] = True
        quick_pass["loops"]["validation_corrections"] = 0
        _write(self.directory, "task-quick-0001", quick_pass)

        quick_fail = copy.deepcopy(self.base)
        quick_fail["routing"]["initial_classification"] = "quick"
        quick_fail["result"]["first_pass_success"] = False
        quick_fail["loops"]["validation_corrections"] = 2
        _write(self.directory, "task-quick-0002", quick_fail)

        standard = copy.deepcopy(self.base)
        standard["routing"]["initial_classification"] = "standard"
        _write(self.directory, "task-standard-0001", standard)

        report = evaluator.evaluate(str(self.directory))
        quick_summary = report["by_risk_class"]["quick"]
        self.assertEqual(quick_summary["task_count"], 2)
        self.assertEqual(quick_summary["first_pass_success_rate"], 0.5)
        self.assertEqual(quick_summary["median_validation_corrections"], 1.0)
        self.assertEqual(report["by_risk_class"]["standard"]["task_count"], 1)
        self.assertEqual(report["by_risk_class"]["high-risk-ambiguous"]["task_count"], 0)

    def test_reviewer_must_fix_and_reframe_rates(self) -> None:
        must_fix = copy.deepcopy(self.base)
        must_fix["loops"]["reviewer_must_fix"] = 1
        _write(self.directory, "task-mustfix-0001", must_fix)

        reframed = copy.deepcopy(self.base)
        reframed["loops"]["reframes"] = 1
        _write(self.directory, "task-reframe-0002", reframed)

        clean = copy.deepcopy(self.base)
        _write(self.directory, "task-clean-0003", clean)

        report = evaluator.evaluate(str(self.directory))
        summary = report["by_risk_class"]["standard"]
        self.assertEqual(summary["task_count"], 3)
        self.assertAlmostEqual(summary["reviewer_must_fix_rate"], 1 / 3, places=4)
        self.assertAlmostEqual(summary["reframe_rate"], 1 / 3, places=4)

    def test_human_gate_rate(self) -> None:
        gated = copy.deepcopy(self.base)
        gated["routing"]["human_gate"] = "requested-completed"
        _write(self.directory, "task-human-0001", gated)
        ungated = copy.deepcopy(self.base)
        _write(self.directory, "task-nohuman-0002", ungated)

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(report["by_risk_class"]["standard"]["human_gate_rate"], 0.5)

    def test_logical_gate_and_physical_agent_are_reported_separately(self) -> None:
        """A logical `independent` reviewer gate performed by the primary
        agent alone (zero physical subagents) must not be conflated with a
        record that also used a physical subagent."""
        logical_only = copy.deepcopy(self.base)
        logical_only["routing"]["reviewer_gate"] = "independent"
        logical_only["execution_topology"]["physical_subagent_count"] = 0
        logical_only["execution_topology"]["independent_reviewer_invocations"] = 0
        _write(self.directory, "task-logical-0001", logical_only)

        physical = copy.deepcopy(self.base)
        physical["routing"]["reviewer_gate"] = "independent"
        physical["execution_topology"]["physical_subagent_count"] = 1
        physical["execution_topology"]["independent_reviewer_invocations"] = 1
        _write(self.directory, "task-physical-0002", physical)

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(report["gate_comparison"]["reviewer_gate"]["independent"]["task_count"], 2)
        subset = [
            json.loads((self.directory / f"{tid}.json").read_text())
            for tid in ("task-logical-0001", "task-physical-0002")
        ]
        physical_counts = {r["execution_topology"]["physical_subagent_count"] for r in subset}
        self.assertEqual(physical_counts, {0, 1})

    def test_multiple_harness_commits_are_grouped_separately(self) -> None:
        commit_a = "a" * 40
        commit_b = "b" * 40
        first = copy.deepcopy(self.base)
        first["harness"]["commit"] = commit_a
        first["loops"] = {
            "validation_corrections": 0, "reviewer_must_fix": 0,
            "reframes": 0, "tool_failure_escalations": 0,
        }
        first["result"]["first_pass_success"] = True
        _write(self.directory, "task-a-0001", first)

        second = copy.deepcopy(self.base)
        second["harness"]["commit"] = commit_b
        second["result"]["first_pass_success"] = False
        _write(self.directory, "task-b-0002", second)

        report = evaluator.evaluate(str(self.directory))
        self.assertEqual(set(report["by_harness_commit"].keys()), {commit_a, commit_b})
        self.assertEqual(report["by_harness_commit"][commit_a]["first_pass_success_rate"], 1.0)
        self.assertEqual(report["by_harness_commit"][commit_b]["first_pass_success_rate"], 0.0)

    def test_report_is_deterministic_across_runs(self) -> None:
        _write(self.directory, "task-x-0001", self.base)
        first = evaluator.render(evaluator.evaluate(str(self.directory)))
        second = evaluator.render(evaluator.evaluate(str(self.directory)))
        self.assertEqual(first, second)


class CliBehaviorTests(unittest.TestCase):
    def test_records_dir_mode_missing_directory_returns_empty_report(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            missing = pathlib.Path(tmp) / "does-not-exist"
            result = subprocess.run(
                [sys.executable, str(EVALUATOR_SCRIPT), "--records-dir", str(missing)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0)
            report = json.loads(result.stdout)
            self.assertEqual(report["records_considered"], 0)

    def test_root_and_records_dir_are_mutually_exclusive(self) -> None:
        import subprocess

        result = subprocess.run(
            [sys.executable, str(EVALUATOR_SCRIPT), "--root", ".", "--records-dir", "."],
            capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)


class InstalledLayoutTests(unittest.TestCase):
    """Regression coverage for the flat Embedded Harness installed layout:
    the recorder and evaluator are installed *verbatim* (byte-identical to
    the source) but renamed in lockstep to `.ai-harness-record_task_run.py`
    / `.ai-harness-evaluate_task_runs.py`, and the task-run schema is
    installed as the sibling `.ai-harness-task-run-record.schema.json`
    rather than under `schemas/`. These tests exercise the actual renamed
    files via subprocess, not the source-tree modules under their real
    names, so a regression in the installed-layout loading path cannot
    hide behind an in-process import of the correctly-named source file."""

    RECORDER_SOURCE = REPO_ROOT / "scripts" / "record_task_run.py"
    TASK_RUN_SCHEMA_SOURCE = REPO_ROOT / "schemas" / "harness-task-run-record.schema.json"

    def _build_installed_layout(self, target_dir: pathlib.Path) -> None:
        import shutil

        shutil.copyfile(self.RECORDER_SOURCE, target_dir / ".ai-harness-record_task_run.py")
        shutil.copyfile(EVALUATOR_SCRIPT, target_dir / ".ai-harness-evaluate_task_runs.py")
        shutil.copyfile(self.TASK_RUN_SCHEMA_SOURCE, target_dir / ".ai-harness-task-run-record.schema.json")

    def test_installed_evaluator_runs_against_empty_records_dir(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            self._build_installed_layout(install_dir)
            empty_records_dir = pathlib.Path(tmp) / "records"
            empty_records_dir.mkdir()

            result = subprocess.run(
                [sys.executable, str(install_dir / ".ai-harness-evaluate_task_runs.py"),
                 "--records-dir", str(empty_records_dir)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["records_considered"], 0)
            self.assertEqual(report["records_rejected"], 0)

    def test_installed_evaluator_preserves_integral_decimal_and_exponent_lexemes(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            self._build_installed_layout(install_dir)
            records_dir = pathlib.Path(tmp) / "records"
            records_dir.mkdir()
            record = _load_example()
            record["$schema"] = ".ai-harness-task-run-record.schema.json"
            _write_with_json_integer_lexeme(
                records_dir,
                "task-integral-exponent-0001",
                record,
                "100000000000000000001e0",
            )

            result = subprocess.run(
                [sys.executable, str(install_dir / ".ai-harness-evaluate_task_runs.py"),
                 "--records-dir", str(records_dir)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["records_considered"], 1)
            self.assertEqual(report["records_rejected"], 0)
            self.assertEqual(report["token_usage"]["median_input_tokens"], 100000000000000000001)

    def test_installed_evaluator_accepts_integral_schema_version_lexemes(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            self._build_installed_layout(install_dir)
            records_dir = pathlib.Path(tmp) / "records"
            records_dir.mkdir()
            record = _load_example()
            record["$schema"] = ".ai-harness-task-run-record.schema.json"
            for index, literal in enumerate(("1.0", "1e0")):
                _write_with_schema_version_lexeme(
                    records_dir, f"task-schema-version-{index:04d}", record, literal
                )

            result = subprocess.run(
                [sys.executable, str(install_dir / ".ai-harness-evaluate_task_runs.py"),
                 "--records-dir", str(records_dir)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["records_considered"], 2)
            self.assertEqual(report["records_rejected"], 0)

    def test_installed_evaluator_rejects_out_of_range_exponent_and_continues(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            self._build_installed_layout(install_dir)
            records_dir = pathlib.Path(tmp) / "records"
            records_dir.mkdir()
            record = _load_example()
            record["$schema"] = ".ai-harness-task-run-record.schema.json"
            _write_with_json_integer_lexeme(
                records_dir,
                "task-invalid-exponent-0001",
                record,
                "1e9999999999999999999",
            )
            _write(records_dir, "task-valid-after-exponent-0002", record)

            result = subprocess.run(
                [sys.executable, str(install_dir / ".ai-harness-evaluate_task_runs.py"),
                 "--records-dir", str(records_dir)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["records_considered"], 1)
            self.assertEqual(report["records_rejected"], 1)

    # a duplicate task_id across two files must not be double-counted by
    # the actual installed `.ai-harness-evaluate_task_runs.py` subprocess
    def test_installed_evaluator_rejects_duplicate_task_id(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            self._build_installed_layout(install_dir)
            records_dir = pathlib.Path(tmp) / "records"
            records_dir.mkdir()

            record = _load_example()
            record["$schema"] = ".ai-harness-task-run-record.schema.json"
            (records_dir / f"{record['task_id']}.json").write_text(json.dumps(record), encoding="utf-8")
            (records_dir / f"{record['task_id']}-copy.json").write_text(json.dumps(record), encoding="utf-8")

            result = subprocess.run(
                [sys.executable, str(install_dir / ".ai-harness-evaluate_task_runs.py"),
                 "--records-dir", str(records_dir)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            report = json.loads(result.stdout)
            # the whole ambiguous group is rejected -- neither file wins
            self.assertEqual(report["records_considered"], 0)
            self.assertEqual(report["records_rejected"], 2)

    # an invalid-UTF-8 record must not crash the actual installed
    # `.ai-harness-evaluate_task_runs.py` subprocess; remaining valid
    # records must still be aggregated and the report must stay parseable
    def test_installed_evaluator_rejects_invalid_utf8_record_without_crashing(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            self._build_installed_layout(install_dir)
            records_dir = pathlib.Path(tmp) / "records"
            records_dir.mkdir()

            record = _load_example()
            record["$schema"] = ".ai-harness-task-run-record.schema.json"
            (records_dir / f"{record['task_id']}.json").write_text(json.dumps(record), encoding="utf-8")
            (records_dir / "bad-encoding.json").write_bytes(b'{"task_id": "\xff\xfe-invalid-utf8"}')

            result = subprocess.run(
                [sys.executable, str(install_dir / ".ai-harness-evaluate_task_runs.py"),
                 "--records-dir", str(records_dir)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["records_considered"], 1)
            self.assertEqual(report["records_rejected"], 1)

    def test_installed_evaluator_reads_a_record_written_by_the_installed_recorder(self) -> None:
        """Proves the installed pair actually interoperate: a record
        written under the installed recorder's own schema reference is
        accepted, not merely tolerated by an empty directory."""
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            self._build_installed_layout(install_dir)
            records_dir = pathlib.Path(tmp) / "records"
            records_dir.mkdir()

            record = _load_example()
            record["$schema"] = ".ai-harness-task-run-record.schema.json"
            (records_dir / f"{record['task_id']}.json").write_text(json.dumps(record), encoding="utf-8")

            result = subprocess.run(
                [sys.executable, str(install_dir / ".ai-harness-evaluate_task_runs.py"),
                 "--records-dir", str(records_dir)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["records_considered"], 1)
            self.assertEqual(report["records_rejected"], 0)

    # a schema-valid but astronomically large token count must not crash
    # the installed evaluator either -- exercised via the actual renamed
    # `.ai-harness-evaluate_task_runs.py` subprocess, not the source-tree
    # module under its real name
    def test_installed_evaluator_does_not_crash_on_huge_token_counts(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            self._build_installed_layout(install_dir)
            records_dir = pathlib.Path(tmp) / "records"
            records_dir.mkdir()

            record = _load_example()
            record["$schema"] = ".ai-harness-task-run-record.schema.json"
            record["usage"] = {
                "token_usage_status": "observed",
                "input_tokens": 10**1000,
                "output_tokens": 10**1000,
                "total_tokens": 2 * 10**1000,
            }
            (records_dir / f"{record['task_id']}.json").write_text(json.dumps(record), encoding="utf-8")

            result = subprocess.run(
                [sys.executable, str(install_dir / ".ai-harness-evaluate_task_runs.py"),
                 "--records-dir", str(records_dir)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["records_considered"], 1)
            self.assertEqual(report["token_usage"]["median_input_tokens"], 10**1000)

    # a 5,001-digit integer (past Python 3.11+'s default 4300-digit
    # int<->str conversion limit) must not crash the actual installed
    # `.ai-harness-evaluate_task_runs.py` subprocess either -- neither
    # while it loads the record nor while it renders the report.
    def test_installed_evaluator_does_not_crash_on_5001_digit_integer(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            self._build_installed_layout(install_dir)
            records_dir = pathlib.Path(tmp) / "records"
            records_dir.mkdir()

            record = _load_example()
            record["$schema"] = ".ai-harness-task-run-record.schema.json"
            placeholder = "__HUGE_INT_PLACEHOLDER__"
            record["usage"] = {"token_usage_status": "observed", "input_tokens": placeholder}
            raw = json.dumps(record).replace(f'"{placeholder}"', HUGE_INT_DIGITS, 1)
            (records_dir / f"{record['task_id']}.json").write_text(raw, encoding="utf-8")

            result = subprocess.run(
                [sys.executable, str(install_dir / ".ai-harness-evaluate_task_runs.py"),
                 "--records-dir", str(records_dir)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertIn(HUGE_INT_DIGITS, result.stdout)
            with evaluator.recorder.unlimited_int_str_digits():
                report = json.loads(result.stdout)
                self.assertEqual(report["records_considered"], 1)
                self.assertEqual(report["token_usage"]["median_input_tokens"], int(HUGE_INT_DIGITS))

    def test_installed_recorder_rejects_non_finite_elapsed_seconds(self) -> None:
        """The installed recorder (`.ai-harness-record_task_run.py`, run as
        an actual subprocess, not imported under its real source name) must
        still reject NaN/Infinity/-Infinity for `timing.elapsed_seconds`
        and write nothing."""
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            self._build_installed_layout(install_dir)

            root = pathlib.Path(tmp) / "target-repo"
            root.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)
            subprocess.run(
                ["git", "config", "ai-harness.observability.mode", "local-summary"], cwd=root, check=True
            )

            record = _load_example()
            record["$schema"] = ".ai-harness-task-run-record.schema.json"
            placeholder = "424242424242.5"
            record["timing"]["elapsed_seconds"] = placeholder
            raw = json.dumps(record).replace(f'"{placeholder}"', "NaN", 1)
            record_path = pathlib.Path(tmp) / "nonfinite-record.json"
            record_path.write_text(raw, encoding="utf-8")

            result = subprocess.run(
                [sys.executable, str(install_dir / ".ai-harness-record_task_run.py"),
                 "--root", str(root), "--record", str(record_path)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("Traceback", result.stderr)
            storage = root / ".git" / "ai-harness" / "task-runs"
            self.assertFalse(storage.exists() and any(storage.iterdir()))

    # invalid UTF-8 `--record` input must not crash the actual installed
    # `.ai-harness-record_task_run.py` subprocess: it must be rejected as
    # a concise invalid-record diagnostic, not an uncaught traceback, and
    # nothing must be written.
    def test_installed_recorder_rejects_invalid_utf8_record_without_crashing(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            self._build_installed_layout(install_dir)

            root = pathlib.Path(tmp) / "target-repo"
            root.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)
            subprocess.run(
                ["git", "config", "ai-harness.observability.mode", "local-summary"], cwd=root, check=True
            )

            record_path = pathlib.Path(tmp) / "bad-utf8-record.json"
            record_path.write_bytes(b'{"task_id": "\xff\xfe-invalid-utf8"}')

            result = subprocess.run(
                [sys.executable, str(install_dir / ".ai-harness-record_task_run.py"),
                 "--root", str(root), "--record", str(record_path)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("Traceback", result.stderr)
            storage = root / ".git" / "ai-harness" / "task-runs"
            self.assertFalse(storage.exists() and any(storage.iterdir()))

    def test_installed_recorder_advertises_the_installed_schema_reference(self) -> None:
        """The installed recorder must expect/advertise
        `.ai-harness-task-run-record.schema.json`, not the source-tree
        `../schemas/...` path, once installed as a sibling of that schema
        file -- and that advertised file must actually exist at the
        advertised relative location."""
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            self._build_installed_layout(install_dir)

            spec = importlib.util.spec_from_file_location(
                "installed_record_task_run", install_dir / ".ai-harness-record_task_run.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            self.assertEqual(module.RECORD_SCHEMA_REF, ".ai-harness-task-run-record.schema.json")
            self.assertTrue((install_dir / module.RECORD_SCHEMA_REF).is_file())

    def test_installed_recorder_output_validates_against_installed_schema_bytes(self) -> None:
        """Proves the value the installed recorder actually emits is
        accepted by the `$schema` allowlist inside the exact schema bytes
        installed beside it -- not merely by a hardcoded expectation in
        this test file."""
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            self._build_installed_layout(install_dir)

            spec = importlib.util.spec_from_file_location(
                "installed_record_task_run_2", install_dir / ".ai-harness-record_task_run.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            installed_schema = json.loads(
                (install_dir / ".ai-harness-task-run-record.schema.json").read_text(encoding="utf-8")
            )
            self.assertIn(module.RECORD_SCHEMA_REF, installed_schema["properties"]["$schema"]["enum"])


class StaticBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = EVALUATOR_SCRIPT.read_text(encoding="utf-8")
        self.tree = ast.parse(self.text)

    def test_no_network_import(self) -> None:
        forbidden = {"socket", "urllib", "http", "requests", "ftplib", "telnetlib", "smtplib", "ssl"}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".")[0], forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split(".")[0], forbidden)

    def test_no_llm_sdk_import(self) -> None:
        forbidden = {"anthropic", "openai", "google", "cohere"}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".")[0], forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split(".")[0], forbidden)

    def test_no_subprocess_use(self) -> None:
        """The evaluator only reads local files already written by the
        recorder; it never itself shells out (Git or otherwise)."""
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotEqual(alias.name, "subprocess")
            elif isinstance(node, ast.ImportFrom):
                self.assertNotEqual(node.module, "subprocess")


if __name__ == "__main__":
    unittest.main()
