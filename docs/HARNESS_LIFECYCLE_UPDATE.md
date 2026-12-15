# Harness Lifecycle Update v1 (Core-only)

이 문서는 설치된 Core-only harness를 **더 새로운 harness 버전으로 교체하는**
lifecycle 단계의 계약을 소유한다. 구현은
[scripts/update_embedded_harness.py](../scripts/update_embedded_harness.py)이며,
그 스크립트는 이 계약의 구현일 뿐 별도의 normative owner가 아니다.

## 이 단계가 repair와 다른 이유

[docs/HARNESS_LIFECYCLE_INSPECTION.md](HARNESS_LIFECYCLE_INSPECTION.md)가 소유하는
repair는 **없는 파일만 새로 만든다.** 실수해도 최악의 결과는 "복구되지 않음"이다.

update는 **이미 존재하는 파일의 내용을 교체한다.** 실수하면 target project가
직접 수정한 내용을 조용히 파괴할 수 있다. 따라서 계약이 repair보다 좁다.

## Refresh-aware planning

최초 설치와 이후 refresh는 기존 path가 있다는 사실의 의미가 다르다. 최초
설치의 planner는 managed path에 이미 파일이 있으면 항상 충돌로 막는다. 이
보호는 유지된다.

이미 설치된 Core-only harness의 명시적 refresh에서는
`inspect_harness_lifecycle.py`가 이전 successful installation/update report의
role·target path·SHA-256을 실제 target bytes와 비교한다. 그 inspection이
`healthy`이고, 이전 report의 정확한 canonical digest를 `--previous-installation-report`
로 planner에 함께 공급할 때만 `plan_core_only_adaptation.py`는 그 **정확한**
기존 artifact를 refresh-managed path로 계획한다. 파일명, `.ai-harness-` prefix,
path membership, 또는 사용자 주장만으로는 ownership을 추론하지 않는다.

따라서 공식 refresh 입력은 다음과 같다.

1. 현재 target을 `inspect_target_project.py`로 read-only inspection 한다.
2. 이전 completed installation/update report를 사용해
   `inspect_harness_lifecycle.py`를 실행한다.
3. `plan_core_only_adaptation.py`에 inspection snapshot, 이전 report, lifecycle
   inspection을 함께 공급한다.
4. 새 bootstrap/Pilot/request chain을 만들고 `update_embedded_harness.py`에
   이전 report를 다시 공급한다.

planner와 updater는 같은 report digest를 재확인한다. lifecycle inspection이
drifted이거나, report/provenance가 없거나 malformed이거나, digest/role/path가
일치하지 않으면 refresh planning은 fail-closed로 중단한다. 누락 artifact는
repair의 영역이며 refresh가 만들지 않는다. healthy target가 이미 요청한 source와
동일하면 updater는 `already-current` no-op을 반환한다. 성공한 update output은
다음 refresh의 retained baseline이므로 최초 설치의 오래된 input chain을 영구
보관할 필요가 없다. Core-only refresh plan의 선택적 `refresh_baseline`은
bootstrap adoption planner도 같은 closed schema로 검증한다. 따라서 최초 설치
plan은 모든 managed path를 create action 또는 conflict로 표현하지만, provenance가
검증된 refresh plan은 이미 소유가 확인된 artifact에 create action을 다시 만들지
않고도 bootstrap/Pilot/request chain으로 이어질 수 있다.

여기서 ownership 예외는 **정확히 같은 `target_path`**에만 적용된다. parent/child,
component-prefix overlap, filename prefix, 같은 directory, 또는 `.ai-harness-`라는
이름 유사성은 ownership 증거가 아니다. 예를 들어 retained `AGENTS.md`는
`AGENTS.md/child`나 `AGENTS.md.backup`을 소유하게 하지 않는다. 그런 overlap은
계속 conflict이며, path migration은 별도 승인된 계약 없이는 수행하지 않는다.

## Refresh-aware pilot evidence

위 "Refresh-aware planning"이 adaptation-plan 계층의 재사용 가능한 증거를
다루는 것과 같은 이유로, Pilot 계층에도 같은 문제가 있다. harness commit만
바뀌고 target의 위험 분류, mutation scope, managed/protected/pilot-write
path, 필요 통제·artifact role·adoption stage·pilot 요구사항이 전혀 바뀌지
않았어도, 6-input chain 전체를 replay하는 `update_embedded_harness.py`는
매번 새 bootstrap/adoption plan에 대한 **새 accepted Pilot evaluation**을
요구한다. 이 evaluation은 정의상 target repository에서 실제 Pilot을 다시
수행(새 branch, 새 commit, 새 사람 승인)해야만 얻을 수 있었다.

