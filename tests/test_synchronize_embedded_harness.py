"""Focused regressions for Core-only lifecycle synchronization.

Every test operates on isolated synthetic temporary Git repositories built
by the installer's own fixture, reusing `UpdateFixture` so synchronization is
exercised against the same real installed state update already is. No test
touches a real target project and none performs network access.
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import install_embedded_harness as installer  # noqa: E402
import synchronize_embedded_harness as sync  # noqa: E402
import update_embedded_harness as updater  # noqa: E402

from tests.test_update_embedded_harness import UpdateFixture, _git
from tests.test_update_embedded_harness import UPDATED_LEAF  # noqa: E402

ADDED_LEAF = ".ai-harness-OWNERSHIP.md"
ADDED_ROLE = "ownership-record"


_DEFAULT_REPORT = object()


class SynchronizationFixture(UpdateFixture):
    def run_sync(self, apply: bool = False, report_path=_DEFAULT_REPORT):
        """`report_path=None` deliberately omits --installation-report (the
        retained-baseline path); the sentinel default falls back to the
        fixture's own recorded installation report."""
        return sync.synchronize(
            self.fixture.harness_root, self.fixture.target_root, self.paths["adaptation"],
            self.paths["bootstrap"], self.paths["pilot"], self.paths["request"],
            self.report_path if report_path is _DEFAULT_REPORT else report_path, apply,
        )

    def make_added_scenario(self) -> None:
        """Simulate a target installed before the harness grew one role: the
        previous report never mentioned `ADDED_LEAF`, and the target does not
        have it on disk, even though the (unmodified, current) installer's
        `ARTIFACT_SPECS` -- reused as-is, not patched -- still plans it."""
        (self.fixture.target_root / ADDED_LEAF).unlink()
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "simulate a pre-growth installation")
        document = json.loads(self.report_path.read_text(encoding="utf-8"))
        document["planned_artifacts"] = [
            entry for entry in document["planned_artifacts"] if entry["target_path"] != ADDED_LEAF
        ]
        self.report_path = self.fixture.base / "pre-growth-report.json"
        self.report_path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")


class AlreadyCurrentTests(SynchronizationFixture):
    def test_unchanged_target_is_already_current(self) -> None:
        output, status = self.run_sync()
        self.assertEqual((output["result"], status), ("already-current", 0))
        self.assertFalse(output["writes_attempted"])


class ContentOnlyChangeTests(SynchronizationFixture):
    """Synchronization must still handle the case update already covers."""

    def test_content_change_alone_synchronizes_like_an_update(self) -> None:
        self.publish_new_harness_version()
        output, status = self.run_sync(apply=True)
        self.assertEqual((output["result"], status), ("synchronized", 0))
        classifications = {e["target_path"]: e["classification"] for e in output["artifacts"]}
        self.assertEqual(classifications[UPDATED_LEAF], "updatable")

    def test_preview_does_not_write(self) -> None:
        self.publish_new_harness_version()
        before = self.snapshot()
        output, status = self.run_sync(apply=False)
        self.assertEqual((output["result"], status), ("synchronization-planned", 0))
        self.assertFalse(output["writes_attempted"])
        self.assertEqual(self.snapshot(), before)


class AddedArtifactTests(SynchronizationFixture):
    def test_added_artifact_is_created(self) -> None:
        self.make_added_scenario()
        self.assertFalse((self.fixture.target_root / ADDED_LEAF).exists())
        output, status = self.run_sync(apply=True)
        self.assertEqual((output["result"], status), ("synchronized", 0))
        self.assertTrue((self.fixture.target_root / ADDED_LEAF).is_file())
        classifications = {e["target_path"]: e["classification"] for e in output["artifacts"]}
        self.assertEqual(classifications[ADDED_LEAF], "added")

    def test_added_artifact_preview_does_not_create_it(self) -> None:
        self.make_added_scenario()
        output, status = self.run_sync(apply=False)
        self.assertEqual((output["result"], status), ("synchronization-planned", 0))
        self.assertFalse((self.fixture.target_root / ADDED_LEAF).exists())

    def test_added_and_content_change_apply_together_in_one_run(self) -> None:
        self.make_added_scenario()
        self.publish_new_harness_version()
        output, status = self.run_sync(apply=True)
        self.assertEqual((output["result"], status), ("synchronized", 0))
        classifications = {e["target_path"]: e["classification"] for e in output["artifacts"]}
        self.assertEqual(classifications[ADDED_LEAF], "added")
        self.assertEqual(classifications[UPDATED_LEAF], "updatable")
        self.assertTrue((self.fixture.target_root / ADDED_LEAF).is_file())

    def test_added_artifact_content_matches_the_installer_own_render(self) -> None:
        self.make_added_scenario()
        self.run_sync(apply=True)
        content = (self.fixture.target_root / ADDED_LEAF).read_bytes()
        import hashlib
        digest = hashlib.sha256(content).hexdigest()
        # The same replay path synchronize() itself uses (bypasses first
        # -install preconditions, which the target has by definition moved
        # past) rather than a plain dry-run install, which would re-enforce
        # HEAD == expected_target_base_commit against a moved HEAD.
        _plan_report, planned, _bytes, _agents = updater._replay_approved_chain(
            self.fixture.harness_root, self.fixture.target_root, self.paths["adaptation"],
            self.paths["bootstrap"], self.paths["pilot"], self.paths["request"],
        )
        expected = next(a["sha256"] for a in planned if a["target_path"] == ADDED_LEAF)
        self.assertEqual(digest, expected)


