# Task Contract Authoring Standard

이 문서는 coding agent에게 전달하는 재사용 작업 계약의 작성 원칙을 소유합니다.
구체적인 template은 `prompt-engineering/templates/` 아래에 있으며 이 계약을 구현할 뿐,
별도의 normative owner가 아닙니다.

이 표준은 [Harness Design Principles](../docs/HARNESS_DESIGN_PRINCIPLES.md)의
결과 중심 방향을 prompt 작성에 적용합니다. 안전, 검증, 전달, 실패 정책 자체는
각 owner 문서가 계속 소유합니다.

## 1. 목적

작업 계약의 목적은 모델의 사고 순서나 구현 방법을 세세하게 통제하는 것이 아니라,
다음을 짧고 명확하게 전달하는 것입니다.

- 해결해야 하는 문제
- 완료 조건
- 허용된 권한과 금지된 외부 효과
- 작업에 필요한 관련 context
- 검증 방법과 evidence 경계
- commit, push, PR 등 전달 권한

동일한 안전성과 품질을 더 짧은 계약으로 달성할 수 있다면 더 짧은 계약을
선호합니다.

이 문서는 두 가지 형태를 구분합니다. **짧은 interactive task intent**(예:
"관리자 로그아웃이 403을 반환한다. 홈으로 돌아가야 한다. 조사하고 고쳐라.")는
저장소에 이미 설치된 harness가
[core/WORKFLOW_ROUTING.md](../core/WORKFLOW_ROUTING.md)의 위험/모호성 분류에
따라 investigation, context 선택, problem framing, 역할 gate, 검증 수준을
스스로 고르도록 맡깁니다. 사용자가 저장소 authority 로딩, 보안 점검,
focused/broad 검증, 독립 검토, Git 안전, secret 처리 같은 안정적 운영 규칙을
매 요청마다 반복할 필요는 없습니다. 다만 명시적 파괴적 동작, production
operation, credential 변경, delivery 권한, 실제 제품·정책 결정은 짧은 intent
만으로 추론하지 않습니다. **formal 재사용 task 계약**은 이식성, 고위험,
외부 handoff, 자동화가 요구할 때 아래 형식을 더 명시적으로 사용합니다.

## 2. 권한과 소유권

precedence는 [core/OWNERSHIP.md](../core/OWNERSHIP.md)를 따릅니다.

1. `PROJECT_RULES.md`
2. tool entry adapter
3. owning `core/*.md` policy
4. 승인된 task-specific contract
5. 정보성 문서와 예시

작업 계약은 상위 정책보다 좁은 경계를 추가할 수 있지만 약화하거나 우회할 수
없습니다. 상위 정책을 prompt 안에 복제하지 않고, 관련 owner를 읽도록 연결합니다.

## 3. 기본 형식: 여섯 개 핵심 섹션

모든 작업 계약은 아래 여섯 가지 의미를 포함합니다. heading 이름은 target project의
언어와 형식에 맞게 바꿀 수 있지만 의미는 유지합니다.

1. **Task** — 해결할 문제와 작업 유형
2. **Acceptance criteria** — 관찰 가능한 완료 조건
3. **Safety and authority** — 읽기·쓰기·외부 효과·승인 경계
4. **Relevant context** — 필요한 repository 상태와 owner 문서
5. **Validation** — focused, 가능한 broad, manual/runtime evidence
6. **Delivery** — commit, push, Draft PR, Ready, merge 권한

해당하지 않는 조건부 내용을 빈 heading과 상용구로 채우지 않습니다. 필요한 의미만
간결하게 포함합니다.

기본 template은
[`templates/MINIMAL_TASK_CONTRACT_TEMPLATE.md`](templates/MINIMAL_TASK_CONTRACT_TEMPLATE.md)입니다.

## 4. 작업 유형과 권한 범주

작업 유형은 정확히 하나를 선언합니다.

