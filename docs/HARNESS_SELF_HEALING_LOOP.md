# Harness Self-Healing Loop v1

이 문서는 **agent가 작업 turn을 끝내려는 순간 target 자신의 검증을 실행하고,
실패하면 끝내지 못하게 돌려보내 고치게 하며, 새 증거가 없으면 사람에게
blocker를 보고하게 하는** 선택적 add-on의 계약을 소유한다.

구현은 두 부분이다.

- 판정: [scripts/self_healing_gate.py](../scripts/self_healing_gate.py)가 hook
  입력을 받아 working tree 변화와 검증 결과로 "끝내도 됨 / 고쳐라 / 보고하라"를
  결정한다.
- 배선: [scripts/install_self_healing_hook.py](../scripts/install_self_healing_hook.py)가
  판정 스크립트를 target에 복사하고 `SessionStart`와 `Stop` hook에 연결한다.

두 스크립트는 이 계약의 구현일 뿐 별도의 normative owner가 아니다.

## 왜 필요한가

[core/WORKFLOW_ROUTING.md](../core/WORKFLOW_ROUTING.md)의 validation loop와
loop budget은 "검증이 실패하면 새 증거로 다시 구현하고, 새 증거가 없으면
멈추고 상향한다"를 이미 정한다. 그러나 그 규칙은 문서이고, 문서는 스스로
실행되지 않는다 — [HARNESS_POLICY_BINDING.md](HARNESS_POLICY_BINDING.md)가
관측한 바로 그 실패 방식이다. agent가 검증을 잊거나 "다 됐다"고 말로만
끝내면 loop는 한 번도 돌지 않는다.

이 add-on은 loop의 입구와 출구를 **이미 반드시 일어나는 순간**인 turn 종료에
붙인다. 판정은 agent의 말이 아니라 target 자신의 검증 명령 종료 코드로
한다.

## 이 계약이 Core-only installer에 속하지 않는 이유

이 add-on은 target에 실행 파일을 하나 놓고, 그것이 변경이 있는 모든 turn
끝에 운영자가 선언한 검증 명령(임의의 shell 명령)을 자동 실행하게 한다.
Core-only installer가 놓는 평평한 정책 문서와 위험 성격이 다르므로,
[HARNESS_VERSION_NOTIFICATION.md](HARNESS_VERSION_NOTIFICATION.md)와 같은
이유로 19-artifact 고정 표면 밖의 별도 operation이다. 이 add-on을 받는 유일한
방법은 `install_self_healing_hook.py --apply`의 명시적 실행이며, 이미 설치된
target도 새로 설치되는 target도 자동으로 받지 않는다.

## 판정 계약

판정 스크립트는 hook 입력의 `hook_event_name`으로 동작을 고른다.

**SessionStart**: working tree fingerprint를 이 session의 baseline으로
기록한다. 이미 baseline이 있는 session(resume, compact)은 원래 baseline을
유지한다. 아무것도 출력하지 않는다.

**Stop**: 아래 순서로 판정한다.

| 상황 | 결과 |
| --- | --- |
| plan mode, session id 없음, Git 판정 불가 | 끝내도 됨 |
| baseline이 없음(session 도중 설치 등) | 현재 tree를 baseline으로 채택, 끝내도 됨 |
| tree가 baseline 또는 마지막 통과 tree와 같음 | 끝내도 됨(검증하지 않음) |
| 마지막 실패 이후 tree가 그대로임 | **보고하라** 한 번, 그다음부터 끝내도 됨 |
| 검증 통과 | 끝내도 됨, 이 tree를 마지막 통과로 기록 |
| 검증 실패 | **고쳐라**(출력 끝부분 포함) |
| 이 session에서 연속 실패가 상한에 도달 | **보고하라**(출력 끝부분 포함) |
| 검증 timeout | 끝내도 됨 + 사용자에게 "검증되지 않음" 표시 |
| 검증 명령이 실행되지 못함(exit 126/127) | 끝내도 됨 + 사용자에게 설정 문제 표시 |

