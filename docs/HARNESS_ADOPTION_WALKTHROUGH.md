# Harness Adoption Walkthrough

## 빠른 경로 — 설치와 업데이트 (기본)

Core-only 설치와 업데이트는 명령 하나로 합니다. 기본은 미리보기(아무것도
쓰지 않음)이고, 보여 준 변경을 `--apply`로 그대로 씁니다. target은 기본
브랜치가 아닌 task branch에 있고 worktree가 clean해야 합니다.

```bash
# 처음 설치: 프로젝트 고유 규칙 문서(이미 있는 Markdown)만 알려 줍니다.
python3 scripts/install_or_update_harness.py --target-root ../my-app \
  --project-local-authority docs/PROJECT_LOCAL_AUTHORITY.md
python3 scripts/install_or_update_harness.py --target-root ../my-app \
  --project-local-authority docs/PROJECT_LOCAL_AUTHORITY.md --apply

# 업데이트(옛 버전 설치본 포함): 값은 target의 설치 기록에서 가져옵니다.
python3 scripts/install_or_update_harness.py --target-root ../my-app
python3 scripts/install_or_update_harness.py --target-root ../my-app --apply
```

- 손으로 쓰던 JSON(adaptation, assurance, pilot plan, installation request)은
  필요 없습니다. repository·기본 브랜치·base commit은 target Git에서, harness
  출처는 이 checkout의 pinned commit에서, 나머지는 설치 기록 또는 기본값
  (agent `claude,codex`, policy binding은 설치된 `PROJECT_RULES.md`)에서
  가져옵니다. 바꾸려면 `--agents`, `--default-branch`, `--project-kind`를 씁니다.
- 업데이트는 harness가 설치한 뒤 **아무도 안 바꾼 파일만** 교체하고, 새
  버전에 생긴 파일을 추가합니다. "안 바꿨다"는 설치 기록의 digest와, 그
  기록이 가리키는 옛 harness commit의 template을 이 저장소 Git history에서
  다시 렌더링한 결과로 판단합니다(`lifecycle_baseline`이 없는 옛 기록도
  됩니다). 줄바꿈(CRLF)만 다른 파일은 안 바꾼 것으로 봅니다.
- target에서 고친 파일은 덮어쓰지 않고 목록으로 보여 주며 멈춥니다.
  고친 내용을 project-local authority 문서로 옮기고 되돌리거나,
  `--keep-modified`로 그 파일만 그대로 두고 나머지를 업데이트합니다.
- symlink·hard link·일반 파일이 아닌 경로는 거부합니다. 쓰기는 기존
  installer·synchronizer의 all-or-rollback 코드를 그대로 쓰며, 쓴 뒤
  readiness가 `READY`가 아니면 모두 되돌립니다. 설치 기록(provenance 포함)은
  상세 경로와 같은 모양으로 남습니다.
- 새로 설치는 Linux·macOS·Windows에서, 기존 파일 교체(업데이트)의 `--apply`는
  update와 같이 Linux(WSL 포함)에서 됩니다. 미리보기는 어디서나 됩니다.
- commit·push·PR은 하지 않습니다. 결과를 검토하고 task branch에서 직접
  commit합니다. 이 저장소가 바뀌어도 target은 자동으로 바뀌지 않으며, 이
  명령을 직접 실행할 때만 업데이트됩니다.

설치 뒤에는 아래 "선택 add-on"을 묻습니다.

## Assurance 경로 (선택)

pilot·assurance 기록이 필요한 경우에만 아래 상세 단계를 씁니다. 사람이 각
단계를 직접 실행하는 대신 agent가 조사부터 미리보기까지 대신 수행하고 실제
쓰기 지점에서만 승인을 받는 방식을 원한다면
[prompt-engineering/templates/HARNESS_ADOPTION_TEMPLATE.md](../prompt-engineering/templates/HARNESS_ADOPTION_TEMPLATE.md)를
사용합니다. 그 template은 아래 Track 1을 그대로 따르되 실행 주체를
agent로 바꾼 것이며, 이 문서가 소유하는 단계 순서를 재정의하지 않습니다.