class StillBlockingTests(SynchronizationFixture):
    """Nothing synchronization does relaxes update's oldest protections."""

    def test_locally_modified_artifact_blocks_even_alongside_an_added_one(self) -> None:
        self.make_added_scenario()
        target_file = self.fixture.target_root / UPDATED_LEAF
        target_file.write_text(target_file.read_text(encoding="utf-8") + "\n사용자 직접 수정\n", encoding="utf-8")
        before = self.snapshot()
        output, status = self.run_sync(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertFalse(output["writes_attempted"])
        self.assertEqual(self.snapshot(), before)
        codes = {c["code"] for c in output["conflicts"]}
        self.assertIn("synchronization-artifact-locally-modified", codes)
        self.assertFalse((self.fixture.target_root / ADDED_LEAF).exists())

    def test_missing_previously_known_artifact_still_blocks(self) -> None:
        """An artifact the old baseline already knew about, now absent, is
        repair's job -- synchronization must not silently recreate it."""
        (self.fixture.target_root / UPDATED_LEAF).unlink()
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "accidentally deleted")
        output, status = self.run_sync(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        codes = {c["code"] for c in output["conflicts"]}
        self.assertIn("synchronization-artifact-missing", codes)

    def test_unsafe_artifact_blocks(self) -> None:
        target_file = self.fixture.target_root / UPDATED_LEAF
        target_file.unlink()
        target_file.symlink_to(self.fixture.target_root / "PROJECT_RULES.md")
        _git(self.fixture.target_root, "add", "-A")
        output, status = self.run_sync(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        codes = {c["code"] for c in output["conflicts"]}
        self.assertIn("synchronization-artifact-unsafe", codes)

    def test_added_path_already_occupied_by_a_target_owned_file_blocks(self) -> None:
        """An `added` path the retained baseline never owned but the target
        already has a file at must be surfaced as a conflict during preview,
        not discovered only when `--apply` hits `O_CREAT|O_EXCL`."""
        self.make_added_scenario()
        (self.fixture.target_root / ADDED_LEAF).write_text("target-owned, not ours\n", encoding="utf-8")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "target already occupies the added path")

        preview, preview_status = self.run_sync(apply=False)
        self.assertEqual((preview["result"], preview_status), ("blocked", 2))
        codes = {c["code"] for c in preview["conflicts"]}
        self.assertIn("synchronization-artifact-added-path-occupied", codes)
        classifications = {e["target_path"]: e["classification"] for e in preview["artifacts"]}
        self.assertEqual(classifications[ADDED_LEAF], "added-path-occupied")

        output, status = self.run_sync(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertFalse(output["writes_attempted"])
        self.assertEqual(
            (self.fixture.target_root / ADDED_LEAF).read_text(encoding="utf-8"), "target-owned, not ours\n"
        )

    def test_added_path_occupied_by_a_symlink_still_blocks(self) -> None:
        self.make_added_scenario()
        (self.fixture.target_root / ADDED_LEAF).symlink_to(self.fixture.target_root / "PROJECT_RULES.md")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "target has a symlink at the added path")
        output, status = self.run_sync(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        codes = {c["code"] for c in output["conflicts"]}
        self.assertIn("synchronization-artifact-added-path-occupied", codes)


class SynchronizationReportAsPreviousReportTests(SynchronizationFixture):
    """A synchronization's own output must be a valid next `--installation
    -report`, the same way an installation or update report already is."""

    def test_a_completed_synchronization_report_is_accepted_as_the_next_previous_report(self) -> None:
        self.make_added_scenario()
        first, first_status = self.run_sync(apply=True)
        self.assertEqual((first["result"], first_status), ("synchronized", 0))
        first_report_path = self.fixture.base / "first-sync-report.json"
        first_report_path.write_text(json.dumps(first, ensure_ascii=False, indent=2), encoding="utf-8")

        second, second_status = self.run_sync(apply=False, report_path=first_report_path)
        self.assertEqual((second["result"], second_status), ("already-current", 0))

    def test_incomplete_synchronization_report_is_rejected(self) -> None:
        self.make_added_scenario()
        first, _status = self.run_sync(apply=False)  # preview only: never writes, never completes
        report_path = self.fixture.base / "preview-sync-report.json"
        report_path.write_text(json.dumps(first, ensure_ascii=False, indent=2), encoding="utf-8")
        with self.assertRaisesRegex(sync.SynchronizationError, "completed synchronization"):
            self.run_sync(report_path=report_path)


class RollbackTests(SynchronizationFixture):
    def test_post_write_readiness_failure_restores_both_created_and_replaced_content(self) -> None:
        self.make_added_scenario()
        self.publish_new_harness_version()
        before = self.snapshot()
        with mock.patch.object(
            installer, "run_readiness_check",
            return_value={"result": "NOT_READY", "claude_ready": False, "codex_ready": False},
        ):
            output, status = self.run_sync(apply=True)
        self.assertEqual((output["result"], status), ("rolled-back", 2))
        self.assertTrue(output["rollback_attempted"])
        self.assertTrue(output["rollback_completed"])
        self.assertFalse(output["writes_completed"])
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.fixture.target_root / ADDED_LEAF).exists())
        self.assertEqual(self.staging_leftovers(), [])

    def test_incomplete_rollback_is_reported_truthfully_and_raises(self) -> None:
        self.make_added_scenario()
        with mock.patch.object(
            installer, "run_readiness_check",
            return_value={"result": "NOT_READY", "claude_ready": False, "codex_ready": False},
        ):
            with mock.patch.object(
                installer._WriteTracker, "rollback",
                return_value=(False, ["injected rollback failure"]),
            ):
                with self.assertRaises(sync.SynchronizationRollbackError) as caught:
                    self.run_sync(apply=True)
        report = caught.exception.report
        self.assertEqual(report["result"], "rolled-back")
        self.assertTrue(report["rollback_attempted"])
        self.assertFalse(report["rollback_completed"])


