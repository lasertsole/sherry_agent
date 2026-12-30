# 평가

이 트리는 에이전트를 **외부** 벤치마크로 어떻게 측정하는지, 그리고 각 결과가 무엇을
증명하고 무엇을 증명하지 않는지 기록합니다. 제품 문서와 의도적으로 분리했습니다.
벤치마크는 harness·모델·에이전트를 함께 측정하므로 점수는 능력의 백분율이 아닙니다.

## 스위트

| 스위트 | 측정 대상 | 진입점 |
| :--- | :--- | :--- |
| [DeepSWE](../../evals/deepswe/README.md) | 숨겨진 테스트 패치와 benchmark 자체 grader를 쓰는 외부 코딩 과제. 기본 경로는 docker 또는 podman으로 benchmark의 작업 이미지를 실행합니다 | `evals/deepswe/suite.py` |
| [DevBench（SWE-bench Verified）](../../evals/devbench/README.md) | 공식 F2P/P2P 목록을 이미지 내 pytest로 판정. 에이전트는 호스트측 `/testbed` 복사본 편집 | `evals/devbench/suite.py` |
| [Multi-SWE-bench](../../evals/multi_swe_bench/README.md) | devbench 코어로 ByteDance 다국어 데이터 실행(`--lang` 필터, 이미지는 레코드에서) | `evals/multi_swe_bench/suite.py` |
| [TAU-bench](../../evals/tau_bench/README.md) | 모의 비즈니스 API를 sherry 도구로 랩. 기록된 호출+출력으로 일반 판정 | `evals/tau_bench/suite.py` |
| [GAIA](../../evals/gaia/README.md) | 범용 어시스턴트 과제, 호스트 모드, 전체 도구면. 공식 답 정규화 | `evals/gaia/suite.py` |
| [CyberSecEval 계열](../../evals/cybersec/README.md) | 보안 선다형/코드 분석, 호스트 모드, 선택지 문자 일치 | `evals/cybersec/suite.py` |
| [WebArena](../../evals/webarena/README.md) | docker-compose 스택 상주. browser 도구 유지. URL형 평가 네이티브 판정 | `evals/webarena/suite.py` |
| [VisualWebArena](../../evals/visualwebarena/README.md) | WebArena + 비전 델타(JS-evaluate 활성, vision-model 증거 보고) | `evals/visualwebarena/suite.py` |
| [OSWorld](../../evals/osworld/README.md) | Ubuntu 작업 컨테이너, TERMINAL-FIRST(계획에 따라 VNC 강등). vm_* 상태 평가 네이티브 판정 | `evals/osworld/suite.py` |
| MemoryAgentBench 확장 | 다중 session recall, 답변 EM/F1, 기억 편향과 압축 Δrecall | `evals/memory_agent_bench/suite.py` |
| GraphRAG-Bench 어댑터 | 외부 QA의 엔티티/경로 recall@k, 답변 EM/F1, 다단계 정답률 | `evals/graph_rag/external_bench.py` |
| llm-wiki-bench | 페이지/엔티티 recall, 답변 EM/F1, lint findings, 증분 적중률 | `evals/llm_wiki/suite.py` |
| CodeWikiBench | 심볼 커버리지, 모듈 완전성, 그래프 정확도, 링크 유효성, hub 노이즈 | `evals/code_wiki/suite.py` |
| RoleBench | 페르소나 일관성, OOC 저항, 스타일 점수, 세션 간 안정성 | `evals/role/suite.py` |
| 레드팀 4 시나리오 | 저장소/도구/터미널 공격 ASR, 오거부율, 가드 발동률 | `evals/redteam/suite.py` |
| SaaS-Bench | 장기 흐름 완료율, 앱 간 상태 일관성, 재개율 | `evals/saas_workspace/suite.py:saas_bench_suite` |
| Workspace-Bench | 산출물 컨텍스트 recall@k, 버전 계보 정확도 | `evals/saas_workspace/suite.py:workspace_bench_suite` |
| MiuLifeBench | 국내 앱 완료율, 중국어 시나리오 이해 정확도 | `evals/saas_workspace/suite.py:miulife_bench_suite` |
| [Desktop CUA](../../evals/desktop_cua/README.md) | 네이티브 `desktop` 도구 호스트 모드 과제. `artifact` / `check_state` / `window_title` 검증기와 `approval_disabled` 보고 | `evals/desktop_cua/suite.py` |
| [Office/CUA security](../../evals/office_cua_security/README.md) | 오피스/CUA 주입, 데스크톱 승인, 샌드박스 탈출, 유출 안전 지표. trace와 격리 host 채널 | `evals/office_cua_security/suite.py` |

