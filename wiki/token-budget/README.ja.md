# Session Token 予算

> セッション単位の token 上限、ターンを跨ぐ使用量、推定コスト。

## 🎯 概要

セッションは任意の token **上限**（`StateKey.TOKEN_BUDGET_CAP`）を持てます。
`TOKEN_BUDGET_USED >= cap` になると、`TokenBudget`
（`agent/middlewares/token_budget/core.py`）が次の model call を終端
`AIMessage` で短絡し、provider へは到達しません。ターンは要約依頼で終わり、
操作者は上限を上げるかカウンタをリセットできます。

ミドルウェアは `IterationBudget` の隣にあり、常時オン（無効化不可）です。
上限がなければ完全な pass-through です。token 数は provider の
`usage_metadata` に由来し正確、コストは推定値ですが、セッションが
USD 上限（`StateKey.TOKEN_BUDGET_USD_CAP`）を** opted-in で有効化**すると、
推定値もハード上限として働きます。token 上限と USD 上限のどちらか先に
達した方が呼び出しを短絡します。下記 [USD ハード上限](#-usd-ハード上限) を参照。

## ⚙️ 設定

- `PUT /sessions/budget` で上限を設定（`null` で解除、`0` は無制限）。ターン
  実行中の変更は `TOKEN_BUDGET_CAP_PENDING` に PARK され、ターン境界で
  promote されます（thinking/model コントロールと同じ）。
- `GET /sessions/budget` は `{cap, session_cap, default_cap, inherited, used, cost, limited, pending, usd_enabled, usd_cap, session_usd_cap, usd_limited, usd_pending, usd_warn_threshold, ...turn フィールド}`
  を返します。`cap` は次のターンに実際に適用される上限（継承した既定値を含む）、
  `session_cap` はセッション自身の選択（`null` は未設定、`0` は明示的な無制限）、
  `inherited` は `default_cap` を継承しているかどうかです。
- 上限を設定していないセッションは `sherry.jsonc` の `TOKEN_BUDGET_DEFAULT_CAP`
  を継承します（0 は無制限で、出荷時の既定値）。セッション自身の値が常に優先される
  ため、`0` にすると明示的な無制限となり、正の既定値で復活することはありません。
  `null` は継承に戻します。この値はプロセスごとに 1 回だけ読み込みます
  （ファイルは再起動後に反映）。モデル呼び出しごとの経路にあるためです。
- `POST /sessions/budget/reset` は `TOKEN_BUDGET_USED` /
  `TOKEN_BUDGET_COST` / `TOKEN_BUDGET_LIMITED` / `TOKEN_BUDGET_USD_LIMITED`
  をクリアし、上限は保持。
- `TOKEN_BUDGET_USED` / `TOKEN_BUDGET_COST` はターンを跨いで累積し、mem + DB
  の両方へ書き込まれます。ターン単位の iteration budget ではリセットされません。
  `clear_session` は他の session state と一緒に削除します。
- `budget_warning` は `MODEL_PRICING["budget_warn_threshold"]`（0.80）で 1 回、
  `budget_limited` は上限初到達時に 1 回、WS へ best-effort で送られます。

- **Token 予算** はセッション単位の右パネル タブ（`TokenBudgetPanel.vue`、右パネル →「現在のセッション」）で、その会話の上限を編集し使用量をリセットします。入口はコンテキスト指標のポップオーバー下部です。上限がアプリ設定の継承かこのセッション専用かを表示し、上限欄を空にして保存すると無制限になります。タブのペイロードにセッションがない場合のみ空状態を表示します。
## 🧮 価格の解決

価格表は `.models` でユーザーが設定します：

```jsonc
"MODEL_PRICING_TABLE": "{\"glm-5\": {\"input\": 0.5, \"output\": 1.5}, \"_default\": {\"input\": 0.5, \"output\": 1.5}}"
```

値は JSON OBJECT を JSON 文字列にしたもので、フラットな `.models` の
key/value エディタでも扱えます。既存ファイルに表がなければ import 時に追加
されます（テンプレートが既定値を提供）。

`TokenBudget._cost_delta` は 4 段階でコストを解決します：

1. `usage_metadata` / `response_metadata` の provider 直返 cost
   （`cost` / `total_cost` / `estimated_cost`、または `prompt_cost` +
   `completion_cost`）をそのまま使用；
2. なければ `config/features/infra_side/model_pricing.py::resolve_model_pricing`
   がユーザー表（完全一致、次に `/` 以降の裸名）を参照；
3. 次にローカル litellm キャッシュ `src/data/litellm_prices.json`（gitignored。
   `uv run --no-sync python scripts/sync_litellm_prices.py` で更新）；
4. 最後に表の `_default`（表自体が使えない場合は `input $0.5/M` /
   `output $1.5/M`）。

既定では上限は token のみで判定し、推定値は表示のみで停止判定には使われません。
USD 上限を有効化したセッションは異なります（下記参照）。

## 💵 USD ハード上限

USD 次元は**既定でオフ**で、2 段の有効化が必要です：`sherry.jsonc` のアプリ級
マスタースイッチ `TOKEN_BUDGET_USD_ENABLED`（メニュー → システム設定 →
アプリ構成、その後バックエンド再起動）と、セッション単位の上限です。
スイッチがオフの間はセッションが何を保存していても USD 停止は働かず、
未変更のインストールは token のみの動作を保ちます。`GET /sessions/budget` は
`usd_enabled: false` と `usd_cap` オフを返し、保存値は
`session_usd_cap` に残ってスイッチを再オンしたときに復元されます。

`StateKey.TOKEN_BUDGET_USD_CAP` は累積推定コスト（`TOKEN_BUDGET_COST`）に
対する任意の**セッション単位**上限です。スイッチがオンのとき、`null`/`0`
は USD 上限なし、`>0` はその米ドル額で上限をかけます。
`TOKEN_BUDGET_COST >= usd_cap` になると `TokenBudget` は
`[SYSTEM] USD budget exhausted` メッセージで次のモデル呼び出しを短絡し、
`TOKEN_BUDGET_USD_LIMITED` をラッチします（リセット、上限変更、promote 時に解除）。
同じ `budget_warn_threshold`（0.80）が USD 次元にも 1 回
`budget_warning` WS フレームを送り、warning ラッチは次元ごとに独立です。
token 上限と USD 上限は独立で、先に達した方が有効です。`ChildTokenBudget` は
子エージェントのコストをルート親セッションに計上するため、ネストした
サブエージェントも親の USD 上限の対象です。

`PUT /sessions/budget` は `cap` / `turn_cap` と一緒に `usd_cap`
（`float | null | 0`）を受け取ります。ターン中の変更は
`TOKEN_BUDGET_USD_CAP_PENDING` に PARK され、ターン境界で promote されます。
`GET` は `usd_cap`、`session_usd_cap`、`usd_limited`、`usd_pending`、
`usd_warn_threshold` を返します。Token 予算パネルは USD 上限を第 2 軸として
専用の進捗バーとラッチタグ付きで編集できます。

## 🧮 ターンごとの予算（メイン + サブエージェント）

`TOKEN_BUDGET_TURN_CAP` は現在のターンの任意上限です。`TokenBudget` は
`before_agent` で turn id を発行し、`TOKEN_BUDGET_TURN_USED`、
`TOKEN_BUDGET_TURN_MAIN_USED`、`TOKEN_BUDGET_TURN_CHILD_USED`、
`TOKEN_BUDGET_TURN_COST`、`TOKEN_BUDGET_TURN_LIMITED` をリセットします。各子は
spawn 時に `TOKEN_BUDGET_PARENT = {session_id, turn_id}` を持ち、孫以下は親の既存
の帰属を継承します（直接の親を新しいルートにはしません）。`ChildTokenBudget` が
その使用量をルート親の SESSION カウンタへ（常に）、同じターン中なら turn カウンタ
へ加算します。したがって turn の合計はメイン + 全階層の子孫で、session の
`used/cost` にも全子孫が含まれます。

`GET /sessions/budget` は `turn_cap`、`session_turn_cap`、`default_turn_cap`、
`inherited_turn`、`turn_used`、`turn_main_used`、`turn_child_used`、
`turn_cost`、`turn_limited`、`turn_pending` も返します。未設定なら
`sherry.jsonc` の `TOKEN_BUDGET_DEFAULT_TURN_CAP` を継承し、
`PUT /sessions/budget` は `cap` と `turn_cap` を同時に受け付けます（各 `null` は
解除、`0` は明示的な無制限）。リセットは両方のカウンタを消し、両方の上限は保持します。

## 🌐 HTTP API

| Method | Path | Body / query |
| :--- | :--- | :--- |
| `GET` | `/sessions/budget` | `?session_id=<sid>` |
| `PUT` | `/sessions/budget` | `{session_id, cap?: int \| null, usd_cap?: float \| null, turn_cap?: int \| null}` |
| `POST` | `/sessions/budget/reset` | `{session_id}` |

## 🧪 テスト

`tests/agent/middlewares/test_token_budget.py`（短絡・累積・provider cost・
warning/limited イベント）、`tests/server/test_token_budget_settings.py`
（idle 書き込み、busy park/promote、reset、latch 解除）、
`tests/config/test_model_pricing.py`（表読み込み、litellm/default 優先度、
provider プレフィックス名）、
`tests/server/trigger/http/test_token_budget_api.py`（HTTP 上限設定 → ミドル
ウェア累積 → 短絡 → GET 報告 → reset のエンドツーエンド経路）。