구현은
[scripts/attest_target_project_pilot_refresh.py](../scripts/attest_target_project_pilot_refresh.py)이며,
그 스크립트는 이 절의 계약을 구현할 뿐 별도의 normative owner가 아니다.

### 안전 논증

[scripts/evaluate_target_project_pilot.py](../scripts/evaluate_target_project_pilot.py)의
accept/blocked 판정 로직은 bootstrap plan의 `target_project`, `assurance`,
`required_roles`, `protected_resources`, `pilot_write_paths`,
`required_stages`, `pilot_requirements`, `conflicts`와 공급된 pilot record만
읽으며, **`harness_source`는 판정에 전혀 사용하지 않는다.** 따라서 새
bootstrap plan이 `harness_source`와 그것을 참조하는 `source`(digest 객체)
필드를 제외한 모든 필드에서 이전에 **accepted**였던 bootstrap plan과
byte-identical함을 기계적으로 증명할 수 있다면, 같은 evaluator 코드를 그 새
plan과 **같은(재사용된) pilot record**에 대해 다시 실행했을 때 반드시 같은
accepted 결과가 나온다는 것은 가정이 아니라 구성상 보장된 사실이다.

`attest_target_project_pilot_refresh.py`는 이 증명 자체를 수행하고, 증명이
성립할 때만 `evaluate_target_project_pilot.py`의 미수정 하위 함수를 그대로
재호출해 판정을 다시 계산한다. 두 스크립트의 판정 로직은 이 기능을 위해
한 줄도 수정되지 않는다.

### 승인된 입력과 검증

정확히 네 개의 이미 만들어진 문서를 받는다: 이전에 accepted였던
bootstrap/adoption plan, 그 plan에 대한 accepted pilot evaluation, 그
evaluation이 참조하는 pilot record, 그리고 새 harness commit을 pin한 새
bootstrap/adoption plan. `--target-root`나 `--harness-root`는 받지 않는다
— target 파일시스템도 harness checkout도 건드리지 않으며, 이미 만들어진
JSON 문서 네 개만으로 동작한다.

다음을 모두 만족하지 않으면 fail-closed로 거부하고(exit `1`), 우회 플래그는
없다.

- 새 bootstrap plan이 `harness_source`/`source` 이외의 모든 top-level
  field에서 이전 bootstrap plan과 정확히 동일할 것(하나라도 다르면 실제
  Pilot 재실행이 필요하다는 뜻이다),
- `harness_source`가 실제로 바뀌었을 것(no-op 입력은 이 도구의 대상이
  아니다),
- 이전 pilot evaluation이 `install_embedded_harness.validate_pilot_evaluation`을
  통해 재검증했을 때 실제로 `decision: accepted`, `blocked: false`,
  `installer_eligibility: eligible-for-separate-installer-task`일 것(주장을
  믿지 않는다),
- 공급된 pilot record가 그 evaluation이 실제로 참조한 바로 그 record일
  것(digest로 재확인).

성공하면 산출되는 새 pilot evaluation은 `source.bootstrap_adoption_plan_sha256`이
새 bootstrap plan을 가리키고 `source.pilot_record_sha256`은 **그대로 같은**
retained record를 가리키는(새 record를 조작하지 않는) 문서이며,
`evidence_scope.source`는 `carried-forward-bootstrap-equivalence`로
정직하게 표시되어 fresh Pilot의 evaluation과 절대 구별 불가능하지 않다.
이 evaluation은 `install_embedded_harness.py`와 `update_embedded_harness.py`를
**전혀 수정하지 않고도** 그대로 소비된다(schema_version만 함께 bump됨).

### 증명하는 것과 증명하지 않는 것

