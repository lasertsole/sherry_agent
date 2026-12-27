# デスクトップ自動化（CUA）

デスクトップ自動化は、ネイティブなデスクトップアプリケーションを認識・操作する能力を Sherry に与えます。画面のキャプチャ、アクセシビリティツリーの読み取り、クリック、ドラッグ、文字入力、キー操作が可能です。アプリ内のウェブページを操作する `browser` とは独立した表面です。

## 有効化とツール表面

この機能は既定で無効です。`SHERRY_DESKTOP_AGENT_ENABLED=0` のときはツールもスキルも登録されず、デスクトップ用ライブラリも読み込まれません。`SHERRY_DESKTOP_AGENT_ENABLED=1` にすると、次の一つの統合ツールが登録されます。

```
desktop(action="screenshot"|"get_state"|"click"|"drag"|"type"|"press_key"|"scroll"|"list_apps"|"list_windows"|"focus_app"|"set_value"|"check_state")
```

モデルはまず `get_state` または `screenshot` で観察し、操作し、その後で検証します。スキルは `skills/builtin/core/desktop/SKILL.md` です。ツールを隠すと、インデックスからもスキルが隠れます。

## 層とバックエンド

| 層 | 能力 | 実装 |
| --- | --- | --- |
| L1 | スクリーンショットと座標入力 | `mss`, `pyautogui`, `pynput` |
| L2 Windows | UIA アクセシビリティツリー | `pywinauto` |
| L2 macOS | AXUI アクセシビリティツリー | `atomacos` |
| L2 Linux | AT-SPI アクセシビリティツリー | `pyatspi` |
| L3 | プロセスとウィンドウの一覧 | `psutil`, platform window APIs |

`create_backend()` がプラットフォームを検出し、初回使用時に該当する L2 ライブラリを読み込みます。ライブラリがなく、かつ `SHERRY_DESKTOP_ALLOW_PIXEL_FALLBACK=1` の場合はピクセルバックエンドが残り、スクリーンショット・座標クリック・ドラッグ・キーボード入力は動作し、意味論的な動詞は読み取り可能なエラーを返します。`SHERRY_DESKTOP_BACKEND` で `win32`、`darwin`、`linux`、`pixel` を固定できます。

## 状態とスクリーンショット

`get_state` はアクセシビリティノードを `[e3] tag=button «Save» enabled=true` の形式で整形します。名前と値は `state_max_text_chars` で切り詰められ、要素数は `state_max_elements` で上限が設けられます。スクリーンショットは無視対象の `temp/desktop-captures/` に保存され、`screenshot_scale` で縮小され、モデルが視覚を支持する場合はネイティブ画像ブロックとして添付されます。`SHERRY_DESKTOP_AUTO_SCREENSHOT=1` の場合、状態を変える動詞の後に新しい画像が添付されます。

## 承認と安全

デスクトップ操作はユーザーの実際の画面に作用します。そのため `SHERRY_DESKTOP_REQUIRE_APPROVAL=1` のときは、セッション内の最初の呼び出しでグラフを一時停止し、HITL の承認カードを表示します。同じセッションの以降の呼び出しはその決定を再利用します。拒否された場合、バックエンドの呼び出しより前に動詞は停止します。ツールには `main_only` メタデータがあり、サブエージェントは継承できません。macOS ではさらにシステム設定でアクセシビリティと画面記録の許可が必要です。

## 設定と検証

上限値は `config/features/infra_side/desktop_agent.py` にあり、スイッチは `.network` から読み込まれ、テストは `tests/agent/tools/desktop/` にあります。検証では分割された pytest ゲート、`scripts/verify_feature.sh`、パッケージ版 e2e スイート、およびドキュメントの parity・リンク・言語ゲートを実行します。