class RetainedBaselineTests(SynchronizationFixture):
    """`--installation-report` may be omitted in favor of the durable
    baseline every successful installation already leaves in the target."""

    def test_synchronization_runs_from_the_retained_baseline_alone(self) -> None:
        output, status = self.run_sync(report_path=None)
        self.assertEqual((output["result"], status), ("already-current", 0))

    def test_added_artifact_is_created_from_the_retained_baseline(self) -> None:
        # Simulate pre-growth by removing the artifact from the target's own
        # retained lifecycle_baseline, not from a separately supplied report.
        (self.fixture.target_root / ADDED_LEAF).unlink()
        record_path = self.fixture.target_root / ".ai-harness-installation.json"
        document = json.loads(record_path.read_text(encoding="utf-8"))
        document["lifecycle_baseline"]["artifacts"] = [
            a for a in document["lifecycle_baseline"]["artifacts"] if a["target_path"] != ADDED_LEAF
        ]
        record_path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "simulate pre-growth retained baseline")

        output, status = self.run_sync(apply=True, report_path=None)
        self.assertEqual((output["result"], status), ("synchronized", 0))
        self.assertTrue((self.fixture.target_root / ADDED_LEAF).is_file())

    def test_absent_installation_record_asks_for_a_report(self) -> None:
        (self.fixture.target_root / ".ai-harness-installation.json").unlink()
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "remove installation record")
        with self.assertRaisesRegex(sync.SynchronizationError, "installation-report"):
            self.run_sync(report_path=None)

    def test_record_predating_the_durable_baseline_asks_for_a_report(self) -> None:
        record_path = self.fixture.target_root / ".ai-harness-installation.json"
        document = json.loads(record_path.read_text(encoding="utf-8"))
        del document["lifecycle_baseline"]
        record_path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        _git(self.fixture.target_root, "add", "-A")
        _git(self.fixture.target_root, "commit", "-q", "-m", "simulate a legacy record")
        with self.assertRaisesRegex(sync.SynchronizationError, "durable lifecycle baseline"):
            self.run_sync(report_path=None)


