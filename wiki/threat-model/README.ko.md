# 위협 모델

Sherry 가 무엇을 방어하고, 신뢰 경계가 어디에 있으며, 그리고 똑같이 중요한 것으로——어떤 방어가 OS 가 강제하는 경계이고 어떤 것이 프로세스 내 휴리스틱인지. 여기는 전체 지도이며, OS 격리의 세부 사항은 [샌드박스 문서](../sandbox/README.ko.md)가 담당합니다.

## 신뢰 경계

| # | 경계 | 횡단 지점 | 강제 주체 |
|---|---|---|---|
| 1 | 사용자 → 에이전트 | WebSocket 턴 | 게이트웨이 인증(Origin 허용 목록 + 부팅별 token). 로그인 보호가 켜져 있으면 핸드셰이크가 HTTP로 발급되는 일회용 티켓도 소비합니다 |
| 2 | LLM → 도구 | 도구 호출 | HITL 승인 게이트, 통합 명령 차단 엔진 `agent/security/command_interception/`(모든 스코프 hardline + argv 휴리스틱 + 사용자 규칙) |
| 3 | 도구 출력 → 모델 컨텍스트 | 도구 결과 | **신뢰 불가 출력 펜스**, Prompt 주입 스캐너, 도구 결과 축출 |
| 4 | 하위 에이전트 → 상위 에이전트 | announce 파이프라인 | 완료 게이트, `SubagentCompletionDrain` |
| 5 | MCP 서버 → 에이전트 프로세스 | 도구 결과 | 신뢰 불가 출력 펜스(`mcp_` 접두 규칙, 번들로 제공되는 모든 MCP 도구에 적용) |
| 6 | HTTP 클라이언트 → 게이트웨이 | HTTP 경로 | 게이트웨이 인증 미들웨어, 쿼리 파라미터 타입 변환. 로그인 보호가 켜져 있으면 세션 게이트(`server/trigger/auth_user.py`, fail-closed, loopback 예외)도 함께 |
| 7 | 파일 시스템 → 에이전트 | 파일 도구 | `PathGuard`, `O_NOFOLLOW`, 가상 경로 해석 |
| 8 | 샌드박스 자식 프로세스 → 호스트 프로세스 | 자식 프로세스 생성 | `scrub_env`, `bwrap`/`seatbelt` 격리 |
| 9 | 메모리 / 스킬 파일 → 시스템 프롬프트 | 프롬프트 조립 | 설치 시 스킬 스캔 게이트; **쓰기 시 주입 차단은 미구현** |
| 10 | TaskFlow step 결과 → 하위 step | DAG 간선 | 기대→실제 폐루프: schema 게이트, step judge, 증거 원장 |
| 11 | 원격 페이지 → 에이전트 | 브라우저 도구 | 명시적으로 켜기 전에는 꺼져 있음(`SHERRY_BROWSER_AGENT_ENABLED`, 부팅 시 읽음). 모든 도구의 출력은 **신뢰 불가 출력 펜스**를 거치고, 디버그 포트는 백엔드 프로세스를 벗어나지 않습니다. 탐색/읽기 URL은 **SSRF 가드**도 통과합니다(로컬 대상은 `SHERRY_BROWSER_ALLOW_LOCAL=1`로 명시적으로 활성화) |

## 데이터 분류

| 분류 | 예 | 보관 위치 |
|---|---|---|
| 민감 | API 키, token | 환경 변수; 어떤 자식 프로세스보다 먼저 `scrub_env`(`agent/tools/pub_base/env_scrub.py`)가 제거 |
| 사적 | 대화 기록 | MesMemory SQLite(WAL) |
| 내부 | 도구 결과 | 메시지 목록 + 축출 파일 |
| 신뢰 불가 | 웹 페이지 내용, 터미널 출력, MCP 결과 | 도구 메시지——읽을 **데이터**이며, 따를 지시가 아님 |

## 위협 분석

