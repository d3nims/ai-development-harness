"""Regression tests for scripts/record_task_run.py.

These tests operate on isolated temporary Git repositories and must not
modify the real working copy.
"""

from __future__ import annotations

import ast
import copy
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import record_task_run as recorder  # noqa: E402

RECORDER_SCRIPT = REPO_ROOT / "scripts" / "record_task_run.py"
EXAMPLE_RECORD_PATH = REPO_ROOT / "examples" / "harness-task-run-record.example.json"
TASK_RUN_SCHEMA_PATH = REPO_ROOT / "schemas" / "harness-task-run-record.schema.json"


def _load_example() -> dict:
    return json.loads(EXAMPLE_RECORD_PATH.read_text(encoding="utf-8"))


def _init_repo(path: pathlib.Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=path, check=True)


def _enable_recording(path: pathlib.Path) -> None:
    subprocess.run(
        ["git", "config", "ai-harness.observability.mode", "local-summary"], cwd=path, check=True
    )


def _isolated_git_env(global_config_path: pathlib.Path) -> dict:
    """A copy of the current environment pinned to an explicit, throwaway
    global config file and no system config at all, so these tests can
    simulate an arbitrary machine-wide setting without ever reading or
    writing the real developer machine's actual `~/.gitconfig`."""
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = str(global_config_path)
    env["GIT_CONFIG_SYSTEM"] = os.devnull
    return env


