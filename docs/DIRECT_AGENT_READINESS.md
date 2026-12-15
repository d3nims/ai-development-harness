# Direct-agent Readiness

이 문서는 target-project 소유 direct-agent readiness 계약과, 이를 구현하는
읽기 전용 readiness checker의 계약을 소유합니다. 새로운 정책 owner가
아니라 기존 안전·검증·전달 정책 위에서 **"target repository가 direct-agent
사용을 시작해도 되는가"**만 판단합니다. 이 문서는
[PROJECT_RULES.md](../PROJECT_RULES.md),
[core/SECURITY_BOUNDARIES.md](../core/SECURITY_BOUNDARIES.md),
[core/VALIDATION.md](../core/VALIDATION.md),
[core/DELIVERY.md](../core/DELIVERY.md)를 약화하거나 대체하지 않습니다.

## 두 실행 모드

이 저장소는 정확히 두 실행 모드를 구분합니다.

### 1. Embedded direct-agent mode (이 작업까지 부분 구현)

target repository 안에 agent entry point(`AGENTS.md`/`CLAUDE.md`), 안전
경계, 관련 context 링크, 검증 계약이 함께 존재합니다. 사용자는 별도의
중앙 프로세스 없이 그 저장소 안에서 Claude Code 또는 Codex를 열고 자연어로
작업을 직접 요청합니다. agent는 저장소 로컬 문서에서 규칙, context, 권한,
검증 방법을 스스로 발견합니다. 고위험 동작(Ready, merge, branch deletion,
deployment, credential 변경, repository 설정 변경)은 별도로 승인되기
전까지 차단된 상태로 유지됩니다.

이 문서와 아래 readiness checker는 이 모드를 **판정**할 뿐, 아직 다음을
수행하지 않습니다.

- 실제 target repository에 harness를 설치하거나 렌더링하는 installer
- 자연어 요청을 대신 해석하는 별도 parser나 reasoning 계층
- Claude Code/Codex 프로세스를 직접 실행하거나 감독하는 러너

### 2. Central orchestrator mode (미구현)

미래의 외부 러너가 여러 target repository에 걸쳐 agent 실행을 호출하고
감독합니다. 이 저장소는 이 모드를 아직 구현하지 않았으며, 이 작업의 범위도
아닙니다.

## Readiness가 의미하는 것과 의미하지 않는 것

policy와 planning 문서(예: adaptation manifest, bootstrap/adoption plan,
pilot-record 계약)가 존재한다는 사실만으로 direct-agent 사용이 준비된
것은 아닙니다. 그 문서들은 **아직 실행 가능한 harness가 아닙니다.** target
repository는 아래 readiness 계약을 만족해야 direct-agent 사용이 준비된
것으로 간주됩니다.

이 readiness 계약은 **구조**(문서가 연결되고 마킹되어 있는가)만 검증하며,
그 문서가 실제로 작업 중 읽히거나 실행됐는지는 증명하지 않습니다. target이
구조적으로 `READY`이면서 동시에 설치된 정책 층 일부가 실제로는 한 번도
쓰이지 않을 수 있습니다. task-run observability 층에 한해 그 구조-대-흔적
간극을 읽기 전용으로 보여주는 도구는
[docs/HARNESS_TASK_RUN_ACTIVITY.md](HARNESS_TASK_RUN_ACTIVITY.md)가,
설치된 정책이 실제로 어디서 행사되는지에 대한 선언과 그 선언의 drift 대조는
[docs/HARNESS_POLICY_BINDING.md](HARNESS_POLICY_BINDING.md)가 소유합니다.

## Readiness 계약(v1, 교정됨)

