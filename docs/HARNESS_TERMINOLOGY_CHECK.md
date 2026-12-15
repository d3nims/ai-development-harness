# Harness Terminology Check

이 문서는 **agent가 이번 세션에 추가한 문구와 완료 보고가 현업 개발자의 표준
용어 대신 순우리말 풀어쓰기를 쓰면, 완료 보고 전에 한 번 돌려보내 수정하게
하는** 선택적 add-on의 계약을 소유한다. 구현은
[scripts/terminology_check.py](../scripts/terminology_check.py)(판정)와
[scripts/install_terminology_check.py](../scripts/install_terminology_check.py)(배선)이며,
둘 다 이 계약의 구현일 뿐 별도의 normative owner가 아니다. Core-only installer의
고정 표면 밖에 있고 `--apply`를 명시해야만 설치된다.

## 용어집

- target이 소유하는 `.ai-harness-terminology.tsv`. 한 줄에 `피할 표현<TAB>표준 용어`,
  `#`으로 시작하는 줄은 주석, 세 번째 칸부터는 무시한다.
- 피할 표현은 문자열 포함 여부로 찾는다(단어 경계 없음). `re:`로 시작하면 Python
  정규식이며, compile되지 않거나 빈 문자열에 맞는 정규식은 건너뛴다.
- installer는 용어집이 없을 때만 starter(읽어보기→조회 또는 분석, 고치기→수정,
  시험 돌리기→테스트 실행, 내 PC·이 PC·내 컴퓨터→로컬, 찾아보기→검색,
  다 했어요→완료, 내려받기→다운로드, 꾸러미→패키지 등)를 만들고, 있는
  용어집은 덮어쓰지 않는다. 그 뒤 항목 관리는 target 몫이다.

## 판정

- `SessionStart`: context 한 줄(UI 문자열, 메시지, 로그, 문서, 주석, 완료 보고를
  표준 용어로 쓴다, 용어집 경로와 앞쪽 항목 예시)을 주고 session baseline을
  기록한다. baseline은 tracked working tree의 snapshot commit(`git stash create`,
  ref·index·파일을 바꾸지 않음. tree가 깨끗하면 HEAD)과 이미 있던 untracked 파일
  목록이다. 그래서 세션 전부터 있던 작업 중 변경은 보고하지 않는다. 재개된 session은
  처음 baseline을 유지한다.
- `Stop`: `git diff <baseline>`의 추가 줄(세션 중 commit한 변경 포함)과 새
  untracked 텍스트 파일의 모든 줄, 그리고 hook 입력의 `last_assistant_message`를
  용어집과 대조한다. 완료 보고에서는 fenced code와 inline code를 뺀다.
- 제외: `terminology-ignore`가 있는 파일의 줄(완료 보고에는 적용하지 않으며 수정만 통한다), 용어집과 설치된 판정 스크립트, lockfile
  (`*.lock`, `package-lock.json`, `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `go.sum`),
  binary 파일, 1 MiB 초과 untracked 파일, symlink.
- 걸리면 `decision: block`과 `경로:줄  "표현" → 표준 용어` 목록(완료 보고는
  `완료 보고`)을 돌려준다.

## 반복하지 않음, 막지 않음

- 직전 block과 같은 목록이 남거나 block이 연속 2회에 이르면 막지 않고 짧은
  `systemMessage` 경고만 보인다. 경고한 파일 항목은 그 session 동안 다시 보고하지
  않는다(diff에 계속 남기 때문). 완료 보고 항목은 turn마다 새로 본다.
- plan mode, session id 없음, Git 아님, 용어집 없음은 조용히 허용한다. Git으로
  변경을 읽지 못하거나 내부 오류가 나면 짧은 안내와 함께 허용한다. 언제나 exit 0이다.
- 설치 도중 session이 이미 진행 중이었다면 첫 Stop에서 현재 tree를 baseline으로
  삼고 그때는 완료 보고만 본다.
- 상태는 Git 디렉터리 안 `ai-harness-terminology/`에 session마다 파일 하나로
  두며(14일 지난 파일은 SessionStart가 지운다), working tree 변경으로 보이지 않는다.

## 한계

- 뜻은 판단하지 않는다. 일상어와 겹치는 표현(예: "갈래"→브랜치는 "두 갈래로"에도 걸려 starter에서 뺐다)은 정상 문장도 걸 수 있으며, 그런 줄은
  `terminology-ignore`로 표시하거나 용어집 항목을 `re:`로 좁힌다.
- baseline 이후 같은 줄을 수정하면 그 줄은 추가 줄로 본다. 세션 전부터 있던
  untracked 파일에 덧붙인 줄은 보지 않는다. UTF-8이 아닌 파일은 맞지 않을 수 있다.
- `last_assistant_message`가 없는 오래된 Claude Code에서는 완료 보고를 보지 못한다.
- `git stash create`가 만든 baseline commit은 ref가 없으므로 오래되면 `git gc`가
  지울 수 있고, 그때는 안내와 함께 점검하지 않는다.

## 사용법

```bash
python3 scripts/install_terminology_check.py --harness-root PATH --target-root PATH
python3 scripts/install_terminology_check.py --harness-root PATH --target-root PATH --apply
```

전제: Git work tree, 사용 가능한 Core-only 설치 기록, 이미 있는 `.claude/`.
`.claude/settings.json`에 SessionStart·Stop 항목을 하나씩 추가하고(다른 hook은
보존), Windows에서는 exec form(`args`)으로 쓴다. 되돌리려면 두 hook 항목과
`.ai-harness-terminology_check.py`를 지운다(용어집은 target 소유라 남겨도 된다).