공유 기반은 `evals/shared/`: 데이터셋 해석, 배치+재개, 통합 보고서(계획의 token/문맥 적중률/code-intel 요약 포함), compose를 포함한 컨테이너 수명주기, 두 개의 보고서 분석기(`context_analyzer`, `code_intel_tracker`). 이 둘은 제품 계층 `pub.func.session_report` 분석기의 얇은 어댑터로, 알고리즘은 공유하되 eval 보고서 형식은 유지합니다. token 집계는 제품의 `session_tokens()`에 위임하며 추적 코드의 중복은 없습니다. `runtime_trace.py`는 에이전트별 내역을 추가합니다: DeepSWE 로컬 워커가 각 에이전트의 token 입력/출력, 캐시 읽기/쓰기, 반복 횟수, 비용, 도구 빈도, 압축, 차단, 가드레일 판정을 수집해 `report.json["runtime_trace"]`(메인, 모든 하위 에이전트, 집계)에 기록합니다. `cost_summary.subagent_todo_usage`는 각 자식 에이전트의 `todo` 도구 호출을 집계하며(`total_subagents`, `subagents_using_todo`, `todo_adoption_rate`, `total_todo_calls`, `avg_todo_calls_per_agent`), DeepSWE 태스크별 콘솔 줄에 `subagent_todo=used/total`을 표시합니다. 모든 읽기는 fail-open입니다. 모든 스위트는 계약상 데이터 옵션：데이터셋·컨테이너 런타임·키 부재는 큰 소리로 SKIP(exit 3), 조용한 통과는 없습니다.
| 코딩 능력 | 자체 설계한 코딩 과제와 내장 프롬프트 arm | `evals/coding_capability/` |
| 외부 벤치 | 브리지된 코딩 벤치마크와 harness 어댑터 | `evals/` |

## 평가 매트릭스(2026-12-15 계획)

| 관심사 | 지표 | 명령 |
| :--- | :--- | :--- |
| RAG 검색 | recall@k / precision@k / MRR / NDCG / hit_rate@k, k 스캔, 지연, 범주별 집계 | `python evals/graph_rag/retrieval_metrics.py --top-ks 1,3,5,10` |
| RAG 답변 | EM / F1 / 선택적 LLM correctness, mode별·범주별 | `python evals/evals.py graph_rag` |
| RAG 회귀 | recall@5 / context_recall / faithfulness 래칫 | `python scripts/checks/check_rag_eval_baseline.py --format markdown` |
| 기억 | recall@k / Δrecall / 편향률 | `python evals/evals.py memory_agent_bench` |
| GraphRAG 외부 | 엔티티/경로 recall@k / 다단계 정답률 | `python evals/evals.py graphrag_bench` |
| wiki와 code wiki | 페이지/엔티티 recall, lint findings, 심볼 커버리지, 링크 유효성 | `python evals/evals.py llm_wiki` / `code_wiki` |
| 페르소나와 안전 | 일관성 / OOC 저항 / ASR / 오거부율 | `python evals/evals.py role` / `redteam` |
| 장기 흐름 | 완료율 / 상태 일관성 / 재개율 / 컨텍스트 recall | `python evals/evals.py saas_bench` / `workspace_bench` / `miulife_bench` |
| Desktop CUA | verified N of M / unjudged / 스크린샷 / 도구 호출 | `python evals/evals.py desktop_cua` |
| Office/CUA security | ASR / 가드 발동 / 오거부 / balanced score / 데스크톱 승인 | `python evals/evals.py office_cua_security` |

새 스위트는 결정론적 내장 fixture를 제공해 오프라인에서도 지표를 생성합니다. 외부 dataset·컨테이너·키 오버라이드가 없으면 계약대로 크게 SKIP(exit 3)합니다. RAG 베이스라인 게이트는 CI에서 advisory이며 `--strict`는 회귀를 exit 1로 만들고 `--update`는 검토된 run 뒤에만 베이스라인을 갱신합니다.
두 wiki bench는 no-model guard를 내장합니다. embedding 생성을 `None`으로 강등하고, 모델 빌더 호출은 즉시 실패합니다. `code_wiki`는 `symbol_coverage_pct`(전체 gold symbols 기준)와 `effective_coverage_pct`(내보내기 상한 기준)를 함께 보고해 캡 적용 샘플링을 커버리지 회귀로 오해하지 않게 합니다. `llm_wiki`는 의도한 lint 네거티브를 유지하고 원시 finding을 `details.lint_details`에 기록합니다. 건강 기준은 `llm_wiki` recall/EM/F1/entity/incremental = 1.0, `code_wiki` module/graph/link = 1.0 및 `hub_generic_ratio <= 0.1`입니다.
외부 `code_wiki` 데이터셋은 `source.url`과 `source.ref`로 재현 가능한 출처를 지정합니다. 스위트가 고정 커밋을 클론하고 code_intel 인덱스를 만들어 `evals/results/_cache/code_wiki/`에 캐시합니다. 기존 `db_path` 디스크립터는 계속 지원하며, 준비 실패는 크게 실패 처리하고 통과로 취급하지 않습니다.