- implementation
- bug fix
- refactoring
- documentation
- investigation
- analysis-only
- validation
- review

이 작업 유형·권한 범주와 별개로, task의 위험/모호성에 따라 architect·reviewer
같은 논리적 역할과 investigation → decision → implementation → validation →
review → loop-back 경로를 어떻게 고를지는
[core/WORKFLOW_ROUTING.md](../core/WORKFLOW_ROUTING.md)가 소유합니다. 형식적
task 계약은 그 분류를 반복하지 않고, 필요하면 참조만 합니다.

또한 권한 범주는 정확히 하나를 선언합니다.

### Change-authorized

승인 범위 안에서 파일을 변경할 수 있습니다. 작업 계약은 다음을 분명히 합니다.

- 변경이 허용된 repository와 목적
- 명시적인 허용/예상 파일·디렉터리 범위와 보호 자원
- local commit 승인 여부
- push와 Draft PR 승인 여부
- Ready, merge, branch deletion, deployment 권한

파일·디렉터리 범위는 다음 두 형태 중 하나로 명시적으로 선언합니다.

- **정확한 안전 경계**: 나열된 경로만 변경할 수 있습니다. 보안, migration,
  release 계약처럼 실제 안전 경계일 때 사용합니다.
- **예상 범위**: 나열된 경로가 기본값입니다. 추가 경로가 필요하면 이유를
  보고하고 편집 전에 중단해 확인받습니다.

### Strictly read-only

파일 생성, 편집, 복원, 삭제, staging, commit, push, PR write를 허용하지 않습니다.
초기 worktree 상태를 기록하고 최종 상태와 비교합니다. 조사 결과는 verified evidence,
inference, recommendation을 구분합니다.

## 5. Acceptance criteria 우선

작업 계약은 구현 절차보다 관찰 가능한 결과를 우선합니다.

선호:

- 특정 입력은 invalid input이어야 한다.
- 정상 입력의 기존 출력은 유지되어야 한다.
- 비밀값은 진단에 노출되지 않아야 한다.
- focused test와 가능한 broad gate가 통과해야 한다.

기본적으로 피함:

- 내부 함수명과 구현 순서 강제
- 정확한 test method 수 강제
- 의미 없는 line count, commit count 고정
- 모델의 분석 순서 지정
- 같은 규칙을 prompt에 반복 복제

구현 방법을 고정할 때는 공개 API, 호환성, 보안, migration safety처럼 이유를
명시합니다.

## 6. 선택적 context

모든 작업에 전체 문서를 주입하지 않습니다.

1. 최상위 repository rule을 확인합니다.
2. 작업과 직접 관련된 owner 문서만 선택합니다.
3. 관련 심볼과 heading을 먼저 찾습니다.
4. 세부 recipe와 historical document는 필요할 때만 추가로 읽습니다.

작업 계약의 `Relevant context`에는 다음만 포함합니다.

- repository와 base/head 상태 중 작업에 필요한 값
- 읽어야 할 owner 문서
- 이미 존재하는 관련 기능
- 확인되지 않았거나 사용할 수 없는 evidence
- 상태 불일치 시 중단 조건

대화 참조만으로 중요한 상태를 대체하지 않습니다.

context 선택, 대형 파일과 로그 처리, 진행 보고, 반복된 도구 실패, subagent
사용, handoff 간결성에 대한 일반 규칙은
[core/CONTEXT_EFFICIENCY.md](../core/CONTEXT_EFFICIENCY.md)가 소유합니다. 이
문서는 그 규칙을 복제하지 않고 작업 계약이 그 규칙을 어떻게 반영하는지만
설명합니다.

## 7. 조건부 모듈

다음 모듈은 위험이나 작업 특성이 실제로 요구할 때만 추가합니다.

