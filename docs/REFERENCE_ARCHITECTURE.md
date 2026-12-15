# Reference Architecture

이 문서는 Generic Development Harness의 정보성 reference architecture다. normative security, validation, delivery, failure, ownership policy는 각 `core/*.md` owner가 계속 소유하고, three-layer semantics는 [THREE_LAYER_MODEL.md](THREE_LAYER_MODEL.md)가 소유한다.

```text
Generic Harness Repository
        │
        ├── Generic Core
        ├── Schemas / Planners / Validators
        └── Installation Assets
                    │
                    ▼
          Target Project Inspection
                    │
                    ▼
        Project-local Adaptation
                    │
                    ▼
          Dry-run / Conflict Review
                    │
                    ▼
             Harness Installation
                    │
                    ▼
          Target Readiness Validation
                    │
                    ▼
       Project-local Codex / Claude Usage
                    │
                    ▼
       Future Safe Maintenance / Upgrade
```

## Three-layer responsibilities

1. **Generic Core**는 모든 project에 공통인 policy owner와 neutral engineering baseline을 제공한다. project-specific rule을 포함하지 않는다.
2. **Optional Profile** 계층은 현재 비어 있다. 이전 profile 시스템은 사용하는 target이 없어 제거되었고, technology 또는 domain need는 project-local Adaptation이 다룬다.
3. **Project-local Adaptation**은 inspection evidence, protected resource, managed path, 그리고 설치된 artifact를 target project가 소유하도록 묶는다.

## Component boundaries

| Component | Responsibility | Boundary |
| --- | --- | --- |
| Project inspection evidence | target facts와 selection 근거 기록 | schema/record는 evidence를 대신 관찰하지 않는다 |
| Planner | validated input에서 deterministic plan 산출 | planner output은 installation이 아니다 |
| Preview / dry run | planned render 또는 conflict를 mutation 없이 노출 | preview는 write나 adoption이 아니다 |
| Installer | separately approved, bounded artifact set 생성과 truthful rollback | Core-only v1만 지원하며 existing content를 덮어쓰지 않는다 |
| Readiness validator | installed target이 direct-agent use를 시작할 준비가 되었는지 read-only 판정 | readiness는 agent 실행이 아니다 |
| Provenance / installation record | source, plan, target identity와 installation fact 추적 | record는 ownership이나 approval을 대체하지 않는다 |
| Target project | installed copy와 project-specific configuration 소유 | generic update가 target을 자동으로 rewrite하지 않는다 |
| Future lifecycle | update, repair, migration, synchronization, uninstall을 명시적 diff·approval 아래 제공 | bounded Core-only repair, update, synchronization, uninstall이 구현됐으며 ownership 보존이 선행 조건이다 |

Schema가 존재한다고 operational support가 생기는 것은 아니며, planner가 있어도 render나 installation이 증명되지 않는다. preview/dry run은 mutation이 아니고 installation은 별도 승인된 operation이다. 같은 이유로 readiness validation은 Codex나 Claude Code를 실행하는 engine이 아니라 project-local consumer가 사용할 수 있는 상태를 판정하는 layer다.

Codex와 Claude Code는 installed target-local harness의 consumer가 될 수 있다. host delivery runner나 central orchestrator는 core architecture의 mandatory execution engine이 아니며, 필요할 때만 별도 operational extension으로 설계한다.
