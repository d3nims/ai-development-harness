# Implementation Prompt Template

이 파일은 bounded implementation 작업용 재사용 prompt 골격입니다. 계약은
[../AUTHORING_STANDARD.md](../AUTHORING_STANDARD.md)가 소유합니다.

사용법:

1. 아래 `TEMPLATE BODY` 구간 전체를 복사합니다.
2. 모든 `{{PLACEHOLDER}}`를 실제 값으로 채웁니다.
3. 해당하지 않는 필수 섹션은 heading을 유지하고
   `Not applicable for this task — reason: ...`로 처리합니다.
4. 작성자 전용 HTML 주석을 **모두 제거**한 뒤 전달합니다.
5. 파일 맨 아래 사전 전달 체크리스트로 최종 확인합니다.

template 자체는 authoring artifact이므로 placeholder를 포함합니다. 여기서 생성해
agent에게 전달하는 prompt에는 미해결 placeholder가 남아 있으면 안 됩니다.

---

## TEMPLATE BODY

Language requirement
====================

Write every user-visible response in {{AGENT_REPORT_LANGUAGE}}, including:

- investigation findings
- progress updates
- blockers
- validation results
- Git and delivery results
- final report
- external PR review handoff

Use {{PROMPT_BODY_LANGUAGE}} for the reusable prompt body itself.

Preserve the literal form of:

- file paths
- repository, remote, and branch names
- identifiers
- terminal commands
- configuration keys and values
- commit hashes
- headings that a target document requires in a specific language

Git commit messages must be written in {{COMMIT_MESSAGE_LANGUAGE}}.
Pull request titles must be written in {{PR_TITLE_LANGUAGE}}.

Do not expose tokens, credentials, authentication headers, private keys, or
secret values.

<!-- AUTHOR NOTE: {{AGENT_REPORT_LANGUAGE}}, {{PROMPT_BODY_LANGUAGE}},
     {{COMMIT_MESSAGE_LANGUAGE}}, {{PR_TITLE_LANGUAGE}} are the four independently
     configurable language values defined by the authoring standard. Fill each one
     from the target project's language preference. Do not assume any single
     language is universal. -->

---

Task
====

{{TASK_TITLE}}

{{TASK_DESCRIPTION}}

<!-- AUTHOR NOTE: State what must exist after the task, not how you feel about it.
     Avoid references such as "as discussed earlier". -->

---

Project root
============

  {{PROJECT_ROOT}}

<!-- AUTHOR NOTE: Absolute path of the working copy the agent must operate in.
     Never reuse a path from another project or another machine. -->

---

Task type and bounded scope
===========================

**Type:** {{TASK_TYPE}}

<!-- AUTHOR NOTE: One of implementation, documentation, refactoring, bug fix.
     Investigation and analysis-only tasks use the investigation template. -->

**Bounded scope:**

{{TASK_BOUNDED_SCOPE}}

<!-- AUTHOR NOTE: A numbered list of exactly what the agent must do, ending with
     an explicit stop condition. Do not leave the end of the task open. -->

---

Execution recommendation
========================

- Claude Code model: {{CLAUDE_MODEL_RECOMMENDATION}}
- Claude reasoning level: {{CLAUDE_LEVEL_RECOMMENDATION}}
- Codex model: {{CODEX_MODEL_RECOMMENDATION}}
- Codex reasoning level: {{CODEX_LEVEL_RECOMMENDATION}}
- Plan: {{PLAN_ON_OFF}} — {{PLAN_REASON}}
- Goal: {{GOAL_ON_OFF}} — {{GOAL_REASON}}

<!-- AUTHOR NOTE: All six values are mandatory. Use the literal value
     `not specified` when no recommendation applies. Do not treat any current
     model name as a permanent default. -->

---

Required repository instructions
=================================

Before investigating or editing, read and obey the authoritative versions of:

{{REQUIRED_REPOSITORY_INSTRUCTIONS}}

Authority order:

{{AUTHORITY_ORDER}}

Repository-local rules take precedence when they impose stricter requirements.
This prompt may narrow a boundary but may never weaken a higher-level policy.

{{PROJECT_INVARIANTS}}

<!-- AUTHOR NOTE: List the target project's own governance files and policy owners.
     Do not copy their contents into this prompt. Instruct the agent to read them
     and restate only the task-relevant implications. -->