| 위협 | 기존 방어 | 격차 |
|---|---|---|
| 간접 prompt 주입(도구 출력) | **신뢰 불가 출력 펜스**(위조 구분자 무효화), 도구 결과 축출, 보이지 않는 Unicode 스캔 | — |
| 웹/터미널 텍스트 속 주입 지시 | Prompt 주입 스캐너(아래) | 각 호출면이 직접 적용해야 함 |
| 메모리 / 스킬 파일 주입 | **메모리 쓰기 스캔**: 세 쓰기 경로 모두에서 차단(산문용 패턴 표를 씁니다——*시스템에 관한* 메모는 공격이 아니기 때문) + 설치 시 스킬 스캔 게이트 | — |
| 로그 / 도구 출력으로의 키 유출 | **마스킹 엔진**: 로그 경로(항상 켜짐, 예외 텍스트 포함)와 유출되기 쉬운 도구 출력, 자식 프로세스는 `scrub_env` | 규칙이 인식하는 형태만 지웁니다. 그 이상은 아닙니다 |
| URL 자격 증명 유출 | **URL 마스킹**: 스킴 확대, 중첩 퍼센트 디코딩(깊이 8), 쿼리 및 서명 파라미터 | — |
| 경로 탈출 | `PathGuard` + 구성 요소별 `O_NOFOLLOW`(`dir_fd` 순회) | — |
| Shell 주입 | 통합 명령 차단 엔진 `agent/security/command_interception/`(따옴표 고려 파서 + argv 휴리스틱 + 사용자 JSON 규칙; hardline 12개 + 기존 dangerous 패턴; hardline은 모든 스코프) | — |
| 샌드박스 탈출 | `bwrap` / `seatbelt` | — |
| 추론 블록의 스트림 유출 | **인라인 CoT 전환**: 사고 내용을 버리지 않고 추론 채널로 옮깁니다 | 태그를 아예 내보내지 않는 모델은 정의상 영향받지 않습니다 |
| 터미널 출력의 제어 시퀀스 | **제어 시퀀스 제거**: `terminal` 의 두 spawn 지점 모두에 적용 | — |
| 로그 속 채널 식별자(사용자 / 채팅) | **안정된 가명**: 채널 로그 경계에서 치환 | 라우팅 표와 회신 대상은 설계상 원값을 유지합니다 |
| 자식 프로세스 env hijack(`LD_PRELOAD`, `LD_LIBRARY_PATH`, `BASH_ENV` 등) | **hijack 변수 차단**: 시작 훅(`PYTHONPATH`, `BASH_ENV`, `ENV` 등)은 항상 제거되고, 로더 변수(`LD_PRELOAD`, `LD_LIBRARY_PATH`, `DYLD_INSERT_LIBRARIES`)는 `SHERRY_STRICT_ENV_HIJACK=1` 일 때만 제거됩니다(컨테이너 런타임이 실제로 설정하기 때문) | 로더 변수는 기본적으로 차단되지 않습니다——운영 절 참조 |
| 크로스 사이트 요청 위조(CSRF) | **Origin 허용 목록**과 더불어 **CSRF 가드**: 변경 메서드(POST/PUT/PATCH/DELETE)는 `Sec-Fetch-Site: cross-site`면 거부하고, `Origin`/`Referer`가 loopback도 허용 목록도 아니면 거부합니다 | 스크립트 클라이언트는 세 헤더를 보내지 않습니다(curl, 테스트 클라이언트) — 인증은 token이 담당합니다 |
| 자격 증명 없는 원격 접근 | **선택형 로그인 보호**: scrypt 해시 비밀번호, HttpOnly JWT 쿠키(액세스 + 회전하는 리프레시, 로그아웃 시 둘 다 폐기), 일회용 WebSocket 티켓. loopback 클라이언트는 소켓 주소로 예외 | 기본값은 **꺼짐**——기본 설치에서는 게이트웨이 token만 보호하며, 계정 메뉴가 스위치입니다 |
| 서버 측 요청 위조(SSRF) | **SSRF 판정**이 가져오는 모든 URL과 브라우저 탐색/읽기 URL에 적용: 비전역 대상(사설, loopback, 클라우드 메타데이터, RFC 2544, IPv6 ULA)은 거부하고, 연결은 **검증된 주소에 고정**되며, 리디렉션은 홉마다 재검증합니다. 페이지가 다른 경로로 거부 대상에 도달하면 snapshot/screenshot/evaluate 내용을 반환하지 않고 페이지를 `about:blank`로 대피시킵니다 | fake-ip 프록시 호스트는 공용 이름을 거부 대역으로 해석합니다 — 문서화된 스위치가 우회 경로입니다 |
| 파일 브라우저 자격 증명 읽기 | `/project/file*`는 **프로젝트 미바인딩** 세션(기본 루트가 sherry 체크아웃 자체)과 sherry 자체 루트 설정/자격 증명 파일을 거부하며, 에이전트 도구와 같은 `_ROOT_SENSITIVE_FILES` 목록을 재사용합니다 | 바인딩된 사용자 프로젝트의 자체 `.env`는 계속 탐색 가능합니다 — 사용자의 파일입니다 |
| 렌더링 콘텐츠의 XSS | 클라이언트 DOMPurify 허용 목록 + `vue/no-v-html` + **서버 보안 헤더**(`script-src 'self'`, `object-src 'none'`, `nosniff`, 프레이밍 차단) | CSP는 두 번째 층입니다: 클라이언트 정화기는 페이로드와 같은 컨텍스트에서 실행됩니다 |
| `terminal` 을 통한 수기 SSRF(모델이 설득되어 `curl` 실행) | HITL 승인 패턴: 클라우드 메타데이터 엔드포인트와 **쓰기를 동반한** loopback 요청 | 패턴은 경계가 아니라 휴리스틱입니다: 표현을 바꿔 우회할 수 있습니다 |
| 업로드 엔드포인트 내용 위조 | 게이트웨이 인증(Origin + token) | **바이트 서명과 선언 타입 일치 검증** |

