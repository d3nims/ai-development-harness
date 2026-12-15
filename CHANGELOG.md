# Changelog

이 변경 기록은 Keep a Changelog 형식을 따릅니다.

## Unreleased

### Added

- `scripts/run_local_ci.sh [REF] [--comment-pr N]` runs the CI matrix of `.github/workflows/validate.yml` on this machine from a fresh clone of REF: Linux runs `bash scripts/check_harness.sh`; under WSL with a reachable Windows Python it runs every `windows`-marked test module on an NTFS clone made with `core.autocrlf=false`; macOS is reported as unavailable. `--comment-pr` posts the summary to a PR. The result is reported as local validation, not independent CI.

### Removed

- `examples/target-project-adaptation.example.json`, the profile-bearing adaptation example, and its validator check: its only content beyond the Core-only example was one `selected_profiles` entry, no planner or installer reads it, and none of the four installed targets references it. The schema still accepts `selected_profiles` entries for existing records; `examples/target-project-core-only-adaptation.example.json` remains the adaptation example and now carries the generic manifest checks.
- The optional Profile system (Layer 2), because no installed target used it: all four installed targets record `selected_profiles: []`. Removed: `profiles/` (`PROFILE_CONTRACT.md`, the `python` and `node` profiles), the profile-aware dry-run planner, the profile-contribution render planner, the render-context contract and in-memory render preview, the Python Profile installer, update, repair, and Core→Python migration, multi-profile composition planning and the composed-profile installer (`scripts/plan_profile_aware_adaptation.py`, `plan_profile_contribution_render.py`, `preview_profile_contribution_render.py`, `install_python_profile.py`, `update_python_profile.py`, `repair_python_profile.py`, `migrate_core_to_python_profile.py`, `plan_multi_profile_composition.py`, `install_composed_profiles.py`), their tests, schemas (`profile-manifest`, `profile-aware-adaptation-plan`, `profile-contribution-render-plan`, `profile-contribution-render-preview`, `target-project-render-context`, `python-profile-installation-request`/`-report`, `multi-profile-composition-plan`), examples (including the Python adaptation/inspection fixtures), the four profile docs, and the matching `scripts/validate_harness.py` checks. The last commit that contains all of it is `d1fc5a5a6a3884715db41654e73b2a92096e6ab0`; restore any part with `git checkout d1fc5a5a6a3884715db41654e73b2a92096e6ab0 -- <path>`. The Core-only chain and installed artifacts are unchanged: the adaptation manifest keeps its required `selected_profiles` field (the schema still accepts entries for existing records, and every planner and installer still requires `[]`), `inspect_harness_lifecycle.py` still reads an old `python-profile-installation` report, and the Core-only installer, update, repair, synchronization, uninstall, and the policy-binding, version-notification, and self-healing add-ons are untouched. The bootstrap/adoption planner now accepts only a Core-only source plan, its output schema allows only `source_plan_mode: "core-only"` with `selected_profiles: []` (the output it produced for Core-only plans is unchanged), and the pilot evaluator accepts only such a plan. Docs no longer describe profiles as available; technology-specific rules live in the target project's own adaptation layer.

### Changed