---

Efficiency requirements
=======================

- Use {{SHELL_ENVIRONMENT}} commands only.
- Inspect only files that are directly relevant to the approved scope.
- Locate headings and symbols before reading file ranges.
- Do not print large files in full and do not re-read the same content.
- Prefer the smallest coherent diff.
- Use a UTF-8-safe editing method.
- Do not use large ad hoc replacement scripts.
- Run focused validation first; run broad validation only after focused checks
  pass.
- Do not run unrelated test suites.
- Avoid unrelated refactoring and preserve existing working behavior.
- Do not install dependencies, linters, or tools.
- Do not create temporary files inside the repository unless they are approved
  target files.
- Do not invoke external services or runtime systems.
- Stop and report before editing any file outside the approved scope.
- Stop after repeated tool failures and report the blocker.
- Keep progress reports concise.
{{ADDITIONAL_EFFICIENCY_RULES}}

---

Current verified state
======================

The following state is expected and must be verified before editing:

- Repository: {{REPOSITORY}}
- Remote: {{GIT_REMOTE}}
- Base branch: {{BASE_BRANCH}}
- Expected base HEAD: {{PREVIOUS_BASE_HEAD}}
- Working tree: {{EXPECTED_WORKTREE_STATE}}
- Current version or release state: {{CURRENT_VERSION_STATE}}
- Existing relevant components: {{EXISTING_COMPONENTS}}
- Absent components: {{ABSENT_COMPONENTS}}

{{ADDITIONAL_VERIFIED_STATE}}

Stop before editing if:

- repository, remote, or base branch identity differs,
- local and remote base diverge,
- the expected base HEAD differs,
- the working tree is unexpectedly dirty,
- the task branch already exists with unrelated content,
- an unrelated open pull request already uses the task branch,
- authentication identity is absent or ambiguous,
- approved target files exist in an unexpected state.
{{ADDITIONAL_STOP_CONDITIONS}}

<!-- AUTHOR NOTE: Every value here must be something you actually verified, or it
     must be marked as unverified. Never substitute a conversation reference for a
     concrete fact. -->

---

Before editing
==============

Inspect and report briefly in {{AGENT_REPORT_LANGUAGE}}:

1. the working directory
2. `git status --short`
3. `git status -sb`
4. `git branch --show-current`
5. `git log -5 --oneline`
6. `git remote -v`
7. `git rev-parse {{BASE_BRANCH}}`
8. `git rev-parse {{GIT_REMOTE}}/{{BASE_BRANCH}}`
9. `git rev-list --left-right --count {{BASE_BRANCH}}...{{GIT_REMOTE}}/{{BASE_BRANCH}}`
10. local existence of `{{TASK_BRANCH}}`
11. remote existence of `{{TASK_BRANCH}}`
12. availability and identity of the authenticated Git hosting CLI
13. exact repository identity and visibility
14. default branch
15. open pull requests for `{{TASK_BRANCH}}`
16. existence or absence of each approved target path
17. state of every declared protected resource
{{ADDITIONAL_BEFORE_EDIT_CHECKS}}

Do not repair or alter anything discovered during these checks. Report it and
apply the stop conditions.

After all preconditions pass, establish the approved task branch:

- when `{{TASK_BRANCH}}` does not exist locally or remotely, create it from the
  verified current {{BASE_BRANCH}},
- when the task identifies `{{TASK_BRANCH}}` as an already existing approved
  branch, remain on that verified branch and reuse it,
- never recreate, reset, replace, overwrite, or force-update an existing
  approved `{{TASK_BRANCH}}`,
- if `{{TASK_BRANCH}}` exists in an unexpected state or contains unrelated
  content, stop and report it instead of proceeding.

---

Implementation requirements
===========================

{{IMPLEMENTATION_REQUIREMENTS}}

<!-- AUTHOR NOTE: This is mandatory section 10. Provide at least one task-specific
     requirement section. Describe the required end state per file or per behavior
     with enough precision that two competent implementers would produce
     equivalent results. Add further sub-sections as needed. Never write "as
     previously discussed". -->

---

Boundaries
==========

{{TASK_BOUNDARIES}}

Do not add or modify:

{{FILES_AND_AREAS_NOT_TO_TOUCH}}

Do not:

- change repository settings, visibility, or branch protection,
- change credentials or authentication identity,
- add dependencies,
- run deployments, service operations, or production access,
- invoke external operational systems,
- claim that a deferred component already exists.

{{ADDITIONAL_PROHIBITIONS}}

---

Expected file scope
===================

Modify exactly these files:

{{APPROVED_FILE_LIST}}

Expected existing files updated:

{{EXPECTED_UPDATED_FILES}}

Expected new files:

{{EXPECTED_NEW_FILES}}

Stop and report before modifying any additional file.

Do not silently broaden this task into adjacent work.

---

Validation
==========

Run focused validation before any staging command.

**Focused validation:**

{{FOCUSED_VALIDATION_COMMANDS}}

**File-scope validation:**

Verify that the changed-file set contains exactly the approved paths, using
commands equivalent to:

```
git status --short
git diff --name-only
git ls-files --others --exclude-standard
```

**Content validation:**

{{CONTENT_VALIDATION_REQUIREMENTS}}

**Broad validation:**

{{BROAD_VALIDATION_COMMAND_OR_UNAVAILABILITY}}

<!-- AUTHOR NOTE: If the repository has no broad gate yet, state that explicitly
     and give the agent the exact sentence it must report. Never let the agent
     imply a broad gate ran when it did not exist. -->

**Whitespace validation:**

```
git diff --check
```

**Evidence separation:**

Report these five layers separately and never substitute one for another:

1. local agent validation
2. independent CI validation
3. external PR review
4. manual verification
5. production or runtime verification

Report pending, unavailable, skipped, failed, and not-run states exactly as
observed. Do not weaken or remove checks to obtain a pass. Do not claim runtime
behavior from a static check.

After all focused validation passes:

1. report the changed files and validation results in {{AGENT_REPORT_LANGUAGE}},
2. inspect the complete unstaged diff and confirm only approved files changed.

Then continue according to the local commit authorization, not according to the
delivery mode alone.

**When `{{LOCAL_COMMIT_AUTHORIZED}}` is `No`:**

3. do not stage any file,
4. do not create a commit,
5. stop after reporting the validated working-tree state.

**When `{{LOCAL_COMMIT_AUTHORIZED}}` is `Yes`:**

3. stage each approved path explicitly,
4. inspect `git status --short`, `git diff --cached --stat`, and the complete
   `git diff --cached`,
5. run `git diff --cached --check`,
6. verify the staged set contains exactly the approved files.

<!-- AUTHOR NOTE: {{LOCAL_COMMIT_AUTHORIZED}} is independent of
     {{GIT_DELIVERY_MODE}}. `local-commit-only` does not by itself authorize a
     commit. `agent-draft-pr` requires this field to be `Yes` because there must
     be a commit to push. -->

Do not stage or commit if any required validation failed.

---

Manual verification
===================

{{MANUAL_VERIFICATION_REQUIREMENTS}}

<!-- AUTHOR NOTE: Describe what a human or the agent must confirm by inspection
     rather than by an automated check. If no manual verification applies, write:
     Not applicable for this task — reason: ...
     Never claim browser, runtime, deployment, or production verification that was
     not actually performed. -->

---

Protected resources
===================

Do not modify, restore, delete, overwrite, stage, or commit:

{{PROTECTED_RESOURCES}}

{{PROTECTED_RESOURCE_INSPECTION_RULES}}

Do not use:

- `git stash`
- `git stash -u`
- `git clean`
- `git reset --hard`
- `git restore`
- forced checkout
- rebase

Preserve all unrelated worktree changes in this and every other working copy.

<!-- AUTHOR NOTE: Protected resources are owned by the target project. Never carry
     a protected path from one project into another. List only what this project
     actually declares. -->

---

Git requirements
================

