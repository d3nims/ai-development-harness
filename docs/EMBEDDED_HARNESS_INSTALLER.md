# Embedded Harness Installer (Core-only, v1)

이 문서는 target repository 안에 자립형(self-contained) direct-agent
harness를 설치하는 **Core-only embedded installer v1** 계약을 소유합니다.
구현은 [scripts/install_embedded_harness.py](../scripts/install_embedded_harness.py)이며,
그 스크립트는 이 계약의 구현일 뿐 별도의 normative owner가 아닙니다.

이 계층은 이 저장소에서 **처음으로 쓰기가 가능한 계층**입니다. 그 앞의
모든 계층(adaptation planner, bootstrap/adoption planner, pilot evaluator,
readiness checker)은 read-only입니다. 이 문서는 그 계층들이 이미 소유한
정책을 복제하지 않고, 설치 동작 자체만 정의합니다.

## 이 PR이 완성하는 범위와 완성하지 않는 범위

이 계층은 **첫 번째 bounded installation 계층만** 완성합니다. end-to-end
harness 전체가 완성되었다는 뜻이 아닙니다.

지원하는 것:

- `selected_profiles`가 정확히 빈 배열인 **Core-only** 설치
- Claude Code 전용, Codex 전용, 또는 둘 다 선택
- 기본 read-only dry run
- 명시적 `--apply`가 있을 때만 수행하는 실제 설치
- 실패 시 이번 호출이 만든 파일과 디렉터리 전체 rollback

지원하지 않는 것(이 작업의 범위 밖이며 수행되지 않습니다):

- profile 설치와 multi-profile 합성
- upgrade, synchronization, repair, migration, uninstall
- agent 실행, 배포, Ready 전환, merge
- target repository에 대한 commit, push, pull request 생성
- 자동 upgrade와 조용한 동기화

설치된 파일은 항상 **target project가 소유**합니다. generic harness가
갱신되어도 설치된 파일은 자동으로 다시 쓰이지 않습니다.

이 구현 작업 자체는 **실제 사용자 프로젝트에 설치하지 않았습니다.** apply
동작은 임시 합성(synthetic) Git 저장소에서만 검증되었습니다. 실제 target
설치는 사용자가 별도로 승인하고 직접 실행하는 조작입니다.

## 승인 경계

installation request 문서의 어떤 boolean이나 텍스트 필드도 **현재의 사람
승인을 대체하지 않습니다.** 실제 설치 권한은 오직 사용자가 명시적으로
`--apply`를 붙여 실행하는 행위에서만 나옵니다. installer는 대화형 프롬프트를
사용하지 않으며, 저장된 승인 표식을 근거로 스스로 쓰기를 시작하지 않습니다.

## 입력 계약

installer는 정확히 네 개의 문서를 명시적으로 받습니다.

1. Core-only adaptation plan
   ([schemas/core-only-adaptation-plan.schema.json](../schemas/core-only-adaptation-plan.schema.json))
2. bootstrap/adoption plan
   ([schemas/target-project-bootstrap-adoption-plan.schema.json](../schemas/target-project-bootstrap-adoption-plan.schema.json))
3. accepted pilot evaluation
   ([schemas/target-project-pilot-evaluation.schema.json](../schemas/target-project-pilot-evaluation.schema.json))
4. installation request
   ([schemas/embedded-harness-installation-request.schema.json](../schemas/embedded-harness-installation-request.schema.json))

installer는 이 문서들을 재생성하지 않고, 어떤 planner도 import하지 않으며,
각 문서를 직접 검증합니다.

**완전한 real schema 검증.** 네 문서 모두 이 저장소에 실제로 checked-in된
schema 문서 전체(required property, `additionalProperties: false`,
type, `const`, enum, string pattern·length, array item 제약과
uniqueness, 로컬 `$defs`/`$ref`, `allOf`, `anyOf`, `oneOf`, `not`,
`if`/`then`/`else`, `contains`)에 대해 검증됩니다. 이 검증은 installer
자체에 내장된, standard-library 전용 bounded evaluator(`_schema_errors`)로
수행하며, 이 evaluator가 이해하지 못하는 assertion keyword를 schema가
사용하면 **fail-closed로 즉시 거부**합니다 — 이해하지 못하는 keyword를
조용히 no-op으로 취급하지 않습니다. `$id`/`title`/`description`/
`$comment`/`$defs`/`$schema`는 annotation으로만 취급합니다. 문서의
`$schema` 문자열 자체는 그 문서가 유효하다는 증거로 신뢰하지 않습니다.
외부 JSON Schema dependency는 추가하지 않았습니다.

이 완전한 schema 검증은, request가 담고 있는 harness provenance로
schema 문서 자체를 검증해야 하는 순환을 풀기 위해 아래 순서로
진행됩니다.

1. 네 문서 모두 strict JSON parsing(중복 key 거부)
2. request의 harness provenance만 최소 shape 확인(어느 commit을 pin할지
   알기 위한 최소한의 narrow 확인)
3. harness Git identity와 정확한 pinned commit 검증
4. installer가 사용하는 모든 source(template, readiness script,
   readiness schema, 네 입력 schema 포함)를 그 pinned commit에 대해
   byte 단위로 검증
5. 그렇게 검증된 byte에서 실제 schema 문서를 로드
6. 네 입력 문서 전체를 그 pinned schema에 대해 완전히 검증
7. 기존 semantic·cross-document 검증(canonical target base commit 규칙
   포함)

- chain은 canonical JSON digest로도 확인합니다:
  `bootstrap.source.adaptation_plan_sha256`은 공급된 adaptation plan의
  canonical digest와, `pilot.source.bootstrap_adoption_plan_sha256`은
  공급된 bootstrap plan의 canonical digest와, request의 세
  `source.*_sha256`은 공급된 세 문서의 canonical digest와 정확히 같아야
  합니다.