이 attestation은 bootstrap plan에 보이는 범위 — target의 위험 분류,
mutation scope, managed/protected/pilot-write path, 필요
통제·artifact·stage·pilot 요구사항 — 가 이전 accepted 시점과 정확히
동일함을 증명한다. installer가 `managed_paths` 아래 실제로 렌더링하는
Harness artifact의 byte가 harness commit 사이에 동일한지는 증명하지
**않는다** — Pilot artifact는 애초에 `pilot_write_paths`(target 소유
governance record) 아래 있으며, installer가 렌더링하는 artifact와
구조적으로 무관하기 때문이다. 이는 fresh Pilot의 evaluation도 원래
증명하지 못했던 것과 동일한 한계이며(`evidence_scope`의 네 독립-관측
필드가 fresh Pilot에서도 항상 `false`인 이유와 같다), 이 attestation이
새로 만든 약점이 아니다.

### 적용 범위

이 attestation은 **이미 설치된 target의 refresh에만** 적용된다. 필수
입력으로 이전 accepted evaluation을 요구하므로 최초 설치 경로에는
구조적으로 적용될 수 없다. 또한 이 기능이 도입되기 전에 만들어진
pilot evaluation(schema_version 1)은 새 schema_version(2)을 요구하는
`install_embedded_harness.validate_pilot_evaluation`을 통과하지 못하므로,
이 기능이 배포된 뒤 처음 한 번은 여전히 실제 Pilot을 수행해야 한다 — 그
뒤에 나오는 accepted evaluation부터 이 attestation의 입력으로 쓸 수 있다.
이는 기존 증거의 신뢰 수준을 소급 격상하지 않는다는 의도적 보수적 경계이다.

## 승인된 입력

update는 정확히 일곱 개의 입력을 받는다.

1. `--harness-root`: **새 버전**의 harness checkout
2. `--target-root`: 대상 저장소
3. `--adaptation-plan`, `--bootstrap-plan`, `--pilot-evaluation`,
   `--installation-request`: 새 harness commit을 pin한 승인된 input chain
4. `--installation-report`: **이전에 성공한** installation/update report 또는
   retained evidence를 검증해 생성한 baseline attestation report

앞의 여섯 입력은 실제 installer(`generate_installation`)로 그대로 replay된다.
따라서 새 harness source도 최초 설치와 **완전히 동일한** 검증을 거친다: 네 문서
전체에 대한 real-schema 검증, harness Git identity와 정확한 pinned commit 확인,
그리고 template·readiness 구현·입력 schema 전부에 대한 byte 단위 pinned-commit
검증. 비교 대상이 되는 렌더링 산출물과 digest는 installer가 만든 것을 그대로
쓰며, 이 프로그램이 다시 구현하지 않는다.

installer의 두 단계만 의도적으로 무력화하며, 그 둘뿐이다.

- `verify_target_preconditions`: chain의 `expected_target_base_commit`이 target
  `HEAD`와 같기를 요구한다. 최초 설치에는 맞는 규칙이지만, 이미 설치된 target은
  정의상 그 commit을 지나쳐 있다. 대신 이 프로그램이 자체 identity 검사(origin
  일치, 승인된 non-default task branch)를 수행하고, clean worktree 요구도 직접
  강제한다.
- `evaluate_conflicts`: 이미 존재하는 artifact를 전부 `target-path-conflict`로
  보고한다. update에서는 그것이 정상 상태다. 대신 아래 per-artifact 분류를
  수행하며, 이는 오히려 더 엄격하다 — 각 artifact의 현재 bytes가 **이전 설치
  digest와 정확히 일치할 것**을 추가로 요구하기 때문이다.

`apply_installation`은 계획만 포착하고 즉시 반환하는 함수로 대체되므로,
installer의 어떤 쓰기 경로도 여기서 도달할 수 없다.

## 분류 규칙

각 artifact의 **현재 bytes**를 *이전 설치 digest*와 *새로 계획된 digest* 양쪽과
비교한다.

| 현재 상태 | 분류 | apply 동작 |
| --- | --- | --- |
| 현재 == 새 계획 digest | `already-current` | 아무것도 하지 않음 |
| 현재 == 이전 설치 digest (≠ 새 계획) | `updatable` | 교체 |
| 현재가 둘 중 어느 것과도 다름 | `locally-modified` | **차단** |
| 파일 없음 | `missing` | **차단**(repair의 영역) |
| symlink·hard link·비정규 파일 | `unsafe` | **차단** |
| 새 버전이 추가한 artifact | `added` | **차단**(v1은 제자리 교체만) |
| 새 버전이 더 이상 렌더링하지 않음 | `removed` | **차단**(삭제는 별도 작업) |

