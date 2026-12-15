# Harness Design Principles

이 문서는 AI 모델의 기본 능력을 불필요하게 제한하지 않으면서 저장소의 안전,
권한, 검증, 전달 경계를 유지하기 위한 **정보성 설계 기준**입니다.

새로운 normative policy owner가 아니며 다음 문서를 대체하거나 약화하지 않습니다.

- [`PROJECT_RULES.md`](../PROJECT_RULES.md)
- [`core/SECURITY_BOUNDARIES.md`](../core/SECURITY_BOUNDARIES.md)
- [`core/VALIDATION.md`](../core/VALIDATION.md)
- [`core/DELIVERY.md`](../core/DELIVERY.md)
- [`core/FAILURE.md`](../core/FAILURE.md)
- [`core/CONTEXT_EFFICIENCY.md`](../core/CONTEXT_EFFICIENCY.md)
- [`core/WORKFLOW_ROUTING.md`](../core/WORKFLOW_ROUTING.md)
- [`core/OBSERVABILITY.md`](../core/OBSERVABILITY.md)
- [`prompt-engineering/AUTHORING_STANDARD.md`](../prompt-engineering/AUTHORING_STANDARD.md)

현재 규범을 바꾸려면 해당 owner 문서를 별도 승인 작업으로 수정해야 합니다. 이 문서는
향후 prompt, validator, template, orchestration을 검토할 때 사용하는 방향 기준입니다.

## 핵심 방향

> 강한 안전 경계 + 짧은 작업 계약 + 선택적 context + 모델 자율 구현 + 결과 중심 검증

하네스는 모델의 사고 순서와 구현 방법을 대신 결정하기보다 다음을 보장해야 합니다.

1. 금지된 외부 효과가 발생하지 않는다.
2. 승인된 범위와 권한을 벗어나지 않는다.
3. 결과가 명확한 acceptance criteria를 만족한다.
4. 검증 증거와 한계를 사실대로 보고한다.
5. 변경과 의사결정을 추적하고 되돌릴 수 있다.

## 유지할 경계

모델 성능이 향상되어도 다음은 모델 재량에만 맡기지 않습니다.

- credential, secret, 개인정보 비노출
- production access, 실제 주문, 배포, 서비스 조작의 명시적 승인
- destructive command와 되돌리기 어려운 작업 제한
- task/base branch, staging, push, Ready, merge, branch deletion 경계
- 승인된 repository와 변경 범위
- focused validation과 가능한 broad validation
- local, CI, external review, manual, production evidence의 구분
- 수행하지 않은 검증을 성공으로 표현하지 않는 정직성
- 대상 프로젝트의 기존 변경과 소유권 보존

## 기본적으로 줄일 통제

실제 위험이나 계약상 필요성이 입증되지 않으면 다음을 기본 요구로 확대하지 않습니다.

- 모델의 내부 분석 순서를 고정하는 장문의 절차
- 같은 규칙을 여러 문서와 prompt에 반복 복제하는 방식
- 함수명, 내부 구조, 편집 순서를 미리 강제하는 요구
- 의미 없는 exact test count, line count, commit count 고정
- 작은 작업의 의무적인 멀티에이전트 분해
- 특정 모델의 과거 약점을 보완하기 위한 영구 우회 로직
- validator를 검증하는 validator와 mutation test의 무제한 증식
- 결과와 관계없는 장황한 진행 보고

정확한 파일 수나 테스트 수는 안전 계약일 때만 강제합니다. 그 외에는 예상 범위 또는
관찰 결과로 다루고, 달라졌을 때 이유를 설명합니다.

## 설계 원칙

### 1. Outcome-first

작업 계약은 구현 방법보다 문제, 권한, 금지 사항, 사용자 동작, 완료 조건, 검증 증거를
우선합니다.

"이 함수를 이 순서로 작성한다"보다 "이 입력을 거부하고, 이 출력 계약을 유지하며,
이 검증을 통과한다"를 선호합니다. 구현 방법을 고정할 때는 보안, 호환성, 공개 API,
migration safety처럼 그 이유를 명시합니다.

### 2. Risk-proportionate harness

하네스 강도는 파일 수가 아니라 실제 위험에 비례시킵니다.

| 작업 성격 | 기본 하네스 |
| --- | --- |
| 문서, 국소 UI, 좁은 내부 수정 | 관련 문서만 로드, 단일 agent, focused 후 가능한 broad 검증 |
| schema, migration, 공개 API, 다중 파일 계약 | 계획, 계약 검토, focused + broad 검증 |
| credential, production, 배포, 금융 주문, 파괴적 변경 | 강한 승인 경계, 독립 검토, 운영 전용 검증 |

이 표는 작업별 추가 하네스 강도를 설명하며, `PROJECT_RULES.md`와
`core/VALIDATION.md`가 소유하는 focused 후 가능한 broad validation이라는 기본 순서를
대체하지 않습니다. broad gate를 실행할 수 없거나 적용할 수 없으면 해당 owner의 증거
규칙에 따라 그 상태와 이유를 사실대로 보고합니다.