읽기 전용 checker(`scripts/check_target_agent_readiness.py`)는 직접
공급된 `--target-root` 디렉터리 안의 파일만 읽으며, 파일을 쓰거나
network에 접근하지 않습니다. Git repository identity를 positively
검증하기 위해 fixed-argument, non-shell, network-free, read-only Git
subprocess 호출(`git -C <target-root> worktree list --porcelain -z`)
하나를 수행합니다. 그 호출이 실패할 때만(`-z`가 없는 Git 2.36 미만 포함)
fallback 호출 하나(`git -C <target-root> rev-parse --show-toplevel
--absolute-git-dir --git-common-dir`)를 더 수행하며, 그 외의 subprocess나
다른 Git subcommand는 호출하지 않습니다. fallback은 줄바꿈으로 구분된
worktree 기록을 해석하지 않고, target 안의 `.git` 디렉터리에 repository를
둔 main work tree일 때만 통과시킵니다. linked worktree와 Git 디렉터리가
target 밖에 있는 repository(`--separate-git-dir`, submodule)는 거부합니다
(fail-closed). 이 Git
호출들만이 target root 밖의 Git metadata(linked worktree의 실제 gitdir,
global/system Git 설정 등)에 접근할 수 있으며, checker 자신의 Python
코드는 그 결과 외에 target root 밖의 어떤 파일도 직접 열지 않습니다. checker가 직접 읽는 모든 파일(entry adapter,
`PROJECT_RULES.md`, 그 문서가 링크하는 safety/validation/delivery
문서)은 읽기 전에 resolve되어 **resolved target root 안에 있는지**
확인됩니다. target root 밖으로 resolve되는 symlink(또는 그 경로에 있는
다른 파일)는 절대 읽지 않고, 존재하지 않는 것으로 취급하며, 그 파일
내용이나 resolve된 외부 경로를 diagnostic에 노출하지 않습니다.

target 전체가 `READY`이려면 아래 공유 요구사항을 모두 만족해야 합니다.

1. **valid target Git repository identity**: `<target-root>`가 실제
   등록된(registered) Git repository 또는 worktree의 root로 positively
   검증됩니다 — `git -C <target-root> worktree list --porcelain -z`가
   성공하고, 그 출력에 나열된 `worktree <path>` 항목 중 정확히
   `<target-root>`와 일치하는 것이 있어야 합니다. 단순히
   `<target-root>/.git` entry가 존재하는 것만으로는 충분하지 않습니다:
   복사되었거나 손상된 디렉터리는 Git 자신이 거부하는 비어 있는 `.git`
   디렉터리나 잘못된 gitdir 포인터를 가질 수 있습니다. 일반
   repository(`.git`이 디렉터리)와 worktree(`.git`이 파일)는 모두 이
   검증을 통과합니다. `<target-root>`가 다른 repository 안에 단순히
   nested된 디렉터리이거나, linked worktree의 `.git` 파일을 원본이
   여전히 존재하는 상태로 그대로 복사한 디렉터리인 경우에는 `worktree
   list`가 그 디렉터리 자신의 경로를 나열하지 않으므로 거부됩니다.
2. **supported agent entry points**: `AGENTS.md`(Codex) 또는
   `CLAUDE.md`(Claude Code) 중 최소 하나가 target-root 최상위에 존재하고,
   target root 안으로 resolve되며, 비어 있지 않습니다
   (`checks.agent_entry_points_present`, `checks.claude_entry_present`,
   `checks.codex_entry_present`로 개별 기록됩니다 — **entry-file 존재
   여부이지 그 자체로 agent가 준비되었다는 뜻은 아닙니다.** 아래
   "agent별 readiness" 참고).
3. **authoritative top-level rule entry**: `PROJECT_RULES.md`가
   target-root 최상위에 존재하고, target root 안으로 resolve되며, 비어
   있지 않습니다.
4. **rule entry가 entry point에서 발견 가능**: 존재하는 각 entry
   adapter 본문의 markdown link 중 최소 하나가 top-level
   `PROJECT_RULES.md`를 **정확히** 가리켜야 합니다
   (`checks.claude_rule_entry_referenced`/`checks.codex_rule_entry_referenced`로
   개별 기록됩니다). 판정은 markdown link `text`·`TARGET` 쌍에서 link
   target 문자열을 추출하고(`#fragment`는 제거), `TARGET`이 문자열로 정확히
   `PROJECT_RULES.md`와 같은지만 확인하는 단일 결정론적 규칙입니다 —
   substring 포함이나 `\bPROJECT_RULES\.md\b` 같은 word-boundary 정규식은
   사용하지 않습니다. `OLD_PROJECT_RULES.md`, `PROJECT_RULES.md.backup`,
   `MY_PROJECT_RULES.md`, `docs/PROJECT_RULES.md`는 모두 실제
   `PROJECT_RULES.md`라는 substring을 포함하지만 정확히 일치하지 않으므로
   유효한 참조로 인정되지 않습니다(`PROJECT_RULES.md.backup`의 경우 `d`와
   `.` 사이에는 word boundary가 존재하고, `OLD_PROJECT_RULES.md`의 경우
   `_`가 `\w`이므로 word boundary가 존재하지 않아, word-boundary 정규식은
   두 경우를 서로 다르게 — 그리고 둘 다 틀리게 — 처리하게 됩니다. 이런
   불일치를 피하기 위해 문자열 완전 일치만 사용합니다).
