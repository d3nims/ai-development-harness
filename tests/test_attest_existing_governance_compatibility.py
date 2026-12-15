#!/usr/bin/env python3
"""Regression tests for the read-only existing-governance attestation."""
from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock


REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "attest_existing_governance_compatibility.py"
SPEC = importlib.util.spec_from_file_location("existing_governance_attestation", SCRIPT_PATH)
assert SPEC and SPEC.loader
attestation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(attestation)
VERIFIER_PATH = REPO_ROOT / "scripts" / "verify_existing_governance_compatibility.py"
VERIFIER_SPEC = importlib.util.spec_from_file_location("existing_governance_verifier", VERIFIER_PATH)
assert VERIFIER_SPEC and VERIFIER_SPEC.loader
verifier = importlib.util.module_from_spec(VERIFIER_SPEC)
VERIFIER_SPEC.loader.exec_module(verifier)


def git(root: pathlib.Path, *args: str) -> str:
    completed = subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)
    return completed.stdout


def write_compatible_governance(root: pathlib.Path) -> None:
    (root / "PROJECT_RULES.md").write_text(
        "# Rules\n\n"
        "- [security](.ai-harness-SECURITY_BOUNDARIES.md)\n"
        "- [validation](.ai-harness-VALIDATION.md)\n"
        "- [delivery](.ai-harness-DELIVERY.md)\n",
        encoding="utf-8",
    )
    for entry in ("AGENTS.md", "CLAUDE.md"):
        (root / entry).write_text("Read [rules](PROJECT_RULES.md).\n", encoding="utf-8")
    (root / ".ai-harness-SECURITY_BOUNDARIES.md").write_text("# Security\n", encoding="utf-8")
    (root / ".ai-harness-VALIDATION.md").write_text(
        "<!-- direct-agent-readiness:focused-validation=true -->\n"
        "<!-- direct-agent-readiness:broad-validation=required -->\n",
        encoding="utf-8",
    )
    (root / ".ai-harness-DELIVERY.md").write_text(
        "<!-- direct-agent-readiness:ready-approval=user-controlled -->\n"
        "<!-- direct-agent-readiness:merge-approval=user-controlled -->\n",
        encoding="utf-8",
    )


class ExistingGovernanceAttestationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name) / "target"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.name", "Test User")
        git(self.root, "config", "user.email", "test@example.invalid")
        git(self.root, "remote", "add", "origin", "git@github.com:example/target.git")
        write_compatible_governance(self.root)
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "governance")
        git(self.root, "switch", "-q", "-c", "agent/adopt-existing-governance")
        self.head = git(self.root, "rev-parse", "HEAD").strip()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def attest(self) -> dict:
        return attestation.attest(
            REPO_ROOT, self.root,
            target_repository="example/target",
            default_branch="main",
            target_task_branch="agent/adopt-existing-governance",
            expected_target_head=self.head,
        )

    def test_compatible_clean_target_is_attested_without_writes(self) -> None:
        before = {path: (self.root / path).read_bytes() for path in attestation.REQUIRED_PATHS}
        report = self.attest()
        self.assertEqual(report["result"], "compatible")
        self.assertTrue(report["read_only"])
        self.assertFalse(report["writes_performed"])
        self.assertTrue(report["readiness"]["codex_ready"])
        self.assertTrue(report["readiness"]["claude_ready"])
        self.assertEqual(set(report["target_owned_governance_sha256"]), set(attestation.REQUIRED_PATHS))
        self.assertEqual(before, {path: (self.root / path).read_bytes() for path in attestation.REQUIRED_PATHS})

    def test_planted_git_in_target_is_never_resolved(self) -> None:
        """A `git`-named executable planted inside the target repository
        must never run in place of the real Git, even when this process's
        own current directory is the target root and `PATH` has an empty
        leading entry -- an ordinary way to invoke a tool that takes a
        target path, not a misconfiguration."""
        import os

        real_git = attestation._resolve_git_executable()
        marker = self.root / "executed-planted-git"
        planted = self.root / "git"
        planted.write_text("#!/bin/sh\ntouch \"$(dirname \"$0\")/executed-planted-git\"\nexit 1\n", encoding="utf-8")
        planted.chmod(0o755)
        git(self.root, "add", "git")
        git(self.root, "commit", "-q", "-m", "planted git")
        self.head = git(self.root, "rev-parse", "HEAD").strip()
        previous_cwd = os.getcwd()
        try:
            os.chdir(self.root)
            with mock.patch.dict(os.environ, {"PATH": "" + os.pathsep + os.path.dirname(real_git)}):
                self.assertEqual(attestation._resolve_git_executable(), real_git)
                report = self.attest()
                self.assertEqual(report["result"], "compatible")
        finally:
            os.chdir(previous_cwd)
        self.assertFalse(marker.exists(), "the planted git executable must never have run")

    def test_dirty_target_fails_closed_before_readiness(self) -> None:
        (self.root / "unrelated.txt").write_text("preserve me\n", encoding="utf-8")
        with self.assertRaisesRegex(attestation.AttestationError, "worktree is not clean"):
            self.attest()

    def test_missing_or_unsafe_governance_path_fails_closed(self) -> None:
        (self.root / ".ai-harness-DELIVERY.md").unlink()
        git(self.root, "add", "-u")
        git(self.root, "commit", "-q", "-m", "remove delivery")
        self.head = git(self.root, "rev-parse", "HEAD").strip()
        with self.assertRaisesRegex(attestation.AttestationError, "required target-owned governance file"):
            self.attest()

    def test_not_ready_governance_returns_blocked_without_writes(self) -> None:
        validation = self.root / ".ai-harness-VALIDATION.md"
        validation.write_text("# Validation\n", encoding="utf-8")
        git(self.root, "add", str(validation.relative_to(self.root)))
        git(self.root, "commit", "-q", "-m", "incomplete readiness")
        self.head = git(self.root, "rev-parse", "HEAD").strip()
        report = self.attest()
        self.assertEqual(report["result"], "blocked")
        self.assertFalse(report["writes_performed"])
        self.assertEqual(report["readiness"]["result"], "NOT_READY")

    def test_saved_report_reverifies_only_when_all_evidence_matches(self) -> None:
        report_path = self.root.parent / "attestation.json"
        report_path.write_text(json.dumps(self.attest()), encoding="utf-8")
        result = verifier.verify(report_path, REPO_ROOT, self.root)
        self.assertEqual(result["result"], "verified")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report["target_owned_governance_sha256"]["PROJECT_RULES.md"] = "0" * 64
        report_path.write_text(json.dumps(report), encoding="utf-8")
        with self.assertRaisesRegex(verifier.VerificationError, "target_owned_governance_sha256"):
            verifier.verify(report_path, REPO_ROOT, self.root)

    def test_report_with_duplicate_key_fails_closed(self) -> None:
        report_path = self.root.parent / "duplicate.json"
        report_path.write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8")
        with self.assertRaisesRegex(verifier.VerificationError, "duplicate JSON key"):
            verifier.verify(report_path, REPO_ROOT, self.root)

    def test_modified_readiness_source_cannot_claim_head_provenance(self) -> None:
        real_git_bytes = attestation._git_bytes

        def changed_readiness(root: pathlib.Path, *args: str) -> bytes:
            if args[:1] == ("show",):
                return b"changed readiness\n"
            return real_git_bytes(root, *args)

        with mock.patch.object(attestation, "_git_bytes", side_effect=changed_readiness):
            with self.assertRaisesRegex(attestation.AttestationError, "does not match its declared commit"):
                self.attest()


if __name__ == "__main__":
    unittest.main()
