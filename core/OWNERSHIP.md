# Policy Ownership and Precedence

규칙이 충돌하거나, 어느 문서가 어떤 계약을 소유하는지 찾을 때 읽습니다.

## Precedence

1. `PROJECT_RULES.md` — 항상 지킬 규칙과 문서 색인
2. tool entry adapter (`AGENTS.md` 또는 `CLAUDE.md`)
3. owning `core/*.md` policy
4. 승인된 task-specific prompt
5. informational documentation
6. handoff 또는 historical document

낮은 계층은 높은 계층을 약화하거나 우회할 수 없습니다. task prompt는 더 좁은
경계를 추가할 수만 있습니다. 하나의 규칙은 한 문서에만 쓰고 다른 문서는 그
문서를 link합니다. owner가 없거나 해석이 갈리면 변경 전에 소유권부터 정합니다.

## Ownership Table

| Policy area | Single owner |
| --- | --- |
| 항상 지킬 규칙(범위, delivery mode, Git 금지, 사용자 승인, 비밀정보, 검증 정직성, 멈춤) | `PROJECT_RULES.md` |
| Codex entry | `AGENTS.md` |
| Claude Code entry | `CLAUDE.md` |
| security boundaries 세부 | `core/SECURITY_BOUNDARIES.md` |
| validation evidence, repository broad gate, GitHub Actions validation | `core/VALIDATION.md` |
| Git과 PR delivery 세부, local pre-push guard, PR reporting template | `core/DELIVERY.md` |
| failure 보고 | `core/FAILURE.md` |
| context/token 효율 정책 | `core/CONTEXT_EFFICIENCY.md` |
| task 위험 분류와 workflow routing | `core/WORKFLOW_ROUTING.md` |
| harness observability와 evaluation | `core/OBSERVABILITY.md` |
| three-layer architecture | `docs/THREE_LAYER_MODEL.md` |
| prompt-authoring standard와 reusable prompt templates | `prompt-engineering/AUTHORING_STANDARD.md` |
| target-project adaptation manifest와 adoption-plan 계약 | `docs/TARGET_PROJECT_ADAPTATION.md` |
| target-project direct-agent readiness 계약 | `docs/DIRECT_AGENT_READINESS.md` |
| Core-only embedded harness installer 계약 | `docs/EMBEDDED_HARNESS_INSTALLER.md` |
| harness lifecycle inspection 계약 | `docs/HARNESS_LIFECYCLE_INSPECTION.md` |
| Core-only harness lifecycle update 계약 | `docs/HARNESS_LIFECYCLE_UPDATE.md` |
| Core-only embedded harness uninstall 계약 | `docs/HARNESS_LIFECYCLE_UNINSTALL.md` |
| 제거된 Core-only to Python Profile migration 기록 | `docs/HARNESS_LIFECYCLE_MIGRATION.md` |
| target-project pilot execution 계약 | `docs/TARGET_PROJECT_PILOT_EXECUTION.md` |
| 선택 add-on 계약 | 각 add-on 문서(목록은 `docs/HARNESS_ADOPTION_WALKTHROUGH.md`의 add-on 표) |
| future generated project-local files | target project local owner |

## Implementation Files

`scripts/`, `tests/`, `schemas/`, `examples/`, `templates/`, `.githooks/`,
`.github/` 아래 파일은 정책을 소유하지 않고, 위 표의 owner 문서가 정한 계약을
구현하거나 검증할 뿐입니다. 어느 계약의 구현인지는 owner 문서와 script docstring이
적으므로, 구현 파일을 추가해도 이 문서를 고칠 필요가 없습니다.
`prompt-engineering/templates/` 아래 template도 standard의 구현이며, 필수 섹션이나
delivery mode가 바뀌어야 하면 standard를 먼저 고칩니다.

`templates/embedded-core/` 아래의 bundle template이 렌더링되어 target
repository에 설치되면, 그 사본은 언제나 target project가 소유합니다.
설치된 configuration과 rendered file은 항상 target project가 소유합니다.
generic repository의 update는 target project를 자동으로 다시 쓰지 않습니다.
현재 profile package는 없으며(CHANGELOG의 Removed 항목), 다시 도입하거나 아직
없는 lifecycle 구현을 추가하면 그 작업에서 owner를 정합니다.