- **fingerprint**는 HEAD, `git diff HEAD`(staged·unstaged), ignore되지 않은
  untracked 파일 내용을 합친 digest다. HEAD가 포함되므로 agent가 session
  안에서 commit해 tree가 다시 깨끗해져도 "변경 있음"으로 남는다. 첫 commit
  전에는 staged diff와 unstaged diff를 둘 다 넣는다(staged diff만으로는 이미
  stage한 파일의 이후 수정이 보이지 않는다). 초기화된 submodule은 같은
  방식으로 재귀적으로 fingerprint한다(최대 깊이 8). Git 기본 submodule diff는
  `<commit>-dirty`만 보여 이미 dirty한 submodule 안의 서로 다른 수정을 구분하지
  못하기 때문이다. submodule 목록은 `git submodule`이 아니라 index의 gitlink
  항목에서 읽는다.
  submodule로 등록되지 않은 중첩 저장소는 Git이 파일이 아니라 디렉터리 하나로
  보여 주므로 같은 방식으로 재귀 fingerprint하고, 그럴 수 없으면 "변경 없음"이
  아니라 판정 불가로 본다.
- 통과·실패 기록("마지막 통과", "마지막 실패")은 fingerprint와 **검증 명령**을
  합친 값으로 남긴다. 명령은 tree를 바꾸지 않고도 바뀔 수 있으므로(예: Git이
  무시하는 `.claude/settings.json`), 옛 명령의 통과나 보고 상태를 새 명령에
  재사용하지 않는다. baseline은 "이 session이 무엇이든 바꿨는가"만 답하므로
  tree fingerprint만 쓴다.
- **baseline**이 있어서, session 시작 전부터 있던 운영자의 작업 중 변경은
  그 자체로 검증을 일으키지 않는다. agent가 그 위에 변경을 더하면 검증은
  전체 tree에 대해 실행되므로, 실패가 agent의 변경 이전부터 있던 것일 수
  있다. "고쳐라" 메시지는 그런 경우 범위 밖 코드를 고치지 말고 보고하라고
  말한다.
- **고쳐라**는 Stop hook의 `{"decision": "block", "reason": ...}`이다.
  reason에는 실패 출력의 끝부분(최대 60줄, 4000자, 터미널 escape와 제어 문자
  제거)과 "test나 검사를 약화·건너뛰기·삭제하지 말라"는 규칙이 들어간다. 출력
  구획은 지시가 아니라 데이터라고 표시한다 — test 이름이나 assertion 메시지는
  저장소 내용에서 오기 때문이다.
- **보고하라**도 block이지만 reason이 다르다. 고치기를 멈추고, 무엇이 실패하는지,
  무엇을 시도했는지, 왜 막혔는지, 선택지와 추천을 사용자에게 말하고, 작업을
  완료·검증된 것으로 표현하지 말라고 지시한다. 그 뒤 tree가 그대로인 동안의
  Stop은 모두 통과시킨다. 보고 뒤 tree가 다시 바뀌면(보통 사용자가 계속하라고
  한 경우) 새 loop로 보고 연속 실패 수를 0부터 다시 센다.

## Loop budget과의 관계

[core/WORKFLOW_ROUTING.md](../core/WORKFLOW_ROUTING.md)의 loop budget은 고정된
범용 반복 횟수를 강제하지 않고, 한 iteration이 새 증거로 정당화되어야 한다고
정한다. 이 add-on은 그 규칙을 기계적으로 관측 가능한 형태로 옮긴다.

- **새 증거 없음의 판정**: 실패 뒤 tree를 전혀 바꾸지 않고 다시 끝내려는 것은
  수정된 구현이 없는 동등한 시도다. 이때 다시 검증하지 않고 바로 보고로
  상향한다.
- **연속 실패 상한**(`--max-consecutive-failures`, 기본 5)은 loop budget이
  아니라 runaway backstop이다. tree는 매번 바뀌지만 수렴하지 않는 수정이 끝없이
  이어지는 경우만 끊는다. 플랫폼 자체에도 연속 block 상한(기본 8회, tool
  호출 시 초기화)이 있지만, 수정마다 tool 호출이 일어나므로 그것만으로는 이
  경우를 끊지 못한다.
- loop를 벗어나기 위해 test를 약화하거나 finding을 숨기지 않는다는 core 규칙은
  그대로 적용된다. 이 add-on은 그 위반을 탐지하지 못한다(아래 "하지 않는 것").

## 정직성과 never-trap 계약