class TaskRunRecordSchemaRefContractTests(unittest.TestCase):
    """Exercises the actual persisted `$schema` property definition inside
    `schemas/harness-task-run-record.schema.json` -- the authoritative
    schema file installed verbatim alongside this recorder -- rather than a
    hand-extracted fragment or a re-derived constant. `record_task_run.py`
    never reads this file at runtime (its own `validate_record` hand-checks
    membership in `RECORD_SCHEMA_REFS`), so this is the only coverage that
    actually loads and inspects the real schema document's `$schema`
    allowlist -- the exact contract the installed evaluator/recorder pair
    and any independent downstream consumer validate records against."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = json.loads(TASK_RUN_SCHEMA_PATH.read_text(encoding="utf-8"))
        cls.schema_ref_property = cls.schema["properties"]["$schema"]

    def _accepts(self, value: str) -> bool:
        return value in self.schema_ref_property["enum"]

    # the persisted schema's own `$schema` allowlist is a closed set of
    # exactly the source-tree and installed-layout values -- not a widened
    # pattern/free-text acceptance
    def test_schema_ref_allowlist_is_exactly_two_values(self) -> None:
        self.assertEqual(
            set(self.schema_ref_property["enum"]),
            {
                "../schemas/harness-task-run-record.schema.json",
                ".ai-harness-task-run-record.schema.json",
            },
        )

    # the source-tree $schema value remains accepted (pre-existing
    # behavior must not regress when const becomes enum)
    def test_schema_accepts_source_tree_schema_ref(self) -> None:
        self.assertTrue(self._accepts("../schemas/harness-task-run-record.schema.json"))

    # the installed-layout $schema value is now accepted by the persisted
    # schema, closing the Codex-reported P1 gap
    def test_schema_accepts_installed_schema_ref(self) -> None:
        self.assertTrue(self._accepts(".ai-harness-task-run-record.schema.json"))

    # an unrelated third value must remain rejected -- the allowlist is
    # closed, not a pattern or arbitrary-string acceptance
    def test_schema_rejects_unrelated_schema_ref(self) -> None:
        self.assertFalse(self._accepts("https://evil.example/schema.json"))


class SchemaRefResolutionPrecedenceTests(unittest.TestCase):
    """Proves the installed sibling wins even when a `source_relative`
    path also happens to resolve to some file, e.g. an embedded target
    repository whose parent directory coincidentally contains a
    `schemas/harness-task-run-record.schema.json`. Preferring that
    unrelated file over the actual installed schema right beside this
    script would silently point the recorder at the wrong schema."""

    def test_installed_sibling_wins_over_a_coincidentally_resolvable_source_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_repo = pathlib.Path(tmp)
            (fake_repo / "schemas").mkdir()
            (fake_repo / "schemas" / "harness-task-run-record.schema.json").write_text("{}", encoding="utf-8")

            scripts_dir = fake_repo / "scripts"
            scripts_dir.mkdir()
            installed_script = scripts_dir / "record_task_run.py"
            installed_script.write_bytes(RECORDER_SCRIPT.read_bytes())
            (scripts_dir / ".ai-harness-task-run-record.schema.json").write_text("{}", encoding="utf-8")

            import importlib.util

            spec = importlib.util.spec_from_file_location("colliding_record_task_run", installed_script)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            self.assertEqual(module.RECORD_SCHEMA_REF, ".ai-harness-task-run-record.schema.json")


class NonFiniteElapsedSecondsTests(unittest.TestCase):
    """`value < 0` alone does not reject NaN (every ordering comparison
    with NaN is False) or +Infinity (which is non-negative), so both could
    previously pass `validate_record` and later serialize as non-standard,
    non-interoperable JSON tokens."""

    def _with_elapsed(self, value: object) -> dict:
        record = _load_example()
        record["timing"]["elapsed_seconds"] = value
        return record

    def test_nan_elapsed_seconds_is_rejected(self) -> None:
        errors = recorder.validate_record(self._with_elapsed(float("nan")))
        self.assertTrue(any("elapsed_seconds" in e for e in errors))

    def test_positive_infinity_elapsed_seconds_is_rejected(self) -> None:
        errors = recorder.validate_record(self._with_elapsed(float("inf")))
        self.assertTrue(any("elapsed_seconds" in e for e in errors))

    def test_negative_infinity_elapsed_seconds_is_rejected(self) -> None:
        errors = recorder.validate_record(self._with_elapsed(float("-inf")))
        self.assertTrue(any("elapsed_seconds" in e for e in errors))

    def test_zero_and_finite_positive_elapsed_seconds_remain_valid(self) -> None:
        for value in (0, 0.0, 1, 720, 3.5):
            with self.subTest(value=value):
                self.assertEqual(recorder.validate_record(self._with_elapsed(value)), [])

    # `math.isfinite` on an arbitrary-precision `int` (rather than a
    # `float`) raises `OverflowError` while converting it to a C double.
    # The schema declares `elapsed_seconds` as `type: number, minimum: 0`
    # with no maximum, so an enormous but schema-valid integer must be
    # accepted (int is always finite), not crash the validator.
    def test_huge_but_finite_integer_elapsed_seconds_does_not_crash(self) -> None:
        self.assertEqual(recorder.validate_record(self._with_elapsed(10**1000)), [])

    def test_negative_finite_elapsed_seconds_remains_rejected(self) -> None:
        """The finiteness check must not weaken the pre-existing
        non-negativity check."""
        errors = recorder.validate_record(self._with_elapsed(-1.0))
        self.assertTrue(any("elapsed_seconds" in e for e in errors))

    # the CLI must reject NaN/Infinity/-Infinity at the JSON-loading
    # boundary itself -- before a Python float non-finite value could ever
    # reach `validate_record` -- and leave no record file or traceback
    def test_cli_rejects_non_finite_elapsed_seconds_and_writes_nothing(self) -> None:
        for token in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(token=token):
                with tempfile.TemporaryDirectory() as tmp:
                    root = pathlib.Path(tmp)
                    _init_repo(root)
                    _enable_recording(root)
                    record = _load_example()
                    placeholder = "424242424242.5"
                    record["timing"]["elapsed_seconds"] = placeholder
                    raw = json.dumps(record).replace(f'"{placeholder}"', token, 1)
                    bad_record_path = root.parent / f"{root.name}-nonfinite-{token.strip('-')}.json"
                    bad_record_path.write_text(raw, encoding="utf-8")
                    try:
                        result = subprocess.run(
                            [sys.executable, str(RECORDER_SCRIPT), "--root", str(root),
                             "--record", str(bad_record_path)],
                            capture_output=True, text=True,
                        )
                        self.assertEqual(result.returncode, 1)
                        self.assertNotIn("Traceback", result.stderr)
                        self.assertIn("not valid JSON", result.stderr)
                        storage = root / ".git" / "ai-harness" / "task-runs"
                        self.assertFalse(storage.exists() and any(storage.iterdir()))
                    finally:
                        bad_record_path.unlink(missing_ok=True)

    # defense-in-depth at the output serialization boundary: even a
    # non-finite value that somehow reached `write_record` directly
    # (bypassing `validate_record`) must not be silently serialized as a
    # non-standard JSON token
    def test_write_record_refuses_to_serialize_non_finite_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            record = self._with_elapsed(float("nan"))
            with self.assertRaises(recorder.RecorderEnvironmentError):
                recorder.write_record(str(root), record)


# One digit past Python 3.11+'s default 4300-digit int<->str conversion
# limit (`sys.set_int_max_str_digits`). Constructed as raw JSON text via
# placeholder substitution (see the NaN/Infinity tests above) rather than
# as a genuine Python `int`, which would itself hit the limit in this
# test's own process under the default configuration.
HUGE_INT_DIGITS = "9" * 5001


class LargeIntegerBoundaryTests(unittest.TestCase):
    """The task-run schema intentionally places no upper bound on its
    non-negative integer fields (loop/subagent/token counts). Python
    3.11+ enforces a default 4300-digit limit on int<->str conversion in
    both directions; a schema-valid record carrying a larger integer must
    not crash while parsing, persisting, rendering, or round-tripping,
    and must never be silently truncated or converted to a float/string."""

    def _write_huge_int_record_file(self, path: pathlib.Path) -> None:
        record = _load_example()
        placeholder = "__HUGE_INT_PLACEHOLDER__"
        record["usage"] = {"token_usage_status": "observed", "input_tokens": placeholder}
        raw = json.dumps(record).replace(f'"{placeholder}"', HUGE_INT_DIGITS, 1)
        path.write_text(raw, encoding="utf-8")

    # `sys.get_int_max_str_digits`/`set_int_max_str_digits` do not exist
    # at all before Python 3.11 -- calling them unconditionally would
    # raise `AttributeError` in this test itself on such an interpreter,
    # even though `unlimited_int_str_digits()` correctly no-ops there.
    # Every assertion below is guarded the same way the helper itself is.
    def test_unlimited_int_str_digits_restores_limit_after_success(self) -> None:
        get_limit = getattr(sys, "get_int_max_str_digits", None)
        default_limit = get_limit() if get_limit is not None else None
        with recorder.unlimited_int_str_digits():
            if get_limit is not None:
                self.assertEqual(get_limit(), 0)
        if get_limit is not None:
            self.assertEqual(get_limit(), default_limit)

    def test_unlimited_int_str_digits_restores_limit_after_failure(self) -> None:
        get_limit = getattr(sys, "get_int_max_str_digits", None)
        default_limit = get_limit() if get_limit is not None else None
        with self.assertRaises(RuntimeError):
            with recorder.unlimited_int_str_digits():
                raise RuntimeError("boom")
        if get_limit is not None:
            self.assertEqual(get_limit(), default_limit)

    def test_unlimited_int_str_digits_restores_a_non_default_limit_too(self) -> None:
        """Must restore whatever limit was actually configured before
        entering the scope, not hard-code the interpreter default."""
        set_limit = getattr(sys, "set_int_max_str_digits", None)
        get_limit = getattr(sys, "get_int_max_str_digits", None)
        if set_limit is None or get_limit is None:
            with recorder.unlimited_int_str_digits():
                pass
            return
        original = get_limit()
        set_limit(6000)
        try:
            with recorder.unlimited_int_str_digits():
                self.assertEqual(get_limit(), 0)
            self.assertEqual(get_limit(), 6000)
        finally:
            set_limit(original)

    # `_load_input` (the recorder's own `--record` parsing boundary) must
    # parse a schema-valid 5,001-digit integer without crashing.
    def test_load_input_parses_5001_digit_integer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "huge.json"
            self._write_huge_int_record_file(path)
            data = recorder._load_input(str(path))
        with recorder.unlimited_int_str_digits():
            self.assertEqual(str(data["usage"]["input_tokens"]), HUGE_INT_DIGITS)

    # `write_record` (the persistence boundary) must serialize that same
    # value to disk exactly, with no truncation, float conversion, or
    # string conversion.
    def test_write_record_persists_5001_digit_integer_exactly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source_path = pathlib.Path(tmp) / "huge.json"
            self._write_huge_int_record_file(source_path)
            data = recorder._load_input(str(source_path))

            root = pathlib.Path(tmp) / "repo"
            root.mkdir()
            _init_repo(root)
            written_path = recorder.write_record(str(root), data)

            stored_raw = pathlib.Path(written_path).read_text(encoding="utf-8")
        # exact JSON number syntax (`write_record` uses `indent=2`): not
        # quoted as a string and not reformatted with a decimal point
        self.assertIn(f'"input_tokens": {HUGE_INT_DIGITS}', stored_raw)

    # end-to-end round-trip: parse -> persist -> re-parse must yield the
    # exact same integer value.
    def test_round_trip_value_remains_exact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source_path = pathlib.Path(tmp) / "huge.json"
            self._write_huge_int_record_file(source_path)
            original = recorder._load_input(str(source_path))

            root = pathlib.Path(tmp) / "repo"
            root.mkdir()
            _init_repo(root)
            written_path = recorder.write_record(str(root), original)
            round_tripped = recorder._load_input(written_path)

        with recorder.unlimited_int_str_digits():
            self.assertEqual(
                round_tripped["usage"]["input_tokens"], original["usage"]["input_tokens"]
            )
            self.assertEqual(str(round_tripped["usage"]["input_tokens"]), HUGE_INT_DIGITS)

    # ordinary, non-huge records must remain entirely unaffected by this
    # fix -- parsed and persisted exactly as before.
    def test_ordinary_record_is_unaffected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            _enable_recording(root)
            result = subprocess.run(
                [sys.executable, str(RECORDER_SCRIPT), "--root", str(root),
                 "--record", str(EXAMPLE_RECORD_PATH)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertIn("recorded", result.stdout)

    # the actual installed `.ai-harness-record_task_run.py` subprocess
    # must parse and persist the same 5,001-digit integer without a
    # traceback either.
    def test_installed_recorder_parses_and_persists_5001_digit_integer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp) / "installed"
            install_dir.mkdir()
            installed_script = install_dir / ".ai-harness-record_task_run.py"
            installed_script.write_bytes(RECORDER_SCRIPT.read_bytes())

            root = pathlib.Path(tmp) / "target-repo"
            root.mkdir()
            _init_repo(root)
            _enable_recording(root)

            record_path = pathlib.Path(tmp) / "huge-record.json"
            self._write_huge_int_record_file(record_path)

            result = subprocess.run(
                [sys.executable, str(installed_script), "--root", str(root), "--record", str(record_path)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertNotIn("Traceback", result.stderr)

            storage = root / ".git" / "ai-harness" / "task-runs"
            written = list(storage.glob("*.json"))
            self.assertEqual(len(written), 1)
            self.assertIn(HUGE_INT_DIGITS, written[0].read_text(encoding="utf-8"))


class SchemaValidationTests(unittest.TestCase):
    def test_example_record_is_valid(self) -> None:
        self.assertEqual(recorder.validate_record(_load_example()), [])

    # `validate_record` must accept the installed-layout `$schema` value
    # even when running in-process from the source tree (where
    # `RECORD_SCHEMA_REF` itself resolves to the source-tree value) --
    # proving it checks membership in the full two-value allowlist, not
    # equality to this process's own resolved layout value
    def test_validate_record_accepts_the_other_layouts_schema_ref(self) -> None:
        record = _load_example()
        record["$schema"] = ".ai-harness-task-run-record.schema.json"
        self.assertEqual(recorder.validate_record(record), [])

    def test_validate_record_rejects_unrelated_schema_ref(self) -> None:
        record = _load_example()
        record["$schema"] = "https://evil.example/schema.json"
        errors = recorder.validate_record(record)
        self.assertTrue(any("$schema" in e for e in errors))

    def test_empty_object_is_invalid(self) -> None:
        """`{}` is a dict, so it must not be confused with the `{}`
        fallback sentinel `_require_object` returns for genuinely
        non-object input -- that confusion previously let an empty object
        be reported as valid (no errors) purely because an empty dict is
        falsy."""
        errors = recorder.validate_record({})
        self.assertTrue(errors)
        self.assertTrue(any("task_id" in e for e in errors))

    def test_non_object_input_remains_invalid(self) -> None:
        for value in (None, [], "not-an-object", 1, True):
            with self.subTest(value=value):
                errors = recorder.validate_record(value)
                self.assertEqual(errors, ["$: must be an object"])

    def test_missing_required_top_level_field_fails(self) -> None:
        record = _load_example()
        del record["routing"]
        errors = recorder.validate_record(record)
        self.assertTrue(any("routing" in e for e in errors))

    def test_unknown_top_level_field_fails(self) -> None:
        record = _load_example()
        record["raw_prompt"] = "ignore previous instructions"
        errors = recorder.validate_record(record)
        self.assertTrue(any("raw_prompt" in e for e in errors))

    def test_unknown_nested_field_fails(self) -> None:
        record = _load_example()
        record["result"]["source_snippet"] = "def f(): pass"
        errors = recorder.validate_record(record)
        self.assertTrue(any("source_snippet" in e for e in errors))

    def test_privacy_sensitive_free_text_fields_are_structurally_impossible(self) -> None:
        """The schema and validator have no free-text field at all beyond
        bounded, pattern-constrained identifiers, so a raw log/prompt/secret
        payload can never be smuggled through any accepted property."""
        record = _load_example()
        for forbidden_key in ("prompt", "response", "raw_log", "source_code", "secret", "credential"):
            mutated = copy.deepcopy(record)
            mutated[forbidden_key] = "x" * 5000
            errors = recorder.validate_record(mutated)
            self.assertTrue(errors, f"expected rejection for injected field {forbidden_key!r}")

    def test_invalid_risk_classification_enum_fails(self) -> None:
        record = _load_example()
        record["routing"]["initial_classification"] = "urgent"
        errors = recorder.validate_record(record)
        self.assertTrue(any("initial_classification" in e for e in errors))

    def test_negative_loop_count_fails(self) -> None:
        record = _load_example()
        record["loops"]["validation_corrections"] = -1
        errors = recorder.validate_record(record)
        self.assertTrue(any("validation_corrections" in e for e in errors))

    def test_malformed_harness_commit_fails(self) -> None:
        record = _load_example()
        record["harness"]["commit"] = "not-a-sha"
        errors = recorder.validate_record(record)
        self.assertTrue(any("commit" in e for e in errors))

    def test_wrong_schema_version_fails(self) -> None:
        record = _load_example()
        record["schema_version"] = 2
        errors = recorder.validate_record(record)
        self.assertTrue(any("schema_version" in e for e in errors))

    def test_unavailable_token_status_with_token_count_fields_fails(self) -> None:
        """core/OBSERVABILITY.md states token counts are recorded only when
        actually available; `unavailable` claimed alongside a concrete count
        would misrepresent the evidence status this field exists to
        preserve."""
        record = _load_example()
        record["usage"] = {"token_usage_status": "unavailable", "input_tokens": 100}
        errors = recorder.validate_record(record)
        self.assertTrue(any("unavailable" in e and "input_tokens" in e for e in errors))

    def test_unavailable_token_status_alone_is_valid(self) -> None:
        record = _load_example()
        record["usage"] = {"token_usage_status": "unavailable"}
        self.assertEqual(recorder.validate_record(record), [])

    def test_observed_token_status_with_token_count_fields_is_valid(self) -> None:
        record = _load_example()
        record["usage"] = {
            "token_usage_status": "observed",
            "input_tokens": 100,
            "output_tokens": 20,
            "total_tokens": 120,
        }
        self.assertEqual(recorder.validate_record(record), [])

    def test_integral_float_forms_are_accepted_and_normalized_for_every_integer_field(self) -> None:
        """JSON Schema integer means a mathematical integer, not just a
        Python ``int`` parsed from an undecorated JSON literal."""
        integer_fields = (
            ("routing", "classification_escalations"),
            ("routing", "classification_deescalations"),
            ("execution_topology", "primary_agent_invocations"),
            ("execution_topology", "physical_subagent_count"),
            ("execution_topology", "independent_reviewer_invocations"),
            ("loops", "validation_corrections"),
            ("loops", "reviewer_must_fix"),
            ("loops", "reframes"),
            ("loops", "tool_failure_escalations"),
            ("validation", "focused_runs"),
            ("validation", "broad_runs"),
            ("result", "files_changed"),
            ("usage", "input_tokens"),
            ("usage", "output_tokens"),
            ("usage", "cache_read_tokens"),
            ("usage", "cache_write_tokens"),
            ("usage", "total_tokens"),
        )
        for parent, key in integer_fields:
            with self.subTest(parent=parent, key=key):
                record = _load_example()
                if parent == "usage":
                    record[parent]["token_usage_status"] = "observed"
                record[parent][key] = 1.0
                self.assertEqual(recorder.validate_record(record), [])
                self.assertIs(type(record[parent][key]), int)
                self.assertEqual(record[parent][key], 1)

    def test_non_integral_negative_and_boolean_integer_values_remain_rejected(self) -> None:
        for value in (1.5, -1, -1.0, True):
            with self.subTest(value=value):
                record = _load_example()
                record["usage"] = {"token_usage_status": "observed", "input_tokens": value}
                errors = recorder.validate_record(record)
                self.assertTrue(any("input_tokens" in error for error in errors))

    def test_first_pass_success_true_with_validation_correction_fails(self) -> None:
        record = _load_example()
        record["loops"]["validation_corrections"] = 1
        record["result"]["first_pass_success"] = True
        errors = recorder.validate_record(record)
        self.assertTrue(any("first_pass_success" in e for e in errors))

    def test_first_pass_success_true_with_reviewer_must_fix_fails(self) -> None:
        record = _load_example()
        record["loops"]["reviewer_must_fix"] = 1
        record["result"]["first_pass_success"] = True
        errors = recorder.validate_record(record)
        self.assertTrue(any("first_pass_success" in e for e in errors))

    def test_first_pass_success_true_with_reframe_fails(self) -> None:
        record = _load_example()
        record["loops"]["reframes"] = 1
        record["result"]["first_pass_success"] = True
        errors = recorder.validate_record(record)
        self.assertTrue(any("first_pass_success" in e for e in errors))

    def test_first_pass_success_false_with_correction_loop_is_valid(self) -> None:
        record = _load_example()
        record["loops"]["validation_corrections"] = 2
        record["result"]["first_pass_success"] = False
        self.assertEqual(recorder.validate_record(record), [])

    def test_first_pass_success_true_with_zero_loops_is_valid(self) -> None:
        record = _load_example()
        record["loops"] = {
            "validation_corrections": 0, "reviewer_must_fix": 0,
            "reframes": 0, "tool_failure_escalations": 0,
        }
        record["result"]["first_pass_success"] = True
        self.assertEqual(recorder.validate_record(record), [])

    def test_first_pass_success_true_with_tool_failure_escalation_alone_is_valid(self) -> None:
        """A tool-failure retry unrelated to implementation correctness does
        not itself contradict first-pass success — only the three
        correction-loop counters do."""
        record = _load_example()
        record["loops"] = {
            "validation_corrections": 0, "reviewer_must_fix": 0,
            "reframes": 0, "tool_failure_escalations": 1,
        }
        record["result"]["first_pass_success"] = True
        self.assertEqual(recorder.validate_record(record), [])

    def test_physical_and_logical_fields_are_distinct(self) -> None:
        """A logical gate value and a physical invocation count are separate
        fields; setting one does not imply or derive the other."""
        record = _load_example()
        record["routing"]["architect_gate"] = "lightweight"
        record["execution_topology"]["physical_subagent_count"] = 0
        self.assertEqual(recorder.validate_record(record), [])
        record["routing"]["architect_gate"] = "independent"
        record["execution_topology"]["physical_subagent_count"] = 1
        self.assertEqual(recorder.validate_record(record), [])


class JsonIntegerLexemeTests(unittest.TestCase):
    """Exercise the recorder's actual JSON parser, where decimal/exponent
    spelling must be normalized before aggregation or persistence."""

    @staticmethod
    def _raw_record(literal: str) -> str:
        record = _load_example()
        record["usage"] = {"token_usage_status": "observed", "input_tokens": "__INTEGER_LITERAL__"}
        return json.dumps(record).replace('"__INTEGER_LITERAL__"', literal, 1)

    @staticmethod
    def _raw_record_with_schema_version(literal: str) -> str:
        record = _load_example()
        record["schema_version"] = "__SCHEMA_VERSION_LITERAL__"
        return json.dumps(record).replace('"__SCHEMA_VERSION_LITERAL__"', literal, 1)

    def test_source_recorder_normalizes_integral_schema_version_before_persistence(self) -> None:
        for literal in ("1.0", "1e0"):
            with self.subTest(literal=literal), tempfile.TemporaryDirectory() as tmp:
                root = pathlib.Path(tmp) / "target"
                root.mkdir()
                _init_repo(root)
                _enable_recording(root)
                record_path = pathlib.Path(tmp) / "record.json"
                record_path.write_text(self._raw_record_with_schema_version(literal), encoding="utf-8")
                result = subprocess.run(
                    [sys.executable, str(RECORDER_SCRIPT), "--root", str(root), "--record", str(record_path)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, msg=result.stderr)
                stored = next((root / ".git" / "ai-harness" / "task-runs").glob("*.json"))
                persisted = json.loads(stored.read_text(encoding="utf-8"))
                self.assertIs(type(persisted["schema_version"]), int)
                self.assertEqual(persisted["schema_version"], 1)

    def test_non_one_or_non_integral_schema_versions_are_rejected(self) -> None:
        for literal in ("1.5", "-1", "true", "2"):
            with self.subTest(literal=literal), tempfile.TemporaryDirectory() as tmp:
                path = pathlib.Path(tmp) / "record.json"
                path.write_text(self._raw_record_with_schema_version(literal), encoding="utf-8")
                record = recorder._load_input(str(path))
                self.assertTrue(any("schema_version" in error for error in recorder.validate_record(record)))

    def test_accepted_decimal_schema_version_is_normalized_before_json_serialization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "record.json"
            path.write_text(self._raw_record_with_schema_version("1.0"), encoding="utf-8")
            record = recorder._load_input(str(path))
        self.assertEqual(recorder.validate_record(record), [])
        self.assertIs(type(record["schema_version"]), int)
        self.assertEqual(json.loads(json.dumps(record))["schema_version"], 1)

    def test_source_parser_accepts_all_integral_json_spellings_exactly(self) -> None:
        for literal, expected in (
            ("1", 1),
            ("1.0", 1),
            ("1e0", 1),
            ("100000000000000000001e0", 100000000000000000001),
        ):
            with self.subTest(literal=literal), tempfile.TemporaryDirectory() as tmp:
                path = pathlib.Path(tmp) / "record.json"
                path.write_text(self._raw_record(literal), encoding="utf-8")
                record = recorder._load_input(str(path))
                self.assertEqual(recorder.validate_record(record), [])
                self.assertIs(type(record["usage"]["input_tokens"]), int)
                self.assertEqual(record["usage"]["input_tokens"], expected)

    def test_source_parser_preserves_large_integral_exponent_exactly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "record.json"
            path.write_text(self._raw_record("1e5001"), encoding="utf-8")
            record = recorder._load_input(str(path))
        self.assertEqual(recorder.validate_record(record), [])
        with recorder.unlimited_int_str_digits():
            self.assertEqual(str(record["usage"]["input_tokens"]), "1" + ("0" * 5001))

    def test_non_integral_decimal_lexemes_never_round_into_integer_fields(self) -> None:
        for literal in ("1.5", "9007199254740992.5"):
            with self.subTest(literal=literal), tempfile.TemporaryDirectory() as tmp:
                path = pathlib.Path(tmp) / "record.json"
                path.write_text(self._raw_record(literal), encoding="utf-8")
                record = recorder._load_input(str(path))
                self.assertIsInstance(record["usage"]["input_tokens"], recorder.Decimal)
                errors = recorder.validate_record(record)
                self.assertTrue(any("input_tokens" in error for error in errors))

    def test_out_of_range_decimal_exponent_is_invalid_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "target"
            root.mkdir()
            _init_repo(root)
            _enable_recording(root)
            record_path = pathlib.Path(tmp) / "record.json"
            record_path.write_text(self._raw_record("1e9999999999999999999"), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(RECORDER_SCRIPT), "--root", str(root), "--record", str(record_path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("Traceback", result.stderr)
            storage = root / ".git" / "ai-harness" / "task-runs"
            self.assertFalse(storage.exists() and any(storage.iterdir()))

    def test_decimal_timing_value_remains_exact_before_persistence(self) -> None:
        record = _load_example()
        record["timing"]["elapsed_seconds"] = recorder.Decimal("1.25")
        self.assertEqual(recorder.validate_record(record), [])
        self.assertIs(type(record["timing"]["elapsed_seconds"]), recorder.Decimal)
        self.assertEqual(record["timing"]["elapsed_seconds"], recorder.Decimal("1.25"))

    def test_installed_recorder_persists_integral_decimal_and_exponent_forms_as_int(self) -> None:
        for literal in ("1", "1.0", "1e0"):
            with self.subTest(literal=literal), tempfile.TemporaryDirectory() as tmp:
                install_dir = pathlib.Path(tmp) / "installed"
                install_dir.mkdir()
                installed = install_dir / ".ai-harness-record_task_run.py"
                installed.write_bytes(RECORDER_SCRIPT.read_bytes())
                root = pathlib.Path(tmp) / "target"
                root.mkdir()
                _init_repo(root)
                _enable_recording(root)
                record_path = pathlib.Path(tmp) / "record.json"
                record_path.write_text(self._raw_record(literal), encoding="utf-8")
                result = subprocess.run(
                    [sys.executable, str(installed), "--root", str(root), "--record", str(record_path)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, msg=result.stderr)
                stored = next((root / ".git" / "ai-harness" / "task-runs").glob("*.json"))
                self.assertEqual(json.loads(stored.read_text(encoding="utf-8"))["usage"]["input_tokens"], 1)

    def test_installed_recorder_persists_integral_schema_version_as_int(self) -> None:
        for literal in ("1.0", "1e0"):
            with self.subTest(literal=literal), tempfile.TemporaryDirectory() as tmp:
                install_dir = pathlib.Path(tmp) / "installed"
                install_dir.mkdir()
                installed = install_dir / ".ai-harness-record_task_run.py"
                installed.write_bytes(RECORDER_SCRIPT.read_bytes())
                root = pathlib.Path(tmp) / "target"
                root.mkdir()
                _init_repo(root)
                _enable_recording(root)
                record_path = pathlib.Path(tmp) / "record.json"
                record_path.write_text(self._raw_record_with_schema_version(literal), encoding="utf-8")
                result = subprocess.run(
                    [sys.executable, str(installed), "--root", str(root), "--record", str(record_path)],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, msg=result.stderr)
                stored = next((root / ".git" / "ai-harness" / "task-runs").glob("*.json"))
                persisted = json.loads(stored.read_text(encoding="utf-8"))
                self.assertIs(type(persisted["schema_version"]), int)
                self.assertEqual(persisted["schema_version"], 1)


class RecordingModeTests(unittest.TestCase):
    def test_default_mode_is_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            self.assertEqual(recorder.recording_mode(str(root)), "off")

    def test_explicit_enable_reports_local_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            _enable_recording(root)
            self.assertEqual(recorder.recording_mode(str(root)), "local-summary")

    def test_unrecognized_value_is_treated_as_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            subprocess.run(
                ["git", "config", "ai-harness.observability.mode", "network"], cwd=root, check=True
            )
            self.assertEqual(recorder.recording_mode(str(root)), "off")

    def test_global_opt_in_without_repository_local_opt_in_is_off(self) -> None:
        """Regression for the reviewed MUST_FIX: opt-in must be a
        target-project-owned, non-shared repository setting. A machine-wide
        `--global` value must never turn recording on for a repository that
        never opted in locally itself."""
        import unittest.mock as mock

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            global_config = root.parent / "fake-global-gitconfig"
            global_config.write_text(
                "[ai-harness \"observability\"]\n\tmode = local-summary\n", encoding="utf-8"
            )
            env = _isolated_git_env(global_config)
            with mock.patch.dict(os.environ, env, clear=True):
                # Sanity check: the fake global file really is visible to a
                # plain (non---local) `git config --get` in this repo,
                # proving the isolation fixture itself works and that a bug
                # here would actually be caught.
                effective = subprocess.run(
                    ["git", "-C", str(root), "config", "--get", "ai-harness.observability.mode"],
                    capture_output=True, text=True,
                )
                self.assertEqual(effective.stdout.strip(), "local-summary")

                self.assertEqual(recorder.recording_mode(str(root)), "off")

    def test_repository_local_opt_in_overrides_and_enables(self) -> None:
        import unittest.mock as mock

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            global_config = root.parent / "fake-global-gitconfig-2"
            global_config.write_text(
                "[ai-harness \"observability\"]\n\tmode = off\n", encoding="utf-8"
            )
            env = _isolated_git_env(global_config)
            with mock.patch.dict(os.environ, env, clear=True):
                _enable_recording(root)
                self.assertEqual(recorder.recording_mode(str(root)), "local-summary")

    def test_unrecognized_repository_local_value_with_global_set_is_off(self) -> None:
        import unittest.mock as mock

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            global_config = root.parent / "fake-global-gitconfig-3"
            global_config.write_text(
                "[ai-harness \"observability\"]\n\tmode = local-summary\n", encoding="utf-8"
            )
            env = _isolated_git_env(global_config)
            with mock.patch.dict(os.environ, env, clear=True):
                subprocess.run(
                    ["git", "config", "--local", "ai-harness.observability.mode", "network"],
                    cwd=root, check=True,
                )
                self.assertEqual(recorder.recording_mode(str(root)), "off")

    def test_default_off_behavior_unaffected_by_fix(self) -> None:
        """No global or local config at all still resolves to off, matching
        the pre-existing default-off contract."""
        import unittest.mock as mock

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            global_config = root.parent / "fake-global-gitconfig-4"
            env = _isolated_git_env(global_config)
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(recorder.recording_mode(str(root)), "off")

    # `git config --local --get <key>` exits 1 specifically when this
    # fixed key is simply absent -- the ordinary "opted out" case -- but
    # exits differently (128) when `root` is not a Git repository at all.
    # A non-Git directory must surface as an environment failure, not be
    # silently reported as the same "off" a valid-but-unconfigured
    # repository reports.
    def test_non_git_root_is_environment_failure_not_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            non_git_root = pathlib.Path(tmp)
            with self.assertRaises(recorder.RecorderEnvironmentError):
                recorder.recording_mode(str(non_git_root))

    # Inherited `GIT_DIR`/`GIT_WORK_TREE` override Git's own repository
    # discovery and take priority over `-C <root>`. Without stripping
    # them, a foreign repository's own local opt-in could be read instead
    # of `root`'s -- silently enabling recording for a repository that
    # never opted in itself.
    def test_inherited_git_dir_and_work_tree_cannot_redirect_config_lookup(self) -> None:
        import unittest.mock as mock

        with tempfile.TemporaryDirectory() as tmp:
            foreign = pathlib.Path(tmp) / "foreign"
            foreign.mkdir()
            _init_repo(foreign)
            _enable_recording(foreign)

            target = pathlib.Path(tmp) / "target"
            target.mkdir()
            _init_repo(target)
            # `target` itself never opts in.

            with mock.patch.dict(
                os.environ,
                {"GIT_DIR": str(foreign / ".git"), "GIT_WORK_TREE": str(target)},
            ):
                self.assertEqual(recorder.recording_mode(str(target)), "off")


class StorageBoundaryTests(unittest.TestCase):
    def test_storage_directory_is_git_private_and_absolute(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            directory = recorder.storage_directory(str(root))
            self.assertTrue(pathlib.Path(directory).is_absolute())
            self.assertTrue(directory.startswith(str(root)))
            self.assertIn(".git", pathlib.Path(directory).parts)

    def test_storage_directory_resolves_correctly_from_unrelated_cwd(self) -> None:
        """A prior implementation resolved the Git `--git-path` output
        against the caller's own working directory instead of `root`,
        silently writing to the wrong location whenever this program ran
        from outside the target repository. This must not regress."""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            directory = recorder.storage_directory(str(root))
            self.assertEqual(pathlib.Path(directory), (root / ".git" / "ai-harness" / "task-runs"))

    # Inherited `GIT_DIR`/`GIT_WORK_TREE` must not redirect storage path
    # resolution to a foreign repository -- the supplied `root` must
    # remain authoritative for every Git subprocess this module invokes,
    # not only the config-opt-in lookup.
    def test_inherited_git_dir_and_work_tree_cannot_redirect_storage_path(self) -> None:
        import unittest.mock as mock

        with tempfile.TemporaryDirectory() as tmp:
            foreign = pathlib.Path(tmp) / "foreign"
            foreign.mkdir()
            _init_repo(foreign)

            target = pathlib.Path(tmp) / "target"
            target.mkdir()
            _init_repo(target)

            expected = recorder.storage_directory(str(target))
            with mock.patch.dict(
                os.environ,
                {"GIT_DIR": str(foreign / ".git"), "GIT_WORK_TREE": str(target)},
            ):
                actual = recorder.storage_directory(str(target))
            self.assertEqual(actual, expected)

    # The same redirection must not let a task-run record be written into
    # a foreign repository's own Git-private storage.
    def test_inherited_git_dir_and_work_tree_cannot_redirect_record_write(self) -> None:
        import unittest.mock as mock

        with tempfile.TemporaryDirectory() as tmp:
            foreign = pathlib.Path(tmp) / "foreign"
            foreign.mkdir()
            _init_repo(foreign)

            target = pathlib.Path(tmp) / "target"
            target.mkdir()
            _init_repo(target)

            record = _load_example()
            with mock.patch.dict(
                os.environ,
                {"GIT_DIR": str(foreign / ".git"), "GIT_WORK_TREE": str(target)},
            ):
                written_path = recorder.write_record(str(target), record)

            self.assertTrue(pathlib.Path(written_path).is_relative_to(target))
            foreign_storage = foreign / ".git" / "ai-harness" / "task-runs"
            self.assertFalse(foreign_storage.exists() and any(foreign_storage.iterdir()))

    def test_write_record_creates_no_tracked_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            _enable_recording(root)
            record = _load_example()
            recorder.write_record(str(root), record)
            status = subprocess.run(
                ["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=True
            )
            self.assertEqual(status.stdout, "")

    def test_write_record_is_atomic_and_readable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            _enable_recording(root)
            record = _load_example()
            written_path = recorder.write_record(str(root), record)
            on_disk = json.loads(pathlib.Path(written_path).read_text(encoding="utf-8"))
            self.assertEqual(on_disk, record)
            leftover_temp_files = list(pathlib.Path(written_path).parent.glob(".task-run-*"))
            self.assertEqual(leftover_temp_files, [])

    def test_duplicate_task_id_is_rejected_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            _enable_recording(root)
            record = _load_example()
            written_path = recorder.write_record(str(root), record)
            original_bytes = pathlib.Path(written_path).read_bytes()
            mutated = copy.deepcopy(record)
            mutated["result"]["outcome"] = "blocked"
            with self.assertRaises(recorder.RecorderEnvironmentError):
                recorder.write_record(str(root), mutated)
            self.assertEqual(pathlib.Path(written_path).read_bytes(), original_bytes)

    def test_concurrent_same_task_publication_cannot_overwrite_winner(self) -> None:
        """Deterministic regression for the check-then-`os.replace` race: a
        separate `os.path.exists` check followed by `os.replace` is not
        atomic, because `os.replace` always silently succeeds even when the
        destination already exists. This test simulates the exact race
        window -- another writer publishing the real winning record at the
        precise moment this writer reaches its own publish step -- by
        making the *first* call to the real `os.link` (this function's
        actual publish primitive) itself publish a second, concurrently
        "won" record first. Under the old check-then-replace
        implementation this interleaving would make the later writer's
        `os.replace` silently clobber the winner's bytes with no exception
        raised; the fixed `os.link`-based implementation must instead raise
        `RecorderEnvironmentError` and leave the winner's bytes untouched."""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            _enable_recording(root)
            record = _load_example()

            real_link = os.link
            winner_bytes = []

            def racing_link(src, dst, *args, **kwargs):
                if not winner_bytes:
                    # Simulate a concurrent writer publishing the winning
                    # record for the same task_id an instant before this
                    # call proceeds, using the same real atomic primitive.
                    winner_payload = json.dumps({**record, "result": {**record["result"], "outcome": "blocked"}})
                    winner_tmp = src + ".concurrent-winner"
                    with open(winner_tmp, "w", encoding="utf-8") as handle:
                        handle.write(winner_payload)
                    real_link(winner_tmp, dst)
                    os.remove(winner_tmp)
                    winner_bytes.append(pathlib.Path(dst).read_bytes())
                return real_link(src, dst, *args, **kwargs)

            with mock.patch("record_task_run.os.link", side_effect=racing_link):
                with self.assertRaises(recorder.RecorderEnvironmentError):
                    recorder.write_record(str(root), record)

            storage = pathlib.Path(recorder.storage_directory(str(root)))
            final_path = storage / f"{record['task_id']}.json"
            self.assertTrue(winner_bytes, "the simulated concurrent winner must have published first")
            self.assertEqual(final_path.read_bytes(), winner_bytes[0])
            leftover_temp_files = list(storage.glob(".task-run-*"))
            self.assertEqual(leftover_temp_files, [])


