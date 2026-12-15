# Harness Lifecycle Uninstall v1 (Core-only)

이 문서는 이미 설치된 Core-only harness를 **이전에 성공한 설치/갱신
report를 근거로 target에서 제거하는** lifecycle 단계의 계약을 소유한다.
구현은
[scripts/uninstall_embedded_harness.py](../scripts/uninstall_embedded_harness.py)이며,
그 스크립트는 이 계약의 구현일 뿐 별도의 normative owner가 아니다.

## 이 단계가 install/update/repair와 다른 이유

이 저장소의 다른 모든 lifecycle 단계는 오직 파일을 **만들거나 교체**할
뿐이다.

- [install_embedded_harness.py](../scripts/install_embedded_harness.py)의
  rollback은 **같은 호출이 방금 만든 파일**만 지운다(생성 시점에 캡처한
  in-process fd·inode identity로 재확인).
- [update_embedded_harness.py](../scripts/update_embedded_harness.py)의
  유일한 `unlink`는 자기 자신의 staging leaf 정리일 뿐이다. 승인된
  artifact 자체는 `renameat`으로 제자리 교체될 뿐 절대 삭제되지 않는다.
- [repair_embedded_harness.py](../scripts/repair_embedded_harness.py)는
  없는 artifact만 새로 만들며, 이미 있는 artifact는 절대 건드리지 않는다.

이 셋 중 어느 것도 **이전에 이미 완료된 설치/갱신의 artifact를 의도적으로
삭제**하지 않는다. uninstall은 이 저장소에서 그런 삭제를 수행하는 첫
번째이자 유일한 lifecycle 단계이며, 그래서 계약이 네 단계 중 가장
방어적이다.

- artifact는 **현재 bytes가 공급된 report가 기록한 digest와 정확히
  일치할 때만** 제거된다 — 즉 설치 이후 target이 손대지 않았을 때만.
- 현재 bytes가 그 digest와 다르면 target 소유의 local 수정으로 간주해
  **전체 uninstall을 차단**한다(부분 제거 없음, update와 같은
  all-or-nothing 철학).
- 이미 없는 artifact는 차단하지 않는다 — 목표 상태(제거됨)에 이미
  도달했을 뿐이므로, 이를 오류로 취급하면 이미 안전한 최종 상태를
  실패처럼 보이게 만든다. 이는 update의 "missing → 차단" 규칙과
  의도적으로 다르다(update에서는 missing이 repair의 영역이라 차단하지만,
  uninstall에서 missing은 이미 이 단계의 목표 자체다).
- symlink, hard link, 그 밖의 비정규 파일은 update/repair와 동일하게
  차단한다.
- preview가 기본값이며 절대 쓰지 않는다. 제거는 명시적 `--apply`에서만
  일어난다.

install/update/repair와 달리 `--harness-root`도, 승인된 4-document
chain(replay)도 필요하지 않다 — uninstall은 새 harness byte를 렌더링하거나
검증하지 않으므로 harness source 자체가 무관하다. 유일한 입력은 target과,
실제로 무엇이 설치돼 있는지 기록한 report 하나뿐이다.

## 승인된 입력

uninstall은 정확히 두 개의 입력을 받는다.

1. `--target-root`: 대상 저장소
2. `--installation-report`: **이전에 성공한** installation/update report
   또는 retained evidence를 검증해 생성한 baseline attestation report

이전 report가 기록한 각 artifact의 `role`/`target_path`/`sha256`이 이
단계가 신뢰하는 유일한 근거다. report가 실제로 완료된 쓰기(`writes_completed:
true`)를 기록하지 않았다면(dry-run, blocked, rolled-back) 거부한다.

## 대상 identity

`--target-root`가 실제 Git repository이고, origin이 report의
`target_project.repository`와 같고, 현재 branch가 report의
`target_task_branch`와 정확히 같고, default branch가 아니며, detached
HEAD가 아님을 확인한다. update와 달리 별도로 replay된 chain과 교차
검증할 대상이 없으므로, 이 확인은 공급된 report 하나만을 기준으로
한다.

## 분류 규칙

각 artifact의 **현재 bytes**를 report가 기록한 *설치 당시 digest* 하나와만
비교한다.

| 현재 상태 | 분류 | apply 동작 |
| --- | --- | --- |
| 현재 == 설치 당시 digest | `removable` | 제거 |
| 파일 없음 | `already-absent` | 아무것도 하지 않음(차단하지 않음) |
| 현재가 설치 당시 digest와 다름 | `locally-modified` | **차단** |
| symlink·hard link·비정규 파일 | `unsafe` | **차단** |

