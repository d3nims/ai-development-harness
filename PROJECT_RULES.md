# Repository Rules

`PROJECT_RULES.md`는 이 저장소의 최상위 repository-local authority이며, 작업마다
읽는 유일한 정책 문서입니다. 낮은 계층의 문서나 task prompt는 아래 규칙을
약화할 수 없고, 더 좁은 경계를 추가할 수만 있습니다. 이 저장소는 여러
소프트웨어 프로젝트에 재사용할 범용 개발 거버넌스이므로 특정 도구, 언어,
framework, vendor, 도메인 규칙을 core에 고정하지 않습니다
([docs/THREE_LAYER_MODEL.md](docs/THREE_LAYER_MODEL.md)).

## 항상 지킬 것

1. **범위**: 승인된 목적·파일·검증·전달 방식 안에서 가장 작은 diff로 끝냅니다.
   무관한 사용자 변경은 보존하고, 대상 프로젝트 파일을 조용히 갱신하지
   않습니다. scope, repository identity, base branch, delivery 권한이
   불명확하면 멈추고 묻습니다.
2. **전달 mode**는 두 가지뿐이며 기본값은 no-push입니다.
   `local-commit-only`는 검증된 local commit까지만 하고 push와 PR을 하지
   않습니다. `agent-draft-pr`는 승인 prompt가 명시할 때만, 승인된 task branch를
   normal push하고 Draft PR을 만듭니다. task 중에 mode를 바꾸거나 새로 만들지
   않습니다.
3. **Git**: 바꾼 파일만 이름으로 stage합니다. `git add .`, `git add -A`,
   `git commit -a`를 쓰지 않습니다. force-push, base branch 직접 push, tag
   push를 하지 않습니다. commit message와 PR metadata는 한국어로 씁니다.
   base branch에 바로 commit하지 않고 task branch를 만들어 작업합니다.
4. **사용자만 승인**: Ready 전환, merge, auto-merge, branch 삭제, 배포,
   repository 생성·setting·visibility·branch protection, credential 변경,
   destructive cleanup. Draft PR은 Ready 승인이 아니고, Ready는 merge 승인이
   아닙니다.
5. **비밀정보**: secret, credential, token, private key, 민감한 설정값을
   source, commit, PR 본문, log, 보고에 노출하지 않고 마스킹합니다.
6. **외부 효과**: production access, 배포, service operation, dependency 추가,
   되돌리기 어려운 작업은 승인된 범위 밖에서 실행하지 않습니다.
7. **검증 정직성**: focused validation을 먼저, 그 뒤 broad gate
   `bash scripts/check_harness.sh`를 실행합니다. local 검증, CI, 외부 review,
   manual 확인, production 확인은 서로를 대신하지 않습니다. 실행하지 않았거나
   pending, unavailable, skipped, failed인 검증과 CI를 성공으로 쓰지 않고, CI나
   PR metadata를 지어내지 않습니다. test를 약화하거나 건너뛰어 통과시키지
   않습니다. 생략한 검증과 확인하지 않은 가정도 보고에 적습니다. required
   validation 실패는 commit과 delivery를 막습니다.
8. **멈춤**: identity 불일치, dirty하거나 모호한 worktree, 예상 밖 변경 범위,
   필요한 검증·증거 누락, 검증·인증·push·PR 실패, 정책 충돌에서는 멈추고 push나
   PR 없이 보고합니다. force-push, base branch fallback push, credential 변경,
   scope 확장, test 약화, unapproved mode 변경, destructive Git cleanup으로
   우회하지 않습니다. 같은 원인의 반복 실패나 새 증거가 없는 반복 시도는
   중단하고 보고하거나 상향합니다.
9. **설치본 소유**: target에 설치된 파일은 target project가 소유하며, 이
   저장소의 변경은 target을 자동으로 upgrade하거나 동기화하지 않습니다.
10. **정책 변경**: 규칙은 한 문서에만 쓰고 다른 문서는 link합니다. 정책을
    바꾸면 owner 문서와 cross-reference를 함께 고칩니다. installer가 target에
    설치하는 같은 규칙은 [templates/embedded-core/](templates/embedded-core/)에
    있으니 함께 맞춥니다.

## 필요할 때만 읽기

아래 문서는 작업마다 읽지 않습니다. 해당 상황일 때 그 문서만 읽습니다.

| 이럴 때 | 읽을 문서 |
| --- | --- |
| secret·credential·외부 시스템·production을 다룰 때 | [core/SECURITY_BOUNDARIES.md](core/SECURITY_BOUNDARIES.md) |
| 검증을 고르거나, test를 쓰거나, 검증 결과를 보고할 때 | [core/VALIDATION.md](core/VALIDATION.md) |
| commit, push, PR, 외부 review, pre-push hook을 다룰 때 | [core/DELIVERY.md](core/DELIVERY.md) |
| 막혀서 중단 보고를 쓸 때 | [core/FAILURE.md](core/FAILURE.md) |
| 위험도가 높거나 원인이 불명확한 작업, review gate가 필요할 때 | [core/WORKFLOW_ROUTING.md](core/WORKFLOW_ROUTING.md) |
| subagent에 위임하거나 넓게 읽어야 할지 판단할 때 | [core/CONTEXT_EFFICIENCY.md](core/CONTEXT_EFFICIENCY.md) |
| task-run 기록을 켜거나 평가할 때 | [core/OBSERVABILITY.md](core/OBSERVABILITY.md) |
| 규칙이 충돌하거나, 어느 문서가 어떤 계약을 소유하는지 찾을 때 | [core/OWNERSHIP.md](core/OWNERSHIP.md) |
