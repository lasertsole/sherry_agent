# 🧩 WASM 플러그인 호스트

[English](README.md) · [中文](README.zh.md) · **한국어** · [日本語](README.ja.md)

> Sherry가 WebAssembly를 통해 프로세스 내에서 샌드박스화된 크로스랭귀지 함수를 실행하는 방식: 케이퍼빌리티 제어 host 함수, 두 가지 호출 규약, fuel/메모리/시간 상한, 관리 API와 에셋 라이브러리 UI.

단일 진실 원천：`agent/tools/wasm_plugin/`（`host.py`、`discovery.py`、`security.py`、`tool.py`、`metadata.py`）、`config/features/infra_side/wasm_plugins.py`、`config/path.py`、`server/service/wasm_plugin_service.py`、`server/trigger/http/wasm_plugins.py`、`client/app/composables/bridge/wasm-plugins.ts`、`client/app/pages/home/components/asset-library/WasmPluginsTab.vue`、`WasmPluginDetail.vue`, 그리고 `docs/wasm-plugins/`(개발자 가이드와 템플릿) 및 ADR-0006.

## 🎯 개요

WASM 플러그인은 **스킬**(코드 없음)과 **MCP 서버**(외부 프로세스) 사이의 확장 계층입니다: **프로세스 내**에서 실행되고, **크로스랭귀지**이며, **기본적으로 권한이 없습니다**. 호스트는 `wasmtime`을 내장해 샌드박스에서 컴파일된 모듈을 실행하며, 모델에는 `wasm__<name>`이라는 일반 도구로 보입니다.

| 속성 | 스킬 | WASM 플러그인 | MCP 서버 |
| :--- | :--- | :------------ | :------- |
| 실행 방식 | 프롬프트 텍스트 | 프로세스 내 샌드박스 | 외부 프로세스 |
| 언어 | Markdown | 임의의 WASM 타깃 | 임의(stdio/HTTP) |
| 권한 | 불필요 | 케이퍼빌리티 제어 | 프로세스 단위 |
| 실패 영향 범위 | 없음 | 단일 플러그인 | 단일 서버 |

각 플러그인은 `APP_HOME/wasm_plugins/<name>/` 아래의 자체 완결 디렉터리입니다:

```text
APP_HOME/wasm_plugins/<name>/
├── plugin.json     # manifest: 도구 이름/설명/인자 schema/케이퍼빌리티
└── module.wasm     # 컴파일된 WASM 바이너리(첫 바이트는 \0asm 필수)
```

도구 이름은 `wasm__<name>`으로 등록되며 메인 에이전트와 서브에이전트 모두에서 사용할 수 있습니다(manifest의 `metadata.scope`로 좁힐 수 있음). 검색이나 호출에 실패한 플러그인은 건너뛰거나 오류 격리되며, 에이전트 전체를 멈추지 않습니다.

## ⚙️ 설정

전역 가드레일은 `WASM_PLUGINS` TypedDict(`config/features/infra_side/wasm_plugins.py`)에 있으며, 환경 변수에서 읽어 하드 상한으로 제한됩니다.

| 필드 | 의미 |
| :--- | :--- |
| `enabled` | 호스트 전체의 온/오프. |
| `default_timeout_ms` / `max_timeout_ms` | 호출별 벽시계 예산과 그 상한. |
| `memory_limit_mb` / `max_memory_mb` | 리니어 메모리 상한과 그 천장. |
| `fuel_per_ms` / `max_fuel` | 타임아웃에서 유도되는 명령 fuel 예산. |
| `max_module_bytes` / `max_result_bytes` | 업로드/결과 크기 제한. |

관리자는 플러그인을 `WASM_PLUGINS_DIR` 아래에 저장하고 `.state.json`으로 활성/비활성 맵을 관리합니다. manifest의 `abi`는 힌트일 뿐이며, 호스트는 모듈의 **실제 익스포트**에서 호출 규약을 선택합니다.

## 🔌 두 가지 ABI

| ABI | 모듈 익스포트 | 입력 | 출력 |
| :-- | :------------ | :--- | :--- |
| WASI stdio(기본) | `_start` | args JSON을 stdin으로 | result JSON을 stdout으로 |
| 커스텀 host ABI | `run_tool(ptr, len)` | args JSON을 리니어 메모리 `ptr..ptr+len`에 | `host.host_return(ptr, len)` 호출 |

커스텀 ABI의 host 함수는 manifest가 해당 케이퍼빌리티를 선언했을 때**만** 주입됩니다.

| 함수 | 시그니처 | 케이퍼빌리티 |
| :--- | :------- | :----------- |
| `host_return` | `(ptr: i32, len: i32) -> ()` | 항상 사용 가능 |
| `host_log` | `(ptr: i32, len: i32) -> ()` | 항상 사용 가능 |
| `host_read_file` | `(path_ptr, path_len) -> i32` | `fs_read` |
| `host_write_file` | `(path_ptr, path_len, data_ptr, data_len) -> ()` | `fs_write` |
| `host_http_get` | `(url_ptr, url_len) -> i32` | `http` |
| `host_env_get` | `(name_ptr, name_len) -> i32` | `env` |