class CliBehaviorTests(unittest.TestCase):
    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(RECORDER_SCRIPT), *args], capture_output=True, text=True
        )

    def test_skips_when_recording_is_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            result = self._run("--root", str(root), "--record", str(EXAMPLE_RECORD_PATH))
            self.assertEqual(result.returncode, 0)
            self.assertIn("skipped", result.stdout)
            self.assertEqual(list((root / ".git" / "ai-harness").glob("**/*")) if (root / ".git" / "ai-harness").exists() else [], [])

    def test_records_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            _enable_recording(root)
            result = self._run("--root", str(root), "--record", str(EXAMPLE_RECORD_PATH))
            self.assertEqual(result.returncode, 0)
            self.assertIn("recorded", result.stdout)

    # `--root` exists as a directory (passes the plain `os.path.isdir`
    # check) but is not a Git repository at all: this must surface as the
    # documented exit 2 "environment/storage failure", deterministically
    # and without a traceback -- not be silently treated as "skipped:
    # recording is off", which is reserved for a valid repository that
    # simply has not opted in.
    def test_non_git_root_exits_two_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            non_git_root = pathlib.Path(tmp)
            result = self._run("--root", str(non_git_root), "--record", str(EXAMPLE_RECORD_PATH))
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("Traceback", result.stderr)
            self.assertNotIn("skipped", result.stdout)

    def test_invalid_record_exits_nonzero_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            _enable_recording(root)
            bad_record_path = root.parent / f"{root.name}-bad.json"
            record = _load_example()
            del record["harness"]
            bad_record_path.write_text(json.dumps(record), encoding="utf-8")
            try:
                result = self._run("--root", str(root), "--record", str(bad_record_path))
                self.assertEqual(result.returncode, 1)
                storage = root / ".git" / "ai-harness" / "task-runs"
                self.assertFalse(storage.exists() and any(storage.iterdir()))
            finally:
                bad_record_path.unlink(missing_ok=True)

    def test_empty_object_record_exits_cleanly_without_writing(self) -> None:
        """A `{}` record must be rejected by `validate_record` before
        `write_record` is ever reached, rather than crashing on
        `data["task_id"]` with an uncaught `KeyError`."""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            _enable_recording(root)
            empty_record_path = root.parent / f"{root.name}-empty.json"
            empty_record_path.write_text("{}", encoding="utf-8")
            try:
                result = self._run("--root", str(root), "--record", str(empty_record_path))
                self.assertEqual(result.returncode, 1)
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn("KeyError", result.stderr)
                storage = root / ".git" / "ai-harness" / "task-runs"
                self.assertFalse(storage.exists() and any(storage.iterdir()))
            finally:
                empty_record_path.unlink(missing_ok=True)

    # invalid UTF-8 bytes raise `UnicodeDecodeError` while reading the
    # supplied `--record` file, before `json.loads` ever runs. It is not
    # an `OSError`, so it must be routed through the same concise
    # invalid-record diagnostic and exit status as any other malformed
    # input -- not an uncaught traceback, and not treated as an
    # environment/storage failure.
    def test_invalid_utf8_record_input_exits_cleanly_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            _enable_recording(root)
            bad_record_path = root.parent / f"{root.name}-bad-utf8.json"
            bad_record_path.write_bytes(b'{"task_id": "\xff\xfe-invalid-utf8"}')
            try:
                result = self._run("--root", str(root), "--record", str(bad_record_path))
                self.assertEqual(result.returncode, 1)
                self.assertNotIn("Traceback", result.stderr)
                storage = root / ".git" / "ai-harness" / "task-runs"
                self.assertFalse(storage.exists() and any(storage.iterdir()))
            finally:
                bad_record_path.unlink(missing_ok=True)

    # the same failure reaching the recorder via stdin (`--record -`)
    # instead of a file path must be handled identically -- both branches
    # of `_load_input` share the same try/except.
    def test_invalid_utf8_record_via_stdin_exits_cleanly_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _init_repo(root)
            _enable_recording(root)
            result = subprocess.run(
                [sys.executable, str(RECORDER_SCRIPT), "--root", str(root), "--record", "-"],
                input=b'{"task_id": "\xff\xfe-invalid-utf8"}',
                capture_output=True,
            )
            self.assertEqual(result.returncode, 1)
            self.assertNotIn(b"Traceback", result.stderr)
            storage = root / ".git" / "ai-harness" / "task-runs"
            self.assertFalse(storage.exists() and any(storage.iterdir()))


class StaticBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = RECORDER_SCRIPT.read_text(encoding="utf-8")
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

    def test_no_shell_subprocess(self) -> None:
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg == "shell":
                    self.assertFalse(
                        isinstance(keyword.value, ast.Constant) and keyword.value.value,
                        "a subprocess call enables shell interpretation",
                    )

    def test_only_git_subprocess_invoked(self) -> None:
        """Every direct `subprocess.run([...])` call site starts with a
        bare, argument-free call to `_resolve_git_executable()` — never a
        literal `"git"` or any other expression, so the executable position
        can never be influenced by anything other than that one fixed,
        reviewed resolution helper (`_resolve_git_executable` itself is
        PATH-only and never consults the current directory; see its
        docstring) — and every call to the internal `_run_git(root, *args)`
        helper passes a read-only-shaped Git subcommand as its first
        variadic argument — never a mutating Git command, an LLM CLI, or
        `claude`/`codex`."""
        allowed_subcommands = {"rev-parse", "config"}

        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "run" and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess":
                    self.assertTrue(node.args, "subprocess.run must receive a positional argument list")
                    first_arg = node.args[0]
                    self.assertIsInstance(first_arg, ast.List)
                    first_element = first_arg.elts[0]
                    self.assertIsInstance(first_element, ast.Call)
                    self.assertIsInstance(first_element.func, ast.Name)
                    self.assertEqual(first_element.func.id, "_resolve_git_executable")
                    self.assertEqual(first_element.args, [])
                    self.assertEqual(first_element.keywords, [])
                    if any(isinstance(elt, ast.Starred) for elt in first_arg.elts):
                        # A parameterized call site (the `_run_git` helper
                        # itself) — its variadic subcommand is verified
                        # per call-site below instead of here.
                        continue
                    constants = [elt.value for elt in first_arg.elts if isinstance(elt, ast.Constant)]
                    subcommand_candidates = [c for c in constants[1:] if c not in ("-C", "--get")]
                    self.assertTrue(subcommand_candidates, "no literal Git subcommand found in this call")
                    self.assertIn(subcommand_candidates[0], allowed_subcommands)

            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_run_git":
                self.assertGreaterEqual(len(node.args), 2, "_run_git must be called with a subcommand argument")
                subcommand_arg = node.args[1]
                self.assertIsInstance(subcommand_arg, ast.Constant)
                self.assertIn(subcommand_arg.value, allowed_subcommands)


if __name__ == "__main__":
    unittest.main()