- **Git delivery mode:** `{{GIT_DELIVERY_MODE}}`
- **Repository:** `{{REPOSITORY}}`
- **Remote:** `{{GIT_REMOTE}}`
- **Base branch:** `{{BASE_BRANCH}}`
- **Previous base HEAD:** `{{PREVIOUS_BASE_HEAD}}`
- **Task branch:** `{{TASK_BRANCH}}`
- **Local commit authorized:** `{{LOCAL_COMMIT_AUTHORIZED}}`
- **Commit message:** `{{COMMIT_MESSAGE}}`
- **Task-branch push authorized:** `{{PUSH_AUTHORIZED}}`
- **Draft PR required:** `{{DRAFT_PR_REQUIRED}}`
- **Existing Draft PR to reuse:** `{{EXISTING_DRAFT_PR}}`
- **Draft PR title:** `{{PR_TITLE}}`
- **Modify PR title or body:** `{{MODIFY_PR_METADATA}}`
- **Local commit fallback allowed:** `{{LOCAL_COMMIT_FALLBACK_ALLOWED}}`
- **Ready transition authorized:** No
- **Reviewer request authorized:** `{{REVIEWER_REQUEST_AUTHORIZED}}`
- **Auto-merge authorized:** No
- **Merge authorized:** No
- **Task branch deletion authorized:** No
- **Tag creation or push authorized:** No
- **Deployment authorized:** No
- **Repository-setting changes authorized:** No

<!-- AUTHOR NOTE: Select exactly one delivery mode: `local-commit-only` or
     `agent-draft-pr`.

     {{LOCAL_COMMIT_AUTHORIZED}} is an INDEPENDENT decision from the delivery
     mode. `local-commit-only` does not by itself authorize a commit; set this
     field to `Yes` only when a local commit is actually wanted. `agent-draft-pr`
     requires `Yes` because there must be a commit to push.

     For `local-commit-only`, set {{PUSH_AUTHORIZED}}, {{DRAFT_PR_REQUIRED}},
     {{EXISTING_DRAFT_PR}}, {{PR_TITLE}}, and {{MODIFY_PR_METADATA}} to `No` or
     `Not applicable`.

     For `agent-draft-pr`, set {{EXISTING_DRAFT_PR}} to the exact existing Draft
     PR identifier when one already exists for this task branch, otherwise `None`.
     Set {{MODIFY_PR_METADATA}} to `No` unless the task explicitly authorizes a
     title or body change. -->

The required sequence is mode-dependent. Steps 1 through 6 apply to both modes.

1. verify repository, remote, and local and remote `{{BASE_BRANCH}}`,
2. establish the approved task branch: create `{{TASK_BRANCH}}` when it does not
   exist, or remain on it when the task identifies it as already existing,
3. modify only the approved files,
4. run all focused validation,
5. run `git diff --check`,
6. inspect the complete unstaged diff and report the pre-staging state.

**Then, when `{{LOCAL_COMMIT_AUTHORIZED}}` is `No`:**

7. do not stage and do not commit,
8. produce the final report and stop.

**When `{{LOCAL_COMMIT_AUTHORIZED}}` is `Yes`:**

7. stage each approved path explicitly,
8. inspect the complete staged diff,
9. run staged `git diff --check`,
10. create exactly one commit using the approved commit message,
11. verify the commit contains exactly the approved files.

**Then, when `{{GIT_DELIVERY_MODE}}` is `local-commit-only`:**

12. do not push,
13. do not create or update a pull request,
14. do not inspect pull request checks,
15. produce the final report and stop.

**When `{{GIT_DELIVERY_MODE}}` is `agent-draft-pr`:**

12. push only `{{TASK_BRANCH}}` with a normal non-force push,
13. verify the remote task-branch SHA equals the new local commit SHA,
14. create one Draft PR targeting `{{BASE_BRANCH}}` only when
    `{{EXISTING_DRAFT_PR}}` is `None`; when an existing Draft PR is identified,
    do not create a duplicate and let the push update it,
15. verify the pull request remains Open and Draft at the pushed head SHA,
16. inspect the actual CI or check state exactly once,
17. produce the final report and stop.

Never combine steps from both branches. A prompt that selects
`local-commit-only` while requiring a push, a Draft PR, or a PR check inspection
is contradictory and must not be delivered.

Do not use:

- `git add .`
- `git add -A`
- `git commit -a`
- direct push to `{{BASE_BRANCH}}`
- force-push
- tag push
- auto-merge flags
- administrative merge overrides
- branch-deletion flags

For `local-commit-only`, additionally do not use any push command, any pull
request creation or edit command, or any pull request check query. When
`{{LOCAL_COMMIT_AUTHORIZED}}` is `No`, also do not use any staging or commit
command.

**Draft PR body — applies only when `{{GIT_DELIVERY_MODE}}` is `agent-draft-pr`
and a new Draft PR is created.**

