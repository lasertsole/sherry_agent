# 전문가 팀 모드

[English](README.md) | [中文](README.zh.md) | [日本語](README.ja.md) | 한국어

전문가 팀 모드는 Sherry의 두 번째 제품 모드입니다. 당신은 호스트와 대화하고, 호스트가 요청을 분해하여 등록된 전문가에게 할당합니다. 각 전문가는 전체 스택 Sherry agent입니다. 호스트는 조정과 종합을 맡고 전문가가 작업을 수행합니다.

## 왜 팀인가

단일 메인 agent는 하나의 모델, 하나의 페르소나입니다. 팀은 코디네이터를 추가하여 여러 전문가(각자 고유한 페르소나, 모델, 스킬, MCP server를 가짐)에게 요청을 분산하고 결과를 병합합니다. 가치는 분업과 전문가 간 기존 TaskFlow 증거 게이트 재사용입니다.

Mode 1(직접 대화)은 변경되지 않습니다. 세션은 팀에 명시적으로 바인딩될 때만 호스트 페르소나를 얻습니다.

## 아키텍처

기존 agent에 추가되는 3계층:

```
사용자 -> 호스트 세션(TEAM_HOST_PROMPT를 통한 조정 페르소나)
     -> 호스트 TaskFlow(step이 expert=이름 보유)
     -> taskflow_dispatch -> _resolve_expert -> 전문가 서브에이전트
     -> wait_all -> resume -> finish -> 호스트가 종합
```

전문가 레지스트리(`APP_HOME/experts/*.json`)가 유일한 진실 원천입니다. 팀은 이름으로 전문가를 참조하므로 하나의 정의가 여러 팀에 사용됩니다.

## 라이프사이클

1. 세션을 팀에 바인딩하여 팀 세션을 만듭니다.
2. 사용자 요청은 호스트 세션에 도착하고 시스템 프롬프트에 조정 페르소나가 추가됩니다.
3. 호스트는 할당마다 하나의 step으로 TaskFlow를 만들고 명단에서 `expert`를 지정합니다.
4. `taskflow_dispatch`가 각 전문가의 페르소나/스킬/모델/타임아웃/턴 제한을 해결하고 서브에이전트를 spawn(SUBAGENT lane, 병렬).
5. `taskflow_wait_all`이 모든 step 완료를 기다리고 호스트가 결과로 resume 후 finish(증거 게이트 + 단일 계층 PTC/LDW 컴파일).
6. 호스트가 하나의 답변으로 종합합니다.

## 호스트 페르소나

호스트는 조정 페르소나를 가진 전체 스택 베이스 agent이며 멤버의 작업을 하지 않습니다. 페르소나는 opt-in입니다. `team_host_context()`가 `DEFAULT_HOST_PROMPT`(또는 팀 사용자 정의 host 문자열)를 해결하고 `bind_team_session()`이 세션의 `TEAM_HOST_PROMPT` 상태 키에 기록한 뒤 프롬프트 캐시를 무효화합니다. 키가 없는 세션은 Mode 1 프롬프트와 바이트 단위로 동일합니다.

## 전문가와 팀

전문가는 영속 엔티티(`ExpertConfig`)입니다: 페르소나 프롬프트, 모델, 사고 수준, 기능 역할, 깊이, 스킬, MCP server, 도구 allow-list, step 타임아웃, 턴 제한. 팀은 명단(`TeamConfig`)입니다: host 문자열, 멤버 전문가 이름, reusable 플래그. 전문가별 `team_count`는 모든 팀에서 산출되어 라이브러리 UI와 삭제 가드에 사용됩니다.

## 2계층 TaskFlow 결정

계획의 Kill criteria에 따라 2계층 TaskFlow(호스트 flow + 전문가 내부 flow)는 **구현하지 않았습니다**. TaskFlow 도구의 `main_only` 태그는 덮어쓸 수 없는 보안 게이트입니다: 권한 상승(memory/skill_manage/sessions_kill)을 방지하고 spawn 깊이 하드 한도를 유지합니다. 서브에이전트가 중첩 flow를 만들게 하면 공유 flow 상태를 조작할 수 있어 무한 재귀 / lane 고갈 위험이 있습니다. 제공 형태는 단일 계층이며, 호스트가 flow를 소유하고 전문가는 CompletionJudge로 판정되는 단일 step 서브에이전트입니다. 기존 테스트가 "TaskFlow 도구는 모든 서브에이전트에 보이지 않는다"는 불변식을 고정합니다. 메인 agent 레지스트리를 공유하지 않는 샌드박스 flow 상태가 생길 때만 재검토합니다.

## 세션 바인딩

`POST /teams/session {session_id, team}`으로 바인딩, `GET /teams/session?session_id=…`로 조회, `DELETE /teams/session`으로 해제합니다. 바인딩은 다음 턴부터 호스트 페르소나를 적용하고, 해제하면 세션은 일반 Mode 1로 돌아갑니다. 호스트는 기존 TaskFlow 도구로 작업을 할당합니다. 새로운 디스패치 프로토콜은 없습니다.

## API

`GET|POST /experts`, `PUT|DELETE /experts/:name`, `GET /experts/one`; `GET|POST /teams`, `PUT|DELETE /teams/:name`, `GET /teams/one`, `GET /teams/host-context`. 클라이언트 store는 live-first이며 fail-open mock 폴백을 사용하므로 백엔드에 연결할 수 없는 패키지 클라이언트도 전문가 라이브러리를 사용할 수 있습니다.

## 설정

`EXPERTS_DIR = APP_HOME/experts`와 `TEAMS_DIR = APP_HOME/teams`는 지연 생성됩니다. 호스트 페르소나는 영속 레지스트리의 per-session 상태 키(`team_id`, `team_host_prompt`)로, 재시작 후에도 유지되며 해제 시 삭제됩니다. DB 마이그레이션은 없습니다. 팀/전문가 데이터는 JSON이고, step의 `expert` 필드는 TaskFlow 상태 blob에 있습니다.

## 테스트와 게이트

백엔드: `tests/agent/tools/test_expert_registry.py`, `test_team_registry.py`, `tests/server/trigger/http/test_expert_team_api.py`, `tests/workspace/test_team_host_prompt.py`. 프런트엔드: team store, 목록/편집 패널, locale 스위트. 전체 회귀, docs 게이트, packaged E2E는 그린을 유지해야 하며 Mode 1과 TaskFlow/subagent 스위트는 변경되지 않아야 합니다.