이 문서는 새로운 normative 계약을 정의하지 않습니다. 이미 존재하는 도구를
실제 채택 순서대로 이어주는 지도(map)일 뿐이며, 각 단계의 정확한 입력·출력
계약은 링크된 owner 문서가 소유합니다. 규칙이 충돌하면 owner 문서가
우선합니다.

모든 쓰기 가능 단계는 dry-run이 기본값이고 `--apply`가 있어야만 파일을
만듭니다. 어떤 단계도 target Git commit·push·PR 생성·배포를 수행하지
않습니다. 그 전달 단계는 항상 사용자가 [PROJECT_RULES.md](../PROJECT_RULES.md)와
[core/DELIVERY.md](../core/DELIVERY.md)를 따라 직접 수행합니다.

### 손으로 작성해야 하는 문서 vs. 도구가 생성하는 문서

파이프라인의 각 화살표는 앞 단계의 산출물을 다음 단계가 그대로 소비한다는
뜻입니다. 다만 일부 문서는 **도구가 생성**하고, 일부는 **target project가
schema에 맞춰 직접 작성**해야 합니다. 후자는 아래 표에 "hand-authored"로
표시했습니다 — 이 저장소는 그 문서의 내용을 추론하거나 대신 작성하지
않습니다.

### Track 1 — Core-only 채택 (assurance 경로)

| 단계 | 도구 | 입력 | 산출물 |
| --- | --- | --- | --- |
| 0. Project Seed | *(agent가 사용자에게 직접 질문)* | 자연어 대화 — target에 이미 그런 문서가 있으면 재사용 | target project 소유 자유 형식 문서(예: `docs/PROJECT_SEED.md`) |
| 1. 대상 관측 | `scripts/inspect_target_project.py` | `--target-root`, `--project-kind`, `--default-branch` | inspection snapshot |
| 2. Core-only adaptation manifest | *(hand-authored)* | [target-project-adaptation.schema.json](../schemas/target-project-adaptation.schema.json), `selected_profiles: []` | adaptation manifest |
| 3. Core-only 계획 | `scripts/plan_core_only_adaptation.py` | `--adaptation-manifest`, `--inspection-snapshot` | core-only adaptation plan |
| 4. Adoption assurance 계약 | *(hand-authored)* | [project-adoption-assurance.schema.json](../schemas/project-adoption-assurance.schema.json) | assurance contract |
| 5. Bootstrap 계획 | `scripts/plan_target_project_bootstrap_adoption.py` | `--adaptation-plan`, `--assurance-contract` | bootstrap/adoption plan |
| 6. Pilot 계획 | *(hand-authored)* | [target-project-pilot-plan.schema.json](../schemas/target-project-pilot-plan.schema.json), bootstrap plan이 요구하는 role/stage | pilot plan |
| 7. Pilot 실행 | `scripts/execute_target_project_pilot.py` | `--bootstrap-plan`, `--target-root`, `--pilot-plan`, `--apply` | 관측된 pilot record |
| 8. Pilot 평가 | `scripts/evaluate_target_project_pilot.py` | `--bootstrap-plan`, `--pilot-record` | pilot evaluation (`accepted`/`blocked`) |
| 9. 설치 request | *(hand-authored)* | [embedded-harness-installation-request.schema.json](../schemas/embedded-harness-installation-request.schema.json) | installation request |
| 10. 설치 | `scripts/install_embedded_harness.py` | `--harness-root`, `--target-root`, `--adaptation-plan`, `--bootstrap-plan`, `--pilot-evaluation`, `--installation-request`, `--apply` | installed target, installation report |