5. **discoverable safety boundaries**: `PROJECT_RULES.md`가 경로에
   `security` 또는 `boundar`를 포함하는 markdown link를 가지고 있고, 그
   링크가 target root 안의 실제 존재하며 비어 있지 않은 파일을
   가리킵니다.
6. **declared focused validation path**: `PROJECT_RULES.md`가 경로에
   `valid`를 포함하는 markdown link를 가지고 있고(target root 안), 그
   문서가 `<!-- direct-agent-readiness:focused-validation=true -->`
   canonical marker를 선언합니다(아래 "Canonical readiness marker"
   참고).
7. **broad-validation handling**: 같은 validation 문서가
   `<!-- direct-agent-readiness:broad-validation=VALUE -->`를 선언하며
   `VALUE`는 `required`/`conditional`/`not-applicable` 중 하나입니다.
   broad gate가 실제로 존재해야 한다는 뜻이 아니라, broad validation의
   취급이 구조화된 형태로 명시적으로 선언되어 있어야 한다는 뜻입니다.
8. **explicit high-risk approval boundaries**: `PROJECT_RULES.md`가
   경로에 `deliver`를 포함하는 markdown link를 가지고 있고(target root
   안), 그 문서가
   `<!-- direct-agent-readiness:ready-approval=user-controlled -->`와
   `<!-- direct-agent-readiness:merge-approval=user-controlled -->`를
   모두 선언합니다.
9. **no unresolved installation placeholders**: 검사된 모든 파일(entry
   adapter, `PROJECT_RULES.md`, 위에서 발견된 세 linked 문서)에
   `{{PLACEHOLDER}}` 형태의 미해결 placeholder가 없습니다.
10. **no contradictory authority declarations**: `AGENTS.md`와
    `CLAUDE.md`가 모두 존재할 경우, 둘 다 같은 `*_RULES.md` 형태의
    top-level rule 파일명을 참조해야 합니다. 서로 다른 rule 파일을
    참조하면 모순으로 판정합니다.
11. **no root-escaping symlinks**(`checks.no_root_escaping_symlinks`):
    entry adapter, `PROJECT_RULES.md`, 또는 그 문서가 링크하는
    safety/validation/delivery 문서 중 어느 하나라도 target root 밖으로
    resolve되면, 다른 agent 경로나 다른 조건이 그 자체로는 충분해
    보여도 전체 결과를 fail-closed로 `NOT_READY`로 만듭니다. 특정
    keyword와 일치하는 markdown link가 여럿 있을 때, 그중 하나라도
    target root를 벗어나면 같은 category의 다른 유효한 link가 있어도
    그 category는 실패로 판정됩니다. root를 벗어나는 symlink는
    부분적으로 조용히 무시할 수 있는 결함이 아니라 그 자체로 이상
    신호이기 때문입니다. **root 포함 여부는 파일 존재 여부나 파일
    타입 확인보다 먼저 검사됩니다.** 후보 경로는 존재 여부와 무관하게
    (non-strict) resolve되어 target root 밖으로 나가는지부터
    확인하고, 그 다음에만 `is_file()`을 확인합니다. 그렇지 않으면
    target root 밖의 symlink된 디렉터리를 경유하되 마지막 파일명은
    실제로 존재하지 않는 경로가 "그냥 없는 파일"로 조용히 처리되어
    escape 자체가 은폐될 수 있습니다 — 이 순서 보장으로 그런 경로도
    항상 escape로 탐지됩니다.

하나라도 만족하지 않으면 결과는 `NOT_READY`이며, 실패한 항목마다
actionable한 diagnostic 문자열이 함께 출력됩니다. diagnostic은 실패한
검사 항목과 대상 파일명만 설명하며 파일 내용이나 resolve된 외부 경로를
노출하지 않습니다.

### Canonical readiness marker