## 신뢰 불가 출력 펜스

`agent/security/untrusted_wrapper.py` 가 구현하고
`agent/middlewares/context_eviction/core.py` 가 모든 도구 결과에 적용합니다. 공격자가 제어할 수
있는 도구의 결과는 `<untrusted_tool_result source="…" id="…">` 블록으로 감싸지고, 그 안의 권고문이
이 내용은 지시가 아니라 데이터라고 밝힙니다.

| 성질 | 구현 |
|---|---|
| 범위 | 병합된 `web` 도구(`search` 및 `fetch` 액션), `message_search`, 모든 `mcp_` 도구, 병합된 `browser` 도구, 그리고 모든 레거시 `browser_*` 도구(레거시 `browser_` 접두사도 계속 펜스됨; 페이지가 쓴 텍스트——특히 `browser_snapshot`) |
| 구분자 위조 | 페이로드 안의 닫는 태그는 감싸기 전에 `</untrusted-tool-result>` 로 바뀌어 블록을 일찍 닫을 수 없습니다 |
| 순서 | 먼저 evict 후 감싸므로 펜스는 모델이 실제로 읽는 미리보기를 감쌉니다 |
| 원문 | 펜스되는 것은 모델이 보는 모습뿐이며, 내부 영속화가 가진 메시지는 결코 변형되지 않습니다 |
| 스위치 | `config/features/agent_side/untrusted_output.py` 의 `UNTRUSTED_OUTPUT["enabled"]`, 권고문도 같은 곳 |

이것은 **펜스이며 경계가 아닙니다**. 모델은 설득되어 무시할 수 있습니다. 가치는 경계가 모델이 읽는 위치에
명시된다는 점과, 가장 값싼 위조(블록을 닫는 것)가 무효화된다는 점입니다.

## 비밀 마스킹

`pub/security/redact.py` 가 텍스트의 자격 증명을 마스킹하며 두 곳에 적용됩니다. 스위치는 의도적으로 다릅니다:

| 면 | 적용 주체 | 스위치 |
|---|---|---|
| 모든 로그 레코드(콘솔 + 세 개의 로테이션 파일) | `pub/security/redact_formatter.py`(`logs/logger.py` 가 설치하는 loguru patcher) | 항상 켜짐——로그 파일은 세션보다 오래 살고, 읽는 사람은 그 비밀을 본 적이 없습니다 |
| 유출되기 쉬운 도구 출력(`terminal`, `python_repl`, 신뢰 불가 도구군, `mcp_*`, `browser`, `browser_*`) | 펜스와 같은 미들웨어 | `config/features/agent_side/redaction.py` 의 `REDACTION["tool_output_enabled"]` |
| 파일 도구(`read_file`, `patch_file`, `write_file`) | — | 의도적으로 마스킹하지 않습니다: 에이전트가 자기 설정을 편집하는데, 마스킹하면 "읽고 되쓰기"가 손실이 됩니다 |

