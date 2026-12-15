# Existing Governance Compatibility Attestation

이 문서는 기존 `PROJECT_RULES.md`, `AGENTS.md`, `CLAUDE.md`를 이미 가진 target이
그 문서를 **대체하지 않고** direct-agent readiness 계약과 호환되는지 확인하는
read-only attestation의 계약을 소유한다. 구현은
[`scripts/attest_existing_governance_compatibility.py`](../scripts/attest_existing_governance_compatibility.py)다.

## 경계

이 도구는 installer나 migration applier가 아니다. 다음 동작을 하지 않는다.

- target 문서 생성, 수정, 병합, 삭제
- Git stage, commit, push, PR 생성
- 네트워크, credential, service, deployment 접근

대신 clean non-default task branch가 선언한 exact HEAD에서 아래 target-owned
regular file 여섯 개의 SHA-256을 기록하고, 기존
[`check_target_agent_readiness.py`](../scripts/check_target_agent_readiness.py)를 그대로 실행한다.

- `PROJECT_RULES.md`
- `AGENTS.md`
- `CLAUDE.md`
- `.ai-harness-SECURITY_BOUNDARIES.md`
- `.ai-harness-VALIDATION.md`
- `.ai-harness-DELIVERY.md`

파일 누락, symlink, branch/HEAD/origin mismatch, dirty worktree는 예외로
fail-closed 한다. readiness가 `READY`가 아니면 exit `2`와 `blocked` report를
반환한다. 성공 report는 `compatible`일 뿐 generic harness가 target 문서의
소유자가 되었다는 뜻이 아니다.

## 사용

```bash
python3 scripts/attest_existing_governance_compatibility.py \
  --harness-root /path/to/ai-development-harness \
  --target-root /path/to/target \
  --target-repository owner/repository \
  --default-branch main \
  --target-task-branch agent/governance-compatibility \
  --expected-target-head <40-character-commit>
```

이 attestation은 별도 사람 승인을 대체하지 않는다. Ready, merge, deployment,
service operation은 언제나 target의 local authority와 별도 명시 승인을 따른다.

## 저장 및 재검증

stdout JSON은 사람이 승인한 target-owned evidence location에 별도 검토를 거쳐
보관할 수 있다. 이 도구는 저장 위치를 만들거나 target에 쓰지 않는다. 보관한
`compatible` report는 다음 verifier로 현재 target과 source descriptor가 모두 같은지
fail-closed로 재검증한다.

```bash
python3 scripts/verify_existing_governance_compatibility.py \
  --report /path/to/saved-attestation.json \
  --harness-root /path/to/ai-development-harness \
  --target-root /path/to/target
```

report에는 harness repository, version, commit, 그리고 해당 commit의 exact Git blob과
일치가 확인된 readiness implementation digest, 여섯 target-owned governance file
digest가 들어간다. 어느 값이라도 달라지면 `verified`가 아닌 오류로 종료한다.
