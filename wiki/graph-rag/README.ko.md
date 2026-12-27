# GraphRAG 경로 쿼리

`multimodal_rag` 스킬의 LightRAG 엔진은 엔티티와 관계를 벡터 유사도로 검색한 뒤
멀티홉 연결을 LLM에 맡깁니다. 이 페이지는 그 검색 위에 추가한 명시적 경로 계층,
함께 적용한 검색 임계값 조정, 그리고 스파스 검색에 대한 조사 결론(변경 전후
실측 수치 포함)을 기록합니다.

## 테넌트별 저장소

`LightRAG`와 `RAGAnything`은 `runtime/session/tenant.py`를 통해 작업 디렉터리를
해결합니다. `default`는 기존 `SRC_DIR/rag/store`를 유지하고, 다른 테넌트는
`SRC_DIR/rag/<tenant>/store`와 테넌트별 `output/` 디렉터리를 사용합니다.
테넌트는 fleet cell의 `SHERRY_TENANT`에서 가져와 `StateKey.TENANT_ID`로 세션에
바인딩되며, 경로를 만들기 전에 검증됩니다. `query`, `folder_index`, `file_index`는
공유 프로세스 호출자를 위해 명시적 `tenant` 인자도 받습니다. CLI `--tenant` 플래그는
없고 스킬 예제는 `asyncio.run(...)`을 직접 호출합니다.

## 빠져 있던 것

`graph_rag`의 LightRAG에는 경로 알고리즘이 없었습니다:
`query_nodes_by_vector`와 관계 검색은 각각 한 번의 벡터 검색(기본
`top_k=40`)만 수행하고 반환합니다. 중간 연결 엔티티가 top-k 밖으로 밀리면
그래프에 체인이 존재해도 "A와 B의 관계는?"을 탐색으로 답할 수 없습니다. 이른바
"멀티홉"은 후보 집합 위에서 LLM이 추론하는 확률적 사건이었습니다.

엔티티 벡터는 순수하게 밀집형(`BGE-M3`, 1024 차원)입니다. 패키지 내 엔진에는
스파스 채널도, BM25 폴백도 없습니다.

## 경로 계층

`skills/builtin/core/multimodal_rag/scripts/graph_rag/path_search.py`는 스킬
계층에 있습니다(LightRAG 쪽에는 `operate.py`의 디스패치 훅만 추가):

- **끝점 해석** — 비용이 낮은 순서로 3단계: 그래프 노드 정확한 이름 → 그래프
  레이블 포함 일치(`Kepler-7 launch pad` → `Kepler-7 Launch Pad`) →
  `compute_mdhash_id(..., prefix="ent-")`를 키로 하는 엔티티 벡터 검색.
- **BFS** — 해석된 끝점 사이의 모든 단순 경로를 최대 `max_depth=3` 홉까지
  열거하고 `(hops, -average edge weight)`로 정렬해 `top_k_paths=10`으로
  자릅니다. 경로 안에서 노드는 반복하지 않습니다. 전역 `max_visit_nodes`
  예산과 계층별 `max_frontier` 상한이 밀집 그래프의 연산량을 제한합니다.
- **Beam 폴백** — BFS가 아무것도 찾지 못할 때만 실행: 양방향 embedding 유도
  beam(`beam_width=5`, `beam_max_hops=5`)이 각 이웃을 "반대쪽 끝점과의 코사인
  유사도 + `0.2 × edge weight`"로 점수화하고 첫 합류 노드에서 멈춥니다. 벡터는
  `SNKVVectorStorage.get_vectors_by_ids`에서 가져옵니다.
- **포매팅** — LLM 프롬프트는 명시적 체인과 각 노드·엣지 설명, 통과한 엣지의
  원본 chunk를 받습니다. 구조화 페이로드(`entities` / `relationships` /
  `chunks` / `references`)는 `path_info` 메타데이터와 함께 일반 검색 데이터에
  병합됩니다.

