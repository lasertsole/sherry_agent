# Desktop Automation (CUA)

Desktop automation gives Sherry the ability to sense and control native desktop applications: capture a screen, read an accessibility tree, click, drag, type and press keys. It is a separate surface from `browser`, which drives a web page inside the app.

## Opt-in and tool surface

The feature is off by default. With `SHERRY_DESKTOP_AGENT_ENABLED=0` no tool registers, no skill is advertised and no desktop library is imported. Setting `SHERRY_DESKTOP_AGENT_ENABLED=1` registers one merged tool:

```
desktop(action="screenshot"|"get_state"|"click"|"drag"|"type"|"press_key"|"scroll"|"list_apps"|"list_windows"|"focus_app"|"set_value"|"check_state")
```

The model reads `get_state` or `screenshot` first, acts, then verifies. The skill is `skills/builtin/core/desktop/SKILL.md`; hiding the tool also hides the skill from the index.

## Layers and backends

| Layer | Capability | Implementation |
| --- | --- | --- |
| L1 | screenshot and coordinate input | `mss`, `pyautogui`, `pynput` |
| L2 Windows | UIA accessibility tree | `pywinauto` |
| L2 macOS | AXUI accessibility tree | `atomacos` |
| L2 Linux | AT-SPI accessibility tree | `pyatspi` |
| L3 | process and window lists | `psutil`, platform window APIs |

`create_backend()` detects the platform and imports the matching L2 library at first use. If it is missing and `SHERRY_DESKTOP_ALLOW_PIXEL_FALLBACK=1`, the pixel backend stays available: screenshots, coordinate clicks, drags and keyboard input work, while semantic verbs return a readable error. `SHERRY_DESKTOP_BACKEND` pins `win32`, `darwin`, `linux` or `pixel` for kiosk hosts.

## State and screenshots

`get_state` formats accessibility nodes as `[e3] tag=button «Save» enabled=true`, with names and values clipped by `state_max_text_chars` and the list capped at `state_max_elements`. Screenshots are saved under the gitignored `temp/desktop-captures/` directory, scaled by `screenshot_scale`, and attached as a native image block when the model supports vision. `SHERRY_DESKTOP_AUTO_SCREENSHOT=1` attaches a fresh capture after state-changing verbs.

## Approval and safety

Desktop control acts on the user's real screen, so the first call in a session suspends the graph for an HITL approval card when `SHERRY_DESKTOP_REQUIRE_APPROVAL=1`. Later calls in that session reuse the decision. A rejection stops the verb before any backend call. The tool carries `main_only` metadata, so subagents never inherit it. macOS additionally requires Accessibility and Screen Recording permission in System Settings.

## Configuration and verification

Bounds live in `config/features/infra_side/desktop_agent.py`, the switch is hydrated from `.network`, and tests live in `tests/agent/tools/desktop/`. Verification runs the split pytest gate, `scripts/verify_feature.sh`, the packaged e2e suite and the docs parity, link and language gates.