- Agent instructions are much shorter, with every safety boundary kept. `PROJECT_RULES.md` (both this repository's and the installed `templates/embedded-core/PROJECT_RULES.md.tmpl`) is now the only policy file read on every task: a numbered "항상 지킬 것" list (scope, the two delivery modes and no-push default, explicit staging with no `git add .`/`-A`/`git commit -a`, no force-push/base/tag push, user-only Ready/merge/deploy/settings/credential/destructive actions, secrets, external effects, honest validation and CI reporting, stop-and-report on blockers and on repeats without new evidence, no automatic upgrade of installed files) and a table saying which policy file to read in which situation. `CLAUDE.md`/`AGENTS.md` now only point to it. The eight policy files (`core/*.md` and `templates/embedded-core/policy/*.md.tmpl`) keep only situation-specific detail and no longer repeat those rules; dropped are restated general practice (search before reading, do not re-read), the duplicated High-risk trigger list in context efficiency, historical bootstrap-exception sections, and why-the-harness-exists prose. Estimated tokens an agent reads: installed set every task about 10,200 to 1,390 (all eight files read 5,470); this repository every task about 17,000 to 1,670 (all core files read 8,760). Artifact names, the 19-file set, placeholders, readiness markers, and the `Merge Risk`/`Loop budget` headings that other files cite are unchanged, and `examples/embedded-harness-installation-report.example.json` has the regenerated digests. Existing targets get the new text only through an explicit update; an untouched installed file is replaced by the normal update flow, and a locally edited one blocks the update as before.
- `scripts/validate_harness.py` checks far fewer literal phrases in docs (138 to 22) so rewording a sentence no longer breaks validation. It keeps only short markers for safety boundaries: the two delivery modes, explicit staging (`git add .`/`-A`, `git commit -a`), no force-push or direct base-branch push, no push in `local-commit-only`, the read-only investigation template, Draft/Ready/merge approval separation and no false CI success in the PR template, no automatic upgrade, target ownership of installed files, the `Boundaries`/`Protected resources`/`Git requirements` template headings, and the CI workflow's `persist-credentials: false` and no `pull_request_target`. Dropped: explanatory wording markers, template section order, CHANGELOG headings, the README version mention, the pinned `VERSION` value (its syntax is still checked), and action-version pins. Structural checks (schemas, examples, links, encoding, neutrality, workflow permissions) are unchanged. `REQUIRED_PATHS` now lists only governance files, and `core/OWNERSHIP.md`, `docs/CURRENT_STATE.md`, and the adoption template no longer enumerate implementation files or add-ons: the add-on table in `docs/HARNESS_ADOPTION_WALKTHROUGH.md` is the one index. The Windows and macOS CI jobs run every test module whose first line is `# harness-ci-platforms: ...` naming that platform, so a new add-on needs only its script, test, doc page, a walkthrough table row, and one CHANGELOG line. The README no longer says synchronization and uninstall are missing.
- This repository's own delivery and validation policy (again not the installed `templates/embedded-core/policy/*.tmpl`, which stay unchanged) gained two review-load rules, adapted from Matt Pocock's AI Engineer Paris 2026 talk on PR review bottlenecks. `core/DELIVERY.md` has a new Merge Risk section and `.github/pull_request_template.md` a matching "머지 위험도" field (now a required template marker in `scripts/validate_harness.py`): every PR states how hard it is to undo (`쉬움`/`어려움`/`불가`) and how far a mistake spreads (`좁음`/`중간`/`넓음`), each with a one-line reason, so the user can review reversible narrow PRs lightly and irreversible or wide ones closely; the field is the agent's judgment, not evidence or approval, and a hard-to-undo or wide value is also recorded as remaining risk. `core/VALIDATION.md` has a new Tests That Can Fail section: a new or changed test must fail when the behaviour it claims to guard breaks, so tests that only restate implementation values, read source text instead of running behaviour (text that is itself the contract, such as document markers, excepted), or mock away the failure path they claim to check are not written; bug and review-finding fixes confirm the test fails on the pre-fix code, and review treats such tests as findings.
- Context efficiency policy (`core/CONTEXT_EFFICIENCY.md` and the installed `templates/embedded-core/policy/CONTEXT_EFFICIENCY.md.tmpl`): Subagent Efficiency now also says that when the tool supports choosing a model for a delegated subagent, the agent picks the lowest model tier sufficient for the task (lightest for finding, reading, and listing; middle for moving or writing given content; the primary agent's tier for analysis, design, and fixes). It does not encourage more delegation; the existing default of one agent for small tasks is unchanged, so it only lowers the cost of subagents that are already justified, on any plan or tool. The example installation report's planned-artifact hashes were regenerated for the changed template.
- This repository's own delivery policy (`core/DELIVERY.md`, which governs developing the harness, not the installed `templates/embedded-core/policy/DELIVERY.md.tmpl`, which is deliberately unchanged so installed targets keep a stable baseline) now states two rules that were previously left to case-by-case conversation. An `agent-draft-pr` approval for a task covers the first push and Draft PR plus later normal non-force fix-up pushes for CI or review findings on the same task branch within the same approved scope, and still excludes other branches, new PRs, scope expansion, force-push, Ready, merge, and branch deletion. A new External Review Cadence section keeps external review user-initiated and, when the user lets the agent request it, limits requests to `WORKFLOW_ROUTING` High-risk changes (not docs-only or Quick changes unless the user asks), caps it at three rounds per PR after which only blocking findings are fixed and the rest are recorded as remaining risk (the user may raise the cap), and sends a root cause that keeps reappearing in narrower form to re-framing instead of further patching. Motivated by a 14-round external review on one PR whose late rounds kept narrowing the same root cause.

### Fixed

- The two symlink tests in `tests/test_install_policy_binding_hook.py` skip instead of erroring when the host cannot create symlinks (Windows without Developer Mode or elevation), as the other installer tests already do.
- Readiness checker on Git older than 2.36 (`scripts/check_target_agent_readiness.py`): `git worktree list --porcelain -z` needs Git 2.36+, so on Ubuntu 22.04's default Git 2.34.1 the checker always reported `target_is_git_repository: false` and a real repository was NOT_READY. When the `-z` call fails, the checker does not fall back to newline-delimited `worktree list` output, because a registered path containing a newline could forge a `worktree <path>` record; it instead asks `git rev-parse` for the resolved work tree, the administrative directory, and the common directory (refusing output whose line count shows a newline inside any of them), and accepts the target only when it is a main work tree whose repository is the target's own `.git` directory. A nested directory is refused, and on such old Git every linked worktree, every repository whose Git directory lives outside the target (`--separate-git-dir`, a submodule), and any copy of those is refused as well (fail-closed), because proving one registered would mean this program reading Git metadata outside the target root. `docs/DIRECT_AGENT_READINESS.md` now permits exactly this one fallback call.
- Windows pilot apply (`scripts/execute_target_project_pilot.py`): artifact creation passed `os.O_NOFOLLOW | os.O_CLOEXEC`, which Windows Python does not define, so every `--apply` raised `AttributeError`, rolled back, and exited 2 — the Core-only adoption walkthrough could not get past the pilot step on Windows even though the installer supports it. Reported with a patch from a downstream project. Windows now creates artifacts with `O_CREAT | O_EXCL | O_WRONLY | O_BINARY | O_NOINHERIT` (no newline translation; the Windows counterpart of close-on-exec); POSIX flags are unchanged. The pre-write occupied-path check now uses `os.path.lexists`, so a dangling symlink and, on Windows, a dangling directory junction (which `Path.is_symlink` misses) block the pilot before any write instead of relying on how `CreateFile(CREATE_NEW)` treats a reparse point; on POSIX this is equivalent to the previous `exists() or is_symlink()`. Review of the same change found two pilot defects that were not Windows-specific: an artifact-creation failure part-way through the write set lost track of the artifacts already created, so rollback left them behind while reporting `rollback_completed: true` (the tracking lists are now filled in place as each file and directory is made); and because `O_NOFOLLOW` guards only the leaf, a symlink or, on Windows, a junction in a parent directory could redirect a pilot write outside the target (the occupied-path check now refuses any parent component that is a symlink or reparse point, before any write). On Windows the same check also refuses a path component that is not a plain Windows file name (an alternate data stream such as `rules.md:pilot`, which creates its backing file as a second, untracked effect; a reserved device name; a forbidden character; or a trailing dot or space), mirroring the installer's Windows leaf rules. The Windows CI jobs now also run the pilot executor tests, in their own process.
- Git PATH-hijack hardening across every harness script that invokes `git` by bare name (`install_embedded_harness.py`, `install_python_profile.py`/`update_python_profile.py`, `check_policy_binding_drift.py`, `inspect_target_project.py`, `inspect_harness_lifecycle.py`, `check_target_agent_readiness.py`, `record_task_run.py`, `execute_target_project_pilot.py`, `check_harness_version.py`, `install_version_notification_hook.py`, `install_composed_profiles.py`, `attest_embedded_harness_baseline.py`, `attest_existing_governance_compatibility.py`): a bare `"git"` argv[0] is searched for by the operating system, and on POSIX an empty or `.` `PATH` entry makes that search include the current directory, while on Windows `CreateProcess` searches the current directory before `PATH` regardless of its content — or of whatever `PATH` a subprocess call's own `env=` gives the child, since that governs only the child's view of `PATH`, not how the OS locates the child executable itself — so a file literally named `git`/`git.exe` committed inside a target repository could run instead of the real Git whenever one of these tools' own working directory was inside that target, an ordinary way to invoke a tool that takes `--target-root`, not a misconfiguration. Found while adding Windows apply support (`CreateProcess`'s unconditional current-directory-first search made the same class of bug unavoidable by default there) but applies to every platform and predates that work. Each affected script now resolves `git` once from only `PATH`'s absolute entries (reusing the already Codex-reviewed resolution shape from the Windows/macOS apply work where a module already exposed one) and uses that absolute path as argv[0], which needs no further search on any platform; a Git executable that cannot be resolved this way fails closed with the same error shape each script already used for "Git absent" (two call sites whose surrounding `except (OSError, ValueError)` did not already cover the resolver's own exception type were widened to catch it too, so a resolution failure degrades the same way "Git absent" already did instead of surfacing as an unhandled traceback). `check_target_agent_readiness.py` and `record_task_run.py` (both installed verbatim into target repositories) use a small local, read-only `os.path`-based scan instead of `shutil.which`, keeping their existing no-`shutil` write-behavior guarantee intact; `shutil.which` itself was avoided everywhere in this change after it crashed (`_winapi` is unavailable) under this repository's own tests that mock `sys.platform` to simulate Windows while actually running on Linux.

