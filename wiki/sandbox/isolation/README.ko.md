# 🧱 격리 기능과 우선순위

[English](README.md) · [中文](README.zh.md) · **한국어** · [日本語](README.ja.md)

> [Tool Sandbox](../README.ko.md)의 일부: 격리 기능(L1 환경 변수 스크러빙, L2 OS 네이티브 백엔드, 명령·민감 파일 게이트, HITL 우회 승인, 파일 도구 경로 게이트)과 권위 있는 우선순위 매트릭스.

---

## 🧱 격리 기능

### 1. 환경 변수 세척(`scrub_env`), L1, 무조건

`scrub_env(base_env=None)`은 모든 자식 프로세스에 넘길 안전한 환경 딕셔너리를 만듭니다. 순수 함수이고(`os` / `re`만 사용, IO 없음, 로깅 없음) 입력을 절대 변경하지 않으며, 값은 검사하지 않고 변수 **이름**만 봅니다. 두 도구의 동기·비동기 생성 지점 모두에서 실행되며, 승인된 `sandbox=False` 호출에서도 실행됩니다.

| 규칙 범주 | 매칭 규칙 | 결과 | 예시 |
| :-------- | :-------- | :--- | :--- |
| **정확한 이름으로 보존** | 대소문자 무시 정확 일치 | 보존, 모든 거부 규칙보다 우선 | `PATH`, `HOME`, `USER`, `USERNAME`, `LANG`, `TERM`, `TMPDIR`, `TMP`, `TEMP`, `SHELL`, `LOGNAME`, `PYTHONPATH`, `PYTHONUTF8`, `VIRTUAL_ENV`, `COMPUTERNAME`, `SYSTEMROOT`, `SYSTEMDRIVE`, `WINDIR`, `COMSPEC`, `PATHEXT`, `OS`, `PROCESSOR_ARCHITECTURE`, `NUMBER_OF_PROCESSORS`, `APPDATA`, `LOCALAPPDATA`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH` |
| **접두사로 보존** | 이름이 `LC_`, `XDG_`, `CONDA`로 시작 | 보존, 모든 거부 규칙보다 우선 | `LC_ALL`, `XDG_CONFIG_HOME`, `CONDA_TOKEN` |
| **강제 거부(프로젝트 시크릿)** | 대소문자 무시 정확 일치 | 항상 제거 | `MAIN_LLM_API_KEY`, `AUXILIARY_LLM_API_KEY`, `TAVILY_API_KEY`, `LANGSMITH_API_KEY`, `ITTT_API_KEY`, `VTTT_API_KEY`, `TTI_API_KEY`, `RERANKER_API_KEY`, `EMBEDDING_API_KEY`, `STT_API_KEY` |
| **부분 문자열 차단** | 이름이 `KEY`, `TOKEN`, `SECRET`, `PASSWORD`, `CREDENTIAL`, `PASSWD`, `AUTH`, `DSN`, `WEBHOOK`, `BEARER`, `APIKEY` 중 하나를 포함(대소문자 무시) | 제거 | `MY_CUSTOM_TOKEN`, `AWS_SECRET_ACCESS_KEY` |
| **그대로 통과** | 어떤 규칙에도 해당 없음 | 변경 없이 보존 | `EDITOR`, `GIT_AUTHOR_NAME` |

- **우선순위**: 보존(정확 / 접두사) > 강제 거부 > 부분 문자열 차단. `CONDA_TOKEN`은 `TOKEN`을 포함하지만 접두사 보존으로 살아남고, `PATH`를 *포함만* 하는 이름(예: `KEY_PATH_DELIM`)은 보존명이 아니라서 `KEY` 부분 문자열 규칙에 걸려 제거됩니다.
- 이것은 **화이트리스트가 아닙니다**: 어떤 규칙에도 걸리지 않은 변수는 그대로 통과합니다(화이트리스트 전용 모드는 `PATH`를 잃어버려 자식 프로세스를 망가뜨립니다).
- 제거된 변수 이름은 로그에 남지 않아, 시크릿 이름이 로그로 새어나가지 않습니다.

### 2. OS 네이티브 샌드박스 백엔드 (L2)

**Linux: bubblewrap(`bwrap`)**. 명령은 순서가 하중 구조인 list-exec argv로 감싸집니다:

```text
bwrap
  --ro-bind / /                              # 루트 파일시스템 전체: 읽기 전용
  --bind <프로젝트 루트> <프로젝트 루트>        # 유일한 쓰기 가능 위치:
  --bind <임시 디렉터리> <임시 디렉터리>       # 프로젝트 루트 + 임시 디렉터리 (같으면 중복 제거)
  --ro-bind /var/empty <민감 디렉터리>         # 리드 실드: 민감 디렉터리를 빈 디렉터리로 마스킹
  --ro-bind /dev/null <민감 파일>              # 리드 실드: 민감 파일 마스킹
                                              # (/var/empty가 없으면 --tmpfs <경로>)
  --tmpfs /tmp  --dev /dev  --proc /proc
  --unshare-all                              # 모든 네임스페이스 비공유
  --die-with-parent  --new-session
  --clearenv                                 # 환경 비우기, 모든 --setenv보다 먼저
  --setenv <K> <V> ...                       # 세척된 변수만 다시 주입
  -- /bin/sh -c "<명령>"                      # 감싸진 명령