- 판정 스크립트는 **언제나 exit 0**이다. Stop hook에서 exit 2는 block을
  뜻하므로, 잘못된 인자(argparse의 기본 exit 2 포함)나 내부 오류가 모든 turn을
  가두는 일이 없도록 block은 오직 JSON 출력으로만 표현한다.
- 검증 실패가 아닌 이유로는 절대 block하지 않는다. timeout, 실행 불가 명령,
  설정 오류, 내부 오류는 끝내도 되게 하되, 말할 것이 있으면 `systemMessage`로
  "검증되지 않음"을 사용자에게 표시한다. 검증되지 않은 변경을 검증된 것처럼
  보이게 하지 않는다는 [core/VALIDATION.md](../core/VALIDATION.md)의 원칙과 같다.
- timeout이 나면 검증 명령의 process 묶음 전체를 종료한다. POSIX는 process
  group을, Windows는 `%SYSTEMROOT%\System32\taskkill.exe /T`로 process tree를
  끝낸다(shell만 끝내면 test runner가 출력 pipe를 쥔 채 남아 판정이 timeout
  뒤에도 기다린다). hook 항목
  자체의 `timeout`은 검증 timeout보다 60초 길게 잡아, 판정 스크립트의 timeout
  처리("검증되지 않음" 표시)가 플랫폼의 강제 취소보다 먼저 일어나게 한다.

## 보안 경계

- 검증 명령은 **설치 시점에 운영자가 명시한 값**뿐이다. 판정 스크립트는 그
  값을 hook 명령의 인자로만 받고, 저장소 내용이나 hook 입력에서 실행할 명령을
  가져오지 않는다. 한 줄, 제어 문자 없음, 2000자 이하만 허용된다. installer는
  POSIX에서 이를 shell-quote해 hook 명령에 넣는다. Windows에서는 hook을
  exec form(`args` 배열, Claude Code 2.1.139 이상)으로 써서 shell 없이 interpreter를
  바로 실행하고, 검증 명령을 따옴표 처리 없이 인자 하나로 그대로 넘긴다. Git Bash가
  없을 때 hook을 실행하는 Windows PowerShell 5.1은 native 프로그램에 넘기는 인자
  속 큰따옴표를 떨어뜨리기 때문이다. 따옴표 종류에 상관없이 검증 명령이 그대로
  전달된다.
- 판정 스크립트의 Git 호출은 읽기 전용이다. `git`은 PATH의 절대 경로 항목에서만
  찾고(harness 전체의 PATH hijack 방어와 같음), `core.fsmonitor`를 끄고 diff에서
  external diff·textconv driver를 쓰지 않는다. turn마다 실행되므로 target의 Git
  설정이 지정한 프로그램을 Git이 대신 실행하게 두지 않는다.
- 상태 파일(`ai-harness-self-healing-state.json`)과 lock 파일은 target의 Git
  디렉터리 안에 둔다. working tree에 두면 상태 파일 자체가 변경으로 잡히고,
  commit될 수도 있다. 상태에는 fingerprint, 연속 실패 수, 시각만 있고 소스나
  출력은 저장하지 않는다. session은 최근 20개만 남긴다. 상태 갱신은 lock 파일에
  대한 배타 lock 아래에서 한다. POSIX는 `flock`, Windows는 `msvcrt.locking`이며,
  Windows에서 30초 안에 lock을 못 얻으면 내부 오류로 "검증되지 않음"을
  표시하고 막지 않는다.
- 검증 명령은 target root에서 shell로 실행한다. POSIX는 `/bin/sh`, Windows는
  `cmd.exe`다. 판정 스크립트는 hook 입력을 UTF-8 bytes로 읽고 ASCII JSON으로
  출력하므로, Windows 콘솔 인코딩 때문에 한글 경로나 출력이 깨지거나 출력이
  실패하지 않는다.
- installer는 [HARNESS_VERSION_NOTIFICATION.md](HARNESS_VERSION_NOTIFICATION.md)의
  provenance와 transaction을 그대로 재사용한다: target의 보존된
  `harness_source`가 쓸 수 있어야 하고, `--harness-root`가 그 저장소로 신뢰
  host에서 식별되어야 하며, 복사하는 bytes는 해석된 HEAD commit의
  `git show`로만 읽고, 스크립트와 설정은 target-root lock 아래 하나의
  create/compare-and-swap/rollback transaction으로 쓴다.