읽기 함수는 리니어 메모리의 고정 오프셋 `1048576`(1 MiB)에 바이트를 쓰고 바이트 수를 반환합니다. 경로는 **guest 절대 경로**(`/src/foo.py`)이며, 호스트는 manifest glob으로 검증하고 범위 밖은 거부합니다.

manifest는 도구와 그 펜스를 선언합니다:

```json
{
  "name": "ast-analyzer",
  "version": "1.0.0",
  "description": "Parse and analyze AST of source files",
  "abi": "custom",
  "module": "module.wasm",
  "args_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
  "capabilities": {"fs_read": ["/src/**"]},
  "metadata": {"concurrent_safe": true, "idempotent": true},
  "timeout_ms": 5000,
  "memory_limit_mb": 64,
  "fuel": 50000000
}
```

`capabilities`는 기본적으로 비어 있습니다. `fs_read`가 없으면 `host_read_file`이 없고, `http`가 없으면 네트워크에 전혀 연결할 수 없습니다. `metadata`는 보수적인 도구 기본값(동시성/멱등/압축)을 덮어씁니다.

## 🔒 보안 모델

- **기본 거부**——선언되지 않은 케이퍼빌리티에는 host 함수가 아예 없습니다.
- **glob 검증**——경로를 세그먼트 단위로 대조(`**`는 디렉터리를 넘고 `*`는 넘지 않음); `..`, 상대 경로, NUL 거부.
- **WASI preopen**——선언된 디렉터리만 preopen; 읽기 전용 권한은 쓰기 가능 preopen을 만들지 않습니다.
- **삼중 상한**——fuel + 메모리 + 타임아웃, 하나라도 걸리면 호출을 종료.
- **lane 제어**——호출은 `MAIN` lane 슬롯을 차지해 동시성 제어를 우회할 수 없습니다.
- **실패 격리**——한 플러그인의 로드/호출 실패가 다른 플러그인이나 메인 흐름에 영향을 주지 않습니다.
- **항상 샌드박스**——WASM 도구는 `sandbox=False` 바이패스를 받지 않습니다: 케이퍼빌리티 제어 자체가 샌드박스이므로 `SandboxGuardMixin`의 OS 샌드박스 경로는 적용되지 않습니다.

호스트는 `wasmtime` 51의 두 함정을 우회합니다: `Module.from_file`은 바이트를 wat2wasm으로 전달하므로(바이너리 모듈은 `Module(engine, bytes)` 사용 필요), 모듈 수준 `FuncType`은 engine을 캐시해 engine 간 재사용 시 네이티브 abort가 나므로 호출마다 `ValType`/`FuncType`을 재생성합니다. Python 예외가 host callback의 FFI 경계를 넘지 못하게 하며, 콜백이 오류를 기록하고 모듈 종료 후 호스트가 다시 던집니다.

## 🌐 HTTP API

| 메서드 | 경로 | 용도 |
| :----- | :--- | :--- |
| GET | `/wasm-plugins` | 플러그인 목록 |
| GET | `/wasm-plugins/<name>` | manifest 읽기 |
| POST | `/wasm-plugins/upload` | `plugin.json` + `.wasm` 업로드 |
| POST | `/wasm-plugins/<name>/toggle` | 활성/비활성 |
| DELETE | `/wasm-plugins/<name>` | 삭제 |
| POST | `/wasm-plugins/<name>/test` | JSON 인자로 테스트 실행 |

프런트엔드 진입점은 에셋 라이브러리 → **WASM 플러그인** tab(`WasmPluginsTab.vue` + `WasmPluginDetail.vue`)으로, 목록·업로드·활성/비활성·삭제·새로고침과 상세에서의 테스트 실행을 제공합니다.

## 🧪 테스트

`tests/agent/tools/wasm_plugin/`은 WAT 생성 fixture로 보안 glob, 검색/검증, host ABI, 리소스 상한을 다룹니다. `tests/server/service/test_wasm_plugin_service.py`는 staging 설치, 목록/활성 전환/삭제, 테스트 실행 격리를, `tests/server/trigger/http/test_wasm_plugins_api.py`는 가짜 Robyn 요청으로 각 핸들러를 구동합니다. 전체 Python 및 프런트엔드 게이트는 CI에서 실행됩니다.

## 📁 파일 맵

| 영역 | 경로 |
| :--- | :--- |
| 호스트 런타임 | `agent/tools/wasm_plugin/host.py` |
| 검색/검증 | `agent/tools/wasm_plugin/discovery.py` |
| 케이퍼빌리티 모델 | `agent/tools/wasm_plugin/security.py` |
| 도구 래퍼/lane | `agent/tools/wasm_plugin/tool.py` |
| 설정 등록 | `config/features/infra_side/wasm_plugins.py` |
| 관리 서비스 | `server/service/wasm_plugin_service.py` |
| 라우트 | `server/trigger/http/wasm_plugins.py` |
| 프런트엔드 | `client/app/composables/bridge/wasm-plugins.ts`、`asset-library/WasmPluginsTab.vue` |
| SDK/템플릿 | `docs/wasm-plugins/`、`docs/adr/0006-*.md` |
