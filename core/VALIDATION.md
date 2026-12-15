# Validation Evidence

검증을 고르거나, test를 쓰거나, 검증 결과를 보고할 때 읽습니다. 실행하지 않은
검증을 성공으로 쓰지 않는 규칙은 [PROJECT_RULES.md](../PROJECT_RULES.md)에
있습니다.

## Evidence Layers

다음 다섯 계층은 서로를 대신하지 않습니다. 보고할 때 계층별로 따로 적습니다.
static check, CI 성공, review 승인은 production이나 runtime 동작을 증명하지
않습니다.

1. coding-agent local validation
2. independent CI validation
3. external PR review
4. manual 또는 browser verification
5. production 또는 runtime verification

## Execution Order

작업 관련 focused validation을 먼저 실행하고, 통과한 뒤 broad gate를 실행합니다.
변경 전후 `git diff --check`를 실행합니다. 반복 구현 중에는 관련 focused test를
직접 돌리고, broad gate는 diff가 안정된 뒤 실행합니다. 그 뒤 관련 변경이 생기면
영향받는 focused와 broad를 다시 실행하고, 변경이 없으면 같은 broad를 다시 돌리지
않습니다. delivery 전에는 broad gate를 반드시 실행합니다.

## Repository Broad Gate

이 저장소의 broad gate는 다음 한 명령입니다. `scripts/validate_harness.py`의
구조 검사와 `tests/` 아래 standard-library 회귀 테스트를 차례로 실행합니다.
검사와 test는 deterministic, read-only, network-free, dependency-free여야 합니다.

    bash scripts/check_harness.sh

같은 명령도 local에서 돌린 결과는 coding-agent local validation이고,
`.github/workflows/validate.yml`이 GitHub Actions에서 돌린 결과는 independent CI
validation입니다. 둘은 따로 보고하며, workflow 파일이 있다는 사실은 CI 성공이
아닙니다. CI는 실제로 관측한 상태(pending, queued, skipped, cancelled, failed,
success)로만 보고합니다.

GitHub Actions를 쓸 수 없을 때는 `bash scripts/run_local_ci.sh <ref>`로 같은 matrix를
이 machine에서 돌립니다(Linux, WSL이면 Windows, macOS는 unavailable). 결과는
local validation으로 보고하고 CI 성공으로 쓰지 않습니다.

<!-- direct-agent-readiness:focused-validation=true -->
<!-- direct-agent-readiness:broad-validation=required -->

위 두 줄은 readiness checker(`scripts/check_target_agent_readiness.py`)가 읽는
marker이며 위 문장을 반복할 뿐입니다. 계약은
[docs/DIRECT_AGENT_READINESS.md](../docs/DIRECT_AGENT_READINESS.md)가 소유합니다.

## Tests That Can Fail

새로 쓰거나 바꾼 test는 지킨다고 말하는 동작이 깨지면 실제로 실패해야 합니다.
다음은 쓰지 않습니다.

- 구현의 값이나 식을 test에 다시 적어 비교만 하는 test. 기대값은 요구사항이나
  독립적으로 계산한 값에서 가져옵니다.
- 동작을 실행하지 않고 source의 글자나 구조만 읽는 test. 문서 marker나 template
  문구처럼 텍스트 자체가 계약인 경우는 예외입니다.
- 확인하려는 실패 경로를 mock이 없애 버린 test.

bug fix나 review finding 수정이면 수정 전 code에서 그 test가 실패하는 것을
확인합니다. review가 이런 test를 찾으면 finding으로 고칩니다.
