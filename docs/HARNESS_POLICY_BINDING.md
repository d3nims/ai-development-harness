# Harness Policy Binding v1

이 문서는 설치된 정책 문서가 **실제로 어디서 행사되는지를 설치 시점에
선언하고, 그 선언이 계속 사실인지 운영 중에 대조하는** 계약을 소유한다.

구현은 두 부분이다.

- 선언: `scripts/install_embedded_harness.py`가 installation request의
  `policy_bindings`를 검증하고 installation record에 보존한다.
- 대조: [scripts/check_policy_binding_drift.py](../scripts/check_policy_binding_drift.py)가
  보존된 선언을 현재 target 상태와 비교한다.

두 스크립트는 이 계약의 구현일 뿐 별도의 normative owner가 아니다.

## 왜 필요한가

[docs/DIRECT_AGENT_READINESS.md](DIRECT_AGENT_READINESS.md)의 readiness는
정책 문서가 구조적으로 연결·마킹되어 있는지만 검증한다. 구조가 온전해도
그 문서가 실제 작업에서 읽히거나 실행되는지는 증명하지 않으며,
[docs/HARNESS_TASK_RUN_ACTIVITY.md](HARNESS_TASK_RUN_ACTIVITY.md)가 보여주는
것은 observability 한 층의 흔적뿐이다.

관측된 실패 방식은 정책 자체의 결함이 아니라 **배선 부재**였다. 설치된
문서는 (a) 작업 절차서가 강제로 읽게 하거나 (b) 실행 시점 hook이 되지
않으면, 구조적으로 멀쩡한 채로 조용히 사용되지 않는다. 그리고 그 상태는
어떤 기존 검사도 잡아내지 못한다 — readiness는 통과를 보고하고, 아무도
모순을 느끼지 않는다.

같은 패턴은 이 저장소 안에서도 재현된다. installation record의
`lifecycle_baseline`은 설치 때마다 기록되지만 현재 이를 읽는 소비자
스크립트가 없다. 증거를 쓰기만 하고 아무도 읽지 않으면, 그 증거는 있으나
마나다. 따라서 이 계약은 **선언과 대조를 반드시 함께** 제공한다. 선언만
추가하는 것은 같은 실패를 한 층 더 쌓는 일이다.

## 이 계약이 해결하지 않는 것

선언은 미래에 대한 의도이므로 설치 시점에 기계적으로 도출할 수 없다.
"이 정책을 우리 절차서에 박겠다"는 파일 시스템에서 관측되지 않는다.
따라서 선언은 작성되어야 하며, 이 계약은 작성 주체를 강제하지 않는다 —
agent가 관측 가능한 사실에 근거해 초안을 쓰고 사람이 승인하는 것이 기대
경로다.

초안이 틀릴 수 있다는 점은 이 설계의 전제다. 이 계약의 목적은 첫 판단을
완벽하게 만드는 것이 아니라, **틀린 판단이 반드시 나중에 드러나게 만드는
것**이다.

## 선언 계약

installation request는 `policy_bindings`를 가진다. 이 배열은 정책을
서술하는 여덟 역할 **각각에 대해 정확히 하나**의 항목을 가져야 하며,
역할 중복이나 누락은 fail-closed로 거부된다.

| 대상 역할 |
| --- |
| `security-boundaries` |
| `validation-policy` |
| `delivery-policy` |
| `failure-policy` |
| `context-efficiency-policy` |
| `workflow-routing-policy` |
| `observability-policy` |
| `ownership-record` |

entry adapter, `PROJECT_RULES.md`, schema, script, 세 record는 정책을
서술하지 않으므로 선언 대상이 아니다.

각 항목의 `binding`은 넷 중 하나이며, 값마다 요구되는 동반 필드가 다르다.

| `binding` | 동반 필드 | 의미 | 대조 가능성 |
| --- | --- | --- | --- |
| `embedded-in-procedure` | `procedure_path` | 그 경로의 문서가 이 정책을 강제로 읽게 한다 | 가능 |
| `enforced-by-hook` | `hook_event` | 실행 시점 hook이 이 정책을 관문으로 만든다 | 가능 |
| `not-applicable` | `reason_code` | 이 target에는 개념 자체가 성립하지 않는다 | 가능 |
| `reviewer-asserted` | `note` | 위 셋으로 표현되지 않는 사람의 판단 | **불가능** |

