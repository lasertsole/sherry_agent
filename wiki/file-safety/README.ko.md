# 🛡️ 파일 쓰기 안전성

[**English**](README.md) · [**中文**](README.zh.md) · [**한국어**](README.ko.md) · [**日本語**](README.ja.md)

> 동시에 쓰는 자들——메인 Agent, 최대 8개의 서브 Agent, 그리고 같은 프로젝트 위의 두 번째 Sherry 프로세스——이 서로의 편집을 조용히 파괴하지 못하게 막는 방법: 원자적 쓰기, 이중 CAS, 프로세스 내 경로별 잠금, 프로세스 간 `flock`, `write_file`의 읽기 우선 라이선스, 그리고 잠금 아래 병합되는 선택적 격리 워크스페이스.

출처: `agent/tools/pub_base/atomic_write.py`, `agent/tools/pub_base/path_lock.py`, `agent/tools/pub_base/file_lock.py`, `agent/tools/pub_base/read_state.py`, `agent/tools/file_tools/write_file.py`, `agent/tools/file_tools/read_file.py`, `agent/tools/file_tools/patch_file.py`, `agent/tools/subagent/isolation/`, `agent/tools/subagent/announce/workspace_merge.py`, `agent/tools/code_intel/symbol_diff.py`. 이 문서의 모든 상수는 그 코드와 대조해 확인했습니다.

## 목차

