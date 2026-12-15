# Roadmap

Status는 checked-in evidence가 증명하는 가장 좁은 의미로 쓴다. Schema, planner, preview, installer, validator, operational workflow, lifecycle support는 서로 대체되지 않는다.

## Track A — Generic Development Harness Core Product

### HARN-CORE-001 — Generic Core governance baseline

- **Track:** A
- **Status:** Completed
- **Priority:** Foundation
- **Dependencies:** None
- **Completion criteria:** project-neutral authority, security, validation, delivery, failure, ownership boundary가 repository-owned owner 문서로 존재한다.
- **Evidence:** [PROJECT_RULES.md](../PROJECT_RULES.md), [core/](../core/)

### HARN-CORE-002 — Inspection and adaptation contracts

- **Track:** A
- **Status:** Partial
- **Priority:** High
- **Dependencies:** HARN-CORE-001
- **Completion criteria:** inspection evidence와 Core-only adaptation을 deterministic input contract와 planner로 다루고, 실제 target inspection execution까지 지원한다.
- **Evidence:** schema/example와 `plan_core_only_adaptation.py`, 그리고 local Git checkout을 read-only로 관측하는 `inspect_target_project.py`가 존재한다. executor는 project kind와 default branch를 추론하지 않고 호출자가 명시적으로 공급해야 하며, target mutation이나 network Git operation은 수행하지 않는다.

### HARN-CORE-003 — Optional Profile planning and render preview

- **Track:** A
- **Status:** Removed
- **Priority:** None
- **Dependencies:** HARN-CORE-002
- **Completion criteria:** 해당 없음.
- **Evidence:** Profile 시스템(experimental `python`/`node` profile, profile-aware planner, render plan, in-memory preview, multi-profile composition, composed installation)은 설치된 target이 하나도 쓰지 않아(모두 `selected_profiles: []`) 제거되었다. 복원 지점은 CHANGELOG의 Removed 항목에 있다. 기술별 규칙은 target project의 project-local adaptation에서 다룬다.

### HARN-CORE-004 — Bootstrap assurance and pilot evaluation

- **Track:** A
- **Status:** Partial (bounded pilot execution with observed evidence)
- **Priority:** High
- **Dependencies:** HARN-CORE-002
- **Completion criteria:** assurance plan과 pilot evidence가 installer-ready decision으로 연결되고, approved target에서 bounded pilot workflow가 수행된다.
- **Evidence:** bootstrap planner, pilot-record schema, read-only pilot evaluator에 더해 [TARGET_PROJECT_PILOT_EXECUTION.md](TARGET_PROJECT_PILOT_EXECUTION.md)와 `execute_target_project_pilot.py`가 approved target에서 사전 선언된 bounded pilot을 실제로 수행하고 branch·artifact digest·commit을 직접 관측해 pilot record를 만든다. 다만 external review·CI·human approval처럼 프로그램이 관측할 수 없는 stage는 여전히 target project의 선언을 그대로 옮길 뿐이며 그 진위는 검증하지 않는다.

### HARN-CORE-005 — Core-only embedded installation and readiness

- **Track:** A
- **Status:** Completed (bounded Core-only v1)
- **Priority:** High
- **Dependencies:** HARN-CORE-001, HARN-CORE-004
- **Completion criteria:** explicit Core-only input chain을 dry run하고 conflict-free target에 bounded artifact를 install하며 readiness와 provenance/installation report를 제공한다.
- **Evidence:** [EMBEDDED_HARNESS_INSTALLER.md](EMBEDDED_HARNESS_INSTALLER.md), `install_embedded_harness.py`, `check_target_agent_readiness.py`. [HARNESS_TASK_RUN_ACTIVITY.md](HARNESS_TASK_RUN_ACTIVITY.md)와 `inspect_task_run_activity.py`는 readiness의 구조적 검증을 보완해, task-run observability opt-in 상태·기록 개수·최근 기록 시각을 판단 없이 읽기 전용으로 보고한다. [HARNESS_POLICY_BINDING.md](HARNESS_POLICY_BINDING.md)는 설치 시 정책 역할별 행사 지점을 request `policy_bindings`로 선언하게 하고 installation record에 보존하며, `check_policy_binding_drift.py`가 그 선언이 계속 사실인지 read-only로 대조한다.
- **Boundary:** real target onboarding and lifecycle support는 포함하지 않는다.

### HARN-CORE-006 — End-to-end target-project onboarding reference path