사용 지점은 두 곳입니다:

- `mode="path"`는 경로 검색만 수행하고 경로가 없으면 `hybrid` 검색으로
  폴백하므로 빈 컨텍스트로 답하지 않습니다.
- 관계형 질문으로 읽히는 `mix` / `hybrid` 쿼리(영·중·일·한 패턴;
  `is_relationship_query`)는 경로 절을 컨텍스트에 자동 병합합니다.

모든 수치는
`config/features/agent_side/graph_rag_path.py::GRAPH_RAG_PATH`에 있습니다.

## 검색 임계값

LightRAG 기본값은 거의 모든 후보를 통과시켰습니다: `TOP_K=40`,
`CHUNK_TOP_K=20`, `COSINE_THRESHOLD=0.2`, 그리고 `MIN_RERANK_SCORE`는 꺼짐.
조정된 기본값은 `TOP_K=20`, `CHUNK_TOP_K=12`, `COSINE_THRESHOLD=0.4`,
`MIN_RERANK_SCORE=0.5`이며, 그래프 규모 상한
`MAX_SOURCE_IDS_PER_ENTITY=50`, `MAX_SOURCE_IDS_PER_RELATION=50`,
`SOURCE_IDS_LIMIT_METHOD=FIFO`, `RELATED_CHUNK_NUMBER=5`도 함께 설정합니다.

이 값들은 vendored 패키지를 임포트하기 **전에** `graph_rag/__init__.py`에서
설정합니다: `QueryParam`과 LightRAG dataclass는 임포트 시 환경 변수를 클래스
기본값으로 읽으므로, 예전 위치(`base.py` 자체의 LightRAG 임포트 이후)에서는
실제로 한 번도 적용되지 않았습니다.

## FTS5 엔티티 하이브리드 검색

`entities_vdb`에 선택적 SQLite FTS5 섀도 인덱스
(`graph_rag/fts_shadow_index.py`)를 추가했습니다. `_strip_bom`, 함수명,
파일명 같은 짧은 식별자는 정확 일치 문제이므로 FTS5 키워드 검색을 기존 벡터
코사인 점수와 병합합니다. `relationships_vdb`와 `chunks_vdb`는 의도적으로
순수 벡터로 두었습니다(산문에는 의미적 유사성이 적합).

인덱스는 `entity_name`, `content`, `keywords`를 두 FTS5 테이블
(`unicode61`은 ASCII 식별자, `trigram`은 CJK/부분 문자열)에 미러링하고
`SNKVVectorStorage.upsert()` / `delete()` 안에서 동기화합니다. 검색은
`GRAPH_RAG_PATH["fts_hybrid_enabled"]`로 켭니다(기본 `false`). 가중치는
`fts_hybrid_weight=0.4`, `fts_hybrid_vec_weight=0.6`입니다. FTS 결과가 없으면
원래 벡터 순서로 되돌아갑니다. 병합 결과는 하위 `_get_node_data`가 읽는
벡터 측 메타데이터(`entity_name`, `content`, `source_id`)를 유지합니다.

함께 정리한 사항:

- `QueryParam.mode`에서 `bypass`를 제거했고(알 수 없는 mode는 런타임에 거부),
  `lightrag.py`의 관련 분기 also 제거했습니다.
- 기존 `vendored_lightrag/`, `vendored_raganything/`를 `graph_rag/`로 합쳤습니다.
  LightRAG는 패키지 루트(기본 클래스 `lightrag_base.py`, Sherry 어댑터
  `sherry_adapter.py`), RAG-Anything는 `raganything/`에 있습니다. 짧은
  import 이름 `lightrag` / `raganything`는 `sys.modules` 별칭을 통해
  패키지 내부 복사본을 그대로 가리킵니다.

## 스파스 검색: 구현하지 않은 이유