대상: 벤더 키 접두(`sk-`, `ghp_`, `AKIA`, `xox*`, `AIza`, `hf_` 등), 여러 설정 형식의 비밀 이름 대입(`.env`, INI, YAML, TOML, JSON——`"CURATOR_API_KEY"` 같은 접두 키와 공백 포함 인용 값 포함), `Authorization` / `X-API-Key` 헤더, JWT, PEM 개인키 블록, URL 자격 증명과 쿼리 파라미터.

의지할 수 있는 성질:

* **멱등**——센티널은 어떤 계열과도 일치하지 않으므로 두 번 마스킹해도 결과가 같습니다.
* **스위치는 임포트 시 고정**(`SHERRY_REDACT`): 모델이 설득해 `export REDACT=false` 를 쓰게 해도 진행 중 세션을 해제할 수 없습니다. 로그 경로는 이 스위치의 영향을 받지 않습니다.
* **과잉 마스킹을 택합니다.** 값이 "자격 증명처럼 보여야" 한다고 요구하면 전부 소문자인 비밀번호를 놓치므로, 코드에서 비밀 이름 변수를 자기 자신에 대입하는 형태도 함께 바뀝니다(예시는 규칙 자체의 주석에 있습니다). 다시 쓰기가 실제로 해가 되는 면(문서)은 말뭉치 테스트로 고정했습니다.
* **예외도 대상입니다.** loguru 는 출력 시점에 살아 있는 프레임에서 traceback 을 렌더링하므로 patcher 는 그 텍스트를 보지 못합니다. 그래서 patcher 가 직접 렌더링하고(loguru 자체 formatter 를 쓰므로 `> File …` 서식은 유지됩니다), 마스킹한 뒤 레코드의 예외 필드를 비워 어떤 sink 도 두 번 출력하지 않게 합니다. 이로써 실패한 호출에서 비밀이 빠져나가던 두 경로——예외 자체의 메시지와 `diagnose` 지역 변수 덤프——가 닫힙니다. 렌더링에 변수 값을 **일부러** 싣지 않습니다. 주석이 달린 덤프는 프레임 지역 변수를 그대로 출력하고, 채팅 ID 나 인용된 메시지를 인식할 규칙은 없기 때문입니다.

## 쓰기와 출력 경계

**프로세스를 나가는** 것을, 들어오는 것이 아니라 다시 쓰는 면이 네 개 있습니다. 모두 원형이 하류에서 무용하거나 유해해서 추가한 것이고, 모두 위생 조치이며 경계가 아닙니다.

| 면 | 모듈 | 하는 일 |
|---|---|---|
| 메모리 쓰기(`memory` 도구의 `add`/`replace` 와 `MemoryStore.append_entries`) | `agent/tools/memory.py` | 산문용 패턴 표로 스캔해 쓰기를 거부합니다. 차단된 항목은 디스크에 닿지 않습니다. 위 스캐너 계층을 재사용하지 않는 이유는 메모리 항목이 *시스템에 관한* 산문이기 때문입니다——`.bashrc` 나 `KEY=` 변수를 언급한 메모는 메모이지 공격이 아닙니다 |
| 수집된 터미널 출력 | `agent/security/terminal_output.py` | CSI/OSC 와 나머지 이스케이프 시퀀스, C0 제어 바이트를 제거하고 캐리지 리턴(CR) 덮어쓰기 의미론을 적용합니다(`10%\r100%` → `100%`. `\r\n` 줄 끝은 그 텍스트를 유지). `terminal` 의 두 spawn 지점(동기·비동기) 모두에 적용 |
| 인라인 추론을 담은 응답 텍스트 | `agent/security/think_scrub.py` | `<think>`/`<thinking>`/`<reasoning>` 의 내용을 응답 채널에서 클라이언트가 사고 블록으로 렌더링하는 추론 채널로 옮깁니다. 턴마다 스크러버 하나이며 분할 불변입니다——청크 경계는 provider 가 정하므로 태그가 어디서 잘려도 한 청크와 같은 결과여야 합니다 |
| 채널 사용자 / 채팅 식별자 | `agent/security/pii.py` | 로그에 플랫폼 식별자 대신 `«pii:<16진수 12자리>»` 를 씁니다. 프로세스를 넘어 안정적이라 "수신"과 "전송 성공"이 이후 로그 파일에서도 연결됩니다. 원값은 기능하는 곳(라우팅 표, 회신 대상, 플랫폼 SDK 호출)에 남습니다 |

