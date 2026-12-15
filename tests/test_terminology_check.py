# harness-ci-platforms: windows
"""Focused tests for the terminology check and its add-on installer."""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import install_terminology_check as installer  # noqa: E402
import install_version_notification_hook as version_hook  # noqa: E402
import terminology_check as checker  # noqa: E402

REPOSITORY = "example-owner/example-harness"


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def _init_repo(repo: pathlib.Path) -> None:
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")


def _write(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


class CheckerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = pathlib.Path(tmp.name)
        _init_repo(self.repo)
        _write(self.repo / checker.GLOSSARY_LEAF, installer.STARTER_GLOSSARY + "re:시험\\s*돌려\t테스트 실행\n")
        _write(self.repo / "old.md", "기존 줄\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "init")

    def event(self, name: str, **extra) -> object:
        return checker.handle({"hook_event_name": name, "session_id": "s1", **extra}, self.repo)

    def stop(self, message: str = "완료했습니다.") -> object:
        return self.event("Stop", last_assistant_message=message)

    def test_glossary_parsing(self) -> None:
        entries = checker.parse_glossary("# c\nA\tB\tnote\nbad line\nre:(\tX\nre:x*\tY\nre:a+b\tZ\n\tQ\n")
        self.assertEqual([(a, p) for a, p, _ in entries], [("A", "B"), ("re:a+b", "Z")])

    def test_session_start_gives_context_and_records_a_baseline(self) -> None:
        context = self.event("SessionStart")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("표준 용어", context)
        self.assertIn(checker.GLOSSARY_LEAF, context)
        self.assertIn("읽어보기→조회 또는 분석", context)
        self.assertIsNone(self.stop())

    def test_added_lines_in_every_kind_of_change_block_once_then_warn_then_stay_quiet(self) -> None:
        self.event("SessionStart")
        _write(self.repo / "old.md", "기존 줄\n파일 읽어보기 버튼\n")  # unstaged edit
        _write(self.repo / "src" / "ui.ts", 'label = "이 PC에 저장"\n')  # new untracked file
        _write(self.repo / "log.py", "print('시험  돌려 봅니다')\n")  # committed during the session
        _git(self.repo, "add", "log.py")
        _git(self.repo, "commit", "-q", "-m", "mid-session")
        result = self.stop("다 했어요. `이 PC`는 코드라 제외\n```\n꾸러미\n```")
        self.assertEqual(result["decision"], "block")
        for expected in ('old.md:2  "읽어보기" → 조회 또는 분석', 'src/ui.ts:1  "이 PC" → 로컬',
                         'log.py:1  "시험  돌려" → 테스트 실행', '완료 보고  "다 했어요" → 완료'):
            self.assertIn(expected, result["reason"])
        self.assertNotIn("꾸러미", result["reason"])
        warning = self.stop("다 했어요")
        self.assertNotIn("decision", warning)
        self.assertIn("4건", warning["systemMessage"])
        self.assertIsNone(self.stop())  # file hits acknowledged for the session

    def test_fixing_the_wording_allows_silently(self) -> None:
        self.event("SessionStart")
        _write(self.repo / "new.md", "내려받기\n")
        self.assertEqual(self.stop()["decision"], "block")
        _write(self.repo / "new.md", "다운로드\n")
        self.assertIsNone(self.stop())

    def test_new_hits_after_a_block_block_again_but_never_more_than_twice_in_a_row(self) -> None:
        self.event("SessionStart")
        self.assertEqual(self.stop("고치기")["decision"], "block")
        self.assertEqual(self.stop("찾아보기")["decision"], "block")
        self.assertIn("systemMessage", self.stop("꾸러미"))

    def test_lines_that_existed_before_the_session_are_not_reported(self) -> None:
        _write(self.repo / "old.md", "기존 줄\n작업 중 읽어보기\n")  # operator's uncommitted edit
        _write(self.repo / "draft.md", "내 컴퓨터\n")  # operator's untracked file
        self.event("SessionStart")
        _write(self.repo / "old.md", "기존 줄\n작업 중 읽어보기\n정상 줄\n")
        self.assertIsNone(self.stop())

    def test_ignore_marker_glossary_lockfiles_and_binaries_are_skipped(self) -> None:
        self.event("SessionStart")
        _write(self.repo / "a.md", "고치기 <!-- terminology-ignore -->\n")
        _write(self.repo / checker.GLOSSARY_LEAF, installer.STARTER_GLOSSARY + "새 항목\t수정\n")
        _write(self.repo / "yarn.lock", "고치기\n")
        (self.repo / "b.bin").write_bytes(b"\0" + "고치기".encode("utf-8"))
        self.assertIsNone(self.stop())
        self.assertEqual(self.stop("고치기 terminology-ignore")["decision"], "block")  # not honored in the report

    def test_session_installed_mid_session_checks_only_the_report(self) -> None:
        _write(self.repo / "a.md", "고치기\n")
        self.assertIsNone(self.stop())
        self.assertEqual(self.stop("이 PC에서 확인")["decision"], "block")

    def test_plan_mode_no_session_no_git_and_no_glossary_allow_silently(self) -> None:
        self.event("SessionStart")
        _write(self.repo / "a.md", "고치기\n")
        self.assertIsNone(self.event("Stop", permission_mode="plan"))
        self.assertIsNone(checker.handle({"hook_event_name": "Stop"}, self.repo))
        with tempfile.TemporaryDirectory() as plain:
            _write(pathlib.Path(plain) / checker.GLOSSARY_LEAF, "고치기\t수정\n")
            self.assertIsNone(checker.handle({"hook_event_name": "Stop", "session_id": "s1"}, pathlib.Path(plain)))
        (self.repo / checker.GLOSSARY_LEAF).unlink()
        self.assertIsNone(self.stop("고치기"))

    def test_cli_always_exits_zero_with_ascii_json(self) -> None:
        def run(argv, payload):
            return subprocess.run([sys.executable, str(ROOT / "scripts" / "terminology_check.py"), *argv],
                                  input=json.dumps(payload).encode(), capture_output=True)
        done = run(["--target-root", str(self.repo)], {"hook_event_name": "SessionStart", "session_id": "s1"})
        self.assertEqual(done.returncode, 0)
        self.assertTrue(done.stdout.isascii())
        self.assertIn("SessionStart", json.loads(done.stdout)["hookSpecificOutput"]["hookEventName"])
        broken = run([], {"hook_event_name": "Stop"})
        self.assertEqual(broken.returncode, 0)
        self.assertIn("systemMessage", json.loads(broken.stdout))
        stdin = mock.Mock(buffer=mock.Mock(read=lambda: b'{"hook_event_name": "Stop", "session_id": "s1"}'))
        with mock.patch.object(checker, "collect_hits", side_effect=RuntimeError), mock.patch("sys.stdin", stdin):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(checker.main(["--target-root", str(self.repo)]), 0)
        self.assertIn("RuntimeError", json.loads(out.getvalue())["systemMessage"])


class InstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.harness = self.root / "harness"
        self.script_bytes = (ROOT / installer.CHECKER_SOURCE).read_bytes()
        (self.harness / "scripts").mkdir(parents=True)
        (self.harness / installer.CHECKER_SOURCE).write_bytes(self.script_bytes)
        _init_repo(self.harness)
        _git(self.harness, "remote", "add", "origin", f"https://github.com/{REPOSITORY}.git")
        _git(self.harness, "add", "-A")
        _git(self.harness, "commit", "-q", "-m", "fixture")
        self.target = self.root / "target"
        self.target.mkdir()
        _init_repo(self.target)
        record = {"record": "installation", "lifecycle_baseline": {"harness_source": {
            "repository": REPOSITORY, "version": "0.1.0-dev.9", "commit": "a" * 40}}}
        _write(self.target / version_hook.INSTALLATION_RECORD_LEAF, json.dumps(record))
        (self.target / ".claude").mkdir()
        self.config = self.target / ".claude" / "settings.json"
        self.glossary = self.target / checker.GLOSSARY_LEAF

    def install(self, apply_mode: bool = True) -> dict:
        return installer.install(self.harness, self.target, apply_mode)

    def test_dry_run_writes_nothing(self) -> None:
        self.assertEqual(self.install(False)["result"], "hook-planned")
        names = sorted(p.name for p in self.target.iterdir())
        self.assertEqual(names, [".ai-harness-installation.json", ".claude", ".git"])

    def test_apply_is_add_only_and_a_rerun_writes_nothing(self) -> None:
        other = {"hooks": [{"type": "command", "command": "echo other"}]}
        _write(self.config, json.dumps({"model": "x", "hooks": {"Stop": [other]}}))
        self.assertEqual(self.install()["result"], "hook-installed")
        self.assertEqual((self.target / checker.CHECKER_LEAF).read_bytes(), self.script_bytes)
        self.assertEqual(self.glossary.read_text(encoding="utf-8"), installer.STARTER_GLOSSARY)
        config = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(config["model"], "x")
        self.assertEqual(config["hooks"]["Stop"][0], other)
        for event in installer.HOOK_EVENTS:
            self.assertIn(checker.CHECKER_LEAF, json.dumps(config["hooks"][event][-1]))
        before = self.config.read_bytes()
        self.assertEqual(self.install()["result"], "already-installed")
        self.assertEqual(self.config.read_bytes(), before)

    def test_existing_glossary_is_never_overwritten_and_a_deleted_one_is_recreated(self) -> None:
        _write(self.glossary, "자체\t항목\n")
        self.install()
        self.assertEqual(self.glossary.read_text(encoding="utf-8"), "자체\t항목\n")
        self.glossary.unlink()
        self.assertEqual(self.install()["result"], "glossary-created")
        self.assertEqual(self.glossary.read_text(encoding="utf-8"), installer.STARTER_GLOSSARY)

    def test_refusals(self) -> None:
        _write(self.target / checker.CHECKER_LEAF, "other")
        with self.assertRaisesRegex(ValueError, "not complete or not current"):
            self.install()
        (self.target / checker.CHECKER_LEAF).unlink()
        (self.target / ".claude").rmdir()
        with self.assertRaisesRegex(ValueError, "never creates"):
            self.install()
        self.assertFalse(self.glossary.exists())

    @unittest.skipIf(sys.platform == "win32", "symlink creation needs privileges on Windows")
    def test_symlinked_glossary_is_refused(self) -> None:
        os.symlink(self.root / "elsewhere.tsv", self.glossary)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.install()
        self.assertFalse((self.root / "elsewhere.tsv").exists())

    def test_windows_handler_uses_exec_form(self) -> None:
        with mock.patch.object(installer.policy_hook, "_is_windows", return_value=True):
            handler = installer.hook_handler("py -3")
        self.assertEqual(handler["command"], "py")
        self.assertEqual(handler["args"][:2], ["-3", "${CLAUDE_PROJECT_DIR}/" + checker.CHECKER_LEAF])

    def test_cli(self) -> None:
        argv = ["--harness-root", str(self.harness), "--target-root", str(self.target)]
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(installer.main(argv), 0)
            self.assertEqual(installer.main(argv[:2] + ["--target-root", str(self.root / "missing")]), 1)
        self.assertEqual(json.loads(out.getvalue())["result"], "hook-planned")


if __name__ == "__main__":
    unittest.main()
