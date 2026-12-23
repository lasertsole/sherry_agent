# 🛡️ 도구 샌드박스: terminal, python_repl, PTC

[English](README.md) · [中文](README.zh.md) · **한국어** · [日本語](README.ja.md)

> 에이전트가 모델이 시작한 코드 실행을 어떻게 구속하는지: 모든 자식 프로세스 생성 시점에 환경 변수를 무조건 세척하고, 가능하면 OS 네이티브 샌드박스로 감싸며, 의도적인 우회에는 사람의 승인 게이트를 둡니다.

세 도구가 모델이 여러분의 머신에서 코드를 실행하게 합니다: `terminal`(셸 명령), `python_repl`(자식 프로세스 안의 Python), 그리고 PTC의 `execute_code`(RPC 브리지로 실제 도구를 호출할 수 있는, 자식 프로세스 안의 더 긴 Python 스크립트)입니다. 환각되거나 주입된 명령 하나가 환경 변수에서 API 키를 읽거나, 프로젝트 밖에 파일을 쓰거나, 다른 프로세스를 건드릴 수 있습니다. 샌드박스 계층은 이 세 가지를 모두 제한합니다.

사실의 기준(source of truth): `agent/tools/pub_base/env_scrub.py`, `agent/tools/pub_base/sandbox.py`, `agent/tools/pub_base/sandbox_bwrap.py`, `agent/tools/pub_base/sandbox_seatbelt.py`, `agent/tools/pub_base/sandbox_win.py`, `agent/tools/pub_base/shell_resolver.py`, `agent/tools/pub_base/path_utils.py`, `agent/tools/file_tools/`, `agent/tools/terminal/`(core.py 파사드 + `_internal/`), `agent/tools/python_repl.py`, `agent/tools/ptc/runner.py`, `agent/middlewares/humanInTheLoop/`, `agent/middlewares/path_guard/`, `agent/security/command_interception/`.

## 목차

