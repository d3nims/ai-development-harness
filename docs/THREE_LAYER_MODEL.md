# Three-layer Model

이 모델은 범용 규칙과 target project 소유권을 섞지 않기 위한 구조입니다.

## Layer 1: Generic Core

generic core는 authority, security boundary, validation evidence, delivery, failure
behavior처럼 모든 프로젝트에 공통인 불변 원칙을 제공합니다.

## Layer 2: Optional Profiles (현재 없음)

Layer 2는 검증된 기술 또는 선택 도메인 요구를 담는 선택 계층 자리입니다.
Layer 1 Generic Core는 Layer 2 없이도 채택할 수 있으며, Layer 2는 항상
선택적입니다. 이전 릴리스의 profile 시스템(`python`, `node` profile과
profile-aware planning, 렌더 계획·미리보기, profile installer/update/repair,
Core→Python migration, multi-profile composition)은 설치된 target이 하나도
쓰지 않아 제거되었습니다(CHANGELOG의 Removed 항목 참고). 지금은 기술별·도메인별
규칙을 target project가 소유하는 Layer 3 project-local adaptation에서만
다룹니다.

명시적 target-project 소유 project-adoption assurance 계약
(`schemas/project-adoption-assurance.schema.json`, Lite / Standard /
High Assurance)과, 이미 생성된 Core-only adaptation dry-run plan과 그
assurance 계약을 검증해 결정론적 필요 통제·artifact role·adoption stage·pilot
요구사항을 계산하는 read-only target-project bootstrap/adoption planner
(`scripts/plan_target_project_bootstrap_adoption.py`)가 존재합니다.
target 경로 선택은 여전히 별도 승인된 pilot으로 미룹니다. 이 planner는
대상 프로젝트에 접근하지 않고 파일을 쓰거나 복사하지 않으며, 실제
pilot을 수행하지 않습니다. 명시적 target-project 소유 bounded
pilot-record 계약(`schemas/target-project-pilot-record.schema.json`)과,
공급된 bootstrap/adoption plan과 pilot record를 검증해 결정론적
accepted/blocked 평가를 계산하는 read-only pilot 평가기
(`scripts/evaluate_target_project_pilot.py`)도 존재합니다. 이는
Layer 3의 **계약과 평가 경계**일 뿐 installer가 아닙니다 — 실제 pilot
실행도, 그 증거의 독립적 관찰도 수행하지 않으며, 대상 프로젝트에
접근하지 않고 파일을 쓰거나 설치를 수행하지 않습니다.

## Layer 3: Target-project Local Adaptation

target project는 inspected configuration, protected resource, managed path,
installed rendered file을 소유합니다. adaptation manifest는 harness source
provenance(저장소, 버전, 정확한 commit)를 고정하고, 모든 Core-only
adaptation에 project-level inspection evidence를 요구합니다. generic repository update는 target project를 조용히
rewrite하지 않으며, 자동 upgrade는
금지됩니다. 계약은
[TARGET_PROJECT_ADAPTATION.md](TARGET_PROJECT_ADAPTATION.md)가 소유합니다.

## Composition

```text
Generic Core
+ inspected project-specific configuration
= project-owned installed harness
```

Layer 1 Generic Core는 Layer 2 없이도 채택할 수 있습니다. Core-only 채택도
반드시 project inspection에 근거합니다.

이 구성의 현재 구현 상태는 다음과 같이 구분합니다.

1. **계약 정의(완료)**: adaptation manifest의 normative 계약과
   machine-readable 스키마. Core-only adaptation(빈 `selected_profiles`)을
   포함합니다.
2. **read-only Core-only dry-run plan 생성(완료)**: 공급된 adaptation
   manifest와 inspection snapshot으로부터 결정론적 dry-run plan을 stdout에
   출력하는 `scripts/plan_core_only_adaptation.py`. 실제 대상 프로젝트를
   조사하거나 mutation하지 않습니다.
3. **Core-only 설치(부분 완료)**: 별도 승인된 네 입력 문서를 받는
   `scripts/install_embedded_harness.py`가 bounded flat Core-only artifact를 dry run 또는
   명시적 `--apply`로 설치하고 readiness를 확인합니다.
4. **lifecycle(완료)**: Core-only missing-artifact repair, Core-only
   in-place update, bounded Core-only uninstall, 그리고 artifact 집합이 늘어난
   오래된 설치를 따라잡는 bounded Core-only synchronization이 존재합니다.

project-adoption assurance 계약(Lite / Standard / High Assurance)과
read-only target-project bootstrap/adoption plan, 그리고 명시적 bounded
pilot-record 계약과 read-only pilot 평가기가 이번 릴리스까지
추가되었습니다. target 경로 선택은 여전히 미구현이며 별도
승인된 pilot으로 미룹니다. 다음 구현 후보는 inspection evidence부터 installer-ready
input까지의 composition을 검증하는 end-to-end target-project onboarding reference path입니다.

## Adoption and Upgrade

향후 설치와 upgrade는 project inspection, explicit dry-run, diff review, task
branch, Draft PR, human approval을 거칩니다. 예시는 documentation
repository, service repository, library repository처럼 일반적인 project
type에 한정합니다. 구현된
Core-only dry-run planner는 공급된 inspection snapshot 데이터를 소비할 뿐,
실제 대상 프로젝트를 직접 조사하거나 mutation하지 않습니다. Core-only installer의
실제 실행은 별도 installer contract에 한정되어 있으며,
`examples/` 아래의 manifest와 plan은 계약 형태를 보여주는 설계 예시일 뿐
실제 설치 상태가 아닙니다.
