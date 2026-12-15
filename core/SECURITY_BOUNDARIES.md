# Security Boundaries

secret·credential·외부 시스템·production을 다룰 때 읽습니다. 항상 지킬
비밀정보·외부 효과·사용자 승인 규칙은 [PROJECT_RULES.md](../PROJECT_RULES.md)에
있으며 여기서 반복하지 않습니다.

## 세부 기준

- log와 보고에는 작업에 필요한 사실만 적고, 값이 필요하면 존재 여부나 마스킹된
  형태만 적습니다.
- credential·인증 설정, repository setting, branch protection, protected
  resource policy는 읽기 확인만 하고 바꾸지 않습니다. 별도 승인 task가 더 좁은
  operation을 명시할 때만 예외입니다.
- destructive cleanup이 필요해 보이면 먼저 되돌릴 수 있는 대안을 찾고, 없으면
  대상과 영향을 적어 승인을 요청합니다.

## Target-project Declaration

각 target project는 자체 protected path, external integration, production
boundary, service operation, retention rule을 로컬 문서에 선언합니다. 이 core는
그런 값을 추정하거나 자동으로 적용하지 않습니다. 설치되는 target용 문서는
[templates/embedded-core/policy/SECURITY_BOUNDARIES.md.tmpl](../templates/embedded-core/policy/SECURITY_BOUNDARIES.md.tmpl)입니다.