- **Preflight and repository identity** — 여러 worktree, exact SHA, dirty state 위험
- **File scope and protected resources** — 민감 파일 또는 좁은 migration 범위
- **Security and privacy** — credential, 개인정보, 권한 경계
- **Production and financial effects** — 배포, 서비스 조작, 실제 주문
- **Schema and compatibility** — 공개 계약, migration, backward compatibility
- **Rollback and recovery** — 되돌리기 어려운 변경
- **Independent review** — 보안·운영·금융 또는 독립 검토 가치가 큰 작업
- **Manual or runtime verification** — 자동 검증만으로 충분하지 않은 동작
- **Failure handling** — 인증, 외부 서비스, delivery 실패 위험

조건부 모듈은 핵심 여섯 섹션 안의 하위 항목으로 넣거나, 길이가 필요할 때만 별도
heading으로 분리합니다.

## 8. 실행 권고와 언어 설정

모델, reasoning level, Plan, Goal은 안전 정책이 아니라 실행 권고입니다.

- 작업 수행에 실제 도움이 될 때만 적습니다.
- 값이 없다는 이유로 `not specified` 상용구를 강제하지 않습니다.
- 좁은 단일 패스 작업은 Plan OFF와 단일 agent를 기본으로 고려합니다.
- 다중 파일 계약, migration, 불명확한 범위는 Plan ON을 고려합니다.
- Goal은 장기 반복 작업에만 고려합니다.
- 멀티에이전트는 구현과 독립 검토처럼 실제 독립성이 있을 때만 사용합니다.

언어는 project-local 설정입니다. file path, command, identifier, SHA, configuration key는
원형을 유지합니다. 이 harness repository의 현재 preference는 reusable contract body는
English, user-facing report와 commit/PR title은 Korean입니다.

## 9. 완결성과 전달 형태

agent에게 전달되는 작업 계약은 그 자체로 실행 가능한 정도로 완결되어야 합니다.
그러나 완결성은 장문이나 모든 배경의 복제를 의미하지 않습니다.

- 중요한 task fact와 권한은 현재 계약 안에 명시합니다.
- owner 문서의 전체 내용을 복제하지 않고 경로를 제공합니다.
- 미해결 placeholder를 남기지 않습니다.
- 사용자가 복사 가능한 전체 prompt를 요청하면 완성된 계약 전체를 제공합니다.
- 작은 수정에서는 불필요한 섹션을 다시 생성하지 않습니다.
- 수정 요청 시 변경된 사실과 여전히 유효한 핵심 경계만 반영합니다.

재사용 template의 placeholder는 `{{UPPER_SNAKE_CASE}}` 형식만 사용합니다.

## 10. 검증

증거 의미는 [core/VALIDATION.md](../core/VALIDATION.md)가 소유합니다.

모든 change-authorized 계약은 다음 순서를 유지합니다.

1. task-specific focused validation
2. focused가 통과한 뒤 가능한 broad validation
3. changed-file scope와 `git diff --check`
4. staging이 승인된 경우 complete staged diff와 staged whitespace check

broad gate가 없거나 실행할 수 없으면 unavailable, not applicable, skipped 상태와 이유를
사실대로 보고합니다. 낮은 위험 작업도 가능한 broad gate를 자동 생략하지 않습니다.

strictly read-only 계약의 broad validation은 이 작업에 명시적으로 승인되고
read-only임이 확인된 경우에만 실행합니다. 대상 broad gate가 파일, cache, 상태를
쓸 수 있으면 zero-file 요구와 충돌하므로, 그렇지 않은 경우 broad validation을
unavailable 또는 not applicable로 이유와 함께 보고합니다.

보고에서는 다음 evidence를 구분합니다.

- local agent validation
- independent CI
- external review
- manual/browser verification
- production/runtime verification

정적 검사를 runtime 검증으로 표현하거나, pending CI를 success로 표현하지 않습니다.

메타검증과 mutation test는 실제 반복 회귀 또는 고위험 계약을 보호할 때만 추가합니다.
이미 직접 테스트와 CI로 보호된 동작에 대해 메타검증 완성도만을 이유로 교정 라운드를
계속 늘리지 않습니다.

