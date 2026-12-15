# Harness Adoption Template

이 template은 [`../../docs/HARNESS_ADOPTION_WALKTHROUGH.md`](../../docs/HARNESS_ADOPTION_WALKTHROUGH.md)의
단계들을 사람이 직접 실행하는 대신 **agent가 대신 조사·초안·미리보기까지
수행하고, 실제 쓰기가 필요한 지점마다 멈춰서 승인을 받도록** 구조화한
계약입니다. 사용자는 대상 프로젝트 경로와 대략적인 목표만 제공합니다.

일반적인 Core-only 설치·업데이트는 walkthrough의 "빠른 경로"
(`scripts/install_or_update_harness.py`)가 기본입니다. 이 template은 pilot과
assurance 기록이 필요할 때만 씁니다.

이 계약 자체는 [`../AUTHORING_STANDARD.md`](../AUTHORING_STANDARD.md)가
소유하는 여섯 섹션 형식의 구현입니다. 개별 lifecycle 단계의 정확한 계약은
여전히 각 owner 문서(`docs/EMBEDDED_HARNESS_INSTALLER.md`,
`docs/TARGET_PROJECT_ADAPTATION.md`,
`docs/TARGET_PROJECT_PILOT_EXECUTION.md` 등)가 소유하며, 이 template은
그것을 재정의하지 않습니다.

## 이 template이 자동화하지 않는 것

harness의 핵심 설계는 "증거 없이 추론하지 않는다"입니다. 이 template은 그
설계를 우회하지 않습니다.

- agent가 target project를 실제로 관측하지 않고 adaptation manifest,
  assurance 근거, pilot plan을 지어내지 않습니다. 관측할 수 없는 사실은
  빈 칸으로 남기고 사용자에게 묻습니다.
- **target-root에 대한 실제 쓰기가 두 지점에 있습니다**: pilot 실행(task
  branch 생성 + 사전 선언된 artifact commit)과 최종 설치 apply. 이 두
  지점은 각각 **명시적 승인 없이는 수행하지 않습니다.**
- Ready, merge, target 저장소에 대한 push/PR 생성, 배포는 이 template의
  범위 밖입니다. 그건 harness가 아니라 대상 프로젝트 자신의
  `PROJECT_RULES.md`/`core/DELIVERY.md`가 통제합니다.

사용법:

1. 아래 `TEMPLATE BODY`를 복사합니다.
2. `{{TARGET_PROJECT_PATH}}`와 `{{ADOPTION_GOAL}}`만 채웁니다. 나머지는
   agent가 조사해서 채웁니다.
3. 두 개의 승인 지점(Phase 2, Phase 4)에서 결과를 검토한 뒤 진행 여부를
   답합니다. 설치 뒤 Phase 6에서 선택 add-on을 쓸지 묻는 질문에 답합니다.

---

## TEMPLATE BODY

Task
====

**Type:** implementation (harness adoption, multi-phase, approval-gated)

harness 저장소(`{{HARNESS_ROOT}}`, 기본값은 이 저장소 자신의 로컬 checkout)를
대상 프로젝트 `{{TARGET_PROJECT_PATH}}`에 적용합니다. 목표:
{{ADOPTION_GOAL}}.

`docs/HARNESS_ADOPTION_WALKTHROUGH.md`의 Track 1(Core-only)을
따릅니다. 이 harness에는 언어/framework별 profile이 없습니다(제거됨).
목표가 특정 언어/framework 지원을 요구해도 profile을 추론하거나 지어내지
말고, Core-only만 진행한 뒤 그 규칙은 target project가 소유하는
project-local 문서로 다뤄야 한다는 사실을 보고합니다.

단계는 아래 Phase 순서를 따르며, Phase 2와 Phase 4 끝에서 멈춰 사용자
승인을 받습니다.

**Phase 1 — 조사 (read-only)**

- `scripts/inspect_target_project.py --target-root {{TARGET_PROJECT_PATH}} --project-kind ... --default-branch ...`를
  직접 실행해 실제 inspection snapshot을 얻습니다. `--project-kind`는
  관측된 사실(주 언어, 배포 형태 등)로 판단하고, 애매하면 후보를 제시하고
  사용자에게 묻습니다.

**Phase 2 — 초안 작성과 계획 (read-only, 파일 안 씀)**

