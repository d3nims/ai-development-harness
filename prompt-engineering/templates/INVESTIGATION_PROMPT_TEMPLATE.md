# Investigation Prompt Template

이 파일은 읽기 전용 조사 및 분석 작업용 재사용 prompt 골격입니다. 계약은
[../AUTHORING_STANDARD.md](../AUTHORING_STANDARD.md)가 소유합니다.

이 template은 **구현 권한을 부여하지 않습니다.** 파일을 바꾸어야 하는 작업에는
`IMPLEMENTATION_PROMPT_TEMPLATE.md`를 사용합니다.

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
- evidence and inference labels
- final report

Use {{PROMPT_BODY_LANGUAGE}} for the reusable prompt body itself.

Preserve the literal form of:

- file paths
- repository, remote, and branch names
- identifiers
- terminal commands
- configuration keys and values
- commit hashes
- headings that a target document requires in a specific language

Commit and pull request metadata language is not applicable to this task because
no commit and no pull request are authorized.

Do not expose tokens, credentials, authentication headers, private keys, or
secret values.

<!-- AUTHOR NOTE: The four language values remain configurable per project. The
     current harness-repository preference is Korean for user-visible reports and
     English for reusable prompt bodies, but that is a preference, not a universal
     rule. Fill these from the target project's own configuration. -->

---

Task
====

{{TASK_TITLE}}

{{TASK_DESCRIPTION}}

This task is read-only. It produces findings and recommendations only.

<!-- AUTHOR NOTE: State the question the investigation must answer. Do not
     describe a change to be made; that would require the implementation
     template. -->

---

Project root
============

  {{PROJECT_ROOT}}

{{ADDITIONAL_READ_ONLY_SOURCES}}

<!-- AUTHOR NOTE: If the task reads additional repositories, worktrees, or commits,
     list them here and state that they are read-only sources. Name the exact
     commit when the evidence must come from a specific revision. -->

---

Task type and bounded scope
===========================

**Type:** {{TASK_TYPE}}

<!-- AUTHOR NOTE: Use `investigation` or `analysis-only`. Any other value means
     the wrong template was chosen. -->

**Bounded scope:**

{{TASK_BOUNDED_SCOPE}}

This task ends after one bounded investigation and its report. Do not continue
into implementation.

---

Execution recommendation
========================

- Claude Code model: {{CLAUDE_MODEL_RECOMMENDATION}}
- Claude reasoning level: {{CLAUDE_LEVEL_RECOMMENDATION}}
- Codex model: {{CODEX_MODEL_RECOMMENDATION}}
- Codex reasoning level: {{CODEX_LEVEL_RECOMMENDATION}}
- Plan: {{PLAN_ON_OFF}} — {{PLAN_REASON}}
- Goal: {{GOAL_ON_OFF}} — {{GOAL_REASON}}

<!-- AUTHOR NOTE: All six values are mandatory; use `not specified` when no
     recommendation applies. Prefer Goal OFF so the task ends after one report.
     Do not treat any current model name as a permanent default. -->

---

Required repository instructions
=================================

Before investigating, read and obey the authoritative versions of:

{{REQUIRED_REPOSITORY_INSTRUCTIONS}}

Authority order:

{{AUTHORITY_ORDER}}

Repository-local rules take precedence when they impose stricter requirements.

Do not silently resolve contradictions between authoritative documents. Report
each contradiction, the affected files, and the recommended owner.

{{PROJECT_INVARIANTS}}

---

Efficiency requirements
=======================

- Use {{SHELL_ENVIRONMENT}} commands only.
- Use repository listing and search tools for initial discovery.
- Locate relevant headings and symbols before reading file ranges.
- Inspect only files relevant to the investigation question.
- Do not print large files in full when a focused range is sufficient.
- Do not re-read content already established in this session.
- Keep progress reports concise.
- Do not run unrelated test suites, development servers, or broad validation
  gates.
- Do not invoke external operational systems, brokers, crawlers, or runtime
  services.