## 11. Delivery

delivery policy는 [core/DELIVERY.md](../core/DELIVERY.md)가 소유합니다.

Change-authorized 계약은 필요한 권한만 명시합니다.

- local commit authorized: Yes/No
- task-branch push authorized: Yes/No
- Draft PR authorized or existing PR to reuse
- Ready authorized: Yes/No
- reviewer request authorized: Yes/No
- merge authorized: Yes/No
- branch deletion authorized: Yes/No
- deployment authorized: Yes/No

승인된 staging에서는 `git add .`, `git add -A`, `git commit -a`를 사용하지 않고
승인 경로를 명시적으로 stage합니다. base branch 직접 push, force-push, tag push는
명시적 상위 승인 없이 금지합니다.

기존 delivery mode인 `local-commit-only`와 `agent-draft-pr`는 계속 지원합니다. 단,
전체 mode 설명을 매 prompt에 복제하지 않고 선택한 mode와 task-specific 권한만
기록합니다.

## 12. 실패와 비조작

fail-closed 행동은 [core/FAILURE.md](../core/FAILURE.md)가 소유합니다.

다음 경우에는 범위를 임의로 고치거나 확대하지 않고 중단해 정확한 blocker를
보고합니다.

- repository, branch, SHA, worktree identity 불일치
- 승인 범위 밖 파일 필요
- 필수 검증 실패
- 인증 또는 push/PR 실패
- 필요한 evidence 사용 불가
- credential 또는 repository setting 변경 필요

PR number, URL, commit SHA, CI 상태를 만들어내지 않습니다. 실행하지 않은 검증을
성공으로 표현하지 않습니다.

## 13. 기존 full-format template

다음 template은 기존 자동화와 고위험 작업을 위한 **full-format compatibility
profile**로 유지합니다.

- `templates/IMPLEMENTATION_PROMPT_TEMPLATE.md`
- `templates/INVESTIGATION_PROMPT_TEMPLATE.md`

이 template의 17개 section 형식은 다음 경우에만 선택합니다.

- target project가 이를 명시적으로 요구
- 기존 validator나 workflow와 호환성이 필요
- 다중 repository, migration, production, 금융, 보안처럼 상세한 독립 경계가 필요
- 사용자가 전체 상세 prompt를 명시적으로 요청

full-format을 사용해도 불필요한 구현 순서와 exact count를 추가하지 않습니다.
새 작업의 기본값은 minimal task contract입니다.

## 14. 작성자 체크

전달 전에 확인합니다.

- [ ] Task와 작업 유형이 명확하다.
- [ ] Acceptance criteria가 관찰 가능한 결과다.
- [ ] change-authorized 또는 strictly read-only가 분명하다.
- [ ] 상위 owner 문서를 약화하거나 복제하지 않는다.
- [ ] 관련 context만 포함한다.
- [ ] focused 후 가능한 broad 순서를 유지한다.
- [ ] evidence 계층과 미실행 상태를 사실대로 보고한다.
- [ ] commit, push, PR, Ready, merge 권한이 명확하다.
- [ ] secret, credential, 개인정보 노출을 허용하지 않는다.
- [ ] 미해결 placeholder와 모호한 대화 참조가 없다.
- [ ] 구현 취향을 안전 계약처럼 강제하지 않는다.
- [ ] blocker와 non-blocking follow-up을 구분할 수 있다.

## 15. 유지보수

규칙은 추가만 하지 않습니다. 특정 모델의 과거 약점을 보완하기 위한 규칙, 상위
validator와 중복된 규칙, 정당한 해결책을 반복 차단하는 규칙은 제거 또는 선택 사항
전환을 검토합니다.

이 표준을 바꾸면 관련 template과 문서의 의미를 함께 검토합니다. 안전·검증·전달
정책을 바꾸려면 이 문서가 아니라 해당 `core/*.md` owner를 수정해야 합니다.
