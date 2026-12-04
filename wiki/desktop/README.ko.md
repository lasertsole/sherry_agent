# 데스크톱 자동화 (CUA)

데스크톱 자동화는 Sherry가 네이티브 데스크톱 애플리케이션을 인식하고 제어할 수 있게 합니다. 화면 캡처, 접근성 트리 읽기, 클릭, 드래그, 텍스트 입력, 키 입력을 지원합니다. 앱 안의 웹 페이지를 다루는 `browser`와는 별개의 표면입니다.

## 활성화와 도구 표면

기본적으로 꺼져 있습니다. `SHERRY_DESKTOP_AGENT_ENABLED=0`이면 도구도 스킬도 등록되지 않고 데스크톱 라이브러리도 가져오지 않습니다. `SHERRY_DESKTOP_AGENT_ENABLED=1`로 설정하면 다음의 통합 도구 하나가 등록됩니다.

```
desktop(action="screenshot"|"get_state"|"click"|"drag"|"type"|"press_key"|"scroll"|"list_apps"|"list_windows"|"focus_app"|"set_value"|"check_state")
```

모델은 먼저 `get_state` 또는 `screenshot`으로 관찰하고, 동작을 수행한 뒤 다시 확인합니다. 스킬은 `skills/builtin/core/desktop/SKILL.md`이며, 도구를 숨기면 색인에서도 스킬이 숨겨집니다.

## 계층과 백엔드

| 계층 | 기능 | 구현 |
| --- | --- | --- |
| L1 | 스크린샷과 좌표 입력 | `mss`, `pyautogui`, `pynput` |
| L2 Windows | UIA 접근성 트리 | `pywinauto` |
| L2 macOS | AXUI 접근성 트리 | `atomacos` |
| L2 Linux | AT-SPI 접근성 트리 | `pyatspi` |
| L3 | 프로세스와 창 목록 | `psutil`, platform window APIs |

`create_backend()`가 플랫폼을 감지하고 첫 사용 시 해당 L2 라이브러리를 가져옵니다. 라이브러리가 없고 `SHERRY_DESKTOP_ALLOW_PIXEL_FALLBACK=1`이면 픽셀 백엔드가 남아 스크린샷·좌표 클릭·드래그·키보드 입력은 계속 동작하고, 의미론적 동작은 읽을 수 있는 오류를 반환합니다. `SHERRY_DESKTOP_BACKEND`로 `win32`, `darwin`, `linux`, `pixel`을 고정할 수 있습니다.

## 상태와 스크린샷

`get_state`는 접근성 노드를 `[e3] tag=button «Save» enabled=true` 형식으로 정리합니다. 이름과 값은 `state_max_text_chars`로 잘리고, 요소 수는 `state_max_elements`로 제한됩니다. 스크린샷은 제외된 `temp/desktop-captures/`에 저장되고 `screenshot_scale`로 축소되며, 모델이 시각을 지원하면 네이티브 이미지 블록으로 첨부됩니다. `SHERRY_DESKTOP_AUTO_SCREENSHOT=1`이면 상태를 바꾸는 동작 뒤에 새 이미지가 첨부됩니다.

## 승인과 안전

데스크톱 제어는 사용자의 실제 화면에 작용합니다. 따라서 `SHERRY_DESKTOP_REQUIRE_APPROVAL=1`이면 세션의 첫 호출에서 그래프를 일시 정지하고 HITL 승인 카드를 표시합니다. 같은 세션의 이후 호출은 그 결정을 재사용합니다. 거절되면 백엔드 호출보다 먼저 동작이 중단됩니다. 도구에는 `main_only` 메타데이터가 있어 하위 에이전트는 상속할 수 없습니다. macOS에서는 시스템 설정에서 접근성과 화면 녹화 권한도 필요합니다.

## 설정과 검증

한도 값은 `config/features/infra_side/desktop_agent.py`에 있고, 스위치는 `.network`에서 주입되며, 테스트는 `tests/agent/tools/desktop/`에 있습니다. 검증은 분할된 pytest 관문, `scripts/verify_feature.sh`, 패키지 e2e 도구 모음, 그리고 문서 parity·링크·언어 검사를 포함합니다.