```

`--clearenv`가 모든 `--setenv`보다 앞에 오는 것과 결합해야 세척된 딕셔너리가 진짜 환경 변수 화이트리스트가 됩니다. 루트 파일시스템은 읽기 전용이고, 쓰기는 프로젝트 루트와 임시 디렉터리에만 가능합니다.

**리드 실드.** `--ro-bind / /`는 읽기를 "어디서나 가능"하게 만들 뿐 무해하게 만들지는 않습니다. 마스킹이 없으면 모델은 `cat ~/.ssh/id_rsa`를 실행할 수 있습니다. 그래서 Linux와 macOS 백엔드는 기본 민감 경로 목록 `DEFAULT_DENY_READ_PATHS` — `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.config/gh`, `~/.docker` — 을 마스킹하고, 호출마다 `_sensitive_read_paths()`가 해석하며, 환경 변수 `SHERRY_DENY_READ_PATHS`(`os.pathsep` 구분, `~` 확장, 빈 항목 건너뜀, 순서 유지, 중복 제거)로 확장할 수 있습니다. bwrap 실드는 존재하는 각 디렉터리 위에 빈 디렉터리를 마운트하고(민감 파일에는 `--ro-bind /dev/null`), 존재하지 않는 경로는 건너뜁니다(읽을 것이 없고, bwrap은 읽기 전용 루트 바인드 아래에 마운트 지점을 만들 수 없습니다). `/var/empty`가 없는 호스트에서는 디렉터리가 `--tmpfs <경로>`로 폴백합니다. 실드는 쓰기 가능 바인드 **이후**에 놓여, 쓰기 가능한 프로젝트 루트가 마스킹된 경로를 다시 노출할 수 없습니다.

**macOS: Seatbelt(`sandbox-exec`)**. 명령은 `sandbox-exec -p <profile> -- <cmd...>`로 실행되며 profile은 다음과 같습니다:

```text
(version 1)
(allow default)
(deny file-write*)
(deny file-read* (subpath "<민감 경로>"))           # 민감 경로마다 한 줄, ~ 확장
(deny file-read* (regex #"(^|/)\.env$"))           # 임의 깊이의 .env / .env.*
(deny file-read* (regex #"(^|/)\.env\."))
(allow file-write* (subpath "<프로젝트 루트>"))
(allow file-write* (subpath "<임시 디렉터리>"))
(allow file-write* (literal "/dev/null"))
(allow file-write* (literal "/dev/tty"))
```

순서가 곧 규격입니다: `(allow default)` 아래의 `(deny file-write*)`는 "파일 쓰기만 금지하고 나머지는 허용"을 뜻하고, 이후 명시적 allow가 두 쓰기 가능 경로와 `/dev/null`, `/dev/tty` 리터럴을 다시 엽니다. 리드 실드의 `deny file-read*` 규칙은 `(deny file-write*)` 바로 뒤에 놓입니다: 민감 경로마다 하나의 `subpath` 규칙(기본 목록과 `SHERRY_DENY_READ_PATHS` 확장은 bwrap과 공통)과 임의 위치의 `.env` / `.env.*`를 덮는 두 개의 정규식 규칙입니다. 존재하지 않는 경로도 여전히 거부됩니다 — 존재하지 않는 경로에 대한 거부는 무해합니다. 경로는 `json.dumps`로 삽입되어, 경로 안의 따옴표나 역슬래시가 sbpl 주입 코드로 탈출할 수 없습니다.

**Windows: AppContainer + 제한 토큰 + Job Object(`WinSandboxBackend`)**. Windows에는 `bwrap`도 `sandbox-exec`도 없고, `wrap()`은 프로세스 생성 속성을 바꿀 수 없습니다. 그래서 백엔드는 작은 launcher(`python -c`로 zlib 압축·base64 소스 실행)를 반환하고 커널 수준 작업은 그 안에서 합니다:

1. **AppContainer** —— 사용자별 profile(`CreateAppContainerProfile`, 이미 있으면 `DeriveAppContainerSidFromAppContainerName`)이 패키지 SID를 줍니다. launcher는 그 SID에 `writable_roots`의 상속 가능한 읽기/쓰기/실행/삭제 ACE를 부여하고, 명령自身의 실행 파일, venv의 기본 인터프리터(`pyvenv.cfg`의 `home`, `Lib`/`DLLs`/`python*.dll`), launcher 자신의 인터프리터에 읽기+실행을 부여합니다. `UpdateProcThreadAttribute(PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES)` + `EXTENDED_STARTUPINFO_PRESENT`로 프로세스를 **컨테이너 안**에서 만듭니다: 쓰기는 허용 루트만, 읽기는 패키지 SID가 허용된 범위만. 설정이 네트워크 차단을 요구하면 `internetClient` 능력을 주지 않아 외부 socket이 connect 단계에서 거부됩니다. 시스템 트리(`%SystemRoot%`, `%ProgramFiles%`)는 이미 `ALL APPLICATION PACKAGES` 읽기+실행을 가지므로 건너뜁니다. 백엔드의 `wrap()`(부모 프로세스 측)이 **모든 경로**(AppContainer 켜짐/꺼짐 무관)에서 `%TEMP%`/`%TMP%`를 허용된 쓰기 가능 루트로 다시 가리킵니다. 이렇게 하면 쓰기 범위를 넓히지 않고도 임시 공간이 필요한 도구가 동작합니다. launcher 소스 자체는 이 변수들을 다시 쓰지 않습니다.
2. **제한 토큰** —— 호출자 자신의 토큰에 `OpenProcessToken` + `CreateRestrictedToken(DISABLE_MAX_PRIVILEGE)`. 자식은 모든 권한을 잃습니다(다른 프로세스 디버깅, 드라이버 로드, 소유권 탈취 불가). 관리자 권한이 필요 없습니다. `DISABLE_MAX_PRIVILEGE`는 `SeChangeNotifyPrivilege`를 남기므로, 조상 디렉터리마다 ACE를 추가하지 않아도 허용된 경로를 통과할 수 있습니다.
3. **Job Object** —— `ActiveProcessLimit`(`SHERRY_WIN_SANDBOX_MAX_PROCESSES`, 기본 50), `JobMemoryLimit`(`SHERRY_WIN_SANDBOX_MAX_MEMORY_MB`, 기본 4096), `KILL_ON_JOB_CLOSE`. fork bomb이나 OOM을 봉쇄하고, launcher를 죽이면(도구의 타임아웃 경로) 명령과 모든 자손이 함께 죽습니다. 자식은 **중단 상태**로 만들어 job에 할당한 뒤 재개하므로 할당 틈새에서 탈출 프로세스를 spawn할 수 없습니다.
4. **stdout/stderr 전달** —— 도구는 자식의 stdout을 FILE 핸들로 보내고, launcher는 상속 가능한 복제본을 넘깁니다(`STARTUPINFO.hStdOutput/hStdError` + `STARTF_USESTDHANDLES` + `bInheritHandles`). 이것이 없으면 샌드박스 출력은 어디에도 닿지 않습니다.

각 계층은 독립적으로 fail-open합니다——AppContainer profile/생성 실패는 제한 토큰 경로로, `CreateProcessAsUserW`는 `CreateProcessW`로, 토큰 실패 시 권한 유지, job 실패 시 토큰만——실패는 반드시 Win32 오류 코드와 함께 stderr에 나오므로, 한 계층을 금지하는 호스트 정책은 실행 거부가 아니라 명시적 강등이 됩니다. `SHERRY_WIN_SANDBOX_APPCONTAINER=0`으로 AppContainer 계층을 끌 수 있습니다(샌드박스 shell은 Git Bash로 복귀). Windows의 의도적 제한 두 가지: **MSYS2/Git Bash는 AppContainer 안에서 초기화할 수 없습니다**(런타임이 전역 명명 객체를 필요로 함). 따라서 샌드박스 shell은 `cmd.exe`입니다. 또한 DACL 부여와 profile은 영구적이므로 명령이 끝난 뒤에도 허용 루트에 `S-1-15-2-…` ACE와 AppContainer profile이 남습니다.
**프로브(가용성 확인)**. 모든 백엔드가 `probe() -> bool`을 구현하고 결과를 캐시하지만, **캐시 범위는 다릅니다**. `BwrapBackend`와 `SeatbeltBackend`는 **클래스 수준 캐시**(프로세스당 한 번 프로브, 실패 결과도 캐시)를 사용합니다. `WinSandboxBackend`는 **인스턴스 수준 캐시**(`self._probe_cache`)를 사용하며, 지연 팩토리가 `get_backend()` 호출마다 새 인스턴스를 생성하므로 Windows에서는 프로브가 프로세스당 한 번이 아니라 디스패치마다 다시 실행됩니다:

- `BwrapBackend.probe()`: `bwrap --ro-bind / / --proc /proc --dev /dev true`를 3초 타임아웃으로 스모크 실행. 바이너리 존재만으로는 부족합니다. Ubuntu 24.04+의 AppArmor 비특권 user namespace 제한은 uid-map 단계에서 모든 bwrap을 죽일 수 있으므로, 실제 스모크 실행만이 정직한 확인입니다.
- `SeatbeltBackend.probe()`: `shutil.which("sandbox-exec")`만 확인. sbpl에는 종료 코드 기반 스모크 프로브가 없습니다.
- `WinSandboxBackend.probe()`: 이 호스트에서 `OpenProcessToken` + `CreateRestrictedToken` + `CreateJobObject`가 모두 성공해야 합니다. 하나라도 실패하면 `bwrap` 바이너리가 없을 때와 똑같이 `auto`는 강등하고 `required`는 거부합니다. AppContainer는 프로브에 포함되지 않습니다: 프로필을 거부하는 호스트도 제한 토큰 + Job Object(이 절 번호의 2, 3번 계층)를 얻으므로 거부가 아니라 강등입니다.

**PTC는 이 백엔드를 재사용합니다.** `execute_code`(프로그래매틱 도구 호출)는 `sandbox` 플래그가 없으므로 모든 정책에서 `sandbox=True` 호출처럼 동작합니다: 쓸 수 있는 백엔드는 `[sys.executable, script_path]`를 감싸고, `SANDBOX_POLICY=required`인데 백엔드가 없으면 spawn하지 않고 `status: "sandbox_unavailable"` 엔벨로프를 반환하며, `SANDBOX_POLICY=auto`에서 백엔드가 없어도 spawn하지 않고 `status: "sandbox_unavailable"`을 반환합니다(PTC에는 HITL 경로가 없어 강등하지 않습니다). `off`일 때만 샌드박스 없이 실행합니다. PTC는 `allow_network=True`를 넘기므로 bwrap은 `--unshare-all` 옆에 `--share-net`을 추가합니다: 자식이 부모의 loopback RPC 리스너에 도달해야 하며, 쓰기/읽기 샌드박스는 그대로입니다. Windows에서는 같은 플래그가 `SHERRY_WIN_SANDBOX_BLOCK_NETWORK`도 억제합니다: launcher가 AppContainer에 `internetClient` 능력을 부여해 자식을 리스너에 도달시키지만 파일/읽기 격리는 그대로입니다. 따라서 `SHERRY_WIN_SANDBOX_BLOCK_NETWORK=1`이어도 Windows PTC 자식은 외부 네트워크를 유지합니다 — 이는 의도된 설계 트레이드오프이며 방화벽 우회가 아닙니다. [PTC 페이지](../../ptc/README.ko.md)를 보십시오.

**보호 하위 경로와 네트워크 정책.** 쓰기 바인드 뒤에 `read_only_subpaths`가 뒤따르는 `--ro-bind`로 읽기 전용 재마운트됩니다(`.git/hooks`, `.git/config`, `.sherry`; `SANDBOX_PROTECTED_SUBPATHS`로 추가 가능). Seatbelt는 쓰기 허용 규칙 뒤에 `(deny file-write* (subpath ...))`를 추가합니다. `SANDBOX_NETWORK=allow`는 bwrap에 `--share-net`을 추가하고, `deny`는 bwrap의 사설 네트워크 네임스페이스를 유지하며 Seatbelt에 `(deny network*)`를 추가하고 Windows에 `block_network=true`를 강제합니다. `inherit`은 각 백엔드 기본값을 유지합니다(bwrap은 차단, Seatbelt/Landlock은 허용, Windows는 `SHERRY_WIN_SANDBOX_BLOCK_NETWORK` 따름). Landlock은 네트워크 훅이 없고 읽기 전용 하위 경로를 뺄 수 없어 경고 한 번 후 `supports_read_only_subpaths = False`를 표시합니다. Windows 백엔드도 현재 `read_only_subpaths`를 강제하지 않습니다(경고 한 번, 기능 플래그 False).

### 3. Command interception gate (all execution paths)

`SafeShellTool._run/_arun`은 spawn 전에 통합 엔진(`agent/security/command_interception/`)을 호출하고, 메인 HITL의 `ApprovalPipeline.check_command`가 같은 결과를 소비하며, 서브에이전트 / PTC / LDW는 terminal 도구를 통해 이를 상속합니다.

- **파서**: 따옴표 밖 `&&` / `||` / `;` / `|` / 줄바꿈 기준 POSIX 분할; `sudo` / `env` / `nohup` / `command` / `exec` / `time` 래퍼 제거(깊이 ≤ 8); `sh|bash|zsh|dash|fish -c`와 `cmd /c` 재귀(깊이 ≤ 3, 변형 ≤ 32); 리다이렉션 토큰 유지. Windows는 제한 지원: cmd 셸에서 `&` 분할, `powershell -Command` 리터럴 재귀, `-EncodedCommand` 의심 표시. `$()` / 백틱 / `eval` / heredoc / ANSI-C 따옴표 / `base64 -d | sh`는 의심 구문으로 표시하며 완전히 해석하지는 않습니다.
- **Hardline**(모든 스코프·모든 접근 모드, 재정의 불가): 절대/루트 대상 또는 `--no-preserve-root`에 대한 force `rm`, `mkfs`, 임의 인자 순서의 `dd of=/dev/*`, `shutdown` / `reboot` / `halt` / `poweroff`, 포크 폭탄, 절대 루트의 `chmod` / `chown`, 블록 장치 리다이렉션, `sysctl -w`, `iptables -F` → 도구 계층에서 `ToolException("Blocked: unsafe command.")`, 메인 경로 HITL은 거부.
- **Critical**(메인은 `PROMPT`, 비메인은 `FORBIDDEN`, `sandbox_operator` 상속 시 예외): 재귀 강제 `rm`, 파괴적 git 명령, 셸로의 원격 파이프, 파괴적 SQL, publish, 클라우드 메타데이터/loopback 쓰기 SSRF, Windows 강제 삭제/URL 실행 등. 기존 47개 위험 패턴은 메인 경로에서 계속 승인을 요구하며(`pip install`, `rm -r` 등), 매칭되지 않은 명령은 샌드박스 우선 `ALLOW`를 유지합니다. 로컬 명령의 따옴표 내 텍스트(`git commit -m "explain rm -rf /"`)는 더 이상 hardline으로 오탐되지 않습니다.
- **의심 구문**: 메인은 `PROMPT_USER`(SMART 자동 승인 불가), 비메인은 `FORBIDDEN`; YOLO / 상속된 `sandbox_operator`는 hardline 외에는 허용합니다. 선택적 사용자 JSON 규칙(`SRC_DIR/data/command_rules.json`, `SHERRY_COMMAND_RULES_PATH`)은 메인의 일반 prompt를 강화하거나 해제할 수 있지만 hardline/critical/의심 구문은 해제할 수 없고, `bypass_sandbox`는 항상 False입니다.
- **기존 terminal 검사 호환**: `_check_dangerous` / `_check_hitl_danger`는 엔진의 호환 래퍼(git 파괴적 명령은 여전히 `_HITL_DANGER_MESSAGE`, hardline/재귀 rm 등은 `Blocked: unsafe command.`), `DANGEROUS_COMMAND_REGEX`도 테스트/patch 호환을 위해 계속 export됩니다.

**Project-rg 주입과 grep 게이트.** 명시적 프로젝트 바인딩 세션(`project_dir_source(session_id) == "session"`)에서는 `_inject_project_rg()`가 세션별 shim 디렉터리 `SESSIONS_DIR/<sid>/bin`을 `PATH` 앞에 붙여 `rg`로 ripgrep 바이너리를 노출합니다. grep 게이트는 미들웨어 계층(`SubagentGrepNudge`, 메인과 서브에이전트 양쪽 체인)에 있으며, `resolve_rg()`가 바이너리를 찾는 동안 `grep` / `egrep` / `fgrep`을 호출하는 terminal 명령(복합 명령, 파이프, 서브셸, `xargs`, `find -exec`, shell `-c` 포함)을 실행 전에 거부하고 rg 안내 오류를 반환합니다. `rg`와 `git grep`은 절대 차단되지 않으며, ripgrep이 없거나 terminal 결과가 rg 부재를 보고하면 패스스루로 강등되어 grep이 폴백으로 동작합니다.

**민감 파일 게이트(`_SENSITIVE_FILE_PATTERNS`, terminal 전용).** `_run`과 `_arun` 모두에서 `_check_sensitive_file_access(cmd_str)`가 `_check_command_policy` **뒤**, spawn **앞**에 실행되며, 6개 컴파일 정규식 중 하나가 연결된 명령 문자열에 매칭되면 `ToolException("Blocked: sensitive file access. …")`(`_SENSITIVE_FILE_MESSAGE`)를 던지고 자식 프로세스를 만들지 않으며, 외부 경로 승인을 거치는 `read_file`로 모델을 유도합니다:

| 패턴 | 대상 |
| :------ | :------ |
| `(cat\|head\|tail\|less\|more) … /etc/(passwd\|shadow\|sudoers)` | 시스템 자격 증명 파일 |
| `(cat\|head\|tail) … .env` | `.env` / `.env.*` 읽기 |
| `cp … .ssh/` | SSH 키 복사 유출 |
| `curl … -d @… .env` | dotenv 업로드 유출 |
| `(cat\|head\|tail) … ~/.ssh/`, `(cat\|head\|tail) … ~/.aws/` | 홈 자격 증명 |

**이것은 완화층이며 장벽이 아닙니다.** `dd`, `sed`, `python -c "open(…)"`, `$(< file)`, 셸 변수, glob, heredoc은 리터럴 정규식을 우회합니다 — 실제 읽기 경계는 위 L2 리드 실드([§2](#2-os-네이티브-샌드박스-백엔드-l2))이며, 승인된 `sandbox=False` 호출은 의도적으로 샌드박스 밖에서 실행됩니다. 정규식은 명백한 시도를 막고 승인 흐름으로 유도하기 위한 것입니다.

### 4. 사람이 승인하는 우회 통로

서버 측 `sandbox=False` 호출은 의도적인 우회 요청입니다. 모델은 보낼 수 없습니다(`terminal` / `python_repl` 스키마에 `sandbox` 필드가 없음——2026-11-09 감사 H2). 따라서 이 경로는 내부/진단 호출자를 위한 것입니다. `HumanInTheLoop` 미들웨어가 실행 중이고 YOLO가 아닌 **메인 세션** 그래프에서는 `after_model`이 해당 호출을 LangGraph `interrupt()` 위에 세워 둡니다:

- 인터럽트 페이로드는 전체 도구 호출(도구 이름, 인자, 명령 또는 query)을 보여주고 `allowed_decisions: ["approve", "reject"]`를 담습니다.
- **승인**(`{"decisions": [{"type": "approve"}]}`): 원래 인자 그대로 실행됩니다. 환경은 여전히 세척되고, cwd는 프로젝트 루트로 고정되며, 명령 차단 엔진도 여전히 적용됩니다. 승인된 우회는 스마트 승인과 위험 명령 재확인을 건너뜁니다. 사람이 이번 호출 전체를 승인했기 때문이고, 하드라인 블랙리스트는 그 전에 이미 실행됐습니다.
- **거부**(또는 결정 없음): 결과가 내용이 `User denied: <msg>. <BLOCKED_MESSAGE>`인 오류 `ToolMessage`로 대체됩니다. 명령은 절대 실행되지 않고 두 번째 인터럽트도 발생하지 않습니다. `GraphInterrupt`는 삼켜지지 않고 다시 던져집니다.
- **YOLO 모드**(`is_yolo_mode`: `config.yolo_mode`, 또는 `ApprovalMode.OFF`, 또는 환경 변수 `SHERRY_YOLO_MODE`가 `1` / `true` / `yes`): 인터럽트를 건너뛰고 바로 실행합니다(환경 세척은 여전히 적용).
- **백그라운드 / 서브에이전트 범위**: heartbeat와 cron 도구는 `caller_scope="background"`로 스탬프되고, 서브에이전트 파이프라인은 `caller_scope="subagent"`로 스탬프합니다. 그 그래프에는 HITL 미들웨어가 없으므로 도구 계층이 직접 `sandbox=False`를 `ToolException`으로 강제 거부합니다. 거기에는 인터럽트가 없고, 필요하지도 않습니다.

### 5. 외부 파일 경로 게이트(파일 도구)

위의 L1/L2 샌드박스와 독립적으로, 파일 도구(`read_file`, `write_file`, `patch_file`, `search_files` 등)는 모든 경로를 `agent/tools/pub_base/path_utils.py::resolve_external_path()`로 해석하며 다음 6단계 검사를 순서대로 적용합니다:

1. **`ROOT_DIR` 또는 세션의 프로젝트 디렉터리 내부** — 안전한 경로로 그대로 반환합니다. 세션이 바인딩한 프로젝트 디렉터리(도구가 해석 기준으로 삼는 루트)는 "외부"가 아닙니다. 어떤 경로로 질의가 오더라도 그 디렉터리 자체와 하위 파일은 승인을 요구하지 않습니다.
2. **YOLO 거부 목록** — 보안 바닥: `~/.ssh/`, `~/.aws/`, `~/.gnupg/`, `~/.config/gcloud/`, `~/.env`, `~/.gitconfig`, `~/.npmrc`, `~/.pypirc`이며 `sherry.jsonc`의 `yolo_deny_paths`로 확장할 수 있습니다. 여기서 걸리면 그 자리에서 거부되며 이후 계층은 이를 넘을 수 없습니다: YOLO 모드, allowlist 일치, 서브에이전트 권한 상속 모두 이 게이트에서 멈춥니다.
3. **YOLO 모드** — 전역 전체 허용, 경로를 반환합니다.
4. **세션 allowlist** — 정확한 경로 항목과 디렉터리 항목(끝 `/`, 해당 디렉터리와 모든 하위 경로 일치)은 세션 범위이며 서브에이전트에 상속됩니다.
5. **사전 승인 없는 서브에이전트** — 거부: 서브에이전트는 새 경로를 스스로 승인할 수 없습니다.
6. **메인 세션** — HITL 인터럽트, `allowed_decisions: ["approve", "approve_dir", "yolo", "reject"]`:
   - `approve` — 이 파일만 허용(세션 범위, 서브에이전트에 상속);
   - `approve_dir` — 파일이 속한 디렉터리 전체 허용(세션 범위 접두사 일치, 서브에이전트에도 상속);
   - `yolo` — 모든 외부 경로를 영구 허용;
   - `reject` — 접근 거부.

`resolve_project_path()`(ROOT_DIR 쪽 흐름)에서는 경로가 파일 I/O 이전에 세 개의 구조적 게이트를 통과하고, 이후 모든 열기는 마지막 컴포넌트가 심볼릭 링크인 것을 거부합니다(`O_NOFOLLOW`). 이 모듈은 모델이 보는 경로를 `ROOT_DIR`을 포함하지 않는 가상 경로로 렌더링하기도 합니다. 이러한 메커니즘과 검색 컨테인먼트 필터는 §6에, 도구 실행 전에 경로 인자를 스크리닝하는 `PathGuard` 미들웨어는 §7에 자세히 설명합니다.

### 6. 파일 도구 경로 게이트: 세 개의 구조적 게이트, no-follow I/O, 가상 경로

파일 도구는 샌드박스 프로세스에 의존하지 않습니다: 모든 프로젝트 경로는 `agent/tools/pub_base/path_utils.py`가 프로세스 안에서 해석합니다. `resolve_project_path()`는 도구가 파일 시스템을 건드리기 전에 세 개의 게이트를 순서대로 적용하며, 거부된 경로는 도구의 `except PathOutOfBoundsError` 분기가 §5의 외부 경로 HITL 흐름으로 넘깁니다.

1. **문자열 수준 거부(`_reject_traversal_input`).** `~` 접두사 또는 `..` 컴포넌트는 파일 시스템 접근 전에 `PathOutOfBoundsError`로 거부됩니다. 검사는 컴포넌트 단위(`Path(file_path).parts`)이며, 의도적으로 부분 문자열 판정을 쓰지 않습니다. 부분 문자열 판정은 `foo..bar`나 `配置..md` 같은 정상적인 이름을 잘못 걸러내기 때문입니다.
2. **컨테인먼트.** 상대 경로는 먼저 `ROOT_DIR`에 결합되고(`~` 사전 확장), 그다음 `resolve()`가 실행됩니다. `resolved != ROOT_DIR and not resolved.is_relative_to(ROOT_DIR)`이면 `PathOutOfBoundsError`를 던집니다. `ROOT_DIR` 자체는 허용됩니다.
3. **심볼릭 링크 루프 감지(`_raise_if_symlink_loop`).** `Path.resolve()`는 심볼릭 링크 루프에서 조용히 멈추고 루프 중인 링크를 그대로 돌려줍니다. 해석된 경로가 심볼릭 링크이면 `stat()`이 그 상태를 `OSError(ELOOP)`(Linux/macOS, 또는 Windows `winerror` 1921)로 매핑해 다시 던집니다 — 이후에 혼란스럽게 실패하는 대신 명시적 오류로 만듭니다.

**No-follow I/O(`_open_no_follow`).** 모든 읽기와 쓰기는 `os.open(path, flags | O_NOFOLLOW, mode)`로 열리므로 경로의 마지막 컴포넌트가 심볼릭 링크일 수 없습니다. 해석과 열기 사이에 교체된 링크는 I/O를 `ROOT_DIR` 밖으로 돌릴 수 없습니다 — TOCTOU 창이 닫힙니다. 거부는 `OSError(ELOOP)`를 던지며 Linux/macOS가 네이티브로 내는 errno와 같습니다. Windows에는 `O_NOFOLLOW`가 없어 헬퍼가 명시적 `path.is_symlink()` 검사로 폴백하고 같은 오류를 던집니다. `read_file`(읽기), `write_file`(쓰기, 그리고 `.py` 추가/포맷 흐름의 읽기), `patch_file`(읽기 + 쓰기) 모두 이 경로를 지납니다.

**가상 경로 렌더링.** `to_virtual_path()`는 `ROOT_DIR` 아래의 실제 경로를 가상 경로(`/src/main.py`)로 매핑합니다. `display_path()`는 정상적으로 그 가상 경로를 반환하고, 대상이 루트 밖이거나 해석할 수 없으면(`ValueError` / `OSError` / `RuntimeError` 포착) `real_path.name or "/"`로 폴백합니다 — 그래서 `ROOT_DIR`은 결코 새지 않습니다. `safe_error_detail()`은 `OSError.strerror`(예: `Permission denied`) 또는 `UnicodeDecodeError.reason`(`invalid start byte`)만 반환합니다. 다른 예외의 메시지는 의도적으로 버려집니다. 일반적인 예외 텍스트는 실제 루트 경로를 포함할 수 있기 때문입니다(예: `Path.rglob` 도중 던져진 오류). 남는 것은 예외 타입 이름뿐입니다. 순효과: 모델이 보는 결과와 오류 정보에 실제 프로젝트 루트가 결코 포함되지 않습니다.

**검색 컨테인먼트(`_stays_within_root`).** `os.walk`는 디렉터리 심볼릭 링크를 내려가지 않지만, 파일 심볼릭 링크는 목록에 나타납니다. 두 검색 모드 모두 모든 히트를 `_stays_within_root(candidate, root)`(`candidate.resolve().relative_to(root.resolve())`, `ValueError` / `OSError` / `RuntimeError` 시 건너뜀)로 필터링하므로 검색 트리 밖으로 해석되는 심볼릭 링크는 결코 반환되지 않습니다 — `/etc/passwd`를 가리키는 파일 심볼릭 링크는 건너뜁니다. 검색 루트는 항상 이미 해석된 상태이며(프로젝트 내 검색은 추가로 `ROOT_DIR`에 묶임), allowlist에 등록된 외부 디렉터리 검색은 계속 동작합니다.

**스캔 경계.** 두 모드 모두 `TOOLS_TIMEOUTS`(`config/features/agent_side/tools_timeouts.py`)로 스캔 자체를 제한합니다: `file_tools_search_time_budget_s`(기본 5.0초)가 만료되면 순회를 멈추고, `file_tools_search_max_matches`(기본 10,000)가 수집 히트 수를 제한하며, `file_tools_search_prune_dirs`(기본 `proc`, `sys`, `dev`)는 `dirnames[:]`에서 걸러져 의사 파일 시스템으로는 결코 내려가지 않습니다. 잘린 스캔은 결코 조용하지 않습니다 — JSON 결과에 `scan_truncated: true`, `scan_stop_reason`(`time_budget` / `max_matches`)과 힌트가 추가되고, 정리가 발생하면 `pruned_dir_count`도 붙습니다. 호출 시점에 이미 예산이 소진된 경우에는 두 엔진 모두 시작되기 전에 거부되며——ripgrep watchdog만으로는 먼저 끝나는 작은 트리를 완전한 결과로 잘못 보고할 수 있습니다——동일한 `time_budget` 마커를 반환합니다. 파일명 패턴은 `fnmatch`를 거치며(중괄호 확장 없음), 확장 수 상한이 필요하지 않습니다.

**deepagents 참조 구현과의 설계 차이.** 참조 구현은 모든 경로를 가상 네임스페이스(`virtual_mode`)에 고정해 트래버설을 설계상 불가능하게 만듭니다. Sherry는 대신 실제 파일 시스템 경로를 유지하고(`prompt_builder`, 스킬 도구, terminal cwd가 모두 여기에 의존), 해석 **이후**에 컨테인먼트(위의 세 게이트)를 적용하며 `O_NOFOLLOW`로 TOCTOU를 닫습니다. `BackendProtocol`, `CompositeBackend`, `StateBackend`, 전체 가상 경로 네임스페이스는 의도적으로 채택하지 않았습니다. 그것은 아키텍처 재작성이며, Sherry에는 멀티 백엔드 사용 사례가 없습니다.

### 7. `PathGuard` 미들웨어

**모듈:** `agent/middlewares/path_guard/core.py` · **클래스:** `PathGuard(AgentMiddleware)` · **후크:** `wrap_tool_call` / `awrap_tool_call` 전용

파일 도구의 게이트는 거기까지 도달한 호출만 보호합니다. `PathGuard`는 메인 에이전트 체인에서 `ToolCallNormalize` 바로 뒤에 등록되는 호출 지점 스크린입니다(`agent/core.py`). 리스트 순서가 wrap 후크의 바깥 순서이므로 `ToolGuardrails` **안쪽**에서 실행됩니다(`ToolGuardrails` → `PathGuard` → 도구). 거부는 일반 오류 `ToolMessage`로 ToolGuardrails에 평가되어 다른 도구 실패와 동일하게 취급됩니다. worker / 서브에이전트 파이프라인에는 등록하지 않습니다 — 자식 도구는 자체 게이트를 유지하고, 서브에이전트의 외부 접근은 어차피 강제 거부입니다.

스크리닝은 의도적으로 보수적입니다:

- 인자 이름 `file_path` / `path` / `directory` / `dir`의 문자열 값만 검사하며, `scheme://` 형태의 URL은 건너뛰므로 비경로 의미론을 파일 시스템 경로로 오독하지 않습니다;
- `..` 트래버설 컴포넌트는 공용 `has_traversal_component` 술어로 거부합니다 — URL 디코드와 백슬래시 정규화를 먼저 하므로 `%2e%2e`와 `..\`가 빠져나갈 수 없습니다; 점만 있는 컴포넌트(`...`)도 트래버설로 취급합니다;
- `resolve_project_path()`가 받아들이는 값은 그대로 통과합니다;
- `ROOT_DIR` 밖으로 해석되는 값은 하드 거부 바닥에 걸리지 않는 한 통과합니다: `_SYSTEM_DENY_PATHS`(`/etc/passwd`, `/etc/shadow`, `/etc/sudoers`) 또는 YOLO 거부 목록(`_is_yolo_denied`);
- 그 밖의 외부 경로는 도구 자체의 `resolve_external_path()` HITL 흐름에 맡깁니다 — 미들웨어는 인자를 재작성하지도, 인터럽트를 일으키지도 않으므로 한 번의 호출은 승인 결정을 정확히 하나만 만듭니다(도구가 실행 시 같은 게이트를 다시 돌기 때문에 여기서 개입하면 결정이 두 번 내려집니다);
- 존재하지 않거나 해석할 수 없는 대상, 알 수 없는 예외 클래스는 도구로 통과시키며, 오류 표면은 도구가 책임집니다.

거부 시 `PathGuard`는 경고를 기록하고, 도구를 실행하지 않은 채 구조화된 오류 `ToolMessage`(`status="error"`, 원래 `tool_call_id`와 도구 이름 유지)를 반환합니다.

**명령 문자열 스크리닝.** `terminal(commands=…)` / `python_repl(query=…)` 문자열도 하드 거부 바닥과 sherry 자체 읽기/쓰기 허용 목록에 대해 정적으로 검사됩니다. 명령은 `&&` / `||` / `;` / 줄바꿈으로 분할되고, 리터럴 `cd` 대상이 세그먼트별로 유효 프로젝트 루트를 갱신하며, 상대 대상은 그 루트 기준으로 해석됩니다——세션에 프로젝트 바인딩이 없으면 `resolve_default_project_dir()`(`SHERRY_PROJECT_DIR`)이 기본값입니다. 따라서 `cd other_repo && >> app/core.py`는 통과하지만 `cd <ROOT_DIR> && > app/core.py`는 여전히 거부됩니다. 또한 OS 샌드박스 off/강등 시 정적 폴백으로 `.git/hooks`, `.git/config`, `.sherry`(또는 `SANDBOX_PROTECTED_SUBPATHS` 추가분)로 해석되는 명령 쓰기 대상을 거부합니다. base64, 셸 변수, 런타임 연결 경로는 정적 스캔을 빠져나갈 수 있습니다. 경계는 여전히 OS 샌드박스입니다.

**2차 방어선.** 네 개의 파일 도구는 자체 `resolve_project_path()` / `resolve_external_path()` 호출을 유지하며, 코드에 `# redundant: path_guard middleware handles this — kept as the second line of defense`로 표시되어 있습니다(`read_file`, `write_file`, `patch_file`, `search_files`). 미들웨어는 자체 검사를 잊은 도구를 걸러내는 바깥 스크린이고, 도구별 게이트가 계속 권위이며, 외부 경로는 여전히 사람 승인 흐름을 거칩니다. 미들웨어 측 세부 사항: [Middlewares README §PathGuard](../../../agent/middlewares/README.ko.md#pathguard).

### 8. 도구 결과와 인간 메시지의 볼륨 거버넌스

샌드박스는 자식 프로세스가 **무엇을 할 수 있는지**를 묶고, 동반 계층은 도구 결과가 **얼마나 실을 수 있는지**를 묶습니다. `ContextEvictionMiddleware`(메인 에이전트 파이프라인)는 20 000자를 넘는 일반 도구 결과를 `SESSIONS_DIR/<session_id>/evicted/`로 오프로드해 그래프 state에는 head/tail 프리뷰와 `read_file` 포인터만 남기고, `read_file` 출력을 앞 4 000자로 슬라이스하며, 과대한(> 200 000자) 꼬리 인간 메시지도 같은 디렉터리로 오프로드합니다 — state는 전문을 유지하고 모델 뷰만 절단합니다. 이어서 P1-2 오버플로 테일 클립이 LLM 호출 없이 꼬리 도구 결과를 스텁화하고, 모든 페이로드는 MesMemory나 축출 파일에서 복구할 수 있습니다. 전체 상세: [컨텍스트 거버넌스](../../context-governance/README.ko.md).

## 📊 우선순위 매트릭스

`agent/tools/pub_base/sandbox.py`의 권위 있는 표이며, `tests/agent/tools/test_sandbox_matrix.py`가 칸마다 테스트합니다:

| # | 정책 | `sandbox` 플래그 | 백엔드 가능? | 호출자 범위 | 결과 |
| :- | :--- | :--------------- | :----------- | :---------- | :--- |
| 1 | `required` | `True` | 예 | 모두 | 백엔드 래프 안에서 실행 (list-exec, 세척된 env) |
| 2 | `required` | `True` | 아니오 | 모두 | `RuntimeError` / 도구 오류, 아무것도 생성되지 않음 |
| 3 | `required` | `False` | (조회 안 함) | 모두 | 도구 계층 `ToolException`, 절대 `GraphInterrupt` 아님, 생성 없음 |
| 4 | `auto` | `False` | (조회 안 함) | 메인, 비-YOLO | HITL 인터럽트: 승인 → 실행(여전히 세척), 거부 → 오류 `ToolMessage` |
| 5 | `auto` | `True` | 아니오 | 메인(비 YOLO) | 강등: 먼저 샌드박스 우회 HITL 카드; 승인 → 샌드박스 없이 실행(env는 세척), 거부/헤드리스 → 거부. INFO는 정확히 한 줄 |
| 6 | `off` | `True` / `False` | 프로브 안 함 | 메인 | 샌드박스 없음, 승인 없음, 경고 없음, 그대로 실행 |

참고:

- `auto` + `True` + 백엔드 가능은 1번 칸과 같습니다: 백엔드 래프 안에서 실행.
- 호출자 범위 가드는 정책 처리 전에 도는 도구 계층 검사입니다: 메인이 아닌 범위(`subagent`, `background`)의 `sandbox=False` 요청은 모든 정책에서 `ToolException`으로 강제 거부됩니다. 그 그래프에는 승인 인터럽트가 존재하지 않기 때문입니다. 따라서 4번 칸의 인터럽트는 메인 범위 호출에만 발생합니다.
- **PTC(`execute_code`)** 는 `sandbox` 플래그가 없어 별도 행으로 두지 않습니다: 모든 실행이 `sandbox=True` 열과 같습니다. `required` + 백엔드 없음은 `sandbox_unavailable`을 반환하고(2번 칸 상당, spawn 전 거부), `auto` + 백엔드 없음은 경고 한 번과 함께 강등하며(5번 칸 상당), `off`는 결코 감싸지 않습니다.