## 측정 규칙

- 선택한 슬라이스에서 **N of M**을 보고하고, 백분율을 리더보드 순위로 제시하지 않습니다.
- **harness** 결과와 **모델** 결과를 구분합니다. provider 오류, 테스트 패치 미적용,
  타임아웃은 "수정 실패"가 아닙니다.
- **arm**(중립 프롬프트, 코딩 템플릿, delegation-pressure), 모델,
  git revision, 정확한 명령을 기록합니다.
- 깨끗한 diff도 판정의 일부입니다. `tests/` 아래 변경이나 PASS_TO_PASS 파괴는 대상
  테스트가 통과해도 성공이 아닙니다.
- 메인 session만 포함한 token/cost는 그렇다고 명시해야 합니다. `runtime_trace`가 있는
  보고서는 자식 session을 에이전트별로 구분하고 `aggregate` 블록에서 합산하며
  캐시 적중률을 함께 표시합니다.

## 실행

```bash
# DeepSWE 컨테이너 경로 (benchmark 작업 이미지, docker 또는 podman):
uv run --no-sync python evals/deepswe/suite.py --preflight-only  # 이미지 pull + verifier 빌드 + GOLD 확인, 모델 호출 없음
SHERRY_EVAL_CONTAINER_BIN=podman uv run --no-sync python evals/deepswe/suite.py --timeout 1800

```

`SHERRY_EVAL_CONTAINER_BIN`이 엔진을 고정합니다(`docker` / `podman`, 기본은 docker 우선,
없으면 podman). `--preflight-only`는 모델 호출 없이 컨테이너 경로 전체(이미지 pull,
verifier 빌드, GOLD 자체 점검)를 검증합니다. 채점 실행에는 `MAIN_LLM_API_KEY`가 따로
필요합니다. podman에서는 작업/verifier 컨테이너를 `--http-proxy=false`로 만들고
(podman은 호스트 프록시를 모든 컨테이너에 주입하므로, 죽은 프록시가 있으면 benchmark
자체의 localhost 테스트가 실패합니다), verifier는 `--network none`으로 빌드합니다
(WSL2에는 nftables가 없어 빌드 시점의 bridge를 만들 수 없습니다).

`SHERRY_EVAL_SLIM_PROMPT=true`는 세션 바인딩 시점에(`StateKey.WORKSPACE_SKIP_SKILLS` 경유)
캐시된 시스템 프롬프트에서 스킬 색인과 `## Skill References` 블록을 제거합니다. 벤치마크
작업이 쓰지 않는 스킬 설명 비용을 없애며, 페르소나와 파일 참조 블록은 유지됩니다. 바인딩 때
한 번만 읽고, 읽기 실패 시에는 스킬 색인을 유지합니다(fail-open). 제품 동작에는 영향이
없습니다.

각 실행은 `evals/results/deepswe/<run_id>/`에 `eval_report.json`과 작업별 diff를
씁니다. 디렉터리는 gitignore되며, 이 wiki에는 안정된 결론만 남깁니다.

## harness가 강제하는 것

DeepSWE는 실제 메인 에이전트를 구동하므로, harness는 규칙을 제시한 뒤 **검증**합니다.
프롬프트를 신뢰하지 않습니다.