7~10단계는 pilot을 통과한 뒤에만 진행합니다. 계약 전체는
[EMBEDDED_HARNESS_INSTALLER.md](EMBEDDED_HARNESS_INSTALLER.md)와
[TARGET_PROJECT_ADAPTATION.md](TARGET_PROJECT_ADAPTATION.md)가 소유합니다.

## 설치 이후 — 선택 add-on (묻고, 원할 때만)

Core-only 설치는 아래 add-on을 포함하지 않으며, 어느 것도 자동으로 설치되지
않습니다. 설치가 끝나면 각 add-on이 무엇을 하는지 한 줄로 설명하고 쓸지
**사용자에게 묻습니다.** 사용자가 원한다고 답한 것만 dry-run으로 보여 준 뒤
승인을 받아 `--apply`합니다. 묻지 않고 설치하거나, 답이 없는데 기본값으로
설치하지 않습니다.

이 표가 선택 add-on의 유일한 목록입니다. 채택 template(Phase 6), CURRENT_STATE,
OWNERSHIP은 add-on을 따로 나열하지 않고 이 표를 가리킵니다.

| add-on | 도구 | 설치 시 사용자에게 받을 것 | 설치 후 런타임 동작 | 계약 |
| --- | --- | --- | --- | --- |
| 정책 배선 점검 | `scripts/install_policy_binding_hook.py` | 사용 여부 | 세션 시작마다 readiness checker 실행(읽기 전용) | [HARNESS_POLICY_BINDING.md](HARNESS_POLICY_BINDING.md) |
| 버전 알림 | `scripts/install_version_notification_hook.py` | 사용 여부 | 세션 시작마다 `git ls-remote` 1회(네트워크) | [HARNESS_VERSION_NOTIFICATION.md](HARNESS_VERSION_NOTIFICATION.md) |
| 자가 치유 루프 | `scripts/install_self_healing_hook.py` | 사용 여부, **검증 명령**(예: `python3 -m pytest -q`), 필요하면 timeout | 변경이 있는 turn 끝마다 그 검증 명령 실행(shell), 실패 시 turn 종료를 막음 | [HARNESS_SELF_HEALING_LOOP.md](HARNESS_SELF_HEALING_LOOP.md) |
| 용어 점검 | `scripts/install_terminology_check.py` | 사용 여부 | 세션 시작마다 표준 용어 규칙 한 줄을 context로 제공, turn 끝마다 이번 세션에 추가한 줄과 완료 보고를 target 소유 용어집(`.ai-harness-terminology.tsv`, 없을 때만 starter 생성)과 대조해 걸리면 한 번 turn 종료를 막음 | [HARNESS_TERMINOLOGY_CHECK.md](HARNESS_TERMINOLOGY_CHECK.md) |

- "설치 시 사용자에게 받을 것" 칸의 값은 사용자가 확정합니다. 예를 들어 검증
  명령은 target에서 관측한 후보(CI workflow, `package.json` scripts,
  `pyproject.toml` 등)를 제안할 수는 있지만, 실행할 명령을 agent가 추론해
  확정하지 않습니다.
- 위 add-on은 모두 Linux, macOS, Windows에서 설치됩니다. Windows에서는 hook이
  쓸 Python 명령(`python` 또는 `py -3`)을 installer가 실제로 실행해 보고
  고르며, 자가 치유 루프의 검증 명령은 `cmd.exe`로 실행되므로 Windows 문법과
  큰따옴표를 씁니다([HARNESS_POLICY_BINDING.md](HARNESS_POLICY_BINDING.md)
  "Windows" 절).
- 어느 add-on도 `.claude/`를 만들지 않습니다. target에 `.claude/`가 없으면
  add-on은 거부되며, 그 디렉터리를 만들지는 사용자 결정입니다.

새 add-on을 추가할 때 필요한 것은 script, test, 계약 문서, CHANGELOG 한 줄,
그리고 위 표의 한 줄입니다. Windows나 macOS CI에서도 돌아야 하는 test는 파일 첫
줄에 `# harness-ci-platforms: windows`(또는 `macos windows`)를 적으면 workflow를
고치지 않아도 실행됩니다. validator나 다른 문서에 등록할 필요는 없습니다.