Create the pull request body through a UTF-8-safe temporary file located outside
the repository.

The Draft PR body must include: task purpose; delivery mode; previous base SHA;
repository; remote; base branch; task branch; commit SHA; exact changed files;
key changes; focused validation commands and results; broad-gate availability or
unavailability; `git diff --check` result; manual verification status; protected
resource preservation; unrelated-change preservation; the actual observed CI or
check state; remaining risks; and confirmation that Ready transition, reviewer
request, auto-merge, merge, branch deletion, tag push, deployment, and
repository-setting changes were not performed.

When an existing Draft PR is reused, do not create a new pull request and do not
edit its title or body unless `{{MODIFY_PR_METADATA}}` explicitly authorizes it.
The task-branch push alone updates the existing pull request.

Do not fabricate a workflow. When no CI workflow exists or none ran, report the
actual absence. For `local-commit-only`, no CI or pull request state is inspected
or reported at all.

**Failure handling.**

When required validation fails: do not stage, do not commit, and do not deliver.
Report the exact failing check.

When authentication, push, or pull request creation fails:

- do not change credentials or use another account,
- do not use another remote,
- do not push the base branch,
- do not force-push,
- do not create another branch or another pull request,
- do not lower or change the delivery mode,
- do not fabricate the pushed SHA, pull request state, or CI data,
- preserve the validated local commit only if fallback is explicitly allowed,
- report the exact blocker and stop.

When an identified existing Draft PR is missing, closed, merged, or no longer
Draft: do not create a replacement pull request, do not change its state, report
the exact blocker, and stop.

---

Final report
============

Write the final report entirely in {{AGENT_REPORT_LANGUAGE}}.

Include:

{{FINAL_REPORT_ITEMS}}

For every delivery mode, also include: the selected delivery mode; the local
commit authorization value; the previous base SHA; repository, remote, base
branch, and task branch; changed files; focused validation results; broad-gate
availability; `git diff --check` result; manual verification status;
protected-resource preservation; unrelated-change preservation; and remaining
risks.

When `{{LOCAL_COMMIT_AUTHORIZED}}` is `Yes`, also include the commit message, the
commit SHA, and the staged-file scope. When it is `No`, state that no staging and
no commit were performed.

When `{{GIT_DELIVERY_MODE}}` is `agent-draft-pr`, also include the push result,
the remote task-branch SHA, the pull request number and URL, the verified Open
and Draft status, whether the pull request was newly created or an existing one
was reused, and the actual observed CI or check state.

When `{{GIT_DELIVERY_MODE}}` is `local-commit-only`, state explicitly that no
push, no pull request creation or update, and no CI inspection were performed.
Do not report pull request or CI fields for this mode.

Confirm explicitly that Ready transition, reviewer request, auto-merge, merge,
branch deletion, tag creation, deployment, and repository-setting changes were
not performed.

Distinguish local agent validation, independent CI, external PR review, manual
verification, and production or runtime verification. Never present one as
evidence for another.

### External PR review handoff

<!-- AUTHOR NOTE: This handoff belongs inside `Final report`. Do not promote it to
     an eighteenth mandatory top-level section. -->

For a successful `agent-draft-pr` delivery, end the final report with a
copy-ready review request containing only verified actual values:

- repository full name
- pull request number
- pull request URL
- base branch
- head branch
- head commit SHA
- Draft status
- the actual observed CI or check state

Requirements:

- Replace every placeholder with a real verified value. Leave nothing unresolved.
- Report pending, unavailable, skipped, failed, or not-configured CI exactly as
  observed. Never present it as success.
- Do not post the handoff to the hosting platform as a comment, review, issue
  comment, or reviewer request. It belongs only in the user-visible report.
- State that external review is user-initiated and that the reviewing tool does
  not automatically receive repository events.
- The handoff does not authorize Ready transition, reviewer request, auto-merge,
  merge, branch deletion, deployment, restart, production access, or
  repository-setting changes.

When an existing Draft PR was reused rather than created, use that pull request's
actual number, URL, and newly pushed head SHA.

For `local-commit-only` delivery the handoff is **not applicable**, because this
mode creates no pull request. Include an explicit not-applicable statement in
{{AGENT_REPORT_LANGUAGE}} saying that no Draft PR was created because the task
used `local-commit-only`. Do not fill in any pull request or CI field for this
mode.