- 네 문서의 `target_project`(repository, default_branch,
  project_kind)와 `harness_source`(repository, version, commit)는 서로
  정확히 일치해야 합니다. commit 자체의 canonical 표현은 아래
  "canonical target base commit" 절을 따릅니다.

다음은 설치 대상이 아니며 거부됩니다.

- 비어 있지 않은 `selected_profiles`, 또는 profile-aware plan
- schema version, mode, operation이 계약과 다른 문서
- 완전한 real schema를 만족하지 않는 문서(예: `command`나 `secret` 같은
  승인되지 않은 추가 top-level field, schema-required이지만 installer가
  직접 읽지는 않는 property의 누락, bootstrap/pilot의 schema
  invariant를 어기는 조합)
- digest, target identity, harness provenance가 어긋나는 문서

다음은 **blocked 결과**(exit `2`)로 보고되며 설치는 수행되지 않습니다.

- `blocked: true`인 adaptation plan 또는 bootstrap plan
- `decision`이 `accepted`가 아닌 pilot evaluation
- `installer_eligibility`가 정확히 `eligible-for-separate-installer-task`가
  아닌 pilot evaluation

## Installation request 계약

request는 target project가 소유하는 기계가 읽을 수 있는 문서이며, 다음을
묶습니다: 세 source 문서의 digest, harness provenance(repository, version,
commit), target identity, target default branch, canonical target base
commit(`expected_target_base_commit`), 정확한 task branch, 선택된
agent(`claude`/`codex`/둘 다), target 소유권, no-overwrite 정책, 그리고
`project_local_authority_path` 하나입니다. 이 path는 target root 기준의 기존
UTF-8 Markdown 일반 파일이어야 하며 absolute path, `..` traversal, backslash,
symlink(상위 component 포함), 존재하지 않는 파일, 생성될 harness artifact와의
충돌을 fail-closed로 거부합니다. installer는 이 문서의 내용을 입력으로 받거나
실행하지 않고, rendered `PROJECT_RULES.md`가 target project 고유 규칙의 single
owner로 링크할 경로로만 사용합니다.

request는 `policy_bindings`도 포함합니다 — 정책을 서술하는 여덟 역할 각각이
이 target에서 **실제로 어디서 행사되는지**에 대한 선언이며, 누락·중복·binding
종류에 맞지 않는 동반 필드는 fail-closed로 거부됩니다. 이 선언은 installation
record에 보존되어 나중에 대조됩니다. 계약은
[HARNESS_POLICY_BINDING.md](HARNESS_POLICY_BINDING.md)가 소유합니다. 이 필드가
required가 되면서 request의 `schema_version`은 `2`입니다 — adaptation plan과 세
target-local record는 여전히 `1`이며, 문서 간 schema version을 서로 비교하는
검사는 없습니다.

request는 다음을 포함하지 않습니다: 실행 가능한 명령, shell 조각,
credential, token, secret, 임의 파일 내용, 절대 경로, `..` traversal,
Windows drive 경로, backslash 구분 target 경로.

`overwrite_policy`의 네 필드(`overwrite_existing`, `merge_existing`,
`delete_existing`, `automatic_upgrade`)는 모두 정확히 `false`여야 합니다.
이 installer는 기존 파일을 덮어쓰거나 병합하거나 삭제하거나 자동으로
upgrade하지 않습니다.

## Canonical target base commit

request의 `target_project`는 **자체 commit 필드를 갖지 않습니다** —
`repository`, `default_branch`, `project_kind`만 가집니다.
`expected_target_base_commit`이 request의 **유일한** commit 표현입니다.
그 결과 같은 request 안에서 서로 다른 두 commit 값이 존재하는 상태는
구조적으로 불가능합니다.

runtime은 다음을 모두 요구합니다.

- `expected_target_base_commit`이 adaptation plan의
  `target_project.observed_commit`과 같아야 합니다.
- bootstrap/adoption plan의 `target_project.observed_commit`과 같아야
  합니다.