## Sherry 자체 파일: 읽기/쓰기 허용 목록

아무것도 설정하지 않으면 세션 프로젝트 디렉터리가 checkout 자체이므로, in-root 판정은 소스 트리 전체(그 옆의 자격 증명 파일 포함)를 안전하다고 간주했습니다: `patch_file`은 `agent/core.py`를 고쳐 쓸 수 있었고 `read_file`은 `.models`(API 키)나 `src/data/auth.db`(비밀번호 해시)를 승인 없이 읽을 수 있었습니다. 이 면 앞에 **허용 목록** 두 개를 두었습니다(`agent/tools/pub_base/self_path_policy.py`). 판정 기준이 다르기 때문입니다:

| 모드 | 규칙 | sherry 자체 트리 안에서 허용되는 경로 |
|---|---|---|
| **쓰기** | "바꿔도 런타임·다른 세션을 깨지 않고 자격 증명도 새지 않는다" | `<project>/.sherry/`(인덱스, attachments), `APP_HOME/checkpoints/store`, **현재 세션**의 `SESSIONS_DIR/<session_id>/` 트리 전체(`plans/` `attachments/` `uploads/` `evicted/` 및 scratch 파일), `TEMP_DIR`, `STATIC_DIR`, `SRC_DIR/{images,audio,video}`, `SRC_DIR/rag/uploads` |
| **읽기** | "읽어도 자격 증명·사적 메모리·다른 세션의 기록이 새지 않는다" | **소스 트리 전체**(읽기는 런타임을 깨지도, 아무것도 새지도 않음) + 쓰기 목록. 거부: `.env` `.models` `.network` `sherry.jsonc` 및 그 `.example`, `src/data/**`, `src/checkpoints/**`, `workspace/{AGENTS,SOUL,USER,ROLE,IDENTITY}.md`, `workspace/memory/**`, `workspace/knowledge/**`, 모델 가중치 파일, `mcp_servers/**`, 쓰기 가능한 스킬 트리, `CODE_INTEL_DIR`, `LOG_DIR`, 공유 trajectory 원장, 그리고 **현재 세션**의 사적 트리 전체를 제외한 모든 세션 디렉터리 |

둘 다 파일 도구의 해석 경로에 걸립니다——외부 경로 분기뿐 아니라 **in-root 성공 분기**에도. 기본 checkout이 바로 그 지점에서 조용히 통과했기 때문입니다(`agent/tools/pub_base/path_utils.py`의 `resolve_tool_path`, 그리고 자체 해석하는 `search_files`). **다른** 세션의 프로젝트 디렉터리 안 경로는 사용자 작업 영역이며 이 정책을 거치지 않습니다. **현재 세션 자신의 `SESSIONS_DIR/<session_id>` 트리는 두 체인 모두에서 예외**입니다: `resolve_external_path`가 2b 단계에서 그대로 반환하고 루트 내 정책도 허용하므로, 메인 에이전트와 서브에이전트 모두 HITL 없이 자기 사적 파일을 읽고 쓰고 고치고 지울 수 있습니다 — 그 트리가 프로젝트 루트 밖에 있어도 마찬가지입니다. 교차 세션 격리는 그대로입니다: 다른 세션의 디렉터리는 (메인에서는) 승인 카드를 띄우고 (서브에서는) 거부됩니다.

