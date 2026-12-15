# Harness Task-run Activity Signal v1

이 문서는 설치된 harness의 task-run observability(`scripts/record_task_run.py`)가
실제로 쓰이고 있는지 보여주는 읽기 전용 신호 계약을 소유한다. 구현은
[scripts/inspect_task_run_activity.py](../scripts/inspect_task_run_activity.py)이며,
그 스크립트는 이 계약의 구현일 뿐 별도의 normative owner가 아니다.

## 왜 필요한가

[docs/DIRECT_AGENT_READINESS.md](DIRECT_AGENT_READINESS.md)의 readiness
checker는 설치된 정책 문서가 구조적으로 연결·마킹되어 있는지만 검증한다.
그건 그 문서가 실제로 작업 중 읽히거나 실행됐는지를 증명하지 않는다 —
target이 구조적으로 `READY`이면서 동시에 observability가 몇 주째 단 한
번도 기록되지 않은 상태일 수 있다. 이 도구는 정확히 그 한 층(task-run
observability)에 대해서만, 구조가 아니라 흔적(記錄)으로 판단할 수 있는
사실을 제공한다.

이 도구는 어떤 판단도 내리지 않는다. `record_count`가 0이라는 사실 자체가
문제인지 — observability가 애초에 opt-in 되지 않아 정상적으로 비활성 상태인
것인지, 아니면 opt-in 되었는데도 아무도 호출하지 않는 것인지 — 는 이 도구가
아니라 그 report를 읽는 사람(또는 agent)이 `recording_mode`와 함께 읽고
판단해야 한다.

## 계약

`scripts/inspect_task_run_activity.py`는 다음 세 가지 순수 관찰 사실만
보고한다.

1. **`recording_mode`**: `record_task_run.py`가 이미 소유한 local,
   non-shared, non-network Git config opt-in(`ai-harness.observability.mode`)
   값을 그대로 읽는다 — 이 도구가 새 정책을 정의하지 않는다.
2. **`record_count`**: target의 Git-private storage
   (`git -C <target-root> rev-parse --git-path ai-harness/task-runs`)에
   존재하는 `*.json` 파일 개수. 파싱 불가능한 파일도 "뭔가 기록된 흔적"으로
   개수에는 포함되지만, 아래 `most_recent_recorded_at` 계산에는 기여하지
   않는다.
3. **`most_recent_recorded_at`**: 파싱 가능한 각 기록의
   `timing.finished_at`(없으면 `timing.started_at`)을 비교해 가장 최근
   값을 보고한다. 기록이 없거나 하나도 파싱되지 않으면 `null`이다.

이 도구는 target-root 안의 어떤 파일도 쓰지 않고, `--target-root`가 실제
Git repository가 아니거나 존재하지 않을 때만 invalid input으로 exit `1`을
반환한다. 그 외에는 관찰한 사실이 무엇이든(기록 0건 포함) 항상 exit `0`을
반환한다 — 관찰 결과에 대한 판단은 이 도구의 책임이 아니다.

## 이 도구가 아닌 것

- readiness checker를 대체하지 않는다. 구조적 검증은 여전히
  `check_target_agent_readiness.py`가 소유한다.
- 어떤 파일도 설치하지 않는다. Embedded Harness가 target에 설치하는 19개
  artifact에 포함되지 않으며, Core-only 설치는 이 도구 없이도 완전하다.
- `record_count`가 낮거나 0이라고 해서 자동으로 실패나 경고를 발생시키지
  않는다. 그건 judgement이지 observation이 아니다.
- observability를 켜거나 끄지 않는다. opt-in 상태를 읽기만 한다.

## 사용법

```bash
python3 scripts/inspect_task_run_activity.py --target-root PATH
```

harness 소스 checkout에서 target을 대상으로 실행하는 operator-side
도구이며, `scripts/inspect_harness_lifecycle.py`와 같은 방식으로 target에
설치되지 않고 동작한다.
