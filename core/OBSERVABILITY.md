# Harness Observability and Evaluation

task-run 기록을 켜거나 기록을 평가할 때만 읽습니다. 목적은
[core/CONTEXT_EFFICIENCY.md](CONTEXT_EFFICIENCY.md)와
[core/WORKFLOW_ROUTING.md](WORKFLOW_ROUTING.md)가 실제로 품질과 비용을 개선하는지
여러 task에 걸쳐 관찰하는 것입니다. database, telemetry SaaS, tracing backend,
daemon, network collector, orchestration runtime을 도입하지 않습니다.

## Recording Mode

mode는 `off`(기본값, 읽지도 쓰지도 않음)와 `local-summary` 두 가지입니다. target
project가 소유하는 local Git 설정으로만 켜며, 파일이 설치되어 있다는 사실은
활성화가 아닙니다. adaptation manifest 같은 다른 설정 경로는 쓰지 않고, network
telemetry mode는 없습니다.

    git config ai-harness.observability.mode local-summary

## What Is Recorded

관찰 가능한 workflow 이벤트, 카운터, 닫힌 enum 상태만 기록합니다. private
reasoning, 전체 prompt·응답, 소스 파일이나 조각, raw 명령·test log, secret,
credential, 계정 식별자, 개인정보, 환경변수 값, Problem Framing 내용은 기록하지
않습니다. 계약은
[schemas/harness-task-run-record.schema.json](../schemas/harness-task-run-record.schema.json)이
소유하며 `additionalProperties: false`, 닫힌 enum, bounded pattern으로 자유 텍스트
필드를 구조적으로 막습니다.

- 논리적 역할과 물리적 agent 실행은 따로 기록합니다. primary agent가 수행한
  architect gate는 subagent로 세지 않습니다.
- first-pass success는 첫 명령의 성공이 아니라, acceptance-relevant 구현이
  correction loop 없이 필요한 검증·검토 완료에 도달했는지입니다.
- token 사용은 실제로 얻을 수 있을 때만 `observed` 또는 `tool-reported`로 적고,
  아니면 `unavailable`로 둡니다. 문자 수로 추정하거나 숨겨진 application 파일을
  파싱하지 않고, 구독 비용을 추정하지 않습니다.

## Local Storage

record는 `git rev-parse --git-path ai-harness/task-runs`와 같은, `git status`에
나타나지 않는 Git-private 경로에 task마다 불변 파일 하나로 씁니다. tracked
파일을 만들거나 `.gitignore`를 고치지 않으며, 같은 `task_id`의 재기록은
거부합니다. worktree들은 공통 Git 디렉터리의 이력을 공유합니다.

## Recorder와 Evaluator

[scripts/record_task_run.py](../scripts/record_task_run.py)는 입력을 schema로
검증해 승인된 위치에만 쓰고,
[scripts/evaluate_task_runs.py](../scripts/evaluate_task_runs.py)는 risk class,
gate, harness version별로 결정론적으로 요약합니다. 둘 다 standard-library 전용이며
network, LLM, subagent를 호출하지 않습니다. evaluator는 누락된 token을 0으로 세지
않고 field별 coverage(`contributing / total`)를 함께 보고하며, 연관성만 서술하고
인과를 주장하지 않습니다.

## Failure와 Readiness

기록에 실패하면 짧게 보고하고 계속합니다. 무한정 재시도하거나 record를 지어내지
않으며, 기록 실패가 task 결과를 바꾸지 않습니다. 다만 telemetry 자체의 구조
손상이나 privacy 위반은 harness 결함으로 보고 harness validation에서
fail-closed로 다룹니다. 기록이 꺼져 있다는 이유로 target이 `NOT_READY`가 되지
않습니다.