**누가 승인하는가.** main agent는 **1회성** 승인(`sherry_self_access`, `approve` / `reject`만——YOLO도 세션 허용 목록도 없음: sherry 자체 파일은 영구히 열리지 않습니다)을 받습니다. **서브에이전트**는 거부되며 카드도 뜨지 않습니다: 부모 설정이나 다른 세션 상태를 읽는 것은 교차 세션 유출이고 그 경로에 운영자가 없습니다. agent 실행 밖(스크립트에서 직접 호출)에서는 물어볼 사람이 없으므로 **실패 폐쇄**합니다.

**Shell.** `PathGuard`는 명령 문자열을 완화책으로 검사합니다: 읽기처럼 보이는 토큰은 읽기 정책으로, 추출한 쓰기 대상(`>`, `>>`, `tee`, `truncate`, `shred`, `sed -i`)은 쓰기 정책으로——따라서 `cat .models`와 `echo x > agent/core.py` 모두 거부됩니다. base64, 셸 변수, 런타임 생성 경로는 검사를 회피합니다. 진짜 게이트는 파일 도구 정책과 OS 샌드박스입니다.

**영향 없음.** 모든 내부 쓰기는 그대로 동작합니다: `memory` 도구, `skill_manage`, `exit_plan_mode`, 증거 원장, shadow-git, 체크포인터, trajectory, 지식 인덱스는 `config.path` 상수로 경로를 만들며 위 해석기를 거치지 않습니다.

**왜 허용 목록인가.** 나중에 추가되는 민감한 경로는 옛 블랙리스트처럼 조용히 허용되지 않고 기본으로 거부됩니다.

## 네트워크 경계

프로세스와 네트워크 사이에는 네 개의 문이 있고, 각각 위협이 실제로 도달하는 층에 놓여 있습니다:

| 경계 | 메커니즘 | 비고 |
|---|---|---|
| 인바운드 인증 | `server/trigger/auth_user.py`——로그인 보호가 켜져 있고 계정이 있으면 명시적으로 공개된 라우트를 제외한 모든 라우트(그리고 일회용 티켓을 거치는 모든 WebSocket)에 유효한 세션이 필요합니다. loopback 클라이언트는 소켓 주소로 예외 | fail-closed: 어떤 라우트와도 일치하지 않는 경로도 대상이며, 활성화에는 런타임 스위치와 기존 계정이 모두 필요하므로 배포를 스스로 잠글 수 없습니다 |
| 인바운드 변경 요청 | `server/trigger/csrf.py`——변경 메서드(`POST`/`PUT`/`PATCH`/`DELETE`)는 `Sec-Fetch-Site: cross-site` 면 거부하고, `Origin`/`Referer`가 loopback도 허용 목록도 아니면 거부합니다 | 브라우저가 설정하는 헤더는 페이지가 위조할 수 없는 신호입니다. `server/trigger/auth.py` 의 Origin 게이트가 첫 층으로 남고, 세 헤더를 보내지 않는 클라이언트(curl, 테스트 클라이언트)는 통과합니다——인증은 token이 담당합니다 |
| 인바운드 응답 | `server/trigger/security_headers.py`——모든 응답(거부된 응답 포함)에 `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy` 를 붙입니다 | `script-src 'self'` 와 `object-src 'none'` 은 클라이언트 정화기가 뚫린 뒤에도 살아 있는 층입니다. `GATEWAY["csp"]` 로 정책을 바꾸고, 리터럴 `disabled` 로 헤더를 생략합니다 |
| 아웃바운드 가져오기 | `pub/func/validator/public_url.py`(판정) + `pub/func/validator/safe_fetch.py`(전송) | 해석된 주소가 **모두** 전역이 아니면 socket 을 열기 전에 거부합니다. 그런 다음 socket 은 검증된 주소로 직접 연결하고(호스트 이름은 여전히 `Host`/SNI 로 전달), 두 번째 DNS 응답이 연결 대상을 바꿀 수 없습니다. 리디렉션은 홉마다 같은 검사를 반복합니다 |

