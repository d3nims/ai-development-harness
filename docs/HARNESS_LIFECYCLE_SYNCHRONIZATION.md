# Harness Lifecycle Synchronization v1

이 문서는 설치된 Core-only harness를 **현재 artifact 집합까지 따라잡히는**
lifecycle 단계의 계약을 소유한다. 구현은
[scripts/synchronize_embedded_harness.py](../scripts/synchronize_embedded_harness.py)이며,
그 스크립트는 이 계약의 구현일 뿐 별도의 normative owner가 아니다.

## 이 단계가 필요한 이유

Embedded Harness가 설치하는 artifact 집합은 고정돼 있지 않았다. 실제
Git 이력에서 13개 → 15개 → 19개로 두 번 늘었다(observability/evaluation
기반 추가, context-efficiency/workflow-routing 추가). 오래전에 설치된
target은 지금 harness 버전보다 적은 artifact를 갖고 있다.

그런 target을 최신으로 올리려면 두 가지가 동시에 필요하다: **이미 있는
artifact의 내용 교체**와 **그 target 설치 당시에는 없던 새 artifact
생성**. 그런데 기존 두 단계는 서로 이 조합을 막는다.

- [HARNESS_LIFECYCLE_UPDATE.md](HARNESS_LIFECYCLE_UPDATE.md)의 update는
  이미 존재하는 artifact만 교체한다. 새 버전이 추가한 artifact는 `added`로
  분류되어 전체 update를 차단한다(v1은 제자리 교체만).
- [HARNESS_LIFECYCLE_INSPECTION.md](HARNESS_LIFECYCLE_INSPECTION.md)가
  소유하는 repair는 없는 artifact만 새로 만든다. 이미 있는 artifact의
  내용이 이전 설치 digest와 다르면(즉 harness 버전이 올라가 렌더 내용이
  바뀌었으면) `repair-artifact-drift` conflict로 전체 repair를 차단한다.

installation record 세 개(`.ai-harness-adaptation.json`,
`.ai-harness-provenance.json`, `.ai-harness-installation.json`)는 승인
문서 체인의 digest를 담고 있어 harness 버전이 바뀌면 사실상 항상
같이 바뀐다. 따라서 "새 artifact가 생겼는데 기존 artifact 내용도 바뀐"
상태는 예외가 아니라 artifact 집합이 늘어난 모든 refresh의 기본값이다.
어느 순서로 update와 repair를 돌려도 이 상태는 통과하지 못한다.

**synchronization은 이 둘을 하나의 all-or-nothing 작업으로 합친다.**
새 명령을 여섯 번째로 추가하는 것이 아니라, update의 replace 능력과
repair의 create 능력을 같은 거래 안에서 함께 쓸 수 있게 한다.

## 이 단계가 하지 않는 것

synchronization이 두 단계를 합친다고 해서 두 단계가 지금까지 지켜온
보호를 약화하지 않는다. 다음은 v1에서 여전히 전부 차단이다.

- **target이 직접 고친 artifact**(`locally-modified`): 설치 이후 내용이
  이전 설치 digest와도 새로 계획된 digest와도 다르면, 손대지 않고 전체
  작업을 차단한다. 이것이 이 harness 전체에서 가장 오래된 불변식이며
  synchronization도 예외가 아니다.
- **artifact 삭제**(`removed`): 새 harness 버전이 더 이상 렌더링하지
  않는 artifact가 있어도 삭제하지 않는다. 삭제는 되돌릴 수 없는 조작이라
  이 단계의 범위가 아니며, 필요하면 별도 승인된 계약으로 다룬다.
- **이미 알려진 artifact가 없어진 상태**(`missing`): 이전 설치 baseline에
  있던 artifact가 지금 없으면, 그건 사고로 지워졌거나 의도적으로 지워진
  것일 수 있어 synchronization이 추측하지 않는다. 이 경우는 여전히
  [HARNESS_LIFECYCLE_INSPECTION.md](HARNESS_LIFECYCLE_INSPECTION.md)의
  repair 영역이며, synchronization을 돌리기 전에 먼저 처리한다.
- **symlink·hard link·비정규 파일**(`unsafe`): 차단.
- 자동 실행. 승인, git commit/push/PR, 배포, Ready/merge 전환.

## Refresh-aware planning과의 관계

이 단계가 다루는 "artifact 집합이 늘어난" 경우는 승인 체인의 첫 단계인
adaptation planning에서도 명시적으로 허용되어야 한다.
`plan_core_only_adaptation.py`는 기본적으로 refresh를 **retained set와
정확히 같을 것**으로 요구하며, 그 기본값은 바뀌지 않았다 — update처럼
집합이 늘지 않는 refresh는 예전과 완전히 동일하게 동작한다.

