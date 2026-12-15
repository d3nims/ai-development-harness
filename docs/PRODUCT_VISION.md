# Product Vision

## 문제

새 프로젝트를 시작할 때 이전 프로젝트의 agent 안내와 개발 규칙을 복사하는 방식은 재사용 가능한 출발점이 아니었다. 복사본에서는 이전 프로젝트 전용 내용이 남고, 불필요한 규칙을 제거하거나 새 프로젝트에 맞게 다시 쓰는 수작업이 반복된다. 그 과정에서 project-specific 내용이 generic rule에 섞이며, 중요한 제품 방향과 맥락은 repository가 아니라 대화에만 남기 쉽다.

`ai-development-harness`의 제품 목표는 이전 프로젝트의 완전한 안내 세트를 복사하지 않고도 새 소프트웨어 프로젝트가 채택할 수 있는 재사용 가능한 개발 하네스 baseline을 제공하는 것이다.

## 제품 정의

Generic Development Harness는 다음을 연결하는 repository-owned product다.

- project-neutral governance와 engineering rule로 구성된 **Generic Core**
- inspection evidence가 있을 때만 선택하는 optional technology 또는 domain **Profile** 계층(현재 비어 있음: 이전 profile 시스템은 사용하는 target이 없어 제거됨)
- 대상 프로젝트가 소유하는 inspection evidence와 **project-local Adaptation**
- schema, planner, preview, validation contract
- review 가능한 installation request와 dry run, conflict detection, installation
- readiness verification, provenance 및 installation record
- target-project ownership을 보존하는 future lifecycle support

구조와 각 normative contract의 owner는 [THREE_LAYER_MODEL.md](THREE_LAYER_MODEL.md), [TARGET_PROJECT_ADAPTATION.md](TARGET_PROJECT_ADAPTATION.md), [EMBEDDED_HARNESS_INSTALLER.md](EMBEDDED_HARNESS_INSTALLER.md)를 따른다. 이 문서는 그 정책을 복제하지 않고 제품 방향과 완료 판단을 기록한다.

## 관찰 가능한 성공 기준

- 새 프로젝트가 이전 프로젝트의 전체 guidance를 수동 복사하지 않고 harness를 채택할 수 있다.
- project-neutral rule은 Generic Core에 남고, 기술·도메인 규칙은 project-local Adaptation으로만 도입된다.
- inspection evidence가 adaptation의 근거를 설명한다.
- installation은 mutation 전에 계획·dry run·conflict를 검토할 수 있고, 기존 target content를 조용히 덮어쓰지 않는다.
- 설치 산출물에는 traceable provenance가 있으며, readiness를 독립적으로 검증할 수 있다.
- 이후 maintenance는 target-project-owned 변경을 자동으로 대체하지 않는다.

## Core scope와 비목표

Core product scope는 reusable governance, security·validation·delivery·failure·ownership boundary, technology-neutral Core, target inspection, evidence-based selection, project-local Adaptation, planning, preview, conflict detection, installation, readiness, provenance/installation record, 그리고 justified lifecycle evolution이다.

Codex 또는 Claude Code process 실행, ChatGPT-to-agent handoff 제거, GitHub authentication automation, automatic Draft PR/CI handling, host-authenticated delivery runner, central multi-project orchestration, unattended Ready/merge/deployment/repository administration은 core-product completion criteria가 아니다. 이들은 필요할 때 별도 승인으로 다룰 수 있는 optional operational extension이며, Generic Development Harness의 완성을 정의하지 않는다.

## 현재 제품 경계

현재 Core-only embedded installer와 readiness validator는 좁고 명시적인 입력 계약에서 지원되며, synthetic dry-run onboarding reference가 inspection부터 installer-ready input까지의 연결을 검증한다. 이전 릴리스의 profile 시스템(`python`/`node` profile과 그 planner·installer·update·migration·composition)은 설치된 target이 하나도 쓰지 않아 제거되었다(CHANGELOG의 Removed 항목 참고). 정확한 상태와 다음 과제는 [CURRENT_STATE.md](CURRENT_STATE.md)와 [ROADMAP.md](ROADMAP.md)에 기록한다.