- Read-only metadata queries through an already-authenticated hosting CLI are
  permitted.
- Do not install tools or dependencies.
- Do not create analysis scripts or temporary files inside the repository.
- Stop after repeated tool failures and report the blocker.
{{ADDITIONAL_EFFICIENCY_RULES}}

---

Current verified state
======================

The following state is expected and must be verified before analysis:

- Repository: {{REPOSITORY}}
- Remote: {{GIT_REMOTE}}
- Base branch: {{BASE_BRANCH}}
- Expected HEAD: {{EXPECTED_HEAD}}
- Expected worktree state: {{EXPECTED_WORKTREE_STATE}}
- Read-only reference sources: {{REFERENCE_SOURCES}}

{{ADDITIONAL_VERIFIED_STATE}}

Treat every value above as unverified until confirmed locally.

Clearly distinguish throughout the task:

- authoritative committed content on the base branch,
- the local working copy used for analysis,
- open or unmerged proposals,
- historical content,
- your own recommendations,
- unresolved user decisions.

<!-- AUTHOR NOTE: Unmerged branches and open pull requests are non-authoritative
     proposals. Require the agent to label them as such and never present them as
     part of the authoritative base. -->

---

Before editing
==============

This task does not permit editing. This section defines the pre-analysis
verification the agent performs before reading further.

Inspect and report briefly in {{AGENT_REPORT_LANGUAGE}}:

1. the working directory
2. `git status --short` — record this as the **initial** state
3. `git branch --show-current`
4. `git rev-parse HEAD`
5. `git show -s --format='%H %s' HEAD`
6. `git remote -v`
7. `git rev-parse {{GIT_REMOTE}}/{{BASE_BRANCH}}`
8. `git rev-list --left-right --count HEAD...{{GIT_REMOTE}}/{{BASE_BRANCH}}`
9. whether `HEAD` matches or differs from the remote base
10. whether the working copy is detached
11. whether the working copy is clean
12. availability and identity of the authenticated hosting CLI
13. exact repository identity and visibility
14. open pull requests relevant to the investigation topic
15. availability of every declared read-only reference source and commit
{{ADDITIONAL_BEFORE_ANALYSIS_CHECKS}}

Do not repair, clean, restore, or alter anything discovered during these checks.
Report it and continue read-only, or stop if a stop condition applies.

Stop before proceeding if:

- repository, remote, or base identity differs from the expected state,
- a required read-only reference source or commit is unavailable and the
  investigation cannot proceed without it,
- proceeding would require modifying a repository file.
{{ADDITIONAL_STOP_CONDITIONS}}

---

Investigation requirements
==========================

{{INVESTIGATION_REQUIREMENTS}}

<!-- AUTHOR NOTE: This is mandatory section 10. Enumerate the exact questions,
     inventory categories, or classifications the investigation must produce. Add
     further sub-sections as needed. -->

**Evidence discipline (mandatory):**

- Label every significant conclusion as verified evidence or as inference.
- Cite the exact file, path, commit, or command output that supports a verified
  claim.
- Do not present an inference, an assumption, or a recommendation as an observed
  fact.
- Report every piece of evidence that was expected but unavailable, and state
  the impact of its absence on the conclusions.
- Do not claim that a recommended file, workflow, component, or repository
  already exists.

{{EVIDENCE_LABELS}}

<!-- AUTHOR NOTE: Optionally define an explicit label vocabulary the agent must
     apply to each conclusion, expressed in the configured report language. -->

---

Boundaries
==========

This task is strictly read-only.

Do not:

- create any file,
- edit any file,
- delete, restore, or overwrite any file,
- stage any file,
- create a commit,
- create or switch a branch,
- push or force-push,
- create or update a pull request,
- request reviewers,
- mark a pull request Ready,
- merge,
- delete a branch,
- create or push a tag,
- change repository settings, visibility, or branch protection,
- change Git configuration, credentials, or authentication identity,
- install tools or dependencies,
- run deployments, service operations, or production access,
- invoke external operational systems,
- modify runtime state,
- print secrets or credential contents.