계획의 스파스 경로는 embedding 계층에서 막힙니다.
`models/embed_model/text/core.py::CustomEmbedding`은 밀집 벡터 하나만
반환합니다 — 로컬은 llama.cpp `create_embedding`, 원격은 OpenAI 호환
`/embeddings` 엔드포인트입니다. `SNKVVectorStorage`는 단일 HNSW 코사인
인덱스만 두고, `EmbeddingFunc`도 `ndarray` 하나를 반환합니다. BGE-M3의 네이티브
스파스 출력에는 `FlagEmbedding`(PyTorch와 수백 MiB) 또는 스파스 지원
엔드포인트가 필요하고 둘 다 데스크톱 배포에 부적합합니다. 희귀 ID/버전
문자열 검색은 위의 FTS5 섀도 인덱스로 처리됩니다. 네이티브 이중 스파스
인덱스는 여전히 범위 밖입니다.

로컬/원격 선택은 생성 시점의 Strategy입니다: `build_embed_model`이
`_LocalEmbeddingBackend` 또는 `_RemoteEmbeddingBackend`를 주입하고, 파사드는
위임만 합니다(2026-11-09 감사 M2). 리랭커도 같은 형태입니다
(`models/reranker_model`의 `_LocalGgufBackend` / `_CloudBackend`, 감사 H5).

## 선택적 embedding과 저하

`build_embed_model`은 엄격한 동작을 유지합니다. `try_build_embed_model()`은 이를 감싸 원격 설정 누락이나 백엔드 부재 시 `None`을 반환하고 이유를 `last_embed_error()`에 기록합니다. 저하 방식은 소비자가 결정합니다: RAG 어댑터는 저장소를 열기 전에 `EmbeddingUnavailableError`로 즉시 실패하고, context-engine 메시지/메모리 색인은 시맨틱 경로를 건너뛰면서 FTS 검색을 유지합니다. RAG eval은 `AnswerRelevancy` / `ContextPrecision`을 제외하고 `embedding_available`과 `skipped_metrics`를 보고합니다. 설정이 확실한 호출자는 기존 엄격 팩토리를 그대로 사용합니다.

검증: `tests/models/test_embed_model.py`, `tests/models/test_embed_degradation.py`, `evals/graph_rag/metric_policy.py`.

## 선택적 검색·출처 강화

모든 GraphRAG 강화 기능은 `config/features/agent_side/graph_rag_path.py`의
`GRAPH_RAG_PATH`를 통해 **옵트인**입니다. 각 스위치는 기본적으로 기존 동작을 유지하므로,
명시적으로 켜지 않으면 인덱싱과 쿼리는 변하지 않습니다.

| 설정 키 | 기본값 | 활성화 시 효과 |
| :------ | :----- | :------------- |
| `path_score_threshold` / `flow_weight_alpha` / `flow_weight_beta` | `0.0` / `0.8` / `0.0` | G1: 경로 절대 가지치기 및 1/degree 흐름 가중치 점수(기본은 최단 경로 순위 유지). |
| `candidate_multiplier` | `1.0` | F1: rerank 전 `top_k × multiplier`건을 과다 인출 후 `chunk_top_k`로 절단. |
| `retrieval_granularity` | `"chunk"` | G3: `"auto"`은 엔티티 요약을 우선하고 없으면 chunk로 폴백. |
| `entity_type_normalization` | `False` | G5: 엔티티 타입을 canonical 이름으로 정규화(`company`/`person`/`product`/`location`). FTS와 벡터는 이 필드를 읽지 않음. |
| `relation_temporal_filter` | `False` | Phase 3: history 외 쿼리에서 `invalid_at`있는 엣지를 숨김. |
| `episode_provenance` / `entity_resolution` | `False` | Episode 노드 + `MENTIONED_IN` 엣지, 그리고 3단계(정확/퍼지/LLM) 엔티티 중복 제거. |
| `rag_retrieval_provenance` | `False` | F4: 검색 출처 id가 담긴 `rag_retrieval` trajectory 이벤트 발행. |