For failed `agent-draft-pr` delivery, do not invent a pull request number, URL,
commit SHA, or CI result. State that the handoff is unavailable, give the exact
push or delivery blocker, and preserve the validated local commit only within the
approved fallback rule.

Stop after the final report.

## END OF TEMPLATE BODY

---

<!--
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
AUTHOR PRE-DELIVERY CHECKLIST — remove this block before delivering the prompt
unless the user explicitly asks for it.
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Completeness:
  [ ] Entire prompt returned from the first heading, not a patch or fragment
  [ ] All 17 mandatory sections present in order
  [ ] Section 10 contains at least one task-specific requirement section
  [ ] Non-applicable sections keep their heading with an explicit reason
  [ ] No unresolved {{PLACEHOLDER}} remains
  [ ] All author-only HTML comments removed

Language:
  [ ] Agent report language set
  [ ] Prompt body language set
  [ ] Commit message language set
  [ ] PR title language set
  [ ] Literal preservation rules stated

Execution recommendation:
  [ ] Claude model and level set, or `not specified`
  [ ] Codex model and level set, or `not specified`
  [ ] Plan ON/OFF with reason
  [ ] Goal ON/OFF with reason
  [ ] No current model name presented as a permanent default

Scope and state:
  [ ] Task type declared
  [ ] Bounded scope ends with an explicit stop condition
  [ ] Verified current state is concrete, with unverified items marked
  [ ] Stop conditions listed
  [ ] Before-edit checks listed
  [ ] Approved file list exact
  [ ] Scope-expansion stop rule present

Safety:
  [ ] Protected resources declared from the target project's own list
  [ ] No protected path carried over from another project
  [ ] Destructive Git commands prohibited
  [ ] Unrelated-change preservation required
  [ ] Repository settings, credentials, dependencies, deployment excluded

Validation:
  [ ] Focused validation commands specific to the changed files
  [ ] Broad gate command given, or its absence stated with the exact sentence
  [ ] `git diff --check` required
  [ ] Five evidence layers required to stay distinct
  [ ] Truthful pending/unavailable/skipped/failed reporting required
  [ ] No test weakening permitted

Delivery — both modes:
  [ ] Exactly one delivery mode selected
  [ ] {{LOCAL_COMMIT_AUTHORIZED}} set independently to `Yes` or `No`
  [ ] The mode-dependent required sequence matches the selected mode
  [ ] No unconditional instruction forces every mode to stage, commit, push,
      create a PR, or inspect PR checks
  [ ] Base-branch push, force-push, tag push prohibited
  [ ] Ready, reviewer request, auto-merge, merge, branch deletion prohibited

Delivery — when {{LOCAL_COMMIT_AUTHORIZED}} is `Yes`:
  [ ] Commit message provided in the configured language
  [ ] Explicit-file staging and staged-diff inspection required
  [ ] `git add .`, `git add -A`, `git commit -a` prohibited

Delivery — when {{LOCAL_COMMIT_AUTHORIZED}} is `No`:
  [ ] No staging step is required anywhere in the prompt
  [ ] No commit step is required anywhere in the prompt

Delivery — `local-commit-only` only:
  [ ] Push authorization is `No`
  [ ] Draft PR required is `No` and no PR title is demanded
  [ ] No PR creation, PR update, or PR check inspection is required
  [ ] External review handoff marked not applicable

Delivery — `agent-draft-pr` only:
  [ ] {{LOCAL_COMMIT_AUTHORIZED}} is `Yes`
  [ ] Repository, remote, base branch, and task branch named
  [ ] Push authorization is `Yes`
  [ ] PR title provided in the configured language
  [ ] {{EXISTING_DRAFT_PR}} set to an exact identifier or `None`
  [ ] Duplicate PR creation prohibited when an existing Draft PR is reused
  [ ] {{MODIFY_PR_METADATA}} set, defaulting to `No`
  [ ] Draft status verification and a single check inspection required
  [ ] Authentication and push/PR failure behavior specified
  [ ] Fallback behavior specified

Reporting:
  [ ] Final report items enumerated
  [ ] Mode-dependent reporting fields specified
  [ ] External review handoff placed inside `Final report`
  [ ] Non-fabrication rule for PR and CI metadata present
  [ ] No deferred component described as already existing
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
-->