class RefreshPlanBindingTests(SynchronizationFixture):
    """Synchronization permits a wider managed scope than update does, but
    only the growth the plan itself declares and can back up."""

    def _plan_with_baseline(self, **overrides) -> None:
        """Rebuild the whole approved chain with a refresh-aware adaptation
        plan. The chain binds each document to the next by canonical digest,
        so the plan must be mutated before those digests are computed rather
        than edited in place afterwards."""
        previous, installed = updater._load_previous_report(self.report_path)
        baseline = {
            "installation_report_sha256": installer.sha256_hex(installer.canonical_json_bytes(previous)),
            "previous_harness_source": previous["harness_source"],
            "artifact_count": len(installed),
            "retained_target_paths": sorted(installed),
            "added_target_paths": [],
        }
        baseline.update(overrides.pop("baseline", {}))

        def mutate(plan: dict) -> None:
            plan["refresh_baseline"] = baseline
            plan.update(overrides)

        self.paths = self.fixture.build_documents(
            _git(self.fixture.harness_root, "rev-parse", "HEAD").strip(),
            _git(self.fixture.target_root, "rev-parse", "HEAD").strip(),
            adaptation_mutate=mutate,
        )

    def test_plan_matching_the_retained_set_exactly_is_accepted(self) -> None:
        """A refresh-aware plan is accepted rather than rejected. Rebuilding
        the chain changes the three records that fingerprint it, so there is
        ordinary updatable work -- what matters here is that binding passed
        and nothing was blocked."""
        self._plan_with_baseline()
        output, status = self.run_sync()
        self.assertEqual((output["result"], status), ("synchronization-planned", 0))
        self.assertFalse(output["blocked"])
        self.assertEqual(output["conflicts"], [])

    def test_undeclared_extra_managed_path_is_rejected(self) -> None:
        plan = json.loads(self.paths["adaptation"].read_text(encoding="utf-8"))
        extra = list(plan["managed_paths"]) + [".ai-harness-undeclared.md"]
        self._plan_with_baseline(managed_paths=extra)
        with self.assertRaisesRegex(sync.SynchronizationError, "declared additions"):
            self.run_sync()

    def test_declared_addition_this_harness_does_not_render_is_rejected(self) -> None:
        plan = json.loads(self.paths["adaptation"].read_text(encoding="utf-8"))
        phantom = ".ai-harness-not-rendered-by-this-version.md"
        self._plan_with_baseline(
            managed_paths=list(plan["managed_paths"]) + [phantom],
            baseline={"added_target_paths": [phantom]},
        )
        with self.assertRaisesRegex(sync.SynchronizationError, "renders beyond the retained set"):
            self.run_sync()

    def test_rendered_addition_the_plan_never_declares_is_rejected(self) -> None:
        """The inverse of the phantom case: a plan that simply stays silent
        about a newly rendered artifact -- omitting it from both its managed
        scope and its declaration -- must not have that artifact created for
        it anyway. The plan's own arithmetic holds here (nothing declared,
        nothing managed beyond the retained set), so only the comparison
        against what the replay actually renders catches it: a subset check
        would let this through and `--apply` would create the artifact."""
        self.make_added_scenario()
        plan = json.loads(self.paths["adaptation"].read_text(encoding="utf-8"))
        self._plan_with_baseline(
            managed_paths=[path for path in plan["managed_paths"] if path != ADDED_LEAF],
        )
        before = self.snapshot()
        with self.assertRaisesRegex(sync.SynchronizationError, "renders beyond the retained set"):
            self.run_sync(apply=True)
        self.assertFalse((self.fixture.target_root / ADDED_LEAF).exists())
        self.assertEqual(self.snapshot(), before)

    def test_plan_dropping_a_retained_path_is_rejected(self) -> None:
        plan = json.loads(self.paths["adaptation"].read_text(encoding="utf-8"))
        self._plan_with_baseline(managed_paths=list(plan["managed_paths"])[:-1])
        with self.assertRaisesRegex(sync.SynchronizationError, "drops a proven retained"):
            self.run_sync()

    def test_managed_scope_narrower_than_the_replay_is_rejected_without_a_refresh_baseline(self) -> None:
        """The same protection must hold for a plan carrying no refresh
        baseline at all, where the refresh binding returns early and this is
        the only thing standing between a narrowed managed scope and a
        create outside it."""
        self.make_added_scenario()
        plan = json.loads(self.paths["adaptation"].read_text(encoding="utf-8"))
        # Rebuilt rather than edited in place: the chain binds each document
        # to the next by canonical digest, so an after-the-fact edit fails
        # the chain check long before it reaches the scope check under test.
        self.paths = self.fixture.build_documents(
            _git(self.fixture.harness_root, "rev-parse", "HEAD").strip(),
            _git(self.fixture.target_root, "rev-parse", "HEAD").strip(),
            managed_paths=[path for path in plan["managed_paths"] if path != ADDED_LEAF],
        )
        before = self.snapshot()
        with self.assertRaisesRegex(sync.SynchronizationError, "outside the plan's approved managed scope"):
            self.run_sync(apply=True)
        self.assertFalse((self.fixture.target_root / ADDED_LEAF).exists())
        self.assertEqual(self.snapshot(), before)

    def test_baseline_not_bound_to_the_supplied_report_is_rejected(self) -> None:
        self._plan_with_baseline(baseline={"installation_report_sha256": "0" * 64})
        with self.assertRaisesRegex(sync.SynchronizationError, "does not bind"):
            self.run_sync()