**핵심 안전 속성:** 설치 이후 target이 손댄 파일은 어떤 경우에도 제거하지
않는다. 차단 항목이 하나라도 있으면 uninstall 전체가 중단되며 제거는
0건이다(부분 적용이 없다).

## Preview와 apply의 분리

preview가 기본값이다. preview는 모든 검증과 분류를 수행하고 완전한
machine-readable 결과를 출력하되 **파일을 지우지 않는다.** dirty
worktree에서도 preview는 동작하며, `target_worktree_clean`으로 상태를
보고한다.

실제 제거는 명시적 `--apply`가 있을 때만 수행되고, 그 시점에 추가
전제조건이 강제된다.

- target-root에 대한 협조적 배타 lock 획득
- `openat2` 커널 능력 probe
- **clean worktree** — dirty이면 차단한다. 이는
  [inspection 계약](HARNESS_LIFECYCLE_INSPECTION.md)과
  [update 계약](HARNESS_LIFECYCLE_UPDATE.md)이 이미 선언한 "dirty
  worktree에서는 lifecycle mutation 불가" 규칙과 같다.
- lock 획득 후 **재분류** — preview 시점과 첫 제거 사이에 무엇도 바뀌지
  않았어야 한다.

## 제거와 복원

update의 `renameat` 원자적 교체와 달리, 삭제에는 여러 파일을 한 번에
묶는 단일 syscall 원자성이 없다. 그래서 이 단계는 대신 다음을 보장한다.

1. 제거 **직전에** 해당 artifact의 전체 bytes를 retained root를 통해
   다시 읽고, digest가 report의 기록과 여전히 일치하는지 재확인한다.
2. `openat2`로 열린 같은 retained root descriptor 아래에서
   `os.unlink`한다.
3. 같은 이름이 더 이상 열리지 않는지(`FileNotFoundError`) 확인한다.
4. 이 run에서 제거한 모든 artifact의 bytes를 메모리에 순서대로 보관한다.

이후 단계(경로 집합 최종 검증 등)에서 실패가 발생하면, 이 run에서 제거한
모든 artifact를 **역순**으로, installer의 `_write_new_file`/
`_verify_retained_artifact`(생성 시 사용하는 것과 같은 create-and-verify
primitive)로 그대로 다시 만든다 — update의 `_restore_previous_content`가
"old bytes로 교체"인 것의 대칭으로, uninstall의 rollback은 "지운 것을
다시 씀"이다.

**명시적 잔여 위험 고지:** 삭제는 update의 rename 기반 교체와 달리 여러
파일에 걸친 all-or-nothing 원자성이 없다 — 한 artifact의 unlink와 그
artifact를 복원하는 재생성 사이에 프로세스가 강제 종료되면, 그 artifact는
이 run의 rollback이나 사용자의 수동 git 복원 전까지 없는 상태로 남을 수
있다. 이는 숨기지 않고 명시한다 — 이 저장소의 기존 truthful-incomplete-rollback
관행(`UpdateRollbackError`)과 같은 정직성 기준을 따른다.

## 제거 후 검증

성공을 보고하기 전, `observed_changed_paths_from_retained_root`가 이 run이
실제로 제거한 artifact 경로 집합과 **정확히** 같은지 확인한다 — 계획에
없는 어떤 경로도 건드리지 않았음을 증명하는 마지막 안전망이다.

## Exit status

- `0`: `already-uninstalled`(할 일 없음), `uninstall-planned`(preview),
  `uninstalled`(완료)
- `2`: `blocked`(남은 제거 없음), `rolled-back`(제거한 artifact를 전부
  복원함)
- `1`: 잘못된 입력, identity 실패, 복구 불가능한 실패

유효하지 않은 입력은 성공 형태의 결과를 출력하지 않는다. 복원을 완료하지
못한 경우에만 예외적으로 사실대로 기록된 `rolled-back` 결과를 출력하면서
exit status는 `1`로 유지한다.

## 이 단계가 수행하지 않는 것

- 새 harness byte를 렌더링하거나 검증하지 않는다(`--harness-root` 없음)
- profile 설치, migration, synchronization을 수행하지 않는다
- target 저장소에 대한 commit, push, pull request 생성을 수행하지 않는다
- `.git` 자체나 이 단계가 소유하지 않는 다른 어떤 파일도 건드리지 않는다
- 부분 제거를 허용하지 않는다(all-or-nothing)
- 배포, Ready 전환, merge, runtime operation을 수행하지 않는다

제거되는 파일은 원래 target project가 소유하던 것이며, uninstall은
target project가 명시적으로 `--apply`를 실행할 때만 동작한다.

## 사용법

```bash
python3 scripts/uninstall_embedded_harness.py \
  --target-root PATH \
  --installation-report PATH
```

실제 제거는 `--apply`를 명시적으로 추가할 때만 수행된다.
