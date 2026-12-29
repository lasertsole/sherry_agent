# 🧠 LLM Wiki 그래프 계층

[**English**](README.md) · [中文](README.zh.md) · **한국어** · [日本語](README.ja.md)

> `llm_wiki` 스킬의 설계 문서: 명시적 그래프, 멀티모달 ingest, 그래프 알고리즘
> 쿼리가 markdown 지식 베이스를 바꾸지 않고 어떻게 공존하는지.

정보 출처: `skills/builtin/llm_wiki/scripts/{core,ingest,search,graph,graph_query,maintenance,entities,contradictions,export}.py`,
`skills/builtin/llm_wiki/SKILL.md`,
`config/features/infra_side/skills_tooling.py`.

## markdown이 유일한 정보 출처

wiki는 상호 링크된 markdown 파일 집합 그대로입니다. 그래프는 **파생**됩니다:
`scripts/graph.py`가 `wikis/llm-wiki/.wiki_graph.db`(버려도 되고 markdown에서
재구축)에 `wiki_nodes`, `wiki_edges`, `wiki_graph_meta`, 선택적 의미 검색을 위한
`wiki_node_vectors` 네 테이블을 씁니다.
기본 루트는 `APP_HOME/wikis/llm-wiki/`입니다. 경로 helper는 선택적 `tenant`를 받아
`default`는 기존 루트를 유지하고, 다른 테넌트는 `APP_HOME/wikis/llm-wiki/<tenant>/`로
해결되며 읽기/쓰기 전에 검증됩니다. `init_wiki()`가 이전
`src/data/wiki/` 내용을 이관하고 스캔은 `.codewiki-state.json`이 있는 code_wiki
트리를 제외합니다. `scripts/maintenance.py`는 결정적 색인 재구축, 로그 로테이션,
완전성·오래된 페이지 검사를 제공합니다.
`save_source`, `search_wiki`, `init_wiki`, `lint_wiki`는 위치 인자 호환성을 유지하며(L1)
끝에 선택적 `tenant` 인자만 추가되었습니다. 그래프는 추가 계층입니다.

| 간선 출처 | `edge_type` | confidence |
|-----------|-------------|------------|
| `[[Wikilink]]` | `wikilink` | `EXTRACTED` |
| `[[Target|INFERRED]]` | `wikilink` | `INFERRED` |
| `[inline link](...)` | `inline_link` | `EXTRACTED` |
| `` `code span` `` 언급 | `mention` | `EXTRACTED` |
| frontmatter `extracted_relations` | 해당 관계의 `type` | 해당 관계의 `confidence` |

`build_wiki_graph(force=False)`는 파일 `mtime` 기준으로 증분합니다: 변경되지 않은
파일은 건너뛰고, 변경된 파일의 간선은 교체하며, 삭제된 파일은 노드와 인접한 모든
간선을 제거합니다. `|EXTRACTED`는 명시할 수 있고 접미사는 선택입니다(일반
wikilink는 EXTRACTED). 선택적 `extracted_entities`는 노드를 추가하고
`extracted_relations`는 타입이 있는 간선을 추가합니다.

## 멀티모달 ingest

`scripts/ingest.py::save_binary_source(content_bytes, content_type, ...)`는
`save_source`(텍스트 전용, 그대로) 옆의 추가 바이너리 경로입니다:

| `content_type` | 추출기 | `raw/` 범주 |
|----------------|--------|-------------|
| `pdf` | pypdf → pdftotext → mineru | `papers` |
| `image` / `png` / `jpg` | `image_to_text`(`itt`) | `assets` |
| `audio` / `mp3` / `wav` | `speech_to_text`(`stt`) | `transcripts` |
| `video` / `mp4` / `mov` | `video_text_to_text`(`vtt`) | `transcripts` |
| `docx` | 표준 라이브러리 ZIP + `word/document.xml` | `articles` |
| `xlsx` | 표준 라이브러리 ZIP + sharedStrings/sheet XML | `articles` |
| `md` / `txt` | 디코드 | `articles` |

auxiliary-LLM 의미 추출이 entities/relations를 뽑고(fail-open——provider 실패 시
빈 목록), 추가 frontmatter가 붙은 markdown 소스를 쓴 뒤 그래프를 갱신합니다.
`pypdf` / `python-docx` / `openpyxl`이 없어도 호출은 실패하지 않습니다: 표준
라이브러리 리더와 pdftotext/mineru 체인이 대신 퇴화합니다(L5).