`reviewer-asserted`는 도피구가 아니라 **정직한 표시**다. 대조 단계는 이를
통과로 보고하지 않고 언제나 `unverifiable`로 보고하므로, 검증되지 않는
주장이 검증된 것처럼 누적되지 않는다.

`not-applicable`의 `reason_code`는 기계적으로 다시 확인 가능한 닫힌
집합이다.

| `reason_code` | 재확인 방법 |
| --- | --- |
| `no-git-repository` | target이 여전히 Git repository가 아니다 |
| `no-git-remote` | target에 여전히 `origin` remote가 없다 |
| `no-automated-validation` | target에 여전히 선언된 자동 검증 진입점이 없다 |

## 보존

installer는 검증된 선언을 installation record
(`.ai-harness-installation.json`) 안에 자체 `schema_version`을 가진 중첩
객체로 보존한다. 이는 `lifecycle_baseline`이 이미 사용하는 방식과 같으며,
**스무 번째 artifact를 만들지 않는다.** 19개 role/target_path 매핑은
변경되지 않는다.

보존의 이유는 baseline 문제에서 배운 것과 같다. 대조 도구가 원본 request
문서를 별도로 보관하고 있어야만 동작한다면, 그 보관을 잊는 순간 대조는
영구히 불가능해진다. target 자신이 선언을 들고 있어야 한다.

## 대조 계약

`scripts/check_policy_binding_drift.py`는 읽기 전용이며 어떤 파일도 쓰지
않는다. 보존된 각 선언을 현재 target 상태와 비교해 항목별 상태를 보고한다.

| 상태 | 조건 |
| --- | --- |
| `honored` | 선언된 배선이 현재도 실재한다 |
| `drifted` | 선언된 절차 문서나 hook이 사라졌거나 더 이상 그 정책을 참조하지 않는다 |
| `stale-exemption` | `not-applicable`의 근거가 더 이상 사실이 아니다(예: Git이 없다고 했는데 생겼다) |
| `unverifiable` | `reviewer-asserted` |

`stale-exemption`은 특히 중요하다. 설치 시점에 정당했던 면제가 프로젝트가
변하면서 조용히 부당해지는 경로이며, 그 변화는 아무도 알려주지 않는다.

이 도구는 결과를 보고만 하고 **자동으로 고치지 않는다.** 배선을 고칠지
선언을 갱신할지는 사람의 판단이며, 그 판단을 도구가 대신하면 잘못된 선언이
자동으로 정당화된다.

exit `0`은 모든 항목이 `honored` 또는 `unverifiable`, exit `2`는
`drifted`나 `stale-exemption`이 하나라도 있는 경우, exit `1`은 invalid
input이다.

## 언제 대조하는가

새로운 습관을 만들면 그 습관 자체가 잊힌다. 대조는 **이미 반드시 일어나는
순간**에 붙어야 한다.

권장 경로는 작업 세션 시작 시점의 hook이다. 문서에 "세션 시작 시 실행하라"고
적어 두는 것은 이 계약이 해결하려는 바로 그 실패(문서는 스스로 실행되지
않는다)를 반복하는 것이므로 권장하지 않는다.

**Core-only installer는 hook을 설치하지 않는다.** 그 installer는 평평한 leaf
경로만 다루고 이전에 없던 파일만 만들며, `.claude/settings.json` 같은 target
소유 설정은 언제나 target project의 것이다. installer가 그 파일을 고치는 것은
이 저장소의 no-overwrite 계약 위반이다.

대신 [scripts/install_policy_binding_hook.py](../scripts/install_policy_binding_hook.py)가
자기 계약과 명시적 `--apply`를 가진 **별도 operation**으로 그 일을 한다. 이
구분은 형식적인 것이 아니다 — 이미 있는 target 소유 파일을 고치는 일은 없던
파일을 만드는 일과 위험 성격이 다르므로 같은 프로그램이 둘을 겸하지 않는다.

그 프로그램의 경계는 다음과 같다.

- hook 항목을 **추가만** 한다. 다른 key, 다른 event의 hook, 기존 값은
  변경·재정렬·삭제하지 않는다.
- 같은 hook이 이미 있으면 중복 추가하거나 조용히 덮어쓰지 않고 거부한다.
- `.claude/`를 **만들지 않는다.** agent 설정 디렉터리를 채택하지 않은 target에
  그것을 대신 발명하지 않는다.