- installer는 hook 항목을 추가만 하고, 판정 스크립트를 실행하는 handler가 두
  event 중 어디에든 이미 있으면(검증 명령이 달라도) 거부하며, `.claude/`를
  만들지 않고, symlink를 따라가지 않고, 파싱되지 않는 설정을 고치지 않는다.
  target이 Git work tree가 아니면 판정이 영원히 동작하지 않으므로 거부한다.

## 이 계약이 하지 않는 것

- **test 약화를 탐지하지 않는다.** agent가 test를 지우거나 검증 명령 자체를
  바꿔 통과시키는 것은 이 add-on이 막지 못한다. 그 규칙은 core가 소유하고,
  diff review가 지킨다. 이 add-on은 security boundary가 아니다.
- **검증 범위를 고르지 않는다.** 변경된 파일에 맞는 test만 고르는 일은 하지
  않고, 운영자가 선언한 명령 하나를 매번 실행한다. 느린 전체 검증보다 빠른
  focused 명령을 선언하는 것이 권장 경로다.
- **commit, push, 배포를 하지 않는다.** 통과는 turn을 끝내도 된다는 뜻일 뿐
  전달 승인이 아니다.
- **질문으로 끝나는 turn을 구분하지 않는다.** agent가 실패하는 변경을 둔 채
  사용자에게 질문하며 turn을 끝내려 해도 같은 판정이 적용된다. 한 번 더 시도한
  뒤에는 "보고하라"로 상향되므로 갇히지는 않는다.
- **Claude Code 이외의 agent를 지원하지 않는다.** Codex CLI에도 `Stop` hook
  event가 있지만, 입력 필드와 block 형식이 공식 문서에서 확인되지 않아 v1
  범위에서 제외한다.
- **Windows에서 "명령 없음"을 따로 구분하지 않는다.** 검증 명령은 Windows에서
  `cmd.exe`로 실행되는데, `cmd.exe`는 알 수 없는 명령에도 일반 실패와 같은
  exit 1을 돌려준다. 그래서 POSIX의 126/127처럼 "검증되지 않음"으로 넘기지
  못하고 실패로 판정한다. agent는 출력 꼬리에서 "인식되지 않는 명령" 메시지를
  보게 되고, 연속 실패 상한이 반복을 끊는다.
- **Windows 검증 명령은 `cmd.exe` 문법을 따른다.** `cmd.exe`는 작은따옴표를
  따옴표로 쓰지 않으므로, 공백이 든 인자는 큰따옴표로 감싼다.
- **같은 working tree를 동시에 쓰는 여러 session의 변경을 구분하지 않는다.**
  fingerprint는 tree 전체의 것이므로, 다른 session이 만든 실패하는 변경이 이
  session의 Stop에서도 검증 실패로 보일 수 있다. 병렬 작업은 session마다 별도
  worktree를 쓰는 것이 권장 경로다(worktree마다 Git 디렉터리가 달라 상태도
  분리된다).
- subagent의 종료(`SubagentStop`)는 검사하지 않는다. 판정은 사용자에게
  돌아가는 main turn의 종료에만 붙는다.

## 사용법

미리보기가 기본값이고 `--apply`를 명시할 때만 target에 쓴다.

```bash
python3 scripts/install_self_healing_hook.py --harness-root PATH --target-root PATH \
  --validation-command "python3 -m pytest -q"
python3 scripts/install_self_healing_hook.py --harness-root PATH --target-root PATH \
  --validation-command "python3 -m pytest -q" --apply
```

선택 인자:

- `--validation-timeout SECONDS`(기본 300, 1~3600)
- `--max-consecutive-failures N`(기본 5, 1~50)
- `--trusted-host HOST`(기본 `github.com`, version notification add-on과 같은
  의미)

설치 뒤 검증 명령을 바꾸려면 `.claude/settings.json`의 두 hook 항목을 함께
고친다(POSIX는 `command` 문자열, Windows는 `args`의 `--validation-command` 다음
값). 설치를 되돌리려면 두 hook 항목과 `.ai-harness-self_healing_gate.py`를
지운다.
