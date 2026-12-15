# Task Risk Classification and Workflow Routing

위험도가 높거나 원인이 불명확한 작업, 또는 review gate가 필요할 때 읽습니다.
이 문서는 실행 엔진이 아니라 agent가 직접 따르는 계약입니다. 아래 gate를 통과해도
외부 효과나 delivery가 승인되지는 않으며, 그 경계는
[PROJECT_RULES.md](../PROJECT_RULES.md)에 있습니다. 아래 요약과 gate 결과는 짧은
관찰 가능한 요약이며 private reasoning을 적으라는 뜻이 아닙니다.

## Task Classification

파일 수나 사용자 표현이 아니라 실제로 확인한 위험과 모호성으로 분류합니다.

- **Quick**: 원인이 알려진 국소 수정, 표시·문구·문서 정정, 독립된 test 수정.
  경로: investigate → change → focused validation. architect·reviewer나 framing
  산출물을 요구하지 않습니다.
- **Standard**: 일반 결함 수정, 여러 관련 파일에 걸친 기능 작업, 경계가 뚜렷한
  내부 interface 변경. 경로: investigate → 짧은 problem framing → implement →
  focused → broad validation → 필요할 때 review. 기본은 agent 하나입니다.
- **High-risk / Ambiguous**: 인증, 권한, 보안 설정, credential·개인정보, DB
  schema·migration, 결제·금융 side effect, 상태 전이, 공개 API·호환성 계약,
  공유 인프라·설정, 외부 연동, production 동작, 파괴적이거나 되돌리기 어려운
  효과, 넓은 cross-module 변경, 불명확한 근본 원인, 충돌하는 증거, 아키텍처
  변경. 경로: evidence 수집 → problem framing → architect gate → implement →
  focused → broad validation → independent review gate → delivery 경계.

조사 중 위험이 드러나면 상향합니다. 하향은 증거가 과대평가를 보여 주고 안전
계약을 약화하지 않을 때만 하며, 사용자 표현만으로 하향하지 않습니다.

## Problem Framing

Standard에는 유용할 때, High-risk에는 기본으로 필요한 항목만 적습니다: 확인된
사실, 미확인 사항·가정, 원인 가설, 영향 범위(module, data, interface, 보안
경계, 외부 동작), 실제로 다른 안전한 선택지가 있을 때의 trade-off, 선택한 가장
작은 변경과 이유, 필요한 검증, 남은 GAP. 사실과 가정을 섞지 않고, 원인을 특정할
수 있으면 미확인 원인에 patch하지 않으며, 증상 은폐보다 근본 원인 수정을
선호합니다.

## Gates

architect gate는 구현 전, reviewer gate는 구현 후의 논리적 책임이며 둘 다
구현을 직접 고치지 않습니다. 같은 agent가 수행해도 됩니다. 아래 상태 집합 외의
동의어를 만들지 않습니다.

- architect는 사실과 가정의 분리, 문제 정의와 관찰의 일치, 경계 식별, 가장 작은
  안전한 변경인지, 검증이 위험을 덮는지를 봅니다. 결과: `PASS_TO_IMPLEMENT`,
  `NEEDS_EVIDENCE`(조사로 되돌림), `NEEDS_USER_DECISION`(제품·정책·파괴적·
  호환성 선택은 추측하지 않음), `BLOCKED_BY_GAP`.
- reviewer는 구현자의 결론을 되풀이하지 않고 사용자 의도와 acceptance criteria,
  근본 원인 해결, 정책·계약 준수, 보안·데이터 회귀, 호환성, 검증의 충분성,
  불필요한 범위 확장을 봅니다. 결과: `PASS`, `SHOULD_FIX`(범위를 자동으로 넓히지
  않음), `MUST_FIX`(구현으로 되돌리고 영향받는 검증을 다시 실행한 뒤 재검토),
  `INDETERMINATE_GAP`.

이 reviewer gate는 GitHub에서 사람 reviewer를 요청할 권한과 다른 개념이며, 그
권한은 [core/DELIVERY.md](DELIVERY.md)가 소유합니다. 구현 중 더 넓은 원인, 공개
계약 변경, 새 보안·데이터 영향, 사용자 선택이 필요한 trade-off가 드러나면 범위를
조용히 넓히지 않고 problem framing이나 사용자 결정으로 되돌립니다.

## Loop-back and Re-frame

validation 실패는 새 증거를 분석해 구현으로, reviewer `MUST_FIX`는 구현과
영향받는 검증으로 되돌립니다. 같은 근본 원인이 반복 실패하거나, 증거가 가설과
모순되거나, 필요한 변경이 승인 범위를 넘거나, 동등한 도구 시도가 반복 실패하거나,
검증이 옳고 그름을 구분하지 못하거나, finding이 잘못된 문제 모델을 드러내면
re-frame해 architect·evidence·GAP·사용자 결정 중 맞는 곳으로 보냅니다. loop를
벗어나려고 test를 약화하거나, finding을 숨기거나, evidence 분류를 바꾸지
않습니다.

### Loop budget

고정 반복 횟수는 없습니다. 각 반복은 새 증거, 바뀐 구현이나 가설, 해결된 finding,
새로 생긴 검증 경로 중 하나로 정당화되어야 하며, 새 증거 없이 같은 시도를
반복하면 re-frame하거나 blocker로 보고합니다. 이 loop를 turn 종료 시점에
기계적으로 실행하는 선택적 add-on의 계약은
[docs/HARNESS_SELF_HEALING_LOOP.md](../docs/HARNESS_SELF_HEALING_LOOP.md)가
소유하며 이 규칙을 바꾸지 않습니다.

## Human-in-the-loop

agent가 할 수 없는 단계(대화형 로그인, CAPTCHA, 물리 장치, 외부 admin 승인,
금융·배포 승인, 주관적 제품 결정)는 자동화할 수 있는 조사와 검증을 먼저 끝내고,
남은 사람 단계를 좁혀 정확히 요청합니다. 이미 한 검증을 다시 요청하지 않습니다.
돌아온 결과는 manual evidence로 기록하고, 그 증거가 없는 상태를 완료로 주장하지
않습니다.

## Physical Roles

역할은 논리적 책임이며 agent 수를 정하지 않습니다. Quick은 primary agent 하나,
Standard는 기본 하나에 필요할 때 reviewer, High-risk는 architect·reviewer 책임을
두되 독립 추론이 실제로 assurance를 높일 때만 별도 subagent를 씁니다. 범위가 작고
증거가 강한 High-risk diff는 하나의 agent 안에서 경량 gate로 처리할 수 있습니다.
위임 방법은 [core/CONTEXT_EFFICIENCY.md](CONTEXT_EFFICIENCY.md)를 따릅니다.

## Core와 Target-local 경계

Core는 risk class, gate, 요약 형식, loop 규칙, generic trigger만 정의합니다.
framework별 routing, 빌드 명령, migration 도구, 도메인 규칙, protected file은
target-project local authority가 더합니다.
