# Target-project Adaptation Contract

이 문서는 Layer 3 target-project adaptation manifest와 adoption-plan
semantics를 소유하는 단일 normative 문서입니다. 구조는
[THREE_LAYER_MODEL.md](THREE_LAYER_MODEL.md)를 따릅니다.

## 1. 목적과 범위

이 문서는 harness를 대상 프로젝트에 적응시킬 때 기록해야 하는 manifest
계약과 adoption 생명주기를 정의합니다. 이 문서는 installer, renderer,
synchronizer, upgrader를 구현하지 않습니다.

## 1-A. Project Seed

target project에 harness를 처음 채택하는 설치 요청을 받으면, agent는
inspection이나 adaptation manifest 작성을 시작하기 전에 먼저 이 절을
따릅니다.

**목적은 기록 자체가 아니라 이후 결정의 근거를 만드는 것입니다.** 이
대화가 없으면 뒤따르는 모든 선택(어떤 project_kind인지, 어떤 기술별 규칙을
project-local adaptation으로 둘지, assurance level을 결정하는 risk_signals와 mutation_scope,
무엇을 protected_resources로 둘지)이 실제 프로젝트를 모른 채 이뤄지거나
사용자에게 개별적으로 따로따로 다시 물어야 합니다. Project Seed 대화
하나가 그 근거를 한 번에 모아, 뒤따르는 각 hand-authored 문서가 그 근거를
재사용하게 만듭니다.

target repository에 프로젝트를 설명하는 문서(예: `docs/PROJECT_SEED.md`
또는 이에 준하는 target project 소유 문서)가 이미 존재하면, agent는 그
문서를 그대로 근거로 사용하고 다시 묻지 않습니다. 그런 문서가 없으면,
agent는 **자연어로 사용자에게 프로젝트를 설명해 달라고 먼저 요청**합니다.
사용자의 답변을 근거로 agent가 대신 추측하거나 확정하지 않고, 사용자가
실제로 말한 내용만 정리해 target-project 소유 Markdown 문서로 작성합니다.

질문은 아래 세 가지를 모두 전달해야 합니다: (1) 프로젝트 설명 또는 관련
문서/파일 첨부 요청, (2) 그 내용이 프로젝트를 정의하는 문서로 정리되어
저장된다는 사실, (3) 그 문서가 이후 이 프로젝트에 맞는 하네스 설정을
결정하는 데 쓰인다는 사실. 정확한 문구를 강제하지 않지만(Generic Core는
특정 UI/문구를 지시하지 않음), 다른 사람이 읽어도 무엇을, 왜 묻는지
이해할 수 있어야 합니다. 예시:

> 이 프로젝트가 어떤 프로젝트인지 설명해 주시겠어요? 요구사항 문서나
> 관련 자료가 있다면 함께 첨부해 주셔도 됩니다. 말씀해 주신 내용은 이
> 프로젝트를 정의하는 문서로 정리해서 저장해 두고, 앞으로 이 프로젝트에
> 맞는 하네스 설정(어떤 프로젝트 규칙을 둘지, 어느 수준의 검증이 필요한지,
> 어떤 자원을 건드리면 안 되는지 등)을 정하고 운용하는 데 그대로
> 사용하겠습니다.

이 문서는 다음 내용을 담는 것을 권장하지만, 정확한 절 이름이나 구조를
강제하지 않습니다 — Generic Core는 특정 도메인이나 기술 스택을 가정하지
않으므로, 실제 절 구성은 target project의 실제 답변에 맞춰 자유롭게
조정됩니다. 각 항목 뒤에는 이후 어느 hand-authored 문서/필드가 이 답변을
근거로 쓰는지 표시합니다.

- 프로젝트 개요: 무엇을 하는 프로젝트인지, 신규 구축인지 기존 시스템
  승계인지, 핵심 사용자 흐름, 실제 언어/framework/build 도구 →
  inspection snapshot의 `target_project.project_kind`를 정하는 1차 근거
- 확정된 개발 환경/스택: 임의로 바꾸면 안 되는 language/framework/build/
  database/OS 등 제약 → `protected_resources`나 project-local 규칙의 근거,
  그리고 이후 구현 작업의 Problem Framing에서 재확인 없이 재사용할
  기존 사실
- 개발 원칙: 레거시 재사용 여부, 요구사항에 없는 정책을 임의로 확정하지
  않는다는 경계 같은 프로젝트 고유 규율