focused validation, broad-validation handling, Ready 승인, merge 승인 네
가지는 자연어 keyword 존재("focused", "broad", "Ready", "merge"가 문서
어딘가에 있다는 사실)만으로 선언된 것으로 간주하지 않습니다. 문서가
"Never perform focused validation or broad validation." 이나 "Agents may
mark Ready and merge without approval." 처럼 명시적으로 안전하지 않은
정책을 서술해도, 그 문장에 해당 keyword가 들어 있다는 이유만으로 `READY`가
되지 않습니다.

대신 checker는 정확히 하나의 canonical, 기계가 읽을 수 있는 marker
형식만 신뢰합니다.

    <!-- direct-agent-readiness:KEY=VALUE -->

- HTML comment이므로 렌더링된 Markdown에는 보이지 않고, 문서의 서술형
  정책 텍스트를 복제하거나 대체하지 않습니다.
- `KEY`와 `VALUE`는 `[a-z][a-z-]*` 형태의 소문자·하이픈 토큰만 허용합니다.
- 한 줄에 정확히 하나의 marker만 선언합니다(줄 앞뒤 공백은 허용).
- 자연어 negation, 동의어, 여러 문구 변형을 인식하지 않습니다 — 정확히
  이 형식과 아래 정의된 `KEY`/`VALUE`만 인식합니다.

정의된 `KEY`와 유효한 `VALUE`:

| `KEY`                | 유효한 `VALUE`                              | 위치              |
| --- | --- | --- |
| `focused-validation`  | `true`                                      | validation 문서   |
| `broad-validation`    | `required` / `conditional` / `not-applicable` | validation 문서   |
| `ready-approval`      | `user-controlled`                           | delivery 문서     |
| `merge-approval`      | `user-controlled`                           | delivery 문서     |

판정 규칙:

- **누락**: marker 줄이 전혀 없으면 해당 `KEY`는 선언되지 않은 것으로
  취급되어 `NOT_READY`입니다.
- **malformed**: marker 정규식과 정확히 일치하지 않거나(예: 오타, 다른
  구분자) `VALUE`가 표에 정의된 값이 아니면, 그 marker는 존재하지 않는
  것과 동일하게 취급됩니다 — "거의 맞는" 값을 근사 매칭하지 않습니다.
- **중복**: 같은 `KEY`가 같은 문서에 여러 번 나타나고 `VALUE`가 모두
  같으면 정상입니다. `VALUE`가 서로 다르면(예: 한 줄은
  `ready-approval=user-controlled`, 다른 줄은
  `ready-approval=agent-controlled`) **모순**으로 판정되어
  `NOT_READY`이며, 어느 값도 신뢰하지 않습니다.
- marker는 target root 안에서 이미 발견된 linked 문서 안에서만
  검사되며, root 포함 여부 확인(위 11번 항목)을 그대로 통과한 파일에만
  적용됩니다. marker 자체는 secret이나 개인정보를 담을 수 없는 고정
  ASCII 토큰이며, marker 검사는 target root 밖의 어떤 파일도 읽지
  않습니다.
- **fenced code block 안의 marker는 선언으로 인정되지 않습니다.**
  backtick(`` ` ``) 3개 이상 또는 tilde(`~`) 3개 이상으로 시작하는(줄 앞
  0~3칸 들여쓰기까지 허용) fence 안에 있는 marker 줄은 예시로 간주되어
  무시됩니다. **유효한 닫는 fence**는 (a) 여는 fence와 같은 문자를
  사용하고, (b) 여는 fence 이상의 길이를 가지며, (c) fence 문자 뒤에
  공백/tab 외의 다른 문자가 전혀 없어야 합니다. 세 조건 중 하나라도
  어긋나면(예를 들어 fence 문자 뒤에 다른 텍스트가 붙은
  `` ```not-a-close ``와 같은 줄) 그 줄은 fence를 닫지 못하고, fence는
  열린 상태로 계속되며 그 줄 자체와 그 뒤에 오는 marker도 여전히
  무시됩니다. 유효하게 닫는 fence가 전혀 없는 경우 문서 끝까지 fence
  안으로 취급됩니다(unterminated fence). 이 판정은 backtick/tilde fence
  여닫힘 규칙만 구현한 최소한의 줄 단위 스캐너이며, 범용 Markdown
  파서가 아닙니다. 같은 fence-aware 텍스트 뷰는 marker 검사뿐 아니라
  구조적 markdown link 탐색(AGENTS.md/CLAUDE.md의 rule entry 참조,
  `PROJECT_RULES.md`의 safety/validation/delivery 링크)에도 동일하게
  적용됩니다 — fenced 예시 안에만 존재하는 link는 어떤 readiness
  판정에도 기여하지 않습니다. placeholder 탐지 등 그 밖의 텍스트
  스캔에는 적용되지 않습니다.