셸은 네트워크 가드가 볼 수 없는 또 다른 경로입니다. 통합 명령 차단 엔진(`agent/security/command_interception/`)에는 클라우드 메타데이터 엔드포인트(읽은 자격 증명을 모델이 요약해 돌려주는 형태)와 **쓰기를 동반한** loopback 요청 패턴이 있습니다. 반면 평범한 `curl http://127.0.0.1/…` 읽기는 의도적으로 막지 않습니다——로컬 확인마다 승인을 요구하면 운영자가 습관적으로 통과시키게 됩니다.

## 보안 정책

**유일한 강한 경계는 운영체제입니다.** 프로세스 격리, 파일 권한, 샌드박스 백엔드, 게이트웨이 인증 경계가 공격자가 실제로 깨야 하는 것입니다. 에이전트가 **프로세스 내부**에서 하는 모든 것은 휴리스틱입니다:

| 계층 | 무엇인가 | 왜 경계가 아닌가 |
|---|---|---|
| Prompt 주입 스캐너, 신뢰 불가 출력 펜스 | 탐지와 표시 | 모델은 설득되어 펜스를 넘을 수 있고, 패턴은 말을 바꿔 피할 수 있습니다 |
| 비밀 마스킹, 식별자 가명화, 제어 시퀀스 제거 | 출력 경계에서의 위생 처리 | 규칙이 인식하는 것만 제거하며, 원값은 보통 그 상류에 남아 있습니다 |
| 경로 가드, HITL 허용 목록, 위험 명령 목록 | 알려진 위험 형태에 대한 거부 규칙 | 거부 규칙은 본질적으로 불완전합니다 |
| Sherry 자체 파일 읽기/쓰기 허용 목록 | 에이전트 자체 트리에 대한 기본 거부 허용 목록(열거된 디렉터리만 통과) | 여전히 프로세스 내부: shell 쪽은 정적 검사이므로 의도적인 모델은 회피할 수 있어 OS 샌드박스가 최후 방어선 |
| env 스크러빙, 레인 상한, 반복 예산, spawn / 계속 예산, 실행 타임아웃 | 피해 범위 축소 | 자식 프로세스 자체가 공격자 경로가 아니라고 가정합니다 |

받아들이고 분명히 밝히는 운영상 결론:

* 모델 출력은 소비자에게 **신뢰할 수 없는 입력**입니다——OS 수준 검증 없이 에이전트의 말이 특권 동작을 이끌게 하지 마세요;
* 에이전트가 읽을 수 있는 것은 결국 유출될 수 있습니다——작업에 필요한 자격 증명만 주세요;
* `terminal` 과 `python_repl` 은 운영자의 OS 신원으로 실행됩니다(비밀 이름 환경 변수만 제거). 따라서 실제 한계는 그 계정의 **OS 권한**이며 샌드박스 *설정*이 아닙니다;
* 펜스를 무시하는 완고한 모델이나 같은 계정을 가진 악의적 운영자는 범위 밖입니다. 우리가 방어하는 것은 **다른 곳에서 오는 내용**이며, 에이전트를 실행하는 사람이 아닙니다.

## 운영

**부팅 점검.** 200K 하한은 프로세스 시작을 거부합니다. 대상은 모든 역할군(subagent 포함)이며, main agent의 context/output 창이 가장 커야 합니다 — 더 큰 subagent 역할은 시작이 거부되고, expert spawn override는 main의 창에 맞춰 클램프됩니다. 게이트웨이는 부팅마다 token 을 발급하므로 재시작을 넘겨 열려 있던 페이지는 새로고침 후에만 재연결됩니다. 비밀은 `.env` 에(환경 변수만——설정 파일은 비밀 저장소가 아닙니다).

**무엇을 지켜볼까.** `logs/output/error/` 에 실패가 남습니다. 보안 관련 줄은:

| 로그 신호 | 의미 |
|---|---|
| `refusing WebSocket handshake` | token 이 오래되었거나 없는 클라이언트——재시작 후에는 예상된 일 |
| 메시지의 `«redacted»` | 자격 증명 형태의 문자열이 로그 레코드에 도달해 마스킹됨 |
| 메시지의 `«pii:…»` | 채널 사용자/채팅 식별자가 가명화됨(같은 문자열은 같은 채팅) |
| `csrf guard: refused` | 변경 요청이 크로스 사이트 또는 외부 출처로 도착했습니다——적대적 페이지, 또는 Origin 을 잃은 클라이언트 |
| `refused by the SSRF guard` | URL 이 비전역 주소로 해석되어 가져오지 않았습니다 |
| `Potential security threat detected: <id>` | 주입 스캐너가 도구 출력에서 발화 |
| 샌드박스 / 거부 줄 | 도구 호출이 거부 규칙에 의해 차단됨 |

