# harness-ci-platforms: windows
"""Focused, synthetic regression tests for the bounded pilot executor.

Every test builds an isolated temporary Git repository and never touches a
real target project, a network service, or an external operational runtime.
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

# Set before importing either module: the executor imports the evaluator, so
# discovery's own import must not leave bytecode under scripts/ in any order.
sys.dont_write_bytecode = True

import evaluate_target_project_pilot as evaluator  # noqa: E402
import execute_target_project_pilot as executor  # noqa: E402

SCRIPT_PATH = REPO_ROOT / "scripts" / "execute_target_project_pilot.py"
BOOTSTRAP_EXAMPLE = REPO_ROOT / "examples" / "target-project-bootstrap-adoption-plan.example.json"
MANAGED_ROOT = "docs/adopted-governance/core/"
PILOT_ROOT = "docs/adopted-governance/pilot/"
TASK_BRANCH = "agent/core-only-pilot"


def git(root: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


class PilotFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.target = self.root / "target"
        self.target.mkdir()
        git(self.target, "init", "-q")
        git(self.target, "config", "user.email", "fixture@example.invalid")
        git(self.target, "config", "user.name", "Fixture")
        git(self.target, "checkout", "-qb", "main")
        git(self.target, "remote", "add", "origin", "https://example.invalid/example/core-only-target-project.git")
        (self.target / "README.md").write_text("seed\n", encoding="utf-8")
        git(self.target, "add", "-A")
        git(self.target, "commit", "-qm", "seed")
        self.base_commit = git(self.target, "rev-parse", "HEAD")

        plan = json.loads(BOOTSTRAP_EXAMPLE.read_text(encoding="utf-8"))
        plan["target_project"]["observed_commit"] = self.base_commit
        plan["protected_resources"] = ["README.md"]
        plan["managed_paths"] = [MANAGED_ROOT]
        plan["pilot_write_paths"] = [
            f"{PILOT_ROOT}{role}.md" for role in evaluator.validate_bootstrap_plan(plan)["required_roles"]
        ]
        self.bootstrap_plan = plan
        self.bootstrap_path = self.root / "bootstrap.json"
        self.write_bootstrap()
        self.validated = evaluator.validate_bootstrap_plan(self.bootstrap_plan)

    def write_bootstrap(self) -> str:
        self.bootstrap_path.write_text(json.dumps(self.bootstrap_plan), encoding="utf-8")
        return evaluator.sha256_hex(evaluator.canonical_json_bytes(self.bootstrap_plan))

    def pilot_plan(self, **overrides) -> dict:
        digest = evaluator.sha256_hex(evaluator.canonical_json_bytes(self.bootstrap_plan))
        writes = [
            {"role": role, "target_path": f"{PILOT_ROOT}{role}.md", "content": f"# {role}\n\npilot artifact\n"}
            for role in self.validated["required_roles"]
        ]
        declared = [
            {"stage": stage, "status": "passed", "evidence": f"target-project declares stage {stage} was performed"}
            for stage in self.validated["required_stages"]
            if stage not in executor.SELF_OBSERVED_STAGES
        ]
        plan = {
            "$schema": executor.PILOT_PLAN_SCHEMA_REF,
            "schema_version": 1,
            "mode": "target-project-pilot-plan",
            "operation": "pilot-plan",
            "source": {"bootstrap_adoption_plan_sha256": digest},
            "target_project": self.bootstrap_plan["target_project"],
            "pilot_id": "core-only-pilot-1",
            "task_branch": TASK_BRANCH,
            "commit_message": "bounded pilot artifacts",
            "artifact_writes": writes,
            "declared_stage_evidence": declared,
            "diff_review": {"status": "approved", "evidence": "target-project approved the pilot diff"},
            "human_approval": {"status": "approved", "evidence": "target-project owner approved the pilot"},
            "rollback_evidence": {"status": "not-required", "evidence": "not required at this assurance level"},
            "production_verification": {"status": "not-required", "evidence": "not required at this assurance level"},
            "owner": "target-project",
        }
        plan.update(overrides)
        return plan

    def run_executor(self, pilot_plan: dict = None, apply: bool = False):
        path = self.root / "pilot-plan.json"
        path.write_text(json.dumps(pilot_plan or self.pilot_plan()), encoding="utf-8")
        return executor.execute(self.bootstrap_path, self.target, path, apply)

    def target_state(self) -> dict:
        return {
            "branch": git(self.target, "branch", "--show-current"),
            "head": git(self.target, "rev-parse", "HEAD"),
            "status": git(self.target, "status", "--porcelain=v1"),
            "branches": sorted(git(self.target, "branch", "--format=%(refname:short)").splitlines()),
            "managed": sorted(p.name for p in (self.target / MANAGED_ROOT).iterdir())
            if (self.target / MANAGED_ROOT).is_dir()
            else [],
        }


class PilotDryRunTests(PilotFixture):
    def test_dry_run_plans_without_touching_the_target(self) -> None:
        before = self.target_state()
        report, status = self.run_executor()
        self.assertEqual((report["result"], status), ("pilot-planned", 0))
        self.assertFalse(report["writes_attempted"])
        self.assertIsNone(report["pilot_record"])
        self.assertEqual(before, self.target_state())

    def test_dry_run_separates_observed_from_declared_stages(self) -> None:
        report, _ = self.run_executor()
        scope = report["evidence_scope"]
        self.assertEqual(scope["observed_stages"], ["prepare-task-branch", "prepare-pilot"])
        self.assertNotIn("obtain-human-approval", scope["observed_stages"])
        self.assertIn("obtain-human-approval", scope["declared_stages"])
        self.assertIn("perform-triggered-specialist-review", scope["declared_stages"])
        self.assertFalse(set(scope["observed_stages"]) & set(scope["declared_stages"]))

    def test_dry_run_lists_every_planned_write(self) -> None:
        report, _ = self.run_executor()
        self.assertEqual(
            {item["role"] for item in report["planned_writes"]},
            set(self.validated["required_roles"]),
        )


class PilotApplyTests(PilotFixture):
    def test_apply_creates_branch_artifacts_and_commit(self) -> None:
        report, status = self.run_executor(apply=True)
        self.assertEqual((report["result"], status), ("pilot-performed", 0))
        self.assertTrue(report["writes_completed"])
        state = self.target_state()
        self.assertEqual(state["branch"], TASK_BRANCH)
        self.assertNotEqual(state["head"], self.base_commit)
        self.assertEqual(state["status"], "")
        self.assertEqual(
            len(list((self.target / PILOT_ROOT).iterdir())), len(self.validated["required_roles"])
        )

    def test_observed_digests_match_the_files_actually_on_disk(self) -> None:
        report, _ = self.run_executor(apply=True)
        observations = report["pilot_record"]["artifact_observations"]
        self.assertTrue(observations)
        for observation in observations:
            on_disk = (self.target / observation["target_path"]).read_bytes()
            self.assertEqual(observation["content_sha256"], evaluator.sha256_hex(on_disk))
            self.assertEqual(observation["status"], "observed")
            self.assertEqual(observation["owner"], "target-project")

    def test_artifact_bytes_are_written_exactly_as_declared(self) -> None:
        # Windows text-mode descriptors would turn "\n" into "\r\n"; the pilot must not.
        plan = self.pilot_plan()
        report, status = self.run_executor(apply=True, pilot_plan=plan)
        self.assertEqual((report["result"], status), ("pilot-performed", 0))
        for item in plan["artifact_writes"]:
            on_disk = (self.target / item["target_path"]).read_bytes()
            self.assertEqual(on_disk, item["content"].encode("utf-8"))

    def test_exclusive_create_refuses_an_existing_leaf(self) -> None:
        existing = self.root / "existing.txt"
        existing.write_bytes(b"keep\n")
        with self.assertRaises(FileExistsError):
            os.open(existing, executor._exclusive_create_flags(), 0o644)
        self.assertEqual(existing.read_bytes(), b"keep\n")

    def test_record_commits_are_read_from_real_git_state(self) -> None:
        report, _ = self.run_executor(apply=True)
        record = report["pilot_record"]
        self.assertEqual(record["base_commit"], self.base_commit)
        self.assertEqual(record["result_commit"], git(self.target, "rev-parse", "HEAD"))
        self.assertNotEqual(record["result_commit"], record["base_commit"])

    def test_commit_contains_exactly_the_predeclared_write_scope(self) -> None:
        report, _ = self.run_executor(apply=True)
        record = report["pilot_record"]
        changed = set(
            git(self.target, "diff", "--name-only", f"{record['base_commit']}..{record['result_commit']}").splitlines()
        )
        self.assertEqual(changed, {o["target_path"] for o in record["artifact_observations"]})

    def test_emitted_record_is_accepted_by_the_evaluator(self) -> None:
        """The executor and the evaluator agree end to end."""
        report, _ = self.run_executor(apply=True)
        record_path = self.root / "pilot-record.json"
        record_path.write_text(json.dumps(report["pilot_record"]), encoding="utf-8")
        evaluation = evaluator.generate_evaluation(self.bootstrap_path, record_path)
        self.assertEqual(evaluation["decision"], "accepted")
        self.assertEqual(evaluation["conflicts"], [])

    def test_pilot_record_never_claims_installation_or_deployment(self) -> None:
        report, _ = self.run_executor(apply=True)
        record = report["pilot_record"]
        self.assertTrue(record["pilot_writes_performed"])
        for key in ("installation_performed", "deployment_performed", "production_access_performed"):
            self.assertFalse(record[key])
        self.assertFalse(report["target_git_push_performed"])
        self.assertFalse(report["target_pull_request_created"])


class PilotEvidenceHonestyTests(PilotFixture):
    def test_declared_stage_status_is_carried_verbatim_and_never_upgraded(self) -> None:
        plan = self.pilot_plan()
        for item in plan["declared_stage_evidence"]:
            if item["stage"] == "perform-triggered-specialist-review":
                item["status"] = "not-performed"
        report, _ = self.run_executor(plan, apply=True)
        stage_evidence = {i["stage"]: i["status"] for i in report["pilot_record"]["stage_evidence"]}
        self.assertEqual(stage_evidence["perform-triggered-specialist-review"], "not-performed")

    def test_a_not_performed_declaration_makes_the_evaluator_block(self) -> None:
        plan = self.pilot_plan()
        for item in plan["declared_stage_evidence"]:
            if item["stage"] == "obtain-human-approval":
                item["status"] = "not-performed"
        report, _ = self.run_executor(plan, apply=True)
        record_path = self.root / "pilot-record.json"
        record_path.write_text(json.dumps(report["pilot_record"]), encoding="utf-8")
        evaluation = evaluator.generate_evaluation(self.bootstrap_path, record_path)
        self.assertEqual(evaluation["decision"], "blocked")

    def test_self_observed_stages_may_not_be_declared(self) -> None:
        plan = self.pilot_plan()
        plan["declared_stage_evidence"].append(
            {"stage": "prepare-pilot", "status": "passed", "evidence": "target-project claims the pilot ran"}
        )
        with self.assertRaisesRegex(executor.PilotExecutionError, "must not be declared"):
            self.run_executor(plan)

    def test_stage_evidence_follows_the_bootstrap_plan_order(self) -> None:
        report, _ = self.run_executor(apply=True)
        emitted = [item["stage"] for item in report["pilot_record"]["stage_evidence"]]
        self.assertEqual(emitted, list(self.validated["required_stages"]))


class PilotBlockingTests(PilotFixture):
    def _assert_blocked(self, expected_code: str, plan: dict = None, apply: bool = True) -> dict:
        before = self.target_state()
        report, status = self.run_executor(plan, apply=apply)
        self.assertEqual((report["result"], status), ("blocked", 2))
        self.assertIn(expected_code, [c["code"] for c in report["conflicts"]])
        self.assertFalse(report["writes_completed"])
        self.assertEqual(before, self.target_state())
        return report

    def test_write_outside_the_pilot_write_scope_is_blocked(self) -> None:
        plan = self.pilot_plan()
        plan["artifact_writes"][0]["target_path"] = "elsewhere/escape.md"
        self._assert_blocked("artifact-path-outside-pilot-write-scope", plan)

    def test_write_overlapping_a_protected_resource_is_blocked(self) -> None:
        """Defense in depth: a valid bootstrap plan can never let managed and
        protected paths overlap, so this guard is exercised directly."""
        bootstrap = {
            "required_roles": ["repository-rules"],
            "required_stages": [],
            "protected_resources": ["docs/keep/"],
            "managed_paths": ["docs/"],
            "pilot_write_paths": ["docs/keep/rules.md"],
        }
        pilot_plan = {
            "artifact_writes": [
                {"role": "repository-rules", "target_path": "docs/keep/rules.md", "content": "x"}
            ],
            "declared_stage_evidence": [],
        }
        conflicts = executor._check_write_scope(bootstrap, pilot_plan)
        self.assertIn("artifact-path-protected-overlap", [c["code"] for c in conflicts])

    def test_existing_target_path_is_blocked(self) -> None:
        (self.target / PILOT_ROOT).mkdir(parents=True)
        occupied = f"{PILOT_ROOT}repository-rules.md"
        (self.target / occupied).write_text("already here\n", encoding="utf-8")
        git(self.target, "add", "-A")
        git(self.target, "commit", "-qm", "pre-existing file")
        self.bootstrap_plan["target_project"]["observed_commit"] = git(self.target, "rev-parse", "HEAD")
        self.write_bootstrap()
        self.base_commit = git(self.target, "rev-parse", "HEAD")
        self._assert_blocked("target-path-conflict")

    def _occupy_with_ignored_link(self, make_link) -> pathlib.Path:
        """Place a dangling link at a declared path, kept out of `git status`
        by a committed ignore rule so the clean-worktree precondition holds."""
        occupied = f"{PILOT_ROOT}repository-rules.md"
        (self.target / ".gitignore").write_text(f"/{occupied}\n", encoding="utf-8")
        git(self.target, "add", "-A")
        git(self.target, "commit", "-qm", "ignore the occupied pilot path")
        self.bootstrap_plan["target_project"]["observed_commit"] = git(self.target, "rev-parse", "HEAD")
        self.write_bootstrap()
        self.base_commit = git(self.target, "rev-parse", "HEAD")
        (self.target / PILOT_ROOT).mkdir(parents=True, exist_ok=True)
        outside = self.root / "outside"
        make_link(outside, self.target / occupied)
        return outside

    def test_dangling_symlink_at_target_path_is_blocked(self) -> None:
        def make_link(outside: pathlib.Path, link: pathlib.Path) -> None:
            try:
                os.symlink(outside / "never-written.md", link)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlinks unavailable here: {exc}")

        outside = self._occupy_with_ignored_link(make_link)
        self._assert_blocked("target-path-conflict")
        self.assertFalse((outside / "never-written.md").exists())

    @unittest.skipUnless(os.name == "nt", "directory junctions are a Windows reparse point")
    def test_dangling_junction_at_target_path_is_blocked(self) -> None:
        import _winapi

        def make_link(outside: pathlib.Path, link: pathlib.Path) -> None:
            outside.mkdir()
            _winapi.CreateJunction(str(outside), str(link))
            outside.rmdir()

        outside = self._occupy_with_ignored_link(make_link)
        self._assert_blocked("target-path-conflict")
        self.assertFalse(outside.exists())

    def _link_ignored_parent(self, make_link) -> pathlib.Path:
        """Replace the pilot directory with a link to a real directory outside
        the target, kept out of `git status` by a committed ignore rule."""
        pilot_dir = PILOT_ROOT.rstrip("/")
        (self.target / ".gitignore").write_text(f"/{pilot_dir}\n", encoding="utf-8")
        git(self.target, "add", "-A")
        git(self.target, "commit", "-qm", "ignore the pilot directory")
        self.bootstrap_plan["target_project"]["observed_commit"] = git(self.target, "rev-parse", "HEAD")
        self.write_bootstrap()
        self.base_commit = git(self.target, "rev-parse", "HEAD")
        (self.target / pilot_dir).parent.mkdir(parents=True, exist_ok=True)
        outside = self.root / "outside-dir"
        outside.mkdir()
        make_link(outside, self.target / pilot_dir)
        return outside

    def test_symlinked_parent_directory_is_blocked(self) -> None:
        def make_link(outside: pathlib.Path, link: pathlib.Path) -> None:
            try:
                os.symlink(outside, link, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlinks unavailable here: {exc}")

        outside = self._link_ignored_parent(make_link)
        self._assert_blocked("target-path-conflict")
        self.assertEqual(list(outside.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "directory junctions are a Windows reparse point")
    def test_junction_parent_directory_is_blocked(self) -> None:
        import _winapi

        outside = self._link_ignored_parent(lambda src, link: _winapi.CreateJunction(str(src), str(link)))
        self._assert_blocked("target-path-conflict")
        self.assertEqual(list(outside.iterdir()), [])

    def test_windows_alias_names_are_rejected(self) -> None:
        for name in ("rules.md:pilot", "NUL.md", "con", "COM1.txt", "a*b.md", "trailing.", "trailing ", "tab\there"):
            self.assertFalse(executor._is_plain_windows_name(name), name)
        for name in ("rules.md", "README", ".github", "console.md", "nul-check.md"):
            self.assertTrue(executor._is_plain_windows_name(name), name)

    def test_windows_stream_path_is_blocked_before_any_write(self) -> None:
        plan = self.pilot_plan()
        plan["artifact_writes"][0]["target_path"] += ":pilot"
        with mock.patch.object(executor, "IS_WINDOWS", True):
            conflicts = executor._check_existing_paths(self.target, plan)
        self.assertEqual([c["subject"] for c in conflicts], [plan["artifact_writes"][0]["target_path"]])
        self.assertEqual(conflicts[0]["code"], "target-path-conflict")

    def test_failure_part_way_through_rolls_back_every_created_artifact(self) -> None:
        before = self.target_state()
        real_open = os.open
        exclusive = executor._exclusive_create_flags()
        calls = {"exclusive": 0}

        def fail_on_second_artifact(path, flags, *args, **kwargs):
            if flags == exclusive:
                calls["exclusive"] += 1
                if calls["exclusive"] == 2:
                    raise OSError("synthetic failure creating the second artifact")
            return real_open(path, flags, *args, **kwargs)

        with mock.patch.object(executor.os, "open", side_effect=fail_on_second_artifact):
            report, status = self.run_executor(apply=True)
        self.assertEqual((report["result"], status), ("rolled-back", 2))
        self.assertTrue(report["rollback_completed"])
        self.assertEqual(calls["exclusive"], 2)
        self.assertEqual(before, self.target_state())
        self.assertFalse((self.target / PILOT_ROOT).exists())

    def test_missing_required_artifact_role_is_blocked(self) -> None:
        plan = self.pilot_plan()
        plan["artifact_writes"] = plan["artifact_writes"][:-1]
        self._assert_blocked("artifact-role-missing", plan)

    def test_role_not_required_by_the_bootstrap_plan_is_blocked(self) -> None:
        plan = self.pilot_plan()
        plan["artifact_writes"].append(
            {"role": "rollback-plan", "target_path": f"{MANAGED_ROOT}rollback.md", "content": "extra\n"}
        )
        self._assert_blocked("artifact-role-extra", plan)

    def test_missing_declared_stage_evidence_is_blocked(self) -> None:
        plan = self.pilot_plan()
        plan["declared_stage_evidence"] = plan["declared_stage_evidence"][:-1]
        self._assert_blocked("stage-evidence-missing", plan)

    def test_existing_task_branch_is_blocked_without_writing(self) -> None:
        git(self.target, "branch", TASK_BRANCH)
        self._assert_blocked("task-branch-exists")

    def test_dirty_target_worktree_is_blocked(self) -> None:
        (self.target / "scratch.txt").write_text("uncommitted\n", encoding="utf-8")
        report, status = self.run_executor(apply=True)
        self.assertEqual((report["result"], status), ("blocked", 2))
        self.assertIn("target-worktree-dirty", [c["code"] for c in report["conflicts"]])
        self.assertEqual(git(self.target, "branch", "--show-current"), "main")


class PilotInputContractTests(PilotFixture):
    def test_blocked_bootstrap_plan_authorises_no_pilot(self) -> None:
        self.bootstrap_plan["blocked"] = True
        self.bootstrap_plan["conflicts"] = [
            {
                "code": "source-plan-conflict",
                "source": "adaptation-plan",
                "subject": MANAGED_ROOT,
                "reason": "design fixture conflict",
            }
        ]
        self.write_bootstrap()
        with self.assertRaisesRegex(executor.PilotExecutionError, "blocked"):
            self.run_executor()

    def test_bootstrap_digest_mismatch_is_rejected(self) -> None:
        plan = self.pilot_plan()
        plan["source"]["bootstrap_adoption_plan_sha256"] = "0" * 64
        with self.assertRaisesRegex(executor.PilotExecutionError, "does not match the supplied bootstrap plan"):
            self.run_executor(plan)

    def test_target_head_must_equal_the_inspected_commit(self) -> None:
        (self.target / "drift.txt").write_text("moved on\n", encoding="utf-8")
        git(self.target, "add", "-A")
        git(self.target, "commit", "-qm", "target moved past the inspected commit")
        with self.assertRaisesRegex(executor.PilotExecutionError, "observed_commit"):
            self.run_executor()

    def test_target_origin_mismatch_is_rejected(self) -> None:
        git(self.target, "remote", "set-url", "origin", "https://example.invalid/example/other.git")
        with self.assertRaisesRegex(executor.PilotExecutionError, "origin"):
            self.run_executor()

    def test_task_branch_must_not_be_the_default_branch(self) -> None:
        plan = self.pilot_plan(task_branch="main")
        with self.assertRaisesRegex(executor.PilotExecutionError, "default branch"):
            self.run_executor(plan)

    def test_pilot_plan_target_project_must_match_the_bootstrap_plan(self) -> None:
        plan = self.pilot_plan()
        plan["target_project"] = dict(plan["target_project"], project_kind="library")
        with self.assertRaisesRegex(executor.PilotExecutionError, "target_project"):
            self.run_executor(plan)

    def test_duplicate_declared_role_is_rejected(self) -> None:
        plan = self.pilot_plan()
        plan["artifact_writes"].append(dict(plan["artifact_writes"][0], target_path=f"{MANAGED_ROOT}dupe.md"))
        with self.assertRaisesRegex(executor.PilotExecutionError, "declared more than once"):
            self.run_executor(plan)

    def test_owner_must_be_target_project(self) -> None:
        plan = self.pilot_plan(owner="harness")
        with self.assertRaisesRegex(executor.PilotExecutionError, "owner"):
            self.run_executor(plan)


class PilotRollbackTests(PilotFixture):
    def test_failure_after_writes_restores_the_pre_pilot_state(self) -> None:
        before = self.target_state()
        with mock.patch.object(executor, "_build_pilot_record", side_effect=RuntimeError("synthetic failure")):
            report, status = self.run_executor(apply=True)
        self.assertEqual((report["result"], status), ("rolled-back", 2))
        self.assertTrue(report["rollback_attempted"])
        self.assertTrue(report["rollback_completed"])
        self.assertFalse(report["writes_completed"])
        self.assertEqual(before, self.target_state())

    def test_incomplete_rollback_is_reported_truthfully(self) -> None:
        with mock.patch.object(executor, "_build_pilot_record", side_effect=RuntimeError("synthetic failure")):
            with mock.patch.object(executor, "_rollback", return_value=(False, ["docs/x.md"])):
                with self.assertRaises(executor.PilotRollbackError) as caught:
                    self.run_executor(apply=True)
        report = caught.exception.report
        self.assertEqual(report["result"], "rolled-back")
        self.assertTrue(report["rollback_attempted"])
        self.assertFalse(report["rollback_completed"])
        self.assertFalse(report["writes_completed"])


class PilotCliTests(PilotFixture):
    def _run_cli(self, *extra: str, plan: dict = None) -> subprocess.CompletedProcess:
        path = self.root / "pilot-plan.json"
        path.write_text(json.dumps(plan or self.pilot_plan()), encoding="utf-8")
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--bootstrap-plan", str(self.bootstrap_path),
                "--target-root", str(self.target),
                "--pilot-plan", str(path),
                *extra,
            ],
            capture_output=True,
            text=True,
        )

    def test_dry_run_exits_zero(self) -> None:
        result = self._run_cli()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["result"], "pilot-planned")

    def test_apply_exits_zero_and_writes_the_record_file(self) -> None:
        record_path = self.root / "record-out.json"
        result = self._run_cli("--apply", "--pilot-record-out", str(record_path))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["result"], "pilot-performed")
        record = json.loads(record_path.read_text(encoding="utf-8"))
        self.assertEqual(record["mode"], "target-project-pilot-record")
        self.assertEqual(record["result_commit"], git(self.target, "rev-parse", "HEAD"))

    def test_blocked_exits_two(self) -> None:
        git(self.target, "branch", TASK_BRANCH)
        result = self._run_cli("--apply")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["result"], "blocked")

    def test_invalid_input_exits_one_with_empty_stdout(self) -> None:
        broken = self.root / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        result = subprocess.run(
            [
                sys.executable, str(SCRIPT_PATH),
                "--bootstrap-plan", str(self.bootstrap_path),
                "--target-root", str(self.target),
                "--pilot-plan", str(broken),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Traceback", result.stderr)

    def test_default_invocation_is_a_dry_run(self) -> None:
        before = self.target_state()
        self.assertEqual(self._run_cli().returncode, 0)
        self.assertEqual(before, self.target_state())


class PilotStaticBoundaryTests(unittest.TestCase):
    def test_never_uses_shell_true(self) -> None:
        tree = ast.parse(SCRIPT_PATH.read_text(encoding="utf-8"), filename=str(SCRIPT_PATH))
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "shell":
                self.assertFalse(isinstance(node.value, ast.Constant) and node.value.value is True)

    def test_never_imports_a_network_module(self) -> None:
        tree = ast.parse(SCRIPT_PATH.read_text(encoding="utf-8"), filename=str(SCRIPT_PATH))
        forbidden = {"socket", "ssl", "http", "urllib", "requests", "ftplib"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".")[0], forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split(".")[0], forbidden)

    def test_never_invokes_a_network_git_subcommand(self) -> None:
        source = SCRIPT_PATH.read_text(encoding="utf-8")
        for forbidden in ("push", "fetch", "clone", "ls-remote", "pull"):
            self.assertNotIn(f'"{forbidden}"', source)

    def test_self_observed_stages_are_a_bounded_known_set(self) -> None:
        self.assertEqual(set(executor.SELF_OBSERVED_STAGES), {"prepare-task-branch", "prepare-pilot"})
        for stage in executor.SELF_OBSERVED_STAGES:
            self.assertIn(stage, evaluator.STAGE_ID_ENUM)


if __name__ == "__main__":
    unittest.main()