- 경로의 어느 component든 symlink면 따라가지 않는다.
- 파싱되지 않는 설정 파일은 고치지 않는다.
- 쓰기 전 원본 bytes를 보관하고, 쓰기 후 검증에 실패하면 되돌린다.

hook이 실행하는 명령은 Core-only 설치가 이미 target에 놓은 readiness checker이며
`${CLAUDE_PROJECT_DIR}`만 참조하므로, harness checkout이나 기계별 절대 경로를
필요로 하지 않는다.

### Windows

hook 명령의 interpreter는 POSIX에서 `python3`이다. Windows에서는 그 이름이 보통
Microsoft Store 설치 안내 stub(exit 9009)이라 Python이 아니므로, installer가
`python`, `py -3` 순서로 실제로 실행해 Python 3를 보고하는 첫 명령을 hook에
쓴다. 둘 다 아니면 설치를 거부한다. 실행 파일은 PATH의 절대 경로 항목에서만
찾는다(현재 디렉터리나 상대 PATH 항목에 놓인 같은 이름의 파일을 실행하지
않기 위해). 이 제한은 target의 hook을 아직 믿기 전, 설치 시점에 실행하는 probe에만
적용된다. hook 명령에는 찾은 절대 경로가 아니라 이름(`python`, `py -3`)을 쓴다.
저장소를 다른 기기로 옮기거나 clone해도 동작해야 하기 때문이다. 그래서 hook 실행
시점에는 POSIX의 `python3`와 같이 hook shell이 PATH에서 다시 찾는다. 그 시점에
target 안에 실행 파일을 심을 수 있는 쪽은 hook script와 `.claude/settings.json`도
이미 바꿀 수 있으므로, 이 검색이 새로 넘는 경계는 없다. 이미 있는 hook이 어느 interpreter로 적혀 있든(`python3`, `python`,
`py -3`) 같은 hook으로 보고 중복 설치를 거부하므로, Windows와 POSIX 기기가
같은 저장소를 써도 hook이 interpreter마다 하나씩 쌓이지 않는다.

Claude Code는 `${CLAUDE_PROJECT_DIR}`를 직접 치환한 뒤 명령을 Git Bash(없으면
PowerShell)에 넘기므로, interpreter 외의 명령 부분은 모든 플랫폼에서 같다.
Windows Claude Code 2.1.312에서 Git Bash와 PowerShell 양쪽으로 확인했다.
Windows에서 경로 component의 link 검사는 symlink뿐 아니라 모든 reparse
point(권한 없이 만들 수 있는 junction 포함)를 link로 본다. 파일은
`O_BINARY | O_NOINHERIT`로 만들고 줄바꿈 변환 없이 쓴다.

hook 설정의 정확한 중첩 형태는 공식 hook configuration reference에 대해 확인해
고정했다. 이 기기에 있던 다른 두 출처는 모두 더 평평한 형태를 제시했고, 그대로
썼다면 **설치는 되지만 한 번도 실행되지 않는 hook**이 만들어졌을 것이다. 이
계약이 막으려는 실패가 정확히 그것이므로 형태를 추론하지 않고 못박았다.

선언만 해 두고 hook을 만들지 않은 상태는 여전히 `drifted`로 드러난다.

## 이 계약이 하지 않는 것

- Core-only installer는 hook을 설치하지 않는다. hook 설치는 별도 operation이며
  명시적 `--apply` 없이는 아무것도 쓰지 않는다(위 경계 참고).
- 어떤 정책이 **어떤 개별 작업에서** 참조됐는지까지 추적하지 않는다. 그
  수준의 증거는 task-run record 형식 자체를 바꿔야 하며 v1의 범위가 아니다.
  v1이 보는 흔적은 [HARNESS_TASK_RUN_ACTIVITY.md](HARNESS_TASK_RUN_ACTIVITY.md)의
  거친 활동 신호까지다.
- 선언이나 배선을 자동으로 수정하지 않는다.
- readiness를 대체하지 않는다. 구조 검증은 계속
  `check_target_agent_readiness.py`가 소유한다.

## 사용법

```bash
python3 scripts/check_policy_binding_drift.py --target-root PATH
```

hook 설치는 미리보기가 기본값이고 `--apply`를 명시할 때만 설정을 고친다.

```bash
python3 scripts/install_policy_binding_hook.py --target-root PATH
python3 scripts/install_policy_binding_hook.py --target-root PATH --apply
```