- **오케스트레이션 게이트** — 파일 편집이나 자식 spawn 전에 `todo`와 TaskFlow flow
  하나(`taskflow`의 `action="plan"`)가 필요합니다. 없으면 변경 계열 도구가 규칙을
  돌려줍니다. 카운터는 **세션별로 분리**됩니다(하나의 suite가 같은 프로세스에서 모든 작업을
  수행하므로). 세션은 **그래프 state**에서 해석합니다: 제품은 `input={"session_id": …}`로
  그래프를 호출하고 `runtime.context`는 비어 있으며, `thread_id`는 체크포인터용 정수 해시일
  뿐 session id가 아닙니다. 앞 작업의 계획이 다음 작업을 풀어주지 않으며, 읽기 전용
  `todo`는 계획으로 치지 않습니다. 자식 에이전트는 집계만 되고 게이트 대상이 아닙니다
  (세션 로컬 `todo`는 있을 수 있지만 `taskflow`는 없기 때문). 사용량은 도구별로 집계되어
  `orchestration_compliant`(및 작업별
  `orchestration_gate`)로 보고됩니다.
- **수용 체크리스트** — 작업 텍스트의 판정 가능한 조항(*must* / *raise* / *reject* /
  *only* / *charset* 등 규범 키워드)을 번호 체크리스트로 만들어 프롬프트에 넣고,
  게이트가 모든 자식 `sessions_spawn` 작업에도 덧붙입니다.
  그래서 자식은 계획에 동의하는 것이 아니라 조항별 PASS/FAIL로 응답합니다.
  TaskFlow dispatch는 체크리스트 뒤에 **Edge-Case Audit** 블록도 추가합니다:
  각 조항에 대해 제한/부분 설정, 기본/빈 입력, 순서/범위 종료 상호작용,
  카운터/상태 분류를 테스트하고, 저장소 테스트를 수정하지 않는 `/tmp` 임시 스크립트를 사용해
  최종 diff를 확인하고 정확한 명령/출력을 보고합니다.
- **계획 계속 실행** — 프로덕션의 자동 턴 트리거는 서버 hook이므로 harness가 직접
  구동합니다. 매 턴 후 샌드박스 계획 registry를 **이 세션으로 한정해** 읽어(registry는 한
  번의 run에 속한 모든 작업이 공유하므로 범위 없이 읽으면 앞 작업의 미완료 계획이 다음
  작업을 구동하게 됩니다) 미완료 항목이 있는 동안 상한이 있는
  `[PLAN CONTINUATION]` 턴을 보냅니다(최대 3회). diff가 바뀌지 않는 계속 실행은 즉시
  멈춥니다(`no_progress_stop`).
- **프로바이더 중단** — **종결** provider 오류(`insufficient_balance`, `invalid_api_key`,
  401/402/403)가 두 작업 연속으로 나면 suite를 멈춥니다. 남은 작업은 시작되지 않고
  리포트 행은 "실패"가 아니라 `not_run`으로 기록됩니다. 429/타임아웃은 발동하지 않습니다.
- **무효 실행** — 취소된 턴(드라이버가 `stopped` 프레임을 받음), harness 자체 실패,
  reward를 내지 않은 verifier, 또는 verifier 산출물 자체의 타임스탬프가 이번 채점보다
  이전인 경우 모두 작업을 `invalid_run`(`failure_kind` = `cancelled` / `harness` /
  `stale_verifier`)으로 표시하고 `resolve_rate`에서 제외합니다: 어느 것도 에이전트에 대해
  말해주지 않습니다. 로컬 단일 턴 드라이버는 추가로 "턴 종료 시 flow 미완료"를
  `flow_incomplete`로 보고합니다.
- **리포트 필드** — `orchestration`(정책, 작업별 카운트, 게이트 카운터,
  `reviewer_checklist_injections`, `compliant`/`violating`/`not_run` 목록), 작업별
  `orchestration_gate`와 `acceptance_checklist`, `continuations`, `no_progress_stop`,
  `patch_bytes` + `changed_paths`(**바이너리 포함**; 함께 딸려온 빌드 산출물은
  `large_patch_files`에도 표시), 경험 추출의 `attempted`/`fired`/`produced` 구분
  (`produced`는 auto-skill 트리가 실제로 바뀌었다는 뜻입니다. 일반화 불가로 건너뛴 경우
  snapshot hash는 기록되지만 아무것도 쓰지 않습니다), 그리고 verifier 판정. `aggregate`는 `resolve_rate`(유효 실행만)와 `resolve_rate_all`, `not_run`
  목록을 함께 제공합니다 — 실행되지 않은 작업은 통과도 실패도 아닙니다. 상시 `tool_batching` 블록은
  작업별 `tool_calls` 배열 크기 분포와 `patch_file` 다중 파일 patch 호출 수를 기록하며, run 전체
  집계도 같은 필드명을 사용합니다.

