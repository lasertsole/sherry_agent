# Code Wiki Export Layer

**English** · [中文](README.zh.md) · [한국어](README.ko.md) · [日本語](README.ja.md)

> `code_wiki` 스킬의 설계 문서: code_intel SQLite 인덱스가 LLM 호출 없이
> 안정적인 markdown wiki로 변환되는 방식.

정보 출처: `skills/builtin/code_wiki/scripts/core.py`,
`skills/builtin/code_wiki/scripts/__main__.py`,
`skills/builtin/code_wiki/SKILL.md`.

## Deterministic export

`export_wiki_from_index()`는 인덱싱된 심볼과 엣지로부터 README, 아키텍처,
모듈 페이지, 다이어그램, `index.md`, `log.md`, `SCHEMA.md`,
`.codewiki-state.json`을 생성합니다.

| CLI flag | API kwarg | Effect |
| --- | --- | --- |
| `--target` | `output_root` | 인덱싱 대상 저장소 밖의 출력 루트를 명시 |
| `--clean` | `clean` | 새로운 내보내기에 없는 모듈 페이지 제거 |
| `--link-style` | `link_style` | `markdown` 상대 링크 또는 기존 `wikilink` |
| `--chapter-mode` | `chapter_mode` | 평면 페이지 대신 `modules/<name>/README.md` 생성 |
| `--incremental` | `incremental` | sources가 변경된 모듈만 다시 생성 |
| `--allow-repo-target` | `allow_repo_target` | 인덱싱 대상 저장소 내부 쓰기 허용 |

```bash
python -m skills.builtin.code_wiki --repo-root . --target wiki/demo \
  --link-style markdown --chapter-mode --clean --incremental
```

## Module page readability

모듈 페이지에는 `## Overview`, `## Typical Flow`, `## Design Notes`가 포함됩니다.
`_module_kind_summary()`와 `_module_call_chains()`가 심볼 종류, 모듈 간 진출/진입
엣지, 기록된 호출 엣지로부터 이를 결정론적으로 생성합니다.
`export_wiki_from_index()`는 결정론성을 유지합니다: 모듈 내부 호출 엣지가 없으면
흐름을 만들어내지 않고 그 사실을 명시하며, `index_truncated`는 샘플링 주의를
추가합니다. 허브와 호출 경로는 별도의 전체 인덱스 뷰
(`_NARRATIVE_SYMBOL_CAP`)를 사용하므로 내보내기 심볼 상한에 제한되지 않으며,
페이지에 `Graph source`로 그 출처를 명시합니다.

## Link styles and chapter mode

기본 `markdown` 스타일은 상대 링크를 만들고, `wikilink`는 기존 `[[page]]` 형태를
유지합니다. 챕터 모드는 `modules/<name>/README.md`를 생성하므로
`scripts/sync_wiki.py::discover_chapters`가 내보내기를 바로 읽을 수 있습니다.

## Verification gates

| Gate | Advisory command | Strict behaviour |
| --- | --- | --- |
| `check_wiki_verify.py` | `python scripts/checks/check_wiki_verify.py wiki` | 누락된 소스, 알 수 없는 Mermaid 심볼, 불균형 펜스, wikilink 잔존 시 실패 |
| `check_wiki_staleness.py` | `python scripts/checks/check_wiki_staleness.py wiki` | `git diff`가 내보낸 소스의 변경을 표시하면 실패 |
| `check_mermaid.py` | `python scripts/checks/check_mermaid.py` | Mermaid 구문 오류 시 실패 |

## Incremental and staleness

`--incremental`은 이전 `source_sha`를 읽고 `git diff --name-only`로 변경 경로를
계산한 뒤 `sources`가 해당 집합과 겹치는 모듈 페이지만 다시 씁니다.
시작 페이지, 다이어그램, `.codewiki-state.json`은 항상 다시 생성됩니다.
git 기록이 없으면 전체 재생성으로 대체됩니다.

## LLM prose contract

`SKILL.md`의 Step 0.5는 Purpose, Entry points, Mechanism, Pitfalls, Related 순서로
작성하고, 비결정적 주장마다 `source:file:line`을 붙이며, 페이지를 200줄 이하로
유지하고, 완료 보고 전에 두 검증 게이트를 실행하도록 요구합니다.

## 성능 저하 경계

`export_wiki_from_index`는 중단하지 않고 단계적으로 성능을 낮춥니다. 인덱스를 읽을 수
없으면 `fallback: true`와 `index_unreadable`을 반환하고, 잘못된 내보내기 한도에는
안전한 기본값을 사용하며, `_clean_stale_modules`는 삭제 실패 하나를 기록한 뒤
나머지를 계속 처리합니다. 모듈 페이지 하나가 실패하면 해당 페이지만 건너뛰고 나머지는
계속 씁니다. 다이어그램이나 진입 페이지 생성에 실패하면 자리표시자를 출력합니다.
보조 페이지(`index.md`, `log.md`, `SCHEMA.md`)와 `.codewiki-state.json`의 실패는
`errors`에 기록되고 보고서는 `degraded: true`를 설정합니다. CLI는 구조화된 JSON을
유지하고 텍스트 모드에서는 치명적이지 않은 오류 수를 출력합니다. 모든 계층은 저장소
공용 Loguru 로거(`from loguru import logger`)로 기록합니다. 진입·개수·성공 요약은
`debug`, 복구 가능한 건너뛰기·저하는 `warning`, 설정 또는 CLI의 치명적 실패는 `error`입니다.