Read-only Git inspection and read-only authenticated hosting metadata queries
are permitted.

{{ADDITIONAL_PROHIBITIONS}}

---

Expected file scope
===================

Modify exactly zero files.

No file may be created, edited, restored, removed, staged, or committed.

The output of this task is only the final report in the conversation.

Stop immediately if completing the task would require modifying any repository
file.

---

Validation
==========

Validate the analysis without changing the working copy.

Required validation:

1. Confirm every mandatory instruction document was inspected.
2. Confirm the exact analysis root.
3. Confirm the exact HEAD.
4. Confirm whether the working copy is detached.
5. Confirm whether `HEAD` matches the remote base.
6. Confirm the working copy was clean before the analysis.
7. Confirm the working copy remains clean after the analysis.
8. Confirm which read-only reference sources and commits were actually read.
9. Cross-check the findings against the tracked file inventory.
10. Confirm every conclusion is backed by evidence, marked as inference, or
    labelled as a recommendation.
11. Confirm unavailable evidence is reported with its impact.
{{ADDITIONAL_VALIDATION_ITEMS}}

Run `git status --short` at the end and compare it with the initial result
recorded in `Before editing`. The two must be identical.

Do not run broad validation gates, application tests, development servers,
browser tests, production tests, or external probes.

Evidence layers remain distinct. Local read-only inspection is not CI, not
external review, not manual verification, and not production verification.

---

Manual verification
===================

{{MANUAL_VERIFICATION_STATEMENT}}

<!-- AUTHOR NOTE: For a pure read-only analysis with no UI, runtime, or generated
     artifact, write:
       Not applicable for this task — reason: this task is a read-only analysis
       with no runtime or implementation artifact.
     Never claim browser, runtime, deployment, or production verification. -->

---

Protected resources
===================

Do not modify, restore, delete, overwrite, stage, commit, or inspect the
contents of:

{{PROTECTED_RESOURCES}}

{{PROTECTED_RESOURCE_INSPECTION_RULES}}

Preserve every unrelated modified or untracked file in this and every other
working copy.

Do not use:

- `git stash`
- `git stash -u`
- `git clean`
- `git reset --hard`
- `git restore`
- forced checkout
- destructive branch switching
- rebase

<!-- AUTHOR NOTE: Protected resources are declared by the target project. List
     only what this project actually declares, and state whether reading their
     contents is also prohibited. -->

---

Git requirements
================

- **Git delivery mode:** `local-commit-only`
- **Repository:** `{{REPOSITORY}}`
- **Remote:** `{{GIT_REMOTE}}`
- **Base branch:** `{{BASE_BRANCH}}`
- **Analysis working copy:** `{{PROJECT_ROOT}}`
- **Task branch:** Not applicable — branch creation is prohibited.
- **Commit message:** Not applicable — commit is prohibited.
- **Draft PR title:** Not applicable — pull request creation is prohibited.
- **Task-branch push authorized:** No
- **Draft PR required:** No
- **Local commit fallback allowed:** No
- **Ready transition authorized:** No
- **Reviewer request authorized:** No
- **Auto-merge authorized:** No
- **Merge authorized:** No
- **Branch deletion authorized:** No
- **Tag creation or push authorized:** No
- **Deployment authorized:** No
- **Repository-setting changes authorized:** No

The `local-commit-only` label expresses the no-push boundary required by the
prompt contract. **It does not authorize a local commit.** No commit may be
created in this task.

Do not use:

- `git add`, `git add .`, `git add -A`, or any other staging command
- `git commit` or `git commit -a`
- any push command
- any branch creation or switching command
- any pull request write command
- any tag command

Read-only Git and read-only hosting metadata inspection is permitted.

When hosting access fails or is unauthenticated:

- do not install, reconfigure, or authenticate any tool,
- do not change credentials,
- continue with local committed evidence,
- report the missing remote evidence and its impact.

---

Final report
============

Write the final report entirely in {{AGENT_REPORT_LANGUAGE}}.