집합이 늘어나는 경우에는 그 플래너에 `--permit-artifact-set-growth`를
명시해야 한다. 이 옵션은 한 방향으로만 완화한다.

- retained role/target_path 쌍은 이 harness 버전이 **여전히 렌더링하는
  것의 부분집합**이어야 한다. 렌더링하지 않는 쌍(이름이 바뀐 artifact,
  삭제된 artifact, 위조된 항목)은 계속 거부된다.
- retained 경로를 하나라도 빠뜨리면 conflict다. 빼는 것은 removal이고,
  어떤 승인된 계약도 removal을 수행하지 않는다.
- 새 경로는 소유권을 얻는 것이 아니라 **평범한 create 계획**이 될 뿐이다.
  그 경로를 이미 무언가 점유하고 있으면 여느 unmanaged overlap과 똑같이
  conflict가 된다.

늘어난 경로는 계획 문서의 `refresh_baseline.added_target_paths`에
**명시적으로 선언**된다. synchronization은 그 선언을 세 가지로 대조한다:
retained가 managed에 모두 남아있는지, 선언된 추가분이 managed에서 retained를
뺀 것과 정확히 같은지, 그리고 선언된 추가분이 이번 replay가 retained set
너머로 렌더링하는 경로와 **정확히 같은지**. 마지막 대조가 부분집합이 아니라
일치여야 하는 이유는, replay가 렌더링하는 "retained에 없는 경로"의 집합이
곧 `added`로 분류되어 실제로 생성될 집합이기 때문이다. 부분집합이면 계획
문서가 새 artifact 하나를 managed scope와 선언 양쪽에서 그냥 빼버려도
통과하고, replay는 그것을 여전히 렌더링하며 `--apply`는 승인된 범위 밖에
파일을 만들게 된다. 따라서 "계획 문서가 그렇다고 주장해서" 관리 범위가
넓어지는 일도, "계획 문서가 침묵해서" 범위 밖에 파일이 생기는 일도 없다.

여기에 더해, refresh baseline 유무와 무관하게 **이번 replay가 렌더링하는
모든 경로는 계획 문서의 managed scope 안에 있어야 한다**. 승인 체인 replay는
installer의 `evaluate_conflicts`를 통째로 비활성화하는데(이미 설치된 파일을
conflict로 보고하는 것이 refresh에서는 정상 상태이기 때문이다), 그 과정에서
`target-path-outside-managed-scope` 검사도 함께 버려진다. update는 아무것도
생성하지 않으므로 이 손실이 드러나지 않지만 synchronization은 생성하므로,
그 한 가지 검사만 이 단계에서 되살린다.

update는 이 선언을 만나면 거부한다. artifact를 새로 만드는 것은
update의 계약이 아니라 이 문서의 계약이기 때문이다.

## 분류 규칙

각 artifact의 **현재 bytes**를 *이전 설치 digest*(있다면)와 *새로 계획된
digest*(있다면) 양쪽과 비교한다. 이 표는
[HARNESS_LIFECYCLE_UPDATE.md](HARNESS_LIFECYCLE_UPDATE.md)의 분류
표와 동일한 일곱 상태를 쓰되, `added`의 처리만 다르다 — update에서는
차단이지만 synchronization에서는 생성이다.

| 현재 상태 | 분류 | synchronization 동작 |
| --- | --- | --- |
| 현재 == 새 계획 digest | `already-current` | 아무것도 하지 않음 |
| 현재 == 이전 설치 digest (≠ 새 계획) | `updatable` | 교체 |
| 이전 설치 baseline에 없고 새 계획에만 있고, 경로가 비어있음 | `added` | **생성** (v1과 다른 유일한 지점) |
| 이전 설치 baseline에 없고 새 계획에만 있는데, 경로에 이미 뭔가 있음 | `added-path-occupied` | **차단** |
| 현재가 이전 설치 digest·새 계획 digest 둘 다와 다름 | `locally-modified` | **차단** |
| 이전 설치 baseline에 있는데 파일 없음 | `missing` | **차단**(repair의 영역) |
| symlink·hard link·비정규 파일 | `unsafe` | **차단** |
| 새 버전이 더 이상 렌더링하지 않음 | `removed` | **차단**(삭제는 별도 작업) |

`added`는 경로가 실제로 비어있는지 확인한 뒤에만 성립한다. baseline이
소유한 적 없는 artifact가 우연히 그 경로를 이미 점유하고 있다면(예:
target이 직접 만든 파일과의 충돌), 그건 생성 대상이 아니라 여느 unmanaged
overlap과 같은 conflict다 — `--apply` 시점에 `O_CREAT|O_EXCL` 실패로 뒤늦게
드러나지 않고 preview 단계에서부터 차단으로 보인다.

`locally-modified`·`missing`·`unsafe`·`removed`·`added-path-occupied` 중
하나라도 있으면 synchronization 전체가 중단되며 쓰기는 0건이다(부분 적용
없음). 이는 update의 기존 안전 속성과 동일하다.