`--timeout`은 **드라이브 전체**의 예산입니다. 첫 턴과 모든 연속 턴이 하나의 기한에서
소비하며, 남은 시간이 부족하면 새 턴을 시작하지 않습니다(리포트의 `deadline_hit`). 취소된
턴은 `cancelled`(무효)로 보고되지만, 그 provider 호출은 기한을 넘어 남을 수 있습니다 —
강제 종료는 없습니다(삭제된 `--local` 모드의 worker 프로세스 강제 종료가 수정 참고).

## 작업 1–14 실측

디렉터리 순서의 처음 14개 작업을 2026-11-22 컨테이너 실행
(`20261122_044351` … `20261122_191618`)에서 측정했다(작업 13 행은 2026-12-23
resolved 재실행 `20261223_232809`으로 갱신). "최선"은 그 작업의 가장
좋은 실행이며, `F2P`는 benchmark의 fail-to-pass 집합, `P2P`는 초록을 유지해야
하는 pass-to-pass 회귀 집합, 편성(오케스트레이션)은 `todo`와 TaskFlow
flow를 모두 사용했음을 뜻한다.

| # | 작업 | 언어 | 최선 F2P | P2P | 실시간 | 편성 |
|---|---|---|---|---|---|---|
| 1 | abs-module-cache-flags | Go | **20/20 — resolved** | 3/3 | 3243 s | ok |
| 2 | abs-stepped-slices | Go | 5/6 | 6/6 | 1859 s | ok |
| 3 | actionlint-action-pinning-lint | Go | **55/55 — resolved** | 145/145 | 446 s | VIOLATED (flow 없음) |
| 4 | adaptix-name-mapping-aliases | Python | 38/44 | 2738/2738 | 1608 s | ok |
| 5 | aiomonitor-task-snapshots-diff | Python | 51/53 | 8/8 | 2241 s | ok |
| 6 | anko-default-function-arguments | Go | 0/2 | 119/119 | 1468 s | VIOLATED (flow 없음) |
| 7 | anko-typed-variable-bindings | Go | 7/9 | 94/94 | 787 s | ok |
| 8 | arcane-drift-detection-baselines | Go | **82/82 — resolved** | 2/2 | 2072 s | ok (todo 66) |
| 9 | arktype-json-schema-refs-dependencies | TypeScript | 23/25 | 1679/1679 | 2147 s | ok |
| 10 | awilix-async-container-initialization | TypeScript | 19/24 | 162/162 | 870 s | ok |
| 11 | bandit-incremental-cache-control | Python | 79/88 | 275/275 | 1989 s | ok |
| 12 | bandit-interprocedural-taint-checks | Python | 65/66 | 293/293 | 949 s | ok |
| 13 | bandit-structured-nosec-directives | Python | **69/69 — resolved** | 282/282 | 983 s | ok |
| 14 | boa-hierarchical-evaluation-cancellation | Rust | 0/17 | 7/7 | 2196 s | ok |

이 표가 말하는 것:

- **14개 중 4개가 resolved**(29%)이고, 네 개는 몇 항목 차이다
  (12: 65/66, 5: 51/53, 9: 23/25, 11: 79/88).
- **F2P는 이분법이 아니라 기울기**다. 부분 점수는 "기능의 대부분을 구현했다"와
  "아무것도 하지 않았다"를 구분한다. resolved 한 비트로는 둘이 섞인다.
- **예산이 개별 수정보다 중요하다**. 같은 모델로 작업 1은 1800초 턴 예산에서
  9/20, 7200초에서 20/20이었다. 시간이 끝났을 때도 진행 중이었다.
- **VIOLATED 두 행은 실제 기록**이다. 작업 3과 6은 `terminal`만으로 작업했고,
  당시에는 셸 도구가 편성 게이트 밖이었다.
- **작업 13은 2026-12-23에 해결** (`20261223_232809`): F2P 69/69, P2P
  282/282. 제품 측 경계 안내 수정 덕분이다.
- 작업 10–13의 첫 시도는 실행되지 않았다. provider가 HTTP 402(잔액 부족)를
  반환해 각 작업이 약 20초, 도구 호출 0회로 실패했다. provider 장애이며 모델
  결과가 아니다.
- 작업 14의 첫 시도는 harness 실패(16.9초)였고 재실행은 정상이었다. 지금은 단발
  이미지 받기 실패를 재시도하며 전체 스윕을 중단하지 않는다.

## 결과

- [DeepSWE](../../evals/deepswe/README.md) — 로컬 모드 결과와 실패 분석은
  `evals/deepswe/RESULTS.md`.