**핵심 안전 속성:** 설치 이후 target이 손댄 파일은 어떤 경우에도 덮어쓰지
않는다. 차단 항목이 하나라도 있으면 update 전체가 중단되며 쓰기는 0건이다
(부분 적용이 없다).

## Preview와 apply의 분리

preview가 기본값이다. preview는 모든 검증과 분류를 수행하고 완전한
machine-readable 결과를 출력하되 **파일을 만들지도 바꾸지도 않는다.** dirty
worktree에서도 preview는 동작하며, `target_worktree_clean`으로 상태를 보고한다.

실제 교체는 명시적 `--apply`가 있을 때만 수행되고, 그 시점에 추가 전제조건이
강제된다.

- target-root에 대한 협조적 배타 lock 획득
- `openat2` 커널 능력 probe
- directory-descriptor 기준 `rename` 지원 확인
- **clean worktree** — dirty이면 차단한다. 이는
  [inspection 계약](HARNESS_LIFECYCLE_INSPECTION.md)이 이미 선언한
  "dirty worktree에서는 lifecycle mutation 불가" 규칙과 같다.
- lock 획득 후 **재분류** — preview 시점과 첫 교체 사이에 무엇도 바뀌지
  않았어야 한다.

## 원자적 교체와 복원

각 교체는 같은 디렉터리 안의 staging leaf(`.ai-harness-update-staging-<leaf>`)에
먼저 쓰고 `fsync`한 뒤 `renameat`으로 승인된 leaf 위에 원자적으로 옮긴다. 동시
독자는 항상 이전 파일 전체 또는 새 파일 전체만 관측하며, 부분 기록 상태를 보지
않는다.

모든 파일 조작은 installer의 retained-root `openat2` authority를 그대로 쓴다:
하나의 retained target-root descriptor 아래로 묶이며 symlink, magic-link, escape
resolution은 커널이 거부한다. staging leaf도 동일한 경로로 생성되므로 target
root 밖으로 나갈 수 없다.

교체 **직전의 bytes는 메모리에 보관**된다. 교체 후 digest 검증, readiness 검증,
변경 경로 집합 검증 중 하나라도 실패하면 보관된 원본 bytes를 같은 원자적 방식으로
되돌린다. 복원 완료 여부는 `rollback_completed`에 사실대로 기록하며, 복원이 완전히
끝나지 못하면 복구 불가능한 실패로 보고하고 알려진 경로를 넘어서는 destructive
cleanup은 하지 않는다. 어떤 경우에도 성공을 주장하지 않는다.

## 교체 후 검증

1. 교체된 모든 artifact가 계획된 digest와 정확히 일치하는지
2. 기존 readiness 구현(새 harness의 pinned bytes)을 실행한 결과가 `READY`인지
3. 선택된 각 agent의 `*_ready`가 `true`이고, 선택되지 않은 agent가 준비된 것처럼
   보고되지 않는지
4. 변경된 target 경로가 교체 대상 집합과 정확히 같은지

위 검증은 이미 독립적 재확인이다(재확인도 같은 원자적 경로를 통해 수행).
같은 agent 세션이 같은 harness commit·같은 입력 체인·수정되지 않은
`update_embedded_harness.py` 코드로 이미 완료된 결과를 별도 fresh
worktree에 다시 clone해 재비교하는 것은 새로운 증거를 만들지 않는다 —
자세한 근거는
[EMBEDDED_HARNESS_INSTALLER.md](EMBEDDED_HARNESS_INSTALLER.md)의
"별도 exact-byte 재비교가 새로운 증거를 주지 않는 경우" 절과 동일하다.

### 최소 유용 installed-layout smoke 체크리스트

위 4개 자동 검증은 digest·readiness·agent-ready 플래그·경로 집합만
확인하며, target이 [core/OBSERVABILITY.md](../core/OBSERVABILITY.md)의
`local-summary` observability를 켠 경우 renamed installed recorder/
evaluator가 실제로 서로를 찾아 정상 동작하는지는 이 자동 검증의 범위
밖이다(update는 두 스크립트를 실행해보지 않는다). refresh 뒤 이 범위를
넘어서서 추가로 유용한 최소 smoke는 다음 네 가지뿐이며, 일반적인 refresh
에서는 이 이상으로 넓힐 필요가 없다.