- adaptation manifest, assurance 계약을 스키마에 맞춰 초안 작성합니다.
  `protected_resources`와 `managed_paths`는 target의 실제 디렉터리 구조를
  보고 제안하되, 최종 결정은 사용자 확인을 받습니다.
- `plan_core_only_adaptation.py` → `plan_target_project_bootstrap_adoption.py`를
  실행해 bootstrap plan까지 얻습니다.
- pilot plan을 초안 작성합니다. bootstrap plan이 요구하는 모든
  `required_roles`/`required_stages`를 커버해야 합니다.
- **여기서 멈춥니다.** bootstrap plan과 계획된 pilot artifact 내용을
  요약해 보고하고 승인을 요청합니다.

**Phase 3 — Pilot 실행과 평가 (승인 후에만, target-root 쓰기)**

- 승인 후 `scripts/execute_target_project_pilot.py ... --apply`로 실제
  task branch를 만들고 사전 선언된 artifact를 commit합니다.
- `scripts/evaluate_target_project_pilot.py`로 평가합니다. `blocked`면
  이유를 사실대로 보고하고 중단합니다(재시도로 통과시키려 하지 않습니다).

**Phase 4 — 설치 미리보기 (읽기 전용)**

- installation request를 초안 작성하고 `--apply` 없이 dry-run으로
  실행해 계획된 artifact 목록과 diff를 보여줍니다.
- **여기서 다시 멈춥니다.** 설치될 정확한 파일 목록과 내용 요약을 보고하고
  최종 승인을 요청합니다.

**Phase 5 — 설치 (승인 후에만)**

- 승인 후에만 `--apply`로 실제 설치를 수행하고 installation report를
  보고합니다.

**Phase 6 — 선택 add-on 묻기 (원한다고 답한 것만, 승인 후에만)**

- `docs/HARNESS_ADOPTION_WALKTHROUGH.md`의 "설치 이후 — 선택 add-on" 표에
  있는 add-on을 각각 한 줄로 설명하고(런타임 동작 포함) 쓸지 묻습니다.
- 원한다고 답한 add-on은 표의 "설치 시 사용자에게 받을 것" 칸에 적힌 값(예:
  검증 명령)을 묻습니다. target에서 관측한 후보를 제안할 수는 있지만 확정은
  사용자가 합니다.
- 원한다고 답한 add-on만 dry-run 결과를 보여 주고, 승인 후에만 `--apply`합니다.
  아무것도 원하지 않으면 그대로 끝냅니다.

Stop after Phase 6 완료 보고. target 저장소에 대한 commit 추가 정리, push,
PR 생성은 하지 않습니다.

---

Acceptance criteria
===================

- Phase 1의 모든 관측값은 실제로 target에서 확인한 것이어야 하며, 추론한
  값은 "추론"이라고 명시해야 합니다.
- Phase 2에서 만든 모든 계획은 dry-run이어야 하며 `writes_performed: false`
  여야 합니다.
- Phase 3과 Phase 5의 쓰기는 각각 명시적 사용자 승인 **이후에만** 수행되어야
  합니다.
- Phase 6의 add-on은 사용자가 원한다고 답하고 dry-run을 승인한 것만 설치되어야
  하며, 묻지 않거나 답이 없는 add-on은 설치되지 않아야 합니다.
- pilot 평가가 `blocked`면 target을 그대로 두고 이유를 보고해야 합니다
  (deleted task branch 정리는 harness 도구의 rollback이 자동 수행).
- 최종 보고는 실제로 만들어진 파일, 실제 관측된 commit SHA, 실제 evaluator
  판정만 포함해야 하며 예상값을 사실처럼 적지 않습니다.

---

Safety and authority
====================

**Authority category:** Change-authorized, phase-gated

- Harness repository: {{HARNESS_ROOT}} (read-only 소스)
- Target repository: {{TARGET_PROJECT_PATH}}
- Allowed external effects: target repository에 대한 로컬 task branch
  생성과 commit(harness 도구를 통해서만), harness lifecycle 도구 실행
- Prohibited external effects: target 저장소에 대한 push, PR 생성, Ready,
  merge, branch 삭제, 배포, 저장소 설정 변경, 승인 없는 target-root 쓰기
- Approved file/directory scope: target-root 안에서 이 template의 각
  Phase가 명시적으로 계획하고 승인받은 경로만 (exact safety boundary)