- pilot evaluation의 `target_project.observed_commit`과 같아야 합니다.
- 실제 target 저장소의 `HEAD`와 같아야 합니다(아래 "Target repository
  전제조건" 참고).

이는 예전에 가능했던 다음과 같은 상태를 막습니다: upstream
`target_project.observed_commit = A`이면서 request
`expected_target_base_commit = B`이고 실제 target `HEAD = B`인 상태 —
승인 흐름(adaptation·bootstrap·pilot)이 검토한 commit과 installer가 실제로
설치하는 commit이 서로 다를 수 있었던 상태입니다. report의
`target_project` 역시 같은 이유로 자체 commit 필드가 없으며,
`expected_target_base_commit`이 report의 유일한 commit 표현입니다.

## Harness source provenance 검증

installer는 request의 주장만 믿지 않고 공급된 harness checkout 자체를
확인합니다.

- harness root가 Git work tree인지
- `remote.origin.url`에서 유도한 identity가 `harness_source.repository`와
  같은지
- 정확한 `HEAD`가 `harness_source.commit`과 같은지

**byte 단위 pinned-source 검증.** 위 identity·`HEAD` 확인 뒤, installer가
실제로 사용하는 모든 source — `VERSION`, 선택 여부와 무관하게 모든
bundle template, readiness script, readiness schema, 네 입력 문서
schema 전부 — 를 정확한 pinned commit에 대해 **byte 단위로** 검증합니다.
각 경로에 대해 `git ls-tree`로 그 tree entry가 지원되는 regular
file(symlink나 다른 특수 entry가 아님)인지 확인하고, `git cat-file -p`로
그 blob 내용을 얻은 뒤, root-contained worktree 파일이 그 blob과
정확히 byte-for-byte 일치하는지 요구합니다. 이 순서는 단순히
`git status`로 clean 여부만 확인한 뒤 나중에 다시 읽는 방식이 남기는
time-of-check/time-of-use 공백을 없앱니다 — commit되지 않은 수정은,
`git status`가 우연히 clean해 보이는 경우라도, 여기서 항상 거부됩니다.
`VERSION` 파일의 내용도 이 검증된 byte에서 얻어 `harness_source.version`과
비교합니다.

이렇게 검증된 byte는 캐시되어, rendering과 verbatim artifact 설치,
그리고 쓰기 후 readiness 실행까지 **그대로 재사용**됩니다. provenance
검증 이후 어떤 pinned 경로도 디스크에서 다시 읽지 않습니다 — readiness
구현조차 디스크 경로가 아니라 캐시된 byte를 `compile`/`exec`로
실행합니다. 이 경로 목록(`PINNED_SOURCE_PATHS`)은 고정된 상수이며,
어떤 입력 문서로부터도 파생되지 않습니다: installer는 문서가 지정한
임의의 경로나 revision 표현식을 실행하지 않습니다.

Git은 고정 인자, non-shell subprocess로만 호출하며 metadata 읽기와
(`git ls-tree`, `git cat-file -p`를 통한) pinned blob 읽기에만
사용합니다. `shell=True`는 사용하지 않습니다. 네트워크 접근, fetch, pull,
push, checkout, reset, clean, config 변경 등 harness 저장소에 대한 어떤
쓰기도 수행하지 않습니다.

## Target repository 전제조건

dry run과 apply 모두 아래를 확인하고, 하나라도 만족하지 않으면 fail-closed로
중단합니다(exit `1`).

- `--target-root`가 존재하는 디렉터리이고 Git work tree인지
- identity가 request의 `target_project.repository`와 같은지
- 현재 branch가 승인된 `target_task_branch`와 정확히 같은지
- default/base branch가 아니고 detached HEAD가 아닌지
- 정확한 `HEAD`가 승인된 `expected_target_base_commit`과 같은지
- 설치 전 worktree가 clean한지
- harness root와 target root가 겹치지 않는지

installer 자신은 branch를 만들거나 전환하지 않고, stage/commit/push하지
않으며, PR을 만들지 않고, Git 설정이나 `.git`을 변경하지 않고, 무관한
파일을 삭제하지 않습니다.

## 설치되는 target-local artifact layout

Core-only 설치는 아래 결정적 flat layout을 만듭니다. 각 경로는 정확히 한
개 구성요소이며, `PROJECT_RULES.md`와 선택된 adapter를 제외한 산출물은
`.ai-harness-` prefix를 사용합니다.

| Role | Target path |
| --- | --- |
| repository-rules | `PROJECT_RULES.md` |
| codex-entry-adapter | `AGENTS.md` (Codex 선택 시) |
| claude-entry-adapter | `CLAUDE.md` (Claude Code 선택 시) |
| security-boundaries | `.ai-harness-SECURITY_BOUNDARIES.md` |
| validation-policy | `.ai-harness-VALIDATION.md` |
| delivery-policy | `.ai-harness-DELIVERY.md` |
| failure-policy | `.ai-harness-FAILURE.md` |
| context-efficiency-policy | `.ai-harness-CONTEXT_EFFICIENCY.md` |
| workflow-routing-policy | `.ai-harness-WORKFLOW_ROUTING.md` |
| observability-policy | `.ai-harness-OBSERVABILITY.md` |
| task-run-schema | `.ai-harness-task-run-record.schema.json` |
| task-run-recorder | `.ai-harness-record_task_run.py` |
| task-run-evaluator | `.ai-harness-evaluate_task_runs.py` |
| ownership-record | `.ai-harness-OWNERSHIP.md` |
| validation-entrypoint | `.ai-harness-check_target_agent_readiness.py` |
| readiness-schema | `.ai-harness-target-project-agent-readiness.schema.json` |
| adaptation-record | `.ai-harness-adaptation.json` |
| provenance-record | `.ai-harness-provenance.json` |
| installation-record | `.ai-harness-installation.json` |

구조 요구사항:

- `managed_paths`의 각 값은 ordinary repository path이며 wildcard나 prefix
  expression이 아닙니다. `.ai-harness-`는 filename convention일 뿐 승인
  범위를 넓히지 않습니다. 선택된 설치의 모든 artifact path는 명시적으로
  `managed_paths`에 포함되어야 합니다.
- 최상위 agent adapter는 정확히 `PROJECT_RULES.md`를 link합니다.
- 생성된 `PROJECT_RULES.md`는 설치된 target-local security/boundary,
  validation, delivery 문서를 구조적으로 link합니다.
- 생성된 validation 문서와 delivery 문서는
  [docs/DIRECT_AGENT_READINESS.md](DIRECT_AGENT_READINESS.md)가 요구하는
  canonical readiness marker를 정확히 포함합니다.
- validation entry point는 standard-library 전용 read-only 프로그램이며,
  target 안에서 자립적으로 실행됩니다.

생성된 파일은 BOM 없는 UTF-8, LF newline이며, 해석되지 않은 placeholder와
secret을 포함하지 않습니다. 설치 사실만 기록하고, 실제로 증거가 없는
deployment, runtime verification, CI, external review, production
verification이 수행되었다고 주장하지 않습니다.

harness 저장소의 `core/*.md` 문서를 그대로 복사하지 않습니다. 그 문서들의
link와 소유권 서술은 target 저장소 안에서 유효하지 않기 때문에, target
전용 bundle template
([templates/embedded-core/](../templates/embedded-core/))을 별도로
유지합니다.

## Rendering 안전성

template은 `{{PLACEHOLDER}}` 형태만 사용하며, 다음 규칙을 따릅니다.

- 각 template의 허용 placeholder 목록은 installer 안에 명시적으로
  선언되어 있습니다.
- template은 선언된 placeholder를 **정확히 한 번씩** 포함해야 합니다.
- 선언되지 않은, 누락된, 중복된, 형식이 잘못된, 해석되지 않은 placeholder는
  모두 거부됩니다.
- binding 값은 불활성(inert) 텍스트이며 좁은 allowlist 패턴만 통과합니다.
  이 패턴은 Markdown link, HTML comment, readiness marker, newline,
  placeholder를 구조적으로 표현할 수 없으므로 binding 값이 구조적 권한을
  주입할 수 없습니다.
- template 표현식을 평가하지 않고, 렌더링된 내용을 실행하지 않습니다.
- 동일 입력에 대해 출력은 항상 동일합니다.

범용 template engine이나 외부 dependency를 추가하지 않고 Python standard
library만 사용합니다.

## Dry run 동작

dry run이 기본값입니다. dry run은 모든 입력, provenance, Git identity,
path, managed-path, protected-resource, collision, source-bundle 검사를
수행하고, 모든 산출물을 메모리에서 렌더링하고, 결정적 SHA-256 digest를
계산하고, 완전한 machine-readable report를 출력합니다.

dry run은 target에 **어떤 파일도 쓰지 않고 어떤 디렉터리도 만들지
않습니다.** harness와 target worktree 모두 변경되지 않습니다.

report는 결과를 `planned`, `blocked`, `installed`, `rolled-back` 중 하나로
명시합니다. 결정적 report에는 timestamp, hostname, username, 임시 경로,
난수 식별자, 환경에 의존하는 순서를 포함하지 않습니다.

## Apply와 rollback 동작

apply는 all-or-rollback 모델입니다. 첫 쓰기 전에 모든 입력을 검증하고,
모든 산출물을 렌더링하고, 모든 target 경로와 부모, 충돌을 확인하고, 최종
digest를 계산해 전체 write set을 확정합니다.

**root-anchored `openat2` 쓰기.** apply는 Linux x86_64·arm64, macOS 11+
arm64·x86_64, 64-bit Windows 10 1809+ AMD64·ARM64에서만 지원합니다(아래
"지원 플랫폼과 apply 사전 확인" 참조). macOS와 Windows는 `openat2` 대신 같은
보장을 주는 별도 primitive를 쓰며 아래 "macOS `O_NOFOLLOW_ANY` 쓰기"와
"Windows `NtCreateFile` 쓰기"가 그 근거를 설명합니다. Linux에서는 retained target-root
descriptor를 기준으로 `RESOLVE_BENEATH`,
`RESOLVE_NO_SYMLINKS`, `RESOLVE_NO_MAGICLINKS`를 결합한 `openat2`만
사용합니다. artifact 생성은 `O_CREAT | O_EXCL | O_RDWR | O_CLOEXEC |
O_NOFOLLOW`이며, bounded `EAGAIN` 재시도 외 ordinary-open fallback은
없습니다. target-side directory 생성과 directory rollback은 수행하지
않습니다. 모든 생성 artifact fd와 root의 inode identity를 종료 시점까지
보유하고, digest도 retained fd로 확인합니다.

쓰기 후에는 다음을 순서대로 확인합니다.

1. 기록된 모든 바이트가 계획된 digest와 일치하는지(재확인도 같은
   root-anchored descriptor를 통해 수행)
2. 이미 pinned·검증된 readiness 구현(캐시된 byte, 디스크 재읽기 없음)을
   target에 대해 실행한 결과가 `READY`인지
3. 선택된 각 agent의 `*_ready`가 `true`인지
4. 선택되지 않은 agent가 설치된 것처럼 보고되지 않는지
5. 변경된 target 경로가 계획된 artifact 집합과 정확히 같은지

첫 artifact 생성 뒤 발생하는 ordinary Python exception도 bounded post-write
failure로 바뀌어 rollback에 들어갑니다. readiness callable 자체의 exception도
같은 방식으로 처리합니다. 성공을 보고하기 직전에는 target-root pathname의
device/inode identity를 한 번 더 확인하므로, readiness 또는 retained-root Git
검사 중의 pathname 교체는 `installed` 결과가 아니라 retained root 기준의
truthful rollback으로 처리됩니다.

### 지원 플랫폼과 apply 사전 확인

`openat2`는 libc wrapper가 아니라 raw syscall 번호로 호출하므로, Linux apply는
번호를 kernel source 근거와 함께 명시한 machine에서만 허용합니다. macOS apply는
`O_NOFOLLOW_ANY`를 지원하는 kernel(Darwin 20+)에서만, Windows apply는
`OBJ_DONT_REPARSE`를 실행 시점 probe로 확인한 64-bit Windows 10 1809+에서만
허용합니다. 표에 없는
조합은 추정하지 않고 쓰기 전에 fail-closed됩니다.

| 플랫폼 (`sys.platform` / `platform.machine()`) | apply | primitive와 근거 |
| --- | --- | --- |
| `linux` / `x86_64` | 지원 | `openat2` 437, `arch/x86/entry/syscalls/syscall_64.tbl` |
| `linux` / `aarch64` (arm64) | 지원 | `openat2` 437, `include/uapi/asm-generic/unistd.h` (Linux 6.11+는 `scripts/syscall.tbl`) |
| 그 밖의 Linux machine (`armv7l`, `aarch64_be`, `i686`, `riscv64` 등) | 미지원, fail-closed | 추정하지 않음 |
| `darwin` / `arm64`, `x86_64`, kernel Darwin 20+ (macOS 11+) | 지원 | `openat` + `O_NOFOLLOW_ANY` `0x20000000`, xnu `bsd/sys/fcntl.h` (xnu-7195부터) |
| `darwin`, kernel Darwin 19 이하 (macOS 10.15 이하) 또는 다른 machine | 미지원, fail-closed | kernel이 flag를 모름 |
| `win32` / `AMD64`, `ARM64`, 64-bit process, Windows 10 1809+ (build 17763+) | 지원 | ntdll `NtCreateFile` + `OBJ_DONT_REPARSE` `0x00001000` (mingw-w64 `ntdef.h`) |
| `win32`, build 17763 미만, 32-bit process, 또는 다른 machine(`x86`, `ARM`) | 미지원, fail-closed | 추정하지 않음 |
| 기타 OS | 미지원, fail-closed | 이 계층의 범위 밖 |

두 지원 machine의 번호가 같은 것은 Linux 5.1 이후 새 syscall에 공통 번호를
부여하는 관례 때문이지만, 구현은 그 관례에 기대지 않고 machine별 표로
고정합니다. arm64는 x86_64와 같은 보장 수준을 가집니다: 같은 `RESOLVE_*`
조합, 같은 생성 flag, 같은 no-fallback 규칙, 같은 capability probe, 같은
rollback 증거를 사용합니다. `struct open_how`와 `RESOLVE_*` 값은 architecture와
무관하고, `O_*` 값은 architecture마다 다르므로 항상 Python `os` 상수에서
가져옵니다. kernel이 `openat2`를 제공하지 않으면(Linux 5.6 미만 등) 첫 쓰기
전의 read-only capability probe가 실패하고 apply는 fail-closed됩니다.

**macOS `O_NOFOLLOW_ANY` 쓰기.** macOS에는 `openat2`가 없으므로 retained
target-root descriptor 기준 `openat`(`os.open(..., dir_fd=root_fd)`)에
`O_NOFOLLOW_ANY`를 결합합니다. 이 flag가 있으면 xnu는 lookup 중 처음 만나는
symlink에서 `ELOOP`로 실패합니다. Linux의 세 `RESOLVE_*` 보장과는 다음과 같이
대응합니다.

- `RESOLVE_BENEATH`: 모든 leaf가 `_require_flat_leaf`를 통과하므로(`/`,
  `..`, NUL 금지, `.`은 probe 전용) lookup은 retained root에서 시작하는 정확히
  한 component이고 root 밖으로 나갈 수 없습니다. 이는 구성에 의한 보장이므로
  macOS 26(Darwin 25)에만 있는 `O_RESOLVE_BENEATH`는 쓰지 않습니다. 그 bit는
  이전 kernel에서 내부 `FMARK`와 값이 같습니다.
- `RESOLVE_NO_SYMLINKS`: `O_NOFOLLOW_ANY`가 symlink leaf를 거부하며, 중간
  component에 있는 symlink도 거부합니다. 배타 생성(`O_CREAT | O_EXCL`)은
  symlink leaf를 따라가지 않고 `EEXIST`로 실패합니다.
- `RESOLVE_NO_MAGICLINKS`: 해당 없음. magic link는 Linux procfs 개념이며
  macOS에는 없습니다.

xnu는 `O_NOFOLLOW_ANY`와 `O_NOFOLLOW`를 함께 주면 `EINVAL`을 반환하므로,
macOS primitive는 호출자가 넘긴 `O_NOFOLLOW`를 `O_NOFOLLOW_ANY`로 바꿔 넘기고
둘을 결합하지 않습니다. Darwin 20 미만 kernel은 모르는 bit를 무시하고 symlink
leaf를 따라갈 수 있으므로 kernel 버전 gate(`platform.release()`의 Darwin major
20 이상)는 최적화가 아니라 안전 요건입니다. Python이 `os.O_NOFOLLOW_ANY`를
노출하면(CPython 3.10+, macOS 11+ SDK 빌드) 그 값이 고정값 `0x20000000`과
같아야 하며, 다르면 fail-closed합니다. 노출하지 않으면 고정값을 씁니다. 첫 쓰기
전 read-only probe는 `.`을 같은 primitive로 다시 열어 retained root와 같은
device/inode인지 확인하고, 모든 macOS에서 SIP로 보호되는 symlink인 `/etc`를
`O_NOFOLLOW_ANY`로 열어 `ELOOP`가 나는지 확인해 kernel이 flag를 실제로
지키는지를 버전 문자열과 별도로 검증합니다(`/etc`가 symlink가 아니면
fail-closed). 그 밖의 생성 flag, no-fallback, digest·inode·
`st_nlink` rollback 증거는 Linux와 같습니다.

Linux는 쓰기 후 readiness 검사와 retained-root Git 검사에
`/proc/self/fd/<root_fd>` magic link를 씁니다. macOS에는 procfs가 없으므로
`fchdir(root_fd)`로 process working directory를 retained root vnode에 맞춘 뒤
`.`에 대해 같은 두 검사를 실행하고, 끝나면 원래 working directory로
되돌립니다. 그동안 target root 안의 무엇도 상대 경로로 해석되지 않게 합니다.
빈 항목이나 상대 경로인 `sys.path` 항목은 빼 두어 target 파일이 module import
대상이 되지 않게 하고, `PATH`는 창에 들어가기 전에 확정한 절대경로 git의
디렉터리와 원래의 절대경로 항목만으로 고정합니다. git은 원래 `PATH`(설정되지
않았으면 `os.defpath`)의 **절대경로 항목 안에서만** 찾습니다. installer는 흔히
target 안에서(`--target-root .`) 실행되므로 창에 들어가기 전의 working
directory도 신뢰하지 않습니다.
installer와 readiness checker가 모두 `git`을 이름으로 실행하므로, 이 고정이
없으면 `PATH`의 빈 항목·`.`·상대 경로 항목 때문에 target root에 심어진 `git`이
실행될 수 있습니다. git을 확정할 수 없으면 창에 들어가지 않고 fail-closed됩니다.
끝나면 `PATH`도 원래 값(설정되지 않았던 경우 미설정)으로 되돌립니다. 원래 working directory를 읽을 수
없으면 되돌릴 수 없으므로 fail-closed되어 rollback됩니다. readiness 구현은 받은 경로를 즉시 `resolve()`하고 Git은 working
directory에서 시작하므로, 두 검사가 retained 디렉터리를 가리키는 방식은 Linux
magic link와 같습니다. 성공 직전의 pathname identity 재확인도 그대로
수행됩니다.

repair, update, uninstall, synchronization은 installer의 Linux `openat2`
primitive를 직접 사용하므로 macOS에서는 기존처럼 fail-closed됩니다. 이미 설치된
artifact를 분류하는 단계에서 Linux 전용 gate에 거절되므로 lock 획득과 쓰기 전에,
dry run에서도 멈춥니다. macOS 지원은 이 installer의 apply에만 해당합니다.

**Windows `NtCreateFile` 쓰기.** Windows에는 `openat2`도 `O_NOFOLLOW_ANY`도
없고, Python `os.open`은 디렉터리를 열지도 `dir_fd`를 받지도 못합니다. 그래서
target root를 `CreateFileW`(`FILE_FLAG_BACKUP_SEMANTICS |
FILE_FLAG_OPEN_REPARSE_POINT`)로 연 retained 디렉터리 HANDLE을 기준으로 ntdll
`NtCreateFile`을 호출합니다. `OBJECT_ATTRIBUTES.RootDirectory`는 그 HANDLE,
`ObjectName`은 flat leaf 하나, `Attributes`는 `OBJ_CASE_INSENSITIVE |
OBJ_DONT_REPARSE`입니다. 구조체 layout(`UNICODE_STRING` 16, `OBJECT_ATTRIBUTES`
48, `IO_STATUS_BLOCK` 16 bytes, 64-bit)과 상수는 mingw-w64 헤더와 phnt,
Microsoft Learn을 근거로 코드 주석에 남겼습니다. `OBJ_DONT_REPARSE`의 값은
`0x00001000`입니다. Linux의 세 `RESOLVE_*` 보장과는 다음과 같이 대응합니다.

- `RESOLVE_BENEATH`: leaf는 `_require_flat_leaf`에 더해 Windows leaf 규칙을
  통과해야 합니다. `:`(alternate data stream), `<>"|?*`, 제어 문자, 끝의 `.`·
  공백, `CON`·`NUL`·`COM1`·`LPT1` 같은 예약 장치 이름(확장자가 있어도)을
  거부하므로 이름은 retained root에서 시작하는 한 component입니다.
- `RESOLVE_NO_SYMLINKS`: `OBJ_DONT_REPARSE`는 leaf 자체가 reparse point(symlink,
  junction, mount point)이면 `STATUS_REPARSE_POINT_ENCOUNTERED`(`0xC000050B`)로
  open을 실패시킵니다. Microsoft는 flag를 문서화하지만 마지막 component에 대한
  효과는 명시하지 않으므로, 첫 쓰기 전 read-only probe가 모든 Windows 10/11
  system drive에 있는 `Documents and Settings` junction을 이 flag로 열어
  `0xC000050B`를 요구합니다. flag를 따르지 않는 kernel은 junction을 따라가 열기에
  성공하므로 fail-closed됩니다. 열린 모든 leaf는 `FILE_ATTRIBUTE_REPARSE_POINT`와
  directory 여부도 다시 확인합니다. 배타 생성(`FILE_CREATE`)은 이미 있는 이름
  (symlink·대소문자만 다른 이름 포함)에 `STATUS_OBJECT_NAME_COLLISION`으로
  실패합니다.
- `RESOLVE_NO_MAGICLINKS`: 해당 없음. magic link는 Linux procfs 개념입니다.

`OBJ_DONT_REPARSE`의 최소 Windows 버전은 어떤 1차 자료에도 없으므로 버전
추정에 기대지 않습니다. 이 flag를 모르는 kernel은 `STATUS_INVALID_PARAMETER`를
돌려주며, 이는 fail-closed이고 flag 없이 재시도하지 않습니다. gate는
`FileDispositionInfoEx` POSIX 삭제와 `FileIdInfo`를 위해 Windows 10 1809(build
17763) 이상을 요구하며, manifest 호환 shim이 바꾸지 않는 ntdll `RtlGetVersion`으로
판정합니다. layout이 64-bit 기준이므로 64-bit Python만 지원합니다. probe는 target
root의 volume이 `FILE_SUPPORTS_POSIX_UNLINK_RENAME`을 지원하는지도 확인하므로,
rollback이 구조적으로 불가능한 FAT·exFAT 같은 volume에서는 쓰기 전에
fail-closed됩니다.

retained root HANDLE은 `FILE_SHARE_DELETE` 없이 열리므로 apply 동안 root
pathname을 rename하거나 삭제할 수 없습니다. 각 artifact HANDLE은
`FILE_SHARE_WRITE` 없이 유지되어 다른 process가 그 파일에 쓸 수 없습니다.
identity는 `FileIdInfo`(volume serial과 128-bit file ID), hard link 수는
`FileStandardInfo.NumberOfLinks`로 확인하고, digest는 retained HANDLE에서 명시적
offset으로 읽습니다. 쓰기 후 readiness 검사와 Git 검사는 working directory를
바꾸지 않고, `GetFinalPathNameByHandleW`가 retained HANDLE에 대해 돌려준 경로
(`\\?\` 접두사 제거)로 실행합니다. root를 rename할 수 없고, NTFS는 하위에 열린
handle이 있는 상위 디렉터리의 rename도 거부하므로(Windows 11 NTFS에서 확인) 그
경로는 검사 동안 같은 디렉터리를 가리킵니다. 이는 파일 시스템 동작에 기대는
것이므로, 성공 직전에 pathname을 같은 reparse·directory 규칙으로 다시 열어
retained HANDLE과 file ID가 같은지 재확인합니다.

설치 전 검사가 "경로에 symlink가 없어야 한다"고 요구하는 곳(project-local
authority 경로, 계획된 artifact 경로와 그 부모)은 Windows에서 `Path.is_symlink()`가
보지 못하는 junction을 포함한 모든 reparse point를 link로 취급합니다. junction은
권한 없이 만들 수 있기 때문입니다.

Windows의 `CreateProcess`는 실행 파일 이름만 받으면 `PATH`보다 먼저 호출한
process의 current directory를 찾고, `PATH`의 빈 항목·`.`·상대 경로 항목도 그
directory 기준으로 해석합니다. installer와 readiness checker는 `git`을 이름으로
실행하고, installer는 흔히 target 안에서(`--target-root .`) 실행되므로, Windows
실행에서는 설치 전 검사를 포함한 처음부터 `NoDefaultCurrentDirectoryInExePath`를
설정하고 `PATH`를 절대경로 항목만으로 줄이며, 그 안에 `git.exe`가 없으면
fail-closed합니다. 이 설정은 installer process가 끝날 때까지 유지됩니다.

installer는 harness의 작업 트리 파일을 pinned commit의 blob과 byte 단위로
비교합니다. Git for Windows의 기본값 `core.autocrlf=true`로 clone하면 text
파일이 CRLF로 바뀌어 dry run부터 거부되므로, **Windows에서 harness는
`git clone -c core.autocrlf=false ...`처럼 CRLF 변환 없이 clone해야 합니다.**

repair, update, uninstall, synchronization은 Windows에서도 지원하지 않습니다.
이 스크립트들은 `fcntl`을 import하므로 Windows에서는 시작 단계에서 실패하고,
어떤 쓰기도 하지 않습니다. installer를 import하지만 `fcntl`은 쓰지 않는
`attest_embedded_harness_baseline.py`, `attest_target_project_pilot_refresh.py`,
`check_policy_binding_drift.py`는 Windows에서 명시적으로 거부 메시지와 함께
exit `1`로 끝납니다. Windows 지원은 이 installer의 apply에만 해당합니다.

설치 입력을 준비하기 전에 이 host에서 apply가 가능한지 다음 read-only
모드로 확인할 수 있습니다.

    python3 scripts/install_embedded_harness.py \
      --check-apply-platform --target-root PATH

이 모드는 설치 입력을 받지 않고(함께 주면 인자 오류), apply와 **같은**
플랫폼 gate와 capability probe(Linux `openat2`, macOS `O_NOFOLLOW_ANY`, Windows
`NtCreateFile`)만
`--target-root`에 대해 실행합니다.
입력 검증, Git 호출, lock 획득, 쓰기는 하지 않습니다. 결과는 다음 JSON입니다.

- `mode`: `embedded-harness-apply-platform-check`
- `apply_platform_supported`: gate와 probe가 모두 통과했는지
- `sys_platform`, `machine`: 판정에 쓴 host 값
- `openat2_syscall_number`: 표의 번호, 미지원이거나 macOS·Windows이면 `null`
- `capability_probe`: `passed`, `failed`, 또는 gate에서 거절되어 `not-run`
- `reason`: 미지원 사유, 지원이면 `null`
- macOS에서만 추가되는 키: `kernel_release`(`platform.release()` 값),
  `o_nofollow_any_flag`(사용할 flag 값, 미지원이면 `null`)
- Windows에서만 추가되는 키: `windows_build`(`RtlGetVersion` build 번호),
  `obj_dont_reparse_flag`(사용할 flag 값, 미지원이면 `null`)

exit status는 지원이면 `0`, 미지원이면 `2`(JSON 출력), 인자 오류나 열 수 없는
`--target-root`이면 `1`(JSON 없음)입니다. installer module을 import할 수 없는
host에서도 JSON 없이 `1`로 끝나므로, 호출자는
JSON 없는 `1`을 "지원을 확인하지 못함"으로 다루고 apply를 시도하지 않아야
합니다. `apply_platform_supported: true`는 apply의 필요조건일 뿐 성공을
보장하지 않습니다. 입력·provenance·target 전제조건·충돌·lock은 여전히 실제
실행 시점에 검사됩니다. 이 결과는 host에 따라 달라지므로 결정적 installation
report에 포함하지 않습니다.

### 별도 exact-byte 재비교가 새로운 증거를 주지 않는 경우

위 post-write 검증(1번, "기록된 모든 바이트가 계획된 digest와 일치")은
이미 retained fd로 다시 읽어 확인하는 독립적 재검증이며, apply가 주장하는
결과를 그대로 믿지 않습니다. 따라서 **같은 agent 세션이 같은 harness
commit·같은 입력 체인·수정되지 않은 installer/updater 코드로 이미 완료된
apply 결과를, 별도의 fresh isolated worktree에 다시 clone해 19개(또는
해당 artifact 수)를 하나씩 다시 hash 비교하는 것은 새로운 독립 증거를
만들지 않습니다** — 위 1번 검증과 정확히 같은 invariant를 같은 코드
경로로 다시 확인할 뿐입니다. 이 재비교를 별도 evidence 항목으로 보고하지
않아도, apply report의 post-write 검증 결과와
[core/VALIDATION.md](../core/VALIDATION.md)의 focused/broad validation
증거만으로 충분합니다.

독립적인 fresh-worktree 재현이 실제로 새 증거가 되는 경우는 다음과
같습니다.

- `install_embedded_harness.py`나 `update_embedded_harness.py` 자신의
  로직이 이번 변경에서 수정되어, 그 새 코드가 올바르게 동작하는지
  확인해야 할 때 — 이는 이미 해당 코드의 focused/broad test가 다루는
  영역이며, 실제 target에 대한 별도 재설치를 추가로 요구하지 않습니다.
- CI([core/VALIDATION.md](../core/VALIDATION.md)의 독립 evidence layer)나
  사용자의 manual verification처럼, 애초에 같은 agent 세션과 다른
  독립적 실행 환경에서 같은 결과가 재현되는지 확인하는 경우 — 이는
  같은 반복이 아니라 다른 evidence layer이므로 여전히 유효합니다.

### Concurrency and rollback threat model

apply는 read-only preflight 뒤, capability probe와 첫 쓰기 전에 retained
target-root fd에 nonblocking `fcntl.flock(LOCK_EX | LOCK_NB)`를 획득합니다.
Windows에서는 root의 volume serial과 file ID로 이름을 정한 `Global\` named
mutex를 대기 없이(`WaitForSingleObject(..., 0)`) 획득하는 것이 같은 역할입니다.
이는 다른 installer, upgrade, synchronization, repair, migration, uninstall
계층이 같은 protocol을 따르도록 하는 재사용 가능한 **협력적** 직렬화
seam입니다. lock은 mandatory isolation이 아니며, 이를 무시하는 동일 권한
프로세스에 대한 kernel-enforced 배제를 주장하지 않습니다. lock 획득 실패나
지원 불가는 쓰기 전에 fail-closed되며 report의 `concurrency_control`에
기록됩니다.

rollback은 각 flat leaf를 플랫폼 primitive(Linux `openat2`, macOS
`O_NOFOLLOW_ANY`, Windows `NtCreateFile`)로 재검증하고 retained fd의 regular-file,
device, inode와 일치할 때만 즉시 pathname deletion을 요청합니다. 검증 시점에
대체 inode, symlink, missing name, hard link, digest drift, root identity drift가
보이면 더 이상 삭제하지 않고 `rollback_completed=false`로 종료합니다.
unlink 뒤 retained fd의 `st_nlink == 0`을 요구하므로 외부 hard link가 있으면
완전 정리를 주장하지 않습니다. 이는 협력적 lock 모델에서 달성 가능한
진실한 cleanup 증거입니다. 마지막 inode 비교와 unlink 사이의 lock을 무시한
동일 권한 actor의 교체에 대한 무조건적 보존이나 compare-and-unlink 원자성은
주장하지 않습니다. Windows는 leaf를 다시 열어 file ID를 비교한 바로 그
HANDLE에 `FileDispositionInfoEx(DELETE | POSIX_SEMANTICS)`로 삭제를 요청하므로,
삭제되는 이름은 검사한 파일과 같습니다. 그 뒤 retained HANDLE의
`NumberOfLinks == 0`을 요구하는 것은 `st_nlink == 0`과 같은 증거입니다.

## Exit status

- `0`: 유효한 unblocked dry run, 또는 성공적으로 완료된 설치
- `2`: 남은 쓰기가 없는 유효한 blocked 결과, 또는 완전히 rollback된
  post-write 실패
- `1`: 잘못된 인자, malformed 입력, 계약 위반, 복구 불가능한 내부 실패

유효하지 않은 입력은 성공 형태의 report를 출력하지 않습니다. rollback을
완료하지 못한 경우에만 예외적으로 사실대로 기록된 `rolled-back` report를
출력하면서 exit status는 `1`로 유지합니다.

## Report 계약

report 계약은
[schemas/embedded-harness-installation-report.schema.json](../schemas/embedded-harness-installation-report.schema.json)이
정의하며, 다음을 인코딩합니다: schema version, mode와 operation, dry-run
여부, source 문서 canonical digest, harness provenance, target identity와
예상 base, 선택된 agent, 정확한 계획 산출물 경로와 SHA-256 digest, blocked
conflict, 가능한 경우의 readiness 결과, writes attempted/completed,
rollback attempted/completed, 최종 result, target 소유권, no deployment,
no target Git commit/push/PR, no automatic upgrade.

schema invariant는 불가능한 조합을 거부합니다. 예를 들어
`writes_completed=false`인 `installed`, `READY`가 아닌 readiness를 가진
`installed`, 쓰기를 수행한 dry run, 남은 쓰기가 있는 `blocked`, 설치
성공을 주장하는 `rolled-back`, 선택된 agent의 `*_ready`가 `true`가 아닌
성공 설치는 모두 schema에서 거부됩니다.

## Readiness 계약과의 관계

이 installer는
[docs/DIRECT_AGENT_READINESS.md](DIRECT_AGENT_READINESS.md)의 readiness
계약과 readiness report schema를 **변경하지 않습니다.** 설치 후 검증은
기존 readiness 구현을 그대로 실행합니다. symlink containment, Markdown
구조적 link 규칙, canonical marker 규칙, placeholder 부재, aggregate
readiness invariant는 이 작업에서 약화되지 않았습니다.

## 사용법

    python3 scripts/install_embedded_harness.py \
      --harness-root PATH \
      --target-root PATH \
      --adaptation-plan PATH \
      --bootstrap-plan PATH \
      --pilot-evaluation PATH \
      --installation-request PATH

실제 설치는 명시적으로 `--apply`를 추가할 때만 수행됩니다. 설치 입력 없이
이 host의 apply 지원 여부만 확인하려면 `--check-apply-platform --target-root
PATH`를 사용합니다(위 "지원 플랫폼과 apply 사전 확인").