class InputContractTests(SynchronizationFixture):
    def test_wrong_target_origin_is_rejected(self) -> None:
        _git(self.fixture.target_root, "remote", "set-url", "origin", "https://example.invalid/other/repo.git")
        with self.assertRaises(updater.UpdateError):
            self.run_sync(apply=True)

    def test_dirty_worktree_blocks_apply(self) -> None:
        self.make_added_scenario()
        (self.fixture.target_root / "unrelated-user-change.md").write_text("작업 중\n", encoding="utf-8")
        output, status = self.run_sync(apply=True)
        self.assertEqual((output["result"], status), ("blocked", 2))
        self.assertFalse(output["writes_attempted"])

    def test_dirty_worktree_does_not_block_preview(self) -> None:
        self.make_added_scenario()
        (self.fixture.target_root / "unrelated-user-change.md").write_text("작업 중\n", encoding="utf-8")
        output, status = self.run_sync(apply=False)
        self.assertEqual((output["result"], status), ("synchronization-planned", 0))


class CliTests(SynchronizationFixture):
    def test_cli_preview_exits_zero_and_writes_nothing(self) -> None:
        self.make_added_scenario()
        before = self.snapshot()
        argv = [
            "--harness-root", str(self.fixture.harness_root),
            "--target-root", str(self.fixture.target_root),
            "--adaptation-plan", str(self.paths["adaptation"]),
            "--bootstrap-plan", str(self.paths["bootstrap"]),
            "--pilot-evaluation", str(self.paths["pilot"]),
            "--installation-request", str(self.paths["request"]),
            "--installation-report", str(self.report_path),
        ]
        self.assertEqual(sync.main(argv), 0)
        self.assertEqual(self.snapshot(), before)

    def test_cli_installation_report_is_optional(self) -> None:
        argv = [
            "--harness-root", str(self.fixture.harness_root),
            "--target-root", str(self.fixture.target_root),
            "--adaptation-plan", str(self.paths["adaptation"]),
            "--bootstrap-plan", str(self.paths["bootstrap"]),
            "--pilot-evaluation", str(self.paths["pilot"]),
            "--installation-request", str(self.paths["request"]),
        ]
        self.assertEqual(sync.main(argv), 0)


class ReportShapeTests(SynchronizationFixture):
    def test_report_is_valid_utf8_json(self) -> None:
        output, _ = self.run_sync()
        rendered = sync.render_output(output)
        json.loads(rendered)
        rendered.encode("utf-8")

    def test_mode_and_schema_version(self) -> None:
        output, _ = self.run_sync()
        self.assertEqual(output["mode"], "embedded-harness-synchronization")
        self.assertEqual(output["schema_version"], 1)

    def test_from_harness_source_chains_from_the_previous_installation(self) -> None:
        self.publish_new_harness_version()
        output, _ = self.run_sync()
        self.assertEqual(output["from_harness_source"]["repository"], output["to_harness_source"]["repository"])
        self.assertNotEqual(output["from_harness_source"]["commit"], output["to_harness_source"]["commit"])


if __name__ == "__main__":
    unittest.main()