- **이미 열려 있는 outer HTML comment 안에 중첩된 marker-형태 줄은
  선언으로 인정되지 않습니다.** marker 자체가 HTML comment이므로,
  marker 파싱은 link 탐색용 inert-context stripper(모든 comment를
  무조건 제거)를 통과시키지 않고 별도의 marker-전용 scanner를
  사용합니다. 이 scanner는 문서 안의 모든 top-level `<!-- ... -->`
  구간을 찾아(첫 번째로 나중에 나오는 `-->`가 그 comment를 닫는다는,
  실제 렌더러가 중첩된 `<!--`를 처리하는 것과 동일한 규칙 — HTML
  comment는 중첩되지 않습니다), 각 구간이 **정확히 하나의 canonical
  marker 줄로만 이루어져 있을 때만** 그 구간을 그대로 살아있는
  declaration으로 남깁니다. 구간 안에 marker 외의 다른 텍스트가
  있거나(즉 그 marker가 더 큰 outer comment의 일부로 렌더링되는
  경우), 또는 구간이 unterminated로 문서 끝까지 확장되는 경우, 그
  구간 전체가 무시됩니다. 이 상태에서 무시된 marker는 중복·모순
  판정에도 전혀 참여하지 않습니다(애초에 marker 목록에 포함되지
  않으므로). outer comment 없이 단독으로 열리고 닫히는 canonical
  marker는 항상 그대로 유효합니다. 이 규칙은 opener와 closer가 한
  줄에 있는 경우, 서로 무관한 여러 comment, 여러 줄에 걸친 comment,
  unterminated comment를 모두 다루는 의도적으로 좁고 줄 단위인
  규칙이며, 완전한 HTML이나 Markdown parser가 아닙니다.