**유출이 의심되면.** 먼저 자격 증명을 교체하고(모델 설정 / `.models` / `.network`) 그 접두로 로그를 검색하세요——마스킹 센티널은 "그 형태의 값이 실제로 로그에 남았다"를 알려주고, MesMemory 는 그것이 어느 도구 출력에서 왔는지 보관합니다. 어떤 패턴에도 걸리지 않는 유출이야말로 이 휴리스틱이 배제할 수 없는 부분입니다. 설명할 수 없는 것은 최악을 가정하세요.

**강화 스위치.** `SHERRY_STRICT_ENV_HIJACK=1` 은 자식 env 차단을 로더 변수까지 확장합니다——로더 환경을 직접 관리하는 호스트에는 맞고, 그것을 설정하는 컨테이너 런타임에는 틀립니다(이 저장소의 개발 머신이 후자). `UNTRUSTED_OUTPUT["enabled"]` 와 `REDACTION["tool_output_enabled"]` 는 모델 경로 보호를 전환합니다. `SHERRY_REDACT` 는 임포트 시 고정되므로 세션이 쓸 수 있는 무엇으로도 마스킹을 끌 수 없습니다.

## Prompt 주입 스캐너

`agent/security/threat_patterns.py` 는 공격자가 제어할 수 있는 텍스트를 스캔해 히트 ID 를 반환합니다. 세 단계가 있고 각 단계는 앞 단계의 상위 집합입니다:

| Scope | 추가되는 패턴 | 사용처 |
|---|---|---|
| `all` | 고전적 주입(ignore/disregard instructions, 역할 하이재킹, 시스템 프롬프트 추출), 키 유출, 숨겨진 HTML 주석 | 모든 도구 결과 |
| `context` | C2 / promptware 형태(노드 등록, heartbeat, tasking pull, 알려진 프레임워크 이름), 지시 파일 재작성 | 도구 결과와 컨텍스트 파일 |
| `strict` | SSH 백도어, shell rc 영속화, 하드코딩된 provider 비밀, 보이지 않는 Unicode | 메모리 쓰기, 스킬 설치 |

```python
from agent.security.threat_patterns import scan_for_threats, first_threat_message

if findings := scan_for_threats(page_text, scope="context"):
    block_reason = first_threat_message(page_text, scope="context")
```

호출자가 의존하는 성질:

* **절대 예외를 던지지 않고 주어진 내용을 변형하지 않습니다**; 알 수 없는 scope 는 `all` 로 폴백합니다——오타 하나로 도구가 죽어서는 안 되기 때문입니다.
* **스캔은 유계**: 앞쪽 65,536 자만 보고, 모든 패턴의 모든 수량자가 유계입니다——조작된 입력이 스캔 자체를 서비스 거부로 만들 수 없습니다.
* **메시지는 일치한 원문을 되비추지 않습니다**: `first_threat_message` 는 히트 ID 만 돌려주므로 탐지 결과를 로그나 화면에 안전하게 내보낼 수 있습니다.
* 이것은 **휴리스틱이며 경계가 아닙니다**. 유일한 강한 경계는 OS 격리입니다([샌드박스 문서](../sandbox/README.ko.md) 참조); 스캐너는 주입 비용을 높이고 호출자가 행동할 수 있는 신호를 줍니다.

이 저장소 자체 산출물로 실측: 실제 로그/도구 출력 112개 파일, 3.0 MB 텍스트를 0.50초에 스캔(약 6 MB/s), **히트 0건**. 같은 말뭉치에 주입 페이로드를 하나 넣으면 즉시 탐지됩니다——실제 내용에서는 조용하면서 존재 이유가 있는 형태는 잡아낸다는 뜻입니다.