- [개요와 위협 모델](#-개요와-위협-모델)
- [격리 기능과 우선순위](isolation/README.ko.md)
- [landlock 폴백](#landlock-폴백linux-bwrap-없음)
  - [🧱 격리 기능](isolation/README.ko.md#-격리-기능)
  - [📊 우선순위 매트릭스](isolation/README.ko.md#-우선순위-매트릭스)
- [구현과 아키텍처](#%EF%B8%8F-구현과-아키텍처)
- [설정과 사용법](#%EF%B8%8F-설정과-사용법)
- [명령 차단 엔진](#command-interception-engine)
- [테스트](#-테스트)
- [정직한 한계 고지](#%EF%B8%8F-정직한-한계-고지)

## 🎯 개요와 위협 모델

| 노출 영역 | 샌드박스가 없을 때 | 방어 |
| :-------- | :----------------- | :--- |
| **환경 변수 속 시크릿** | 자식 프로세스가 `*_API_KEY`를 포함한 모든 변수를 상속 | L1 환경 변수 세척 |
| **파일시스템 쓰기** | 자식이 에이전트 사용자가 쓸 수 있는 어디든 기록 | L2 OS 샌드박스: Windows는 AppContainer, Linux / macOS는 bwrap / Seatbelt |
| **파일시스템 읽기** | 자식이 `~/.ssh`, `.env`, 각종 자격 증명 저장소를 읽음 | L2 리드 실드(민감 경로 마스킹, Linux / macOS. Windows는 AppContainer 패키지 ID로 격리) + terminal 민감 파일 정규식 |
| **파일 도구 경로 인자** | 도구 호출이 `read_file`에 트래버설 또는 하드 거부 경로를 요청 | §5 외부 경로 게이트 + §6 세 개의 구조적 게이트 + §7 `PathGuard`(외부 경로는 여전히 HITL 경유) |
| **셸 명령 인자** | `terminal(commands=…)` / `python_repl(query=…)`가 자격 증명 파일을 지목 — 이들은 경로 인자가 아니라 경로 게이트가 보지 못함 | §7 `PathGuard`의 명령 스크린(하드 거부 바닥 + sherry 자체 허용 목록, 리터럴 `cd` 추적; 나머지 외부 경로는 OS 샌드박스 담당) |
| **프로세스 / 세션 범위** | 자식이 네임스페이스를 공유하고 부모보다 오래 살 수 있음 | L2 `--unshare-all`, `--die-with-parent`; Windows는 Job Object(`ActiveProcessLimit`, `JobMemoryLimit`, `KILL_ON_JOB_CLOSE`) |
| **의도적 우회** | 서버 측 호출자가 `sandbox=False`를 요청 | 사람 승인 게이트 (HITL) —— `full_access` 세션은 건너뜀. LLM 스키마는 이 플래그를 노출하지 않음 |
| **클래스 내성 탈출** | `().__class__.__base__.__subclasses__()`가 `open`/`__import__` 없이 `os`/`subprocess`에 도달 | AST 가드(`pub_base/safe_exec.py`)가 자식 프로세스 시작 전에 dunder 속성 접근을 거부——**리터럴 `str.format`/`format_map` 필드**를 통한 dunder(`"{0.__class__}".format(x)`)도 포함. 비리터럴 템플릿은 문자열만 반환하므로 허용 |
| **프로그래매틱 도구 호출 (PTC)** | 생성된 `execute_code` 자식 스크립트가 실제 도구를 호출해 파일시스템에 직접 닿을 수 있음 | L1 환경 변수 세척 + L2 OS 샌드박스 래핑(`terminal` / `python_repl`과 같은 백엔드) + 제한 builtins(`getattr`/`type`/`dir`/`vars` 없음) + 임포트 허용 목록 + 같은 AST 가드 |

두 계층과 하나의 게이트 — 여기에 파일 도구만의 경로 방어 스택이 더해집니다:

- **L1. 환경 변수 세척**(`scrub_env`): 무조건, 모든 생성 시점에서 실행. 사람이 `sandbox=False`를 승인한 경우에도 예외 없음. 비밀 이름 변수를 제거할 뿐 아니라 **시작 훅 변수**(`PYTHONPATH`, `BASH_ENV`, `ENV`, `NODE_OPTIONS` 등)를 자체 허용 목록보다 높은 우선순위로 차단하여, 부모 환경을 설정한 사람이 고른 스크립트를 읽거나 모듈을 import 하는 일을 자식 프로세스에 허용하지 않습니다. 로더 변수(`LD_PRELOAD`, `LD_LIBRARY_PATH` 등)는 `SHERRY_STRICT_ENV_HIJACK=1` 일 때만 차단합니다——컨테이너 런타임이 실제로 설정하며 제거하면 모든 자식 프로세스가 시작되지 않기 때문입니다.
- **L2. OS 네이티브 샌드박스**: Linux는 bubblewrap, macOS는 Seatbelt, Windows는 **AppContainer**(사용자별 패키지 SID가 허용된 쓰기 루트에만 접근) + **제한 토큰**(모든 권한 제거) + **Job Object**(프로세스/메모리 상한, kill-on-close) — 쓰기 봉쇄, 읽기 격리, 선택적 네트워크 차단([§2](isolation/README.ko.md#2-os-네이티브-샌드박스-백엔드-l2) 참조).
- **사람 승인 게이트**: 서버 측 `sandbox=False` 우회는 메인 세션에서만 가능하며 HITL 인터럽트를 거칩니다. 모델은 요청할 수 없습니다: `terminal`과 `python_repl` 호출 스키마에 `sandbox` 필드가 없고(2026-11-09 감사 H2), 정책은 서버가 소유합니다. 사용자가 세션을 **완전 접근**으로 전환하면 그 세션에서 파생된 자식 에이전트가 그 선택을 상속합니다(spawn 시 `sandbox_operator` 표시). OS 백엔드가 없는 호스트에서도 자식이 AUTO 강등을 쓸 수 있습니다——해당 세션의 승인 게이트는 사용자가 이미 제거했기 때문입니다.
- **PTC(`execute_code`)**: executor 전용이고 `sandbox` 플래그가 없으므로 항상 샌드박스를 요청합니다 — 자식 argv는 같은 L2 백엔드로 감싸집니다. `SANDBOX_POLICY=required`와 `auto`는 백엔드가 없으면 실행을 거부합니다——PTC에는 HITL 경로가 없어 강등하지 않습니다(명시적 `off`일 때만 샌드박스 없이 실행. [격리 §2](isolation/README.ko.md#2-os-네이티브-샌드박스-백엔드-l2) 참조).
- **파일 도구 경로 게이트**([격리 §5–§7](isolation/README.ko.md#5-외부-파일-경로-게이트파일-도구)): `resolve_project_path()`의 세 개의 구조적 게이트와 `O_NOFOLLOW` I/O, 가상 경로 렌더링, 검색 컨테인먼트, 6단계 외부 경로 승인 흐름, 그리고 `PathGuard` 미들웨어 스크리닝.

## ⚙️ 구현과 아키텍처

### 정책: `SandboxPolicy`

`SANDBOX_POLICY` 환경 변수에서 파싱되는 세 가지 상태:

| 값 | 의미 |
| :- | :--- |
| `required`(권장 배포 값; 번들 `.env`는 `auto`) | 백엔드 사용 불가 ⇒ 명령을 거부, 샌드박스 없이 절대 실행하지 않음 |
| `auto` | 백엔드 사용 불가 ⇒ 메인 세션의 대화형 호출은 샌드박스 우회 HITL 카드로 승인을 요청(헤드리스는 자동 거부, confirm-all 카드에는 안내 추가). 하위 에이전트/백그라운드 호출과 PTC는 거부(HITL 경로 없음). 명시적 `off`일 때만 샌드박스 없이 실행 |
| `off` | 샌드박싱 완전 비활성화 |

환경 변수가 없을 때 `read_policy()`의 폴백은 여전히 `auto`입니다(구동 중인 설치가 자신의 설정을 유지하도록). 반면 번들 `.env`의 값은 `auto`입니다. 배포에서는 `required`를 명시하세요 — 백엔드가 동작하지 않는 호스트에서 `auto`는 모든 대화형 셸 명령을 승인 카드로 보내고(헤드리스는 거부), PTC는 실행 자체를 거부하기 때문입니다(HITL 경로 없음). 이는 가정이 아니라 실측입니다: **커널이 user namespace를 지원하지 않는** 호스트(Ubuntu 24.04 기본 AppArmor 정책, PRoot/컨테이너 호스트)에서는 `bwrap` 바이너리가 있어도 동작하지 않습니다. 부팅 시 실제 정책과 백엔드를 출력하고(`sandbox: policy=… backend=… available=…`), `required`가 충족되지 않으면 ERROR와 함께 수정 명령을 안내하며, `SANDBOX_STRICT_BOOT=1`이면 시작을 거부합니다. 실행 중에는 `GET /sandbox/status`가 같은 상태를 돌려줍니다.

`parse_policy`는 공백을 제거하고 대소문자를 무시하여 매칭하며, 모르는 값에는 `ValueError`를 던집니다: 잘못 입력된 안전 설정은 반드시 크게 실패해야지 조용히 기본값으로 떨어지면 안 됩니다. `read_policy()`는 **매번** `os.getenv`를 호출합니다(가져오기 시점 캐시 없음), 그래서 런타임 변경이 즉시 반영됩니다.

### 백엔드 계약과 디스패치

`SandboxBackend`는 모든 백엔드가 구현하는 ABC입니다:

- `probe() -> bool`: 절대 예외를 던지지 않아야 합니다. 백엔드가 자체 프로브 예외를 잡고 `False`를 반환합니다.
- `wrap(cmd, env, writable_roots) -> (argv, env)`: 감싸진 argv와 env를 반환하며, list 형태로 직접 exec됩니다(셸 없음). `writable_roots`는 그 명령이 얻는 **유일한** 쓰기 면입니다(호출 세션의 프로젝트 디렉터리와, `terminal` / `python_repl`의 경우 그 세션 자신의 `SESSIONS_DIR/<session_id>` 트리 — plans, attachments, uploads, `evicted/` 미리보기, scratch 파일 — 이며, 공용 정규화 함수가 `TEMP_DIR`를 덧붙입니다 — 샌드박스 자체가 쓸 수 있는 임시 공간을 필요로 하기 때문입니다). 이 인자는 **필수**이며 빈 리스트는 `ValueError`를 던집니다. 기본값을 주면 인자를 빠뜨린 호출 지점이 '`ROOT_DIR` 전체가 쓰기 가능'이라는 옛 동작으로 조용히 되돌아가는데, 그것이 바로 이 계약이 막는 쓰기 우회입니다. 계약에는 가산적 `read_only_subpaths`와 `network_policy` 키워드 인자도 추가됩니다(기존 `allow_network`/`wrap_backend` 호출은 호환 유지).

`get_backend(policy)`의 디스패치:

1. `OFF`는 즉시 `None`을 반환: 프로브 없음, 가져오기 없음, 서브프로세스 없음.
2. `platform.system()`의 플랫폼 레지스트리에서 등록된 팩토리로 백엔드를 구성합니다. Linux는 **복합 팩토리**입니다: `BwrapBackend.probe()`가 성공한 경우에만 `BwrapBackend`를 반환하고, 실패하면 `LandlockBackend`로 폴백합니다(`bwrap`이 없는 슬림 컨테이너도 샌드박스 없이 실행되는 대신 커널 LSM 샌드박스를 얻습니다). macOS → `SeatbeltBackend`, Windows → `WinSandboxBackend`. 모두 **지연 가져오기** 팩토리로 등록됩니다(`ImportError`는 "사용 불가"이지 크래시가 아님). 팩토리가 등록되지 않은 플랫폼에는 백엔드가 없습니다. `register_sandbox_backend(system, factory)`로 추가/교체할 수 있으며, 중복 등록은 `replace=True` 없이는 거부됩니다.
3. 백엔드가 존재하지만 `probe()`가 실패하면: `REQUIRED`는 `RuntimeError("Required sandbox unavailable on {system}")`를 던지고, `AUTO` / `OFF`는 `None`을 반환합니다.

### 도구 통합

`SafeShellTool`(이름 `terminal`)과 `TimedPythonREPLTool`(이름 `python_repl`)의 `_run`/`_arun`에는 서버 측 호출자를 위한 내부 `sandbox: bool = True` 파라미터가 남아 있지만 LLM이 보는 스키마에는 **없습니다**(terminal은 `commands`/`run_in_background`/`timeout`, python_repl은 `query`/`timeout`). 모델이 위조한 `sandbox=false`는 스키마 검증에서 버려집니다. PTC의 `ExecuteCodeTool`(이름 `execute_code`)에는 `sandbox` 파라미터가 전혀 없습니다 — executor 전용이며 항상 샌드박스를 요청합니다.

- **샌드박스 경로**: `backend.sandbox_shell(cmd_str)`가 shell을 제공하고 `backend.wrap(shell_argv, env, roots)`가 감쌉니다. POSIX는 `/bin/sh -c`, Windows는 AppContainer 활성 시 `cmd.exe /c`(Git Bash/MSYS2는 AppContainer 안에서 초기화할 수 없음), `SHERRY_WIN_SANDBOX_APPCONTAINER=0`이면 Git Bash로 돌아갑니다(bash가 없을 때만 `COMSPEC`). python_repl과 PTC 자식도 같은 형태입니다. 감싸진 argv는 list로 exec되고 셸 kwargs는 전혀 없습니다. `roots`는 **세션의 프로젝트 디렉터리**(`current_project_dir(session_id)` / PTC 자식의 cwd)이며 명령의 cwd와 같은 출처입니다 — 그래서 쓰기 면과 작업 디렉터리가 어긋날 수 없습니다. 저장소 밖에 바인딩한 프로젝트 디렉터리는 쓰기 가능해지고(예전에는 EROFS), 저장소 자체는 쓰기 불가가 됩니다(예전에는 가능했고, 그것이 terminal로 외부 경로 게이트를 우회하는 길이었습니다). `terminal`과 `python_repl`은 여기에 그 세션 자신의 `SESSIONS_DIR/<session_id>` 트리(`with_own_session_root`, 필요 시 생성)를 더합니다 — 파일 도구가 HITL 없이 읽고 쓰는 사적 실행 상태이며, 프로젝트가 다른 곳에 바인딩되어 있어도 자기 파일을 만들고 고치고 지울(`rm`) 수 있게 합니다. 추가되는 것은 **그 하나의** 세션 디렉터리뿐이며, 공용 sessions 루트와 다른 세션은 읽기 전용으로 남습니다. PTC는 자신의 cwd를 유지합니다.
- **베어 실행은 기록됩니다**: 증거 원장 행이 `sandboxed: false`를 담고, 샌드박스 우회 승인 카드가 `⚠ UNSANDBOXED`와 그 의미를 표시합니다 — 승인하는 사람이 읽고, 나중에 원장을 감사해도 찾을 수 있습니다.
- **폴백 경로(사용 가능한 백엔드 없음)**: 플랫폼에 백엔드가 없거나 정책이 `off`이거나 `probe()`가 실패한 경우 — terminal은 명령을 `" && "`로 연결하고 Git Bash가 있으면 그것을, 없으면 `shell=True`를 씁니다. python_repl은 `[sys.executable, "-c", script]`를 list로 띄웁니다. 메인 HITL 경로에서는 이 강등을 도구 실행 **전에** 승인하며, 헤드리스 턴은 자동 거부하고 하위 에이전트/백그라운드 호출과 PTC는 즉시 거부합니다(승인 경로 없음).
- **`python_repl`의 이미지 반환**: 자식 프로세스가 `emit_image(path)`를 노출하고, 경로는 결과 엔벨로프에 실려 도구가 `native_image_content`를 통해 `[text, image_block]`을 반환합니다(`browser_screenshot`과 같은 능력 판정·축소) — 네이티브 비전이 없는 모델은 텍스트와 경로를 그대로 받습니다. 제한된 builtins에는 `open`/`__import__`가 없으므로 파일이 **이미 존재**해야 합니다(다른 도구가 썼거나 코드가 알려진 경로를 지정). 없으면 텍스트만 남고, REPL 스스로 차트를 만들 수는 없습니다(matplotlib import 불가).
- **모든 경로에서 무조건**: `env=scrub_env()`와 `cwd=str(ROOT_DIR)`(cwd 고정). 두 도구는 같은 포그라운드 기본 제한 시간을 공유하고(기본 120초: `TERMINAL_TIMEOUT`, `PYTHON_REPL_TIMEOUT`은 terminal의 기본값을 따름) 호출별 `timeout`도 받습니다(상한 `terminal_max_timeout_seconds` = 600초). 만료 시 단순 sleep 외에는 공유 terminal 백그라운드 작업 표로 넘어가 출력이 보존되고(`terminal_bg(action='output', ...)`로 읽고 압축 후에도 재주입됨), 단순 sleep만 죽입니다. PTC는 자체 `ptc_timeout_seconds`를 강제하고 자식의 프로세스 그룹에 SIGKILL합니다.
- **오류 표면화**: `REQUIRED`인데 백엔드가 없으면 terminal은 `RuntimeError`를 `ToolException`으로 감싸고(`handle_tool_error=True`가 그대로 표면화), python_repl은 원시 `RuntimeError`를 그대로 던지며, PTC는 아무것도 spawn하기 전에 `status: "sandbox_unavailable"` 엔벨로프를 반환합니다.
- **강등 로그**: 이번 호출이 샌드박스를 원했는데 백엔드가 없고 정책이 `off`가 아니면, `terminal` / `python_repl`은 정확히 한 줄의 loguru INFO를 남긴 뒤 샌드박스 없이 실행합니다 — 메인 HITL 경로에서는 샌드박스 우회 카드가 이미 표시·승인되었습니다:

  - `terminal: sandbox unavailable (policy=auto) — running unsandboxed (HITL-gated when an operator is in scope)`
  - `python_repl: sandbox unavailable (policy=auto) — running unsandboxed (HITL-gated when an operator is in scope)`
  - PTC는 결과 봉투에 `status: sandbox_unavailable`을 반환하고 자식을 spawn하지 않습니다. `SANDBOX_POLICY=off`일 때만 샌드박스 없이 실행합니다

## 🛠️ 설정과 사용법

### `SANDBOX_POLICY`

```bash
# .env 또는 셸 환경 변수
SANDBOX_POLICY=auto      # required | auto | off (대소문자 무시, 기본값: auto)
```

잘못된 값은 조용히 기본값을 쓰는 대신 처음 사용 시점에 `ValueError`를 던집니다. 이 변수는 도구 호출마다 다시 읽히므로 런타임에 바꿀 수 있습니다.

### `SANDBOX_STRICT_BOOT`

```bash
# .env 또는 셸 환경
SANDBOX_STRICT_BOOT=1    # SANDBOX_POLICY=required가 충족되지 않으면 시작 거부
```

기본값(미설정)은 경고만 하므로 동작하는 샌드박스가 없는 개발 호스트도 시작됩니다.

### `SANDBOX_READ_ALLOWLIST` / `SANDBOX_READ_EXTRA`

```bash
# .env 또는 셸 환경
SANDBOX_READ_ALLOWLIST=1              # 기본 OFF: 먼저 scripts/sandbox_smoke.py 실행
SANDBOX_READ_EXTRA="~/.cache:~/.local/share"
```

켜면 읽기 면은 '파일시스템 전체 읽기 전용'이 아니게 됩니다: 시스템 디렉터리(`/usr`, `/bin`, `/lib`, `/etc` …), 해석된 `writable_roots`, 그리고 `SANDBOX_READ_EXTRA`(기본 `~/.cache` — npm/pip/uv 캐시)만 마운트하고 `/home` `/root` `/mnt` `/media` `/srv` `/run`은 빈 뷰로 덮습니다(bwrap). Seatbelt에서는 읽기를 기본 거부하고 위 경로만 다시 엽니다. **기본값은 OFF**입니다. 두 백엔드 모두 샌드박스가 실제로 동작하는 머신에서 검증된 적이 없기 때문입니다: 대상 호스트에서 먼저 `uv run --no-sync python scripts/sandbox_smoke.py`를 실행하세요(쓰기 면과 읽기 면을 점검하고, `SANDBOX_READ_ALLOWLIST=1`에서는 화이트리스트 밖 읽기가 실패하는지도 검증합니다). 켜지 않으면 샌드박스 안에서도 임의의 사용자 파일을 읽을 수 있습니다(자격 증명 경로 5개와 `.env` 파일만 차단).


### `SHERRY_DENY_READ_PATHS`

```bash
# .env 또는 셸 환경 변수(os.pathsep 구분; ~ 확장)
SHERRY_DENY_READ_PATHS="~/.kube:~/.config/gcloud"
```

두 OS 백엔드의 리드 실드 목록에 경로를 추가합니다([격리 §2](isolation/README.ko.md#2-os-네이티브-샌드박스-백엔드-l2)의 기본 목록은 항상 포함). 이 변수는 `wrap()` 호출마다 읽힙니다.

### `SANDBOX_NETWORK`

```bash
# .env 또는 셸 환경(terminal/python_repl의 각 샌드박스 호출에서 읽음)
SANDBOX_NETWORK=inherit   # inherit | deny | allow | ask(기본값: inherit)
```

- `inherit`(기본값): 각 백엔드의 기존 동작 유지 — bwrap은 네트워크 차단(`--unshare-all`, `--share-net` 없음), Seatbelt/Landlock은 호스트 네트워크 유지, Windows는 `SHERRY_WIN_SANDBOX_BLOCK_NETWORK`를 따름.
- `deny`: bwrap은 사설 네트워크 네임스페이스 유지(`--share-net` 없음); Seatbelt는 `(deny network*)` 추가; Windows는 AppContainer에 `block_network=true` 강제; Landlock은 네트워크 훅이 없으므로 경고 한 번 후 호스트 네트워크 유지(명시적 능력 한계).
- `allow`: bwrap은 `--share-net` 추가; Seatbelt는 그대로; Windows는 `internetClient` 유지; Landlock은 그대로.
- `ask`: 기본은 `deny`처럼 네트워크를 차단하고, 호출별 `network_access=true` 요청은 메인 세션 운영자에게 일회성 승인을 요청합니다(headless/서브에이전트 거부). 승인되면 해당 호출에만 `ALLOW`를 전달합니다.
- PTC(`execute_code`)는 loopback RPC 브리지를 위해 `allow_network=True`를 유지하며 이 스위치의 적용을 받지 않습니다.
- 샌드박스 내 네트워크 명령이 실패하고(`curl`/`wget`/git-remote 비정상 종료) 정책이 `deny`이면 오류 텍스트 끝에 `network disabled by SANDBOX_NETWORK=deny`를 덧붙입니다.

### `SANDBOX_PROTECTED_SUBPATHS`

```bash
# 추가 프로젝트 상대 경로(os.pathsep 구분; 기본 경로는 항상 보호)
SANDBOX_PROTECTED_SUBPATHS=".git/objects/info"
```

각 쓰기 루트 안에서 읽기 전용으로 유지하는 경로: `.git/hooks`, `.git/config`, `.sherry`(`.git` 전체는 쓰기 가능한 채로 두어 `git add` / `git commit`이 계속 동작). env 항목은 기본 목록에 **추가**되며, 상대 경로이고 `..`를 포함하지 않으며 해석 후 프로젝트 루트 안이어야 합니다(잘못된 항목은 `ValueError`). bwrap은 뒤따르는 `--ro-bind`로 다시 마운트하고 Seatbelt는 쓰기 허용 규칙 뒤에 `(deny file-write* (subpath ...))`를 추가합니다. Landlock(allowlist)과 Windows 백엔드는 허용된 루트에서 하위 경로를 빼낼 수 없어 경고를 한 번 기록하고 `supports_read_only_subpaths = False`를 표시합니다. terminal, python_repl, PTC가 각자의 프로젝트 루트 기준으로 전달합니다. 샌드박스 off/강등 시 정적 폴백으로 `PathGuard`도 보호 경로로 해석되는 명령 쓰기 대상을 거부합니다.

### Per-call sandbox requests (`network_access` / `extra_writable_roots`)

`terminal`과 `python_repl` 모두 모델에게 보이는 두 요청 필드를 받습니다(`sandbox` 스위치가 아님):

- `network_access: bool = false`: `SANDBOX_NETWORK=ask` 또는 `inherit`에서는 메인 세션 HITL 승인 카드(일회성)가 필요합니다. `deny`는 거부, `allow`는 중복, headless/서브에이전트는 fail-closed; 승인 시 해당 호출에만 `ALLOW`를 전달합니다.
- `extra_writable_roots: list[str] = []`: 해당 호출에만 쓰이는 기존 절대 디렉터리 최대 3개. HITL 카드는 명령과 해석된 각 경로를 표시하며, 승인은 일회성으로 이번 `writable_roots`에 합쳐지고(영속화되지 않음) `protected_subpaths_for` 검사도 받습니다. `/`, home 및 그 조상, 자격 증명/읽기 거부 트리, `.git` 내부, 보호 경로, 상대/없는 경로, 서브에이전트, `SANDBOX_POLICY=off`는 검증에서 거부됩니다.

### Windows 샌드박스 상한(`SHERRY_WIN_SANDBOX_*`)

```bash
# .env 또는 셸 환경 변수(매 wrap() 호출에서 읽음)
SHERRY_WIN_SANDBOX_MAX_PROCESSES=50     # Job Object ActiveProcessLimit(1..10000으로 클램프)
SHERRY_WIN_SANDBOX_MAX_MEMORY_MB=4096   # Job Object JobMemoryLimit(64..1048576으로 클램프)
SHERRY_WIN_SANDBOX_BLOCK_NETWORK=0      # 1 = internetClient 능력을 부여하지 않음(AppContainer 네트워크 불가)
SHERRY_WIN_SANDBOX_APPCONTAINER=1       # 0 = 제한 토큰 + Job Object만 사용, 샌드박스 shell은 Git Bash로 복귀
```

해석할 수 없는 값은 기본값으로 돌아가고 WARNING 한 줄이 남습니다. launcher는 적용하지 못한 각 계층을 Win32 오류 코드와 함께 stderr에 보고하며, 명령 자체는 계속 실행됩니다(fail-open).

### 모델이 보는 것

모델이 보는 것은 terminal의 `commands` / `run_in_background` / `timeout` / `network_access` / `extra_writable_roots`와 python_repl의 `query` / `network_access` / `extra_writable_roots`이며 `sandbox` 필드는 없습니다. 두 요청 필드는 호출별 승인 게이트가 있는 권한이며 샌드박스 스위치가 아닙니다. 스위치는 서버 측 호출자를 위해 `_run`/`_arun`에 남아 있고 기본값은 `True`입니다. 도구는 이후 정책을 적용합니다: `required`는 내부 `sandbox=False`를 거부하고, 서브에이전트/백그라운드 범위도 거부하며, 메인 세션만 아래 HITL 카드를 제공합니다.

### 사용자가 승인하거나 거부하는 방법

서버 측 호출자가 메인 세션(비-YOLO)에서 `sandbox=False`를 요청하면 그래프는 `HumanInTheLoop.after_model` 인터럽트에서 멈춥니다. 승인 전략은 원본 호출 인자를 읽으므로, 모델이 더 이상 이 필드를 만들 수 없어도 내부/진단 호출의 카드는 동작합니다.

- **approve**: `{"decisions": [{"type": "approve"}]}`로 재개. 호출이 즉시 실행됩니다(env는 세척됨, OS 샌드박스 없음).
- **reject**: `{"decisions": [{"type": "reject", "message": "..."}]}`로 재개. 도구 결과가 오류 `ToolMessage`(`User denied: <msg>. <BLOCKED_MESSAGE>`)가 되고 아무것도 실행되지 않습니다.

터미널 승인 카드는 백엔드가 `allowed_decisions`에 `session`을 넣은 경우에만 **세션 내 허용**을 표시합니다(카드에 도달한 캐시 가능한 일반 명령). 선택하면 명령의 처음 두 단어 패턴이 session allowlist에 기록되어 이후 일치 명령은 카드를 띄우지 않습니다. **approve**는 여전히 이번 한 번만 허용합니다. 위험 명령, confirm-all 모드, clawhub 원격 실행은 session 캐시를 제공하거나 기록하지 않으며, 이전에 일치 패턴이 저장되어 있어도 위험 명령은 session allowlist를 건너뜁니다.

### landlock 폴백(Linux, bwrap 없음)

`agent/tools/pub_base/sandbox_landlock.py`는 두 번째 Linux 백엔드입니다. bwrap이 없는 환경(슬림 컨테이너, distroless 이미지)에서는 커널 수준 landlock LSM(Linux 5.13+)이 외부 바이너리 없이 명령을 제한합니다. 규칙 집합은 **허용 목록** 방식 — 시스템 트리(`/usr /bin /sbin /lib /lib64 /etc /opt /dev /proc /sys`)는 읽기 전용, 호출자의 쓰기 루트와 `/dev/null`은 읽기+쓰기 — 이며, `~/.ssh` 같은 자격 증명 디렉터리는 **기본적으로 제외**됩니다(bwrap의 마스크보다 강하고, "파일 시스템 전체 읽기"보다 엄격). landlock은 **호출 프로세스 자신**만 제한할 수 있으므로 `wrap()`은 런처(`python -I -c <loader> -- <실제 명령>`)를 반환합니다. 런처는 규칙을 적용한 뒤(ctypes, 시스템 콜 444-446, 먼저 `PR_SET_NO_NEW_PRIVS`) `execvp`로 실제 명령을 실행합니다. 초기화 실패는 종료 코드 126 — 샌드박스는 **페일 클로즈**입니다(`required`에서 bwrap 누락과 동일).동결 빌드와 x86_64/aarch64가 아닌 머신은 미지원을 보고합니다. REFER(ABI v2)와 TRUNCATE(ABI v3)는 커널에 따라 처리 권한이 늘어납니다. `probe()`는 ABI 번호만으로 통과하지 않습니다. 런처를 통해 실제로 `/bin/true`를 스모크 테스트하고(bwrap의 probe와 동일) 결과를 캐시합니다. 중첩/컨테이너 환경에서는 ABI가 보여도 `restrict_self` 이후 `execve`가 거부될 수 있어(seccomp/`no_new_privs` 상호작용), 이 경우 사용 불가로 보고하고 `AUTO`에서는 축소됩니다. 해당 배포판 레이아웃에 없는 고정 읽기 경로(usrmerge 하의 `/lib64` 등)는 건너뜁니다. 존재하지 않는 경로의 허용 목록 규칙을 건너뛰어도 접근 범위는 넓어지지 않습니다. 테스트: `tests/agent/tools/pub_base/test_sandbox_landlock.py`(probe/사양/팩토리, 스모크 테스트 성공 및 exec 거부 경로 포함. 실제 시스템 콜 경로에는 5.13+ 커널 필요).

## Command Interception Engine

단일 순수 엔진(`agent/security/command_interception/`)이 모든 실행 경로의 셸 명령을 판정합니다: `SafeShellTool._run/_arun`이 런타임에 호출하고, 메인 HITL 승인 파이프라인이 같은 결과를 소비하며, 서브에이전트 / PTC / LDW는 terminal 도구를 통해 이를 상속합니다.

- **파서**: 따옴표를 고려한 POSIX 분할(따옴표 밖 `&&` / `||` / `;` / `|` / 줄바꿈); `sudo` / `env` / `nohup` / `command` / `exec` / `time` 래퍼 제거(깊이 ≤ 8); `sh|bash|zsh|dash|fish -c`와 `cmd /c` 재귀(깊이 ≤ 3, 변형 ≤ 32); 32개 세그먼트 상한을 넘긴 꼬리는 `truncated_tail`로 보존하며, 엔진은 `truncated_command`(메인 `PROMPT_USER` / 비메인 `FORBIDDEN`)를 추가하고 그 꼬리에만 기존 위험 패턴과 hardline 정규식 폴백을 실행합니다. 리다이렉션 토큰 유지. Windows는 제한 지원: cmd 셸에서 `&` 분할, `powershell -Command` 리터럴 재귀, `-EncodedCommand`를 의심 표시.
- **Hardline**(모든 스코프·모든 접근 모드, 재정의 불가): 절대/루트 대상 또는 `--no-preserve-root`에 대한 force `rm`, `mkfs`, 인자 순서와 무관한 `dd of=/dev/*`, `shutdown` / `reboot` / `halt` / `poweroff`, 포크 폭탄, 절대 루트의 `chmod` / `chown`, 블록 장치 리다이렉션, `sysctl -w`, `iptables -F`.
- **Critical**(메인은 `PROMPT`, 비메인은 `FORBIDDEN`, `sandbox_operator` 상속 시 예외): 재귀 강제 `rm`, 파괴적 git 명령(`push --force` / `--force-with-lease` / `--delete`, `reset --hard`, `checkout -- .`, `restore .`, `clean -fd`), 셸로의 원격 파이프, 파괴적 SQL, publish, 클라우드 메타데이터/loopback 쓰기 SSRF, Windows의 `del /f`, `rd /s /q`, `Remove-Item -Force`, URL 실행, `format` / `diskpart`.
- **기존 승인 유지**: 기존 47개 위험 패턴(`pip install`, `rm -r`, docker/kubectl 등)은 메인 경로에서 여전히 승인을 요구하며, 매칭되지 않은 명령은 샌드박스 우선 `ALLOW`를 유지합니다. 로컬 명령의 따옴표 내 텍스트(`git commit -m "explain rm -rf /"`)는 더 이상 hardline으로 오탐되지 않습니다.
- **의심 구문**(`$(...)`, 백틱, `eval`, heredoc, ANSI-C 따옴표, `base64 -d | sh`, `-EncodedCommand`): 메인은 `PROMPT_USER`(SMART 승인은 자동 승인 불가), 비메인은 `FORBIDDEN`; YOLO / 상속된 `sandbox_operator`는 hardline 외에는 허용합니다.
- **사용자 규칙**: 선택적 `SRC_DIR/data/command_rules.json`(`SHERRY_COMMAND_RULES_PATH` 재정의), schema v1, `alts`가 있는 prefix 규칙과 `allow` / `prompt` / `forbidden`, mtime 캐시; 손상된 파일은 규칙 계층만 비활성화합니다. 프로젝트 규칙은 의도적으로 읽지 않습니다(프로젝트 신뢰 모델 없음). 사용자 `allow` 규칙은 메인의 일반 prompt만 해제할 수 있고 hardline / critical / 의심 구문은 해제할 수 없으며 OS 샌드박스도 절대 우회하지 않습니다——`bypass_sandbox`는 설계상 거부되고 OS 샌드박스가 계속 최종 경계입니다.
- **감사**: 평가할 때마다 fail-open `command_interception` trajectory 이벤트(`decision`, `risk`, `rule_id`, `heuristic_id`, `segment`, `scope`, `platform`, `source`)를 기록할 수 있습니다.
- **테스트**: `tests/security/command_interception/`(파서, 휴리스틱, 정책 매트릭스, 규칙, Windows, 감사, 통합)와 `tests/perf/test_command_interception_perf.py`; 기존 HITL / terminal / subagent / PTC / LDW 스위트는 유지됩니다.

## 🧪 테스트

| 테스트 스위트 | 커버 범위 |
| :------------ | :-------- |
| `tests/agent/tools/test_sandbox_matrix.py` | 14개 테스트, 매트릭스 칸별 동작 하나씩(1-5번 칸은 도구별 한 번, 6번 칸은 네 번). 실제 그래프의 HITL 인터럽트와 "INFO 정확히 한 번" 강등 단언 포함 |
| `tests/agent/tools/pub_base/test_env_scrub.py` | 세척 규칙, 우선순위, 보존/거부 경계 (50개 테스트) |
| `tests/agent/tools/pub_base/test_sandbox_policy.py` | 정책 파싱, 엄격한 `ValueError`, 즉시 읽기 의미론, 플랫폼 디스패치 |
| `tests/agent/tools/pub_base/test_sandbox_bwrap.py` / `test_sandbox_seatbelt.py` | argv / profile 구성(리드 실드 마운트 포함), 프로브 캐싱 (서브프로세스 전부 mock), 선택 실행되는 실제 bwrap 리드 실드 스모크 테스트 |
| `tests/agent/tools/pub_base/test_sandbox_win.py` | 설정 파싱 / 클램프 / 폴백, launcher 페이로드 충실성(따옴표, `%`, 개행), launcher 소스의 계층 존재 가드, 프로브 캐싱. 또한 Windows에서 stdout/stderr/종료 코드/cwd/환경 변수 전달, 프로세스 상한, 메모리 상한, kill-on-close, AppContainer 쓰기/읽기 봉쇄, 네트워크 스위치, AppContainer 비활성 폴백을 실제 검증 |
| `tests/agent/tools/pub_base/test_terminal_tool.py` / `test_python_repl_tool.py` | 도구 계층 가드(위험 명령 / 민감 파일 정규식), query-only 스키마, 생성 형태, 제한 빌트인 방벽, 시작 전 내성 거부 |
| `tests/security/command_interception/` + `test_sandbox_readonly_network.py` | 통합 명령 차단(파서/휴리스틱/정책/규칙/감사)과 샌드박스 읽기 전용 하위 경로/네트워크 정책 매트릭스 |
| `tests/agent/tools/test_terminal_rg_injection.py` | 프로젝트 수준 rg PATH shim (`SESSIONS_DIR/<sid>/bin/rg`). grep 게이트는 `tests/agent/middlewares/test_terminal_gate.py` 에서 다룹니다 |
| `tests/agent/tools/pub_base/test_safe_exec.py` | AST 가드: 일반 코드 통과, dunder 속성 / 리터럴 `str.format`의 dunder 필드 / `__builtins__` / 구문 오류는 줄 번호와 함께 거부 |
| `tests/agent/tools/pub_base/test_path_utils.py` | 외부 경로 흐름, 세 개의 구조적 게이트, 심볼릭 링크 루프 처리, 가상 경로 렌더링 |
| `tests/agent/tools/file_tools/test_path_hardening.py` / `test_virtual_paths.py` / `test_search_containment.py` / `test_search_bounds.py` | `O_NOFOLLOW`를 통한 심볼릭 링크 / TOCTOU 거부, 가상 경로, 검색 결과 컨테인먼트, 스캔 경계 |
| `tests/agent/middlewares/test_path_guard.py` | `PathGuard` 스크리닝: 트래버설 컴포넌트, 하드 거부 바닥, 외부 경로 통과, 구조화된 오류 `ToolMessage` |
| `tests/agent/middlewares/humanInTheLoop/test_hitl_characterization.py` | 19개 테스트, 샌드박스 강화 이전의 HITL / terminal 레거시 동작 고정 |
| `tests/agent/middlewares/humanInTheLoop/test_hitl_sandbox_bypass.py` | 17개 테스트, 우회 승인 흐름, YOLO 통과, 범위 스탬핑 |
| `tests/agent/tools/subagent/test_inherited_tool_policy.py` | `caller_scope="subagent"` 스탬핑 |
| `tests/agent/tools/ptc/test_rpc_auth.py` / `test_sandbox_integration.py` / `test_runner_hardening.py` / `test_runner.py` | PTC RPC 일회용 토큰 핸드셰이크, PTC 샌드박스 정책 매핑, runner 토큰 수명주기와 백엔드 래핑, 시작 전 내성 탈출 거부 |

매트릭스 테스트는 `subprocess.Popen`을 전역으로 패치하고, 도구 모듈 경계에서 `get_backend`를 스텁하며, 환경 변수로 `SANDBOX_POLICY`를 설정해 실제 `read_policy`가 매 칸에서 실행되게 합니다.

## ⚠️ 정직한 한계 고지

- **bwrap과 Seatbelt의 구성 로직은 단위 테스트만 거쳤고 실제 Linux/macOS 머신에서 검증되지 않았습니다.** 백엔드 소스 docstring이 명시합니다("구성 로직만 검증, 실기 검증 없음"). 모든 백엔드 테스트는 subprocess를 mock하며, 리드 실드에는 프로브 실패 시 건너뛰는 선택적 실제 bwrap 스모크 테스트가 하나 있습니다. 래프 출력은 믿을 수 있지만, 아직 실제 격리 보장은 아닙니다.
- **Windows에서는 3계층이 모두 동작하지만 shell에 의도적인 변경이 하나 있습니다.** 사용자별 AppContainer profile이 명령에 패키지 SID를 부여합니다. launcher는 `writable_roots`에 상속 가능한 쓰기 ACE를 추가하고(기존 파일에도 전파), shell과 venv의 기본 인터프리터(`pyvenv.cfg`의 `home`)에 읽기+실행을 부여하므로 venv의 `python.exe`도 동작합니다. 제한 토큰이 모든 권한을 제거하고, Job Object가 프로세스/메모리를 제한하며 launcher가 죽으면 트리 전체를 죽이고, `internetClient` 능력을 주지 않으면 네트워크도 차단됩니다. 실제 end-to-end 테스트가 쓰기/읽기 봉쇄, 네트워크 스위치, stdout/stderr/종료 코드, 상한, kill-on-close를 검증합니다. **Git Bash(MSYS2)는 AppContainer 안에서 시작할 수 없습니다**. 따라서 샌드박스된 shell은 `cmd.exe`이며 POSIX 전용 문법(`;`, `$()`, `export`)은 쓸 수 없습니다. Git Bash가 필요하면 `SHERRY_WIN_SANDBOX_APPCONTAINER=0`을 설정하세요(파일/네트워크 봉쇄를 잃고 제한 토큰 + Job Object는 유지). DACL 부여는 허용된 루트에 영구히 남고(패키지 SID만 읽기/쓰기 가능), AppContainer profile은 실행 중 삭제되지 않습니다.
- **민감 파일 정규식은 완화이지 방벽이 아닙니다.** 리터럴 명령 형태만 매칭하며, `dd`, `sed`, `python -c "open(…)"`, `$(< file)`, 변수, 글롭, 히어도큐먼트는 계층 설계상 우회할 수 있습니다. 백엔드가 있는 곳에서 실제 읽기 방벽은 OS 리드 실드입니다.
- **`python_repl`에는 민감 파일 정규식이 없습니다.** terminal 전용 게이트([격리 §3](isolation/README.ko.md#3-command-interception-gate-all-execution-paths))가 그것을 덮지 않습니다. 대신 래퍼 스크립트가 빌트인을 제한하고(`open`/`__import__`/`getattr`/`type`/`dir`/`vars` 없음), `pub_base/safe_exec.py`가 자식 프로세스 시작 전에 dunder 속성 접근을 거부합니다 — 다르고 더 좁은 통제이며, 읽기에 민감한 호스트에서는 여전히 OS 샌드박스가 필요합니다.
- **PTC는 같은 백엔드의 주의점을 물려받습니다.** `execute_code`는 쓸 수 있는 백엔드가 있으면 L2 백엔드로 자식을 감싸고 내성 탈출도 정적으로 거부하지만(제한 집합에 `getattr`/`type`/`dir`/`vars` 없음, dunder 속성 금지). `SANDBOX_POLICY=auto`에서 쓸 수 있는 백엔드가 없으면 이제 실행을 **거부**합니다(PTC에는 HITL 미들웨어가 없어 강등은 승인제가 아니었습니다)——명시적 `off`일 때만 샌드박스 없이 실행됩니다. PTC는 `allow_network=True`를 넘기므로 bwrap은 loopback RPC 브리지를 도달 가능하게 유지하려고 `--unshare-all` 옆에 `--share-net`을 추가합니다. Windows에서는 같은 플래그가 `SHERRY_WIN_SANDBOX_BLOCK_NETWORK`를 억제해(AppContainer가 `internetClient`를 얻음) 변수가 `1`이어도 PTC 자식은 외부 네트워크를 유지합니다(파일/읽기 격리는 불변). `terminal`과 `python_repl`은 사설 네트워크 네임스페이스를 유지합니다. PTC의 일회용 RPC 토큰과 그 `/proc/<pid>/environ` 잔여 위험은 [PTC 페이지](../ptc/README.ko.md)에 적었습니다.
- **`SANDBOX_NETWORK=deny`는 최선 노력 격리이며 호스트 단위 방화벽이 아닙니다.** bwrap은 사설 네트워크 네임스페이스를 유지하고, Seatbelt는 `(deny network*)`를 추가하며, Windows는 `block_network=true`를 강제합니다. Landlock은 네트워크 훅이 없어 경고 한 번 후 호스트 네트워크를 유지합니다. `inherit`(기본값)은 각 백엔드의 기존 동작을 유지하고, PTC는 loopback RPC 브리지를 위해 `allow_network=True`를 유지합니다.
- **강등 경로는 메인 경로에서 승인제, 그 외는 도구 계층뿐입니다.** `auto` + 백엔드 없음: 메인 세션의 `terminal` / `python_repl`은 샌드박스 우회 카드를 먼저 띄운 뒤 샌드박스 없이 실행하고, 헤드리스 턴은 자동 거부하며, confirm-all 카드에는 안내가 붙고, YOLO는 설계대로 우회합니다(활성화 시 경고). 자식 체인, 백그라운드 그래프, PTC에는 HITL 미들웨어가 없어 `auto`에서 백엔드가 없으면 spawn 전에 거부합니다(`_deny_unsandboxed_degrade`). 명시적 `off`만 샌드박스 없는 경로를 유지합니다. 번들 `.env`는 `auto`입니다. 하드 보장이 필요하면 `required`를 설정하고, `SANDBOX_STRICT_BOOT=1`이면 시작 자체를 거부합니다.
- **명령 경로 스크린은 완화층이며 장벽이 아닙니다.** 하드 거부 경로(자격 증명/시스템 파일, YOLO 거부 목록)를 **문자 그대로 지목한** 명령, 또는 허용 목록을 통해 sherry 자체 트리를 겨냥하는 명령을 거부하고 리터럴 `cd` 세그먼트 이후의 상대 대상도 해석합니다. `base64 -d | sh`와 변수/런타임 조합 간접화는 구조적으로 회피됩니다. 경계는 OS 샌드박스입니다.
- **환경 변수 세척은 이름 기반입니다.** 차단 부분 문자열이 하나도 없는 이름(그리고 거부 목록에 없는 이름)으로 저장된 시크릿은 그대로 통과합니다. 값 스캔도 동적 시크릿 탐지도 없으며, 이는 의도된 것입니다.
- **seccomp/AppArmor 프로파일이나 호스트 단위 네트워크 방화벽은 주장하지도 구성하지도 않았습니다.** 격리는 [격리 §2](isolation/README.ko.md#2-os-네이티브-샌드박스-백엔드-l2)의 bwrap / Seatbelt 구성, Windows의 AppContainer + 제한 토큰 + Job Object, 그리고 위의 최선 노력 `SANDBOX_NETWORK=deny` 스위치에서 나옵니다. `SHERRY_WIN_SANDBOX_BLOCK_NETWORK`는 AppContainer의 `internetClient` 능력을 제거합니다. 어느 것도 호스트 단위 방화벽이 아닙니다.
