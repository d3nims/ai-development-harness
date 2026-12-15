# Fail-closed Behavior

막혀서 중단하거나 중단 보고를 쓸 때 읽습니다. 언제 멈추고 무엇으로 우회하지
않는지는 [PROJECT_RULES.md](../PROJECT_RULES.md)에 있습니다.

## Repeated Failure

같은 원인으로 실패하면 원인을 조사하거나 다른 방법을 한 번 시도합니다. 그래도
새 증거가 나오지 않으면 재시도를 멈추고 보고합니다. 재시도를 위해 credential이나
계정을 바꾸거나 설치·refresh하지 않고, 승인되지 않은 다른 도구로 바꾸거나 범위를
넓히지 않습니다.

## Blocker Report

중단 보고에는 다음을 적습니다: repository와 remote identity, 현재 branch와 base,
실패한 command와 error 요약, 실행한 validation과 결과, local commit 여부,
push/PR 상태, 보존한 변경, 진행에 필요한 최소한의 사용자 결정. 검증된 local
commit은 승인된 범위 안에서 보존하되, 해결되지 않은 blocker를 성공으로 쓰지
않습니다.