- Protected resources: Phase 2에서 확정한 `protected_resources` 목록
- Local commit authorized: harness 도구(`execute_target_project_pilot.py --apply`,
  `install_embedded_harness.py --apply` 등)를 통한 target task-branch
  commit만, Phase 3/5 승인 후에만
- Task-branch push authorized: {{PUSH_AUTHORIZED}}
- Draft PR authorized: {{DRAFT_PR_AUTHORITY}}
- Ready / merge / branch deletion / deployment authorized: 아니오. 항상
  대상 프로젝트 사용자의 별도 결정입니다.

harness repository 자신의 파일은 이 작업에서 변경하지 않습니다(이미 완성된
도구를 그대로 사용).

---

Relevant context
================

Read and obey:

- [`docs/HARNESS_ADOPTION_WALKTHROUGH.md`](../../docs/HARNESS_ADOPTION_WALKTHROUGH.md) —
  단계별 스크립트/스키마 지도
- [`docs/TARGET_PROJECT_ADAPTATION.md`](../../docs/TARGET_PROJECT_ADAPTATION.md),
  [`docs/EMBEDDED_HARNESS_INSTALLER.md`](../../docs/EMBEDDED_HARNESS_INSTALLER.md),
  [`docs/TARGET_PROJECT_PILOT_EXECUTION.md`](../../docs/TARGET_PROJECT_PILOT_EXECUTION.md) —
  각 Phase가 실제로 강제하는 계약

Verified current state:

{{VERIFIED_CURRENT_STATE}}

target repository가 dirty worktree이거나, 예상한 default branch가 아니거나,
origin identity가 목표와 다르면 즉시 멈추고 보고합니다.

harness 도구는 모두 `python3 scripts/<name>.py`로 실행하며, network 접근이나
`shell=True` subprocess를 쓰지 않습니다. Phase 6 add-on이 설치하는 hook은
예외일 수 있습니다: 표의 "설치 후 런타임 동작" 칸에 네트워크나 shell 실행이
적힌 add-on이 그렇습니다. 그래서 묻고 원할 때만 설치합니다.

---

Validation
==========

Focused validation:

- 각 Phase의 도구 실행 자체가 검증입니다: dry-run 결과(`blocked`/`accepted`
  여부), pilot 평가 결과, installation report의 `writes_completed`.
- Phase 3/5 이후 harness 도구가 자체적으로 수행하는 post-write 검증(readiness
  확인, digest 검증, 변경 경로 집합 검증)의 결과를 그대로 보고합니다.

target 저장소 자신의 broad validation(있다면)은 이 작업의 범위가 아닙니다 —
harness 설치 자체가 target의 기존 validation을 대체하거나 실행하지 않습니다.

Report these evidence layers separately:

- local agent 실행 결과(각 도구의 stdout JSON)
- target-project 자신의 CI(있다면, 관측한 경우만)
- 아직 수행하지 않은 evidence는 "not run"으로 명시

---

Delivery
========

**Delivery mode:** phase-gated local write, no remote delivery

이 template은 target repository에 **로컬 task branch commit까지만**
수행합니다. push, Draft PR, Ready, merge, branch 삭제, 배포는 수행하지
않으며, 그 이후 단계는 대상 프로젝트의 사용자가 별도로 결정합니다.

각 승인 요청 시점(Phase 2 끝, Phase 4 끝)에서 명확히 "진행할까요?"라고
묻고, 답을 받기 전에는 다음 Phase로 넘어가지 않습니다.

최종 보고에는 다음을 포함합니다.

- 실제로 만들어진 target task branch 이름과 commit SHA
- 실제로 설치된 artifact 목록(경로·역할)
- 각 Phase의 실제 도구 출력 요약(추측 없이)
- `blocked`로 중단된 경우 정확한 이유와 재시도에 필요한 조건
- target 저장소에 대해 수행하지 않은 것(push, PR, merge 등)의 명시적 확인

## END OF TEMPLATE BODY

---

## Optional modules

Add only when triggered:

- 대상 프로젝트가 이미 다른 governance 문서(`PROJECT_RULES.md` 등)를 가지고
  있으면 충돌 검토를 Phase 2에 추가
- 이미 설치된 target에 대한 재실행이라면 이 template 대신
  `docs/HARNESS_ADOPTION_WALKTHROUGH.md`의 Track 3(lifecycle 유지보수)을
  사용
