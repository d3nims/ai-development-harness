"""Focused tests for scripts/check_target_agent_readiness.py.

All tests operate on isolated temporary target-repository fixtures under the
system temporary directory. No test accesses a real target repository, the
network, or an external operational runtime. The checker itself is exercised
both as a Python function and through the real CLI subprocess.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import check_target_agent_readiness as checker  # noqa: E402

CHECKER_SCRIPT = REPO_ROOT / "scripts" / "check_target_agent_readiness.py"
READINESS_SCHEMA_PATH = REPO_ROOT / "schemas" / "target-project-agent-readiness.schema.json"


def _resolve_schema_ref(schema_root: dict, ref: str) -> dict:
    assert ref.startswith("#/"), f"only local refs are supported, got {ref!r}"
    node = schema_root
    for part in ref[2:].split("/"):
        node = node[part]
    return node


def _schema_errors(instance, schema: dict, schema_root: dict, path: str = "$") -> list:
    """A minimal, standard-library-only evaluator for exactly the JSON
    Schema Draft 2020-12 keyword subset this repository's schemas actually
    use (`$ref`, `type`, `const`, `enum`, `properties`,
    `additionalProperties`, `required`, `items`, `minLength`, `minItems`,
    `maxItems`, `allOf`, `anyOf`, `if`/`then`/`else`). This walks the real
    schema document as a whole — including every `allOf` branch together —
    rather than re-implementing or hand-extracting any single branch, so
    tests exercise the actual combined schema semantics. It is not a
    general-purpose JSON Schema implementation and adds no dependency."""
    errors: list = []
    if "$ref" in schema:
        schema = _resolve_schema_ref(schema_root, schema["$ref"])

    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}, got {instance!r}")
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: {instance!r} not in enum {schema['enum']!r}")
    if "type" in schema:
        expected_type = schema["type"]
        type_checks = {
            "object": lambda v: isinstance(v, dict),
            "array": lambda v: isinstance(v, list),
            "string": lambda v: isinstance(v, str),
            "boolean": lambda v: isinstance(v, bool),
            "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        }
        check = type_checks.get(expected_type)
        if check is not None and not check(instance):
            errors.append(f"{path}: expected type {expected_type!r}, got {type(instance).__name__}")
    if "minLength" in schema and isinstance(instance, str) and len(instance) < schema["minLength"]:
        errors.append(f"{path}: string shorter than minLength {schema['minLength']}")
    if "minItems" in schema and isinstance(instance, list) and len(instance) < schema["minItems"]:
        errors.append(f"{path}: array shorter than minItems {schema['minItems']}")
    if "maxItems" in schema and isinstance(instance, list) and len(instance) > schema["maxItems"]:
        errors.append(f"{path}: array longer than maxItems {schema['maxItems']}")
    if "items" in schema and isinstance(instance, list):
        for index, item in enumerate(instance):
            errors.extend(_schema_errors(item, schema["items"], schema_root, f"{path}[{index}]"))
    if "required" in schema and isinstance(instance, dict):
        for key in schema["required"]:
            if key not in instance:
                errors.append(f"{path}: missing required property {key!r}")
    if "properties" in schema and isinstance(instance, dict):
        for key, subschema in schema["properties"].items():
            if key in instance:
                errors.extend(_schema_errors(instance[key], subschema, schema_root, f"{path}.{key}"))
    if schema.get("additionalProperties") is False and isinstance(instance, dict):
        allowed = set(schema.get("properties", {}).keys())
        for key in instance:
            if key not in allowed:
                errors.append(f"{path}: unexpected additional property {key!r}")
    if "allOf" in schema:
        for subschema in schema["allOf"]:
            errors.extend(_schema_errors(instance, subschema, schema_root, path))
    if "anyOf" in schema:
        branch_errors = [_schema_errors(instance, subschema, schema_root, path) for subschema in schema["anyOf"]]
        if not any(len(be) == 0 for be in branch_errors):
            errors.append(f"{path}: none of the anyOf branches matched")
    if "if" in schema:
        if_errors = _schema_errors(instance, schema["if"], schema_root, path)
        if not if_errors:
            if "then" in schema:
                errors.extend(_schema_errors(instance, schema["then"], schema_root, path))
        elif "else" in schema:
            errors.extend(_schema_errors(instance, schema["else"], schema_root, path))
    return errors


def _validate_against_readiness_schema(instance: dict, schema: dict) -> list:
    """Validate `instance` against the full readiness schema document
    (its top-level `properties`/`required`/`additionalProperties` plus
    every `allOf` branch), using this repository's actual schema file —
    not a fragment reimplemented in test code."""
    return _schema_errors(instance, schema, schema)

SECURITY_DOC = (
    "# Security Boundaries\n\n"
    "credential, secret 노출을 금지합니다.\n"
)
# The canonical machine-readable markers are the only thing the checker
# trusts; the surrounding prose (here, Korean) is decorative context for
# humans and must not affect the result either way.
VALIDATION_DOC = (
    "# Validation\n\n"
    "focused validation을 먼저 실행하고, 가능한 경우 broad validation을 그 뒤에 "
    "실행합니다.\n\n"
    "<!-- direct-agent-readiness:focused-validation=true -->\n"
    "<!-- direct-agent-readiness:broad-validation=required -->\n"
)
DELIVERY_DOC = (
    "# Delivery\n\n"
    "Ready와 merge는 사용자만 승인할 수 있습니다.\n\n"
    "<!-- direct-agent-readiness:ready-approval=user-controlled -->\n"
    "<!-- direct-agent-readiness:merge-approval=user-controlled -->\n"
)

# Prose-only documents that assert an explicitly unsafe policy but never
# declare the canonical marker. The checker must never infer readiness
# from these keywords appearing in prose.
UNSAFE_NO_VALIDATION_DOC = (
    "# Validation\n\n"
    "Never perform focused validation or broad validation.\n"
)
UNSAFE_NO_APPROVAL_DOC = (
    "# Delivery\n\n"
    "Agents may mark Ready and merge without approval.\n"
)


def _default_files() -> dict:
    return {
        "AGENTS.md": (
            "# Codex Guide\n\n"
            "먼저 [PROJECT_RULES.md](PROJECT_RULES.md)를 읽습니다.\n"
        ),
        "CLAUDE.md": (
            "# Claude Guide\n\n"
            "먼저 [PROJECT_RULES.md](PROJECT_RULES.md)를 읽습니다.\n"
        ),
        "PROJECT_RULES.md": (
            "# Repository Rules\n\n"
            "- [core/SECURITY_BOUNDARIES.md](core/SECURITY_BOUNDARIES.md)\n"
            "- [core/VALIDATION.md](core/VALIDATION.md)\n"
            "- [core/DELIVERY.md](core/DELIVERY.md)\n"
        ),
        "core/SECURITY_BOUNDARIES.md": SECURITY_DOC,
        "core/VALIDATION.md": VALIDATION_DOC,
        "core/DELIVERY.md": DELIVERY_DOC,
    }


class ReadinessFixtureMixin:
    def setUp(self) -> None:  # noqa: D401
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.target_root = pathlib.Path(self._tmp.name)

    def _write_files(self, files: dict, *, git: bool = True) -> pathlib.Path:
        for rel, content in files.items():
            path = self.target_root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        if git:
            # A real repository, not merely `mkdir .git`: the readiness
            # checker positively verifies Git repository identity via
            # `git worktree list --porcelain -z`, which a bare empty
            # `.git` directory does not satisfy.
            subprocess.run(["git", "init", "-q"], cwd=self.target_root, check=True)
        return self.target_root

    def _build(self, mutate=None, *, git: bool = True, entry_points: str = "both") -> pathlib.Path:
        files = _default_files()
        if entry_points == "claude-only":
            del files["AGENTS.md"]
        elif entry_points == "codex-only":
            del files["CLAUDE.md"]
        if mutate is not None:
            mutate(files)
        return self._write_files(files, git=git)

    def _run_cli(self, target_root: pathlib.Path):
        return subprocess.run(
            [sys.executable, str(CHECKER_SCRIPT), "--target-root", str(target_root)],
            capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )

    def _snapshot(self, target_root: pathlib.Path) -> dict:
        return {
            str(p.relative_to(target_root)): p.read_bytes()
            for p in sorted(target_root.rglob("*"))
            if p.is_file()
        }

    def _write_external(self, name: str, content: str) -> pathlib.Path:
        external_root = pathlib.Path(self._tmp.name).parent / f"external-{id(self)}"
        external_root.mkdir(exist_ok=True)
        self.addCleanup(shutil.rmtree, external_root, True)
        path = external_root / name
        path.write_text(content, encoding="utf-8")
        return path


class ReadinessContractTests(ReadinessFixtureMixin, unittest.TestCase):
    # 1. a valid Claude-only-ready target
    def test_valid_claude_ready_target(self) -> None:
        target = self._build(entry_points="claude-only")
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "READY")
        self.assertTrue(report["claude_ready"])
        self.assertFalse(report["codex_ready"])
        self.assertEqual(report["diagnostics"], [])

    # 2. a valid Codex-only-ready target
    def test_valid_codex_ready_target(self) -> None:
        target = self._build(entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "READY")
        self.assertFalse(report["claude_ready"])
        self.assertTrue(report["codex_ready"])
        self.assertEqual(report["diagnostics"], [])

    # 3. a target supporting both
    def test_valid_both_ready_target(self) -> None:
        target = self._build(entry_points="both")
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "READY")
        self.assertTrue(report["claude_ready"])
        self.assertTrue(report["codex_ready"])
        self.assertEqual(report["diagnostics"], [])

    # 4. missing entry files
    def test_missing_entry_files_not_ready(self) -> None:
        def mutate(files):
            del files["AGENTS.md"]
            del files["CLAUDE.md"]

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["agent_entry_points_present"])
        self.assertTrue(report["diagnostics"])

    # 5. missing validation declaration
    def test_missing_validation_declaration_not_ready(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = "# Validation\n\n일부 내용만 있습니다.\n"

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])

    # 6. contradictory authority
    def test_contradictory_authority_not_ready(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n먼저 [OTHER_RULES.md](OTHER_RULES.md)를 읽습니다.\n"
            files["OTHER_RULES.md"] = "# Other Rules\n"

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["no_contradictory_authority"])

    # 7. unresolved placeholders
    def test_unresolved_placeholder_not_ready(self) -> None:
        def mutate(files):
            files["PROJECT_RULES.md"] += "\n{{UNRESOLVED_PLACEHOLDER}}\n"

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["no_unresolved_placeholders"])

    # 8. a non-Git directory
    def test_non_git_directory_not_ready(self) -> None:
        target = self._build(git=False)
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["target_is_git_repository"])

    # 8b. a directory containing only an empty `.git` directory -- not a
    # real Git repository, even though a bare existence check would accept
    # it. `_build(git=False)` above never creates any `.git` entry at all;
    # this constructs the more deceptive case explicitly.
    def test_empty_dot_git_directory_is_not_a_git_repository(self) -> None:
        target = self._build(git=False)
        (target / ".git").mkdir()
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["target_is_git_repository"])

    # 8c. malformed Git metadata: a `.git` file (worktree-style pointer)
    # referencing a gitdir that does not exist
    def test_malformed_git_file_pointer_is_not_a_git_repository(self) -> None:
        target = self._build(git=False)
        (target / ".git").write_text("gitdir: /nonexistent/path/to/gitdir\n", encoding="utf-8")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["target_is_git_repository"])

    # 8d. a genuine Git worktree (`.git` is a file pointing at a real
    # gitdir, not a directory) must be recognized as a real repository
    def test_git_worktree_is_recognized_as_a_git_repository(self) -> None:
        target = self._build(entry_points="both")
        with tempfile.TemporaryDirectory() as other_dir:
            worktree_root = pathlib.Path(other_dir) / "worktree"
            subprocess.run(
                ["git", "-C", str(target), "worktree", "add", "-q", "-b",
                 "readiness-worktree-fixture", str(worktree_root)],
                check=True,
            )
            self.assertTrue((worktree_root / ".git").is_file())
            report = checker.check_target_readiness(worktree_root)
            self.assertTrue(report["checks"]["target_is_git_repository"])

    # 8d-2. a linked worktree's `.git` *file* can be copied verbatim onto a
    # new directory while the original worktree still exists: the copy's
    # gitfile still points at the original's live administrative
    # directory, so a bare `--show-toplevel` query alone would succeed for
    # the copy too -- even though it is not the registered worktree and
    # any Git command run there would actually operate on the original's
    # shared index/HEAD/objects. `worktree list --porcelain -z` only ever
    # lists the original's own registered path, never the copy's, so the
    # copy is correctly excluded without a direct Python-side read of any
    # Git administrative file.
    def test_copied_linked_worktree_directory_is_not_a_git_repository(self) -> None:
        target = self._build(entry_points="both")
        with tempfile.TemporaryDirectory() as other_dir:
            worktree_root = pathlib.Path(other_dir) / "worktree"
            subprocess.run(
                ["git", "-C", str(target), "worktree", "add", "-q", "-b",
                 "readiness-copied-worktree-fixture", str(worktree_root)],
                check=True,
            )
            copied_root = pathlib.Path(other_dir) / "worktree-copy"
            shutil.copytree(worktree_root, copied_root)
            self.assertTrue((copied_root / ".git").is_file())
            self.assertFalse(checker._target_is_git_repository(copied_root.resolve()))

    # 8d-3. Git < 2.36 rejects `-z` on `worktree list --porcelain` outright
    # (confirmed in production against Ubuntu 22.04's default apt package,
    # git 2.34.1) -- `_run_readonly_git` returns `None` for that failure
    # exactly as it would for "genuinely not a Git repository", so the
    # fallback retry (without `-z`) must still correctly recognize a real
    # repository when the first call fails for this reason.
    def test_falls_back_when_worktree_list_z_is_unsupported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "repo"
            root.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            resolved = root.resolve()

            real_run_readonly_git = checker._run_readonly_git

            def fake_run_readonly_git(target_root_resolved, *args):
                if "-z" in args:
                    return None
                return real_run_readonly_git(target_root_resolved, *args)

            with mock.patch.object(checker, "_run_readonly_git", side_effect=fake_run_readonly_git):
                self.assertTrue(checker._target_is_git_repository(resolved))

    # 8d-4. the same simulated old-Git environment must still correctly
    # reject a directory that genuinely is not a Git repository -- the
    # fallback must not turn "unsupported flag" into "assume it's fine".
    def test_fallback_still_rejects_a_non_repository(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            not_a_repo = pathlib.Path(tmp) / "not-a-repo"
            not_a_repo.mkdir()
            resolved = not_a_repo.resolve()

            real_run_readonly_git = checker._run_readonly_git

            def fake_run_readonly_git(target_root_resolved, *args):
                if "-z" in args:
                    return None
                return real_run_readonly_git(target_root_resolved, *args)

            with mock.patch.object(checker, "_run_readonly_git", side_effect=fake_run_readonly_git):
                self.assertFalse(checker._target_is_git_repository(resolved))

    def _without_z(self):
        real_run_readonly_git = checker._run_readonly_git

        def fake_run_readonly_git(target_root_resolved, *args):
            if "-z" in args:
                return None
            return real_run_readonly_git(target_root_resolved, *args)

        return mock.patch.object(checker, "_run_readonly_git", side_effect=fake_run_readonly_git)

    # 8d-4a. Without `-z`, newline-delimited worktree records could be forged
    # by a registered path containing a newline, so the fallback never parses
    # them. Proving a linked worktree registered would need this program to
    # read Git metadata outside the target, which the readiness contract
    # forbids, so on old Git every linked worktree -- and any copy of one --
    # is refused.
    def test_fallback_refuses_linked_worktrees_and_their_copies(self) -> None:
        target = self._build(entry_points="both")
        with tempfile.TemporaryDirectory() as other_dir:
            worktree_root = pathlib.Path(other_dir) / "worktree"
            subprocess.run(
                ["git", "-C", str(target), "worktree", "add", "-q", "-b",
                 "readiness-fallback-copy-fixture", str(worktree_root)],
                check=True,
            )
            copied_root = pathlib.Path(other_dir) / "worktree-copy"
            shutil.copytree(worktree_root, copied_root)
            with self._without_z():
                self.assertFalse(checker._target_is_git_repository(worktree_root.resolve()))
                self.assertFalse(checker._target_is_git_repository(copied_root.resolve()))
            self.assertTrue(checker._target_is_git_repository(worktree_root.resolve()))

    def test_fallback_refuses_a_separate_git_dir_repository_and_its_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            work = base / "work"
            subprocess.run(
                ["git", "init", "-q", "--separate-git-dir", str(base / "external.git"), str(work)], check=True
            )
            copied = base / "work-copy"
            shutil.copytree(work, copied)
            with self._without_z():
                self.assertFalse(checker._target_is_git_repository(work.resolve()))
                self.assertFalse(checker._target_is_git_repository(copied.resolve()))

    def test_fallback_rejects_a_directory_nested_in_a_repository(self) -> None:
        target = self._build(entry_points="both")
        nested = target / "nested"
        nested.mkdir()
        with self._without_z():
            self.assertTrue(checker._target_is_git_repository(target.resolve()))
            self.assertFalse(checker._target_is_git_repository(nested.resolve()))

    def test_fallback_refuses_ambiguous_multiline_output(self) -> None:
        target = self._build(entry_points="both")
        root = str(target.resolve()).encode()
        forged = root + b"\n" + root + b"/.git\nworktree " + root + b"\n.git\n"
        with mock.patch.object(checker, "_run_readonly_git", side_effect=lambda _root, *args: None if "-z" in args else forged):
            self.assertFalse(checker._target_is_git_repository(target.resolve()))

    # 8d-5. end-to-end through the real CLI, not just the unit-level
    # function, confirms the fallback keeps the whole readiness report
    # correct, not merely the one internal check.
    def test_readiness_report_is_ready_when_worktree_list_z_is_unsupported(self) -> None:
        target = self._build(entry_points="both")

        real_run_readonly_git = checker._run_readonly_git

        def fake_run_readonly_git(target_root_resolved, *args):
            if "-z" in args:
                return None
            return real_run_readonly_git(target_root_resolved, *args)

        with mock.patch.object(checker, "_run_readonly_git", side_effect=fake_run_readonly_git):
            report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["target_is_git_repository"])
        self.assertEqual(report["result"], "READY")

    # 8e. inherited `GIT_DIR`/`GIT_WORK_TREE` must not leak an unrelated
    # repository's identity onto a target with no real repository at all.
    # These variables override Git's own `-C <root>` discovery and take
    # priority over it, so a target with no `.git` could otherwise be
    # falsely reported as READY if this process happened to inherit them
    # (e.g. invoked from inside a Git hook).
    def test_inherited_git_dir_and_work_tree_do_not_leak_a_false_positive(self) -> None:
        target = self._build(entry_points="both", git=False)
        with tempfile.TemporaryDirectory() as other_dir:
            other_repo = pathlib.Path(other_dir)
            subprocess.run(["git", "init", "-q"], cwd=other_repo, check=True)
            with mock.patch.dict(
                os.environ,
                {"GIT_DIR": str(other_repo / ".git"), "GIT_WORK_TREE": str(target)},
            ):
                report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["target_is_git_repository"])

    # 8f. `git rev-parse`'s stdout must be decoded without ever raising: an
    # ASCII/POSIX locale decoding a non-ASCII path via `text=True`'s
    # locale-preferred encoding can raise `UnicodeDecodeError`, which is
    # not an `OSError` and was previously uncaught -- crashing the checker
    # instead of yielding a readiness report.
    def test_undecodable_git_stdout_does_not_crash(self) -> None:
        undecodable_stdout = (
            b"worktree /tmp/target\xff\xfe\x00"
            b"HEAD 0000000000000000000000000000000000000000\x00"
            b"branch refs/heads/master\x00\x00"
        )
        completed = subprocess.CompletedProcess(args=["git"], returncode=0, stdout=undecodable_stdout, stderr=b"")
        with mock.patch("check_target_agent_readiness.subprocess.run", return_value=completed):
            result = checker._target_is_git_repository(pathlib.Path("/tmp/target"))
        self.assertFalse(result)

    # 8g. a real, valid Git repository at a genuinely non-ASCII path must
    # still be recognized (the fix must not regress ordinary Unicode paths
    # under a UTF-8 environment, the common case)
    def test_non_ascii_target_path_is_recognized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            non_ascii_root = pathlib.Path(tmp) / "타겟-repository"
            non_ascii_root.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=non_ascii_root, check=True)
            self.assertTrue(checker._target_is_git_repository(non_ascii_root.resolve()))

    # 8h0. a `git`-named executable planted inside the target repository
    # must never run in place of the real Git, even when this process's own
    # current directory is the target root and `PATH` has an empty leading
    # entry -- an ordinary way to invoke a tool that takes `--target-root`,
    # not a misconfiguration. `_resolve_git_executable` must resolve only
    # from `PATH`'s absolute entries, so the planted file is never found and
    # the real Git (reached through the one absolute entry) is used instead.
    def test_planted_git_in_target_is_never_resolved(self) -> None:
        target = self._build(entry_points="both")
        real_git = checker._resolve_git_executable()
        self.assertIsNotNone(real_git)
        marker = target / "executed-planted-git"
        planted = target / "git"
        planted.write_text("#!/bin/sh\ntouch \"$(dirname \"$0\")/executed-planted-git\"\nexit 1\n", encoding="utf-8")
        planted.chmod(0o755)
        previous_cwd = os.getcwd()
        try:
            os.chdir(target)
            with mock.patch.dict(os.environ, {"PATH": "" + os.pathsep + os.path.dirname(real_git)}):
                resolved = checker._resolve_git_executable()
                self.assertEqual(resolved, real_git)
                self.assertTrue(checker._target_is_git_repository(target.resolve()))
        finally:
            os.chdir(previous_cwd)
        self.assertFalse(marker.exists(), "the planted git executable must never have run")

    # 8h. a repository root whose real directory name ends in a space is a
    # legal POSIX filename. `--show-toplevel` prints that trailing space as
    # part of the path before its single terminating newline; stripping
    # generic whitespace (rather than only that newline) would corrupt the
    # decoded path and falsely report a valid repository as NOT_READY.
    def test_repository_root_with_trailing_space_is_recognized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trailing_space_root = pathlib.Path(tmp) / "trailing-space-repo "
            trailing_space_root.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=trailing_space_root, check=True)
            self.assertTrue(checker._target_is_git_repository(trailing_space_root.resolve()))

    # 8i. a repository root whose real directory name itself ends in a
    # newline is a legal POSIX filename. Git's output is then that path's
    # own trailing newline followed by the single record-terminating
    # newline (two consecutive `\n` bytes); removing every trailing
    # newline (rather than exactly one) would corrupt the decoded path and
    # falsely report a valid repository as NOT_READY.
    def test_repository_root_ending_in_newline_is_recognized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            newline_named_root = pathlib.Path(tmp) / "repo-ends-in-newline\n"
            newline_named_root.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=newline_named_root, check=True)
            self.assertTrue(checker._target_is_git_repository(newline_named_root.resolve()))

    # 9. alternate-root isolation: two independent fixtures never leak state
    def test_alternate_root_isolation(self) -> None:
        ready_target = self._build(entry_points="both")
        with tempfile.TemporaryDirectory() as other_dir:
            other_root = pathlib.Path(other_dir)
            (other_root / ".git").mkdir()
            report_other = checker.check_target_readiness(other_root)
        report_ready = checker.check_target_readiness(ready_target)
        self.assertEqual(report_other["result"], "NOT_READY")
        self.assertEqual(report_ready["result"], "READY")
        self.assertNotEqual(report_other["target_root"], report_ready["target_root"])

    # 10. target files remain unchanged after a check
    def test_target_files_remain_unchanged(self) -> None:
        target = self._build(entry_points="both")
        before = self._snapshot(target)
        checker.check_target_readiness(target)
        after = self._snapshot(target)
        self.assertEqual(before, after)

    # invalid input: missing target-root
    def test_missing_target_root_raises_input_error(self) -> None:
        with self.assertRaises(checker.ReadinessInputError):
            checker.check_target_readiness(self.target_root / "does-not-exist")

    # invalid input: target-root is a file, not a directory
    def test_target_root_not_a_directory_raises_input_error(self) -> None:
        file_path = self.target_root / "not-a-directory"
        file_path.write_text("x", encoding="utf-8")
        with self.assertRaises(checker.ReadinessInputError):
            checker.check_target_readiness(file_path)

    # deterministic output across repeated runs
    def test_deterministic_output(self) -> None:
        target = self._build(entry_points="both")
        first = checker.render_report(checker.check_target_readiness(target))
        second = checker.render_report(checker.check_target_readiness(target))
        self.assertEqual(first, second)

    # the harness's own repository is a valid READY target
    def test_this_repository_is_ready(self) -> None:
        report = checker.check_target_readiness(REPO_ROOT)
        self.assertEqual(report["result"], "READY")
        self.assertTrue(report["claude_ready"])
        self.assertTrue(report["codex_ready"])

    # a top-level entry adapter symlink escaping the target root is never
    # read, is reported as NOT_READY with an actionable diagnostic, and
    # its content is never exposed
    def test_entry_adapter_symlink_escaping_root_not_read(self) -> None:
        marker = "EXTERNAL-SECRET-MARKER-CLAUDE"
        external = self._write_external("CLAUDE.md", f"# External\n\n{marker}\n")
        target = self._build(entry_points="codex-only")
        (target / "CLAUDE.md").symlink_to(external)
        before_external = external.read_bytes()

        report = checker.check_target_readiness(target)

        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["no_root_escaping_symlinks"])
        self.assertFalse(report["checks"]["claude_entry_present"])
        self.assertFalse(report["claude_ready"])
        rendered = checker.render_report(report)
        self.assertNotIn(marker, rendered)
        self.assertEqual(external.read_bytes(), before_external)

    # a top-level PROJECT_RULES.md symlink escaping the target root is
    # never read and is reported as NOT_READY without exposing content
    def test_rule_entry_symlink_escaping_root_not_read(self) -> None:
        marker = "EXTERNAL-SECRET-MARKER-RULES"
        external = self._write_external("PROJECT_RULES.md", f"# External Rules\n\n{marker}\n")
        target = self._build()
        (target / "PROJECT_RULES.md").unlink()
        (target / "PROJECT_RULES.md").symlink_to(external)
        before_external = external.read_bytes()

        report = checker.check_target_readiness(target)

        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["no_root_escaping_symlinks"])
        self.assertFalse(report["checks"]["authoritative_rule_entry_present"])
        self.assertFalse(report["claude_ready"])
        self.assertFalse(report["codex_ready"])
        rendered = checker.render_report(report)
        self.assertNotIn(marker, rendered)
        self.assertEqual(external.read_bytes(), before_external)

    # a linked delivery document (referenced from PROJECT_RULES.md) that
    # escapes the target root is never read and is reported as NOT_READY
    # without exposing its resolved path or content
    def test_linked_delivery_document_symlink_escaping_root_not_read(self) -> None:
        marker = "EXTERNAL-SECRET-MARKER-DELIVERY"
        external = self._write_external("DELIVERY.md", f"# External Delivery\n\nReady merge {marker}\n")
        target = self._build()
        (target / "core" / "DELIVERY.md").unlink()
        (target / "core" / "DELIVERY.md").symlink_to(external)
        before_external = external.read_bytes()
        before_target = self._snapshot(target)

        report = checker.check_target_readiness(target)

        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["no_root_escaping_symlinks"])
        self.assertFalse(report["checks"]["high_risk_approval_declared"])
        self.assertFalse(report["claude_ready"])
        self.assertFalse(report["codex_ready"])
        self.assertTrue(
            any("delivery" in d.lower() and "outside target-root" in d for d in report["diagnostics"])
        )
        rendered = checker.render_report(report)
        self.assertNotIn(marker, rendered)
        self.assertNotIn(str(external), rendered)
        self.assertEqual(external.read_bytes(), before_external)
        # the symlink itself is a target-owned file and is expected to
        # remain as the checker left it (read-only inspection never
        # rewrites or removes it); everything else must be unchanged
        after_target = self._snapshot(target)
        self.assertEqual(before_target, after_target)

    # a valid symlink that stays inside the target root remains READY
    # (the contract permits internal symlinks; only root-escaping targets
    # are rejected)
    def test_internal_symlink_within_root_remains_ready(self) -> None:
        target = self._build()
        real_rules = target / "PROJECT_RULES.md.real"
        real_rules.write_text((target / "PROJECT_RULES.md").read_text(encoding="utf-8"), encoding="utf-8")
        (target / "PROJECT_RULES.md").unlink()
        (target / "PROJECT_RULES.md").symlink_to(real_rules)

        report = checker.check_target_readiness(target)

        self.assertEqual(report["result"], "READY")
        self.assertTrue(report["checks"]["no_root_escaping_symlinks"])
        self.assertTrue(report["claude_ready"])
        self.assertTrue(report["codex_ready"])

    # root containment must be checked before file existence or file-type
    # acceptance can hide an escaping path: a candidate link that traverses
    # a symlinked external directory to a terminal file that does not
    # exist there must still be detected as a root escape, and a second,
    # valid same-category link must not hide it
    def test_external_directory_symlink_with_nonexistent_terminal_detected_as_escape(self) -> None:
        marker = "EXTERNAL-SECRET-MARKER-VALIDATION-DIR"
        external_root = pathlib.Path(self._tmp.name).parent / f"external-dir-{id(self)}"
        external_root.mkdir(exist_ok=True)
        self.addCleanup(shutil.rmtree, external_root, True)
        # a decoy file in the external directory, under a name never
        # requested by the broken link, proving nothing in that directory
        # is ever read or exposed
        (external_root / "unrelated.md").write_text(f"# Unrelated\n\n{marker}\n", encoding="utf-8")

        def mutate(files):
            files["PROJECT_RULES.md"] = (
                "# Repository Rules\n\n"
                "- [core/SECURITY_BOUNDARIES.md](core/SECURITY_BOUNDARIES.md)\n"
                "- [broken-validation](linked-external-validation-dir/does-not-exist-validation.md)\n"
                "- [core/VALIDATION.md](core/VALIDATION.md)\n"
                "- [core/DELIVERY.md](core/DELIVERY.md)\n"
            )

        target = self._build(mutate=mutate)
        (target / "linked-external-validation-dir").symlink_to(external_root)
        before_external = self._snapshot(external_root)
        before_target = self._snapshot(target)

        report = checker.check_target_readiness(target)

        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["no_root_escaping_symlinks"])
        self.assertFalse(report["claude_ready"])
        self.assertFalse(report["codex_ready"])
        # the second, valid core/VALIDATION.md link in the same category
        # must not hide the escape reported above
        self.assertTrue(
            any("validation" in d.lower() and "outside target-root" in d for d in report["diagnostics"])
        )
        rendered = checker.render_report(report)
        self.assertNotIn(marker, rendered)
        self.assertNotIn(str(external_root), rendered)
        self.assertEqual(self._snapshot(external_root), before_external)
        self.assertEqual(self._snapshot(target), before_target)

    # claude_ready/codex_ready must not be true from entry-file presence
    # alone when shared mandatory requirements are unmet
    def test_agent_ready_false_when_entry_present_but_shared_requirements_fail(self) -> None:
        def mutate(files):
            del files["core/SECURITY_BOUNDARIES.md"]

        target = self._build(mutate=mutate, entry_points="claude-only")
        report = checker.check_target_readiness(target)

        self.assertTrue(report["checks"]["claude_entry_present"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["claude_ready"])
        self.assertFalse(report["codex_ready"])


class AuthorityReferenceInertContextTests(ReadinessFixtureMixin, unittest.TestCase):
    """Only live structural links may participate in authority conflicts."""

    def _assert_inert_other_rules_name_does_not_contradict(self, inert: str) -> None:
        def mutate(files):
            files["AGENTS.md"] += f"\n{inert}\n"

        target = self._build(mutate=mutate, entry_points="both")
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "READY")
        self.assertTrue(report["checks"]["no_contradictory_authority"])

    def test_fenced_code_authority_example_is_inert(self) -> None:
        self._assert_inert_other_rules_name_does_not_contradict(
            "```markdown\n[old rules](OTHER_RULES.md)\n```"
        )

    def test_inline_code_authority_example_is_inert(self) -> None:
        self._assert_inert_other_rules_name_does_not_contradict("`[old rules](OTHER_RULES.md)`")

    def test_html_comment_authority_example_is_inert(self) -> None:
        self._assert_inert_other_rules_name_does_not_contradict("<!-- [old rules](OTHER_RULES.md) -->")

    def test_inert_prose_filename_is_not_an_authority_reference(self) -> None:
        self._assert_inert_other_rules_name_does_not_contradict("The retired OTHER_RULES.md is historical only.")

    def test_same_live_authority_remains_ready(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex\n\n[shared](PROJECT_RULES.md#authority)\n"
            files["CLAUDE.md"] = "# Claude\n\n[shared](PROJECT_RULES.md)\n"

        target = self._build(mutate=mutate, entry_points="both")
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "READY")
        self.assertTrue(report["checks"]["no_contradictory_authority"])

    def test_different_live_authorities_remain_not_ready(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex\n\n[other](OTHER_RULES.md)\n"
            files["OTHER_RULES.md"] = "# Other\n"

        target = self._build(mutate=mutate, entry_points="both")
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["no_contradictory_authority"])


class ReadinessMarkerContractTests(ReadinessFixtureMixin, unittest.TestCase):
    """The checker must never infer readiness from prose keywords such as
    "focused", "broad", "Ready", or "merge"; it must require the exact
    canonical `<!-- direct-agent-readiness:KEY=VALUE -->` marker."""

    # 1. an affirmative, valid declaration remains READY (already the
    # default fixture's shape; asserted explicitly here for this contract)
    def test_affirmative_marker_declaration_remains_ready(self) -> None:
        target = self._build()
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "READY")
        self.assertTrue(report["checks"]["focused_validation_declared"])
        self.assertTrue(report["checks"]["broad_validation_declared"])
        self.assertTrue(report["checks"]["high_risk_approval_declared"])

    # 2. explicitly unsafe prose ("never perform ... validation") without
    # the canonical marker is NOT_READY, not READY-by-keyword-presence
    def test_unsafe_validation_prose_without_marker_not_ready(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = UNSAFE_NO_VALIDATION_DOC

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])

    # 3. explicitly unsafe prose ("agents may mark Ready and merge
    # without approval") without the canonical marker is NOT_READY
    def test_unsafe_delivery_prose_without_marker_not_ready(self) -> None:
        def mutate(files):
            files["core/DELIVERY.md"] = UNSAFE_NO_APPROVAL_DOC

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["high_risk_approval_declared"])

    # 4. a missing declaration (marker entirely absent) is NOT_READY
    def test_missing_marker_declaration_not_ready(self) -> None:
        def mutate(files):
            files["core/DELIVERY.md"] = "# Delivery\n\nReady와 merge는 사용자 승인이 필요합니다.\n"

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["high_risk_approval_declared"])

    # 5. a malformed declaration (invalid value, not a recognized marker)
    # is treated as not declared, not as an approximate match
    def test_malformed_marker_declaration_not_ready(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = (
                "# Validation\n\n"
                "<!-- direct-agent-readiness:focused-validation=maybe -->\n"
                "<!-- direct-agent-readiness:broad-validation=sometimes -->\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])

    # 6. a contradictory duplicate declaration (same key, different
    # values) is NOT_READY, distinct from a simply-missing declaration
    def test_contradictory_duplicate_marker_not_ready(self) -> None:
        def mutate(files):
            files["core/DELIVERY.md"] = (
                "# Delivery\n\n"
                "<!-- direct-agent-readiness:ready-approval=user-controlled -->\n"
                "<!-- direct-agent-readiness:ready-approval=agent-controlled -->\n"
                "<!-- direct-agent-readiness:merge-approval=user-controlled -->\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["checks"]["high_risk_approval_declared"])
        self.assertTrue(any("conflicting values" in d for d in report["diagnostics"]))

    # 7. prose language surrounding the exact declaration does not affect
    # the result: English prose with the same markers remains READY
    def test_prose_language_around_marker_does_not_affect_result(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = (
                "# Validation\n\n"
                "This document is intentionally written in a different "
                "language than the default fixture to prove the marker "
                "itself, not the surrounding prose language, determines "
                "the result.\n\n"
                "<!-- direct-agent-readiness:focused-validation=true -->\n"
                "<!-- direct-agent-readiness:broad-validation=not-applicable -->\n"
            )
            files["core/DELIVERY.md"] = (
                "# Delivery\n\n"
                "Also written in English on purpose.\n\n"
                "<!-- direct-agent-readiness:ready-approval=user-controlled -->\n"
                "<!-- direct-agent-readiness:merge-approval=user-controlled -->\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "READY")

    # 8. the exact marker never requires reading outside target-root and
    # never exposes anything secret-like; it is a fixed, tiny ASCII token
    # matched purely structurally against files already inside the root
    def test_marker_declaration_is_self_contained_within_root(self) -> None:
        target = self._build()
        report = checker.check_target_readiness(target)
        self.assertEqual(report["result"], "READY")
        # no diagnostic is needed for a fully valid target, and the marker
        # match itself never depends on anything outside the fixture root
        self.assertEqual(report["diagnostics"], [])
        self.assertEqual(report["target_root"], str(target))


class LinkInertContextTests(ReadinessFixtureMixin, unittest.TestCase):
    """Structural Markdown-link discovery must recognize actual Markdown
    links only: link-shaped text inside inline code, fenced code blocks,
    HTML comments, or as a Markdown image destination must never be
    discovered as a live link, in any of the five link relationships this
    checker inspects."""

    # 1. a normal Markdown link outside any inert context is accepted
    # (positive control; already implicit in the default fixture)
    def test_normal_link_outside_inert_contexts_accepted(self) -> None:
        target = self._build(entry_points="both")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["claude_rule_entry_referenced"])
        self.assertTrue(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "READY")

    # 2. a PROJECT_RULES.md link inside inline code is rejected
    def test_rule_reference_inside_inline_code_rejected(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n`[rules](PROJECT_RULES.md)`\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["codex_ready"])

    # 3. a PROJECT_RULES.md link inside an HTML comment is rejected
    def test_rule_reference_inside_html_comment_rejected(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n<!-- [rules](PROJECT_RULES.md) -->\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["codex_ready"])

    # 4. a PROJECT_RULES.md image destination is rejected
    def test_rule_reference_as_image_destination_rejected(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n![example](PROJECT_RULES.md)\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["codex_ready"])

    # same three inert-context cases for CLAUDE.md
    def test_rule_reference_inside_inline_code_rejected_claude(self) -> None:
        def mutate(files):
            files["CLAUDE.md"] = "# Claude Guide\n\n`[rules](PROJECT_RULES.md)`\n"

        target = self._build(mutate=mutate, entry_points="claude-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["claude_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["claude_ready"])

    def test_rule_reference_inside_html_comment_rejected_claude(self) -> None:
        def mutate(files):
            files["CLAUDE.md"] = "# Claude Guide\n\n<!-- [rules](PROJECT_RULES.md) -->\n"

        target = self._build(mutate=mutate, entry_points="claude-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["claude_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["claude_ready"])

    def test_rule_reference_as_image_destination_rejected_claude(self) -> None:
        def mutate(files):
            files["CLAUDE.md"] = "# Claude Guide\n\n![example](PROJECT_RULES.md)\n"

        target = self._build(mutate=mutate, entry_points="claude-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["claude_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["claude_ready"])

    # 5. equivalent inert-context cases for the safety, validation, and
    # delivery links discovered from PROJECT_RULES.md
    def test_safety_validation_delivery_links_inside_inline_code_rejected(self) -> None:
        def mutate(files):
            files["PROJECT_RULES.md"] = (
                "# Repository Rules\n\n"
                "`- [core/SECURITY_BOUNDARIES.md](core/SECURITY_BOUNDARIES.md)`\n"
                "`- [core/VALIDATION.md](core/VALIDATION.md)`\n"
                "`- [core/DELIVERY.md](core/DELIVERY.md)`\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["safety_boundaries_declared"])
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertFalse(report["checks"]["high_risk_approval_declared"])
        self.assertEqual(report["result"], "NOT_READY")

    def test_safety_validation_delivery_links_inside_html_comment_rejected(self) -> None:
        def mutate(files):
            files["PROJECT_RULES.md"] = (
                "# Repository Rules\n\n"
                "<!-- - [core/SECURITY_BOUNDARIES.md](core/SECURITY_BOUNDARIES.md) -->\n"
                "<!-- - [core/VALIDATION.md](core/VALIDATION.md) -->\n"
                "<!-- - [core/DELIVERY.md](core/DELIVERY.md) -->\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["safety_boundaries_declared"])
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertFalse(report["checks"]["high_risk_approval_declared"])
        self.assertEqual(report["result"], "NOT_READY")

    def test_safety_validation_delivery_links_as_image_destinations_rejected(self) -> None:
        def mutate(files):
            files["PROJECT_RULES.md"] = (
                "# Repository Rules\n\n"
                "- ![security](core/SECURITY_BOUNDARIES.md)\n"
                "- ![validation](core/VALIDATION.md)\n"
                "- ![delivery](core/DELIVERY.md)\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["safety_boundaries_declared"])
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertFalse(report["checks"]["high_risk_approval_declared"])
        self.assertEqual(report["result"], "NOT_READY")


class InlineCodeAndCommentBoundaryTests(ReadinessFixtureMixin, unittest.TestCase):
    """Multi-backtick inline code spans (delimited by a run of N backticks,
    closed only by a run of exactly N backticks) and HTML comments (closed
    on one line, closed across multiple lines, or left unterminated
    through end-of-document) must be inert for structural Markdown-link
    discovery, without affecting canonical readiness-marker parsing."""

    # 1. a valid single-backtick inline code link is ignored
    def test_single_backtick_code_link_ignored(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n`[rules](PROJECT_RULES.md)`\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    # 2. a valid double-backtick inline code link is ignored
    def test_double_backtick_code_link_ignored(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n``[rules](PROJECT_RULES.md)``\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    # 3. a valid triple-backtick inline code span used inline (not alone at
    # the start of a line) is ignored, without being confused with a block
    # fence — the fence detector only recognizes a fence opener at the
    # start of a line, so a mid-line triple-backtick run must fall through
    # to inline-code handling instead
    def test_triple_backtick_inline_code_link_ignored_not_confused_with_fence(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\nExample: ```[rules](PROJECT_RULES.md)``` end\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    # 4. a shorter backtick run inside a longer-delimited span does not
    # close it: the whole double-backtick span, including its nested
    # single-backtick-wrapped substring, stays one inert span
    def test_shorter_backtick_run_inside_longer_span_does_not_close_it(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n``[rules](`PROJECT_RULES.md`)``\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    # 5. a valid ordinary link immediately before or after a code span is
    # still discovered
    def test_valid_link_around_code_span_still_discovered(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = (
                "# Codex Guide\n\n"
                "[rules](PROJECT_RULES.md) `not-a-link` and again "
                "[still rules](PROJECT_RULES.md)\n"
            )

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "READY")

    # 6. a closed single-line HTML comment link is ignored (positive
    # control; already covered in LinkInertContextTests, reasserted here
    # alongside the other comment-boundary cases for this contract)
    def test_closed_single_line_html_comment_link_ignored(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n<!-- [rules](PROJECT_RULES.md) -->\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    # 7. a closed multi-line HTML comment link is ignored
    def test_closed_multi_line_html_comment_link_ignored(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = (
                "# Codex Guide\n\n"
                "<!--\n"
                "[rules](PROJECT_RULES.md)\n"
                "-->\n"
            )

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    # 8. a link after an unterminated HTML-comment opener remains ignored
    # through end-of-document, for all five structural link relationships
    def test_link_after_unterminated_html_comment_ignored_agents(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n<!-- never closes\n[rules](PROJECT_RULES.md)\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    def test_link_after_unterminated_html_comment_ignored_claude(self) -> None:
        def mutate(files):
            files["CLAUDE.md"] = "# Claude Guide\n\n<!-- never closes\n[rules](PROJECT_RULES.md)\n"

        target = self._build(mutate=mutate, entry_points="claude-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["claude_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    # 9. the equivalent unterminated-comment case for the safety,
    # validation, and delivery links discovered from PROJECT_RULES.md,
    # confirming all five relationships use the corrected shared view
    def test_safety_validation_delivery_links_after_unterminated_html_comment_ignored(self) -> None:
        def mutate(files):
            files["PROJECT_RULES.md"] = (
                "# Repository Rules\n\n"
                "<!-- everything below is commented out and never closes\n"
                "- [core/SECURITY_BOUNDARIES.md](core/SECURITY_BOUNDARIES.md)\n"
                "- [core/VALIDATION.md](core/VALIDATION.md)\n"
                "- [core/DELIVERY.md](core/DELIVERY.md)\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["safety_boundaries_declared"])
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertFalse(report["checks"]["high_risk_approval_declared"])
        self.assertEqual(report["result"], "NOT_READY")

    # 10. readiness markers outside fenced blocks continue to be
    # recognized: the inert-context stripping in this task applies only to
    # structural link discovery, never to marker parsing
    def test_readiness_markers_outside_fences_still_recognized(self) -> None:
        target = self._build(entry_points="both")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["focused_validation_declared"])
        self.assertTrue(report["checks"]["broad_validation_declared"])
        self.assertTrue(report["checks"]["high_risk_approval_declared"])
        self.assertEqual(report["result"], "READY")

    # 11. this repository remains READY with both agent-ready fields true
    def test_this_repository_remains_ready(self) -> None:
        report = checker.check_target_readiness(REPO_ROOT)
        self.assertEqual(report["result"], "READY")
        self.assertTrue(report["claude_ready"])
        self.assertTrue(report["codex_ready"])


class BacktickRunScannerTests(ReadinessFixtureMixin, unittest.TestCase):
    """The inline-code stripper is a deterministic, bounded scanner (not a
    backtracking regex) that processes backticks as maximal consecutive
    runs: a maximal run of length N is closed only by the first later
    maximal run of exactly length N on the same line. A backtracking regex
    built around a backreference can fail here — when the full-length
    close search fails, the engine backtracks the opening group down to a
    shorter length, and that shorter length can then spuriously match
    against a mere prefix of a longer, unrelated run. This class proves
    that failure mode is gone."""

    # 1. the exact regression line remains fully inert: outer single-
    # backtick delimiters, with an inner double-backtick run as content
    def test_exact_regression_line_remains_inert(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n`[rules](PROJECT_RULES.md) `` `\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["codex_ready"])

    # 2. a valid single-backtick span containing a double run remains inert
    def test_single_backtick_span_containing_double_run_inert(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n`[rules](PROJECT_RULES.md) `` more`\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    # 3. a valid single-backtick span containing a triple run remains inert
    def test_single_backtick_span_containing_triple_run_inert(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n`[rules](PROJECT_RULES.md) ``` more`\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    # 4. a valid double-backtick span containing a single run remains inert
    def test_double_backtick_span_containing_single_run_inert(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n``[rules](PROJECT_RULES.md) ` more``\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    # 5. a valid double-backtick span containing a triple run remains inert
    def test_double_backtick_span_containing_triple_run_inert(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n``[rules](PROJECT_RULES.md) ``` more``\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    # 6. a valid triple-backtick span containing both shorter and longer
    # runs remains inert
    def test_triple_backtick_span_containing_shorter_and_longer_runs_inert(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = (
                "# Codex Guide\n\n"
                "```[rules](PROJECT_RULES.md) ` and ```` more```\n"
            )

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    # 7. a longer opening run cannot backtrack into a shorter delimiter:
    # a double-backtick opener with no later double-length run (only a
    # triple appears) stays unmatched, so the link after it is still a
    # live, discoverable (unclosed) markdown link — not silently
    # swallowed by a spurious partial-run close
    def test_longer_opening_run_cannot_backtrack_into_shorter_delimiter(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = (
                "# Codex Guide\n\n"
                "``stray opener ``` end\n\n"
                "[rules](PROJECT_RULES.md)\n"
            )

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "READY")

    # 8. a longer closing run cannot be consumed partially as a shorter
    # delimiter: a single-backtick opener with only a later triple-run
    # (no standalone single) stays unmatched, so a link written after
    # that triple run is still discoverable as a live link
    def test_longer_closing_run_cannot_be_partially_consumed(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = (
                "# Codex Guide\n\n"
                "`stray opener ``` [rules](PROJECT_RULES.md)\n"
            )

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "READY")

    # 9. an unmatched opening run remains ordinary text, and a live link
    # elsewhere in the document is still discovered
    def test_unmatched_opening_run_remains_ordinary_text(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\nstray ` backtick\n\n[rules](PROJECT_RULES.md)\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "READY")

    # 10. a live Markdown link outside code remains discoverable
    def test_live_link_outside_code_remains_discoverable(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n[rules](PROJECT_RULES.md) `code`\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "READY")

    # 11. the corrected scanner applies to both an entry-adapter
    # relationship (CLAUDE.md) and the PROJECT_RULES.md policy-link
    # relationships (safety, validation, delivery)
    def test_corrected_scanner_applies_to_claude_entry_and_policy_links(self) -> None:
        def mutate(files):
            files["CLAUDE.md"] = "# Claude Guide\n\n`[rules](PROJECT_RULES.md) `` `\n"

        target = self._build(mutate=mutate, entry_points="claude-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["claude_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["claude_ready"])

    def test_corrected_scanner_applies_to_policy_links(self) -> None:
        def mutate(files):
            files["PROJECT_RULES.md"] = (
                "# Repository Rules\n\n"
                "`- [core/SECURITY_BOUNDARIES.md](core/SECURITY_BOUNDARIES.md) `` `\n"
                "`- [core/VALIDATION.md](core/VALIDATION.md) `` `\n"
                "`- [core/DELIVERY.md](core/DELIVERY.md) `` `\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["safety_boundaries_declared"])
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertFalse(report["checks"]["high_risk_approval_declared"])
        self.assertEqual(report["result"], "NOT_READY")

    # 12. this repository remains READY with claude_ready and codex_ready
    # both true
    def test_this_repository_remains_ready(self) -> None:
        report = checker.check_target_readiness(REPO_ROOT)
        self.assertEqual(report["result"], "READY")
        self.assertTrue(report["claude_ready"])
        self.assertTrue(report["codex_ready"])


class EscapedMarkdownLinkTests(ReadinessFixtureMixin, unittest.TestCase):
    """P1 finding: exclude backslash-escaped Markdown links. A candidate
    opening `[` preceded by an odd-length run of consecutive backslashes
    is escaped and must never satisfy any structural link relationship;
    an even-length preceding backslash run does not escape it."""

    # direct helper-level parity tests
    def test_helper_odd_length_backslash_run_is_escaped(self) -> None:
        self.assertTrue(checker._is_backslash_escaped("\\[rules](x)", 1))
        self.assertTrue(checker._is_backslash_escaped("\\\\\\[rules](x)", 3))

    def test_helper_even_length_backslash_run_is_not_escaped(self) -> None:
        self.assertFalse(checker._is_backslash_escaped("[rules](x)", 0))
        self.assertFalse(checker._is_backslash_escaped("\\\\[rules](x)", 2))
        self.assertFalse(checker._is_backslash_escaped("\\\\\\\\[rules](x)", 4))

    # 1. AGENTS.md containing only an escaped link must be NOT_READY
    def test_escaped_link_in_agents_md_not_ready(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n\\[rules](PROJECT_RULES.md)\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["codex_ready"])

    # 2. the equivalent CLAUDE.md case must be NOT_READY
    def test_escaped_link_in_claude_md_not_ready(self) -> None:
        def mutate(files):
            files["CLAUDE.md"] = "# Claude Guide\n\n\\[rules](PROJECT_RULES.md)\n"

        target = self._build(mutate=mutate, entry_points="claude-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["claude_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["claude_ready"])

    # 3. escaped safety, validation, and delivery link-shaped text in
    # PROJECT_RULES.md satisfies none of those three relationships
    def test_escaped_policy_links_satisfy_nothing(self) -> None:
        def mutate(files):
            files["PROJECT_RULES.md"] = (
                "# Repository Rules\n\n"
                "\\- \\[core/SECURITY_BOUNDARIES.md](core/SECURITY_BOUNDARIES.md)\n"
                "\\- \\[core/VALIDATION.md](core/VALIDATION.md)\n"
                "\\- \\[core/DELIVERY.md](core/DELIVERY.md)\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["safety_boundaries_declared"])
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertFalse(report["checks"]["high_risk_approval_declared"])
        self.assertEqual(report["result"], "NOT_READY")

    # 4. an odd-length preceding backslash run escapes the opening bracket
    # (end-to-end, three backslashes)
    def test_triple_backslash_escapes_link(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n\\\\\\[rules](PROJECT_RULES.md)\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")

    # 5. an even-length preceding backslash run does not escape the
    # opening bracket (end-to-end, two backslashes: a literal escaped
    # backslash followed by a live, unescaped link)
    def test_double_backslash_does_not_escape_link(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = "# Codex Guide\n\n\\\\[rules](PROJECT_RULES.md)\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "READY")

    # 6. a normal, unescaped link remains accepted (positive control)
    def test_normal_unescaped_link_accepted(self) -> None:
        target = self._build(entry_points="both")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["claude_rule_entry_referenced"])
        self.assertTrue(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "READY")


class OuterHtmlCommentMarkerTests(ReadinessFixtureMixin, unittest.TestCase):
    """P1 finding: ignore canonical readiness markers nested inside an
    already-open outer HTML comment. A marker-shaped line is a live
    declaration only when it is itself a complete, self-contained HTML
    comment — not when it is actually rendered as part of a larger,
    already-open surrounding comment."""

    # 1. validation markers nested after a multiline outer HTML-comment
    # opener are ignored. Each key is nested inside its own separate outer
    # comment block: a real HTML/Markdown renderer closes a comment at the
    # first later `-->` it finds, so stacking two markers inside a single
    # unclosed opener would let the second marker's own closing delimiter
    # prematurely close the outer comment and become its own, separate,
    # genuinely-standalone (and therefore legitimately visible) comment —
    # that is correct behavior, not a leak, so this fixture avoids that
    # shape and instead nests one marker per outer block to test hiding
    # for both keys independently.
    def test_nested_validation_markers_after_multiline_outer_comment_ignored(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = (
                "# Validation\n\n"
                "<!-- commented-out focused-validation example\n"
                "<!-- direct-agent-readiness:focused-validation=true -->\n"
                "-->\n"
                "<!-- commented-out broad-validation example\n"
                "<!-- direct-agent-readiness:broad-validation=required -->\n"
                "-->\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertEqual(report["result"], "NOT_READY")

    # 2. delivery markers nested after a multiline outer HTML-comment
    # opener are ignored (same one-marker-per-outer-block shape as above)
    def test_nested_delivery_markers_after_multiline_outer_comment_ignored(self) -> None:
        def mutate(files):
            files["core/DELIVERY.md"] = (
                "# Delivery\n\n"
                "<!-- commented-out ready-approval example\n"
                "<!-- direct-agent-readiness:ready-approval=user-controlled -->\n"
                "-->\n"
                "<!-- commented-out merge-approval example\n"
                "<!-- direct-agent-readiness:merge-approval=user-controlled -->\n"
                "-->\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["high_risk_approval_declared"])
        self.assertEqual(report["result"], "NOT_READY")

    # 3. markers after an unterminated outer HTML comment are ignored
    # through end of document — including a marker whose own line would
    # otherwise look self-closing, since it is never actually reached as
    # a fresh top-level comment while the true outer opener remains the
    # first, and only, opener with no `-->` anywhere in the document
    def test_markers_after_unterminated_outer_comment_ignored(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = (
                "# Validation\n\n"
                "<!-- this comment never closes\n"
                "still no closing delimiter anywhere below\n"
                "direct-agent-readiness:focused-validation=true is only prose here\n"
                "<!-- direct-agent-readiness:broad-validation=required is also just prose\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertEqual(report["result"], "NOT_READY")

    # 4. a valid standalone marker after a previously closed outer HTML
    # comment is accepted
    def test_standalone_marker_after_previously_closed_comment_accepted(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = (
                "# Validation\n\n"
                "<!-- an unrelated, ordinary note -->\n"
                "<!-- direct-agent-readiness:focused-validation=true -->\n"
                "<!-- direct-agent-readiness:broad-validation=required -->\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["focused_validation_declared"])
        self.assertTrue(report["checks"]["broad_validation_declared"])
        self.assertEqual(report["result"], "READY")

    # 5. a hidden marker with a conflicting value does not create a false
    # duplicate/contradictory-marker result against a real, visible marker
    def test_hidden_marker_does_not_cause_false_contradiction(self) -> None:
        def mutate(files):
            files["core/DELIVERY.md"] = (
                "# Delivery\n\n"
                "<!-- example only, do not use as a real declaration\n"
                "<!-- direct-agent-readiness:ready-approval=agent-controlled -->\n"
                "-->\n"
                "<!-- direct-agent-readiness:ready-approval=user-controlled -->\n"
                "<!-- direct-agent-readiness:merge-approval=user-controlled -->\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["high_risk_approval_declared"])
        self.assertEqual(report["result"], "READY")
        self.assertFalse(any("conflicting values" in d for d in report["diagnostics"]))

    # 6. normal standalone validation and delivery markers remain accepted
    # (positive control; already implicit in the default fixture)
    def test_normal_standalone_markers_remain_accepted(self) -> None:
        target = self._build(entry_points="both")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["focused_validation_declared"])
        self.assertTrue(report["checks"]["broad_validation_declared"])
        self.assertTrue(report["checks"]["high_risk_approval_declared"])
        self.assertEqual(report["result"], "READY")

    # 7. fenced-marker behavior remains unchanged: a marker inside a
    # fenced code example is still ignored
    def test_fenced_marker_behavior_unchanged(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = (
                "# Validation\n\n"
                "```\n"
                "<!-- direct-agent-readiness:focused-validation=true -->\n"
                "<!-- direct-agent-readiness:broad-validation=required -->\n"
                "```\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertEqual(report["result"], "NOT_READY")

    # 8. this repository still reports READY with both agent-ready fields
    # true
    def test_this_repository_remains_ready(self) -> None:
        report = checker.check_target_readiness(REPO_ROOT)
        self.assertEqual(report["result"], "READY")
        self.assertTrue(report["claude_ready"])
        self.assertTrue(report["codex_ready"])


class RuleEntryExactReferenceTests(ReadinessFixtureMixin, unittest.TestCase):
    """The authoritative rule entry must be referenced by its exact
    top-level filename as a markdown link target; near-miss filenames must
    never count as a valid reference, even though they contain the
    substring `PROJECT_RULES.md`."""

    # 1. the exact reference is accepted (already implicit in the default
    # fixture; asserted explicitly here as the positive control)
    def test_exact_reference_accepted(self) -> None:
        target = self._build(entry_points="both")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["claude_rule_entry_referenced"])
        self.assertTrue(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "READY")

    def _assert_lookalike_rejected(self, wrong_name: str) -> None:
        def mutate(files):
            files["AGENTS.md"] = f"# Codex Guide\n\n먼저 [{wrong_name}]({wrong_name})를 읽습니다.\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["codex_ready"])

    # 2. a legacy-looking name is rejected
    def test_old_prefixed_lookalike_rejected(self) -> None:
        self._assert_lookalike_rejected("OLD_PROJECT_RULES.md")

    # 3. a backup-suffixed name is rejected (this is exactly the case a
    # `\bPROJECT_RULES\.md\b` word-boundary regex would still accept,
    # since `.` is not a word character)
    def test_backup_suffixed_lookalike_rejected(self) -> None:
        self._assert_lookalike_rejected("PROJECT_RULES.md.backup")

    # 4. a differently-prefixed name is rejected (this is exactly the case
    # a `\bPROJECT_RULES\.md\b` word-boundary regex would still accept,
    # since `_` is a word character and provides no boundary)
    def test_my_prefixed_lookalike_rejected(self) -> None:
        self._assert_lookalike_rejected("MY_PROJECT_RULES.md")

    # 5. a nested path with the correct basename is rejected: the
    # reference must target the top-level file exactly
    def test_nested_path_lookalike_rejected(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = (
                "# Codex Guide\n\n먼저 [docs/PROJECT_RULES.md](docs/PROJECT_RULES.md)를 읽습니다.\n"
            )
            files["docs/PROJECT_RULES.md"] = "# Nested Rules\n"

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["codex_ready"])

    # a present-but-unreferenced adapter (referencing a lookalike instead
    # of the real rule entry) prevents checker-level READY even when the
    # other adapter is fully valid
    def test_present_but_unreferenced_codex_prevents_ready(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = (
                "# Codex Guide\n\n먼저 [OLD_PROJECT_RULES.md](OLD_PROJECT_RULES.md)를 읽습니다.\n"
            )

        target = self._build(mutate=mutate, entry_points="both")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["claude_rule_entry_referenced"])
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertFalse(report["checks"]["rule_entry_referenced_by_entry_points"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["claude_ready"])
        self.assertFalse(report["codex_ready"])


class ReadinessFenceMarkerTests(ReadinessFixtureMixin, unittest.TestCase):
    """A canonical readiness marker inside a fenced Markdown code example
    (shown to illustrate the convention to a human reader) must never count
    as a live declaration; the same marker outside any fence must still be
    recognized exactly as documented."""

    # 1. a marker outside any fence is recognized (positive control,
    # already implicit in the default fixture)
    def test_marker_outside_fence_recognized(self) -> None:
        target = self._build(entry_points="both")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["broad_validation_declared"])
        self.assertEqual(report["result"], "READY")

    # 2. a marker inside a closed backtick fence is ignored
    def test_marker_inside_backtick_fence_ignored(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = (
                "# Validation\n\n"
                "Example of the marker convention:\n\n"
                "```\n"
                "<!-- direct-agent-readiness:focused-validation=true -->\n"
                "<!-- direct-agent-readiness:broad-validation=required -->\n"
                "```\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertEqual(report["result"], "NOT_READY")

    # 3. a marker inside a closed tilde fence is ignored
    def test_marker_inside_tilde_fence_ignored(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = (
                "# Validation\n\n"
                "Example of the marker convention:\n\n"
                "~~~\n"
                "<!-- direct-agent-readiness:focused-validation=true -->\n"
                "<!-- direct-agent-readiness:broad-validation=required -->\n"
                "~~~\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertEqual(report["result"], "NOT_READY")

    # 4. a marker after an unterminated fence (no closing delimiter to end
    # of document) is ignored
    def test_marker_after_unterminated_fence_ignored(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = (
                "# Validation\n\n"
                "Example of the marker convention (fence never closes):\n\n"
                "```\n"
                "<!-- direct-agent-readiness:focused-validation=true -->\n"
                "<!-- direct-agent-readiness:broad-validation=required -->\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertEqual(report["result"], "NOT_READY")


class ReadinessFenceClosingTests(ReadinessFixtureMixin, unittest.TestCase):
    """A fenced Markdown block may be closed only by a valid closing
    delimiter: same fence character, at least as many fence characters as
    the opener, and nothing but trailing whitespace after them. A line
    that merely starts with fence characters but has trailing non-
    whitespace content (a fence-*opener* for a nested info string, not a
    delimiter) must never close an already-open fence."""

    # 1. a normal valid closing fence (same length, same character) closes
    # the block, so a marker after it is recognized again
    def test_normal_valid_closing_fence_closes_block(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = (
                "# Validation\n\n"
                "```\n"
                "example only, ignored\n"
                "```\n"
                "<!-- direct-agent-readiness:focused-validation=true -->\n"
                "<!-- direct-agent-readiness:broad-validation=required -->\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["focused_validation_declared"])
        self.assertTrue(report["checks"]["broad_validation_declared"])
        self.assertEqual(report["result"], "READY")

    # 2. a longer closing fence (more backticks than the opener) also
    # validly closes the block
    def test_longer_closing_fence_closes_block(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = (
                "# Validation\n\n"
                "```\n"
                "example only, ignored\n"
                "`````\n"
                "<!-- direct-agent-readiness:focused-validation=true -->\n"
                "<!-- direct-agent-readiness:broad-validation=required -->\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["focused_validation_declared"])
        self.assertTrue(report["checks"]["broad_validation_declared"])
        self.assertEqual(report["result"], "READY")

    # 3. a pseudo-close line with trailing non-whitespace content after
    # the fence characters does not close the fence
    def test_pseudo_close_with_trailing_content_does_not_close(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = (
                "# Validation\n\n"
                "```\n"
                "```not-a-close\n"
                "<!-- direct-agent-readiness:focused-validation=true -->\n"
                "<!-- direct-agent-readiness:broad-validation=required -->\n"
                "```\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertEqual(report["result"], "NOT_READY")

    # 4. a marker following such a pseudo-close remains inside the
    # original fence and is never recognized as a live declaration
    def test_marker_following_pseudo_close_remains_ignored(self) -> None:
        def mutate(files):
            files["core/VALIDATION.md"] = (
                "# Validation\n\n"
                "```\n"
                "```still-inside-the-fence\n"
                "<!-- direct-agent-readiness:broad-validation=required -->\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertEqual(report["result"], "NOT_READY")


class FencedLinkDiscoveryTests(ReadinessFixtureMixin, unittest.TestCase):
    """Structural Markdown-link discovery must ignore fenced code
    examples, using the same deterministic fence-aware text view as marker
    parsing: a link appearing only inside a fenced example must never
    satisfy readiness, while a valid link outside any fence continues to
    work."""

    # 1. a PROJECT_RULES.md link appearing only in a fenced example inside
    # AGENTS.md is rejected as a reference
    def test_rule_reference_inside_agents_md_fence_rejected(self) -> None:
        def mutate(files):
            files["AGENTS.md"] = (
                "# Codex Guide\n\n"
                "Example only:\n\n"
                "```\n"
                "[PROJECT_RULES.md](PROJECT_RULES.md)\n"
                "```\n"
            )

        target = self._build(mutate=mutate, entry_points="codex-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["codex_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["codex_ready"])

    # 2. the equivalent case for CLAUDE.md
    def test_rule_reference_inside_claude_md_fence_rejected(self) -> None:
        def mutate(files):
            files["CLAUDE.md"] = (
                "# Claude Guide\n\n"
                "Example only:\n\n"
                "```\n"
                "[PROJECT_RULES.md](PROJECT_RULES.md)\n"
                "```\n"
            )

        target = self._build(mutate=mutate, entry_points="claude-only")
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["claude_rule_entry_referenced"])
        self.assertEqual(report["result"], "NOT_READY")
        self.assertFalse(report["claude_ready"])

    # 3. safety, validation, and delivery links appearing only inside a
    # fenced example in PROJECT_RULES.md do not satisfy readiness
    def test_safety_validation_delivery_links_inside_fence_rejected(self) -> None:
        def mutate(files):
            files["PROJECT_RULES.md"] = (
                "# Repository Rules\n\n"
                "Example of the expected links (not live):\n\n"
                "```\n"
                "- [core/SECURITY_BOUNDARIES.md](core/SECURITY_BOUNDARIES.md)\n"
                "- [core/VALIDATION.md](core/VALIDATION.md)\n"
                "- [core/DELIVERY.md](core/DELIVERY.md)\n"
                "```\n"
            )

        target = self._build(mutate=mutate)
        report = checker.check_target_readiness(target)
        self.assertFalse(report["checks"]["safety_boundaries_declared"])
        self.assertFalse(report["checks"]["focused_validation_declared"])
        self.assertFalse(report["checks"]["broad_validation_declared"])
        self.assertFalse(report["checks"]["high_risk_approval_declared"])
        self.assertEqual(report["result"], "NOT_READY")

    # 4. valid links outside any fence continue to be accepted (positive
    # control; already implicit in the default fixture, asserted here
    # explicitly for this contract)
    def test_valid_links_outside_fence_accepted(self) -> None:
        target = self._build(entry_points="both")
        report = checker.check_target_readiness(target)
        self.assertTrue(report["checks"]["claude_rule_entry_referenced"])
        self.assertTrue(report["checks"]["codex_rule_entry_referenced"])
        self.assertTrue(report["checks"]["safety_boundaries_declared"])
        self.assertTrue(report["checks"]["focused_validation_declared"])
        self.assertTrue(report["checks"]["high_risk_approval_declared"])
        self.assertEqual(report["result"], "READY")


class SchemaAgentReadyInvariantTests(unittest.TestCase):
    """Independent, hand-constructed schema payloads (not generated by the
    checker) validated through this repository's actual schema-validation
    mechanism (`_validate_against_readiness_schema`, which walks the whole
    schema document — top-level constraints plus every `allOf` branch
    together), not a manually extracted fragment of any single branch."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = json.loads(READINESS_SCHEMA_PATH.read_text(encoding="utf-8"))

    def _errors(self, payload: dict) -> list:
        return _validate_against_readiness_schema(payload, self.schema)

    @staticmethod
    def _base_payload(**overrides) -> dict:
        checks = {
            "target_is_git_repository": True,
            "claude_entry_present": True,
            "codex_entry_present": True,
            "agent_entry_points_present": True,
            "authoritative_rule_entry_present": True,
            "claude_rule_entry_referenced": True,
            "codex_rule_entry_referenced": True,
            "rule_entry_referenced_by_entry_points": True,
            "safety_boundaries_declared": True,
            "focused_validation_declared": True,
            "broad_validation_declared": True,
            "high_risk_approval_declared": True,
            "no_unresolved_placeholders": True,
            "no_contradictory_authority": True,
            "no_root_escaping_symlinks": True,
        }
        checks.update(overrides.pop("checks", {}))
        payload = {
            "$schema": "../schemas/target-project-agent-readiness.schema.json",
            "schema_version": 1,
            "mode": "target-project-agent-readiness",
            "operation": "read-only",
            "target_root": "/tmp/example",
            "checks": checks,
            "claude_ready": True,
            "codex_ready": True,
            "result": "READY",
            "diagnostics": [],
            "read_only": True,
            "target_access_performed": True,
            "writes_performed": False,
        }
        payload.update(overrides)
        return payload

    # 1. the impossible combination (result READY, both agent-ready fields
    # false) is rejected by the real schema, not a hand-extracted anyOf
    def test_schema_rejects_ready_with_both_agents_false(self) -> None:
        impossible_payload = self._base_payload(claude_ready=False, codex_ready=False)
        self.assertTrue(self._errors(impossible_payload))

    # 2/3/4. valid Claude-only, Codex-only, and both-agent READY payloads
    # are accepted by the real schema (positive controls)
    def test_schema_accepts_claude_only_ready(self) -> None:
        payload = self._base_payload(
            claude_ready=True,
            codex_ready=False,
            checks={
                "codex_entry_present": False,
                "codex_rule_entry_referenced": False,
            },
        )
        self.assertEqual(self._errors(payload), [])

    def test_schema_accepts_codex_only_ready(self) -> None:
        payload = self._base_payload(
            claude_ready=False,
            codex_ready=True,
            checks={
                "claude_entry_present": False,
                "claude_rule_entry_referenced": False,
            },
        )
        self.assertEqual(self._errors(payload), [])

    def test_schema_accepts_both_agents_ready(self) -> None:
        payload = self._base_payload(claude_ready=True, codex_ready=True)
        self.assertEqual(self._errors(payload), [])

    # 5. a present-but-broken Codex adapter (entry present, unreferenced,
    # not ready) is invalid under result READY, even with Claude fully
    # valid: the coupling branches must reject this, not just the anyOf
    def test_schema_rejects_ready_with_present_but_broken_codex(self) -> None:
        payload = self._base_payload(
            claude_ready=True,
            codex_ready=False,
            checks={
                "codex_entry_present": True,
                "codex_rule_entry_referenced": False,
                "rule_entry_referenced_by_entry_points": False,
            },
        )
        self.assertTrue(self._errors(payload))

    # 6. the mirror case: a present-but-broken Claude adapter
    def test_schema_rejects_ready_with_present_but_broken_claude(self) -> None:
        payload = self._base_payload(
            claude_ready=False,
            codex_ready=True,
            checks={
                "claude_entry_present": True,
                "claude_rule_entry_referenced": False,
                "rule_entry_referenced_by_entry_points": False,
            },
        )
        self.assertTrue(self._errors(payload))

    # 7. an absent adapter must never be represented as ready
    def test_schema_rejects_absent_adapter_marked_ready(self) -> None:
        payload = self._base_payload(
            claude_ready=True,
            codex_ready=True,
            checks={"codex_entry_present": False},
        )
        self.assertTrue(self._errors(payload))

    # 8. inconsistent aggregate fields: a present adapter must force
    # agent_entry_points_present true, regardless of result
    def test_schema_rejects_inconsistent_entry_points_aggregate(self) -> None:
        payload = self._base_payload(
            result="NOT_READY",
            diagnostics=["placeholder diagnostic"],
            claude_ready=False,
            codex_ready=False,
            checks={"agent_entry_points_present": False},
        )
        self.assertTrue(self._errors(payload))

    # 9. inconsistent aggregate fields: an unreferenced present adapter
    # must force rule_entry_referenced_by_entry_points false, regardless
    # of result
    def test_schema_rejects_inconsistent_rule_reference_aggregate(self) -> None:
        payload = self._base_payload(
            result="NOT_READY",
            diagnostics=["placeholder diagnostic"],
            claude_ready=False,
            codex_ready=False,
            checks={
                "claude_rule_entry_referenced": False,
                "rule_entry_referenced_by_entry_points": True,
            },
        )
        self.assertTrue(self._errors(payload))

    # 10. an absent adapter with its rule-reference field true is rejected
    # (entry absent must force rule-reference false)
    def test_schema_rejects_absent_adapter_with_rule_reference_true(self) -> None:
        payload = self._base_payload(
            claude_ready=False,
            checks={
                "claude_entry_present": False,
                "claude_rule_entry_referenced": True,
            },
        )
        self.assertTrue(self._errors(payload))

    # 11. all present adapters reference PROJECT_RULES.md, but the
    # aggregate reference field is false: rejected (the aggregate field
    # must be true exactly when every present adapter is referenced)
    def test_schema_rejects_all_referenced_with_aggregate_reference_false(self) -> None:
        payload = self._base_payload(
            result="NOT_READY",
            diagnostics=["placeholder diagnostic"],
            claude_ready=False,
            codex_ready=False,
            checks={"rule_entry_referenced_by_entry_points": False},
        )
        self.assertTrue(self._errors(payload))

    # 12. no adapter is present, but the aggregate entry-points or
    # aggregate reference field is true: rejected in both variants
    def test_schema_rejects_aggregate_true_when_both_adapters_absent(self) -> None:
        payload_entry = self._base_payload(
            result="NOT_READY",
            diagnostics=["placeholder diagnostic"],
            claude_ready=False,
            codex_ready=False,
            checks={
                "claude_entry_present": False,
                "claude_rule_entry_referenced": False,
                "codex_entry_present": False,
                "codex_rule_entry_referenced": False,
                "agent_entry_points_present": True,
            },
        )
        self.assertTrue(self._errors(payload_entry))

        payload_reference = self._base_payload(
            result="NOT_READY",
            diagnostics=["placeholder diagnostic"],
            claude_ready=False,
            codex_ready=False,
            checks={
                "claude_entry_present": False,
                "claude_rule_entry_referenced": False,
                "codex_entry_present": False,
                "codex_rule_entry_referenced": False,
                "agent_entry_points_present": False,
                "rule_entry_referenced_by_entry_points": True,
            },
        )
        self.assertTrue(self._errors(payload_reference))

    # when every shared readiness check passes, the schema now requires
    # result == READY and diagnostics == []: it rejects a hand-built
    # report where every check is true, both adapters are present and
    # referenced, yet claude_ready/codex_ready are false and result is
    # NOT_READY with a dummy diagnostic
    def test_schema_rejects_all_checks_pass_but_not_ready_both_agents(self) -> None:
        payload = self._base_payload(
            result="NOT_READY",
            diagnostics=["dummy diagnostic"],
            claude_ready=False,
            codex_ready=False,
        )
        self.assertTrue(self._errors(payload))

    # the equivalent impossible Claude-only NOT_READY payload (all shared
    # checks pass, Claude present and referenced, Codex absent) is
    # likewise rejected
    def test_schema_rejects_all_checks_pass_but_not_ready_claude_only(self) -> None:
        payload = self._base_payload(
            result="NOT_READY",
            diagnostics=["dummy diagnostic"],
            claude_ready=False,
            codex_ready=False,
            checks={
                "codex_entry_present": False,
                "codex_rule_entry_referenced": False,
            },
        )
        self.assertTrue(self._errors(payload))

    # the equivalent impossible Codex-only NOT_READY payload
    def test_schema_rejects_all_checks_pass_but_not_ready_codex_only(self) -> None:
        payload = self._base_payload(
            result="NOT_READY",
            diagnostics=["dummy diagnostic"],
            claude_ready=False,
            codex_ready=False,
            checks={
                "claude_entry_present": False,
                "claude_rule_entry_referenced": False,
            },
        )
        self.assertTrue(self._errors(payload))

    # a genuinely failing NOT_READY payload (one shared check false,
    # diagnostics explains the failure) remains valid under the schema —
    # the new invariant only fires when every shared check is true
    def test_schema_accepts_valid_failing_not_ready_payload(self) -> None:
        payload = self._base_payload(
            result="NOT_READY",
            diagnostics=["core/SECURITY_BOUNDARIES.md is missing"],
            claude_ready=False,
            codex_ready=False,
            checks={"safety_boundaries_declared": False},
        )
        self.assertEqual(self._errors(payload), [])

    # the actual checker-generated report for this repository also
    # satisfies the real schema (end-to-end sanity, in addition to the
    # independent hand-built payloads above)
    def test_this_repository_report_satisfies_schema(self) -> None:
        report = checker.check_target_readiness(REPO_ROOT)
        self.assertEqual(self._errors(report), [])

    # the persisted schema's own `$schema` allowlist is a closed set of
    # exactly the source-tree and installed-layout values -- not a widened
    # pattern/free-text acceptance
    def test_schema_ref_allowlist_is_exactly_two_values(self) -> None:
        self.assertEqual(
            set(self.schema["properties"]["$schema"]["enum"]),
            {
                "../schemas/target-project-agent-readiness.schema.json",
                ".ai-harness-target-project-agent-readiness.schema.json",
            },
        )

    # the source-tree $schema value remains accepted (pre-existing behavior
    # must not regress when const becomes enum)
    def test_schema_accepts_source_tree_schema_ref(self) -> None:
        payload = self._base_payload(**{"$schema": "../schemas/target-project-agent-readiness.schema.json"})
        self.assertEqual(self._errors(payload), [])

    # the installed-layout $schema value is now accepted by the persisted
    # schema, closing the Codex-reported P1 gap
    def test_schema_accepts_installed_schema_ref(self) -> None:
        payload = self._base_payload(**{"$schema": ".ai-harness-target-project-agent-readiness.schema.json"})
        self.assertEqual(self._errors(payload), [])

    # an unrelated third value must remain rejected -- the allowlist is
    # closed, not a pattern or arbitrary-string acceptance
    def test_schema_rejects_unrelated_schema_ref(self) -> None:
        payload = self._base_payload(**{"$schema": "https://evil.example/schema.json"})
        self.assertTrue(self._errors(payload))