### Added

- Optional terminology check add-on (`scripts/terminology_check.py`, `scripts/install_terminology_check.py`, `docs/HARNESS_TERMINOLOGY_CHECK.md`), a much smaller re-implementation of the unmerged #82: Claude Code `SessionStart`/`Stop` hooks that give one context line (user-visible text uses standard developer terms) and, before the agent reports completion, block once when lines added since the session baseline (`git stash create` snapshot or HEAD plus pre-existing untracked files; mid-session commits included) or the last assistant message contain an entry of the target-owned glossary `.ai-harness-terminology.tsv` (`avoid<TAB>prefer`, `re:` regex; starter created only when absent). Same hits after a block, or a second block in a row, become a warning; plan mode, no session id or no Git allow silently; errors allow with a notice (always exit 0). `install_self_healing_hook.py` gained a shared `_read_config` helper (no behaviour change).
- Fast path for Core-only install and update (`scripts/install_or_update_harness.py`, `tests/test_install_or_update_harness.py`): one command, preview by default and `--apply` to write, replacing the ten-step chain with four hand-written JSON files for the common case. It derives repository, default branch, base commit, and harness provenance from Git, carries everything else forward from the target's installation record (or defaults: agents `claude,codex`, policy bindings embedded in the installed `PROJECT_RULES.md`), and needs only `--project-local-authority` on a fresh install. Updates work for targets installed by any earlier version, including records without `lifecycle_baseline`: a file is replaced only when it equals the record's digest or the recorded harness commit's template re-rendered from this repository's Git history (CRLF-only differences count as unchanged); new artifacts are added; target-modified files block with a list, or are left as they are with `--keep-modified`; symlinks and hard links are refused. Rendering, provenance verification, and writes reuse the installer's `plan_artifacts`, `verify_harness_provenance_and_load_sources`, and all-or-rollback apply (fresh install on Linux, macOS, Windows) and the synchronizer's create-and-replace transaction (update apply on Linux), so records, readiness verification, the exact changed-path check, and rollback are the same as the detailed path. Previewed against copies of four installed targets: two would update 14 files, one (dev.12, CRLF checkout, no baseline) 17, and one (dev.12, 13 files, no baseline) is blocked by 5 locally edited files and would add 6 and update 8 with `--keep-modified`. `docs/HARNESS_ADOPTION_WALKTHROUGH.md` and the README now lead with this path; the detailed path is kept as the optional assurance path. Installed template content is unchanged.
- The three optional add-ons (`install_policy_binding_hook.py`, `install_version_notification_hook.py`, `install_self_healing_hook.py`) and the self-healing gate now install and run on Windows; previously every add-on installer crashed there (`O_CLOEXEC`/`O_NOFOLLOW` and a module-level `fcntl` import), and even where a hook could be written, its `python3` interpreter is the Microsoft Store stub on a stock Windows machine (exit 9009), so the hook would never run. That mattered because a downstream desktop app installs the harness from `main` on mostly Windows machines and the adoption template's Phase 6 now offers these add-ons. On POSIX the hook command is still exactly `python3 …`; on Windows the installer runs `python`, then `py -3` (resolved from absolute PATH entries only) and writes the first that reports Python 3, refusing when neither does, and duplicate detection accepts any of the three spellings so a repository shared between platforms does not collect one hook per interpreter. Windows file creation uses `O_BINARY | O_NOINHERIT` and writes `.claude/settings.json` without newline translation (the compare-and-swap and rollback compare bytes with the rendered text), path checks treat every reparse point (including junctions) as a link, and the target-root lock is the Core-only installer's own named mutex instead of `flock`. The gate locks its state with `msvcrt.locking` (bounded 30-second wait, reported as "not verified" on timeout), kills the whole process tree with `%SYSTEMROOT%\System32\taskkill.exe /T` on timeout (killing only `cmd.exe` left a test runner holding the output pipe), reads hook input as UTF-8 bytes and writes ASCII JSON. Windows limitations are documented: `cmd.exe` exits 1 for an unknown command, so there it counts as a failure rather than "did not run". On Windows the self-healing hook is written in exec form (`args`, Claude Code 2.1.139 or later), so no shell re-parses the validation command: Windows PowerShell 5.1, the hook shell without Git Bash, drops embedded double quotes from arguments passed to a native program. Verified with Windows Claude Code 2.1.312 under both Git Bash and PowerShell: all three add-ons installed into a Windows target, the SessionStart hooks ran, and the Stop gate blocked a failing change, escalated to a report when the agent stopped again without changes, and recorded a pass after the agent fixed the file. The Windows CI job now also runs the four add-on test modules.
- Optional self-healing loop add-on (`scripts/self_healing_gate.py`, `scripts/install_self_healing_hook.py`, `docs/HARNESS_SELF_HEALING_LOOP.md`): Claude Code `SessionStart`/`Stop` hooks that run the target's operator-declared validation command when an agent tries to end a turn on a tree the session changed and nothing has validated yet, block the stop with a bounded output tail and a no-test-weakening rule on failure, and switch to a one-time blocker report when the agent tries to stop again with no change since the failure (the loop budget's "no new evidence") or a per-session consecutive-failure backstop is reached. Never blocks for timeouts, commands that cannot run, bad configuration or internal errors (always exits 0, reports "not verified" via `systemMessage`). Installed only by an explicit `--apply`, outside the Core-only 19-artifact surface; the installer reuses the version-notification add-on's provenance chain and create/compare-and-swap/rollback transaction (`_read_committed_source_bytes` gained a `source_path` parameter and `_apply` gained `is_installed`/`label` parameters, both defaulting to the previous behaviour). `docs/HARNESS_ADOPTION_WALKTHROUGH.md` gained a post-install "optional add-ons" step and `prompt-engineering/templates/HARNESS_ADOPTION_TEMPLATE.md` a matching Phase 6: after installation the agent explains each add-on (policy binding, version notification, self-healing loop) with its runtime behaviour, asks whether to use it, asks the user to confirm the validation command for the self-healing loop, and installs only what the user chose after showing a dry run.
- Windows support for the embedded harness apply write surface (`scripts/install_embedded_harness.py`, `docs/EMBEDDED_HARNESS_INSTALLER.md`) on 64-bit Windows 10 1809+ (build 17763+, read through ntdll `RtlGetVersion`) on AMD64 and ARM64: a separate `_open_ntcreatefile` primitive calls ntdll `NtCreateFile` with `OBJECT_ATTRIBUTES.RootDirectory` set to a retained root directory HANDLE, one flat leaf as `ObjectName`, and `OBJ_CASE_INSENSITIVE | OBJ_DONT_REPARSE` (`0x00001000` per mingw-w64 `ntdef.h`; not `0x2000`). Microsoft does not document the flag's effect on a final component, so the read-only probe opens the system drive's `Documents and Settings` junction with it and requires `STATUS_REPARSE_POINT_ENCOUNTERED`; `STATUS_INVALID_PARAMETER` fails closed without retrying. Windows leaves additionally reject alternate data streams, reserved device names, and trailing dots or spaces. The retained root HANDLE denies rename and delete, artifact HANDLEs deny other writers, identity uses `FileIdInfo`, links use `FileStandardInfo`, rollback deletes the reopened and ID-verified file with `FileDispositionInfoEx` POSIX semantics, and a `Global\` named mutex keyed on the root's file ID replaces `flock`. Post-write readiness and Git inspection use the path `GetFinalPathNameByHandleW` returns for the retained HANDLE, without changing the working directory. Because `CreateProcess` searches the current directory before `PATH`, every Windows run sets `NoDefaultCurrentDirectoryInExePath`, keeps only absolute `PATH` entries, and requires `git.exe` in one of them. The only shared-code changes are the POSIX-only `fcntl` import, the Windows apply dispatch and its executable-lookup hardening call, and Windows branches in the `check_apply_platform` and retained-root dispatchers; Linux and macOS functions are unchanged. The probe also requires the target root's volume to report `FILE_SUPPORTS_POSIX_UNLINK_RENAME` (FAT and exFAT fail closed). Preflight checks that forbid symlinks in the project-local authority path and planned artifact paths now also treat every Windows reparse point, including junctions that `Path.is_symlink()` misses, as a link. `attest_embedded_harness_baseline.py`, `attest_target_project_pilot_refresh.py`, and `check_policy_binding_drift.py`, which became importable on Windows once `fcntl` was made POSIX-only, refuse Windows explicitly. The harness must be cloned with `core.autocrlf=false` on Windows because provenance compares working-tree bytes with pinned blobs. New CI jobs run the installer tests on `windows-latest` (x64) and `windows-11-arm` (arm64); the installer tests' fixtures now write LF files and skip POSIX-only or symlink-privileged cases where the host cannot run them. Repair, update, uninstall, and synchronization remain POSIX-only.
- macOS support for the embedded harness apply write surface (`scripts/install_embedded_harness.py`, `docs/EMBEDDED_HARNESS_INSTALLER.md`) on arm64 and x86_64 with a Darwin 20+ kernel (macOS 11+): a separate `_open_nofollow_any` primitive opens each flat leaf with `openat` beneath the retained root plus `O_NOFOLLOW_ANY` (`0x20000000`, xnu `bsd/sys/fcntl.h` since xnu-7195), replacing rather than combining with `O_NOFOLLOW` because xnu returns `EINVAL` for both together. The kernel-version gate is a safety requirement because older kernels ignore the unknown bit; a Python-exposed `os.O_NOFOLLOW_ANY` that disagrees with the pinned value fails closed. The Linux `/proc/self/fd` magic link used for post-write readiness and retained-root Git inspection has a macOS counterpart that `fchdir`s to the retained root descriptor, withholds empty and relative `sys.path` entries during that window, pins `PATH` to the directory of the `git` resolved before entering it, searched only among the original absolute `PATH` entries (or `os.defpath` when `PATH` is unset) because the pre-window working directory may already be the target, plus those absolute entries (so an empty, `.`, or relative `PATH` entry cannot run a target-planted `git` from the installer or the readiness checker), and restores all three. The read-only macOS probe also opens the SIP-protected `/etc` symlink with `O_NOFOLLOW_ANY` and requires `ELOOP`, so the kernel's enforcement is verified directly rather than inferred from the version string. Linux-only functions are unchanged; shared apply call sites go through small platform dispatchers that call them with the same arguments on Linux. `--check-apply-platform` reports macOS with the same keys plus `kernel_release` and `o_nofollow_any_flag`. Repair, update, uninstall, and synchronization stay Linux-only and still fail closed on macOS before writing. A new CI job runs the installer tests on `macos-15` (arm64) and `macos-15-intel` (x86_64). Windows remains unsupported.
- Linux arm64 (`aarch64`) support for the embedded harness apply write surface (`scripts/install_embedded_harness.py`, `docs/EMBEDDED_HARNESS_INSTALLER.md`): the `openat2` syscall number is now pinned per machine in an explicit table with its kernel-source citation (x86_64 and arm64 are both 437) instead of one x86_64 constant, and any machine absent from the table still fails closed before the first write. Linux x86_64 apply behavior, flags, capability probe, and rollback evidence are unchanged, and arm64 receives exactly the same guarantees. Because repair, update, uninstall, and synchronization reuse the installer's `openat2` primitive, their writes are enabled on Linux arm64 by the same gate. Adds a read-only `--check-apply-platform --target-root PATH` mode that runs only apply's platform gate and capability probe, without installation input, Git, lock, or writes, and prints a small JSON result (exit 0 supported, 2 unsupported, 1 error). The CI broad gate now also runs on an `ubuntu-24.04-arm` runner so the unmocked apply tests exercise a real arm64 kernel. macOS and Windows remain unsupported and fail closed.
- Core-only embedded harness uninstall (`scripts/uninstall_embedded_harness.py`, `docs/HARNESS_LIFECYCLE_UNINSTALL.md`, HARN-CORE-008): the first lifecycle stage that deliberately removes a previously-and-successfully-installed artifact. Removes an artifact only when its current bytes exactly match the digest recorded by a supplied installation/update report (all-or-nothing — any locally-modified or unsafe artifact blocks the entire operation with zero removals); an already-absent artifact does not block. No `--harness-root` or approved input chain is needed. Removal reads each artifact's full bytes into memory immediately before unlinking it through the retained root `openat2` authority, so a later failure in the same run recreates every already-removed artifact from its captured bytes via the installer's own create-and-verify primitives. Registered in `core/OWNERSHIP.md`; `docs/HARNESS_LIFECYCLE_INSPECTION.md`, `docs/HARNESS_ADOPTION_WALKTHROUGH.md`, `docs/ROADMAP.md`, and `docs/CURRENT_STATE.md` updated to reflect that uninstall now exists (synchronization remains the one open HARN-CORE-008 item).
- `docs/TARGET_PROJECT_ADAPTATION.md` §2에 target이 아직 Git repository가 아닌 경우(완전히 새 프로젝트)의 precondition 안내 추가: 로컬 `git init`은 agent가 직접 수행할 수 있지만, 원격 저장소 생성과 visibility 결정은 `core/SECURITY_BOUNDARIES.md`가 이미 소유하는 user-only 영역임을 명시하고, 실제 inspection 실행 전에 이 확인이 끝나야 함을 규정. Project Seed(§1-A) 대화는 이 확인과 순서 무관하게 먼저 나눌 수 있음을 명확히 함.
- `docs/EMBEDDED_HARNESS_INSTALLER.md`에 "별도 exact-byte 재비교가 새로운 증거를 주지 않는 경우" 절 추가 — 같은 세션이 같은 harness commit·입력 체인·수정되지 않은 installer/updater 코드로 이미 완료한 apply 결과를 별도 fresh worktree에 재-clone해 재비교하는 것이 새 증거를 만들지 않음을 명문화하고, 언제 독립 재현이 실제로 필요한지(installer/updater 로직 자체가 바뀌었을 때, 또는 CI/manual verification처럼 별도 evidence layer일 때) 구분함. `docs/HARNESS_LIFECYCLE_UPDATE.md`가 같은 근거로 cross-link.
- `docs/HARNESS_LIFECYCLE_UPDATE.md`에 refresh 후 최소 유용 installed-layout smoke 체크리스트(readiness 실행, installed schema sibling 참조, observability recorder/evaluator 상호 참조, artifact 개수/경로 일치) 등재 — update 자신의 자동 post-write 검증 범위(digest/readiness/agent-ready/path-set) 밖에 있는, observability가 켜졌을 때만 의미 있는 추가 확인 범위를 명시적으로 경계 지음.
- Project Seed 절(`docs/TARGET_PROJECT_ADAPTATION.md` §1-A): target project에 harness를 처음 채택할 때 inspection/adaptation 이전에 agent가 프로젝트를 자연어로 먼저 물어보고, 그 답변을 target project 소유 자유 형식 문서로 정리하도록 규정. 이 답변이 이후 `project_kind`, `selected_profiles`, `risk_signals`/`mutation_scope`, `protected_resources`를 결정하는 근거로 명시적으로 연결됨(schema 자체는 변경 없음 — agent가 참고하는 근거일 뿐 자동 파싱 대상이 아님). `docs/HARNESS_ADOPTION_WALKTHROUGH.md` Track 1에 0단계로 등록.
- provenance-only Pilot refresh attestation (`scripts/attest_target_project_pilot_refresh.py`, `docs/HARNESS_LIFECYCLE_UPDATE.md`): for an already-installed target whose bootstrap/adoption plan is byte-identical to a prior accepted plan except for `harness_source`/`source`, mechanically re-derives the Pilot evaluation from the same retained pilot record using the unmodified evaluator logic instead of requiring a fresh real Pilot execution on every Harness commit bump; `target-project-pilot-evaluation` schema bumped to `schema_version: 2` to add the honestly-labeled `carried-forward-bootstrap-equivalence` `evidence_scope.source` value
- synthetic Core-only onboarding reference documentation and focused regression coverage connecting checked-in inspection, adaptation, bootstrap, pilot-evaluation, and no-write installer dry-run boundaries
- repository-owned project memory baseline: product vision, reference architecture, two-track roadmap, current-state record, and durable product-scope/project-memory ADRs; this clarifies that Generic Development Harness is the primary product and agent-operation automation is optional
- Core-only embedded direct-agent harness installer contract
  (`docs/EMBEDDED_HARNESS_INSTALLER.md`), registered in `core/OWNERSHIP.md`
- target-project-owned installation-request contract
  (`schemas/embedded-harness-installation-request.schema.json`) binding the
  adaptation plan, bootstrap/adoption plan, accepted pilot evaluation,
  harness provenance, target identity, default branch, expected base
  commit, exact task branch, selected direct agents, target ownership, and
  no-overwrite policy
- strict machine-readable installation-report contract
  (`schemas/embedded-harness-installation-report.schema.json`) whose
  invariants reject impossible combinations such as an `installed` result
  with incomplete writes, a non-`READY` readiness result, a dry run that
  performed writes, a `blocked` result with remaining writes, a
  `rolled-back` result claiming installation success, and a successful
  installation whose selected agent is not reported ready
- deterministic checked-in installer request/report examples
  (`examples/embedded-harness-installation-request.example.json`,
  `examples/embedded-harness-installation-report.example.json`)
- first write-capable installer (`scripts/install_embedded_harness.py`)
  with a read-only dry run by default and writes only under an explicit
  `--apply`
- dedicated Core-only target bundle (`templates/embedded-core/**`) rendered
  into a bounded flat `.ai-harness-*` artifact set plus top-level
  `PROJECT_RULES.md` and the selected agent entry adapters
- harness-source provenance verification (repository identity, exact
  `HEAD`, `VERSION`, bundle containment, symlink-escape rejection) using
  fixed-argument, non-shell, read-only Git calls
- target precondition verification (repository identity, approved task
  branch, non-default and non-detached `HEAD`, exact expected base commit,
  clean worktree, harness/target non-overlap)
- bounded template rendering with an explicit placeholder allowlist,
  exactly-once placeholder occurrence, inert binding values that cannot
  inject readiness markers or structural authority links, and no template
  expression evaluation
- Linux/x86_64 `openat2` apply boundary with a fail-closed capability probe,
  cooperative nonblocking target-root lock, retained descriptors, digest and
  inode verification, changed-path equality verification, and truthful
  `st_nlink` rollback evidence
- focused installer tests (`tests/test_install_embedded_harness.py`) using
  temporary synthetic Git repositories only, covering input/provenance,
  path and collision safety, rendering safety, apply/rollback, CLI exit
  contracts, and the complete report/request schema invariants evaluated
  against the real schema documents
- structural bundle coverage inside the focused installer tests: bundle
  encoding, the exactly-once placeholder contract, the required readiness
  markers, the required structural authority links, and a regeneration
  check proving the checked-in example report matches the checked-in
  bundle

### Changed

- `scripts/validate_harness.py` now also requires the direct-agent
  readiness artifacts and the new installer artifacts in `REQUIRED_PATHS`
  (inventory only; the repository validator still reports exactly 11
  structural checks)

### Fixed

- complete real-schema runtime validation of all four installer input
  documents (adaptation plan, bootstrap/adoption plan, pilot evaluation,
  installation request) using a bounded, standard-library-only Draft
  2020-12 subset evaluator embedded in the installer itself, which fails
  closed on any schema assertion keyword it does not understand; an
  unapproved additional top-level field, an omitted schema-required
  property the installer's own extraction never read, and an
  invalid bootstrap/pilot state combination are now all rejected before
  any target write
- byte-for-byte pinned-source-provenance verification: every template,
  the readiness script, the readiness schema, and all four input-document
  schemas are now verified against the exact pinned harness commit's Git
  blob content — not merely a `git status` clean check followed by a
  later unbound read — before being used for schema loading, rendering,
  verbatim installation, or post-write readiness execution; an
  uncommitted modification to any of them is rejected before any target
  write, and the post-write readiness check now executes the
  already-verified cached bytes instead of re-reading the script from
  disk
- one canonical target base commit: the installation request's
  `target_project` no longer carries its own commit field, so two
  divergent commit values on the request side are structurally
  impossible; `expected_target_base_commit` is now required to equal the
  adaptation plan's, bootstrap/adoption plan's, and pilot evaluation's own
  `target_project.observed_commit`, in addition to the target's actual
  `HEAD` (`schemas/embedded-harness-installation-request.schema.json`,
  `schemas/embedded-harness-installation-report.schema.json`)
- cooperative rollback threat model: the target-root advisory lock excludes
  cooperating harness operations, while an uncooperative same-authority
  actor is explicitly outside that model; detected replacement, hard-link,
  digest, or root-identity interference fails closed without claiming
  complete cleanup

## 0.1.0-dev.12 - 2026-08-02

### Added

- explicit target-project-owned bounded pilot-record contract
  (`schemas/target-project-pilot-record.schema.json`)
- deterministic checked-in pilot-record design example
  (`examples/target-project-pilot-record.example.json`)
- read-only, deterministic target-project pilot-evaluation contract
  (`schemas/target-project-pilot-evaluation.schema.json`)
- deterministic checked-in pilot-evaluation example
  (`examples/target-project-pilot-evaluation.example.json`)
- read-only target-project pilot evaluator
  (`scripts/evaluate_target_project_pilot.py`)
- explicit path selection from supplied pilot evidence (no target-path
  inference, no filesystem existence check)
- required artifact-role coverage and duplicate-role/duplicate-path
  rejection
- managed-path coverage evaluation and protected-resource overlap
  detection, using normalized path-component-prefix semantics
- required adoption-stage evidence evaluation (missing/extra/reordered/
  failed/not-performed stage detection)
- diff-review and human-approval evidence evaluation
- assurance-dependent rollback and production-verification evidence
  evaluation, derived from the supplied bootstrap plan's pilot requirements
- deterministic accepted/blocked pilot-evaluation decision with an explicit
  `installer_eligibility` signal that does not itself authorize
  installation
- explicit `evidence_scope` recording that supplied pilot evidence was not
  independently observed by the evaluator
- source-bootstrap-plan-blocked propagation into the pilot evaluation
- focused evaluator tests
  (`tests/test_evaluate_target_project_pilot.py`)
- repository-validator coverage for the new pilot artifacts

### Changed

- target-project adaptation contract documentation
- three-layer architecture status and roadmap
- ownership mapping
- README status, examples, and roadmap
- repository validator version and required paths

### Fixed

- pilot branch-contract regression coverage strengthened: real CLI
  invocations now directly prove exact-`HEAD` and task/default-branch
  equality rejection (not only the underlying helper functions), a
  test-only `git check-ref-format --branch` oracle cross-checks the bounded
  branch matrix, and repository-validator runtime probes independently
  re-verify the exact/case-sensitive/non-prefix equality boundary against
  alternate-root mutations, all without changing runtime or schema
  behavior

- pilot task-branch validation now rejects exact reserved `HEAD`, preserves
  Git-oracle parity coverage, and retains direct default-branch equality
  regression protection without invoking Git

- pilot task-branch validation now follows a bounded Git-compatible grammar,
  remains runtime/schema aligned without Git invocation, and rejects exact
  equality with the supplied target default branch

- bootstrap safe-path diagnostics now validate every list item by index,
  keep structured invalid values out of diagnostics, and defer duplicate
  hashing until after type and path validation

- test-discovery bytecode-write prevention for the pilot evaluator: the
  focused test module now sets the interpreter's bytecode-write control
  before importing the evaluator, so no ordering of unittest discovery can
  create `scripts/__pycache__` for it
- complete direct bootstrap-plan validation in the pilot evaluator:
  `harness_source`, the `source_plan_mode`<->`selected_profiles`
  relationship, bounded/unique `classification_evidence`, and the exact
  `assurance-level-below-minimum` conflict relationship (present iff
  classification is insufficient, exactly one, subject equal to
  `assurance.selected_level`) are now independently re-validated rather
  than trusted
- bootstrap path safety parity: the source planner's path-safety helper and
  the bootstrap-plan schema's shared `safe_repo_relative_path` definition
  now reject every C0 control character and a BOM, matching the pilot
  evaluator's existing runtime contract
- pilot-evaluation output-schema conflict-subject coverage: every subject
  the evaluator can emit (long artifact paths, leading/trailing-space
  paths, artifact-role/stage/assurance-level/review-field identifiers, and
  `unknown`) is representable by `$defs.conflict_subject`, without a
  narrower `maxLength` or whitespace restriction than the runtime contract
  imposes
- exact selected/minimum assurance-rank relationship and conflict
  code/source relationship independently encoded in the pilot-evaluation
  output schema
- non-echoing unsafe-path diagnostics: `_require_unique_safe_paths()` now
  reports the exact `property[index]` of a rejected path instead of
  interpolating the rejected value itself
- source-plan conflict subject/managed-path relationship: a
  `source-plan-conflict.subject` must be exactly one entry in the bootstrap
  plan's already-validated `managed_paths`, not merely any safe
  repository-relative path
- exact code-specific conflict-subject schema: every pilot-evaluation
  conflict code now maps to its exact subject category (artifact role,
  stage ID, a bounded review-field const, `unknown` for
  `stage-order-mismatch`, or a managed directory path/assurance-level
  identifier for `source-bootstrap-plan-blocked`), replacing the
  broad, code-independent `conflict_subject` fallback
- removed an unreachable `return target` statement in
  `_require_selected_profiles()`

### Safety

- no target-project access
- no Git inspection
- no file or directory write
- no command execution
- no installation
- no deployment
- no production access
- no independent observation of supplied pilot evidence
- no dependency

## 0.1.0-dev.11 - 2026-07-31

### Added

- explicit target-project-owned project-adoption assurance contract
  (`schemas/project-adoption-assurance.schema.json`)
- deterministic checked-in assurance example
  (`examples/project-adoption-assurance.example.json`)
- Lite / Standard / High Assurance classification semantics
- deterministic risk-signal-to-minimum-required-level calculation
- contradictory risk-signal rejection
- additive common controls that never weaken Generic Core requirements
- read-only target-project bootstrap/adoption dry-run plan schema
  (`schemas/target-project-bootstrap-adoption-plan.schema.json`)
- deterministic checked-in bootstrap/adoption plan example
  (`examples/target-project-bootstrap-adoption-plan.example.json`)
- read-only target-project bootstrap/adoption dry-run planner
  (`scripts/plan_target_project_bootstrap_adoption.py`)
- Core-only and bounded Python profile-aware source-plan support
- source-plan canonical provenance verification
- under-classification blocking (`assurance-level-below-minimum`)
- source-plan conflict propagation (`source-plan-conflict`)
- deterministic required controls, artifact roles, and adoption stages per
  assurance level
- artifact-role planning without target-path selection
- pilot requirements (never performed by this planner)
- focused planner tests
  (`tests/test_plan_target_project_bootstrap_adoption.py`)
- repository-validator coverage for the new artifacts

### Changed

- three-layer architecture status and roadmap
- target-project adaptation contract documentation
- ownership mapping
- README status and examples
- repository validator version and required paths

### Fixed

- fail-closed secret-like and command-like prose rejection extended to every
  free-form source-plan field consumed by the bootstrap/adoption planner
  (`inspection_evidence`, `planned_actions[].reason`, `conflicts[].reason`,
  `selected_profiles[0].selection_evidence`,
  `resolved_profiles[0].selection_evidence`,
  `resolved_profiles[0].evidence_requirements`,
  `profile_contributions[].reason`), reusing the single shared safe-prose
  boundary instead of weaker parallel checks
- output-schema safe-prose parity: the same restrictions now apply to every
  free-form prose value in the emitted bootstrap/adoption plan
  (`selected_profiles[].selection_evidence`, `required_artifacts[].reason`,
  `adoption_stages[].reason`, `conflicts[].reason`), via a shared
  `$defs.evidence_item` reference
- `assurance.minimum_required_level` is now independently derived from
  `assurance.risk_signals` inside
  `schemas/target-project-bootstrap-adoption-plan.schema.json`, matching the
  runtime planner's High Assurance > Standard > Lite precedence exactly
- `prepare-draft-pr` moved after `run-focused-validation` and
  `run-broad-validation` in the declarative adoption-stage order for every
  assurance level

### Safety

- no target-project access
- no file or directory write
- no command execution
- no actual pilot
- no installer
- no dependency

## 0.1.0-dev.10 - 2026-07-30

### Added

- explicit target-project render-context schema
  (`schemas/target-project-render-context.schema.json`)
- deterministic render-context example
  (`examples/target-project-render-context.example.json`)
- read-only in-memory render-preview schema
  (`schemas/profile-contribution-render-preview.schema.json`)
- deterministic checked-in preview example
  (`examples/profile-contribution-render-preview.example.json`)
- read-only in-memory profile-contribution render preview program
  (`scripts/preview_profile_contribution_render.py`)
- exact 13 supplied bindings and evidence verification
- static contribution content preview (unchanged)
- in-memory Python template substitution
- render-plan, profile-manifest, and render-context provenance and source
  digest verification
- blocked preview propagation
- focused preview tests
  (`tests/test_preview_profile_contribution_render.py`)
- repository-validator coverage for the new artifacts

### Changed

- target-project adaptation contract
- profile-contract implementation status
- three-layer architecture status and roadmap
- ownership mapping
- README status and examples
- repository validator version and required paths

### Safety

- no target-project access
- no file write or directory creation
- no file copy
- no installer, synchronizer, or upgrader
- no command execution (validation-command bindings treated as inert text)
- no network, Git, or subprocess access
- no dependency
- existing planners, render-plan schema, and render-plan example unchanged

## 0.1.0-dev.9 - 2026-07-30

### Added

- profile-contribution render-plan schema
  (`schemas/profile-contribution-render-plan.schema.json`)
- deterministic checked-in render-plan example
  (`examples/profile-contribution-render-plan.example.json`)
- non-operational Python contribution render planner
  (`scripts/plan_profile_contribution_render.py`)
- contribution source hashing
- deterministic target-path mapping
- template-placeholder requirement extraction
- focused render-plan tests
  (`tests/test_plan_profile_contribution_render.py`)
- repository-validator coverage for the new artifacts

### Changed

- target-project adaptation contract
- profile-contract implementation status
- three-layer architecture status and roadmap
- ownership mapping
- README status and examples
- repository validator version and required paths

### Safety

- no automatic profile selection
- exactly one explicit `python` profile
- exactly one managed root
- no target-project access
- no binding values
- no template substitution
- no rendered content
- no file copy
- no file write
- no renderer or installer
- no network, Git, subprocess, or command execution
- no dependency
- existing planners unchanged

## 0.1.0-dev.8 - 2026-07-30

### Added

- profile-aware dry-run plan schema
  (`schemas/profile-aware-adaptation-plan.schema.json`)
- explicit Python adaptation example
  (`examples/target-project-python-adaptation.example.json`)
- matching Python inspection example
  (`examples/target-project-python-inspection.example.json`)
- deterministic profile-aware plan example
  (`examples/profile-aware-adaptation-plan.example.json`)
- read-only profile-aware planner
  (`scripts/plan_profile_aware_adaptation.py`)
- focused planner tests
  (`tests/test_plan_profile_aware_adaptation.py`)
- repository-validator coverage for the new artifacts

### Changed

- adaptation contract with bounded profile-aware planning semantics
- profile contract implementation status
- three-layer roadmap
- ownership mapping
- README status and examples
- repository validator version and required paths

### Safety

- no automatic profile selection
- exactly one explicit `python` profile supported
- no target-project access
- no target mutation
- no command execution
- no Git or network access
- no installation or rendering
- no dependency
- existing Core-only planner unchanged
- multiple-profile composition deferred

## 0.1.0-dev.7 - 2026-07-30

### Added

- 실험적 concrete Python profile manifest(`profiles/python/profile.json`)
- Python instruction 문서
  (`profiles/python/instructions/PYTHON_PROJECT_RULES.md`)
- 재사용 가능한 prompt fragment
  (`profiles/python/prompts/PYTHON_CONTEXT.md`)
- 선언적 validation 문서
  (`profiles/python/validation/PYTHON_VALIDATION.md`)
- 비운영 render template
  (`profiles/python/templates/PYTHON_PROJECT_RULES.md.tmpl`)
- focused Python-profile 테스트(`tests/test_python_profile.py`)
- 신규 package에 대한 repository validation

### Changed

- profile-contract 구현 상태(`profiles/PROFILE_CONTRACT.md`)
- Layer 2 architecture 상태(`docs/THREE_LAYER_MODEL.md`)
- ownership mapping(`core/OWNERSHIP.md`)
- README 상태와 로드맵
- validator 버전, required paths, profile 검사

### Safety

- 실제 project inspection이 여전히 필수입니다
- 자동 선택은 없습니다
- profile-aware planning은 없습니다
- 대상 저장소 접근이나 mutation은 없습니다
- 설치나 렌더링은 없습니다
- command 실행은 없습니다
- dependency 추가는 없습니다
- Generic Core는 override되지 않습니다
- `generic` profile은 추가하지 않았습니다

## 0.1.0-dev.6 - 2026-07-29

### Added

- read-only Core-only dry-run planner CLI
  (`scripts/plan_core_only_adaptation.py`)
- target-project inspection-snapshot schema and example
  (`schemas/target-project-inspection.schema.json`,
  `examples/target-project-inspection.example.json`)
- Core-only adaptation-plan schema and deterministic example
  (`schemas/core-only-adaptation-plan.schema.json`,
  `examples/core-only-adaptation-plan.example.json`)
- focused planner tests (`tests/test_plan_core_only_adaptation.py`)
- repository validation for the new artifacts, including byte-for-byte
  regeneration of the checked-in plan example

### Changed

- adaptation contract with supplied inspection-snapshot and Core-only
  dry-run plan semantics
- three-layer implementation status and roadmap
- ownership mapping
- README status, usage, examples, exit codes, and roadmap
- validator version and required paths

### Safety

- planner accepts only Core-only manifests (`selected_profiles == []`)
- planner reads only two supplied JSON files
- planner outputs to stdout only
- planner performs no target-project access or mutation
- planner performs no rendering, installation, synchronization, or upgrade
- conflicts produce a blocked descriptive plan, never a partial mutation
- no concrete profile was added
- no dependency was added

## 0.1.0-dev.5 - 2026-07-29

### Added

- mandatory project-level adaptation inspection evidence
  (`inspection_evidence`)
- Core-only adaptation design example
  (`examples/target-project-core-only-adaptation.example.json`)
- deterministic Core-only adaptation validation
- mutation tests for optional-profile and inspection-evidence behavior

### Changed

- `selected_profiles`는 이제 명시적으로 필수이지만 빈 배열을 허용
- adaptation schema와 profile-bearing example에 `inspection_evidence` 추가
- three-layer composition 문구를 "zero or more selected profiles"로 갱신
- adaptation example ownership mapping에 Core-only 예시 추가
- README 상태, 설계 예시 목록, 로드맵 갱신
- validator 버전과 required paths 갱신

### Fixed

- Optional Profiles 서술과 `selected_profiles.minItems: 1`의 모순
- 구체적 profile 없이 Generic Core만 채택하는 상태를 표현할 수 없던 문제
- profile을 선택하지 않을 때 공통 project-inspection 근거가 없던 문제

이번 사전 릴리스에서도 구체적 profile, planner, installer, renderer,
synchronizer, upgrader는 추가하지 않았으며, 실제 대상 프로젝트를 접근하거나
mutation하지 않았습니다.

## 0.1.0-dev.4 - 2026-07-28

### Added

- normative profile contract (`profiles/PROFILE_CONTRACT.md`)
- normative target-project adaptation contract
  (`docs/TARGET_PROJECT_ADAPTATION.md`)
- profile manifest JSON Schema (`schemas/profile-manifest.schema.json`)
- target-project adaptation JSON Schema
  (`schemas/target-project-adaptation.schema.json`)
- profile manifest design example
  (`examples/profile-manifest.example.json`)
- adaptation manifest design example
  (`examples/target-project-adaptation.example.json`)
- deterministic contract validation
  (`profile_and_adaptation_contracts` validator check)
- mutation-based contract regression tests

### Changed

- profile과 adaptation ownership을 `profiles/PROFILE_CONTRACT.md`와
  `docs/TARGET_PROJECT_ADAPTATION.md`로 명시
- three-layer architecture 문서에 Layer 2/3 계약 링크와 composition 단계
  구분 추가
- README 상태, 디렉터리 개요, 로드맵 갱신
- repository validator의 required paths와 JSON 텍스트 처리 확장

구체적인 profile 구현, 설치, 렌더링, 동기화, 대상 프로젝트 mutation, upgrade
실행은 이번 사전 릴리스에도 포함되지 않으며 계속 미룹니다.

## 0.1.0-dev.3 - 2026-07-28

### Added

- deterministic broad harness validator (`scripts/validate_harness.py`)
- broad validation wrapper (`scripts/check_harness.sh`)
- validation regression tests (`tests/test_validate_harness.py`)
- configurable opt-in pre-push guard (`.githooks/pre-push`)
- pre-push guard regression tests (`tests/test_pre_push_guard.py`)
- repository PR template (`.github/pull_request_template.md`)
- GitHub Actions validation workflow (`.github/workflows/validate.yml`)

### Changed

- validation automation ownership을 `core/VALIDATION.md`로 명시
- delivery guard와 PR template ownership을 `core/DELIVERY.md`로 명시
- README의 validation과 hook 사용 안내 갱신
- 만료된 bootstrap exception 문구를 역사적 상태로 명확화

profile, 설치 도구, 대상 프로젝트 렌더링, 업그레이드 자동화는 이번 사전
릴리스에도 포함되지 않으며 계속 미룹니다.

## 0.1.0-dev.2 - 2026-07-28

### Added

- 범용 prompt-authoring standard (`prompt-engineering/AUTHORING_STANDARD.md`)
- 완전한 implementation prompt template
- 완전한 read-only investigation prompt template
- 설정 가능한 language policy와 필수 execution recommendation 규칙
- full-prompt delivery 계약과 17개 필수 prompt 섹션 계약
- delivery mode 선택 요건과 `Final report` 내부 ChatGPT review handoff 규칙

### Changed

- prompt-authoring standard와 reusable prompt template의 소유권을 future
  placeholder에서 실제 owner로 지정

이번 사전 릴리스에도 validation automation, CI workflow, Git hook, PR template,
profile, 설치 도구는 포함되지 않습니다.

## 0.1.0-dev.1 - 2026-07-28

### Added

- repository-local governance entry documents
- 범용 ownership 및 authority precedence
- security boundaries와 외부 효과 승인 경계
- 분리된 validation evidence layers
- supervised Git/PR delivery policy
- fail-closed failure policy
- three-layer architecture 설명

이번 사전 릴리스에는 profile, script, template, CI, 설치 도구가 포함되지 않습니다.