항상 켜져 있으나 무영향인 추가 사항: `relation_type`은 추출 시 `RELATION_SCHEMA`로 분류되지만
`keywords`는 그대로 유지(FTS/벡터 검색 무영향), chunk sidecar는
`page_numbers`/`captions`/`summary_keyphrases`를 담을 수 있고,
`validate_embedding_vector()`은 HNSW 저장 전 비유한·제로·차원 불일치 벡터를 거부합니다.
doc-status 저장소는 `integrity_digest()`와 보존 기간 `expires_at`/`get_expired_docs()`를 제공하며,
`transitive.py`와 `temporal.py`는 옵트인 호출자를 위해 스키마 기반 전이 확장과
비시간(bitemporal) 헬퍼를 노출합니다. 커버리지: `tests/skills/builtin/core/multimodal_rag/test_rag_enhancements.py`.

## 실측 효과

`evals/graph_rag/multihop_bench.py`는 비슷한 이름의 방해 엔티티가 섞인 20개
문서 코퍼스(102개 노드 / 106개 엣지)를 색인하고 6개 질문을 평가합니다: 최단
체인이 2-5홉인 관계 질문 4개와 단일 홉 대조 질문 2개입니다. 두 실행은 **같은**
인덱스를 쿼리합니다.

| 지표(멀티홉 질문)   | 변경 전 `mix` | 변경 후 `mix` | 변경 후 `mode="path"` |
| :------------------ | :------------ | :------------ | :-------------------- |
| 컨텍스트 연결 검색  | 1.000         | 1.000         | 1.000                 |
| 답변 연결 검색      | 0.875         | 1.000         | 1.000                 |
| 모든 연결 포함 답변 | 0.750         | 1.000         | 1.000                 |
| 컨텍스트 총 문자 수 | 155,720       | 87,351        | 23,834                |
| 단일 홉 대조 정확도 | 1.000         | 1.000         | 1.000                 |

컨텍스트 크기는 `mix`에서 `44%`, `mode="path"`에서 `85%` 줄었고 답변 연결
검색은 `0.875`에서 `1.000`으로 올랐습니다. 같은 그래프에서 경로 지연은 쿼리당
`2-13 ms`(BFS `2-5 ms`, beam `11-13 ms`)로 BFS `500 ms`, beam `2 s` 목표를
크게 밑돕니다. beam은 3홉 BFS가 찾지 못한 4·5홉 체인을 찾았기에 폴백으로
기본 활성화되어 있습니다.

단일 홉 RAGAS 스위트(`evals/results/graph_rag/20261019_233415`)는
faithfulness, context recall, context precision을 `1.000`으로 유지했습니다.
answer relevancy는 `0.916`였고 변경 전 두 번의 실행은 `0.963`과 `0.934`——
실행 간 변동 범위 안이며 정확성 지표는 그대로입니다.

결론: 변경 전 파이프라인보다 우수하므로 GraphRAG 계획 문서 두 개를 삭제했습니다.

## 테스트

```bash
uv run --no-sync pytest tests/skills/builtin/core/multimodal_rag/test_path_search.py \
  tests/skills/builtin/core/multimodal_rag/test_path_query_integration.py \
  tests/skills/builtin/core/multimodal_rag/test_fts_hybrid.py -q
uv run --no-sync python evals/graph_rag/multihop_bench.py --modes mix,path
uv run --group evals python evals/evals.py graph_rag
```

단위 테스트는 홉 보장, 사이클 방지, 경로 상한, 레이블·벡터 끝점 해석, beam
폴백을 고정합니다. 통합 테스트는 실제 SNKV 저장소에서 LLM 호출 없이
`mode="path"`와 `mix` 자동 병합을 실행합니다. RAGAS 스위트는 단일 홉 답변
품질의 회귀 게이트입니다.
