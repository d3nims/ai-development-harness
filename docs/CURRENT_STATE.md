# Current State

## Historical evidence base

- **Date:** 2026-08-04
- **Repository:** `d3nims/ai-development-harness`
- **Base branch:** `main`
- **Base SHA:** `0e640a95bcddfb6c3eb9a327cd51fd9c2dfe8ce5`
- **Latest merged implementation PR before the project-memory baseline:** PR #16,
  `Core-only embedded harness installer 추가 (#16)`

This is a historical evidence base for the project-memory baseline, derived from checked-in
`origin/main` content and Git history at task start. It is not a claim about the repository's
current branch, current HEAD, or current merged-PR order. Every task must re-verify exact
repository, remote, branch, SHA, and worktree state with Git during its own preflight.

## Current product state

The statements below describe the product capabilities maintained by this document. The
project-memory baseline itself is an implemented capability: it records product direction,
reference architecture, roadmap, current state, and durable decisions in the repository rather
than relying on conversation-only context.

## Implemented capabilities

- Generic Core policy owners and project-neutral governance.
- Repository-owned project memory: product vision, reference architecture, roadmap, current-state
  record, and ADRs.
- Core-only adaptation planning contracts.
- bootstrap/adoption assurance planning and bounded pilot-record evaluation.
- synthetic Core-only onboarding reference: inspection through accepted pilot evaluation and a
  provenance-rebound installer dry run without target mutation.
- Core-only embedded installer v1 with explicit `--apply`, dry run, conflict detection, provenance verification, retained-descriptor checks, rollback evidence, and installation report.
- read-only target direct-agent readiness validator.
- readiness의 구조적 검증을 보완하는 read-only task-run observability activity 신호
  (opt-in 상태·기록 개수·최근 기록 시각, 판단 없음).
- 설치 시 정책 역할별 행사 지점을 선언하게 하고(installation request `policy_bindings`,
  installation record에 보존), 그 선언이 계속 사실인지 read-only로 대조하는 drift 검사.
- 선택 add-on: Core-only 설치에 포함되지 않으며 각각 `--apply`로 명시적으로 설치해야
  받는다. 목록, 런타임 동작, 계약 문서는
  [HARNESS_ADOPTION_WALKTHROUGH.md](HARNESS_ADOPTION_WALKTHROUGH.md)의 add-on 표 한 곳이
  유지하며, 이 문서는 add-on을 따로 나열하지 않는다.
- existing target root governance를 변경하지 않고 compatibility layout과 readiness를 attest하는 read-only 경로.
- read-only target-project inspection executor that produces an adaptation input snapshot from
  an explicitly supplied local Git checkout.
- bounded Core-only lifecycle maintenance: missing-artifact repair and in-place update of
  previously installed, unmodified artifacts, both behind explicit `--apply`.
- bounded target-project pilot executor that performs one predeclared pilot behind explicit `--apply`
  and emits a pilot record built from observed Git and filesystem state.

## Partial or contract-only capabilities

- Target inspection executor는 local Git checkout의 origin, HEAD, tracked path와 고정된
  marker path만 read-only로 관측한다. project kind와 default branch는 추론하지 않고
  호출자가 명시적으로 공급해야 하며, network·target mutation·planning·installation은 수행하지 않는다.
- Pilot execution performs one predeclared bounded pilot in an approved target and observes the task
  branch, each created artifact's digest, and the resulting commit for itself. Stages a program cannot
  observe (external review, CI, specialist review, human approval) are still carried verbatim from the
  target's own declaration and are never verified or upgraded.
- Embedded direct-agent use has installed adapters/readiness boundaries, not an agent process runner.

## Limitations and blockers

- Lifecycle inspection은 installed report와 현재 artifact digest를 read-only로 비교한다. Core-only harness의 missing artifact는 provenance를 다시 확인한 뒤 explicit apply로만 복구할 수 있으며, Core-only update는 target이 수정하지 않은 기존 artifact만 원자적으로 교체한다.
- Bounded Core-only uninstall exists (removes only
  artifacts whose current bytes still match the retained installation/update report's digest,
  all-or-nothing). Bounded Core-only synchronization now exists: it combines update's replace
  capability and repair's create capability into one all-or-nothing operation, so a target
  installed before the harness's own artifact set grew (13 -> 15 -> 19 in this repository's
  history) can catch up without either program blocking the other. Lifecycle repair/update/
  synchronization are Core-only.
- The optional Profile layer (Layer 2) is empty: the `python`/`node` profiles and every
  profile planner, renderer, installer, updater, repair, migration, and composition program were
  removed because no installed target used them (all had `selected_profiles: []`). See the
  CHANGELOG Removed entry for the restore commit.
- No verified current core-product blocker is recorded at this base. These limitations are planned product gaps, not evidence of a failed installation.
- Current active product work at the starting base: none recorded in checked-in main history.

## Next recommended task

HARN-CORE-008(Safe lifecycle maintenance)이 완료되면서, 이 문서가 마지막으로 가리키던
단일 primary recommendation은 소진됐다. [ROADMAP.md](ROADMAP.md)에는 여전히 Partial인
Track A 항목(HARN-CORE-002, HARN-CORE-004)이 남아 있지만, 그중 무엇을 다음 단일
recommended task로 삼을지는 이 base 시점에서 재평가되지 않았다 — 다음 작업을 정하는
쪽에서 그 재평가를 먼저 수행해야 하며, 이 문서가 추측으로 다음 task ID를 지정하지
않는다.

Secondary optional operations work is listed in [ROADMAP.md](ROADMAP.md) (Track B) but has not
taken priority over Track A gaps and is not assumed to do so now.

Secondary optional operations work is listed in [ROADMAP.md](ROADMAP.md) but does not change this single primary recommendation.

## Maintenance rule

Update this document when a roadmap item merges, the recommended task changes, a major limitation is removed, a major blocker appears, or product scope changes.