`save_source`와 `save_binary_source`는 모두 의미 추출 전에 SHA-256로 중복을
검사하고, `auto_maintain=True`로 `log.md` 추가, `index.md` 재구축, 로그 로테이션을
fail-open 방식으로 수행합니다. `save_search_result(url, content, query=...)`는
웹 결과를 `source_url`, `research_query`, `source_type: web_search`
frontmatter가 붙은 일반 소스로 저장한 뒤 같은 ingest 유지 경로를 따릅니다.

## 그래프 쿼리

`scripts/graph_query.py`가 읽기 쪽을 노출합니다:

| 함수 | 반환 |
|------|------|
| `path(a, b, max_depth=5)` | 최단 무방향 경로 + 각 홉의 간선 유형/confidence |
| `god_nodes(limit=10, relevance_weighted=False)` | 차수 순 노드; 선택적 confidence 가중 정렬 |
| `explain(name, relevance=False)` | 이웃, 방향, 간선 유형, confidence, 출처 파일 |
| `communities()` | networkx Louvain 클러스터; networkx가 없으면 연결 요소 |
| `relevance_score(a, b)` | 직접 링크, 출처 겹침, Adamic-Adar, 유형 친화도 |
| `query_graph(question, sources_only=False, semantic=False)` | 토큰 검색 + 선택적 source-only 및 벡터 검색 |

`search_wiki(keyword)`는 여전히 grep 경로이며 리터럴 문자열에 적합합니다. 관계를
묻는 질문에는 `query_graph`를 권장합니다. 토큰화는 의존성이 없고(jieba 불필요),
wiki 그래프는 code_intel / graph_rag와 의도적으로 합치지 않습니다——각 그래프는
자기 저장소와 쿼리 언어에 최적화되어 있습니다.

## 검색, lint, CLI

`search_wiki(keyword, *, type=None, tag=None, confidence=None, limit=20)`는 grep
경로를 유지하지만 그래프 DB가 있으면 차수로 검색 결과를 정렬하고 이웃을 제공합니다.
`relevance_score` 가중치는 `SKILLS_TOOLING["llm_wiki_relevance_weights"]`에 있으며
기본 정렬은 그대로입니다. `query_graph(..., sources_only=True)`는 source 노드만
남기고, `semantic=True`는 `wiki_node_vectors`에서 검색해 RRF로 토큰 결과와
병합합니다. 둘 다 opt-in이며 embed를 쓸 수 없으면 fail-open합니다.
`python -m skills.builtin.llm_wiki`는 `init`, `ingest`, `search`, `lint`,
`graph`, `index`, `log`, `contradictions detect`, `export`를 제공합니다. `lint_wiki(format="text"|"markdown")`는
심각도별로 보고서를 렌더링하고 `scripts/checks/check_llm_wiki.py`는 advisory CI
관문으로 실행되며 `--strict`는 High 결과가 있으면 실패합니다.

## lint 그래프 지표

`lint_wiki()`는 기존 보고서를 유지하고 `graph` 블록을 덧붙입니다: 연결성
(`components`, `largest_component`, `isolated_nodes`), `EXTRACTED` / `INFERRED`
비율, `low_confidence_pages`(추론 간선이 `wiki_lint_low_confidence_ratio` 이상인
페이지), `god_nodes` 상위 10. 그래프 절은 fail-open이라 구축 실패 시
`available: false`를 보고하고 기존 10개 검사를 깨지 않습니다(L7). lint는 또한
inline link, tag taxonomy, crossref(`crossref_issues`), raw 출처
provenance(`provenance_issues`)를 검사하면서 기존 보고서 형태는 유지합니다.
Mermaid 구문은 `scripts/checks/check_mermaid.py`가 `mermaid.parse()`로 따로
검사합니다(브라우저 불필요). `--strict`는 구문 오류 시 실패합니다.

## 네임스페이스, stub, 게시

모든 CLI 하위 명령은 `--tenant`와 함께 `--name <wiki>`를 받습니다. 네임스페이스는
`APP_HOME/wikis/llm-wiki-<wiki>/`(또는 `<override>/llm-wiki-<wiki>/`)로 해석되어
페이지·그래프 DB·로그가 격리되며 기본 루트는 그대로입니다. 프로그램에서는
`set_wiki_namespace()` / `reset_wiki_namespace()`를 사용할 수 있습니다.

