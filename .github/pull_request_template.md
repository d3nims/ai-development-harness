<!--
이 파일은 GitHub Pull Request 본문을 채우는 reporting 구조입니다. 여기 적힌
문구는 실제로 확인한 값으로만 채웁니다. Draft는 Ready 승인이 아닙니다. Ready는
merge 승인이 아닙니다. 외부 검토는 사용자가 직접 시작합니다. CI가 pending,
unavailable, skipped, failed, not configured 상태이면 그 상태를 그대로
적습니다. 성공으로 표현하지 않습니다.
-->

## 작업 목적

<!-- 이 PR이 해결하는 문제와 배경을 적습니다. -->

## 전달 정보

- 전달 모드: `local-commit-only` / `agent-draft-pr`
- 저장소:
- 원격:
- Base 브랜치:
- 이전 Base SHA:
- 작업 브랜치:
- 현재 Head SHA:

## 변경 파일

<!-- 정확한 변경 파일 목록을 적습니다. -->

## 핵심 변경 사항

<!-- 주요 변경 내용을 요약합니다. -->

## 머지 위험도

<!-- core/DELIVERY.md "Merge Risk" 기준으로 적습니다. agent의 판단이며 승인이 아닙니다. -->

- 되돌리기: 쉬움 / 어려움 / 불가 — 근거:
- 번지는 범위: 좁음 / 중간 / 넓음 — 근거:

## 검증 증거

이 저장소는 다섯 개의 독립된 증거 계층을 구분합니다. 한 계층의 결과를 다른
계층의 증거로 표현하지 않습니다.

### 1. Coding-agent local validation (focused)

- 상태: not run / pending / pass / fail
- 근거:

### 2. Coding-agent local validation (broad — `bash scripts/check_harness.sh`)

- 상태: not run / pending / pass / fail
- 근거:

### 3. `git diff --check`

- 상태: not run / pass / fail

### 4. Independent CI validation

- 상태: not run / pending / unavailable / pass / fail / not applicable
- 근거: 실제로 관측한 GitHub Actions 상태를 그대로 적습니다.

### 5. External PR review

- 상태: not applicable — 외부 검토는 사용자가 직접 시작합니다.

### 6. Manual / browser verification

- 상태: not run / pending / pass / fail / not applicable

### 7. Production / runtime verification

- 상태: not applicable / not run / pending / pass / fail

## 보호 자원

<!-- 이 PR이 건드리지 않은 보호 자원을 적습니다. -->

## 무관한 변경 보존

- [ ] 무관한 사용자 변경을 보존했습니다.

## 수행하지 않은 안전 조치

- [ ] Ready 전환
- [ ] reviewer 요청
- [ ] auto-merge
- [ ] merge
- [ ] branch 삭제
- [ ] tag push
- [ ] 배포
- [ ] repository setting 변경

## 남은 위험

<!-- 알려진 한계와 후속 조치가 필요한 부분을 적습니다. -->

## 후속 작업

<!-- 다음 단계로 필요한 작업을 적습니다. -->

---

Draft는 Ready 승인이 아닙니다. Ready는 merge 승인이 아닙니다. 외부 검토는
사용자가 직접 시작합니다. CI가 없거나 대기 중이거나 실패한 상태를 성공으로
표현하지 않습니다.
