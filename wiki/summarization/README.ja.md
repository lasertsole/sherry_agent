# 🗜️ コンテキスト圧縮：Summarization ミドルウェア

[English](README.md) · [中文](README.zh.md) · [한국어](README.ko.md) · **日本語**

> エージェントが長い会話をモデルのコンテキストウィンドウの中に収め続ける仕組み: 5つのトリガーポイントがライフサイクル全体（ターン開始前、すべてのモデル呼び出し前、すべてのモデル応答後、プロバイダのオーバーフローエラー時）を監視し、純粋関数型の4ルートルーターが最も安価な修復手段を選び（まず大きいツール結果と過大なツール呼び出し引数を切り詰め、強制されたときだけ AI 圧縮）、アンチスラッシングガードが圧縮の暴走を構造的に防ぎます。

一次情報: `agent/middlewares/summarization/core.py`、`agent/middlewares/summarization/compression.py`、`agent/middlewares/summarization/overflow.py`、`agent/middlewares/summarization/summary_generation.py`、`agent/middlewares/summarization/thrash.py`、`agent/middlewares/summarization/state_aliases.py`、`agent/middlewares/summarization/plan_context.py`、`pub/func/message/overflow_router.py`、`pub/func/message/tool_result_ttl.py`、`pub/func/message/llm_error_classifier.py`、`pub/func/estimate_tokens.py`、`pub/func/message/tool_output_prune.py`、`pub/func/message/target_truncation.py`、`pub/func/message/tool_args_truncate.py`、`pub/func/message/turn_utils.py`、`config/features/agent_side/summarization.py`, `agent/middlewares/summarization/microcompact.py`, `agent/tools/compact_now.py`, `models/LLMs/provider_max_output.py`、および 2 つの登録箇所 `agent/core.py` と `agent/tools/subagent/spawn/core.py`。本文書の行番号と定数はすべてこのコードと突き合わせて検証済みです。

## 目次

