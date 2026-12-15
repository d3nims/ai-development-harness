# Harness Version Notification v1

이 문서는 **설치된 harness의 커밋과 upstream 원격의 커밋이 다를 때, 그
사실을 target 작업자에게 수동적으로 알려주는** 계약을 소유한다.

의도적으로 "새 버전이 있다"가 아니라 "다르다"라고 말한다. `git ls-remote`는
object를 fetch하지 않으므로 이 도구는 두 커밋이 텍스트로 같은지 다른지만
관측할 수 있을 뿐, 어느 쪽이 조상이고 어느 쪽이 자손인지(ancestry)는
증명할 수 없다. 원격이 rollback/force-push됐거나, 설치된 커밋이 애초에
다른 branch에서 왔거나, 설치된 커밋이 이미 원격의 default branch보다
앞서 있을 수도 있다 — 이런 경우들에서 "다르다"를 "더 새롭다"로 단정하면
매 세션 사실과 다른 주장을 반복하게 된다. 이는
[HARNESS_POLICY_BINDING.md](HARNESS_POLICY_BINDING.md)의
`reviewer-asserted`가 절대 `honored`로 보고되지 않는 것과 같은 원칙이다 —
증명하지 못한 방향성은 증명한 것처럼 말하지 않는다.

구현은 두 부분이다.

- 점검: [scripts/check_harness_version.py](../scripts/check_harness_version.py)가
  target에 보존된 `harness_source`와 원격의 최신 커밋을 비교한다.
- 배선: [scripts/install_version_notification_hook.py](../scripts/install_version_notification_hook.py)가
  위 점검 스크립트를 target에 놓고 세션 시작 hook에 연결한다.

두 스크립트는 이 계약의 구현일 뿐 별도의 normative owner가 아니다.

## 왜 필요한가

`synchronize_embedded_harness.py`(HARNESS_LIFECYCLE_SYNCHRONIZATION.md)는
"새 버전이 있다는 걸 이미 아는" target을 최신으로 옮기는 문제를 푼다. 그
앞 단계 — **애초에 새 버전이 있다는 사실을 어떻게 아는가** — 는 이전에는
전적으로 운영자의 기억에 맡겨져 있었다. 그 기억은 결국 사라진다.

## 반드시 먼저 알아야 할 것: 이 기능은 스스로를 소급 적용하지 않는다

**이 add-on을 명시적으로 한 번 설치한 target만 알림을 받는다.** 우편함이
없으면 편지가 와도 받을 수 없는 것과 같다 — 점검 스크립트 자체와 그것을
세션마다 실행하는 hook이 target에 실제로 존재해야, target이 다음
알림부터 받을 수 있다.

세 가지 결과가 뒤따른다.

- **이미 설치된 target**은 이 add-on installer를 한 번 수동으로 실행해야
  알림을 받기 시작한다. 그 실행 자체는 이 기능의 도움을 받을 수 없다 —
  아직 없으니까.
