# Target-project Pilot Execution v1

이 문서는 승인된 target repository에서 **경계가 정해진 pilot을 실제로 수행하고
그 증거를 직접 관측하는** 단계의 계약을 소유한다. 구현은
[scripts/execute_target_project_pilot.py](../scripts/execute_target_project_pilot.py)이며,
그 스크립트는 이 계약의 구현일 뿐 별도의 normative owner가 아니다.

## 이 단계가 채우는 공백

[TARGET_PROJECT_ADAPTATION.md](TARGET_PROJECT_ADAPTATION.md) 18절이 정의하는
pilot record는 **target project가 스스로 기록한 주장**이며,
`evaluate_target_project_pilot.py`는 그 주장의 내부 정합성만 검사하고 선언된
commit·파일이 실제로 존재하는지는 확인하지 않는다.

이 executor는 그 공백을 반대편에서 메운다. pilot을 실제로 수행하고, 그 결과를
Git과 파일 시스템에서 **다시 읽어** pilot record를 만든다. 따라서 record의
`base_commit`, `result_commit`, `artifact_observations[].content_sha256`은
주장이 아니라 관측이다.

## 두 증거 계층의 분리

executor가 **스스로 관측하는** 것:

- target origin identity, base commit, clean worktree,
- 자신이 만든 task branch,
- 자신이 만든 각 artifact(디스크에서 다시 읽어 digest 계산),
- 그 결과 commit.

executor가 **결코 관측할 수 없는** 것: external review, CI validation, specialist
review, human approval 등 사람이나 외부 시스템이 수행하는 stage. 이들은 supplied
pilot plan의 `declared_stage_evidence`에서 **그대로** 옮겨지며, 선언된 status를
`passed`로 승격하지 않는다. `prepare-task-branch`와 `prepare-pilot`은 executor가
직접 수행하므로 pilot plan에서 선언하는 것이 금지된다.

실행 보고서는 `evidence_scope.observed_stages`와 `declared_stages`를 분리해
기록하므로 두 증거 계층을 혼동할 수 없다.

## 승인된 입력

1. `--bootstrap-plan`: unblocked bootstrap/adoption dry-run plan.
   blocked plan은 어떤 pilot도 승인하지 않는다.
2. `--target-root`: 대상 Git repository
3. `--pilot-plan`: target project가 소유하는 사전 선언 문서
   ([schemas/target-project-pilot-plan.schema.json](../schemas/target-project-pilot-plan.schema.json))

pilot plan은 bootstrap plan의 canonical SHA-256을 pin하며, 불일치하면 거부한다.

## 사전 선언된 쓰기 범위

`pilot_requirements.write_scope_must_be_predeclared`가 요구하는 대로, executor는
pilot plan이 나열한 경로만 만든다. 각 경로는 다음을 만족해야 하며, 하나라도
위반하면 쓰기 0건으로 `blocked`가 된다.

| 검사 | 차단 코드 |
| --- | --- |
| bootstrap plan의 `pilot_write_paths` 한 항목과 정확히 일치할 것 | `artifact-path-outside-pilot-write-scope` |
| 선언된 protected resource와 겹치지 않을 것 | `artifact-path-protected-overlap` |
| 선언된 경로끼리 겹치지 않을 것 | `artifact-path-overlap` |
| 이미 존재하지 않을 것 | `target-path-conflict` |
| bootstrap plan이 요구하는 role을 모두 덮을 것 | `artifact-role-missing` |
| 요구되지 않은 role을 포함하지 않을 것 | `artifact-role-extra` |
| 요구되는 각 stage의 증거가 선언될 것 | `stage-evidence-missing` |
| task branch가 아직 없을 것 | `task-branch-exists` |
| target worktree가 clean일 것 | `target-worktree-dirty` |

`managed_paths`는 설치된 Harness artifact ownership이며 Pilot write 권한을
확장하지 않는다. 디렉터리는 정확히 허용된 Pilot 파일의 부모로서만 생성된다.

## Target identity

- target origin이 bootstrap plan의 target repository와 일치할 것
- target `HEAD`가 bootstrap plan의 `target_project.observed_commit`과 **정확히
  같을 것**. pilot은 inspection이 관측한 commit에서 출발해야 하며, 이는 평가기가
  `base_commit == observed_commit`을 요구하는 것과 같은 규칙이다.
- `task_branch`가 default branch가 아닐 것

## Dry run과 apply

dry run이 기본값이다. dry run은 모든 검증과 범위 검사를 수행하고 완전한
machine-readable 계획을 출력하되 **branch를 만들지도, 파일을 쓰지도, commit하지도
않는다.**

`--apply`는 유일한 쓰기 가능 호출이며 다음을 순서대로 수행한다.

1. task branch 생성
2. 사전 선언된 artifact를 `O_EXCL`로 생성(덮어쓰기 없음)
3. 각 파일을 다시 읽어 digest 관측
4. 선언된 경로만 stage하고 commit
5. `result_commit != base_commit` 확인
6. commit 이후 worktree가 clean인지 확인
7. commit이 **정확히** 사전 선언된 경로 집합만 담고 있는지 확인

## 실패와 복원

위 검증 중 하나라도 실패하면 executor는 자신이 만든 것만 되돌린다: commit이
있었다면 base commit으로 reset, 자신이 만든 파일 삭제, 자신이 만든 빈 디렉터리
삭제, 원래 branch로 복귀 후 자신이 만든 task branch 삭제. 복원 완료 여부는
`rollback_completed`에 사실대로 기록하며, 완전히 복원하지 못하면 복구 불가능한
실패로 보고하고 성공을 주장하지 않는다.

## 산출물

- stdout: 실행 보고서(`evidence_scope`, 계획된 쓰기, conflict, 결과 포함).
  apply가 성공하면 `pilot_record`에 완성된 record가 포함된다.
- `--pilot-record-out PATH`: pilot record만 별도 파일로 기록한다. 이 파일이
  `evaluate_target_project_pilot.py --pilot-record`의 입력이 된다.

## Exit status

- `0`: `pilot-planned`(dry run) 또는 `pilot-performed`(완료)
- `2`: `blocked`(남은 쓰기 없음) 또는 `rolled-back`(pre-pilot 상태로 복원됨)
- `1`: 잘못된 입력, identity 실패, 복구 불가능한 실패

## 이 단계가 수행하지 않는 것

- harness 설치(`installation_performed`는 항상 `false`)
- target 저장소에 대한 push, pull request 생성
- 배포, production access, runtime 검증
- 선언된 review·approval 증거의 진위 확인. executor는 그것을 관측할 수 없으므로
  옮길 뿐이며, 승인 자체는 언제나 사람의 몫이다.

pilot이 만든 파일은 언제나 target project가 소유한다.

## 사용법

```bash
python3 scripts/execute_target_project_pilot.py \
  --bootstrap-plan PATH \
  --target-root PATH \
  --pilot-plan PATH \
  --pilot-record-out PATH
```

실제 수행은 `--apply`를 명시적으로 추가할 때만 이뤄진다. 그 다음 단계는 얻어진
record를 평가기에 넣는 것이다.

```bash
python3 scripts/evaluate_target_project_pilot.py \
  --bootstrap-plan PATH \
  --pilot-record PATH
```
