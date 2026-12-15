# Harness Lifecycle Inspection v1

이 문서는 설치된 harness의 첫 lifecycle 기능인 read-only inspection 계약을
소유한다. 입력 baseline은 대상 Git repository와 다음 중 하나의 **성공적으로
완료된** report다.

- 최초 설치 baseline: 성공한 Core-only installation report(제거된 Profile 시스템의
  이전 Python Profile installation report도 호환을 위해 그대로 읽는다)
- 후속 Core-only refresh baseline: 성공한 authoritative
  `embedded-harness-update` report
- legacy Core-only recovery baseline: `attest_embedded_harness_baseline.py`가
  retained installation evidence로 생성한 `embedded-harness-baseline-attestation`
- target이 스스로 들고 있는 durable baseline: `--installation-report`를 생략하면
  `.ai-harness-installation.json`의 `lifecycle_baseline`을 입력으로 쓴다(아래
  "Retained baseline" 참고)

update report는 최초 설치 report를 대체하는 provenance baseline이다. 따라서
처음 설치한 Harness가 A이고 A에서 B로 Core-only update를 성공적으로 완료했다면,
B의 update report가 B에서 C로 가는 다음 inspection의 입력이다. 이미 오래된 A의
installation report를 계속 신뢰하거나, report 없이 update를 시작해서는 안 된다.

inspection은 report에 기록된 target origin과 현재 origin을 비교하고, 각 managed
artifact의 존재·regular-file 상태·SHA-256 digest를 확인한다. parent directory가
없거나 symlink·일반 파일이면 밖으로 따라가지 않고 drift로 기록한다. 대상 worktree가
dirty이면 이후 lifecycle mutation이 불가하다는 상태도 함께 기록한다.

## Inspection baseline contract

모든 baseline은 target identity(`target_project.repository`)와 현재 target
origin이 정확히 일치해야 한다. artifact 목록은 비어 있지 않아야 하며, 각 artifact의
`role`, repository-relative `target_path`, SHA-256 digest가 유효하고 경로가 중복되지
않아야 한다. inspection은 이 목록을 기준으로 실제 regular file과 digest를
확인한다.

`embedded-harness-update` baseline은 위 공통 조건 외에도 다음을 모두 만족해야 한다.

- `result`가 정확히 `updated`이고 `writes_completed`가 `true`여야 한다.
- `from_harness_source`와 `to_harness_source`가 각각 정확한
  `repository`·`version`·40자리 lowercase Git `commit` provenance를 가져야 한다.
- `planned_artifacts`가 update가 실제로 신뢰하는 artifact 역할·`target_path`·SHA-256
  identity를 완전하게 기록해야 한다.

형식이 잘못되었거나, artifact/provenance가 불완전하거나, write가 실패·rollback·preview로
끝났거나, target identity·경로·digest·source provenance가 일치하지 않는 report는
inspection baseline이 될 수 없다. 이 경우 inspection은 추측하거나 이전 report로
fallback하지 않고 exit `1`로 fail-closed 한다.

## Legacy baseline attestation

과거 설치가 installer stdout report를 보관하지 않았더라도, attester는 이를
과거 installation report였다고 주장하지 않는다. 대신 retained
`.ai-harness-installation.json`, `.ai-harness-provenance.json`,
`.ai-harness-adaptation.json`과 실제 target bytes를 독립 검증한
`embedded-harness-baseline-attestation`을 만든다. 이 attestation은 target origin,
Core-only scope와 selected agents, historical Harness repository/version/commit,
selected agent에서 정확히 유도한 role/`target_path` 집합(Claude+Codex는 19개,
단일 supported agent는 18개), 중복 없음, regular non-symlink single-link
file 및 SHA-256 일치를 모두 요구한다. historical commit이 harness checkout에서
검증되지 않거나, record/provenance가 불일치하거나, drift가 있으면 report를 만들지
않고 fail-closed 한다. filename prefix나 overlap은 ownership 증거가 아니다.

새 설치와 성공한 update는 기존 artifact 집합(Claude+Codex는 19개, 단일 agent는
18개) 중
`.ai-harness-installation.json`에 durable lifecycle evidence를 보관한다. 별도의
20번째 artifact를 만들지 않으며, failed/blocked/rolled-back operation은 baseline을
publish하지 않는다.

결과는 `healthy` 또는 `drifted`이며, drift일 때는 파일을 수정하지 않는
`require-separate-approved-repair-task` 계획만 출력한다. 이 도구는 update,
migration, uninstall, target Git commit/push/PR, deployment, runtime operation을
수행하지 않는다.

```bash
python3 scripts/inspect_harness_lifecycle.py \
  --target-root PATH \
  --installation-report PATH
```

`--installation-report`를 생략하면 target 자신이 보관한 baseline으로 동작한다.

```bash
python3 scripts/inspect_harness_lifecycle.py --target-root PATH
```

## Retained baseline

성공한 설치와 update는 `.ai-harness-installation.json` 안에 durable lifecycle
evidence를 남긴다. 그 evidence를 아무도 읽지 않으면 보관은 의미가 없으므로,
`--installation-report`가 없을 때 inspection은 이 retained baseline을 입력으로
쓴다. 이 경로는 보관해 둔 stdout report도, 과거 harness checkout도 요구하지
않는다.

**두 baseline은 강도가 다르며 이 프로그램은 그 차이를 감추지 않는다.** 공급된
report는 target 밖에서 작성되었으므로 installation record 자신의 digest까지
기록할 수 있다. retained baseline은 바로 그 record 안에 들어 있고 어떤 파일도
자기 자신의 해시를 담을 수 없으므로, 이 경로에서는 record 한 개가 검증되지 않은
채 남는다.

따라서 inspection 결과는 어느 baseline을 썼는지와 무엇이 검증되지 않았는지를
명시한다.

- `baseline_source`: `supplied-report` 또는 `retained-installation-record`
- `self_asserted_artifacts`: retained 경로에서 `.ai-harness-installation.json`,
  공급된 report 경로에서는 빈 배열

`lifecycle_baseline`이 없는 오래된 record, installation record가 아닌 문서,
symlink로 대체된 record, `installed`가 아닌 결과를 주장하는 baseline은 모두
fail-closed로 거부된다. 더 강한 증거가 필요하면 공급된 report나
`embedded-harness-baseline-attestation`을 쓴다.

exit `0`은 healthy, `2`는 drifted, `1`은 invalid input 또는 identity failure다.
Core-only missing artifact는 동일한 승인 input chain을 replay하는
`repair_embedded_harness.py`에서만 복구할 수 있다. drift, symlink, hard link는
덮어쓰지 않는다. Core-only update는 별도 update 계약이 소유한다. Python
Profile repair와 Core-only→Python migration은 Profile 시스템과 함께
제거되었다([HARNESS_LIFECYCLE_MIGRATION.md](HARNESS_LIFECYCLE_MIGRATION.md)).
uninstall은 [HARNESS_LIFECYCLE_UNINSTALL.md](HARNESS_LIFECYCLE_UNINSTALL.md)가
소유하는 별도 작업이다.
