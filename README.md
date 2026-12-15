# ai-development-harness

AI 코딩 에이전트(Claude Code·Codex 등)와 함께 개발하는 프로젝트에 작업 규칙(`PROJECT_RULES.md`·`AGENTS.md`·`CLAUDE.md`)과
검증·전달 절차를 설치하는 하네스입니다. [데비게이터(Devigator)](https://github.com/d3nims) 앱의 [하네스 설치]는 이 저장소의
최신 `main` 을 받아 대화창의 AI 에게 아래 설치 절차를 맡깁니다. 직접 쓸 때는 [설치와 업데이트](#설치와-업데이트-빠른-경로)를 보세요.
라이선스는 [MIT](LICENSE)입니다.

이전 프로젝트의 guidance를 복사·수정하지 않고 새 프로젝트가 채택할 수 있는 재사용 가능한 Generic Development Harness baseline입니다. Generic Core, inspection-backed project-local Adaptation, planning, installation, readiness, provenance를 core product로 다룹니다. agent-operation automation은 선택적 확장입니다.

제품 방향과 현재 우선순위는 [docs/PRODUCT_VISION.md](docs/PRODUCT_VISION.md), [docs/REFERENCE_ARCHITECTURE.md](docs/REFERENCE_ARCHITECTURE.md), [docs/ROADMAP.md](docs/ROADMAP.md), [docs/CURRENT_STATE.md](docs/CURRENT_STATE.md)에 기록합니다.

## 설치와 업데이트 (빠른 경로)

target project의 task branch(clean worktree)에서 명령 하나로 설치하고 업데이트합니다.
기본은 미리보기이고 `--apply`를 붙여야 씁니다.

```bash
python3 scripts/install_or_update_harness.py --target-root ../my-app \
  --project-local-authority docs/PROJECT_LOCAL_AUTHORITY.md   # 처음 설치
python3 scripts/install_or_update_harness.py --target-root ../my-app   # 업데이트
```

target에서 고친 파일은 덮어쓰지 않고 목록으로 보여 주며 멈춥니다(`--keep-modified`로
그 파일만 두고 진행). 옛 버전 설치본도 이 명령으로 업데이트합니다. 자세한 내용과
pilot·assurance 기록이 필요한 상세 경로(선택)는
[docs/HARNESS_ADOPTION_WALKTHROUGH.md](docs/HARNESS_ADOPTION_WALKTHROUGH.md)에 있습니다.

## 상태

현재 버전은 초기 사전 릴리스 `0.1.0-dev.22`입니다. 거버넌스 문서,
prompt-engineering 기반, broad validation 자동화, 로컬 pre-push guard에
이어 target-project adaptation 계약이 도입되었습니다.
Generic Core는 Core-only adaptation manifest(`selected_profiles: []`)로
표현합니다. `selected_profiles`는 기존 기록과의 호환을 위해 필수 필드로
남아 있지만 모든 planner와 installer는 빈 배열만 받으며, 모든 adaptation은
project-level `inspection_evidence`를 기록합니다.

이전 릴리스의 optional profile 시스템(`python`/`node` profile, profile-aware
planner, 렌더 계획·미리보기, profile installer/update/repair, Core→Python
migration, multi-profile composition과 조합 설치)은 설치된 target이 하나도
쓰지 않아 제거되었습니다(모두 `selected_profiles: []`). 복원 지점은
[CHANGELOG.md](CHANGELOG.md)의 Removed 항목에 있습니다. 기술별 규칙은 target
project가 소유하는 project-local adaptation에서 다룹니다.

첫 read-only Core-only dry-run planner(`scripts/plan_core_only_adaptation.py`)가
이제 존재합니다. adaptation manifest와 공급된 inspection snapshot을 받아
결정론적 JSON을 stdout에 출력하며, managed path 충돌을 식별할 수 있습니다.
planner는 실제 대상 저장소에 접근하거나 mutation하지 않으며, 렌더링이나
설치를 수행하지 않습니다. `selected_profiles: []`인 Core-only manifest만
지원합니다.

명시적 target-project 소유 project-adoption assurance 계약
(`schemas/project-adoption-assurance.schema.json`)과, 이미 생성된
Core-only adaptation dry-run plan과 명시적으로 공급된 assurance 계약을
입력으로 받는 첫
read-only target-project bootstrap/adoption planner
(`scripts/plan_target_project_bootstrap_adoption.py`)가 이제 존재합니다.
assurance level은 Lite / Standard / High Assurance 세 단계이며, 서로
additive한 안전 분류로 어떤 level도 Generic Core의 필수 baseline(inspected
evidence, 정확한 source provenance, protected-resource 검토, managed-path
검토, read-only dry-run, focused/broad validation, 명시적 diff 검토, task
branch, Draft PR, 사람의 승인, 자동 upgrade 금지, 설치 전 별도 승인된
pilot)을 약화하지 않고 통제만 추가합니다. planner는 공급된 risk signal로부터
결정론적으로 최소 필요 level을 계산하고, 선택된 level이 계산된 최소치보다
낮으면 blocked plan을 생성합니다(자동 downgrade나 override는 없음).
target 경로는 선택하지 않으며 실제 pilot은 수행하지 않습니다.

## 대상 사용자

- 여러 소프트웨어 저장소에서 일관된 AI 작업 규칙을 만들려는 팀과 개인
- Codex, Claude Code 등 도구를 프로젝트 정책 아래에서 감독하려는 사용자
- 검증, PR 검토, 수동 확인, 운영 확인을 구분해 기록하려는 유지보수자

## 핵심 원칙

- 저장소 로컬 문서가 작업 규칙의 기준이다.
- 가장 작은 실용적 변경과 명시적 범위를 우선한다.
- 검증 증거의 종류와 한계를 사실대로 분리해 보고한다.
- 외부 효과와 되돌리기 어려운 결정은 별도 승인을 요구한다.
- 대상 프로젝트의 기존 변경과 소유권을 조용히 덮어쓰지 않는다.

## 세 계층 구조

1. 범용 core: 모든 프로젝트에 공통인 불변 원칙과 정책 소유권
2. 선택 profile: 선택 계층 자리(현재 비어 있음 — profile 시스템 제거됨)
3. 프로젝트 로컬 적응: 대상 프로젝트가 소유하는 설정과 설치된 산출물

자세한 모델은 [docs/THREE_LAYER_MODEL.md](docs/THREE_LAYER_MODEL.md)를 봅니다.

## 실행 모드: embedded direct-agent vs central orchestrator

이 저장소는 두 실행 모드를 명확히 구분합니다. 자세한 계약은
[docs/DIRECT_AGENT_READINESS.md](docs/DIRECT_AGENT_READINESS.md)가
소유합니다.

- **Embedded direct-agent mode(부분 구현)**: target repository 안에
  agent entry point(`AGENTS.md`/`CLAUDE.md`), 안전 경계, 관련 context
  링크, 검증 계약이 함께 존재합니다. 사용자는 그 저장소 안에서 Claude
  Code 또는 Codex를 열고 자연어로 작업을 직접 요청합니다. agent는
  저장소 로컬 문서에서 규칙·context·권한·검증을 스스로 발견하며,
  고위험 동작은 별도 승인 전까지 차단됩니다.
- **Central orchestrator mode(미구현)**: 미래의 외부 러너가 여러
  target repository에 걸쳐 agent 실행을 호출하고 감독합니다. 이
  저장소는 아직 이 모드를 구현하지 않았습니다.

**중요**: policy와 planning 계약(adaptation manifest, bootstrap/adoption
plan, pilot-record 계약 등)이 존재한다는 사실만으로 실행 가능한 harness가
되는 것은 아닙니다. target repository가
[direct-agent readiness 계약](docs/DIRECT_AGENT_READINESS.md)을 만족해야
direct-agent 사용이 준비된 것으로 간주됩니다. 이 저장소는 이 계약을
판정하는 읽기 전용 checker(`scripts/check_target_agent_readiness.py`)와
명시적 `--apply`에서만 동작하는 Core-only embedded installer
(`scripts/install_embedded_harness.py`)를 제공합니다. installer는
Linux x86_64·arm64의 `openat2`, macOS 11+ arm64·x86_64의 `O_NOFOLLOW_ANY`,
또는 64-bit Windows 10 1809+ AMD64·ARM64의 `NtCreateFile` `OBJ_DONT_REPARSE`
capability와 협력적 target-root lock을 요구하고
(설치 입력 없이 `--check-apply-platform`으로 미리 확인 가능), flat
`.ai-harness-*` artifact와 top-level adapter만 생성합니다.
retained descriptor 기반 digest·inode 검증과 `st_nlink` rollback 증거를
사용하며, lock을 무시하는 동일 권한 actor에 대한 kernel-enforced 격리를
주장하지 않습니다. Core-only repair, update, synchronization, uninstall은 이 lock
protocol 또는 같은 협조적 lock 경계를 사용하는 bounded 계층으로 구현되어 있습니다
([docs/HARNESS_ADOPTION_WALKTHROUGH.md](docs/HARNESS_ADOPTION_WALKTHROUGH.md)
Track 3).

의도한 전체 흐름은 다음과 같습니다.

```text
자연어 요청 → agent 실행 → 검증(focused → 가능한 broad) → evidence 기록
  → Draft PR → 사람의 승인(Ready/merge)
```

이 흐름 중 이번 릴리스까지 구현된 부분은 "target repository가 준비되었는지
판정"뿐입니다. 자연어 요청의 실행 자체는 target repository 안에서 사용자가
직접 Claude Code/Codex를 호출해 수행하며, 이 저장소는 그 실행을 대신하거나
감독하지 않습니다.

## Direct-agent readiness checker(read-only)

    PYTHONDONTWRITEBYTECODE=1 \
      python3 scripts/check_target_agent_readiness.py \
      --target-root PATH

exit status:

- `0`: target이 `READY`입니다. 결정론적 JSON readiness report를 stdout에
  출력합니다.
- `2`: target이 `NOT_READY`입니다. 마찬가지로 유효한 JSON report를
  stdout에 출력합니다.
- `1`: 입력이 유효하지 않습니다(`--target-root` 옵션 누락, 또는 값이
  존재하지 않거나 디렉터리가 아님). report를 출력하지 않습니다.

checker는 target repository의 `.git`, `AGENTS.md`/`CLAUDE.md`,
`PROJECT_RULES.md`, 그리고 그 문서가 링크하는 소수의 로컬 문서만
읽습니다. 이 모든 읽기는 resolve된 경로가 target root 안에 있는지 먼저
확인하며, target root 밖으로 resolve되는 symlink는 절대 읽지 않고
actionable한 `NOT_READY` diagnostic만 남깁니다(내용은 노출하지 않음).
`claude_ready`/`codex_ready`는 entry 파일 존재만이 아니라 공유 필수
요구사항을 모두 만족해야 `true`입니다. target repository를 절대 수정하지
않으며, Git·subprocess·network를 호출하지 않습니다. 계약 전체는
[docs/DIRECT_AGENT_READINESS.md](docs/DIRECT_AGENT_READINESS.md)가
소유합니다.

## Core-only embedded harness installer(v1, 기본 dry run)

상세 assurance 경로의 마지막 단계입니다. 보통은 위 빠른 경로를 씁니다.

이 저장소에서 **처음으로 쓰기가 가능한 계층**입니다. 명시적으로 공급된
target Git repository 안에 자립형 direct-agent harness를 설치합니다.

    PYTHONDONTWRITEBYTECODE=1 \
      python3 scripts/install_embedded_harness.py \
      --harness-root PATH \
      --target-root PATH \
      --adaptation-plan PATH \
      --bootstrap-plan PATH \
      --pilot-evaluation PATH \
      --installation-request PATH

기본값은 read-only dry run입니다. 실제 설치는 명시적으로 `--apply`를
추가할 때만 수행되며, 대화형 프롬프트는 없습니다. request 문서의 어떤
필드도 현재의 사람 승인을 대체하지 않습니다.

exit status:

- `0`: 유효한 unblocked dry run, 또는 성공적으로 완료된 설치
- `2`: 남은 쓰기가 없는 유효한 blocked 결과, 또는 완전히 rollback된
  post-write 실패
- `1`: 잘못된 인자, malformed 입력, 계약 위반, 복구 불가능한 실패

installer는 `selected_profiles`가 빈 배열인 Core-only chain만 받고, 네 입력
문서 전체를 실제 checked-in schema 문서에 대해 완전히 검증하며, harness
checkout의 identity·HEAD를 확인한 뒤 installer가 사용하는 모든
source(template, readiness 구현, 네 입력 schema 포함)를 그 pinned commit에
대해 byte 단위로 검증합니다. target의 canonical base commit은 request의
`expected_target_base_commit` 하나로만 표현되며, upstream
adaptation/bootstrap/pilot의 `observed_commit`, 그리고 실제 target `HEAD`와
모두 일치해야 합니다. target이 승인된 task branch·clean worktree 상태인지도
확인합니다. 기존 파일을 덮어쓰거나 병합하거나 삭제하지 않고, 계획된 경로에
이미 무언가 존재하면 blocked로 보고합니다. apply는 all-or-rollback 모델이며,
target-root에 대해 연 directory descriptor에 고정된 쓰기·rollback으로 부모
디렉터리가 symlink로 교체되는 race를 방어하고, 쓰기 후 digest 검증과 기존
readiness 구현 실행이 실패하면 이번 호출이 만든 파일과 디렉터리만
되돌립니다. target repository에 commit, push, pull request를 만들지 않고,
배포하지 않으며, 자동 upgrade도 하지 않습니다. 설치된 파일은 target
project가 소유합니다.

이 구현 작업 자체는 실제 사용자 프로젝트에 설치하지 않았습니다. apply
동작은 임시 합성 Git 저장소에서만 검증되었습니다. 계약 전체는
[docs/EMBEDDED_HARNESS_INSTALLER.md](docs/EMBEDDED_HARNESS_INSTALLER.md)가
소유합니다.

## 현재 디렉터리

```text
PROJECT_RULES.md         최상위 저장소 규칙
AGENTS.md / CLAUDE.md    도구별 얇은 진입 어댑터
core/                    정책 owner 문서
docs/                    구조 설명 문서
prompt-engineering/      프롬프트 작성 표준과 재사용 템플릿
scripts/                 broad validation 프로그램과 wrapper
tests/                   validation과 pre-push guard 회귀 테스트
.githooks/               opt-in local pre-push guard 구현
.github/                 PR template과 validation workflow
schemas/                 adaptation·plan·report JSON Schema
examples/                설계 예시 manifest(비운영, 미설치)
templates/               embedded installer의 Core-only bundle template
VERSION                  사전 릴리스 버전
CHANGELOG.md             변경 기록
```

## 프롬프트 엔지니어링

| 파일 | 목적 |
| --- | --- |
| [prompt-engineering/AUTHORING_STANDARD.md](prompt-engineering/AUTHORING_STANDARD.md) | 재사용 task prompt의 작성 계약을 소유하는 규범 문서. 전체 프롬프트 전달, 설정 가능한 언어 정책, 실행 권고, Plan/Goal, 지원 작업 유형, 17개 필수 섹션, 검증 증거, delivery mode, 외부 리뷰 인계, 실패 비조작 규칙을 정의합니다. |
| [prompt-engineering/templates/IMPLEMENTATION_PROMPT_TEMPLATE.md](prompt-engineering/templates/IMPLEMENTATION_PROMPT_TEMPLATE.md) | 경계가 정해진 구현 작업용 전체 프롬프트 골격. 승인 파일 범위, 명시적 staging, focused → broad 검증, Draft PR 전달 경계를 포함합니다. |
| [prompt-engineering/templates/INVESTIGATION_PROMPT_TEMPLATE.md](prompt-engineering/templates/INVESTIGATION_PROMPT_TEMPLATE.md) | 읽기 전용 조사·분석 작업용 전체 프롬프트 골격. 파일 변경 0건을 강제하고 증거와 추론을 구분하도록 요구합니다. |
| [prompt-engineering/templates/HARNESS_ADOPTION_TEMPLATE.md](prompt-engineering/templates/HARNESS_ADOPTION_TEMPLATE.md) | 대상 프로젝트 경로와 목표만 받아 agent가 조사·초안·미리보기까지 수행하고, target-root에 실제로 쓰는 두 지점(pilot 실행, 설치)마다 멈춰 승인을 받는 harness 채택 계약. |

세 템플릿은 표준의 구현입니다. 표준이 계약을 소유하며, 개별 템플릿은 별도의
정책 owner가 아닙니다. 소유권은
[core/OWNERSHIP.md](core/OWNERSHIP.md)를 따릅니다.

표준은 implementation, investigation, validation, review, analysis-only,
documentation, refactoring, bug fix 작업 유형을 지원합니다. 현재 전용 템플릿이
있는 유형은 implementation과 investigation 두 가지이며, 나머지 유형의 템플릿은
이후 승인 작업으로 미룹니다.

## Target-project adaptation 계약

[docs/TARGET_PROJECT_ADAPTATION.md](docs/TARGET_PROJECT_ADAPTATION.md)가
Layer 3 target-project adaptation manifest와 adoption-plan semantics의
단일 owner입니다.

- adaptation manifest는 harness source provenance(저장소, 버전, 정확한
  40자 commit SHA)를 고정합니다.
- 모든 adaptation은 project-level `inspection_evidence`를 기록합니다.
  `selected_profiles`가 빈 Core-only adaptation도 예외가 아닙니다.
- `selected_profiles`는 기존 기록과의 호환을 위해 필수 필드로 남아 있지만,
  모든 planner와 installer는 빈 배열만 받습니다(profile 시스템 제거).
- 설치된 configuration과 rendered file은 항상 target project가 소유합니다.
- protected resources와 managed paths는 명시적으로 구분되고 서로 겹치지
  않습니다.
- 모든 adoption과 upgrade는 project inspection, dry-run, 명시적 diff
  검토를 거치며, 자동 upgrade는 금지됩니다.

## Core-only dry-run planner

    PYTHONDONTWRITEBYTECODE=1 \
      python3 scripts/plan_core_only_adaptation.py \
      --adaptation-manifest examples/target-project-core-only-adaptation.example.json \
      --inspection-snapshot examples/target-project-inspection.example.json

exit status:

- `0`: 유효한 unblocked plan을 stdout에 출력했습니다.
- `2`: 유효한 blocked plan을 stdout에 출력했습니다(managed path 충돌).
- `1`: 입력이 유효하지 않습니다. plan을 출력하지 않습니다.

shell redirection(`>`)은 호출자가 제어하는 동작이며, planner 자체의 파일
쓰기 동작이 아닙니다. planner는 공급된 두 JSON 파일만 읽고, stdout에만
씁니다.

## Target-project bootstrap/adoption planner(read-only)

    PYTHONDONTWRITEBYTECODE=1 \
      python3 scripts/plan_target_project_bootstrap_adoption.py \
      --adaptation-plan examples/core-only-adaptation-plan.example.json \
      --assurance-contract examples/project-adoption-assurance.example.json

exit status:

- `0`: 유효한 unblocked bootstrap/adoption plan을 stdout에 출력했습니다.
- `2`: 유효한 blocked plan을 stdout에 출력했습니다(assurance level이
  계산된 최소치보다 낮거나, 공급된 adaptation plan 자체가 이미
  blocked였습니다).
- `1`: 입력이 유효하지 않거나 provenance·정체성·계약을 위반합니다(모순된
  risk signal 조합 포함). 문서를 출력하지 않습니다.

이 planner는 공급된 adaptation plan과 assurance 계약 두 JSON 파일만
읽습니다. 이미 생성된 Core-only adaptation plan을 직접 검증하며(재생성하지
않음), 두
문서의 canonical SHA-256 provenance와 target 정체성(저장소, 기본
branch, project kind, observed commit)을 교차 검증합니다. 필요 통제
목록, artifact role(target 경로는 아직 미선택), adoption stage,
pilot 요구사항을 결정론적으로 계산해 출력할 뿐, 어떤 통제·stage·pilot도
실제로 수행하지 않습니다. 대상 프로젝트에 접근하지 않고, Git을
검사하지 않고, 명령을 실행하지 않고, 파일이나 디렉터리를 쓰지 않고,
설치·동기화·upgrade·pilot을 수행하지 않습니다.

## Pilot-record 계약과 read-only pilot 평가기

명시적 target-project 소유 bounded pilot-record 계약이
[schemas/target-project-pilot-record.schema.json](schemas/target-project-pilot-record.schema.json)로
구현됩니다. 이 계약은 target project가 스스로 기록하는 pilot 증거(artifact
관찰, adoption-stage 증거, diff review·human approval·rollback·production
verification evidence)의 형태를 정의할 뿐이며, **이 저장소는 실제
target-project pilot을 수행하지 않습니다.**

읽기 전용 target-project pilot 평가기
(`scripts/evaluate_target_project_pilot.py`)는 이미 생성된
bootstrap/adoption plan과 명시적으로 공급된 pilot record 두 JSON 파일만
읽습니다.

    python3 scripts/evaluate_target_project_pilot.py \
      --bootstrap-plan PATH \
      --pilot-record PATH

exit status:

- `0`: 유효한 accepted pilot 평가 기록을 stdout에 출력했습니다.
- `2`: 유효한 blocked pilot 평가 기록을 stdout에 출력했습니다.
- `1`: 입력이 유효하지 않거나 provenance·정체성 불일치·중복 항목·계약
  위반입니다. 문서를 출력하지 않습니다.

평가기는 두 문서의 canonical SHA-256 provenance와 target 정체성을 교차
검증하고, 공급된 pilot record의 artifact 관찰을 bootstrap plan이 요구하는
artifact role과 대조하며, 선택된 경로가 선언된 managed path에 포함되고
protected resource와 겹치지 않는지 정규화된 경로-component 접두사
의미론으로 확인합니다. adoption-stage 증거, diff review, human approval,
그리고 assurance level에 따라 요구되는 rollback/production verification
증거도 동일하게 평가합니다. 결과는 항상 `accepted` 또는 `blocked` 중
하나이며, `installer_eligibility`는 별도 승인된 installer 작업을 고려할
수 있다는 신호일 뿐 설치 승인을 의미하지 않습니다.

평가기는 대상 프로젝트에 접근하지 않고, Git을 검사하지 않고, 명령을
실행하지 않고, 파일이나 디렉터리를 쓰지 않고, 설치·배포·production
접근을 수행하지 않습니다. 공급된 pilot 증거가 실제로 존재하는지, 실제
target-project 상태를 정확히 서술하는지 독립적으로 관찰하거나 검증하지
않으며, 출력된 `evidence_scope`가 이 한계를 명시적으로 기록합니다. 계약은
[schemas/target-project-pilot-evaluation.schema.json](schemas/target-project-pilot-evaluation.schema.json)로
구현됩니다.

## 설계 예시

`examples/` 아래 파일은 계약의 형태만 보여주는 설계 예시입니다.

1. `examples/target-project-core-only-adaptation.example.json`: Core-only
   adaptation manifest 예시(`selected_profiles: []`).
2. `examples/target-project-inspection.example.json`: 위 Core-only manifest와
   짝을 이루는 inspection snapshot 예시.
3. `examples/core-only-adaptation-plan.example.json`: 1번과 2번으로부터
   Core-only planner가 생성하는 결정론적 dry-run plan 예시(checked-in
   파일은 planner의 실제 stdout 출력과 byte-for-byte 동일합니다).
4. `examples/project-adoption-assurance.example.json`: 3번(Core-only
   dry-run plan)과 짝을 이루는 명시적 target-project 소유
   project-adoption assurance 계약 예시(`selected_level: "standard"`,
   `risk_signals: ["production"]`).
5. `examples/target-project-bootstrap-adoption-plan.example.json`: 3번과
   4번으로부터 bootstrap/adoption planner가 생성하는 결정론적
   read-only plan 예시(checked-in 파일은 planner의 실제 stdout 출력과
   byte-for-byte 동일합니다).
6. `examples/target-project-pilot-record.example.json`: 5번과 짝을
   이루는 명시적 target-project 소유 bounded pilot-record 설계 예시입니다
   (모든 evidence 문자열이 "design example only"로 시작하며, 실제
   target-project pilot의 증거가 아닙니다).
7. `examples/target-project-pilot-evaluation.example.json`: 5번과
   6번으로부터 pilot 평가기가 생성하는 결정론적 accepted 평가 기록
   예시(checked-in 파일은 평가기의 실제 stdout 출력과 byte-for-byte
   동일합니다).

일곱 예시 모두:

- 실제 inspection 결과가 아닙니다.
- 실제로 설치되거나 검증된 target-project 상태가 아닙니다.
- 그대로 프로젝트에 복사해 사용해서는 안 됩니다.

## 검증과 전달 자동화

### Broad validation

    bash scripts/check_harness.sh

구조적 validation(`scripts/validate_harness.py`)과 standard-library 테스트
(`tests/`)를 순서대로 실행하는 repository broad gate입니다. 표준 라이브러리만
사용하며 network 접근과 저장소 변경을 하지 않습니다. task별 focused
validation과 `git diff --check`를 대체하지 않습니다.

### Direct validator

    python3 scripts/validate_harness.py

핵심 governance 파일 존재, VERSION 형식, 인코딩과 줄바꿈, Markdown 상대링크,
schema와 example 계약, placeholder 계약, 범용 중립성, CI workflow 권한을
확인합니다. 문서 문구는 안전 경계를 지키는 짧은 marker(delivery mode, 명시적
staging, force-push·직접 push 금지, Draft/Ready/merge 승인 분리, 자동 upgrade
금지, 설치본의 target 소유)만 확인하므로, 그 밖의 설명 문장은 validator를
건드리지 않고 고칠 수 있습니다.

### 선택적 local hook 활성화

다음 명령은 문서로만 안내하며 이 저장소에서 실행하지 않습니다.

    git config core.hooksPath .githooks

실행하기 전에 반드시 기존 `core.hooksPath` 값을 확인합니다. 이 명령은 현재
clone의 Git 설정만 바꾸며, `.githooks/`에 있는 저장소 관리 hook을 활성화합니다.
활성화는 선택 사항이며 사용자의 명시적 결정이 필요합니다.

선택적 구성:

    git config --add harness.protectedBranch main
    git config harness.validationScript scripts/check_harness.sh

`harness.protectedBranch`는 직접 push와 삭제를 차단할 branch를 지정합니다(여러
번 설정 가능). 설정하지 않으면 원격 기본 branch를 추정하고, 그마저 실패하면
`main`으로 fallback합니다. `harness.validationScript`는 hook이 실행할
저장소-상대 경로를 override합니다. 절대 경로와 `..` 이동은 거부됩니다.

`HARNESS_ALLOW_BRANCH_DELETE=1`과 `HARNESS_ALLOW_TAG_PUSH=1`은 한 프로세스
동안만 유효한 acknowledgment이며 **사용자 승인을 의미하지 않습니다.** 이
값들은 별도 승인 이후에만 사용해야 하며, protected branch 삭제는 이 값으로도
차단이 풀리지 않습니다.

### 다섯 증거 계층

1. coding-agent local validation
2. independent CI validation
3. external PR review (예: ChatGPT)
4. manual 또는 browser verification
5. production 또는 runtime verification

local broad gate 성공은 1번 계층의 증거일 뿐입니다. CI, 외부 검토, 수동 확인,
production/runtime 검증을 증명하지 않습니다. 각 계층은 항상 분리해 보고합니다.

## 아직 미루는 항목

실제 dependency/conflict resolution, 실제 renderer, agent
manifest, 생성된 target-project fixture, target 경로 선택은 아직
구현하지 않았습니다(Core-only installer와 lifecycle 유지보수 도구는 구현됨). pilot-record 계약과 read-only 평가기는 이번
사전 릴리스로 도입되었지만, 실제 target-project pilot 실행은 여전히
별도로 선택된 target project와 명시적 사용자 승인이 필요한 독립된
승인 작업입니다.

direct-agent readiness 계약과 읽기 전용 checker에 이어, 이번 사전
릴리스에서 **Core-only embedded harness installer v1**이 도입되었습니다.
다만 이는 첫 번째 bounded installation 계층일 뿐이며,
**embedded direct-agent mode 전체가 완성된 것은 아닙니다.** 아직
구현하지 않은 것:

- 그 설치를 실제로 검증하는 승인된 target-project pilot 실행,
- pilot evidence를 기록하고 Draft PR로 전달하는 자동화,
- central orchestrator mode(외부에서 여러 target repository의 agent
  실행을 호출·감독하는 러너)는 이 저장소 범위 밖이며 아직 설계되지
  않았습니다.
- 이 checker는 자연어 요청을 해석하거나 Claude/Codex의 추론을 대신하지
  않습니다. 하네스는 환경, 경계, context 발견, 검증, evidence만
  제공합니다.

## 비목표

이 저장소는 특정 언어, framework, vendor, 프로젝트 유형의 개발 규칙을 강제하지
않습니다. 대상 프로젝트를 자동으로 수정하거나 설치된 파일을 자동으로 갱신하지도
않습니다.

## 도입 상태와 승인

Core-only embedded installer v1은 구현되어 있으며, 명시적 `--apply`와 별도 승인된
입력 계약에서만 bounded installation을 수행합니다.
또한 Core-only missing-artifact repair, in-place update, synchronization,
uninstall을 지원합니다. 이후 lifecycle 작업도 명시적 diff 검토, task
branch, Draft PR, 사람의 승인을 거치는 별도 작업으로만 도입됩니다. Ready, merge, 배포,
저장소 설정 변경은 사용자가 통제합니다.

전체 도구를 실제 채택 순서로 이어 보는 지도는
[docs/HARNESS_ADOPTION_WALKTHROUGH.md](docs/HARNESS_ADOPTION_WALKTHROUGH.md)를
참고합니다.

## 로드맵

정식 project-memory roadmap은 [docs/ROADMAP.md](docs/ROADMAP.md)입니다. 현재 단일 primary next task는 **HARN-CORE-008 — Safe lifecycle maintenance**입니다. Core-only onboarding은 bounded contract로 연결됐고 repair·update의 첫 lifecycle operation도 존재합니다. host delivery runner·agent process runner·central orchestration은 Track B optional extension입니다.

이전 release의 세부 목록은 [docs/CURRENT_STATE.md](docs/CURRENT_STATE.md)가
정확한 구현·부분 구현·미구현 경계를 소유하도록 갱신합니다.

## 라이선스

이 저장소는 [LICENSE](LICENSE)의 MIT License를 따릅니다.