## 승인된 입력

synchronization은 update와 정확히 같은 일곱 개의 입력을 받는다.

1. `--harness-root`: **새 버전**의 harness checkout
2. `--target-root`: 대상 저장소
3. `--adaptation-plan`, `--bootstrap-plan`, `--pilot-evaluation`,
   `--installation-request`: 새 harness commit을 pin한 승인된 input chain
4. `--installation-report`: **이전에 성공한** installation, update, 또는
   synchronization report

네 번째 입력을 생략하면
[HARNESS_LIFECYCLE_INSPECTION.md](HARNESS_LIFECYCLE_INSPECTION.md)가
이미 쓰는 것과 같은 방식으로, target이 보관한
`.ai-harness-installation.json`의 durable baseline을 대신 읽는다. 이는
새로 만드는 계약이므로 legacy 호환을 신경 쓸 필요가 없고, 처음부터
stdout report 보관 의무를 없앤다. 이 경로를 쓸 때 installation record
자신은 `self_asserted`로 표시되며(어떤 파일도 자기 해시를 담을 수
없으므로), `locally-modified`로 잘못 통과시키지 않도록 해당 record는
항상 `updatable` 후보로만 취급한다.

update와 마찬가지로 앞의 여섯 입력은 `install_embedded_harness.py`의
`generate_installation`으로 그대로 replay되어 새 harness source가 최초
설치와 완전히 동일한 검증(real-schema, harness Git identity, pinned
commit byte 단위 검증)을 거친다. `verify_target_preconditions`와
`evaluate_conflicts`만 update와 동일한 방식으로 무력화된다 — 이미 설치된
target은 정의상 `expected_target_base_commit`을 지나쳐 있고, 이미 존재하는
artifact를 전부 conflict로 보는 것도 synchronization에서는 정상 상태이기
때문이다. 대신 위 분류 규칙이 그 자리를 대신하며, `added`를 허용한다는
점에서 update보다 관대하지만 다른 모든 분류에서는 동일하게 엄격하다.

## Preview와 apply의 분리

preview가 기본값이며 파일을 만들지도 바꾸지도 않는다. 모든 검증과 분류를
수행하고 완전한 machine-readable 결과를 출력한다.

실제 쓰기는 명시적 `--apply`가 있을 때만 수행되고, update와 동일한
전제조건이 강제된다: target-root에 대한 협조적 배타 lock, `openat2` 능력
probe, **clean worktree**, lock 획득 후 재분류.

## 원자적 쓰기와 복원

update의 `updatable` artifact는 같은 디렉터리의 staging leaf에 먼저 쓰고
`fsync`한 뒤 `renameat`으로 원자적으로 교체한다. `added` artifact는 repair가
쓰는 것과 같은 방식으로 `openat2`의
`O_CREAT | O_EXCL | O_RDWR | O_CLOEXEC | O_NOFOLLOW`로 생성한다. 교체와
생성 모두 같은 target-root lock 아래, 같은 write set에 포함되어 all-or-nothing
으로 적용된다 — 교체 일부와 생성 일부만 성공한 상태는 존재하지 않는다.

교체 대상 artifact의 직전 bytes는 메모리에 보관된다. 교체 후 digest
검증, readiness 검증, 변경 경로 집합 검증 중 하나라도 실패하면, 교체된
artifact는 보관된 원본으로 되돌리고 새로 생성된 artifact는 삭제해
synchronization 이전 상태로 복원한다. 복원이 완전히 끝나지 못하면
`rollback_completed: false`로 사실대로 보고하고 그 이상의 destructive
cleanup은 하지 않는다.

## 교체 후 검증

update와 동일하다.

1. 교체·생성된 모든 artifact가 계획된 digest와 정확히 일치하는지
2. 새 harness의 pinned readiness 구현을 target에 실행한 결과가 `READY`인지
3. 선택된 각 agent의 `*_ready`가 `true`인지
4. 변경된 target 경로가 (`updatable` ∪ `added`) 집합과 정확히 같은지

## Exit status

- `0`: `already-current`(할 일 없음), `synchronization-planned`(preview),
  `synchronized`(완료)
- `2`: `blocked`(남은 쓰기 없음), `rolled-back`(이전 내용으로 복원됨)
- `1`: 잘못된 입력, identity 실패, 복구 불가능한 실패

## 사용법

```bash
python3 scripts/synchronize_embedded_harness.py \
  --harness-root PATH \
  --target-root PATH \
  --adaptation-plan PATH \
  --bootstrap-plan PATH \
  --pilot-evaluation PATH \
  --installation-request PATH \
  [--installation-report PATH]
```

실제 쓰기는 `--apply`를 명시적으로 추가할 때만 수행된다.