- production 여부, 개인정보·결제·DB schema/migration·배포 관련 실제
  업무 → project-adoption-assurance 계약의 `risk_signals`와
  `mutation_scope`를 결정하는 직접 근거(아래 17.6절 "Mutation scope와
  통제 적용 가능성" 참고)
- 미확정/확인 필요 항목: 아직 자료가 없어 임의 구현하면 안 되는 항목
- 노출하면 안 되는 민감 정보 범주(실제 credential이나 secret 값 자체는
  절대 포함하지 않음 — 어떤 종류의 정보를 다루는지 이름만 기록) →
  `protected_resources` 후보
- AI/harness 도구 사용 계획과, 있다면 빌드/배포 산출물에서 harness 관련
  파일을 제외해야 하는 방침
- 상세 요구사항 문서가 별도로 있다면 그 위치

이 문서는 Core-only bundle이 설치하는 schema 검증 대상 artifact가
**아닙니다** — 항상 target project가 소유하는 자유 형식 문서이며, 이
저장소의 어떤 installer나 renderer도 이 문서를 읽거나 쓰지 않습니다.
위에서 표시한 연결은 **agent가 다음 단계에서 직접 참고해 값을 채울 때
쓰는 근거일 뿐**이며, 어떤 스크립트도 이 문서를 자동으로 파싱해 schema
필드를 채우지 않습니다 — `inspection_evidence`, `project_kind`,
`risk_signals`, `mutation_scope`,
`classification_evidence`가 요구하는 실제 관측·근거 요건 자체는 각 schema가
그대로 소유하며, Project Seed 문서의 존재가 그 요건을 대체하거나
자동으로 충족시키지 않습니다.

target project가 이미 `PROJECT_RULES.md`나 다른 문서에서 이 정보를
충분히 제공하고 있다고 사용자가 명확히 밝히면, 같은 내용을 중복해서 다시
묻지 않습니다.

## 2. Adaptation 전 inspection

모든 adaptation은 실제 대상 프로젝트 inspection을 전제로 합니다. inspection
없이 만들어진 manifest는 유효하지 않습니다.

이 전제 자체가 target이 이미 유효한 Git repository임을 요구합니다.
[../scripts/inspect_target_project.py](../scripts/inspect_target_project.py)는
target이 inspectable Git repository가 아니거나 필요한 Git 사실을 관측할
수 없으면 snapshot을 전혀 만들지 않고 exit `1`로 거부합니다 — 이는
[docs/DIRECT_AGENT_READINESS.md](DIRECT_AGENT_READINESS.md)의 공유 필수
요구사항 1번("valid target Git repository identity")과 같은 전제입니다.

target에 아직 Git repository 자체가 없는 경우(완전히 새 프로젝트를
시작하는 경우), agent는 실제 inspection을 실행하기 전에 먼저 이를
확인하고 다음을 따릅니다.

- 로컬 `git init`은 되돌리기 쉬운 로컬 조작이므로, 사용자가 명시적으로
  반대하지 않는 한 agent가 직접 수행할 수 있습니다.
- GitHub 같은 원격 저장소의 **생성과 visibility(공개/비공개) 결정**은
  [core/SECURITY_BOUNDARIES.md](../core/SECURITY_BOUNDARIES.md)가 이미
  user-only로 규정하는 영역입니다. agent는 원격 저장소를 대신 만들지
  않으며, 사용자에게 직접 만들어 달라고 요청하거나, 더 좁은 operation을
  명시하는 별도 승인된 task 범위 안에서만 생성을 수행합니다.
- 이 확인이 끝나기 전에는 실제 inspection을 실행하지 않습니다. 다만 이
  순서는 오직 inspection 실행 시점에만 적용됩니다 — 항목 1-A의 Project
  Seed 대화는 target에 Git repository가 아직 없어도 먼저 나눌 수
  있습니다(그 문서 자체는 저장소가 생긴 뒤에 기록하면 됩니다).

## 3. Source provenance

모든 adaptation manifest는 `harness_source`에 다음을 고정(pin)합니다.

- `repository`: harness 저장소 식별자(`owner/name` 형식),
- `version`: harness 버전 문법을 따르는 버전,
- `commit`: 정확히 40자 소문자 16진수 commit SHA.

버전 문자열만으로는 provenance를 고정할 수 없으므로 정확한 commit SHA
고정이 필수입니다.

## 4. Project-level inspection 증거

모든 adaptation manifest는 top-level `inspection_evidence`를 포함합니다.
`inspection_evidence`는 다음을 만족합니다.

- 비어 있지 않은 문자열 배열,
- 중복 없는 항목,
- 각 항목은 비어 있지 않은 문자열,
- 실제 대상 프로젝트에서 관측된 사실을 기록하는 서술형(descriptive) 근거,
- command, credential, token, 실행 가능한 지시문을 담을 수 없음.

`inspection_evidence`는 `selected_profiles`가 비어 있는 Core-only adaptation을
포함해 **모든** adaptation에 필수입니다. 빈 profile 배열은 근거 누락을
의미하지 않습니다. `inspection_evidence`는 항상 필수이기 때문입니다.

`inspection_evidence`는 모든 adaptation에 공통으로 필요한 project-level
관측을 기록합니다.

## 5. Core-only adaptation과 `selected_profiles`

Profile 시스템(Layer 2 profile)은 설치된 target이 하나도 쓰지 않아
제거되었습니다(CHANGELOG의 Removed 항목 참고). 기술별·도메인별 규칙은 이제
target project가 소유하는 project-local adaptation 계층(Layer 3)에서만
다룹니다.

`selected_profiles`는 기존 기록과의 호환을 위해 manifest에 계속 남아 있는
필수 배열입니다. schema는 여전히 항목을 받아들이지만, 이 저장소의 모든
planner와 installer는 이 값이 정확히 빈 배열일 것을 요구합니다.

    selected_profiles: []

는 다음을 의미하는 Core-only adaptation입니다.

- Generic Core를 사용합니다,
- target-project가 소유하는 preferences와 adaptation 설정을 적용합니다,
- 어떤 profile도 자동으로 추론되거나 주입되지 않습니다,
- 설치나 렌더링이 수행되었다고 주장하지 않습니다.

Core-only adaptation은 유효한 adaptation 형태입니다.

## 6. 대상 프로젝트 preferences

`preferences`는 대상 프로젝트가 소유하는 설정값입니다.

- `prompt_body_language`
- `agent_report_language`
- `commit_message_language`
- `pr_title_language`
- `shell_environment`

이 값들은 harness Core의 안전 정책을 바꾸지 않습니다.

## 7. 보호 자원(Protected resources)

`protected_resources`는 adaptation이 건드리지 않는 저장소-상대 경로의
목록입니다.

## 8. 관리 경로(Managed paths)

`managed_paths`는 installer와 lifecycle refresh가 소유하는 설치·갱신 Harness
artifact의 저장소-상대 경로 목록입니다. `protected_resources`와 `managed_paths`는
서로 겹칠 수 없습니다(한 경로가 다른 집합의 경로를 접두사로 포함해서도 안 됩니다).

`pilot_write_paths`는 Pilot이 만들 수 있는 **정확한 파일**의 중복 없는
저장소-상대 경로 목록입니다. 디렉터리, prefix/suffix, 부모·자식 및 sibling
관계는 권한을 넓히지 않습니다. 이 경로는 protected resource와 `managed_paths`에
겹치면 안 되며, Pilot write 권한은 Harness artifact ownership을 만들지 않습니다.

## 9. 소유권

`configuration_owner`와 `rendered_files_owner`는 항상 정확히
`target-project`입니다. 설치된 configuration과 rendered file은 항상 대상
프로젝트가 소유합니다. generic repository의 갱신은 대상 프로젝트 파일을
조용히 다시 쓰지 않습니다.

## 10. 충돌 처리

manifest 값과 실제 대상 프로젝트 상태가 충돌하면(예: 이미 다른 값으로
설정된 protected resource), adaptation은 fail-closed로 중단하고 사용자
결정을 요청합니다.

## 11. Dry-run과 diff 검토 생명주기

모든 adoption 또는 upgrade는 다음을 거칩니다.

1. project inspection,
2. dry-run,
3. 명시적 diff 검토,
4. task branch,
5. Draft PR,
6. 사람의 승인.

이미 설치된 Core-only harness의 refresh는 최초 설치 충돌 규칙을 약화하지 않는다.
`plan_core_only_adaptation.py`의 refresh mode는 previous completed installation/update
report와 healthy lifecycle inspection이 같은 role·target path·digest chain을
증명할 때만 기존 artifact를 expected managed state로 취급한다. 그 증거가 없거나
drifted이면 기존 파일은 충돌이며 별도 repair 또는 사용자 결정이 필요하다.
여기서 `target path`는 정확히 일치해야 한다. parent/child, prefix, 같은
directory, 또는 `.ai-harness-` 이름 유사성은 기존 artifact ownership이나 refresh
예외를 증명하지 않으며 path migration은 별도 계약이 필요하다.

### Artifact 집합이 늘어난 refresh

harness가 설치하는 artifact 집합은 고정돼 있지 않다. 그 집합이 늘어난 뒤의
refresh에서는 retained set이 이 버전이 렌더링하는 집합보다 작으므로, 위의
"정확히 일치" 규칙만으로는 계획 자체를 만들 수 없다. 그 경우에만
`--permit-artifact-set-growth`를 명시한다. **기본값은 바뀌지 않았다** —
옵션 없이는 예전과 완전히 동일하게 정확한 일치를 요구한다.

이 옵션은 한 방향으로만 완화한다.

- retained role/target_path 쌍은 이 harness 버전이 여전히 렌더링하는 것의
  **부분집합**이어야 한다. 렌더링하지 않는 쌍은 rename·removal·위조 중
  하나이므로 계속 거부된다.
- retained 경로를 빠뜨리면 conflict다. 빼는 것은 removal이며 이 계약의
  범위가 아니다.
- 새 경로는 ownership을 얻지 않는다. 평범한 create 계획이 될 뿐이고,
  무언가 이미 그 경로를 점유하고 있으면 여느 overlap과 같이 conflict다.

늘어난 경로는 `refresh_baseline.added_target_paths`에 명시적으로 선언되며,
하위 단계는 그 선언을 자기 산술과 자기가 실제로 렌더링하는 경로 양쪽에
대조한다. `update_embedded_harness.py`는 이 선언이 비어있지 않으면 거부한다 —
artifact 생성은 update가 아니라
[HARNESS_LIFECYCLE_SYNCHRONIZATION.md](HARNESS_LIFECYCLE_SYNCHRONIZATION.md)의
계약이다.

`upgrade_policy`의 `require_dry_run`, `require_diff_review`,
`require_task_branch`, `require_draft_pr`는 항상 `true`입니다.

## 12. Inspection snapshot

target-project inspection snapshot은 별도로 승인된 inspection 과정이
공급(supply)하는 데이터 문서입니다. inspection snapshot은 다음을 만족합니다.

- planner에 데이터로 공급됩니다,
- 별도로 승인된 inspection 과정이 생성합니다,
- 서술형(descriptive)이며 read-only입니다,
- planner가 실제 대상 저장소에 접근했다는 증거가 아닙니다,
- credential, token, secret, command, 실행 가능한 지시문, 파일 내용을 담을
  수 없습니다.

inspection snapshot의 top-level 필수 shape은 정확히 다음입니다.

- `$schema`
- `schema_version`
- `target_project`(`repository`, `default_branch`, `project_kind`,
  `observed_commit`),
- `inspection_evidence`(비어 있지 않고 중복 없는 문자열 배열),
- `observed_paths`(중복 없는 normalized repository-relative path 배열,
  비어 있을 수 있음).

`target_project.repository`는 `owner/name` 형식, `default_branch`는 비어
있지 않은 문자열, `project_kind`는 기존 project-kind enum과 동일해야 하며,
`observed_commit`은 정확히 40자 소문자 16진수 문자열이어야 합니다.

계약은
[../schemas/target-project-inspection.schema.json](../schemas/target-project-inspection.schema.json)로
구현됩니다.

## 12-A. Read-only inspection executor(첫 구현)

"별도로 승인된 inspection 과정"의 첫 번째 구체적 구현은
[../scripts/inspect_target_project.py](../scripts/inspect_target_project.py)입니다.
`--target-root`로 공급된 로컬 Git checkout에 대해서만 동작하며, 다음을
관측해 snapshot을 생성합니다.

- `target_project.repository`: `origin` remote URL에서 파싱한 `owner/repo`,
- `target_project.observed_commit`: 관측된 `HEAD` commit,
- `inspection_evidence`: origin, HEAD commit, worktree clean 여부, tracked
  file 개수, 그리고 고정된 marker path allow-list의 존재 여부만으로 구성된
  서술형 문자열,
- `observed_paths`: `git ls-files`로 관측된 tracked path.

`target_project.default_branch`와 `target_project.project_kind`는 판단이
필요하므로 추론하지 않고 호출자가 `--default-branch`, `--project-kind`로
명시적으로 공급하며, snapshot에 그대로 반영됩니다.

이 executor는 다음을 절대 하지 않습니다.

- 어떤 tracked file의 **내용**도 읽지 않습니다(경로 이름과 Git metadata만
  관측합니다),
- network를 사용하는 Git 연산(`fetch`, `pull`, `clone`, `ls-remote`, `push`)을
  실행하지 않습니다,
- `--target-root`에 쓰지 않습니다,
- rendering, planning, installation, upgrade를 수행하지 않습니다.

exit status는 다음을 의미합니다.

- `0`: 유효한 snapshot을 stdout에 emit,
- `1`: 유효하지 않은 입력이거나 대상이 inspectable Git repository가
  아니거나 필요한 Git 사실을 관측할 수 없음; stdout에는 아무것도 emit하지
  않음.

## 13. Core-only dry-run planner

첫 번째 read-only Core-only dry-run adaptation planner는
[../scripts/plan_core_only_adaptation.py](../scripts/plan_core_only_adaptation.py)로
구현되었습니다. planner는 정확히 두 입력을 받습니다.

1. Core-only adaptation manifest 하나(`selected_profiles`가 정확히 빈
   배열),
2. inspection snapshot 하나.

planner는 다음을 요구합니다.

- `selected_profiles`가 정확히 `[]`일 것,
- manifest와 snapshot의 대상 저장소, default branch, project kind가
  정확히 일치할 것,
- manifest와 snapshot의 `inspection_evidence`가 정확히 일치할 것,
- 어떤 profile도 추론하거나 주입하지 않을 것.

planner는 공급된 두 JSON 파일만 읽습니다. 실제 대상 프로젝트 root에
접근하지 않고, Git을 조사하지 않고, network를 사용하지 않고, command를
실행하지 않고, plan 파일을 쓰지 않고, 렌더링하지 않고, 설치나 갱신을
수행하지 않습니다.

planner는 각 managed path를 관측된 경로(`observed_paths`)와 normalized
repository-relative path 구성요소 단위로 비교합니다.

- 정확히 같으면 겹침(overlap)입니다,
- managed path가 observed path의 조상(ancestor)이면 겹침입니다,
- observed path가 managed path의 조상이면 겹침입니다,
- 겹침이 없는 managed path는 `create-managed-path` action 한 건을
  생성합니다,
- 모든 겹침은 conflict record 한 건을 생성합니다,
- conflict가 하나라도 있으면 `blocked`는 `true`입니다,
- blocked plan은 어떤 action도 수행하지 않으며 서술형 plan으로만
  남습니다.

planner의 stdout 출력은 결정론적 JSON이며, timestamp, 임의값, hostname,
현재 디렉터리, 사용자 identity, 그 밖의 환경 의존 필드를 포함하지
않습니다. 입력 두 문서의 canonical SHA-256 digest, 정확한 source
provenance, 대상 프로젝트 identity와 관측된 commit, project-level
inspection evidence, `selected_profiles: []`, preferences, ownership,
protected/managed path, upgrade policy, 정렬된 planned action과 conflict,
명시적 approval requirement, `read_only: true`, `writes_performed: false`를
포함합니다.

exit status는 다음을 의미합니다.

- `0`: 유효한 unblocked plan을 emit,
- `2`: 유효한 blocked plan을 emit,
- `1`: 유효하지 않은 입력 또는 계약 위반이며 plan을 stdout에 emit하지
  않음.

계약은
[../schemas/core-only-adaptation-plan.schema.json](../schemas/core-only-adaptation-plan.schema.json)로
구현됩니다.

## 14–16. (제거됨) Profile-aware planner, 렌더 계획, 렌더 미리보기

이 세 항목(profile-aware dry-run planner, profile-contribution 렌더 계획
planner, render-context 계약과 in-memory 렌더 미리보기)은 Profile 시스템과
함께 제거되었습니다. 이후 항목 번호는 기존 참조를 지키기 위해 그대로
둡니다. 복원 지점은 CHANGELOG의 Removed 항목에 있습니다.

## 17. Project-adoption assurance 계약과 read-only bootstrap/adoption plan

명시적 target-project 소유 project-adoption assurance 계약이
[../schemas/project-adoption-assurance.schema.json](../schemas/project-adoption-assurance.schema.json)로
구현됩니다. assurance 계약은 어떤 adaptation plan(항목 13 Core-only)에
대해 target project가 스스로 선언하는 안전
분류이며, 그 adaptation plan의 canonical SHA-256 provenance를 고정합니다
(`source.adaptation_plan_sha256`).

### 17.1 세 assurance level

assurance level은 정확히 세 단계입니다: `lite`, `standard`,
`high-assurance`. 세 level은 서로 **additive**한 안전 분류입니다. 어떤
level도 이 문서와 [../core/](../core/) 아래 정책 문서가 정의하는 Generic
Core 필수 baseline을 약화하지 않습니다. 세 level 모두 다음을 유지합니다.

- 실제 확인된 project inspection evidence,
- 정확한 source provenance(canonical SHA-256),
- protected-resource 검토,
- managed-path 검토,
- read-only dry-run,
- focused validation,
- broad validation,
- 명시적 diff 검토,
- task branch,
- Draft PR,
- 사람의 승인,
- 자동 upgrade 금지,
- 설치 전 별도로 승인된 pilot.

`standard`와 `high-assurance`는 이 공통 baseline 위에 통제를 **추가만**
합니다. 어떤 level도 공통 통제를 제거하거나 완화할 수 없습니다.

### 17.2 Risk signal과 최소 필요 level 계산

target project는 `risk_signals`(중복 없는 비어 있지 않은 배열, 최대
15개)로 위험 신호를 명시적으로 선언합니다. 각 신호는 정확히 하나의 최소
필요 level에 대응합니다.

- Lite 최소: `none-observed`, `prototype-only`, `non-production`
- Standard 최소: `production`, `personal-data`, `public-service`,
  `deployment-or-infrastructure`
- High Assurance 최소: `financial-activity`, `automated-trading`,
  `payment-processing`, `health-or-medical-data`, `regulated-data`,
  `safety-critical`, `privileged-access`,
  `database-or-schema-migration`

계산된 최소 필요 level은 공급된 모든 신호가 요구하는 최소치 중 가장 높은
값입니다. 다음 조합은 모순된 입력으로 거부됩니다(parsing 오류, exit
`1`).

- `none-observed`와 다른 신호의 조합,
- `prototype-only`와 `production`의 조합,
- `prototype-only`와 High Assurance 신호의 조합,
- `non-production`과 `production`의 조합.

`selected_level`이 계산된 최소치보다 높은 것은 허용됩니다. `selected_level`이
계산된 최소치보다 낮으면 유효하게 parsing되었지만 blocked인 plan을
생성합니다(`code: "assurance-level-below-minimum"`). 자동 downgrade나
override는 `downgrade_policy`가 명시적으로 금지합니다
(`automatic: false`, `allow_below_computed_minimum: false`,
`require_human_reclassification: true`).

런타임 planner가 계산하는 `minimum_required_level`은
[../schemas/target-project-bootstrap-adoption-plan.schema.json](../schemas/target-project-bootstrap-adoption-plan.schema.json)
안에서도 `assurance.risk_signals`로부터 독립적으로 다시 유도됩니다. 스키마는
정확히 동일한 우선순위를 인코딩합니다: High Assurance 신호가 하나라도
있으면 (Standard 신호가 함께 있더라도) `minimum_required_level`은 반드시
`high-assurance`이고, High Assurance 신호가 없고 Standard 신호가 하나라도
있으면 반드시 `standard`이며, 그 외(신호가 모두 Lite뿐인 경우)는 반드시
`lite`입니다. 즉 **High Assurance > Standard > Lite** 우선순위이며, 런타임
결과와 스키마 계약이 항상 일치해야 합니다.

### 17.3 Agent-policy 의미

`selected_level`은 선언적 agent-policy 값에 정확히 대응합니다: `lite` →
`primary-agent-only`, `standard` → `specialists-when-triggered`,
`high-assurance` → `independent-specialist-reviews-required`. 이는
정책 선언일 뿐이며, agent를 생성하거나 model을 선택하거나 specialist
tool을 실제로 호출하지 않습니다.

### 17.4 Read-only bootstrap/adoption plan

이미 생성된 Core-only adaptation dry-run plan과 명시적으로 공급된 assurance
계약을 입력으로
받는 첫 read-only target-project bootstrap/adoption planner
(`../scripts/plan_target_project_bootstrap_adoption.py`)가 이제
존재합니다. 이 planner는 공급된 두 문서를 직접 검증하며 재생성하지
않고, 기존 Core-only planner를 import하거나 호출하지 않습니다.
adaptation manifest나 inspection snapshot을 따로 읽지 않습니다. 출력의
`source_plan_mode`는 항상 `core-only`이고 `selected_profiles`는 항상
`[]`입니다.

두 문서의 canonical SHA-256 provenance와 target 정체성(저장소, 기본
branch, project kind, observed commit)을 교차 검증합니다. `selected_level`에
따라 결정론적 필요 통제 목록, artifact role, adoption stage, pilot
요구사항을 계산해 출력하지만, 어떤 통제·stage·pilot도 실제로 수행하지
않습니다. artifact role은 대상 경로를 선택하지 않으며, 경로 선택은
`path_state: "unresolved-until-pilot"`로 별도 승인된 pilot에 미룹니다.

공급된 adaptation plan의 충돌은 `code: "source-plan-conflict"`로
변환되어 그대로 전파됩니다. adaptation plan이 이미 blocked이면, 공급된
assurance 분류가 충분하더라도 결과 plan은 계속 blocked입니다.

`adoption_stages`는 모든 assurance level에서 동일한 공통 순서로
시작합니다: `verify-source-plan`, `verify-assurance-classification`,
`review-protected-resources`, `review-managed-paths`,
`prepare-task-branch`, `run-focused-validation`, `run-broad-validation`.
`standard`와 `high-assurance`는 이 공통 순서 뒤에 각 level에 고유한 추가
stage(예: `perform-triggered-specialist-review`, High Assurance의 독립
검토·rollback·migration·production 관련 stage)를 이어 붙입니다. 모든
stage는 순수하게 선언적이며(`status: "not-performed"`,
`execution_allowed: false`), 이 순서 자체가 어떤 검증도 실제로 수행하지
않습니다.

`prepare-draft-pr`, `run-ci-validation`, `perform-external-review`는
의도적으로 `adoption_stages`에 포함되지 않습니다. 이 세 stage는 이
Pilot 자신의 branch/commit이 존재해야만(그리고 external review의 경우
push되어 검토받아야만) 진실하게 충족될 수 있는 증거이므로, Pilot 승인의
*사전* 증거로 요구하면 항목 19가 규율하는 Git 인도 경계보다 먼저 결코
충족될 수 없는 순환 의존을 만듭니다. 세 stage는
[../schemas/target-project-bootstrap-adoption-plan.schema.json](../schemas/target-project-bootstrap-adoption-plan.schema.json)의
`required_controls`(제어 체크리스트)에는 여전히 남아 있으며, target
project 자신의 후속 Git 인도(Draft PR, CI, external review — 항목 19,
[../core/DELIVERY.md](../core/DELIVERY.md))가 계속 충족해야 하는 책임으로
남습니다. 다만 이 세 항목의 완료 여부는 더 이상 Pilot
accepted/blocked 판정의 입력이 아닙니다.

대상 프로젝트에 접근하지 않고, Git을 조사하지 않고, 명령을 실행하지
않고, 파일이나 디렉터리를 쓰지 않고, network를 사용하지 않고, 설치·
동기화·upgrade·pilot을 수행하지 않습니다.

exit status는 다음을 의미합니다.

- `0`: 유효한 unblocked bootstrap/adoption plan을 emit,
- `2`: 유효한 blocked plan을 emit(assurance level이 계산된 최소치보다
  낮거나, 공급된 adaptation plan 자체가 이미 blocked),
- `1`: 유효하지 않은 입력, provenance/정체성 불일치, 모순된 risk signal
  조합, 또는 계약 위반이며 문서를 stdout에 emit하지 않음.

계약은
[../schemas/target-project-bootstrap-adoption-plan.schema.json](../schemas/target-project-bootstrap-adoption-plan.schema.json)로
구현됩니다.

### 17.5 Source-plan 자유 텍스트(prose) 안전 경계

공급된 adaptation plan의 다음 자유 텍스트 필드는 유효하지 않은 입력으로
취급됩니다: credential/token/private-key처럼 보이는 내용, 또는 실행
가능한 명령처럼 보이는 내용(shell 치환, 명령 구분자 포함)을 담고 있으면
안 됩니다.

- `inspection_evidence[]`
- `planned_actions[].reason`
- `conflicts[].reason`

이 필드들은 assurance 계약의 `classification_evidence`가 이미 사용하던
동일한 안전 경계를 재사용합니다. 위반이 발견되면 plan 전체가 유효하지
않은 입력으로 거부됩니다(exit `1`, stdout 없음) — 값을 삭제하거나,
마스킹한 뒤 계속 진행하거나, 항목을 조용히 제거하는 방식으로
"정화(sanitize)"하지 않습니다. 진단 메시지는 문제가 된 속성 경로만
식별하며 거부된 값 자체를 절대 포함하지 않습니다.

동일한 제약이 출력 스키마
([../schemas/target-project-bootstrap-adoption-plan.schema.json](../schemas/target-project-bootstrap-adoption-plan.schema.json))에도
독립적으로 인코딩되어 있습니다: `assurance.classification_evidence[]`,
`required_artifacts[].reason`,
`adoption_stages[].reason`, `conflicts[].reason`은 모두 동일한
`$defs.evidence_item` 정의를 공유합니다.

이 문서 작성 시점 기준으로, 이 안전 경계 확장과 관련된 외부 PR 검토
thread는 해당 corrective PR에서 재검토·해결(resolve)되었습니다.

### 17.6 Mutation scope와 통제 적용 가능성(applicability)

**Target Risk Profile ≠ Current Adoption Mutation Risk.** `risk_signals`는
target project의 도메인 자체가 안고 있는 위험(향후 개인정보, 결제,
privileged access, DB/schema migration 등 실제 애플리케이션 작업이
가질 위험)을 나타냅니다. 이는 이 저장소가 지금 수행하는 특정
adoption/pilot 작업의 실제 mutation 범위와는 별개의 개념입니다. 예를
들어 개인정보·결제·DB migration을 다루는 production 서비스에 대한
Core-only Harness 채택은, target의 `risk_signals`를 정확히
`high-assurance`로 분류시키지만, 그 Pilot 자체는 governance 문서(정책
파일, 이 Harness가 관리하는 기록)만 생성·수정할 뿐 런타임 코드, DB
schema, 배포, production 접근을 전혀 건드리지 않을 수 있습니다.

이 구분을 명시적으로 표현하기 위해 assurance 계약은 `risk_signals`와
구조적으로 독립된 두 번째 필수 필드 `mutation_scope`(중복 없는 비어
있지 않은 배열, 최대 6개)를 가집니다. 각 값은 다음 여섯 mutation
category 중 하나입니다.

- `governance-documentation` — 정책/문서/기록 파일만 변경
- `runtime-application-code` — 애플리케이션 런타임 코드 변경
- `dependency-build-configuration` — 의존성/빌드 설정 변경
- `data-schema-migration` — 데이터/스키마 migration 변경
- `deployment-infrastructure` — 배포/인프라 변경
- `production-access-runtime` — production 접근 또는 런타임 관련 변경

`mutation_scope`는 `risk_signals`를 절대 축소하거나 대체하지 않습니다
— target의 위험 분류는 이 필드와 무관하게 항상 그대로 기록되고
전파됩니다. `mutation_scope`가 하는 일은 오직 하나, **어떤 통제가 지금
이 Pilot에 실제로 적용 가능한지**를 결정하는 것입니다.

**Applicability ≠ Completion status.** 통제의 상태는 세 가지뿐입니다:
수행됨(`passed`/`provided`/`observed`), 수행되지 않음
(`not-performed`/`missing`), 그리고 지금 이 결정을 내리는 것과 무관한
경우. 세 번째 경우("적용 불가능")를 "수행되지 않음"으로 잘못 표현하면
진실을 훼손한 governance-only Pilot이 영구히 accepted에 도달할 수 없게
되고, 반대로 이를 자유 텍스트 선언으로 허용하면 실제로 필요한 통제를
agent가 임의로 회피하는 안전 우회가 됩니다. 이 저장소는 후자를 막기
위해 적용 가능성을 planner가 `mutation_scope`로부터 결정론적으로
계산하도록 하고, agent나 target project가 자유롭게 주장하지 못하게
합니다.

구체적으로, `production-readiness-review`/`production-runtime-verification`
stage와 `production-verification-record` artifact role, 그리고
`pilot_requirements.production_verification_required`만
`mutation_scope`에 따라 조건부입니다. `mutation_scope`가
`deployment-infrastructure` 또는 `production-access-runtime` 중
하나라도 포함하면(`production_controls_applicable`) 이 통제들은
`high-assurance`에서 여전히 필수이며, 그렇지 않으면 필수가 아닙니다.
필수가 아닌 stage/role은 bootstrap plan의 `required_artifacts[].required`
/ `adoption_stages[].required`에서 `false`로 계산되어 표시되고,
evaluator가 요구하는 `required_stages`/`required_roles` 집합에서
완전히 제외됩니다 — 즉 pilot record는 해당 stage 증거나 artifact
관찰을 아예 포함하지 않으며, 이는 "누락"이 아니라 "해당 없음"으로
정확히 표현됩니다. 그 외 모든 High Assurance 통제(예:
`review-migration-plan`, `rollback-plan`, 독립 검토, 보안/개인정보
검토)는 `mutation_scope`와 무관하게 assurance level에만 따라 계속
필수입니다 — 좁은 governance-only Pilot이라고 해서 target의 High
Assurance 위험 프로필 전체가 지워지지 않습니다.

`required` 필드가 진짜 계산된 boolean이 되었으므로(이전에는 항상
`true`로 고정), evaluator는 이를 다시 독립적으로 계산해 정확히
일치하는지 검증합니다 — bootstrap plan이 실제로 적용 가능한 통제를
`false`로, 또는 적용 불가능한 통제를 `false`가 아닌 다른 값으로
잘못 선언하면 evaluator는 계약 위반으로 거부합니다(exit `1`). 즉
"해당 없음"은 planner가 `mutation_scope`로부터 결정론적으로 유도한
값에 대해서만 인정되며, 자유 형식 선언으로는 결코 인정되지 않습니다.

## 18. Target-project pilot-record 계약과 read-only pilot 평가

항목 17의 read-only bootstrap/adoption plan을 입력으로 소비하는 명시적
target-project 소유 bounded pilot-record 계약이
[../schemas/target-project-pilot-record.schema.json](../schemas/target-project-pilot-record.schema.json)로
구현됩니다. pilot record는 항상 target project가 소유합니다
(`owner: "target-project"`). 이 저장소는 실제 target-project pilot을
수행하지 않으며, pilot record는 target project가 외부에서 수행한
bounded pilot의 증거를 스스로 기록한 문서로 취급됩니다.

### 18.1 명시적 경로 선택

pilot record의 `artifact_observations[]`는 bootstrap plan이 요구하는 각
artifact role에 대해 target project가 실제로 선택한 경로를 명시적으로
선언합니다. 이 저장소의 어떤 구성 요소도 target 경로를 추론하거나
자동으로 선택하지 않으며, 대상 파일시스템의 실제 존재 여부도 확인하지
않습니다.

### 18.2 Managed/protected path 평가

pilot 평가기(`../scripts/evaluate_target_project_pilot.py`)는 선택된 각
경로가 bootstrap plan이 선언한 `pilot_write_paths`의 한 정확한 파일과 일치하는지,
그리고 `protected_resources`와 겹치지 않는지 확인합니다. `managed_paths`의
prefix·경로-component 관계는 Pilot write 권한이 아닙니다. 필요한 artifact
role이 누락되거나, 요구되지 않은 role이 추가되거나, 선택된 경로끼리
겹치거나, 관찰이 `failed` 상태이면 모두 blocking conflict입니다.

### 18.3 Stage 증거

pilot record의 `stage_evidence[]`는 bootstrap plan이 요구하는
`adoption_stages`와 정확히 동일한 순서로 비교됩니다. 누락, 추가, 순서
불일치, 또는 `passed`가 아닌 상태는 모두 blocking conflict입니다. 평가기는
어떤 stage나 evidence 값도 실행하지 않습니다.

### 18.4 Accepted 대 blocked 평가

평가 결과는 항상 정확히 `accepted` 또는 `blocked` 중 하나입니다.
`accepted`는 artifact 평가와 stage 평가가 모두 complete이고, diff
review와 human approval이 모두 승인되었고, assurance level이 요구하는
rollback/production verification 증거가 모두 충족되었고, conflict가
전혀 없을 때만 가능합니다. 그 외의 모든 경우는 `blocked`이며, 공급된
bootstrap plan 자체가 이미 blocked라면 그 conflict가 그대로
(`source-bootstrap-plan-blocked`) 전파됩니다.

### 18.5 Evidence 한계

평가기는 공급된 pilot record가 서술하는 target-project 파일, Git commit,
CI 결과, 리뷰 승인, runtime/production 상태를 독립적으로 관찰하거나
검증하지 않습니다. 출력되는 `evidence_scope.independently_observed`,
`target_state_verified`, `git_state_verified`,
`production_runtime_verified`는 모두 항상 `false`이며, 이는 pilot record가
target project 스스로의 주장(assertion)일 뿐임을 명시적으로 기록합니다.

pilot record의 `task_branch`는 Git을 호출하지 않는 순수 문법 검사로 유효한 Git
브랜치 이름이어야 하며, 선언된 target project의 `default_branch`와 정확히 달라야
합니다. 평가는 branch의 실제 존재를 확인하지 않고 이를 supplied claim으로만
취급합니다. 문법 오류 또는 default branch와의 동일성은 blocking conflict가 아닌
invalid input입니다. 정확한 `HEAD`는 예약된 invalid name이며, `head`처럼
대소문자가 다른 일반 이름은 case folding 없이 동일한 문법으로 검사합니다.

### 18.6 별도 installer 승인

`installer_eligibility: "eligible-for-separate-installer-task"`는 별도로
승인되는 installer 작업을 **고려할 수 있다**는 신호일 뿐이며, 그 자체로
설치를 승인하지 않습니다. 실제 installer, synchronizer, upgrader는 이
저장소에 아직 존재하지 않으며, 존재하더라도 별도의 명시적 사용자 승인이
필요한 독립된 작업입니다.

### 18.7 Refresh-carried-forward evidence_scope

`evidence_scope.source`는 `supplied-pilot-record`(기존, fresh Pilot) 외에
`carried-forward-bootstrap-equivalence`라는 두 번째 값을 가질 수 있습니다.
이 값이 나타나면 `evidence_scope`는 추가로 `carried_forward_from`
객체(`previous_pilot_evaluation_sha256`, `previous_bootstrap_adoption_plan_sha256`,
`previous_harness_source`)를 포함합니다. 이 값은 이미 설치된 target의
harness-commit-only refresh를 위해 `evaluate_target_project_pilot.py`가
아닌 별도 attestation 도구가 산출하며, 그 정책(언제 정당한지, 무엇을
증명하고 증명하지 않는지)은
[HARNESS_LIFECYCLE_UPDATE.md](HARNESS_LIFECYCLE_UPDATE.md)의
"Refresh-aware pilot evidence" 절이 소유합니다. 이 문서는 그 정책을
복제하지 않습니다. 두 `source` 값 모두에서 네 독립-관측 필드는 항상
`false`입니다 — carried-forward 값도 관측이 아니라 기계적 증명이기
때문입니다.

## 19. Task branch와 Draft PR 생명주기

adoption과 upgrade는 [../core/DELIVERY.md](../core/DELIVERY.md)가 소유하는
delivery 경계를 따릅니다. 이 문서는 그 규칙을 복제하지 않고 참조합니다.

## 20. Validation evidence

adaptation 관련 검증 증거는 [../core/VALIDATION.md](../core/VALIDATION.md)가
소유하는 다섯 증거 계층 구분을 따릅니다.

## 21. Upgrade policy

`upgrade_policy.automatic`은 항상 `false`입니다. 자동 upgrade는 금지됩니다.
모든 upgrade는 항목 11의 생명주기를 다시 거칩니다.

## 22. Secret 금지

adaptation manifest와 inspection snapshot은 credential, secret, token,
password, API key, 임의의 shell command, 실행 가능한 command 문자열을
포함할 수 없습니다. project-adoption assurance 계약의
`classification_evidence`도 동일하게 credential, secret, token,
password, API key, private key, 실행 가능한 command 문자열을 포함할 수
없습니다.

## 23. Path safety

`protected_resources`와 `managed_paths`를 포함한 모든 경로는 **normalized
repository-relative path**여야 합니다. normalized repository-relative
path는 다음을 만족합니다.

- 비어 있지 않은 문자열일 것,
- 저장소-상대 경로일 것,
- POSIX 절대경로 접두사 `/`로 시작하지 않을 것,
- Windows drive-absolute 접두사(`C:\`, `C:/` 등)를 사용하지 않을 것,
- forward slash(`/`)만 구분자로 사용할 것(backslash 금지),
- 모든 C0 제어 문자(`\x00`-`\x1f`, NUL 포함)를 포함하지 않을 것,
- BOM(U+FEFF)을 포함하지 않을 것,
- 빈 경로 구성요소(연속된 `/`, 즉 doubled separator)를 포함하지 않을 것,
- 정확히 `.`인 구성요소를 포함하지 않을 것,
- 정확히 `..`인 구성요소를 포함하지 않을 것,
- 경로 끝에 디렉터리를 나타내는 trailing `/`는 최대 하나까지 허용됨,
- `.github`처럼 점으로 시작하는 일반 이름은 `.` 구성요소가 아니므로 계속
  유효함.

`protected_resources`와 `managed_paths`의 겹침 검사는 이 정규화된 구성요소
단위로 수행하며, 한 경로가 다른 경로의 정규화된 구성요소 접두사와 같으면
겹치는 것으로 판단합니다. 이 계약은 OS별 실제 파일시스템 canonical 경로
접근을 도입하지 않습니다.

`selection_evidence`, `preferences`의 값 등 자유 서술형(free-text) 필드는
근거를 설명하는 prose일 뿐이며, command, credential, token, 실행 가능한
지시문을 담을 수 없습니다.

## 24. 명시적으로 미루는 기능

read-only Core-only dry-run planner는 이 릴리스까지 구현되었습니다.
project-adoption assurance 계약(Lite / Standard / High Assurance)과
read-only target-project bootstrap/adoption plan(항목 17)도 이번
릴리스까지 구현되었습니다. target 경로 선택은 여전히 별도 승인된 pilot
작업으로 미룹니다. 다음은 이 문서와 이 릴리스에서 여전히 구현하지
않습니다.

- 실제 dependency resolution과 conflict resolution,
- 첫 명시적으로 승인된 실제 target-project pilot 실행(pilot-record
  계약과 read-only 평가기 자체는 이번 릴리스로 도입되었습니다),
- pilot artifact의 실제 target 경로 선택(경로는 명시적으로 공급된
  pilot record가 선언할 뿐, 이 저장소가 추론하거나 확인하지 않습니다),
- installer,
- renderer,
- synchronizer,
- upgrader,
- 실제 대상 저장소에 대한 어떤 mutation,
- 실제 파일 write나 파일 copy,
- planner 프로그램의 output-file 작성.

이 저장소 안의 `examples/target-project-core-only-adaptation.example.json`
(Core-only 예시), `examples/target-project-inspection.example.json`
(inspection snapshot 예시), `examples/core-only-adaptation-plan.example.json`
(Core-only planner의 결정론적 stdout 출력과 동일한 dry-run plan 예시),
`examples/project-adoption-assurance.example.json`
(Core-only dry-run plan 예시와 짝을 이루는 명시적 assurance 계약 예시),
`examples/target-project-bootstrap-adoption-plan.example.json`
(bootstrap/adoption planner의 결정론적 stdout 출력과 동일한 read-only
plan 예시), `examples/target-project-pilot-record.example.json`
(명시적 target-project 소유 bounded pilot-record 설계 예시), 그리고
`examples/target-project-pilot-evaluation.example.json`(pilot 평가기의
결정론적 stdout 출력과 동일한 accepted 평가 기록 예시)은 계약 형태만
보여주는 설계 예시일 뿐이며 실제로 설치되거나 검증된 target-project 상태가
아닙니다. 실제 target-project pilot이 수행되었다는 증거도 아닙니다.