바이너리 ingest는 `extracted_entities`에서 멱등한 `entities/` 페이지를 생성합니다
(L11). `entity_type`과 인용된 `summary`가 담긴 frontmatter, 추출 필드에서
`_one_line()`이 만든 `## Summary` / `## Evidence` 절, 출처 역링크, "확인 필요"
표시가 포함됩니다. 요약이나 근거가 없으면 대체 문구는 결정론적이며 모델을
호출하지 않습니다. 기존 페이지는 덮어쓰지 않습니다.
`enrich_entity_pages()`(CLI `enrich --max-pages N`)는 자동 생성된 페이지만
auxiliary LLM으로 확장하고 수동 수정 페이지는 건너뛰며, 모델 실패 시
fail-open입니다. `detect_contradictions()`는 `topic` frontmatter(없으면 디렉터리)
로 페이지를 묶고 auxiliary LLM에 직접적인 모순만 판정하게 한 뒤 대칭적인
`contradictions` / `contradiction_notes` frontmatter를 멱등하게 기록합니다.
`dry_run=True`는 보고서만 생성합니다.

`export_wiki(target, mode="github"|"repo", clean=False, include_raw=False)`는
원본 wiki 밖에 결정론적 스냅샷을 씁니다. GitHub 모드는 `Home.md`와 평탄화된
페이지 이름을 만들고, repo 모드는 경로를 유지하면서
`scripts/sync_wiki.py::discover_chapters`가 게시할 수 있는 `README.md` 챕터
항목을 추가합니다. 내부 링크는 내보낸 페이지 이름으로 다시 쓰여집니다.

## 성능 저하 경계

`skills.builtin.llm_wiki.scripts`는 각 모듈을 독립적으로 불러옵니다. 깨진 모듈은
성능이 저하된 stub가 되며 전체 가져오기가 실패하지 않습니다. 선택적 의존성인
`numpy`, `yaml`, `atomic_write_text`에는 로컬 대체 수단이 있어 벡터 검색은 꺼지고,
frontmatter는 JSON을 사용하며, 쓰기는 `Path.write_text`로 전환됩니다.
`ingest`, `entities`, `enrich`, `graph`, `graph_query`, `search`, `maintenance`,
`export`, `contradictions`는 잘못된 파일이나 페이지 하나 때문에 배치 전체를 멈추지
않습니다. CLI는 잘못된 네임스페이스나 명령 실패 시 `success: false`가 포함된
구조화 JSON을 반환합니다. 모든 계층은 저장소 공용 Loguru 로거
(`from loguru import logger`)로 기록합니다. 진입·개수·성공 요약은 `debug`,
복구 가능한 건너뛰기·저하는 `warning`, 설정 또는 CLI의 치명적 실패는 `error`입니다.

## 테스트

| 범위 | 테스트 |
|------|--------|
| 그래프 구축, confidence 태그, 증분 재구축 | `tests/skills/builtin/llm_wiki/test_graph_build.py` |
| path, god nodes, explain, communities, 자연어 쿼리 | `tests/skills/builtin/llm_wiki/test_graph_query.py` |
| 바이너리 ingest와 office 리더 | `tests/skills/builtin/llm_wiki/test_binary_ingest.py` |
| lint 그래프 지표 | `tests/skills/builtin/llm_wiki/test_lint_graph.py` |
| 그래프 인식 검색과 CLI | `tests/skills/builtin/llm_wiki/test_search.py`, `tests/skills/builtin/llm_wiki/test_cli.py` |
| relevance, source-only, 의미 검색 | `tests/skills/builtin/llm_wiki/test_graph_query.py`, `tests/skills/builtin/llm_wiki/test_embedding_recall.py` |
| advisory lint 관문 | `tests/scripts/test_check_llm_wiki.py` |
| 네임스페이스와 엔티티 stub | `tests/skills/builtin/llm_wiki/test_namespace_stubs.py` |
| 모순 감지 | `tests/skills/builtin/llm_wiki/test_contradictions.py` |
| wiki 게시 | `tests/skills/builtin/llm_wiki/test_export.py` |
| 계층별 성능 저하 | `tests/skills/builtin/llm_wiki/test_degradation.py` |