- [개요](#-개요)
- [각 계층](#-각-계층)
  - [1. 원자적 쓰기](#1-원자적-쓰기)
  - [2. 이중 CAS](#2-이중-cas)
  - [3. 경로별 잠금](#3-경로별-잠금)
  - [4. 잔여 파일 청소](#4-잔여-파일-청소)
- [읽기 우선 라이선스](#-읽기-우선-라이선스)
- [다중 파일 patch 모드](#-다중-파일-patch-모드)
- [줄 선택자, 검색 모드, 쓰기 시 포맷](#-줄-선택자-검색-모드-쓰기-시-포맷)
- [Shadow git 체크포인트](#-shadow-git-체크포인트-기존-git-준비-게이트-제거)
- [격리 서브에이전트 워크스페이스 (git worktree)](#-격리-서브에이전트-워크스페이스-git-worktree)
- [서브에이전트 쓰기 범위 (`writable_dirs`)](#-서브에이전트-쓰기-범위-writable_dirs)
- [대안과 실측](#%EF%B8%8F-대안과-실측)
- [리소스 파일과 인코딩](#%EF%B8%8F-리소스-파일과-인코딩)
- [경계](#-경계)
- [테스트](#-테스트)
- [파일 지도](#%EF%B8%8F-파일-지도)

## 🎯 개요

모든 파일 도구는 모든 서브 Agent와 같은 프로세스를 공유하고, 도구는 프로세스 수준 싱글턴입니다——즉 "한 경로에 두 명의 쓰는 자"는 예외가 아니라 일상입니다. 보호가 없으면 실패는 조용합니다: 나중에 쓴 쪽이 앞선 편집을 덮어쓰고 둘 다 성공을 보고합니다. 읽는 쪽은 반쯤 쓰인 파일을 붙잡습니다. 쓰는 도중의 크래시는 대상을 잘라냅니다.

일곱 가지 장치가 쓰기가 마주치는 순서대로 이에 답합니다:

1. `file_write_lock`——경로별 `threading.Lock`, 이어서 프로세스 간 `flock`.
2. `atomic_write_text_no_follow`——같은 디렉터리의 임시 파일, `fsync`, 모드 보존, `os.replace`.
3. `patch_file`의 이중 CAS——읽을 때의 지문과, `replace` 직전에 다시 주장되는 `expected_revision`.
4. `write_file`의 읽기 우선 라이선스——이미 있는 파일은 그것을 읽은 세션만 덮어쓸 수 있습니다(아래 해당 절).
5. `sweep_stale_temp_files`——`kill -9`가 남긴 것은 그 디렉터리에 대한 다음 쓰기가 청소합니다.
6. 격리 서브에이전트 워크스페이스——선택적 git worktree로, 변경은 잠금 아래 병합되고 충돌은 보고됩니다.
7. Shadow git 체크포인트——각 턴의 첫 쓰기에서 프로젝트를 전역 `APP_HOME/checkpoints/store`에 스냅샷하며 사용자의 `.git`은 건드리지 않습니다.

## 🧱 각 계층

### 1. 원자적 쓰기

`atomic_write_text_no_follow`(그 아래의 바이트 판 `atomic_write_bytes_no_follow` 포함)는 대상과 같은 디렉터리의 `.sherry-tmp-*.swp`에 쓰고, `fsync`하고, 대상의 모드를 복사한 뒤——스크립트의 실행 비트는 살아남아야 합니다——`os.replace`로 제자리에 놓습니다. 따라서 읽는 쪽은 옛 내용 아니면 새 내용만 보며, 찢어진 파일은 결코 보지 못하고, 쓰는 도중의 크래시도 대상을 자르지 못합니다.

의도된 두 가지 경계:

- 경로의 **모든 구성 요소**에서 심볼릭 링크를 거부합니다: `_open_no_follow`는 `/`부터 `O_NOFOLLOW` + `dir_fd`로 부모 디렉터리를 단계별로 열고, 임시 파일·`os.replace`·인플레이스 폴백이 모두 그 하나의 검증된 부모 dir fd를 사용합니다. 검증 후 디렉터리를 심볼릭 링크로 바꿔도 읽기나 쓰기를 리디렉션할 수 없습니다(중간 링크는 Linux에서 `ENOTDIR`로 보고될 수 있습니다). 그래서 이 헬퍼는 `pub/func/atomic_replace.py`를 재사용할 수 없습니다——그쪽은 의도적으로 링크를 따라갑니다.
- 파일 시스템이 rename을 거부하면 헬퍼는 제자리 쓰기로 강등됩니다——원자성보다 가용성, WARNING으로 기록합니다.

### 2. 이중 CAS

`patch_file`은 파일을 읽고, 흐릿하게 매칭한 뒤, 두 번 검증합니다: 읽을 때의 지문(`mtime_ns` + `size`, 내용 해시 면제가 있어 무의미한 `touch`는 충돌이 아닙니다)과, 원자적 쓰기가 `os.replace` 직전에 다시 주장하는 `expected_revision`(`mtime:<정수 밀리초>:size:<바이트>`). 다른 누구의 변경이든 덮어쓰이지 않고 "다시 읽고 재시도" 오류로 거부됩니다.

검증에서 쓰기까지의 창은 0이 아니며, 이 문서는 그렇게 주장하지 않습니다. 파일 시스템 수준 트랜잭션을 전제하지 않고 줄일 수 있는 가장 작은 간격까지 좁혀 두었습니다.

### 3. 경로별 잠금

`path_lock.py`는 참조 계수된 `threading.Lock` 레지스트리——해석된 경로마다 하나——를 유지하며 읽기·수정·쓰기 주기 전체를 감쌉니다. 그래서 이 프로세스 안의 두 Agent는 경쟁하지 않고 직렬화됩니다. `file_lock.py`가 이어서 프로세스 간 절반을 더합니다: `src/data/locks/` 아래 sidecar 파일에 대한 권고적 `flock`, 타임아웃은 `FileBusyError`(멈춤이 아니라 대처 가능한 오류)를 돌려줍니다.

사람을 놀라게 하는 규칙 하나: **잠금 파일은 결코 삭제하지 않습니다.** 잠금은 inode에 있으므로, sidecar를 `unlink`하면——낡아 보여도——다음 쓰는 자는 새 파일을 만들어 아무도 배제하지 않는 잠금을 잡습니다. 실측에서 두 보유자가 동시에 임계 구역에 들어갔습니다. 0바이트 sidecar는 불활성이고, 보유자가 죽으면 커널이 `flock`을 해제하므로 구현할 죽은 소유자 프로토콜은 없습니다.

`terminal`, `python_repl`, ast-grep 재작성은 서브프로세스에서 돌아 어떤 잠금도 잡지 않습니다: 그것들을 붙잡는 것은 CAS이며, 이 경계는 의도적입니다.

### 4. 잔여 파일 청소

임시 파일 생성과 replace 사이에 하드 킬된 경우에만 `.sherry-tmp-*.swp`가 남을 수 있습니다. 나머지 모든 실패 경로는 그것을 unlink합니다. 같은 디렉터리에 대한 다음 쓰기가 1시간을 넘긴 잔여를 청소합니다(`sweep_stale_temp_files`): 살아 있는 쓰는 자의 임시 파일은 몇 초밖에 살지 않으며, 나이 임계값이 바로 그것과 거리를 두기 위한 장치입니다. 청소는 결코 예외를 던지지 않습니다——디렉터리를 읽지 못하는 스캔이, 그것이 앞서는 쓰기를 실패시켜서는 안 됩니다.

## 🧩 다중 파일 patch 모드

`patch_file`은 `file_path`/`old_string`/`new_string` 대신 `patch` 문서를 받을 수 있습니다(Codex 형식: `*** Begin Patch` … `*** End Patch`, `*** Add File`, `*** Update File` + `@@` hunk, `*** Delete File`, `*** Move to`). 같은 하나의 도구이며, patch 모드도 동일한 HITL / 병렬 안전 / plan-mode / PTC 게이트와 metadata를 통과합니다.

세 단계. 처음 두 단계 중 하나라도 거부되면 디스크는 **전혀 변경되지 않습니다**:

1. **파싱**(`file_tools/patch_parser.py`) — 헤더, hunk, 경로 검증(상대 경로만: 절대 경로, 드라이브 문자, `..`는 거부), 상한(1 MB patch, 100 작업, 파일당 100 hunk, 2만 추가 줄).
2. **프리플라이트**(`file_tools/patch_apply.py`) — 모든 경로를 `resolve_tool_path`(외부 / self-path 게이트)로 해석한 뒤, patch 전체를 메모리에서 **시뮬레이션**합니다: 파일 존재, 바이너리 거부, 대상 충돌, 각 hunk를 동일한 11단계 퍼지 매처로 검사. 불일치 시 가장 가까운 섹션으로 "Did you mean?"을 제공합니다.
3. **커밋** — 작업별로 `file_write_lock` + `atomic_write_bytes_no_follow`(생성은 revision=`absent`), `.py` 대상은 `_format_py_code`, `note_edit`, `sync_edited_file`, `claim_notice_for`, 경로별 evidence stale 표시. `ensure_checkpoint`는 patch 전체에서 한 번만 실행됩니다. 커밋 실패 시 중단되며 완료된 작업은 남고 나머지는 `skipped`로 보고됩니다 — 롤백 없음.

str_replace 모드는 그대로입니다(`patch`가 비어 있으면 기존 경로, 필드와 `_core`도 동일). patch 모드는 읽기 라이선스를 **요구하지 않습니다** — str_replace와 마찬가지로 이중 CAS가 계약입니다. 같은 patch 안에서 앞서 생성/삭제한 경로도 대상으로 할 수 있고(add → update, delete → add), move는 hunk를 가질 수 있습니다. `tests/agent/tools/file_tools/test_patch_parser.py`와 `test_patch_file_patch_mode.py`가 파서, 프리플라이트 거부, 커밋 순서, CAS, 작업별 훅, "거부 시 쓰기 없음"을 고정합니다.

## 🧾 줄 선택자, 검색 모드, 쓰기 시 포맷

파일 도구에 대한 세 가지 모델 지향 개선. 모두 양쪽 엔진/양쪽 경로에서 테스트되었습니다:

- **`read_file`의 GJC 줄 선택자**(`file_tools/line_selector.py`): `path:50-200`은 범위, `:50-200,960-973`은 여러 범위, `:42`은 한 줄, `:conflicts`는 git 충돌 블록, `:raw`는 줄 번호 없는 전체. 선택자는 offset/limit보다 우선합니다. 단일 범위는 기존 페이지 매기기로 변환되고(토큰 예산·스트리밍 유지, 완결된 단일 범위 읽기는 쓰기 라이선스 유지), 다중 범위/충돌 보기는 불연속(`...` 결합, `selected: true`), 최대 페이지의 2배를 상한으로 EOF 넘음은 클램프+힌트, **쓰기 라이선스는 절대 부여되지 않습니다**. 선택자는 마지막 콜론만, 그리고 접미사가 문법에 맞을 때만 인식됩니다 — `C:\file.py`는 경로 유지, `C:\file.py:50-200`은 정확히 분할 — 스키마의 바이너리 검사는 선택자를 먼저 떼므로 `archive.zip:10-20`도 거부됩니다.
- **`search_files` 출력 모드**: `output_mode="count"`는 파일당 1개의 `{"path", "count"}`(페이지는 파일 단위 절단), `multiline=true`는 패턴의 다중 줄 일치를 허용하고(rg `-U`. walk는 `newline=""`으로 읽어 양쪽 엔진이 같은 바이트를 보고 시작 줄을 보고), `type=<언어>`는 언어 이름을 양쪽 엔진이 동일하게 적용하는 파일명 glob으로 바꿉니다(21개 언어. `file_glob`과 `type`은 합집합. 알 수 없는 언어는 목록과 함께 오류). count 집계는 평소의 `--json` match 프레임에서 수행되며 양쪽 엔진의 경로 표기도 같은 방식이라 답이 일치합니다.
- **`write_file`의 쓰기 시 LSP 포맷**: `.py`가 아닌 덮어쓰기는 **이미 획득된** 언어 서버에 `textDocument/formatting`을 요청해 편집을 적용합니다(콜드 스타트 없음 — 쓰기가 서버 기동 비용을 지불하지 않도록). 서버 없음/미지원 메서드/초대형 파일/전송 실패 시 파일은 쓰인 그대로이며, 쓰기 라이선스 리비전은 패스 **이후**에 채택되어 포맷된 바이트를 가리킵니다. `.py`는 계속 autopep8.

## 🔒 Shadow git 체크포인트 (기존 git 준비 게이트 제거)

바인딩된 프로젝트는 더 이상 저장소로 초기화되지 않습니다. sherry는 사용자의 `.git`에서 `git init` / `add` / `commit` / `reset` / `checkout` / worktree를 실행하지 않습니다. 각 턴의 첫 쓰기에서 `shadow_git.ensure_checkpoint()`(write_file, patch_file, terminal, python_repl)가 `GIT_DIR`/`GIT_WORK_TREE`/`GIT_INDEX_FILE`을 분리해 공유 bare store `APP_HOME/checkpoints/store`(프로젝트당 `refs/sherry/<hash>` 브랜치)에 스냅샷합니다. 실패해도 쓰기는 계속됩니다(fail-open).

공유 store는 프로젝트마다 `refs/sherry/<hash>`의 `commit-tree` 체인을 가집니다. store의 `info/exclude`에 비밀, 대용량 디렉터리 제외를 `git add -A` 전에 기록하고 각 체인은 **최신** `SHADOW_GIT["max_snapshots"]`(100)개만 유지합니다——체인은 프로젝트 루트 단위로 모든 세션(서브에이전트 포함)이 공유하므로, 한도가 작으면 동시 팬아웃에서 최근 1~2단계로 줄어들었습니다. 100은 기록 부분의 소프트 한도입니다. 각 턴의 첫 스냅샷이 그 턴의 floor(대체한 체인 끝)를 기록하고, 정리는 유효한 floor를 절대 넘지 않습니다(한 번의 팬아웃이나 메시지 편집 되감기가 한 턴에서 100개 넘는 커밋을 만들 수 있습니다). 턴이 끝나면 초과분은 해제됩니다. 오래된 끝은 `git replace --graft`로 잘라내므로 남는 커밋(끝 포함)의 해시는 그대로입니다. 메시지 편집은 작업 공간을 편집한 턴의 floor까지 되돌리고 그 턴이 만든 파일을 삭제합니다. 스냅샷이 없는 턴에는 floor가 없고, 파일을 건드리지 않은 채 편집만 진행됩니다. 복원 전에 `pre-restore` 스냅샷을 찍고(undo의 undo), 단일 파일/전체 복원을 지원합니다. 복원은 내부 전용입니다——에이전트용 `checkpoint` 도구와 패널의 리셋 경로는 제거되었습니다. git graph는 이 체인(브랜치 라벨 `checkpoint`)을 읽습니다.

읽기는 게이트되지 않으며 비 git 디렉터리도 정상 결과입니다. shadow store는 전역이며(프로젝트 안에 없으므로 clone을 따라가지 않습니다), `SHADOW_GIT["enabled"]=False`면 모든 훅이 no-op입니다. `SHADOW_GIT["store_dir"]`(또는 `SHERRY_SHADOW_GIT_DIR`)로 공유 store를 다른 곳으로 지정할 수 있습니다. eval harness는 run 단위 디렉터리를 사용하므로 인스턴스끼리 스냅샷을 공유하지 않습니다. `wait_for_idle()`과 `freeze()`가 teardown 배리어로, 진행 중인 스냅샷을 기다린 뒤 늦은 쓰기를 막고 revert합니다.

## 📖 읽기 우선 라이선스

`write_file`은 눈감고 덮어쓰는 도구입니다: 대상을 읽지 않으므로 CAS에 실어 갈 revision이 없고, 이 세션이 한 번도 본 적 없는 내용을 파괴할 수 있었습니다. `read_state.py`가 빠져 있던 전제 조건을 공급합니다——프로세스 내 LRU `(세션, 해석된 경로) → revision` 매핑이며, 공유 `registry.db`의 `read_licenses` 테이블에 저장되고 재시작 후 첫 `licensed()` 호출에서 지연 복원됩니다. 먹이는 두 사건뿐입니다:

- **완전한** `read_file`(첫 페이지, 잘리지 않음. 부분 읽기는 아무것도 허가하지 않습니다). revision은 연 디스크립터의 `fstat`에서 오므로, 읽는 중 바뀐 경로가 세션이 보지 못한 바이트를 허가할 수 없습니다.
- 세션 자신의 파일 전체 `write_file`. 그 내용은 세션이 쓴 것이기 때문입니다.

세션 자신의 `append`나 `patch_file`은 이미 가진 라이선스를 **전진**시킬 뿐, 결코 새로 만들지 않습니다——델타는 파일 전체에 대한 지식이 아닙니다. 라이선스는 `expected_revision`으로 원자적 쓰기에 실려 들어가므로:

- 세션이 한 번도 읽지 않은 기존 파일은 `read_file`/`patch_file` 힌트가 붙은 "먼저 읽으세요" 오류로 즉시 거부됩니다;
- 읽은 뒤 바뀐 파일은 동시 쓰는 자를 붙잡는 것과 같은 주장에 의해 거부됩니다;
- 아직 없는 경로는 `absent`로 허가되어, 다른 쓰는 자가 먼저 만든 경우 덮어쓰지 않고 거부됩니다;
- 디렉터리나 심볼릭 링크 대상은 게이트를 건너뜁니다——그 자신의 오류가 옳은 답이며, "먼저 읽으세요"는 무의미합니다.

활성 레지스트리에는 상한이 있고(4096개, LRU) **영속화됩니다**: 라이선스는 `registry.db`에 upsert되고 재시작 후 지연 복원되므로, 변하지 않은 파일은 바로 덮어쓸 수 있지만 프로세스가 꺼져 있는 동안 바뀐 파일은 여전히 CAS로 거부됩니다. 모든 DB 작업은 fail-open입니다——테이블을 읽을 수 없으면 예전의 "먼저 읽으세요" 답으로 퇴화하며, 편집을 잃지는 않습니다. 축출은 테이블 행도 삭제해 보호가 되살아나지 않게 하고, 30일 동안 갱신되지 않은 행은 부팅 때 정리됩니다. 세션 삭제는 메모리 항목과 행을 함께 지웁니다.

**압축도 라이선스를 끝냅니다.** 요약 미들웨어가 `read_file` 결과를 버릴 때——내용이 경로만 언급하는 요약으로 바뀝니다——그 읽기가 부여한 라이선스도 함께 삭제되어, 이후 `write_file`은 낡은 기억으로 덮어쓰는 대신 "먼저 읽으세요"라고 답합니다. 잃는 것은 **최신** 읽기가 버려진 파일뿐입니다: 보존 꼬리에 있는 더 새로운 읽기는 라이선스를 유지합니다. 이 스캔은 fail-open이라 경로 인자를 해석할 수 없거나, 읽기 후 세션이 프로젝트 디렉터리를 바꾼 경우에는 예전 동작(라이선스 잔존)으로 퇴화합니다.

## 🌱 격리 서브에이전트 워크스페이스 (git worktree)

`sessions_spawn(isolation=True)`는 자식에게 프로젝트의 **git worktree**를 줍니다(구현은 `agent/tools/subagent/isolation/`, 워크스페이스는 `src/data/isolated/` 아래, 자식의 cwd는 `<workspace>/tree`, 브랜치는 `sherry/<run8>`). 자식은 그곳에서 처음부터 끝까지 일하고——자기 도구, `terminal`, 테스트——실행이 종단에 이르면 완료 메시지 전달 전에 announce 흐름이 트리를 병합합니다(조용한 자식의 작업도 마찬가지로 병합됩니다).

**한 단계만.** cwd가 이미 격리 워크스페이스 안에 있는 spawn은 그 트리를 재사용합니다: `isolation=True`는 거기서 무시되고(info 로그 한 줄) 거부되지 않습니다. `max_spawn_depth`가 2이므로 그 cwd는 spawn을 요청한 ORCHESTRATOR의 것이고, 그 트리 자체가 이미 프로젝트로 병합됩니다——worktree의 worktree는 병합·충돌 면·CAS 검사를 한 단계씩 늘릴 뿐 격리 경계는 늘리지 않습니다. 판정은 `isolated_workspaces_dir()`에 대한 경로 검사(`_is_inside_isolated_worktree`, `spawn/core.py`)이며 git 명령을 실행하지 않으므로 git 사용 가능성에 의존하지 않습니다.

베이스라인은 **더러운 작업 트리**입니다: `git stash create`가 사용자의 미커밋 변경을 트리를 자르는 revision으로 바꿉니다(stash 스택은 그대로). 따라서 자식은 사용자가 실제로 가진 내용을 봅니다——마지막 커밋이 아니라, 그리로 조용히 되돌아가는 일도 결코 없습니다. 체크아웃은 커밋된 내용만 나르므로, 나머지는 실행이 `SUBAGENT_ISOLATION` 두 표에 따라 물질화합니다(프로젝트의 `.worktreeinclude`가 덧붙일 수 있고, 경로 다음 줄에 `# wti=symlink|copy`):

- **심볼릭 링크**——공유 기계 상태: `src/`, `workspace/memory`, `workspace/sessions`, `cron_jobs.json`, `skills/auto`, `client/node_modules`. 모든 트리가 inode 하나를 공유하며, 그것이 SQLite의 `-wal`/`-shm` 일관성과 링크를 통해 잡은 잠금이 부모 쪽 기록자를 배제하는 성질(올바른 의미론)을 성립시킵니다;
- **복사**——두 트리가 공유해선 안 되는 가변 상태: `.omo`(계획과 진행);
- **미추적 파일**은 개별 복사됩니다: `git stash create`는 결코 그것들을 나르지 않으므로, 이 단계가 없으면 자식은 사용자가 방금 만든 파일을 보지 못합니다;
- 물질화되는 것은 git이 실제로 무시하는 경로뿐이며, 캐시(`node_modules`, `.git`, `.venv`, `__pycache__`, `dist`, `build` 등)는 복사도 병합도 되지 않습니다.

베이스라인은 사용자 저장소의 커밋이 아니라 프로젝트의 **shadow 체크포인트**입니다. 거부 패턴은 공유 store의 `info/exclude`에 있고 worktree는 shadow store에 등록되며 `.git`이나 `.sherry-isolation-repo` 마커는 만들지 않습니다. sherry는 결코 push하지 않고 리모트를 추가하지 않으며 사용자 역사를 다시 쓰지 않습니다.

물질화 링크를 거치는 읽기는 격리 내부로 남습니다: `resolve_external_path`는 그 실행의 매니페스트가 기록한 경로만 면제하므로, 트리 안의 `src/…`는 HITL '외부 파일' 승인을 일으키지 않고 트리 밖을 가리키는 임의의 심볼릭 링크는 여전히 확인을 요구합니다.

병합은 다른 곳과 같은 규칙을 반대 방향으로 적용한 것이며, 부모 루트 단위 `flock` 아래에서 이루어집니다:

- 워크스페이스 매니페스트(`snapshot.json`)는 생성 시점의 일반 파일별 revision을 기록하고(구성은 트리에서, revision은 부모에서, mtime을 정렬해 건드리지 않은 파일이 변경으로 읽히지 않게 합니다) 베이스라인 revision과 브랜치도 기록합니다;
- 자식이 바꾼 파일은 부모가 아직 스냅샷 revision을 지니는 동안에만 적용됩니다——그렇지 않으면 **충돌**이고, 부모의 파일은 손대지 않은 채 남습니다;
- 새 파일은 빈 자리에만 만들어집니다; 삭제는 부모가 여전히 일치할 것을 요구합니다; 심볼릭 링크는 결코 관통 병합되지 않습니다(건너뛰고 보고합니다);
- 병합되는 모든 코드 파일(Python / TS / TSX / JS / JSX / Rust / Go)은 쓰기 전에 **심볼 단위**로 비교됩니다——이름 변경(같은 kind, 같은 소속 클래스, 이름 거리 ≤ `SUBAGENT_ISOLATION["interface_diff_rename_levenshtein"]`), 삭제, 추가가 완료 회신의 **Interface changes** 절에 실립니다. 다른 서브에이전트의 파일이 아직 **옛 이름**을 호출하고 있을 수 있기 때문입니다. 이 비교는 fail-open이며(거대하거나 해석할 수 없는 파일은 그 절에 기록될 뿐, 결코 치명적이지 않습니다), 상한도 있습니다(파일 10개, 종류별 20건).


### 심볼 면(그리고 이를 우회하는 shell)

텍스트 CAS는 바이트를 보호할 뿐 호출자를 보호하지 않습니다: `foo(a, b)` → `foo(a, b, *, timeout)`는 충돌 없이 병합되면서 모든 import를 깨뜨립니다. 네 가지 추가가 그 틈을 메웁니다——모두 쓰기를 막지 않고, 모두 페일오픈입니다:

- **호출 형태 변화를 보고.** 심볼의 `(kind, name, parent)`는 그대로인데 인자/반환 형태가 바뀌면 `changed: foo(a, b) → foo(a, b, *, timeout=1)`로 절에 실립니다(현재 Python: 정규화된 인자 텍스트 + 반환 주석 유무. 공백은 접히므로 순수 재포맷은 변경이 아닙니다). 모듈 수준 대입도 `variable` 심볼로 면에 들어갑니다——모듈 상수 개명은 함수 개명과 똑같이 importer를 깨뜨립니다. 이 면은 **인터페이스 비교 전용** opt-in이며, 코드 인덱스(callers/explore)는 여전히 함수·메서드·클래스만 나열합니다.
- **보고서가 호출자를 지목.** 코드 인덱스의 `import_edges`가 "누가 이 이름을 import하는가"를 **읽기 전용**·상한 있는 역조회(`agent/tools/code_intel/indexer.py::importers_of_names`)로 답합니다. 인덱스가 없으면 빈 결과——병합이 인덱스 구축을 유발하지 않습니다. 영향 파일은 `affected importers`에 나열되고 동시에 증거 원장에서 stale이 되므로, 변경된 모듈을 한 번도 건드리지 않은 "순수 import 사용자"의 초록 증거가 남지 않습니다.
- **선택적 병합 시점 판정.** `EVIDENCE_REGRESSION_GATE["merge_reverify_enabled"]`(기본 **꺼짐**)는 영향 importer를 커버하는 부모 세션의 passed 명령을 한 번 재실행하고(`merge_reverify_max_commands` = 5 상한) broken/unmark를 덧붙입니다——"이 개명이 호출자를 깨뜨렸는가"를 여러 턴 뒤의 finish 게이트가 아니라 병합 시점에 답합니다. 안전 사양은 finish 게이트와 동일(허용 목록, 셸 없음, 1회). 루프 방지는 구조적으로 성립합니다: 재실행은 원장 행을 읽고 이벤트만 덧붙이며, 덧붙인 이벤트가 재실행이나 병합을 유발하지 않습니다.
- **shell 쓰기도 기록.** `terminal` / `python_repl`은 파일 도구가 보지 못하는 경로로 쓰고(라이선스·CAS 없음) 이전에는 원장 행을 전혀 남기지 않아 그 세션의 `modified_files`가 비어 있었습니다. 명령 전 상태는 이미 shadow store에 있으므로 `git diff --name-only`가 변경점을 지목하고(내용 비교이므로 `touch -d`로 속일 수 없습니다), 각 경로는 `write_file`과 같은 `mark_evidence_stale` 경로를 탑니다. REPL의 제한 builtins는 `open`을 막지만 클래스 내성으로 `os`에 닿을 수 있습니다——비교는 결과를 보므로 둘 다 잡습니다.

**재실행 게이트는 파일을 다시 쓰는 formatter를 실행하지 않습니다.** `black`, `prettier`, `ruff format`은 허용 목록에 있고, 기록된 `black foo.py`(`--check` 없음)는 finish 재실행에서 라이선스/CAS 스택 전체를 우회해 파일을 다시 썼습니다. 이제 formatter는 보고 전용 형태(`--check` / `--diff`, 또는 `ruff check`)에서만 검증 명령으로 인정되며, 맨 호출은 **건너뜁니다**(실패시키지 않음) — 사용할 수 없는 기록이 flow를 붙잡지 않습니다.

깨끗한 병합은 worktree를 등록 해제하고 그 브랜치를 지우고 워크스페이스를 제거합니다. 충돌이 있는 병합은 `<workspace>/tree`를 검사용으로 남기고 매니페스트를 소비합니다——같은 트리가 두 번 병합될 수 없도록. 부모가 읽는 완료 회신에는 보고가 실립니다(`applied`, `created`, `deleted`, 인터페이스 변경, 그리고 경로별 모든 충돌), 병합된 경로는 부모의 증거 원장에서 오래된 것으로 표시됩니다.

## 🤝 에이전트 간 협업(클레임 + 발견 보드)

위의 계층은 **기계적**입니다: 바이트 수준 손실을 막지만 누구의 의도도 알지 못합니다. 두 개의 advisory·opt-in 면이 그 의도를 보완합니다——둘 다 기본 **꺼짐**(`COORDINATION`, 환경 변수 `SHERRY_COORDINATION_CLAIMS` / `SHERRY_COORDINATION_FINDINGS`), 읽기 중심이며 **쓰기를 거부하지 않습니다**:

- **경로 클레임**(`claim_scope`)——"곧 이 경로들을 쓴다". 같은 경로를 쓰는 동료는 도구 결과에 **한 줄** 안내(`claim_notice`)를 받고 쓰기는 그대로 성공합니다. 안내는 (session, path) 기준 10분 창에서 한 번만(에이전트 계층은 turn id를 볼 수 없습니다——서버의 turn scope에 있습니다——그래도 창이 동일한 소음 억제를 새 결합 없이 제공합니다). 클레임은 `COORDINATION["claim_ttl_seconds"]`(1800초) 후 만료되고, `release=true`로 작업 종료 시 해제하며, 만료 행은 다음 클레임 쓰기에서 청소됩니다.
- **동료 발견**(`share_finding` / `peers_findings`)——형제 에이전트가 `FAIL`(시도했지만 안 됨), `FACT`(확인됨), `PATCH`(이 파일의 인터페이스가 바뀜)를 공유합니다. 읽기 쪽은 일반 쿼리입니다(공백으로 나눈 모든 단어가 텍스트나 파일 경로에 일치, 선택적 kind 필터, 상한). 보드가 켜져 있으면 병합도 `PATCH`를 자동 게시하므로 "누가 무엇을 바꿨고 인터페이스가 움직였는가"를 부모에게 묻지 않고 알 수 있습니다.

저장은 **프로젝트당 하나**의 SQLite 파일 `<project>/.sherry/coordination.db`(`claims` + `findings`, `busy_timeout` 30초, WAL, 현재 스키마만). 지연 생성되며 **읽기로는 생성하지 않습니다**: `.sherry/`가 없는 프로젝트는 빈 결과를 돌려주므로 조회가 사용자 트리를 오염시키지 않습니다. **보드 내용은 system prompt에 절대 들어가지 않습니다**——쓰기마다 바뀌므로 넣으면 프로바이더 프리픽스 캐시가 깨집니다. 도구 호출로만 드나듭니다.

두 스위치가 꺼져 있으면 `build_main_tools()`는 이 기능이 없는 빌드와 **바이트 단위로 동일**하고 `GET /agent/catalog`에도 coordination 그룹이 없습니다: 기본 도구 면, 그 토큰 비용, 모든 프리셋 payload가 변하지 않습니다.

자식 에이전트도 이 보드를 사용할 수 있습니다: 통합된 두 모드는 조정 도구를 포함한 등록된 전체 자식 도구 면을 공유하며, `claim_scope`는 `executor` 모드만 호출할 수 있고 `share_finding` / `peers_findings`는 두 모드 모두 사용할 수 있습니다. 도구는 `metadata["subagent_roles"]`를 가지며 `SubagentToolRoleGate`가 실행 시 모드를 강제하므로 읽기 전용 `explore` 자식은 쓰기 의도를 표현할 수 없습니다. 보드가 켜져 있을 때만 자식의 도구 면에 나타나며, 두 스위치가 꺼져 있으면 자식이 보는 것은 이전과 정확히 같습니다.

## 🔒 서브에이전트 쓰기 범위 (`writable_dirs`)

`sessions_spawn(writable_dirs=[...])`은 자식 실행 레코드에 디렉터리 허용 목록을 고정합니다. 모든 쓰기 경로——`write_file`, `patch_file`(단일 파일 및 다중 파일 patch), 그리고 `terminal`(`> `, `cp`, `mv`, `tee`)——은 `session_id`로 호출자를 확인하고 파일 시스템에 닿기 **전에** 목록 밖 대상을 거부하며, 부모에게 범위 완화를 요청하도록 `ToolException`으로 에이전트에 알립니다. 읽기는 제한되지 않으며, OS 샌드박스가 켜져 있으면 여전히 실제 장벽입니다. 이는 `sandbox=False`에서도 동작하는 애플리케이션 수준의 보완입니다. `writable_dirs`를 생략하면 메인 세션 spawn은 프로젝트 루트를 기본값으로 사용하고, 하위 에이전트는 requester의 고정 범위를 상속합니다(`b740c56a`). 상속된 범위는 좁힐 수만 있고 넓힐 수는 없습니다.

하위 에이전트는 같은 집합 또는 그 부분 집합만 요청할 수 있고(`validate_writable_dirs`), 중복된 중첩 항목은 거부되며, 첫 계층이 `project_root` 밖 디렉터리를 요청하면 HITL을 거칩니다(운영자가 없는 턴은 fail-closed). 범위는 모델이 위조할 수 있는 도구 인자가 아니라 `session_id`로 실행 레코드에서 조회됩니다. 실패하거나 종료된 자식도 handoff를 생성합니다. `build_fallback_handoff`가 `writable_dirs` 제약을 `failed_branches`에 기록하고 `build_continuation_task`가 이전 자식의 `success_steps` / `failed_branches`를 후속 에이전트에 전달해 재탐색을 막습니다. TaskFlow 단계는 디스패치 시 `allowed_paths`를 이 범위로 매핑합니다.

## ⚖️ 대안과 실측

**행 해시 편집(omo의 hashline)**은 구현하지 않았습니다: 파일 전체 CAS보다 정밀하지만——편집이 건드린 줄만 비교합니다——read 도구 자체의 출력 형식을 바꿔야 하고, 위의 4개 계층이 이미 그것이 겨냥한 조용한 손실 실패를 없앴습니다.

**rename 뒤의 디렉터리 `fsync`**는 켜지 않았습니다. 본 기기(f2fs) 실측: 쓰기 한 번이 디렉터리 `fsync` 포함 1.34 ms, 미포함 0.52 ms——쓰기 경로의 2.6배, 절대값으로 파일당 약 0.8 ms. 사는 것은 좁습니다: 파일 데이터는 이미 `fsync`되어 있어 정전이 찢어진 파일을 남기는 일은 없고——가능한 것은 편집이 이전 내용으로 조용히 되돌아가는 것뿐이며, 이는 주류 편집기도 마찬가지입니다. 프로세스 크래시에는 아무것도 필요 없습니다: 페이지 캐시가 남습니다. 어느 배치가 "확인된 쓰기는 정전을 견딘다"를 약속한다면, 플래그 뒤의 한 줄입니다.

## 📏 대용량 파일

`read_file`은 예전에 500줄을 잘라내기 전에 파일 전체를 읽고(디코드하고 줄로
나누고) 했습니다. 200 MB 로그가 힙에 통째로 올라갔고, 토큰 한도는 **응답이
완성된 뒤**에만 적용되었습니다. 이제 호출 순서대로 세 개의 관문이 있습니다:

- **schema 관문** — `file_path` 검증기가 `open`/`stat` 전에 바이너리 확장자
  (`.zip` / `.exe` / `.db` / …)와 차단할 장치 경로(`/dev/zero` …)를 거부합니다.
  거부 문구는 모델에 전달됩니다(필드 단위 오류이므로 agent의 tool node가 빈
  "오류를 고치세요" 메시지로 대체하지 않습니다).
- **전체 읽기 거부** — `TOOLS_TIMEOUTS["read_file_max_whole_read_bytes"]`
  (256 KiB) 이상이고 호출자가 범위를 요청하지 않은 경우(`offset=1` + 기본
  limit), 크기와 offset/limit 힌트를 반환하며 거부합니다. 같은 파일의 범위 읽기는
  절대 거부되지 않습니다.
- **스트리밍** — `read_file_fast_path_threshold_bytes`(10 MiB) 이상이면
  `read_file_stream_chunk_bytes`(64 KiB) 단위로 스캔하고, 증분 디코더로 청크
  경계를 가로지르는 멀티바이트 문자를 처리하며, 모든 줄바꿈을 세어 정확한
  `total_lines`를 얻고 요청된 창(잘린 줄 머리 하나 포함)만 유지합니다. 최대
  메모리는 O(청크 + 창)이며 O(파일 크기)가 아닙니다. 페이지는 같은 `_window`
  토큰 예산을 거치고, 결과는 `oversized: true` / `truncated: true`를 가지며
  **쓰기 라이선스를 발급하지 않습니다**(페이지 뷰는 전체를 읽었다는 증거가
  아닙니다). `truncated_by_token_cap`은 토큰 예산 소진인지 줄 창/EOF인지
  알려줍니다.

## 🗂️ 리소스 파일과 인코딩

도구가 편집하는 것은 **텍스트**이며, 라이선스가 그 사실을 구조적 전제로 만들었습니다:
예전에는 PNG를 읽으면 치환 문자가 한 화면 모델에 전달되고 덮어쓰기 라이선스까지 붙어,
이미지가 깨진 문자로 대체될 수 있었습니다. 이제 `file_utils.sniff_text_encoding`이
먼저 BOM을, 다음으로 NUL 바이트 / UTF-8 디코드를 보고 판정합니다:

- **UTF-8, BOM 있는 UTF-8, UTF-16(LE/BE)** 은 정상적으로 읽고 쓰며, 라이선스가 코덱을
  함께 넘깁니다——`write_file`과 `patch_file`은 파일 **자신의** 인코딩으로 되쓰므로
  UTF-16 설정은 BOM과 바이트 순서를 유지하고, 빅엔디언 파일은 빅엔디언으로 남습니다.
- **그 밖은 리소스 파일**입니다: `read_file`은 크기와 `terminal` 힌트만 돌려주고
  **라이선스를 전혀 주지 않으며**, `patch_file`은 거부하고, `write_file`은 라이선스를
  보기도 전에 거부합니다. 이것이 이미지나 아카이브가 텍스트로 대체되지 않게 하는
  장치입니다: 바이너리는 라이선스를 결코 갖지 않으므로 어떤 것도 텍스트로 쓸 수 없습니다.
- **BOM 없는 구형 코덱(GBK/GB18030)은 추측하지 않고 거부**합니다——잘못 추측해 다른
  코덱으로 다시 쓰는 것은 대처 가능한 거부보다 나쁩니다. 탈출구는 `terminal`(cp / python).
- **`append`는 UTF-8 전용**입니다: UTF-16 파일에 덧붙이면 UTF-8 바이트를 쓰거나 파일
  중간에 두 번째 BOM을 심게 되므로 "읽고 전체를 다시 쓰라"는 답을 돌려줍니다.
- 격리 워크스페이스의 병합은 처음부터 끝까지 바이트 단위이므로, 텍스트 도구가 편집하지
  않는 리소스 파일도 정확히 병합됩니다.

## 🌐 웹 파일 브라우저 (`GET /project/file*`)

읽기 전용 브라우저는 세션의 프로젝트 디렉터리 안에서 경로를 해석하고 도구와 같은 `O_NOFOLLOW` 프리미티브로 엽니다. 하지만 이것은 사람을 위한 화면이며 에이전트의 외부 경로 HITL 흐름을 거치지 않습니다. 두 가지 거부가 자격 증명 경로를 막습니다(2026-11-09 감사 H1): **프로젝트 미바인딩** 세션은 파일을 전혀 읽을 수 없고(폴백 루트가 sherry 체크아웃 자체이며 `path=.env`가 모든 모델 API 키를 반환했습니다), 체크아웃을 바인딩한 경우에도 에이전트 도구와 같은 `_ROOT_SENSITIVE_FILES` 목록으로 sherry 자체 루트 설정/자격 증명 파일을 거부합니다. 트리 엔드포인트는 API 동등성을 위해 이름을 계속 반환하며, 바인딩된 **사용자 프로젝트**의 자체 `.env`는 사용자의 파일이므로 탐색할 수 있습니다. 테스트: `tests/server/test_project_files.py`가 경계와 위 거부를 고정합니다.

## 🚧 경계

- 프로세스 간 잠금은 권고적입니다: 외부 편집기는 잡지 않습니다. 거기서의 답은 CAS 계층입니다.
- `terminal`, `python_repl`, ast-grep 재작성은 잠금과 라이선스를 완전히 우회합니다(서브프로세스). 셸 명령으로 파일을 쓰는 Agent는 이 보장 밖입니다.
- 네트워크 파일 시스템: `flock` 의미론은 NFS에서 신뢰할 수 없습니다. 로컬 디스크가 대상입니다.
- 하드 링크는 설계상 끊깁니다: `os.replace`가 inode를 바꾸므로, 옛 내용을 가리키는 하드 링크는 옛 내용을 유지합니다.

## 🧪 테스트

선택자/검색/포맷 커버리지: `test_line_selector.py`(파서+도구 통합, Windows 드라이브 문자, 라이선스), `test_search_modes.py`(양 엔진의 count/multiline/type), `test_lsp_write_format.py`(페일 오픈 매트릭스+라이선스 순서), `test_terminal_timeout_behavior.py`와 `test_terminal_persistent_cwd.py`(타임아웃 입양+cwd/env 지속).

patch 모드: `test_patch_parser.py`(헤더, hunk, 경로/상한 거부)와 `test_patch_file_patch_mode.py`(add/update/delete/move, 다중 hunk, 거부 시 무변경, 부분 커밋 중단, UTF-16, 훅).

쓰기 범위: `tests/agent/tools/subagent/test_writable_dirs.py`가 부분 집합/중복 허용 게이트, `check_writable_dir`와 terminal의 `cp`/`mv`/리다이렉트/tee 차단, 프롬프트 지시, 폴백 handoff / 연속 계약을 고정합니다.

`tests/agent/tools/file_tools/`가 쓰기 경로를 고정합니다: `test_atomic_write.py`(원자성, 심볼릭 링크 거부, 두 CAS 계층, 잔여 청소), `test_file_write_concurrency.py`(병렬 패치, 찢어진 읽기 부재), `test_file_lock_cross_process.py`(실제 프로세스 둘, `kill -9` 해제), `test_read_before_write.py`(라이선스 매트릭스, 재시작 영속성 포함), `tests/agent/tools/pub_base/test_read_state.py`(SQLite upsert, 지연 하이드레이션, 축출, 정리, 오래된 행 스캔), `tests/agent/middlewares/test_license_invalidation.py`(압축이 버린 읽기의 라이선스를 삭제함). `tests/agent/tools/subagent/test_workspace_isolation.py`는 더러운 베이스라인, auto-init 거부 목록, 물질화(링크·복사·미추적 파일), 외부 경로 면제, 병합 CAS, 충돌, 심볼릭 링크 건너뛰기, 인터페이스 변경 보고, 부모 루트 단위 직렬화를 고정합니다; `tests/agent/tools/code_intel/test_symbol_diff.py`는 심볼 비교기(이름 변경 짝짓기, 그룹 규칙, 생성/삭제, 오류 경로)를 고정합니다.

## 🗺️ 파일 지도

| 경로 | 역할 |
| --- | --- |
| `agent/tools/pub_base/atomic_write.py` | 원자적 쓰기, revision 식별자, 잔여 청소 |
| `agent/tools/file_tools/patch_parser.py` | 다중 파일 patch 파서: 경로, hunk, 상한 |
| `agent/tools/file_tools/line_selector.py` | GJC 줄 선택자 파서: 범위/충돌/raw, Windows 안전 |
| `agent/tools/file_tools/patch_apply.py` | 프리플라이트 시뮬레이션 + 작업별 커밋(CAS, 잠금, 훅) |
| `agent/tools/pub_base/path_lock.py` | 프로세스 내 경로별 잠금 레지스트리 |
| `agent/tools/pub_base/file_lock.py` | `flock` sidecar, `file_write_lock`, `FileBusyError` |
| `agent/tools/pub_base/read_state.py` | 읽기 우선 라이선스 레지스트리, `registry.db`에 영속화 |
| `agent/tools/pub_base/shadow_git.py` | 공유 shadow store + 프로젝트별 ref, 자동 스냅샷, 복원, 이력 읽기 |
| `agent/tools/pub_base/path_utils.py` | `writable_dirs` 범위 조회(`session_writable_dirs`) 및 쓰기 전 `check_writable_dir` |
| `agent/tools/subagent/spawn/validation.py` | `validate_writable_dirs` 부분 집합/중복 허용 게이트 |
| `agent/tools/subagent/spawn/handoff.py` | 실패 실행 폴백 handoff + `build_continuation_task` |
| `agent/tools/subagent/isolation/worktree.py` | 더러운 베이스라인, auto-init과 거부 목록, worktree 수명주기 |
| `agent/tools/subagent/isolation/materialize.py` | 무시·미추적 경로 물질화 |
| `agent/tools/subagent/isolation/tree.py` | 워크스페이스 worktree, 매니페스트, 폐기 |
| `agent/tools/subagent/isolation/merge.py` | 잠금·CAS 검증 병합 |
| `agent/tools/subagent/announce/workspace_merge.py` | 병합 훅 + 완료 회신 속 보고 |
| `agent/tools/code_intel/symbol_diff.py` | 한 파일의 두 리비전 사이 심볼 단위 비교 |