- [概要](#-概要)
- [トリガー：ライフサイクルとオーバーフロー判定](triggers/README.ja.md)
  - [🧭 ライフサイクル：5つのトリガーポイント（T1–T5）](triggers/README.ja.md#-ライフサイクル5つのトリガーポイントt1t5)
  - [🚦 4ルート・オーバーフロー判定](triggers/README.ja.md#-4ルートオーバーフロー判定)
- [トークン推定（トークナイザなし）](#-トークン推定トークナイザなし)
- [出力上限、Microcompact、ユーザー主導の圧縮](#-出力上限microcompactユーザー主導の圧縮)
- [圧縮の内部](internals/README.ja.md)
  - [✂️ 切り詰めトラック：予算切り詰めとTTLモジュール](internals/README.ja.md#-切り詰めトラック予算切り詰めとttlモジュール)
  - [🔁 圧縮トラック：`_apply_compression` の内部](internals/README.ja.md#-圧縮トラック_apply_compression-の内部)
  - [🖼️ 圧縮時メディア・オフロード（インライン・メディア → 参照）](internals/README.ja.md#-圧縮時メディアオフロードインラインメディア--参照)
  - [📝 LLM要約：プロンプト、チェイニング、フォールバック](internals/README.ja.md#-llm要約プロンプトチェイニングフォールバック)
  - [🧱 静的フォールバック（LLMを使わない要約）](internals/README.ja.md#-静的フォールバックllmを使わない要約)
  - [📦 出力：要約メッセージペア](internals/README.ja.md#-出力要約メッセージペア)
  - [🛡️ スラッシング防止マトリクスと劣化リカバリ](internals/README.ja.md#-スラッシング防止マトリクスと劣化リカバリ)
  - [🔄 システムプロンプト更新](internals/README.ja.md#-システムプロンプト更新)
  - [📌 登録箇所](internals/README.ja.md#-登録箇所)
- [設定リファレンス](#-設定リファレンス)
- [テスト](#-テスト)
- [⚠️ 正直な限界](#%EF%B8%8F-正直な限界)

## 🎯 概要

トリガーしきい値は `resolve_compression_threshold` が計算し、`MAIN_LLM_MAX_OUTPUT_TOKEN` 設定時は `window - max_output_tokens`、未設定時は `COMPRESSION_TRIGGER_RATIO=0.80` にフォールバックします。

`Summarization`（`agent/middlewares/summarization/core.py`、クラスは `core.py:234`）は**ゼロから実装された** `AgentMiddleware` であり、LangChain 組み込みの `SummarizationMiddleware` を継承し**ません**。エージェントライフサイクルの正確に 2 箇所だけにフックします:

- `before_agent` / `abefore_agent`（`core.py:399` / `core.py:403`）—— **T1 事前点検**
- `wrap_model_call` / `awrap_model_call`（`core.py:413` / `core.py:495`）—— **T2 ディスパッチ、T3 応答後の再確認、T4/T5 エラー復帰リング**

ミドルウェアチェーンでは `LLMRetryMiddleware` のすぐ内側に位置し、その内側を包むのは `InvalidToolCallRepairMiddleware` だけです——LLM に最も近いのはそちらです。圧縮が発動すると、履歴は常に次の形になります:

```
HumanMessage("What did we do so far?")
AIMessage(<summary>, lc_source="summarization")
<recent turns preserved verbatim>
```

置き換え後のものが Human/AI ペアであるため、モデルは連続する同役割のメッセージを決して見ず、ペアリング修復も不要です。

登録箇所は 2 つあります:

| 箇所 | トリガー | LLM | `need_update_system_prompt` |
| :--- | :------ | :-- | :-------------------------- |
| メインエージェント（`agent/core.py`） | `("tokens", resolve_compression_threshold(window, max_output, fallback_ratio=COMPRESSION_TRIGGER_RATIO)[0])` | `compression_llm`（`COMPRESSION_LLM_*`、未設定時は補助モデル） | `True` |
| ワーカー/サブエージェント（`agent/tools/subagent/spawn/core.py`） | `("messages", 40)` **または** `("tokens", resolve_compression_threshold(window, max_output, fallback_ratio=COMPRESSION_TRIGGER_RATIO)[0])` | `auxiliary_llm` | `False`（デフォルト） |

どちらも `main_llm_context_window=main_llm_max_tokens`（`MAIN_LLM_MAX_TOKEN` 由来）を渡します。

### 要約入力のフィルタ

要約器は reminder レイヤの古いスナップショットを見ません。
`_filter_summary_messages` は (a) 直前の要約ペア
(`lc_source="summarization"`) と、(b) source が `compress_exclude` を宣言した
カタログ reminder（デフォルト: plan mode、todo、TaskFlow、boulder、project
instructions、ディレクトリ通知）を除外します。これらの内容は
注入ターンのスナップショットで、次のターンには live state から再派生されるため、
要約にはノイズでしかありません。`continuity_context` は
`compress_exclude=False` を宣言して残ります。タグ導入前に注入された古い
reminder にはキーがなく、従来の挙動を保ちます。

シリアライザは `pub.func.message.classify.is_user_message` が真のときだけ
HumanMessage を `[User]` とラベルします — `metadata.origin == "user"` の
肯定的で fail-closed な検査です。残った `compress_exclude=False` の reminder は
`[Continuity]`、その他の注入 HumanMessage（workspace notice、continuation
ディレクティブ、サブエージェント完了通知、task-intent steering、cron 結果）は
`[System notice]` です。静的 fallback と `_latest_human_eviction_ref` も同じ
検査を使うため、注入キャリアが要約の Goal や最新ユーザー要求になることは
ありません。

ツール結果は上限付きの抜粋だけを保持します。メインエージェント セッションは最大 2000 文字（1800 文字 + 切り詰めマーカー）を保持し、`:subagent:` / `:swarm:` セッションはステップ進捗が自身の todo リストにミラーされるため 1 行 80 文字の抜粋だけを保持します。`_create_summary()` と `_acreate_summary()` は `session_id` を `_serialize_for_summary` に渡します。handoff フィールドと `SummaryDoc.success_steps` / `failed_branches` は todo リストが扱わない情報なので変更しません。

## 🪙 トークン推定（トークナイザなし）

`pub/func/estimate_tokens.py`（230 行）は意図的にトークナイザを使わず、決定論的に動作し、3 段階のフォールバックを持ちます:

- **T1 — API 報告使用量:** 最後の `AIMessage` が `usage_metadata` を持つ場合（または呼び出し側が `reported_tokens` を明示した場合）、`estimate_messages_tokens` はその値をそのまま返します — プロバイダーの実測値がローカル推定をすべてショートカットします;
- **T2 — CJK 対応ヒューリスティック:** `estimate_text_tokens` はテキストを CJK 文字（`// CHARS_PER_TOKEN_CJK = 2`）とそれ以外（`// CHARS_PER_TOKEN = 4`）に分け、検出には `pub.func.cjk.count_cjk` を再利用します;
- **T3 — レガシー `len // 4`:** 独立したコード経路ではなく、`count_cjk(text) == 0` のときの T2 の退化ケースです — そのため純 ASCII の推定値は旧来の数値と完全に一致します。

```python
tokens = (cjk chars // CHARS_PER_TOKEN_CJK)   # CHARS_PER_TOKEN_CJK = 2
       + (other chars // CHARS_PER_TOKEN)     # CHARS_PER_TOKEN = 4
# メッセージ単位: str content → テキスト推定
#            + Σ tool_call name/args 文字 + tool_call_id 文字
# リスト content → ブロック単位: テキストブロックはテキスト、メディア
#   ブロックは型ごとの固定コスト、未知ブロックは保守的な未知コスト
```

content が**リスト**の場合はブロック単位で数え、リスト全体を JSON 直列化することは決してありません: テキストブロックはテキストとして推定し、メディアブロック（`image_url` / `audio_url` / `video_url` / `audio_bytes` / `video_bytes`、または `data:` ペイロードを含む任意のブロック）は `TOKEN_ESTIMATION` の固定コスト —— `tokens_per_image_block = 85`、`tokens_per_audio_block = 256`、`tokens_per_video_block = 1024` —— を、未知ブロックは `tokens_per_unknown_block = 85` を取ります。削除された JSON 経路は 5 MB の base64 を約 125 万トークンと数え、画像 1 枚で圧縮を発火させていました; これらの固定値は、モデルなしでは実際のトークン数を導出できないメディアの保守的な代替です。`str` content と `None` は変わらず、純テキストのリストは連結テキストと同じ推定になります。

`pub/func/message/estimate_msg_tokens.py` は同じヘルパー群の後方互換 re-export になりました。速く、実行間で安定し（同じ入力 → 同じ数値 → 再現可能なテスト）、意図的に保守的な近似です。トリガー/予算経路のどの部分もモデルのトークナイザに依存しません。

## 🧢 出力上限、Microcompact、ユーザー主導の圧縮

### provider ごとの出力上限
`MAIN_LLM_MAX_OUTPUT_TOKEN` / `AUXILIARY_LLM_MAX_OUTPUT_TOKEN`（`.models`）は、リクエストごとの出力上限をコンテキストウィンドウから分離します。空 = フィールドを送らない（provider の既定値）。設定値は 8192（8K）以上が必要で、boot、`built_agent()`、サブエージェント spawn、モデル構築、`PUT /models-config` 保存時に検証されます。`models/LLMs/provider_max_output.py` が provider を `init_chat_model` の受け付けるキーワードへ変換します：OpenAI 互換 / Azure / Anthropic は `max_tokens`、OpenAI o 系/gpt-5 は `max_completion_tokens`、Google/Vertex と Responses 系は `max_output_tokens`。未知の gateway にはフィールドを送りません。thinking の予算基数は設定時この上限を使います。

### 有効コンテキストウィンドウ
`_effective_context_window()` = `ctx - min(max_output, ctx)`。保持予算（`_calculate_preserve_budget`）と overflow 予算（`_usable_budget`）がこれを使うため、明示した出力上限を超えて予約しません。未設定なら reserve は `0` で、旧式はバイト単位で不変です。

### Microcompact
`microcompact.py` は `_run_non_llm_strategies` の末尾で実行されます。2 つの排他トリガー（ZCode 同等）: **time_based** — 最後の assistant 完了から `MICROCOMPACT_IDLE_THRESHOLD_MINUTES (60)` を超えてアイドル（タイムスタンプは session ごとに `state_register` の `SUMMARIZATION_LAST_ASSISTANT_COMPLETED_AT` に保存、モデル呼び出し成功のたびに更新、`0` で無効化）; または **token_pressure** — token >= `min(auto_threshold * 0.9, auto_threshold - 2000)`。両方該当時は時間トリガーが優先。どちらも同じクリア関数を使い、metadata で `compactable` を宣言した古いツール結果を `[Old tool result content cleared]` に置き換え、直近 5 メッセージを残し、メディア/既にクリア済みの結果を除外し、節約が 256 token 未満ならその回を破棄します。LLM 呼び出しはなく、`ToolMessage` のペアリング項目は保持します。

T2 に第 2 の独立した idle エントリが追加されました。以前は `microcompact.py` の `time_based` クリアは完全なトークン圧力圧縮パイプライン内でしか動かず、セッションがアイドルでもトークンがしきい値未満の場合は事実上のデッドコードでした。新しい `_idle_microcompact` / `_aidle_microcompact` は 2 つの T2 経路にフックされます: `_before_call_dispatch` / `_abefore_call_dispatch` の末尾（トークン圧力の 4-route 判定と legacy trigger 判定の両方が戻った後。そのためしきい値超過のターンは完全な圧縮経路を通り、idle クリアが重なることはありません）と、`_CALL_GATED` 分岐（anti-thrash のクールダウンやターンあたりの上限で主動圧縮が抑制される場合）です。idle クリアは LLM を呼ばず anti-thrash の帳簿記録もしない純粋なローカル処理なので、gated 経路でも実行されます。`_CALL_SKIP` 経路は明示的なユーザースキップのため除外されます。

このヘルパーは `resolve_time_based_trigger(last_assistant_completed_at=<per-session stamp>)` で idle を判定し、`tools_by_name=self._tools_by_name(request)`、`auto_compact_threshold=self._calculate_preserve_budget(session_id) * 2`、`last_assistant_completed_at=<per-session stamp>` を渡して `maybe_local_microcompact` を呼びます。古い compactable なツール結果を marker に置き換えるだけで、LLM 呼び出しも要約境界の追加もありません。`saved <= 0` なら元の request を返します。`tools_by_name` の渡し方は必須です — 渡さないと `_is_compactable` がすべての結果をスキップし `saved` が常に 0 になる（no-op）ためです。成功時は `request.override(messages=updated)` を返します。system prompt と直近 5 件のメッセージはバイト単位で不変なので、marker に変わった古い結果の部分を除きプレフィックスキャッシュは維持されます。`MICROCOMPACT_IDLE_THRESHOLD_MINUTES` は `60` のまま（`0` にするとこの分岐を無効化）、`_LAST_ASSISTANT_COMPLETED_KEY` は `overflow.py` がモデル呼び出し成功のたびに `time.time()` で書き込みます。

### ユーザー主導の圧縮
メインツール `compact_now` が `SUMMARIZATION_COMPACT_REQUESTED` を書き込みます。次のモデル呼び出しの T2 ディスパッチが trigger `USER` で 1 回圧縮し、anti-thrash を迂回して `{trigger: user_requested, phase: standalone_turn}` を記録します。ツールであり（ユーザーの要求時にモデルが呼ぶ）、クライアントの `/compact` コマンドではありません。

### ModelDownshift
session のモデル profile は `context_window`（クライアント descriptor の10 進数文字列、バックエンド sanitizer が検証）を宣言できます。`_session_context_window(session_id)` がそのウィンドウを保持予算と overflow 予算に使い、小さいモデルへ切り替えると次の pre-request チェックで圧縮します。compact イベントは `reason=model_downshift` を持ちます。未宣言なら env ウィンドウのままです。

### Phase と reason の観測性
すべての compact 経路は trajectory `compact` イベントを 1 つ発行し、`phase`（`standalone_turn` / `pre_request` / `post_response` / `reactive` / `mid_turn`）、`reason`（`context_limit` / `provider_overflow` / `user_requested` / `model_downshift`）、不変の `trigger`（`T1`–`T5` / `USER`）、`messages_before`、`messages_after`、`route` を持ちます。T1/T2/T3/ユーザー要求は `_finish_compact` を共有し、T4/T5 forced-recovery は `_finish_forced_recovery` から記録するため、ラベルは実トリガーから導出されドリフトしません。

## ⚙️ 設定リファレンス

すべての閾値は `config/features/agent_side/summarization.py` (SUMMARIZATION TypedDict) にあります。◆ 印の定数は生きているコード経路が消費します; ○ 印の定数は定義またはインポートはされているものの、生きている経路では**消費されません**（「正直な限界」参照）。

| 定数 | 値 | 消費箇所 |
| :------- | :---- | :------------- |
| `COMPRESSION_TRIGGER_RATIO` ◆ | `0.80` | `decide_route` のハードオーバーフローバンド; T3 圧力ゲート; 両トリガー節の構築 |
| `PREEMPTIVE_TRUNCATE_RATIO` ◆ | `0.70` | `decide_route` のソフトオーバーフローバンド |
| `COMPRESSION_RESERVE_TOKENS` ◆ | `16_000` | `_usable_budget`（overflow.py:168）: ウィンドウ − 予備量 |
| `TRUNCATE_BUDGET_RATIO` ◆ | `0.60` | 切り詰めトラック予算 = usable × 0.60（overflow.py:219） |
| `MIN_TOOL_RESULT_TOKENS_TO_TRUNCATE` ◆ | `200` | `find_truncatable_tool_results` の候補下限 |
| `TRUNCATABLE_RECENT_SKIP` ◆ | `6` | 最新メッセージは切り詰め不可（ペアリングのマージン） |
| `MAX_OVERFLOW_RETRIES` ◆ | `3` | T4/T5 強制リカバリ上限（単一の共有カウンタ） |
| `OVERFLOW_CLIP_ENABLED` ◆ | `True` | P1-2 LLM なしテールクリップのマスタースイッチ |
| `OVERFLOW_CLIP_MAX_REMOVE` ◆ | `10` | 1 回のクリップでスタブ化する末尾メッセージの上限 |
| `OVERFLOW_CLIP_MIN_KEEP` ◆ | `5` | トランスクリプト下限: これ以下ならクリップしない |
| `MAX_COMPRESS_ATTEMPTS_PER_TURN` ◆ | `3` | ターンあたりの主動圧縮上限 |
| `COMPACTION_COOLDOWN_ROUNDS` ◆ | `3` | 実際の compact のたびに武装されるクールダウン |
| `MIN_PRESERVE_TOKENS` ◆ | `2_000` | 保持予算の下限; ウィンドウがないときの予算 |
| `MAX_PRESERVE_TOKENS` ◆ | `15_000` | 保持予算の上限 |
| `PRESERVE_RATIO` ◆ | `0.25` | 保持予算 = ウィンドウの 25% |
| `PRUNE_PROTECT_TOKENS` ◆ | `40_000` | プルーン: 最新ツール出力トークンの保持量 |
| `PRUNE_MIN_REDUCTION_TOKENS` ◆ | `5_000` | プルーン: 適用の最小利益 |
| `TARGET_TRUNCATE_RATIO` ◆ | `0.5` | ターゲット切り詰め: 現在トークンの 50% へ収縮 |
| `MIN_OUTPUT_CHARS_TO_TRUNCATE` ◆ | `500` | ターゲット切り詰め: 資格基準 |
| `MAX_TOOL_OUTPUT_TOKENS` ◆ | `500` | ターゲット切り詰め: 出力ごとの上限 |
| `MIN_ARGS_CHARS_TO_TRUNCATE` ◆ | `500` | ツール引数切り詰め: 資格基準（JSON 直列化した引数の長さ） |
| `MAX_TOOL_ARGS_CHARS` ◆ | `2_000` | ツール引数切り詰め: 引数ごとの上限 |
| `AGGRESSIVE_TRUNCATE_TOKENS` ◆ | `250` | アグレッシブ・バックストップのカット長（ツール結果とツール呼び出し引数） |
| `SUMMARY_TOTAL_MAX_TOKENS` ◆ | `4_000` | 要約メッセージ文字上限 |
| `CONTENT_HEAD_RATIO` / `CONTENT_TAIL_RATIO` ◆ | `0.3` / `0.3` | すべての先頭/末尾保持（要約と TTL 切り詰め） |
| `DEGRADATION_NO_TEXT_THRESHOLD` ◆ | `3` | 強制リカバリ前の空応答数 |
| `MAX_RECOVERY_ATTEMPTS` ◆ | `2` | 劣化リカバリ予算 |
| `MAX_TOTAL_COMPRESSION_ATTEMPTS` ◆ | `5` | ガバナ: セッション試行上限 |
| `INEFFECTIVE_THRESHOLD` ◆ | `2` | ガバナ: 連続無効 → LLM スキップ |
| `MIN_EFFECTIVENESS_PCT` ◆ | `0.05` | ガバナ: トークン削減の有効性 |
| `PROTECTED_TOOLS` ◆ | `{"memory", "skill_view", "skill_list"}` | すべての縮小戦略から免除 |
| `MICROCOMPACT_ENABLED` ◆ | `True` | microcompact のマスタースイッチ |
| `MICROCOMPACT_KEEP_RECENT_TOOL_RESULTS` ◆ | `5` | 直近 N メッセージは圧縮しない |
| `MICROCOMPACT_IDLE_THRESHOLD_MINUTES` ◆ | `60` | アイドル時間トリガー |
| `MICROCOMPACT_MIN_TOKEN_SAVINGS` ◆ | `256` | この節約量未満なら回を破棄 |
| `MICROCOMPACT_THRESHOLD_RATIO` ◆ | `0.9` | auto threshold に対するトークン圧力帯 |
| `MICROCOMPACT_BUFFER_TOKENS` ◆ | `2_000` | 圧力帯が残す余裕 |
| `MICROCOMPACT_COMPACTABLE_TOOLS` ◆ | 9 個のツール名 | これらの結果だけを圧縮 |
| `LAST_TURN_RATIO_THRESHOLD` ◆ | `0.5` | 最終ターン圧縮ゲート |
| `COMPLETED_MAX_ITEMS` / `KEY_DECISIONS_MAX_ITEMS` / `CRITICAL_CONTEXT_MAX_ITEMS` ◆ | `5` / `5` / `3` | FIFO セクション上限 |
| `ACTIVE_PLAN_NOTES_MAX_ITEMS` / `EVICTED_REFS_MAX_ITEMS` ◆ | `20` / `20` | ドキュメント配列上限（計画ノート / 退避ポインタ） |
| `FILE_OPS_LIST_MAX_CHARS` ◆ | `900` | ファイル操作ラチェットのリスト上限 |
| `CHARS_PER_TOKEN` / `CHARS_PER_TOKEN_CJK`（推定器） | `4` / `2` | 決定論的トークン推定の除数（非 CJK / CJK）; `config/features/agent_side/token_estimation.py` で定義 |
| `TOKENS_PER_IMAGE_BLOCK` / `TOKENS_PER_AUDIO_BLOCK` / `TOKENS_PER_VIDEO_BLOCK` / `TOKENS_PER_UNKNOWN_BLOCK`（推定器） | `85` / `256` / `1024` / `85` | マルチモーダル content リストのブロック単位固定コスト —— base64 は決してテキストとして数えない; `config/features/agent_side/token_estimation.py` で定義 |
| `PRUNE_TTL_SECONDS` | `300` | TTL 有効期限の地平 —— TTL トリオのみ消費（現在はテスト専用） |
| `TTL_REGISTRY_MAX_ENTRIES` | `512` | TTL 初回観測レジストリの上限（現在はテスト専用） |
| `SUMMARY_TRIM_TOKENS` ○ | `12_000` | 設定で定義されるが一度も読まれない |
| `AUTO_CONTINUE_PROMPT` ○ | — | 設定で定義されるが一度も読まれない |
| `DEGRADATION_MONITOR_COUNT` ○ | `5` | 定義あり、未インポート |
| `FILE_OPS_SECTION_MAX_CHARS` ○ | `2_000` | 定義あり、未インポート（実際に使われるのは 900 文字のリスト上限） |

## 🧪 テスト

| スイート | ケース | カバレッジ |
| :---- | :---- | :----- |
| `tests/pub/func/message/test_overflow_router.py` | 29 | `compute_pressure` / `find_truncatable_tool_results` / `decide_route` の各バンド、候補規則、安定したルート文字列 |
| `tests/pub/func/message/test_tool_result_ttl.py` | 28 | その場での切り詰め、ペアリング不変量、空でないプレースホルダ、レジストリ上限、予算切り詰め |
| `tests/pub/func/message/test_llm_error_classifier.py` | 75 | 413 ステータス、テキストヒント、7 つの substring + 25 の provider オーバーフローパターン、NON_OVERFLOW 除外、Cerebras bodyless、cause チェーン深さ、読み取り専用保証 |
| `tests/models/test_provider_max_output.py` | 15 | provider フィールド対応、Responses 下限、8K 業務下限、未知 gateway のスキップ |
| `tests/agent/middlewares/test_preserve_budget_with_output_reserve.py` | 5 | 有効ウィンドウ、保持/可用予算、圧力帯、reserve クランプ |
| `tests/agent/middlewares/test_microcompact.py` | 7 | token/アイドルトリガー、直近保持、メディア/クリア済みスキップ、最小節約、キルスイッチ |
| `tests/agent/middlewares/test_microcompact_time_trigger.py` | 12 | アイドル優先、注入可能クロック、冪等な共通クリア、session 別スタンプ、モジュール状態なし |
| `tests/agent/middlewares/test_idle_microcompact_entry.py` | 12 | T2 アイドル入口、gated 経路、LLM なし、プレフィックスキャッシュ、重ね合わせ防止 |
| `tests/agent/tools/test_compact_now.py` | 4 | キュー用フラグ、セッションなし拒否、T2 USER ディスパッチ |
| `tests/agent/middlewares/test_phase.py` | 9 | T1-T5/USER が期待する phase+reason を導出；未知トリガーはフォールバック |
| `tests/agent/middlewares/test_trajectory_phase.py` | 6 | `_finish_compact`（T1/T2/T3/USER）と `_finish_forced_recovery`（T4/T5）が旧フィールドを保ち phase/reason を追加 |
| `tests/agent/middlewares/test_model_downshift.py` | 4 | session `context_window` が予算を駆動；compact イベント reason=model_downshift；override 無しは context_limit |
| `tests/pub/func/message/test_pub_func_message_tools.py` | 26 | プルーン / ターゲット切り詰め / ターンユーティリティ、さらにツール引数切り詰め: 先頭+末尾形式、小さい引数のスキップ、解放量のクランプ、保護対象ツール、直近スキップ、ペアリングと無ミューテーション |
| `tests/pub/func/message/test_read_file_slice.py` | 12 | read_file の復元可能スライス: 元パス + 1-based 継続 offset 通知、行スキップなし、ページ番号の絶対性、汎用マーカーのバイト一致、保護 / 予算内 / フォールバック経路 |
| `tests/config/test_num_contract.py` | 46 | 定数契約（ウォッチドッグ `CONTRACT_NAMES` が文書化済みの全ノブをカバー） |
| `tests/pub/func/message/test_overflow_clip.py` | 21 | P1-2 純クリップ: 末尾バッチ検出、max_remove/min_keep/enabled ゲート、トークン目標、マーカー保持（P0-2 ポインタ、P2-4 通知）、no-op 冪等性、ペアリング不変量 |
| `tests/agent/middlewares/test_summarization_overflow_clip.py` | 9 | P1-2 ミドルウェア統合: T1/T2 の LLM なしクリップ、不十分クリップの劣化、キルスイッチ、T4/T5 のクリップ→再試行とクリップ→圧縮劣化、同期/非同期パリティ、サニタイザ不変 |
| `tests/agent/middlewares/test_compression_comprehensive.py` | 54 | 12 クラス: T2 ソフトオーバーフロー、T2 クールダウン、T2 負/無操作、同期/非同期パリティ、T1 事前点検、ルート判定、T3 トリガー/3 形態/負の二重実行、T4/T5 リカバリ、全アンチスラッシングマトリクス、全分岐パリティ、チェイニング要約フィルタリング |
| `tests/agent/middlewares/test_compression_media_offload.py` | 12 | 圧縮時のインライン・メディア・オフロード: 書き込み + ポインタ、内容ハッシュ重複排除、デコード/書き込み失敗のプレースホルダ、保持ウィンドウのメディア不変、同期/非同期パリティ、`evicted_refs` 収集 |
| `tests/agent/middlewares/test_license_invalidation.py` | 11 | 読み取りライセンスの無効化: 要約に捨てられた `read_file` はライセンスを失い（後の `write_file` は拒否）、保持側の末尾の読み取りは保ち、最新読み取り規則、部分的な重なり、`patch_file` / append は無影響、再読で再発行、同期/非同期パリティ、fail-open |
| `tests/pub/func/test_estimate_tokens_media.py` | 22 | ブロック単位のマルチモーダル推定: 固定型コスト、5 MB base64 回帰、メディアを隠す未知ブロック、`str` / `None` / 空リスト / 純テキスト境界 |
| `tests/agent/middlewares/test_summary_message_filtering.py` | 6 | チェイニング要約フィルタリング: 旧ペアを直列化会話から除去、通常/空/複数ペア入力、未マークの旧セッション human を保持、async `_acreate_summary` ミラー |
| `tests/agent/middlewares/test_summary_doc.py` + `test_summary_doc_middleware.py` | 50 | 構造化要約: schema 強制変換、レンダリング往復 + バイト安定 + セクション順、コード層 cap + 注記、latest request 逐字、json_mode/json_repair/free-form の 3 ティア、prior-doc JSON チェイニング、旧 MD 遷移、退避ポインタの収集と継承 |
| `tests/agent/middlewares/test_summary_active_plan.py` | 20 | Part 1: 計画アクティブ判定（state/todo ソース、全完了ゲート、fail-open）、初回/更新プロンプト両経路への注入、チェーン圧縮を跨ぐノートの継承/追記/cap/クリア、latest request 逐字 + 退避ポインタ、複数メッセージ連投 |
| `tests/agent/middlewares/test_compression_e2e_static.py` | 18 | 6 つのエンドツーエンドシナリオ + 3 つのオーバーフローカウンタ回帰テスト × 2 登録順、静的フォールバック圧縮、ゼロネットワーク |
| `tests/agent/middlewares/test_summarization_trigger.py` | 3 | 登録契約（テスト固定ウィンドウ）: `MAIN_LLM_MAX_TOKEN = 65 536` → トリガー閾値 `52 428`; 低トークン通過 |
| `tests/agent/middlewares/test_summary_prefix_semantics.py` | 15 | アンチゴースト不変条件: reference-only プレフィックス、最新ユーザーメッセージ優先、話題の重複、逆信号、非指示的セクション見出し、静的フォールバック、turns-as-DATA、時間アンカー、逐語ユーザーメッセージのアンカー + 圧縮継承 |
| `tests/agent/middlewares/test_summarization_comprehensive.py` | 143 | レガシー深層スイート: カットポイント/予算、FIFO 上限、フォールバック、プルーン/ターゲット切り詰め、劣化 |
| `tests/agent/middlewares/test_e2e_summarization.py` | 7 | フルグラフ密閉 e2e: 実 `create_agent` チェーン（主モデルはキャプチャスタブ、補助モデルは失敗スタブ）が静的フォールバック経路を駆動; ゼロネットワーク、ウィンドウ 32 000（縮小）、MAIN_LLM 設定欠落時はスキップ |
| `tests/agent/middlewares/message_persistence/` | 31 | 境界 + ツール返却の増分フラッシュ: 各メッセージちょうど 1 回、境界をまたいで重複なし、永続ウォーターマークによる再起動リプレイで行数不増、同期 + 非同期フック、session_id 欠落スキップ、HITL 拒否ペアの再装着、フィルタ意味論; さらに T1/T2/T3 圧縮経路のゼロ書き込み証明と、要約ペア（両半分）のゼロ書き込み証明 |
| `tests/agent/middlewares/test_compression_background_reviews.py` | 2 | 圧縮時バックグラウンドレビュー ディスパッチ: memory review + skill review が compact 経路から発火、カットなし圧縮は何もディスパッチしない |
| `tests/context_engine/store/test_persisted_message_ids.py` | 3 | 永続ウォーターマークストア: 冪等なマーキング、セッション分離、セッション削除時のクリーンアップ、空入力の no-op |
| `tests/context_engine/store/test_interrupt_marker_approach.py` | 11 | マーカー意味論: 要約ペアは後続の圧縮でも生存; FACT C フィクスチャ（ウィンドウ 26 000 → usable 10 000、切り詰め線 7 000） |

プロセス分離フルスイート（`uv run python tests/run_tests_split.py`）は CI で合格します。各グループの正確な合計は runner が出力します。

## ⚠️ 正直な限界

- **ModelDownshift は切替時フックではなく、次の pre-request チェックで実行されます。** モデル override（context window 込み）はターン境界で反映され、続く T1/T2 が小さいウィンドウを見て必要なら圧縮します。
- **Microcompact が LLM 要約を先取りすることがあります。** 古いツール結果の削除だけで履歴が保持予算以下になると、compact 経路はスキップされ、memory review も発火しません（メッセージは破棄されていないため）。
- **`compact_now` はツールであり、クライアントコマンドではありません。** ユーザーの要求時にモデルが呼びます。入力欄に `/compact` コマンドはありません。
- **末尾保持は予算ベースであり、メッセージ件数ではありません。** 保持予算は `PRESERVE_RATIO` × ウィンドウを [2 000, 15 000] にクランプし、ルーターの `TRUNCATABLE_RECENT_SKIP` マージンを加えたものです。コンストラクタは `keep` 引数を受け取りません。
- **未使用の設定キー。** `SUMMARY_TRIM_TOKENS`、`AUTO_CONTINUE_PROMPT`、`DEGRADATION_MONITOR_COUNT`、`FILE_OPS_SECTION_MAX_CHARS` は `SUMMARIZATION` TypedDict に定義されていますが消費者がなく、`summarization/core.py` からもインポートされません。実際に使われる切り詰めキーはトークン単位の `MAX_TOOL_OUTPUT_TOKENS`、`AGGRESSIVE_TRUNCATE_TOKENS`、`SUMMARY_TOTAL_MAX_TOKENS` です。文字単位の旧キーは互換性/テスト専用です。
- **TTL レジストリは本番に接続されていません。** `record_first_seen` / `select_expired` / `truncate_expired`（および `PRUNE_TTL_SECONDS`、`TTL_REGISTRY_MAX_ENTRIES`）を消費するのはテストだけです; ミドルウェアはもっぱら `truncate_to_budget` を使います。`agent/` 全域の grep でも TTL トリオの本番呼び出し箇所は見つかりません。レジストリは揮発性でもあります（インメモリ、`tool_call_id` キー、再起動で喪失）。
- **残存するが不活性なコード。** `_preemptive_check`（overflow.py:148）と `_preemptive_truncate`（compression.py:420）は参照専用です: これらが実装する 2 バンドの先取りに到達する本番呼び出し箇所はありません。
- **推定器はトークナイザではなく、3 段階のトークナイザフリー・ヒューリスティックです。** API 報告使用量があれば T1 がそれを返し、T2 が CJK 対応ヒューリスティック（CJK 文字は `CHARS_PER_TOKEN_CJK = 2`、それ以外は `CHARS_PER_TOKEN = 4`）、T3 のレガシー `len // 4` は T2 の純 ASCII 退化ケースです。意図的に決定論的（再現可能なテスト、安定した予算）です; `CHARS_PER_TOKEN_CJK = 2` は中国語が 4 ではなく 1–2 字/トークンに近いことを反映しています。
- **報告値が勝つ場所。** T3 だけが報告使用量駆動のトリガーです（`compute_pressure` は max を取る）。T1/T2 のルート判定は推定駆動です（推定値 + システムプロンプトのオーバーヘッドのみ）; レガシーの `_check_trigger` 節フォールバックは `max(ローカル推定値, 報告値)` を使います。
- **T3 は返される応答を決して変えません。** T3 ディスパッチの永続効果はツール結果のその場での切り詰め（メッセージオブジェクトはグラフ状態と共有）とアンチスラッシングの帳簿記録だけです; T3 の compact ルートの `request.override` はローカルであり、元の応答が常に返ります。T3 本体全体が fail-open です。
- **T4/T5 は設計上アンチスラッシングマトリクスを迂回します** —— それが「強制」の要点です。`MAX_OVERFLOW_RETRIES (3)`（T4/T5 共有の単一カウンタ、ターンごとにリセット）を超えるか、強制圧縮ステップ自体が失敗すると、元のプロバイダ例外が伝播します（決して飲み込まれず、圧縮エラーで置き換えられることもありません）。
- **圧縮は fail-open です。** `_apply_compression` 内のどんな例外もログに記録され、飲み込まれます; ターンは圧縮されていない履歴のまま進行します。
- **静的フォールバックはヒューリスティックです。** キーワードベースの決定/完了分類と生のツール引数からのパス抽出はベストエフォートです; セクション骨格は保証されますが、コンテンツ品質は保証されません。
- **構造化ティアが `json_mode` なのは設定済みエンドポイントがそれを要求するためです。** `glm-5.3-flash`（openai 互換）は `with_structured_output` の関数呼び出しを発行せず、デフォルトの function-calling ティアは Pydantic 解析エラーになります; `_structured_runnable` は `method` 引数を受け付けないプロバイダー向けに引数なし呼び出しへ退避し、残りは `json_repair` と free-form ティアがカバーします。コード層 cap とレンダラーが出力形状を保証します。
- **`_SUMMARY_PREFIX`/`_SUMMARY_SUFFIX`/`<summary>` タグ/`lc_source="summarization"` は荷重を支える正確な文字列です。** 後続ターンのチェイニング（`_extract_previous_summary`）、プルーン停止条件、全テストスイートがこれらを文字通り照合します —— 軽々しく言い換えないでください。
