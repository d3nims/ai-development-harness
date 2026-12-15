"""Focused regressions for Core-only missing-artifact repair."""
from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import repair_embedded_harness as repair  # noqa: E402
from tests.test_install_embedded_harness import ApplyAndRollbackTests  # noqa: E402


class CoreRepairTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = ApplyAndRollbackTests("test_successful_apply_makes_the_target_ready")
        self.fixture.setUp(); self.addCleanup(self.fixture.doCleanups)
        self.paths = self.fixture.build_all()
        report = self.fixture.run_installer(self.paths, apply_mode=True)
        self.assertEqual(report["result"], "installed")

    def call(self, apply=False):
        return repair.repair(self.fixture.harness_root, self.fixture.target_root, self.paths["adaptation"], self.paths["bootstrap"], self.paths["pilot"], self.paths["request"], apply)

    def test_missing_artifact_is_planned_then_repaired(self) -> None:
        missing = self.fixture.target_root / ".ai-harness-FAILURE.md"; missing.unlink()
        plan, status = self.call()
        self.assertEqual((plan["result"], status), ("repair-planned", 0))
        result, status = self.call(True)
        self.assertEqual((result["result"], status), ("repaired", 0)); self.assertTrue(missing.is_file())

    def test_changed_artifact_is_blocked_without_overwrite(self) -> None:
        changed = self.fixture.target_root / ".ai-harness-FAILURE.md"; changed.write_text("user change", encoding="utf-8")
        result, status = self.call(True)
        self.assertEqual((result["result"], status), ("blocked", 2)); self.assertEqual(changed.read_text(encoding="utf-8"), "user change")


if __name__ == "__main__": unittest.main()
