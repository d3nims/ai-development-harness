# Minimal Task Contract Template

이 template은 새 작업의 기본값입니다. 계약은
[`../AUTHORING_STANDARD.md`](../AUTHORING_STANDARD.md)가 소유합니다.

사용법:

1. 아래 `TEMPLATE BODY`를 복사합니다.
2. 필요한 사실만 채우고 모든 `{{PLACEHOLDER}}`를 제거합니다.
3. 해당하지 않는 조건부 모듈은 추가하지 않습니다.
4. repository owner 문서의 규칙을 본문에 복제하지 말고 경로만 연결합니다.
5. 구현 방법보다 acceptance criteria를 우선합니다.

---

## TEMPLATE BODY

Task
====

**Type:** {{TASK_TYPE}}

{{TASK_DESCRIPTION}}

Stop after {{STOP_CONDITION}}.

---

Acceptance criteria
===================

{{ACCEPTANCE_CRITERIA}}

The criteria must describe observable behavior or evidence. Do not prescribe
internal implementation details unless required by security, compatibility,
public API, or migration safety.

---

Safety and authority
====================

**Authority category:** {{AUTHORITY_CATEGORY}}

- Repository: {{REPOSITORY}}
- Allowed external effects: {{ALLOWED_EXTERNAL_EFFECTS}}
- Prohibited external effects: {{PROHIBITED_EXTERNAL_EFFECTS}}
- Approved file/directory scope: {{APPROVED_FILE_SCOPE}}
- Protected resources: {{PROTECTED_RESOURCES}}
- Local commit authorized: {{LOCAL_COMMIT_AUTHORIZED}}
- Task-branch push authorized: {{PUSH_AUTHORIZED}}
- Draft PR authorized or existing PR: {{DRAFT_PR_AUTHORITY}}
- Ready authorized: {{READY_AUTHORIZED}}
- Reviewer request authorized: {{REVIEWER_REQUEST_AUTHORIZED}}
- Merge authorized: {{MERGE_AUTHORIZED}}
- Branch deletion authorized: {{BRANCH_DELETION_AUTHORIZED}}
- Deployment authorized: {{DEPLOYMENT_AUTHORIZED}}

Do not expose credentials, tokens, private keys, personal data, or rejected
secret-like values.

For change-authorized work, state the approved file/directory scope as one of:

- an **exact safety boundary** — only the listed paths may change; use this
  when the boundary is an actual safety, security, migration, or release
  constraint; or
- an **expected scope** — the listed paths are the default; an additional
  path requires a reported reason and a stop/report decision before editing.

Preserve unrelated changes and stop before editing outside the stated scope.
For strictly read-only work, modify exactly zero files and perform no
staging, commit, push, or PR write.

---

Relevant context
================

Read and obey only the directly relevant authoritative documents:

{{RELEVANT_OWNER_DOCUMENTS}}

Verified current state:

{{VERIFIED_CURRENT_STATE}}

Stop and report when repository, branch, SHA, worktree, authority, or required
evidence differs from the verified state.

Use {{SHELL_ENVIRONMENT}} commands only. Locate relevant symbols and headings
before reading large files. Prefer one agent unless independent review or
parallel investigation has clear value.

---

Validation
==========

Focused validation:

{{FOCUSED_VALIDATION}}

For change-authorized work, after focused validation passes, run the
available broad gate:

{{BROAD_VALIDATION}}

For strictly read-only work, run broad validation only when it is explicitly
approved for this task and verified to be read-only. Otherwise report broad
validation as unavailable or not applicable, with the reason.

Also verify changed-file scope and run `git diff --check` for change-authorized
work. When staging is authorized, inspect the complete staged diff and run the
staged whitespace check before commit.

Report these evidence layers separately:

- local agent validation
- independent CI
- external review
- manual or browser verification
- production or runtime verification

Report pending, unavailable, skipped, failed, and not-run states exactly as
observed. Do not weaken validation to obtain a pass.

---

Delivery
========

**Delivery mode:** {{DELIVERY_MODE}}

{{DELIVERY_REQUIREMENTS}}

When explicit staging is authorized, stage approved paths individually. Do not
use `git add .`, `git add -A`, or `git commit -a`. Do not push directly to the
base branch, force-push, push tags, mark Ready, merge, delete a branch, deploy,
or change repository settings without the explicit authority listed above.

The final report must include:

- changed files or confirmation of zero changes
- acceptance-criteria result
- validation evidence by layer
- commit and remote SHA only when actually created and verified
- PR state only when actually observed
- remaining risks and non-blocking follow-up

## END OF TEMPLATE BODY

---

## Optional modules

Add only when triggered by the task:

- exact preflight and repository identity
- narrow file scope and protected-resource inspection
- security and privacy review
- production, deployment, service, or financial effects
- schema, migration, and backward compatibility
- rollback and recovery
- independent specialist review
- manual or runtime verification
- detailed authentication or delivery failure handling

Do not add an optional module merely to make the prompt look complete.