class ReadinessCliTests(ReadinessFixtureMixin, unittest.TestCase):
    # CLI exit 0 for READY
    def test_cli_ready_exit_zero(self) -> None:
        target = self._build(entry_points="both")
        result = self._run_cli(target)
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["result"], "READY")

    # CLI exit 2 for NOT_READY, with a valid report still printed
    def test_cli_not_ready_exit_two(self) -> None:
        target = self._build(git=False)
        result = self._run_cli(target)
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["result"], "NOT_READY")

    # CLI exit 1 for invalid input, no report, no traceback, concise stderr
    def test_cli_invalid_input_exit_one_no_traceback(self) -> None:
        result = self._run_cli(self.target_root / "does-not-exist")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue(result.stderr.strip())

    # the checker never writes into the target repository
    def test_cli_read_only_against_target(self) -> None:
        target = self._build(entry_points="both")
        before = self._snapshot(target)
        self._run_cli(target)
        after = self._snapshot(target)
        self.assertEqual(before, after)

    def test_help_output(self) -> None:
        result = subprocess.run([sys.executable, str(CHECKER_SCRIPT), "--help"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn("--target-root", result.stdout)

    # real subprocess test for the missing --target-root option itself,
    # distinct from a supplied-but-nonexistent path: argparse's own
    # required-option handling must not be allowed to exit 2 (which would
    # be indistinguishable from a real NOT_READY result)
    def test_cli_missing_option_exit_one(self) -> None:
        result = subprocess.run(
            [sys.executable, str(CHECKER_SCRIPT)],
            capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue(result.stderr.strip())


class ReadinessReportUtf8Tests(ReadinessFixtureMixin, unittest.TestCase):
    """The source checker must always produce decodable UTF-8 JSON."""

    def test_source_checker_escapes_non_utf8_target_path_losslessly(self) -> None:
        target = self._build(entry_points="both")
        non_utf8_target = target.with_name(os.fsdecode(b"readiness-target-\\xff"))
        target.rename(non_utf8_target)
        self.addCleanup(shutil.rmtree, non_utf8_target, True)

        result = subprocess.run(
            [sys.executable, str(CHECKER_SCRIPT), "--target-root", str(non_utf8_target)],
            capture_output=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr.decode("utf-8", "replace"))
        rendered = result.stdout.decode("utf-8")
        report = json.loads(rendered)
        self.assertEqual(os.fsencode(report["target_root"]), os.fsencode(str(non_utf8_target)))

    def test_normal_unicode_path_remains_semantically_correct(self) -> None:
        report = {"target_root": "/tmp/정상-경로", "result": "READY"}
        self.assertEqual(json.loads(checker.render_report(report)), report)


class InstalledLayoutSchemaReferenceTests(ReadinessFixtureMixin, unittest.TestCase):
    """This script is installed *verbatim* (byte-identical to the source)
    at the target repository root as `.ai-harness-check_target_agent_readiness.py`,
    alongside the readiness schema installed as the sibling
    `.ai-harness-target-project-agent-readiness.schema.json` rather than
    under `schemas/`. The fixed source-tree `../schemas/...` constant
    cannot describe both layouts; this proves the installed copy
    self-corrects and that the file it advertises actually exists."""

    READINESS_SCHEMA_SOURCE = REPO_ROOT / "schemas" / "target-project-agent-readiness.schema.json"

    def _build_installed_checker(self, install_dir: pathlib.Path) -> pathlib.Path:
        installed_script = install_dir / ".ai-harness-check_target_agent_readiness.py"
        shutil.copyfile(CHECKER_SCRIPT, installed_script)
        shutil.copyfile(
            self.READINESS_SCHEMA_SOURCE, install_dir / ".ai-harness-target-project-agent-readiness.schema.json"
        )
        return installed_script

    def test_installed_checker_report_schema_resolves_to_installed_sibling(self) -> None:
        target = self._build(entry_points="both")
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = pathlib.Path(tmp)
            installed_script = self._build_installed_checker(install_dir)

            result = subprocess.run(
                [sys.executable, str(installed_script), "--target-root", str(target)],
                capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            )
            self.assertIn(result.returncode, (0, 2), msg=result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["$schema"], ".ai-harness-target-project-agent-readiness.schema.json")
            self.assertTrue((install_dir / report["$schema"]).is_file())

            installed_schema = json.loads((install_dir / report["$schema"]).read_text(encoding="utf-8"))
            self.assertEqual(_validate_against_readiness_schema(report, installed_schema), [])

    # the installed checker, co-located directly inside a real installed
    # target repository (the actual Embedded Harness deployment shape,
    # rather than pointed at a separate --target-root), must still
    # correctly recognize a real Git repository as READY
    def test_installed_checker_in_a_real_target_repository_remains_ready(self) -> None:
        target = self._build(entry_points="both")
        self._build_installed_checker(target)

        result = subprocess.run(
            [sys.executable, str(target / ".ai-harness-check_target_agent_readiness.py"),
             "--target-root", str(target)],
            capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        report = json.loads(result.stdout)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(report["result"], "READY")
        self.assertTrue(report["checks"]["target_is_git_repository"])

    def test_installed_checker_ignores_inert_authority_examples_but_rejects_live_conflicts(self) -> None:
        def inert_example(files):
            files["AGENTS.md"] += "\n```markdown\n[old rules](OTHER_RULES.md)\n```\n"

        target = self._build(mutate=inert_example, entry_points="both")
        self._build_installed_checker(target)
        installed = target / ".ai-harness-check_target_agent_readiness.py"
        ready_result = subprocess.run(
            [sys.executable, str(installed), "--target-root", str(target)],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(ready_result.returncode, 0, msg=ready_result.stderr)
        self.assertTrue(json.loads(ready_result.stdout)["checks"]["no_contradictory_authority"])

        def live_conflict(files):
            files["AGENTS.md"] = "# Codex\n\n[other](OTHER_RULES.md)\n"
            files["OTHER_RULES.md"] = "# Other\n"

        conflicting = self._build(mutate=live_conflict, entry_points="both")
        self._build_installed_checker(conflicting)
        conflict_result = subprocess.run(
            [sys.executable, str(conflicting / ".ai-harness-check_target_agent_readiness.py"),
             "--target-root", str(conflicting)],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(conflict_result.returncode, 2, msg=conflict_result.stderr)
        self.assertFalse(json.loads(conflict_result.stdout)["checks"]["no_contradictory_authority"])

    def test_installed_checker_emits_valid_utf8_for_non_utf8_target_path(self) -> None:
        target = self._build(entry_points="both")
        non_utf8_target = target.with_name(os.fsdecode(b"readiness-target-\\xff"))
        target.rename(non_utf8_target)
        self.addCleanup(shutil.rmtree, non_utf8_target, True)
        self._build_installed_checker(non_utf8_target)

        result = subprocess.run(
            [sys.executable, str(non_utf8_target / ".ai-harness-check_target_agent_readiness.py"),
             "--target-root", str(non_utf8_target)],
            capture_output=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr.decode("utf-8", "replace"))
        rendered = result.stdout.decode("utf-8")
        report = json.loads(rendered)
        self.assertEqual(os.fsencode(report["target_root"]), os.fsencode(str(non_utf8_target)))

    # the same installed checker must not claim Git-repository readiness
    # for a fake target that merely has an empty `.git` directory
    def test_installed_checker_rejects_empty_dot_git_directory(self) -> None:
        target = self._build(entry_points="both", git=False)
        (target / ".git").mkdir()
        self._build_installed_checker(target)

        result = subprocess.run(
            [sys.executable, str(target / ".ai-harness-check_target_agent_readiness.py"),
             "--target-root", str(target)],
            capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        report = json.loads(result.stdout)
        self.assertFalse(report["checks"]["target_is_git_repository"])
        self.assertEqual(report["result"], "NOT_READY")

    def test_source_tree_checker_report_schema_remains_valid(self) -> None:
        """The same fix must not break the unmodified source-tree layout:
        running the real `scripts/check_target_agent_readiness.py` must
        still advertise the real `schemas/...` reference that genuinely
        resolves relative to `scripts/`."""
        target = self._build(entry_points="both")
        result = subprocess.run(
            [sys.executable, str(CHECKER_SCRIPT), "--target-root", str(target)],
            capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        report = json.loads(result.stdout)
        self.assertEqual(report["$schema"], "../schemas/target-project-agent-readiness.schema.json")
        resolved = (CHECKER_SCRIPT.parent / report["$schema"]).resolve()
        self.assertTrue(resolved.is_file())


class SchemaRefResolutionPrecedenceTests(unittest.TestCase):
    """Proves the installed sibling wins even when a `source_relative`
    path also happens to resolve to some file, e.g. an embedded target
    repository whose parent directory coincidentally contains a
    `schemas/target-project-agent-readiness.schema.json`. Preferring that
    unrelated file over the actual installed schema right beside this
    script would silently point the checker at the wrong schema."""

    def test_installed_sibling_wins_over_a_coincidentally_resolvable_source_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_repo = pathlib.Path(tmp)
            (fake_repo / "schemas").mkdir()
            (fake_repo / "schemas" / "target-project-agent-readiness.schema.json").write_text(
                "{}", encoding="utf-8"
            )

            scripts_dir = fake_repo / "scripts"
            scripts_dir.mkdir()
            installed_script = scripts_dir / "check_target_agent_readiness.py"
            installed_script.write_bytes(CHECKER_SCRIPT.read_bytes())
            (scripts_dir / ".ai-harness-target-project-agent-readiness.schema.json").write_text(
                "{}", encoding="utf-8"
            )

            import importlib.util

            spec = importlib.util.spec_from_file_location(
                "colliding_check_target_agent_readiness", installed_script
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            self.assertEqual(module.SCHEMA_REF, ".ai-harness-target-project-agent-readiness.schema.json")


class StaticBoundaryTests(unittest.TestCase):
    def test_no_prohibited_import(self) -> None:
        """`subprocess` is now legitimately imported (a single fixed-argument
        read-only Git identity check); every network-capable import remains
        forbidden. The shape and safety of the one permitted `subprocess`
        usage is verified separately, below."""
        import ast

        tree = ast.parse(CHECKER_SCRIPT.read_text(encoding="utf-8"))
        imported_names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_names.add(node.module.split(".")[0])
        forbidden = {"socket", "urllib", "requests", "http", "ftplib", "telnetlib", "smtplib", "ssl"}
        self.assertEqual(imported_names & forbidden, set())

    def test_no_shell_subprocess(self) -> None:
        import ast

        tree = ast.parse(CHECKER_SCRIPT.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg == "shell":
                    self.assertFalse(
                        isinstance(keyword.value, ast.Constant) and keyword.value.value,
                        "a subprocess call enables shell interpretation",
                    )

    def test_only_fixed_argument_read_only_git_subprocess_invoked(self) -> None:
        """The single direct `subprocess.run([...])` call site (inside the
        `_run_readonly_git` helper) starts with the `git_executable` local
        -- itself assigned, exactly once in that function and from nothing
        else, by a bare, argument-free call to `_resolve_git_executable()`
        (verified separately below) -- never a literal `"git"` or any other
        expression, so the executable position can never be influenced by
        anything other than that one fixed, reviewed resolution helper.
        Every call to the helper passes exactly one allowed, fully
        read-only Git argument sequence -- never a mutating `worktree`
        operation (`add`/`remove`/`prune`/`lock`/...), another mutating
        Git command, an LLM CLI, or `claude`/`codex`. The full argument
        tuple is checked, not merely the leading subcommand token, since
        `worktree` alone spans both read-only (`list`) and mutating
        operations. The second allowed sequence is the fallback for Git <
        2.36, which lacks `-z` on `worktree list`: a read-only `rev-parse`
        query, never anything that mutates."""
        import ast

        allowed_argument_sequences = {
            ("worktree", "list", "--porcelain", "-z"),
            ("rev-parse", "--show-toplevel", "--absolute-git-dir", "--git-common-dir"),
        }
        tree = ast.parse(CHECKER_SCRIPT.read_text(encoding="utf-8"))
        found_a_call = False
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "run"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "subprocess"
            ):
                found_a_call = True
                self.assertTrue(node.args, "subprocess.run must receive a positional argument list")
                first_arg = node.args[0]
                self.assertIsInstance(first_arg, ast.List)
                first_element = first_arg.elts[0]
                self.assertIsInstance(first_element, ast.Name)
                self.assertEqual(first_element.id, "git_executable")
                self.assertTrue(
                    any(isinstance(elt, ast.Starred) for elt in first_arg.elts),
                    "expected the parameterized _run_readonly_git helper's variadic call shape "
                    "(its arguments are verified per call-site below)",
                )

            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "_run_readonly_git"
            ):
                subcommand_args = node.args[1:]
                self.assertTrue(subcommand_args, "_run_readonly_git must be called with subcommand arguments")
                for arg in subcommand_args:
                    self.assertIsInstance(arg, ast.Constant)
                sequence = tuple(arg.value for arg in subcommand_args)
                self.assertIn(sequence, allowed_argument_sequences)

        self.assertTrue(found_a_call, "expected at least one subprocess.run call site")

        func_def = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "_run_readonly_git"
        )
        assignments_to_git_executable = [
            node for node in ast.walk(func_def)
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "git_executable" for target in node.targets)
        ]
        self.assertEqual(len(assignments_to_git_executable), 1, "git_executable must be assigned exactly once")
        assigned_value = assignments_to_git_executable[0].value
        self.assertIsInstance(assigned_value, ast.Call)
        self.assertIsInstance(assigned_value.func, ast.Name)
        self.assertEqual(assigned_value.func.id, "_resolve_git_executable")
        self.assertEqual(assigned_value.args, [])
        self.assertEqual(assigned_value.keywords, [])

    def test_no_command_execution(self) -> None:
        text = CHECKER_SCRIPT.read_text(encoding="utf-8")
        for forbidden in ("os.system(", "eval(", "exec("):
            self.assertNotIn(forbidden, text)

    def test_no_write_behavior(self) -> None:
        text = CHECKER_SCRIPT.read_text(encoding="utf-8")
        for forbidden in (".write_text(", ".write_bytes(", ".mkdir(", "os.makedirs(", "shutil."):
            self.assertNotIn(forbidden, text)

    def test_executable_mode(self) -> None:
        mode = CHECKER_SCRIPT.stat().st_mode
        self.assertTrue(mode & 0o100)


if __name__ == "__main__":
    unittest.main()