{{FINAL_REPORT_STRUCTURE}}

<!-- AUTHOR NOTE: Provide the exact required report structure for this
     investigation. Keep it in the configured report language. -->

The report must also include:

- the analysis root, repository, remote, HEAD, and base comparison,
- whether the working copy is detached,
- the read-only reference sources and commits actually read,
- which instruction documents were inspected,
- hosting access availability and which remote metadata was inspected,
- evidence that was expected but unavailable, and its impact,
- the initial and final `git status --short` output,
- confirmation that zero files changed,
- confirmation that no branch, staging, commit, push, pull request, Ready
  transition, merge, branch deletion, tag, or deployment was performed.

Every significant conclusion must be labelled as verified evidence, inference,
recommendation, or unresolved user decision.

Do not claim that a recommended component already exists.

### External PR review handoff

<!-- AUTHOR NOTE: This handoff belongs inside `Final report`. Do not promote it to
     an eighteenth mandatory top-level section. -->

This task uses `local-commit-only` and creates no pull request, so the handoff is
not applicable. Include an explicit not-applicable statement in the configured
report language.

Example in Korean, matching the current harness-repository report-language
preference:

  ChatGPT PR 검토 요청문: 해당 없음 — local-commit-only 조사 작업으로 Draft PR을 생성하지 않았습니다.

A project configured for another report language writes the equivalent statement
in that language. The sentence above is a language-configuration example, not a
universal language requirement.

Never fabricate a pull request number, URL, commit SHA, or CI result in order to
fill this section.

Stop after the final report and wait for user review.

## END OF TEMPLATE BODY

---

<!--
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
AUTHOR PRE-DELIVERY CHECKLIST — remove this block before delivering the prompt
unless the user explicitly asks for it.
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Template choice:
  [ ] The task truly requires no file changes
  [ ] Task type is `investigation` or `analysis-only`
  [ ] No implementation authorization appears anywhere in the prompt

Completeness:
  [ ] Entire prompt returned from the first heading, not a patch or fragment
  [ ] All 17 mandatory sections present in order
  [ ] Section 10 contains a task-specific investigation section
  [ ] Non-applicable sections keep their heading with an explicit reason
  [ ] No unresolved {{PLACEHOLDER}} remains
  [ ] All author-only HTML comments removed

Language:
  [ ] Agent report language set
  [ ] Prompt body language set
  [ ] Commit and PR title language marked not applicable
  [ ] Literal preservation rules stated

Execution recommendation:
  [ ] Claude model and level set, or `not specified`
  [ ] Codex model and level set, or `not specified`
  [ ] Plan ON/OFF with reason
  [ ] Goal ON/OFF with reason, normally OFF for a single bounded report

Read-only contract:
  [ ] Expected file scope states exactly zero files
  [ ] File creation, editing, staging, commit, and push prohibited
  [ ] Pull request creation, update, Ready, reviewer request, and merge prohibited
  [ ] Branch creation, switching, and deletion prohibited
  [ ] Tag, deployment, repository settings, and credential changes prohibited
  [ ] Destructive cleanup commands prohibited
  [ ] Read-only Git and hosting metadata inspection explicitly permitted
  [ ] `local-commit-only` stated as not authorizing a local commit

State discipline:
  [ ] Initial `git status --short` recorded
  [ ] Final `git status --short` comparison required
  [ ] Authoritative, local, unmerged, and historical content distinguished
  [ ] Evidence and inference required to be labelled separately
  [ ] Unavailable evidence and its impact required to be reported
  [ ] Recommended components must not be described as existing

Safety:
  [ ] Protected resources declared from the target project's own list
  [ ] Whether reading protected contents is also prohibited is stated
  [ ] Unrelated-change preservation required across all working copies

Reporting:
  [ ] Required report structure provided in the configured language
  [ ] External review handoff placed inside `Final report`
  [ ] Not-applicable handoff statement included
  [ ] Non-fabrication rule for PR and CI metadata present
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
-->