## Track 2 — Profile 추가 (제거됨)

이전 릴리스의 profile 채택 경로(profile-aware 계획, 조합 계획, render
계획·context·미리보기, Python/조합 profile 설치)는 설치된 target이 하나도
쓰지 않아 Profile 시스템과 함께 제거되었습니다(CHANGELOG의 Removed 항목
참고). 기술별 규칙은 target project가 소유하는 project-local 문서로
다룹니다. Track 번호는 기존 참조를 지키기 위해 그대로 둡니다.

## Track 3 — 설치 이후 lifecycle 유지보수

업데이트는 위 빠른 경로가 기본입니다. 아래 도구는 assurance 경로로 설치한
target에서 이전 report를 기준으로 개별 작업이 필요할 때만 실행합니다.

| 상황 | 도구 |
| --- | --- |
| 설치 상태 read-only 점검 | `scripts/inspect_harness_lifecycle.py` |
| Core-only artifact 중 누락분만 복구 | `scripts/repair_embedded_harness.py` |
| 수정되지 않은 Core-only artifact를 새 버전으로 교체 | `scripts/update_embedded_harness.py` |
| Core-only 설치를 이전 report 기준으로 완전히 제거 | `scripts/uninstall_embedded_harness.py` |
| update와 누락 복구를 한 번에(artifact 집합이 늘어난 뒤 따라잡기) | `scripts/synchronize_embedded_harness.py` |

모두 이전 실행의 report를 `--installation-report`로 요구합니다(report 보관
의무 — 낡은 report를 재사용하면 이미 정상 처리된 파일이 `locally-modified`로
잘못 분류됩니다). 계약은 각각
[HARNESS_LIFECYCLE_INSPECTION.md](HARNESS_LIFECYCLE_INSPECTION.md),
[HARNESS_LIFECYCLE_UPDATE.md](HARNESS_LIFECYCLE_UPDATE.md),
[HARNESS_LIFECYCLE_UNINSTALL.md](HARNESS_LIFECYCLE_UNINSTALL.md),
[HARNESS_LIFECYCLE_SYNCHRONIZATION.md](HARNESS_LIFECYCLE_SYNCHRONIZATION.md)가
소유합니다.

## 언제든 확인할 수 있는 것

- target이 direct-agent 작업을 시작할 준비가 됐는지:
  `scripts/check_target_agent_readiness.py --target-root PATH`
  (read-only, [DIRECT_AGENT_READINESS.md](DIRECT_AGENT_READINESS.md) 소유)
- target의 기존 root governance가 compatibility layout을 충족하는지:
  `scripts/attest_existing_governance_compatibility.py ...`
  (read-only, [EXISTING_GOVERNANCE_ADOPTION.md](EXISTING_GOVERNANCE_ADOPTION.md) 소유)

## 참고 예시

`examples/`에 대부분의 hand-authored 문서 예시가 있습니다
(`target-project-*-adaptation.example.json`,
`target-project-bootstrap-adoption-plan.example.json` 등).
`target-project-pilot-plan`은 checked-in 예시가 없으며, 그 스키마와
`tests/test_execute_target_project_pilot.py`의 합성 fixture가 유효한 형태의
참고 자료입니다.

## 이 문서가 하지 않는 것

- 어떤 단계도 재정의하지 않습니다. 필드 하나까지 정확한 계약은 항상 링크된
  owner 문서에 있습니다.
- 실제 target project에 대한 실행 순서를 대신 결정하지 않습니다 — assurance
  경로의 각 hand-authored 문서는 여전히 실제 관측 증거를 요구하며, 이 저장소가
  추론하지 않습니다.
- 실제 target Git commit/push/PR, 배포를 제공하지 않습니다.