- **Track:** A
- **Status:** Completed (synthetic dry-run reference)
- **Priority:** Completed
- **Dependencies:** HARN-CORE-002, HARN-CORE-004, HARN-CORE-005
- **Completion criteria:** one explicitly approved synthetic or designated target-project reference flow가 inspection evidence부터 adaptation, bootstrap, pilot evidence, installer-ready inputs, dry-run/conflict review까지 연결한다. documentation, planning, preview, installation을 서로 다른 evidence layer로 보고하며, real target mutation은 별도 approval 없이는 하지 않는다.
- **Evidence:** [CORE_ONLY_ONBOARDING_REFERENCE.md](CORE_ONLY_ONBOARDING_REFERENCE.md) and
  `tests/test_core_only_onboarding_reference.py` verify the checked-in contract chain and a
  provenance-rebound synthetic installer dry run without target mutation.

### HARN-CORE-007 — Profile-supported installation

- **Track:** A
- **Status:** Removed
- **Priority:** None
- **Dependencies:** HARN-CORE-003, HARN-CORE-006
- **Completion criteria:** 해당 없음.
- **Evidence:** bounded Python Profile installer(`install_python_profile.py`)는 Profile 시스템과 함께 제거되었다(HARN-CORE-003 참고).

### HARN-CORE-008 — Safe lifecycle maintenance

- **Track:** A
- **Status:** Completed (inspection, Core-only repair, Core-only update, Core-only uninstall, read-only existing-governance compatibility attestation, and bounded Core-only synchronization; Python Profile repair/update and Core-only-to-Python migration were removed with the Profile system)
- **Priority:** Completed
- **Dependencies:** HARN-CORE-005
- **Completion criteria:** explicit review와 target ownership preservation 아래 update, synchronization, repair, migration, uninstall을 provide한다.
- **Evidence:** [HARNESS_LIFECYCLE_INSPECTION.md](HARNESS_LIFECYCLE_INSPECTION.md), `inspect_harness_lifecycle.py`, `repair_embedded_harness.py`가 Core-only drift inspection과 provenance-revalidated missing-artifact repair를 제공한다. [HARNESS_LIFECYCLE_UPDATE.md](HARNESS_LIFECYCLE_UPDATE.md)와 `update_embedded_harness.py`는 수정되지 않은 기존 Core-only artifact의 explicit in-place update를 제공한다. [EXISTING_GOVERNANCE_ADOPTION.md](EXISTING_GOVERNANCE_ADOPTION.md)와 `attest_existing_governance_compatibility.py`는 existing root governance를 바꾸지 않고 readiness, Git identity, clean task branch, target-owned document digest를 read-only로 attest한다. [HARNESS_LIFECYCLE_UNINSTALL.md](HARNESS_LIFECYCLE_UNINSTALL.md)와 `uninstall_embedded_harness.py`는 이전 설치/갱신 report가 기록한 digest와 정확히 일치하는 artifact만 all-or-nothing으로 제거하는 bounded uninstall을 제공한다. [HARNESS_LIFECYCLE_SYNCHRONIZATION.md](HARNESS_LIFECYCLE_SYNCHRONIZATION.md)와 `synchronize_embedded_harness.py`는 update의 교체 능력과 repair의 생성 능력을 하나의 all-or-nothing 작업으로 합쳐, artifact 집합이 늘어난 오래된 설치를 target이 직접 고친 내용은 절대 덮어쓰지 않으면서 현재 버전까지 따라잡는다.

## Track B — Optional Agent Operations and Automation

### HARN-OPS-001 — Direct-agent operational conventions

- **Track:** B
- **Status:** Partial
- **Priority:** Optional
- **Dependencies:** HARN-CORE-005
- **Completion criteria:** installed project-local harness를 Codex/Claude consumer가 discover하고 readiness로 verify한다.
- **Evidence:** embedded entry adapters and readiness contract exist; no agent process runner exists.

### HARN-OPS-002 — Host-authenticated delivery automation

- **Track:** B
- **Status:** Optional
- **Priority:** Optional
- **Dependencies:** explicit security and credential design approval
- **Completion criteria:** host-owned authenticated channel이 bounded Draft PR metadata and CI observation을 handle한다 without changing core-product completion criteria.
- **Evidence:** not implemented.

### HARN-OPS-003 — Central orchestration

- **Track:** B
- **Status:** Out of scope
- **Priority:** Optional
- **Dependencies:** separate product decision
- **Completion criteria:** multiple target repositories and agent runs are coordinated under explicit approval boundaries.
- **Evidence:** no implementation or approved architecture.

Track B는 Track A의 product gap보다 우선하지 않는다. HARN-CORE-008은 이제 Completed이다.
HARN-CORE-002와 HARN-CORE-004는 여전히 Partial로 남아 있으나, 그중 무엇이 다음 단일
recommended priority가 되어야 하는지는 이 항목(HARN-CORE-008)의 범위에서 별도로
재평가되지 않았다 — 다음 우선순위를 정하는 작업 자체가 그 재평가를 먼저 수행해야
한다.