- 이 기능이 존재한 이후 **새로 Core-only 설치되는 target도 자동으로
  받지 않는다.** Core-only installer의 19-artifact 고정 표면에 이
  add-on을 포함시키지 않기로 한 결정([아래](#이-계약이-core-only-installer에-속하지-않는-이유) 참고)의
  직접적인 결과다.
- target이 이 add-on을 받는 유일한 방법은 언제나 `install_version_notification_hook.py --apply`의
  명시적 실행이다.

## 이 계약이 Core-only installer에 속하지 않는 이유

이 harness가 target에 설치하는 artifact는 지금까지 예외 없이 네트워크를
전혀 쓰지 않는다. 이 기능은 그 경계를 처음으로 넘는다 — 세션 시작마다
원격 저장소에 `git ls-remote` 한 번을 시도한다. 이는 19개 artifact
전체가 공유해 온 성질을 이 기능 하나가 조용히 깨는 것과 같으므로, 그
경계를 넘는 부분은 [docs/HARNESS_POLICY_BINDING.md](HARNESS_POLICY_BINDING.md)가
`.claude/settings.json` 수정을 Core-only installer 밖으로 뺀 것과 같은
이유로 별도 operation이 된다: 이미 있는 target 소유 상태를 건드리거나
새로운 위험 성격(네트워크 접근)을 들이는 일은, 없던 flat leaf 파일을
만드는 일과 다른 계약을 요구한다.

에어갭 환경이나 네트워크 egress가 금지된 target은 이 add-on을 설치하지
않으면 그만이다. 기본 설치가 이를 가정하지 않는다는 사실 자체가 그런
target을 보호한다.

## 점검 계약

`check_harness_version.py`는 정확히 하나의 네트워크 호출만 수행한다.

```
git ls-remote --symref <remote-url> HEAD
```

- **원격 URL은 절대 캡처되거나 저장되지 않는다.** 기본값은 target의
  설치 기록에 이미 있는 `harness_source.repository`("owner/name")로부터
  `https://github.com/<owner>/<name>.git`을 그 자리에서 합성한 것이다.
  이 값이 담을 owner/name은 이 스크립트 자신이 별도로 강제하는 좁은
  문자 집합(영숫자, `.`, `_`, `-`만)만 통과시킨다 — 이 harness 전체가
  `harness_source.repository`에 공통으로 적용하는 패턴(`/`와 공백만
  금지)은 그 자체로는 `owner/repo?access_token=SECRET` 같은 값도
  통과시킬 만큼 느슨하기 때문에, target 자신의 설치 기록(임의로 편집될
  수 있는 target 소유 파일)을 읽어 네트워크 호출과 리포트에 쓰는 이
  스크립트만은 별도로 더 엄격하게 검증한다. `--remote-url`로 다른 값을
  명시하는 것은 운영자 자신의 선택이며, 그 경우에도 authority에
  자격증명이 박힌 URL(`scheme://user[:pass]@host/...`)이나 query
  string/fragment가 있는 URL, `-`로 시작하는 값은 거부된다. scp 형태
  (`git@host:path`)는 비밀번호 없는 고정 SSH 로그인 사용자이므로 거부
  대상이 아니다. 같은 이유로 `harness_source.version`도 단순 "빈 문자열
  아님" 검사가 아니라 이 harness의 `VERSION` 파일·스키마가 이미 쓰는
  semver 형태(`\d+\.\d+\.\d+(-...)?`)로 검증한다 — 이 값은
  `_hook_notice()`가 SessionStart hook의 평문 stdout에 그대로 끼워
  넣는데, 그 stdout은 플랫폼이 세션 컨텍스트에 그대로 추가하므로,
  개행이나 제어 문자가 섞인 값은 알림 한 줄이 아니라 컨텍스트에 임의의
  추가 줄을 주입하는 경로가 될 수 있다. 이 모든 패턴 검사는
  `re.fullmatch()`로 문자열 전체를 요구한다 — Python의 `$`는
  `re.MULTILINE` 없이도 문자열 끝 바로 앞의 개행 하나는 그냥
  통과시키므로, `match()`만으로는 commit이나 version 끝에 개행 하나만
  붙어도 통과했을 것이다.
- **실제 `git` 호출은 이중으로 방어된다.** `--`로 옵션 파싱을 URL 앞에서
  끊어 `--upload-pack=<exec>` 같은 옵션 주입을 막고, `GIT_ALLOW_PROTOCOL=
  https:ssh`로 이 프로그램이 시작한 `git` 프로세스가 쓸 수 있는 transport
  자체를 https/ssh로만 제한한다. 후자는 운영자의 `~/.gitconfig`가
  `protocol.ext.allow=always` 같은 설정을 이미 갖고 있어도(다른 워크플로
  때문에 그럴 수 있다) 독립적으로 적용된다 — git의 `ext::<command>`
  remote helper는 로컬 실행 파일을 그대로 실행하므로, `--`만으로는
  막히지 않는 별개의 경로였다.
- **연결/인증 환경변수는 정해진 목록만 물려받는다.** `git` 프로세스의
  환경은 완전히 새로 구성되지만(운영자 환경 전체를 물려받지 않는다),
  `SSH_AUTH_SOCK`, `GIT_SSH(_COMMAND)`, `HTTPS_PROXY`/`HTTP_PROXY`/`NO_PROXY`,
  `GIT_SSL_CAINFO`/`GIT_SSL_CAPATH`, `SSL_CERT_FILE`/`SSL_CERT_DIR`,
  `CURL_CA_BUNDLE`는 존재할 때 그대로 물려받는다 — 그렇지 않으면
  ssh-agent 기반 SSH 인증이나 회사 프록시/커스텀 CA 환경에서, 운영자의
  평소 `git` 명령은 잘 되는데 이 도구만 매 세션 조용히
  `check-unavailable`을 내는 상황이 생긴다. `GIT_TERMINAL_PROMPT`,
  `GIT_OPTIONAL_LOCKS`, `GIT_ALLOW_PROTOCOL` 세 가지는 이 목록에
  포함되지 않고 언제나 이 프로그램이 마지막에 직접 고정하므로, 물려받은
  값이 이들을 약화시킬 수 없다.
- **timeout으로 강하게 제한된다.** 기본 5초, `--timeout`으로 조정 가능
  (0보다 크고 1시간 이하). `GIT_TERMINAL_PROMPT=0`이 인증 프롬프트로 인한
  무기한 대기도 막는다. 상한은 자의적이지만 넉넉하다 — 실제로 유한하지만
  지나치게 큰 값(`1e308` 등)을 주면, 실제로 대기하는 프로세스를
  `capture_output=True`로 기다리는 Python 내부 poll/select 계층이
  `OverflowError`를 던지는 것을 이 환경에서 직접 확인했다. CLI에서는
  상한으로 미리 거부하고, `_remote_head` 자신도 `OverflowError`를 잡아
  (CLI를 거치지 않고 `check_version`을 직접 호출하는 경우까지) 항상
  `check-unavailable`로 수렴하게 한다.
- **never-fail 계약.** 설치 기록이 없거나, 파싱이 안 되거나, 원격에
  닿지 않거나, timeout이거나 — 모두 `result: "check-unavailable"`로
  수렴하고 절대 예외를 던지거나 `main()`을 비정상 종료시키지 않는다.
  이 프로그램이 실제 invalid input으로 취급하는 것은 `--target-root`
  누락/부재, 범위를 벗어난 `--timeout`, 자격증명이 박힌 `--remote-url`
  뿐이다.
- 결과는 `up-to-date` / `remote-differs` / `check-unavailable` 세 가지이며,
  무엇을 적용하거나 쓰지 않는다(`writes_performed: false`,
  `read_only: true`는 언제나 참).

## Hook 배선

`--hook-mode`에서는 출력이 극도로 절제된다: 알릴 것이 있을 때만 사람이
읽을 수 있는 한 줄을 stdout에 찍고, 그 외에는 아무것도 찍지 않는다. 공식
hook 참조에 따르면 `SessionStart`의 평문 stdout은 세션 컨텍스트로 자동
추가되므로, 매 세션 조용한 결과에 대해 JSON 리포트 전체를 컨텍스트에
끼얹지 않기 위한 의도적 설계다. `SessionStart`는 exit code로 차단되지
않으므로(공식 문서의 차단 가능 이벤트 표에 없음), 이 프로그램은 hook
모드에서 항상 exit 0이다.

`remote-differs` notice가 이 문서를 안내하는 링크는 target 안에 실제로
없는 상대 경로(`docs/HARNESS_VERSION_NOTIFICATION.md`)가 아니라
`https://github.com/<owner>/<name>/blob/<branch>/...` 형태의 URL이다.
여기서 `<branch>`는 **설치된 commit이 아니라 원격의 실제 default
branch**(같은 네트워크 호출이 `--symref`로 이미 알아낸 값)를 쓴다.
"이미 설치된 target이 나중에 이 add-on을 받는" 부트스트랩 경로에서는,
target에 남아있는 `harness_source.commit`이 이 문서 자체가 생기기 전의
버전일 수 있다 — 그 commit에 고정했다면 target이 처음 받는, 가장 중요한
알림이 그대로 404로 연결됐을 것이다.

hook 항목은 `install_policy_binding_hook.py`와 동일한 절제된 원칙을
따른다 — 추가만 하고, 중복이면 거부하며, `.claude/`를 만들지 않고, symlink를
따라가지 않고, 실패하면 두 artifact(점검 스크립트 + hook 항목)를 함께
되돌린다. `timeout: 20`이 hook 항목 자체에 박혀 있는데, 이는 이 플랫폼의
command hook 기본 timeout(600초)보다 훨씬 짧게, 점검 스크립트 자신의
5초 네트워크 timeout보다는 넉넉하게 잡아 전체 hook 호출을 한 번 더
제한한다.

`install_version_notification_hook.py --apply`는 실제 쓰기 구간 전체를
target root에 대한 non-blocking exclusive `flock`으로 감싼다 —
`update_embedded_harness.py`와 `synchronize_embedded_harness.py`가 이미
쓰는 것과 같은 협조적 메커니즘이다. 같은 target에 대해 이 lock을 지키는
다른 lifecycle 작업이 동시에 진행 중이면, 아무것도 쓰지 않고 즉시
거부한다. lock을 얻은 뒤에는 계획 전체(선결 조건 포함)를 다시 실행한다
— lock 없이 읽은 첫 계획은 lock을 얻기 전 임의의 시점에 무효화될 수
있기 때문이다(예: 다른 작업이 `.claude/settings.json`은 건드리지
않은 채 `.ai-harness-installation.json`만 지우는 uninstall). 이는
`synchronize_embedded_harness.py`가 이미 쓰는 "lock 아래에서
재분류" 원칙과 같다.

Windows에는 디렉터리 `flock`이 없으므로, 같은 자리에서 Core-only
installer의 Windows lock(target root의 file ID로 이름을 정한 named
mutex)을 그대로 쓴다. 두 installer가 같은 이름을 만들므로 POSIX `flock`과
마찬가지로 서로 직렬화된다. hook의 interpreter 선택은
[HARNESS_POLICY_BINDING.md](HARNESS_POLICY_BINDING.md)의 "Windows" 절과
같다.

`--harness-root`의 신원 대조에 쓰는 신뢰 host는 `--trusted-host`로
바꿀 수 있다(기본값 `github.com`). GitLab이나 self-hosted forge에
있는 harness는 이 옵션 없이는 애초에 이 add-on을 설치할 방법이
없으므로(신원 검증 자체가 항상 거부한다), 아래 "GitHub 아닌 호스트"
한계의 우회 경로를 실제로 쓰려면 설치 시점부터 이 옵션이 필요하다.

`.claude/settings.json`을 쓸 때 `install_policy_binding_hook.py`가 쓰는
공유 원자적 쓰기 함수(`_write_atomically`)를 재사용하지 **않는다**.
그 함수의 staging 경로(`.settings.json.ai-harness-staging`)는 고정된
이름이라, 같은 파일에 같은 방식으로 쓰지만 이 target-root lock을 전혀
지키지 않는 그 프로그램과 이름이 겹친다. 여러 라운드에 걸쳐 "그 경로에
있는 게 내 것인지"를 사전 확인(check-then-act)으로 좁혀 보려 했지만,
좁힐수록 창이 작아질 뿐 결코 0이 되지 않았다 — 그래서 이 프로그램은
매 호출마다 프로세스 ID와 무작위 토큰을 섞은 **고유한** staging 이름을
쓰는 자체 쓰기 함수(`_write_config_atomically`)로 바꿨다. 이러면 두
프로그램이 같은 staging 이름을 놓고 다툴 일 자체가 없어진다. 그
함수는 staging 쓰기뿐 아니라 최종 `os.replace`까지 같은 정리 범위 안에
두므로, 어느 단계가 실패하든 staging 잔여물을 남기지 않는다 —
`_write_atomically` 자신의 `os.replace`가 그 함수의 try/except 밖에
있어서 실패 시 staging file을 남기던 것이 애초에 여러 라운드에 걸친
문제의 근본 원인이었다.

최종 `config_path`에 대한 `os.replace` 자체는 여전히 두 프로그램이
공유하는 이름을 놓고 벌어지는 단일 원자적 연산이다 — 이는 독립적으로
협조하지 않는 두 writer가 같은 파일을 갱신하는 상황에 내재된 성질이며,
나중에 실행되는 쪽이 이긴다(동기화되지 않은 두 writer가 같은 파일에
쓸 때 이미 갖는 것과 같은 "마지막 쓰기가 이긴다" 결과). rollback이
`previous_config`를 복원하기 전에는 항상 현재 내용을 이 invocation이
마지막으로 쓴 내용(`rendered_config`)과 대조한다 — 일치하면(자기 몫을
안전하게 되돌릴 수 있음) 복원하고, 자신의 forward write가 애초에
반영되지 않았다면(현재 내용이 여전히 `previous_config`와 같으면)
아무것도 하지 않으며, 둘 다 아니면(다른 writer의 성공한 변경이 그
사이에 들어왔으면) 절대 덮어쓰지 않고 정직하게 `rollback-incomplete`로
보고한다.

## 이 계약이 하지 않는 것

- **자동 적용하지 않는다.** 커밋이 다르다는 사실만 알릴 뿐, 무엇을
  적용할지 결정하고 실행하는 것은 언제나 사람의 몫이며
  `synchronize_embedded_harness.py`의 승인 체인을 그대로 거친다.
- **원격이 "더 새롭다"고 증명하지 않는다.** `ls-remote`만으로는 ancestry를
  확인할 수 없으므로, 이 도구는 두 커밋이 다르다는 사실까지만 말하고
  방향은 사람의 판단에 맡긴다.
- **push하지 않는다.** 이 harness는 설치된 target들의 registry를
  갖지 않으므로, 중앙에서 "당신들 업데이트하세요"라고 밀어줄 방법이
  없다. 각 target이 스스로 확인하는 pull 방식만 존재한다.
- Core-only installer의 19-artifact 표면을 20개로 늘리지 않는다. 위에서
  설명한 이유로, 이 add-on은 의도적으로 그 표면 밖에 남는다.
- 확인 빈도를 조절하거나 결과를 캐시하지 않는다. 매 세션 시작마다 한 번
  가벼운 `ls-remote`를 시도하는 것이 현재 설계다 — 나중에 필요하면
  다듬을 수 있는 지점이지, 이번 범위를 막는 조건은 아니다.
- **GitHub 아닌 호스트를 자동으로 알아내지 않는다.** 기본 원격 URL은
  `harness_source.repository`("owner/name")로부터 `https://github.com/...`를
  합성한 것뿐이다. `harness_source`는 이 harness 전체가 공유하는 스키마이며
  스킴·호스트를 담지 않으므로(자격증명 저장을 막기 위한 바로 그 설계),
  GitLab이나 self-hosted forge에 있는 harness는 이 기본값이 틀린 호스트를
  가리켜 매 세션 조용히 `check-unavailable`만 보고한다. 이 스키마를
  넓히는 것은 이 add-on 하나의 범위를 넘는 저장소 전역 변경이므로 이번
  범위에서는 다루지 않는다. 같은 이유로 `install_version_notification_hook.py`의
  `--harness-root` 신원 대조도 기본은 `github.com`만 신뢰한다 — 이 옵션이
  없으면 그런 host의 harness는 애초에 add-on 자체를 설치할 방법이
  없으므로, `--trusted-host`로 그 host를 명시해야 한다:

  ```bash
  python3 scripts/install_version_notification_hook.py \
    --harness-root PATH --target-root PATH --trusted-host gitlab.example.com --apply
  ```

  그 뒤 add-on 설치 후 hook 명령에 자격증명 없는 `--remote-url`을
  직접 추가한다:

  ```json
  "command": "python3 \"${CLAUDE_PROJECT_DIR}/.ai-harness-check_harness_version.py\" --target-root \"${CLAUDE_PROJECT_DIR}\" --hook-mode --remote-url https://gitlab.example.com/owner/name.git"
  ```

  `--remote-url`은 authority에 자격증명이 박혀 있거나 query string/fragment를
  담고 있으면 거부되므로(위 참고), 이렇게 손으로 추가하는 값도 같은
  안전 검사를 통과해야 한다.
- **notice의 문서 링크가 언제나 존재를 보장하지는 않는다.** 기본은
  이번 comparison이 실제로 조회한 원격(기본 URL이든 `--remote-url`
  override든)의 실제 default branch 최신 커밋을 가리킨다(부트스트랩
  케이스에서 설치된 커밋보다 안전한 선택 — 위 참고). host가
  `github.com`이 아니면 링크를 아예 만들지 않는다 — GitLab은
  `/-/blob/`처럼 다른 URL 관례를 쓰므로, 틀린 링크를 추측해서 보여주는
  것보다 링크를 생략하는 쪽이 정직하다. `github.com`인 경우에도, 원격
  default branch가 이 문서가 생기기 이전 커밋으로 rollback/force-push
  되거나, 이 기능 자체가 아직 default branch에 merge되지 않은 feature
  checkout에서 add-on이 설치된 경우에는 이 링크도 여전히 깨질 수 있다.
  실제로 존재하는 커밋을 알아내려면 설치 시점에 "체커 스크립트가 실제로
  복사된 정확한 커밋"을 target에 별도로 보존해야 하는데, 이는 새
  artifact 하나를 더 만드는 일이라 이번 범위에서는 하지 않는다. notice
  자체(설치된 커밋, 원격 커밋, branch)는 이 링크와 무관하게 항상
  정확하므로, 링크가 깨지거나 없는 것은 "더 알아보기" 경로 하나가
  막히는 일이지 알림의 핵심 정보가 틀리는 일은 아니다.
- **rollback의 "복원 전 대조"도 이론적으로는 완전히 원자적이지 않다.**
  현재 내용을 읽어 대조한 뒤 복원하는 두 단계 사이에도, 그 짧은 틈에
  `install_policy_binding_hook.py`(이 lock을 지키지 않는 별개 프로그램)가
  끼어들 여지가 이론상 남는다. 두 프로그램을 진짜로 직렬화하려면
  `install_policy_binding_hook.py` 쪽에도 같은 lock 참여를 요구해야
  하는데, 그건 이미 별도로 존재하는 계약을 바꾸는 일이라 이번 add-on의
  범위를 넘는다. staging 이름을 고유하게 만든 수정이 실제로 반복
  재현됐던 문제(다른 프로그램의 staging file을 오인해서 지우는 것)는
  막았고, 이 잔여 틈은 그보다 훨씬 좁고 아직 실제로 재현되지 않은
  이론적 경우로 받아들인다.

## 사용법

```bash
python3 scripts/check_harness_version.py --target-root PATH
python3 scripts/check_harness_version.py --target-root PATH --hook-mode
```

add-on 설치는 미리보기가 기본값이고 `--apply`를 명시할 때만 target에 쓴다.

```bash
python3 scripts/install_version_notification_hook.py --harness-root PATH --target-root PATH
python3 scripts/install_version_notification_hook.py --harness-root PATH --target-root PATH --apply
```

`--harness-root`가 필요한 이유는 `install_policy_binding_hook.py`와
다르다 — 그쪽은 이미 target에 있는 readiness checker를 참조만 하지만,
이 add-on은 점검 스크립트 자체를 처음으로 target에 복사해야 하기
때문이다.

그만큼 이 복사는 더 신중하게 검증된다. `--harness-root`가 실제
Git repository인지 확인하는 것만으로는 부족하다 — 그저 우연히
`scripts/check_harness_version.py` 경로에 파일이 있는 무관한 repository일
수도 있고, 그 내용이 매 세션 자동 실행될 코드가 된다. 그래서
`--harness-root`의 `remote.origin.url`을 target의 보존된
`harness_source.repository`와 대조해 정확히 일치할 때만 신뢰하고, 그 뒤
`git show HEAD:...`로 커밋된 bytes만 읽는다(일치하지 않는 remote가
없거나 다르면 거부).

이 대조는 owner/name만으로는 충분하지 않다 — `harness_source.repository`
자체가 애초에 호스트를 담지 않으므로(이 harness 전체의 자격증명 안전
설계), `https://attacker.example/<실제-owner>/<실제-repo>.git`도
owner/name만 보면 정확히 일치한다. 그래서 `--harness-root`의 remote
host가 `github.com`인지도 별도로 요구한다 — 이 기능의 기본 원격 URL
합성이 이미 하는 것과 같은 GitHub 전용 가정이며, 같은 이유(target이
호스트를 기록하지 않음)로 다른 호스트에 대한 자동 우회는 제공하지
않는다. 이 두 단계를 통과한 뒤에도 `HEAD`가 실제로 신뢰할 만한 커밋을
가리키는지까지는 증명하지 않는다 — `--harness-root`는 이 저장소의 다른
프로그램들이 이미 그렇듯 운영자가 공급하는 신뢰 anchor다.