낮은 위험 작업에 High Assurance 절차를 자동 적용하지 않고, 높은 위험 작업을 단순화
명목으로 약화하지 않습니다.

이 표가 보여주는 방향의 normative 버전 — 정확한 Quick/Standard/High-risk 분류
기준, investigation → decision → implementation → validation → review →
loop-back 경로, architect/developer/reviewer 논리적 gate, human-in-the-loop
경계 — 는 [core/WORKFLOW_ROUTING.md](../core/WORKFLOW_ROUTING.md)가 소유합니다.

### 3. Selective context loading

모든 작업에 전체 문서를 주입하지 않습니다.

1. 최상위 안전·권한 문서를 확인합니다.
2. 작업과 직접 관련된 owner 문서만 선택합니다.
3. 관련 심볼과 heading을 찾은 뒤 필요한 범위만 읽습니다.
4. 세부 recipe와 예시는 필요할 때만 추가로 로드합니다.

### 4. Single-agent by default

작은 작업은 하나의 agent가 조사, 구현, focused validation까지 담당하는 것을
기본값으로 합니다.

멀티에이전트는 구현과 독립 리뷰, 보안과 기능 검토, 독립적인 병렬 조사처럼 실제
독립성이 있을 때만 사용합니다. 동일 context를 여러 agent가 반복해서 읽는 역할극
분해는 피합니다. task 위험/모호성에 따라 언제 architect·reviewer 논리적 책임을
쓸지, 물리적으로 몇 agent를 쓸지의 normative 규칙은
[core/WORKFLOW_ROUTING.md](../core/WORKFLOW_ROUTING.md)가 소유합니다.

### 5. Validation over choreography

validator와 CI는 모델이 어떤 순서로 생각했는지보다 결과를 검사합니다.

- 허용된 파일과 동작만 변경되었는가
- 공개 계약과 schema가 유효한가
- 보안·권한 경계를 위반하지 않았는가
- 재현 가능한 테스트가 통과하는가
- 실제로 확보한 evidence만 보고했는가

mutation test와 메타검증은 실제 회귀 위험이 높거나 반복된 결함을 방지할 때
추가합니다. 직접 테스트와 CI로 보호된 동작에 대해 메타검증 완성도만을 이유로 교정
라운드를 계속 늘리지 않습니다.

## Blocker와 follow-up

### Merge blocker

- 안전·권한 위반 가능성
- 데이터 손상 또는 비밀정보 노출 가능성
- 사용자 요구나 공개 계약의 실제 불충족
- 재현 가능한 기능 결함
- 필수 검증 실패
- 잘못된 evidence 주장

### Non-blocking follow-up

- 테스트 표현·명명의 정밀도
- 이미 직접 보호된 동작의 추가 mutation coverage
- 선택적인 성능·유지보수 개선
- 작은 문서 주석 개선
- 미래 기능에서만 필요한 계약 확장

하네스 자체의 완전성이 제품 기능과 안전성보다 우선하지 않도록 합니다.

## Rule lifecycle

규칙은 추가만 하지 않고 제거 또는 선택 사항 전환을 검토합니다. 새 규칙은 방지하려는
실패, 적용 위험, 기존 검증으로 부족한 이유, 재검토 조건을 설명해야 합니다.

다음 상황에서는 규칙을 다시 평가합니다.

- 최신 모델이 해당 기능을 안정적으로 기본 수행한다.
- 같은 목적의 상위 규칙이나 validator가 생겼다.
- 규칙이 정당한 해결책을 반복적으로 차단한다.
- 유지 비용이 방지하는 위험보다 커졌다.
- 특정 도구·모델에만 필요했던 우회가 더 이상 필요하지 않다.

## 검토 체크리스트

1. 이 요구는 안전 경계인가, 구현 취향인가?
2. 완료 조건만으로 충분한데 방법을 과도하게 지정하지 않았는가?
3. 무관한 문서를 읽도록 강제하지 않았는가?
4. exact count와 exact scope가 실제 안전 계약인가?
5. 단일 agent로 충분한 작업을 불필요하게 분해하지 않았는가?
6. 검증은 결과를 검사하는가, agent의 절차를 검사하는가?
7. finding을 blocker와 follow-up으로 구분했는가?

하네스 자체의 효과는 prompt/context 크기, 최초 성공까지의 반복 횟수, CI 실패,
외부 finding의 심각도, 불필요한 파일 접근, 결과의 단순성, 안전 near miss를 함께 보고
판단합니다. 동일한 안전성과 품질을 더 작은 계약으로 달성할 수 있다면 더 작은
하네스를 선호합니다. 이런 판단을 여러 task에 걸쳐 privacy-safe하게 관측하고
집계하는 선택적 계층은 [core/OBSERVABILITY.md](../core/OBSERVABILITY.md)가
소유합니다.

## 비목표

이 원칙은 repository rule 삭제, 금융·production·보안 승인 완화, 테스트·외부 리뷰
생략, 임의 scope 확장, 현재 normative owner의 자동 변경을 의미하지 않습니다.

목적은 안전 경계를 약화하는 것이 아니라 그 밖의 불필요한 절차를 줄여 최신 모델의
추론과 도구 사용 능력을 활용하는 것입니다.