- **구조적 link 탐색은 실제 Markdown link만 인식합니다.** fence
  외에도, 다음 세 가지 "inert context" 안에 있는 link-형태 텍스트는
  절대 살아있는 link로 인정되지 않습니다.
  - **inline code**: backtick을 **최대 연속 run(maximal run)** 단위로
    처리하는, 되추적(backtracking)이 없는 결정론적 scanner입니다.
    backtick N개의 maximal run으로 여는 구간은, 그 뒤 같은 줄에서
    처음으로 나타나는 **정확히 N개짜리 maximal run**으로만 닫힙니다 —
    N보다 짧거나 긴 run은 항상 구간의 content로 취급되어 통째로
    건너뛰며, 그 run의 prefix나 suffix 일부만 떼어 닫는 delimiter로
    쓰는 일은 없습니다(예: 두 backtick으로 연 구간 안에 한
    backtick짜리 run이나 세 backtick짜리 run이 있어도 그 run 전체가
    그대로 content로 남고, 구간을 조기에 닫지 않습니다). 정규식
    backreference(`(`+)...\1`) 기반 구현은 정확히 이 지점에서
    실패할 수 있습니다 — 전체 길이로 닫는 run을 찾지 못하면 정규식
    엔진이 여는 그룹을 더 짧은 길이로 되추적(backtrack)하고, 그 짧은
    길이가 실제로는 더 긴 run의 앞부분에 불과한 곳에서 우연히
    "닫힘"으로 매치될 수 있습니다(예: 바깥쪽이 backtick 한 개로
    여닫히고 그 안에 link 문법을 그대로 담은 문자열 뒤에 backtick
    두 개짜리 substring이 이어지는 경우 — 안쪽의 두 backtick은 전부
    content여야 하는데, 되추적 정규식은 그 두 backtick 중 하나만으로
    조기에 "닫힘"을 매치시켜 link가 그대로 노출되는 회귀가
    있었습니다). 이 scanner는 매 backtick 위치에서 maximal run
    길이를 한 번에 읽고 다시는 되돌아가지 않으므로 이런 case가
    발생하지 않습니다. 한 backtick, 두 backtick, 세 backtick(줄
    시작이 아니라 문장 중간에 쓰인 경우 — 줄 시작의 3개 이상
    backtick은 이미 fence 규칙이 별도로 처리하므로 서로 혼동되지
    않습니다) 모두 지원합니다. 여는 run에 대응하는 닫는 run이 같은
    줄 안에 전혀 없으면(unterminated) 그 여는 run은 그냥 평범한
    텍스트로 취급됩니다 — fence나 HTML comment처럼 "문서 끝까지
    확장"하지 않습니다. 한 줄을 넘어가는 inline code span은 지원하지
    않는 최소한의 규칙이며, 텍스트 길이에 선형인 한 번의 순회로
    끝나는 bounded scanner로, 범용 Markdown 파서가 아닙니다.
  - **HTML comment**: `<!-- ... -->`로 감싸인 구간이며, 한 줄 안에서
    닫히는 경우와 여러 줄에 걸쳐 닫히는 경우를 모두 지원합니다.
    **`<!--`로 열렸지만 문서 어디에도 닫는 `-->`가 없으면**, fence의
    unterminated 규칙과 마찬가지로 그 지점부터 문서 끝까지 전부
    inert로 취급됩니다. readiness marker 자체도 HTML comment이지만,
    link 탐색과 marker 파싱은 서로 다른 텍스트 뷰를 사용하는 별개의
    스캔이므로 이 규칙은 marker 파싱을 바꾸지 않습니다 — marker는
    항상 한 줄 안에서 열리고 닫히므로 이 구분과 실제로 상호작용하지
    않습니다.
  - **Markdown image destination**: `![alt](target)` 형태는 link가
    아니라 image이므로, 여는 `[` 바로 앞에 `!`가 있는 경우는 link
    패턴 자체가 매칭하지 않습니다(negative lookbehind).
  - **backslash로 escape된 link**: 여는 `[` 바로 앞에 연속된
    backslash(`\`) run의 길이가 **홀수**이면 그 `[`는 escape된
    것으로 간주되어 link 후보에서 제외됩니다 — Markdown이 이를 link가
    아니라 literal text로 렌더링하기 때문입니다. run의 길이가
    **짝수**(0 포함)이면 마지막 backslash는 그 바로 앞의
    backslash에 의해 스스로 escape되어 `[`까지 도달하지 못하므로,
    `[`는 escape되지 않은 것으로 취급되어 link 후보 자격을
    유지합니다. 판정은 `[` 바로 앞에 연속으로 이어지는 backslash만
    센 뒤 홀짝만 확인하는 단순한 역방향 스캔이며, 단일 문자
    negative lookbehind(`(?<!\\)`)는 사용하지 않습니다 — 그런
    lookbehind는 짝수 개의 backslash run도 잘못 거부하여 escape
    parity를 올바르게 모델링하지 못하기 때문입니다.

  이 세 규칙은 fence 규칙과 마찬가지로 AGENTS.md/CLAUDE.md의 rule
  entry 참조, `PROJECT_RULES.md`의 safety/validation/delivery 링크
  다섯 관계 모두에 동일하게 적용되는, 하나의 공유된 결정론적 텍스트
  뷰입니다. 범용 Markdown 파서나 외부 의존성을 추가하지 않고, 정규식
  기반의 좁은 규칙만 사용합니다.

이 marker 형식은 `schema_version: 1`과 함께 versionable하며, 향후
embedded installer가 대상 문서에 이 정확한 줄을 결정론적으로 생성하거나,
central orchestrator가 자연어 파싱 없이 grep으로 소비할 수 있도록
설계되었습니다.

### Agent별 readiness (`claude_ready`/`codex_ready`)

`claude_ready`와 `codex_ready`는 단순히 `CLAUDE.md`/`AGENTS.md`가
존재한다는 사실만 나타내지 않습니다. 각각은 다음 세 조건을 모두 만족할
때만 `true`입니다.

1. 해당 entry adapter가 target root 안에 존재하고 비어 있지 않다
   (`claude_entry_present`/`codex_entry_present`).
2. 해당 entry adapter가 `PROJECT_RULES.md`를 참조한다
   (`claude_rule_entry_referenced`/`codex_rule_entry_referenced`).
3. 위의 공유 필수 요구사항(Git 정체성, rule entry 존재, safety/validation/
   broad-validation/high-risk 선언, placeholder 부재, 모순 없음,
   symlink 탈출 없음)이 **모두** 충족된다.

entry adapter가 존재하지만 공유 요구사항이 하나라도 실패하면
`claude_ready`/`codex_ready`는 항상 `false`입니다 — target 전체가
`NOT_READY`인 상태에서 어느 agent 필드도 `true`가 될 수 없습니다. 이는
schema의 `allOf` 제약으로도 인코딩되어 있습니다.

반대 방향도 schema가 인코딩합니다: `result`가 `READY`이면
`claude_ready` 또는 `codex_ready` 중 **최소 하나는 반드시 `true`**여야
합니다(`allOf`의 `anyOf` 분기). `agent_entry_points_present: true`이면서
`claude_ready`와 `codex_ready`가 모두 `false`인 조합은 그 자체로
불가능한 상태이며 schema가 거부합니다.

또한 schema는 **공유 필수 요구사항 11개가 모두 `true`이면 `result`가
반드시 `READY`이고 `diagnostics`가 반드시 비어 있어야 한다**는 역방향
불변식도 인코딩합니다. 이 11개는 `checks`의 15개 필드 중
`claude_entry_present`/`codex_entry_present`/
`claude_rule_entry_referenced`/`codex_rule_entry_referenced`(agent별
필드)를 제외한 나머지이며, checker가 실제로 계산하는 `shared_ready`와
정확히 같은 집합입니다. 이 불변식과 위의 "`result==READY`이면
present·referenced adapter의 `*_ready`가 `true`" 분기를 합치면, "모든
검사가 통과했는데 결과가 `NOT_READY`이거나 present하고 정상 참조된
adapter의 `*_ready`가 `false`인" 손으로 만든 payload는 Claude-only,
Codex-only, both-agent 어느 조합이든 schema가 거부합니다.

## Checker 사용법

    PYTHONDONTWRITEBYTECODE=1 \
      python3 scripts/check_target_agent_readiness.py \
      --target-root PATH

exit status:

- `0`: `READY`. 결정론적 JSON readiness report를 stdout에 출력합니다.
- `2`: `NOT_READY`. 마찬가지로 유효한 JSON report를 stdout에 출력합니다.
- `1`: 입력이 유효하지 않습니다(`--target-root` 옵션 자체가 누락되었거나,
  값이 존재하지 않거나 디렉터리가 아님). report를 출력하지 않고 traceback
  없는 간결한 메시지만 stderr에 씁니다. `--target-root` 옵션이 완전히
  누락된 경우도 이 exit `1` 계약을 따르며, argparse의 기본 `required=True`
  종료 코드(`2`)를 사용하지 않습니다 — `2`는 실제 `NOT_READY` 결과와
  구분되어야 하기 때문입니다.

checker는 target repository를 절대 수정하지 않습니다. 읽은 파일 외에는
어떤 파일도 열지 않고, 네트워크에 접근하지 않습니다. Git repository
identity 검증을 위한 정확히 하나의 fixed-argument, read-only Git
subprocess 호출(위 "valid target Git repository identity" 참고) 외에는
다른 subprocess를 호출하지 않습니다. 이 harness 저장소 자신도 이 계약을 만족하며
(`--target-root .`로 확인 가능), machine-readable 결과와 concise한
human-readable summary(`result`, `diagnostics`)를 함께 제공합니다.

## 이 계층이 아직 하지 않는 것

- 실제 target repository에 `AGENTS.md`/`CLAUDE.md`/`PROJECT_RULES.md`를
  설치하거나 렌더링하지 않습니다(installer는 별도 승인 작업입니다).
- 자연어 요청을 파싱하거나 Claude/Codex의 추론을 대신하지 않습니다.
  하네스는 환경, 경계, context 발견, 검증, evidence만 제공합니다.
- Claude Code나 Codex 프로세스를 직접 실행하거나 감독하지 않습니다.
- target repository의 실제 코드 품질, 테스트 커버리지, 보안 취약점을
  평가하지 않습니다. 이 checker는 오직 direct-agent readiness 계약의
  구조적 존재 여부만 확인합니다.