1. 설치된 readiness checker(`.ai-harness-check_target_agent_readiness.py`)를
   installed target-root에 대해 직접 실행해 `READY`가 나오는지
2. installed 문서의 `$schema` 참조가 source-tree 경로가 아니라 실제
   sibling installed 경로로 해석되는지
3. observability가 켜져 있다면, installed recorder
   (`.ai-harness-record_task_run.py`)가 실제로 record 하나를 성공적으로
   쓰고, installed evaluator(`.ai-harness-evaluate_task_runs.py`)가 그
   record를 실제로 읽어 집계하는지 — renamed flat 배치에서 두 스크립트의
   상호 참조가 깨지지 않았는지 확인하는 것이 이 항목의 유일한 목적이다
4. 설치된 artifact 개수와 경로가 계획된 집합과 정확히 같은지(update
   자신의 4번 자동 검증과 같은 결과를 관측한다면 별도로 반복하지 않는다)

이 네 가지를 넘어서는 추가 시나리오, 더 넓은 fuzz, 성능 측정 등은
source-tree와 installed layout 사이의 정합성 검증이라는 이 단계의
목적에 비해 과합니다 — Generic Harness 소스 자체가 이번 refresh에서
구조적으로 크게 바뀌지 않았다면, 이 네 가지만으로 source-tree 동작과
installed 동작 사이의 불일치를 충분히 잡아낼 수 있습니다.

## Report 보관 의무

update 출력은 **그 시점의 새로운 설치 기록**이다. 다음 회차 update는 직전 update의
출력을 `--installation-report`로 받아야 한다. 낡은 installation report를 계속
재사용하면, 이미 정상적으로 교체된 파일이 `locally-modified`로 분류되어 update가
차단된다.

또한 `.ai-harness-adaptation.json`, `.ai-harness-provenance.json`,
`.ai-harness-installation.json` 세 record는 input chain 문서의 digest를 담고
있다. target이 commit을 만들어 `expected_target_base_commit`이 바뀌면 chain 문서가
바뀌고, 따라서 이 세 record도 `updatable`로 분류된다. harness 자체가 그대로여도
이 세 파일은 갱신 대상이 될 수 있으며, 이는 기록이 현재 chain을 정확히 반영하기
위한 정상 동작이다.

installer stdout를 과거에 보관하지 않은 legacy Core-only target은
`attest_embedded_harness_baseline.py`로 별도 `embedded-harness-baseline-attestation`
을 만들 수 있다. 이는 historical install report를 위조하지 않으며, retained
record/provenance, selected agent에서 유도한 exact artifact mapping(Claude+Codex는
19개, 단일 agent는 18개), current SHA-256 bytes, target identity와
historical Harness commit을 모두 확인한 경우만 refresh baseline이 된다.

## Exit status

- `0`: `already-current`(할 일 없음), `update-planned`(preview), `updated`(완료)
- `2`: `blocked`(남은 쓰기 없음), `rolled-back`(이전 내용으로 복원됨)
- `1`: 잘못된 입력, identity 실패, 복구 불가능한 실패

유효하지 않은 입력은 성공 형태의 결과를 출력하지 않는다. 복원을 완료하지 못한
경우에만 예외적으로 사실대로 기록된 `rolled-back` 결과를 출력하면서 exit status는
`1`로 유지한다.

## 이 단계가 수행하지 않는 것

- 없는 파일 생성(repair의 영역)
- artifact 추가·삭제
- profile 설치, migration, uninstall
- target 저장소에 대한 commit, push, pull request 생성
- 배포, Ready 전환, merge, runtime operation

설치된 파일은 언제나 target project가 소유한다. generic harness의 갱신은 target을
자동으로 다시 쓰지 않으며, 이 프로그램은 사용자가 명시적으로 `--apply`를 실행할
때만 동작한다.

## 사용법

```bash
python3 scripts/update_embedded_harness.py \
  --harness-root PATH \
  --target-root PATH \
  --adaptation-plan PATH \
  --bootstrap-plan PATH \
  --pilot-evaluation PATH \
  --installation-request PATH \
  --installation-report PATH
```

실제 교체는 `--apply`를 명시적으로 추가할 때만 수행된다.
