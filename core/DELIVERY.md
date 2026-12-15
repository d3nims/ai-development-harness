# Supervised Delivery

commit, push, PR, 외부 review, pre-push hook을 다룰 때 읽습니다. 두 delivery
mode와 Git 금지 사항은 [PROJECT_RULES.md](../PROJECT_RULES.md)에 있습니다.

## `agent-draft-pr` 승인 범위

한 task의 `agent-draft-pr` 승인은 승인된 task branch의 최초 normal push와 Draft
PR 생성, 그리고 같은 task·branch·범위 안에서 CI 실패나 review finding을 고치는
후속 normal push를 포함합니다. 후속 push마다 다시 승인받지 않습니다. 다른
branch나 새 PR, 범위를 넘는 변경, force-push, Ready, merge, branch 삭제는
포함하지 않습니다.

## Before Delivery

- push 전에 repository, remote, base branch, 정확한 task branch를 확인합니다.
- stage할 파일 목록이 승인된 범위와 일치하는지 `git status`로 확인합니다.
- PR 본문은 `.github/pull_request_template.md` 구조로 쓰고, 실제로 관측한
  evidence만 적습니다. CI가 끝나지 않았으면 그 상태를 그대로 적습니다.

## Draft PR Boundary

external review는 사용자가 시작합니다. Draft PR, review 통과, CI 성공은 Ready나
merge 승인이 아니며, Ready와 merge는 각각 별도의 사용자 승인 후에만 합니다.

<!-- direct-agent-readiness:ready-approval=user-controlled -->
<!-- direct-agent-readiness:merge-approval=user-controlled -->

위 두 줄은 readiness checker(`scripts/check_target_agent_readiness.py`)가 읽는
marker이며 위 문장을 반복할 뿐입니다. 계약은
[docs/DIRECT_AGENT_READINESS.md](../docs/DIRECT_AGENT_READINESS.md)가 소유합니다.

## Merge Risk

PR 본문에 사람이 review 깊이를 정할 수 있도록 두 값을 한 줄 근거와 함께 적습니다.
agent의 판단이며 검증 증거나 승인이 아닙니다.

- 되돌리기: `쉬움`(revert commit 하나), `어려움`(data migration, 이미 설치된
  target, 외부 상태 정리가 더 필요), `불가`(보낸 알림, 삭제된 데이터, 공개된
  내용처럼 revert로 돌아오지 않음)
- 번지는 범위: `좁음`(opt-in 기능이나 script 하나), `중간`(여러 script나 이
  저장소의 정책 문서), `넓음`(target에 설치되는 artifact, 모든 agent session,
  보안 경계)

`어려움`·`불가`이거나 `넓음`이면 그 이유를 남은 위험에도 적습니다.

## External Review Cadence

사용자가 그 task에서 허용한 경우에만 agent가 external review를 요청합니다.

- 대상은 [core/WORKFLOW_ROUTING.md](WORKFLOW_ROUTING.md) 기준 High-risk
  변경입니다. 문서만 바꾸거나 Quick인 변경은 사용자가 따로 요청할 때만 합니다.
- 한 PR당 최대 3 round입니다. 그 뒤에는 blocking finding(보안 결함, 데이터
  손상, 계약 위반, 회귀)만 고치고, 나머지는 PR 본문의 남은 위험으로 적습니다.
  사용자는 이 상한을 늘릴 수 있습니다.
- 같은 근본 원인의 finding이 round마다 좁아지며 반복되면 re-frame으로 올립니다.

## Local Pre-push Guard

`.githooks/pre-push`는 opt-in local 방어 장치이며, 파일이 있다는 사실로
활성화되지 않습니다. 사용자가 명시적으로 고를 때만, 기존 `core.hooksPath` 값을
먼저 확인하고 덮어쓰지 않는 조건에서 `git config core.hooksPath .githooks`로
켭니다. hook은 protected branch 직접 push와 non-fast-forward push를 항상 막고,
`HARNESS_ALLOW_BRANCH_DELETE=1`·`HARNESS_ALLOW_TAG_PUSH=1`은 한 process의
확인일 뿐 사용자 승인이 아닙니다. hook은 사람의 승인이나 server-side branch
protection을 대신하지 않습니다.
