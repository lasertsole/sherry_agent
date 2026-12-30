# DeepSWE 优化里程碑

- 日期：2026-12-20
- 状态：已实现的降本方法已移出本文（角色合并、链复用、P1/P2/P3、boost 等均已有独立计划）；本文保留基线与目标
- 背景：DeepSWE 实测中 Sherry 单题 token 量 9M–61M、成本 $0.07–$0.48，明显高于公开 ZCode / Claude Code 单题均值（约 2.5–2.8M token、$0.03–$0.05），但 cache hit 已达 97–99%；真正的放大器是 TaskFlow 每个 step 新建子代理、串行步骤重复探索、每次模型调用携带较大上下文，以及输出/报告重复。
- 依赖：无（`dfa5f265` 已修复 DeepSeek Flash 定价与 cache token 重复计费，可作为成本测量基线）。

## 0. 现状与基线（DeepSeek Flash off-peak 口径）

| 题 | 结果 | 子代理 | 模型调用 (main/sub/total) | 总 token | cache hit | 合计成本 | harness 改进项 |
|---|---|---:|---:|---:|---:|---:|---|
| actionlint | 55/55 | 1 | 187 | 14.5M | — | $0.125 | 基线 |
| aiomonitor | 51/53 | 1 | 124 | 9.0M | — | $0.071 | 基线 |
| adaptix | 44/44 | 7 | 631 | 61.0M | — | $0.483 | +子 Agent 任务锚点(压缩后重注入原始任务防漂移) |
| anko-default | 2/2 | 6 | 422 | 36.1M | — | $0.458 | （同 adaptix） |
| anko-typed (run3) | 9/9 | 8 | 420 | 27.7M | — | $0.423 | +planner 修复(`850ec0f8`) |
| 第 8 题 arcane-drift | 82/82 | 9 | 230/408/638 | 48.2M | 97.29% | $0.464 | 角色合并前(旧 general 角色) |
| 第 9 题 arktype-refs | 25/25 | 4 | 142/264/406 | 32.8M | 96.9% | $0.401 | MainContinuation 合并与重复验证消除后 |
| 第 10 题 awilix-init | 24/24 | 3 | 268/159/427 | 35.8M | 98.25% | $0.309 | Run 级累计迭代预算后 +completion coalescing +验证步骤合并(`cec432ec`) |
| 第 11 题 bandit-cache | 88/88 | 5 | 152/438/590 | 35.6M | 96.89% | $0.427 | 角色合并(executor/explore) +链复用 |
| 第 12 题 bandit-taint | 66/66 | 4 | 60/255/315 | 19.4M | 94.76% | $0.331 | 链复用写死开启 + TerminalGate（8 次写/5 次 grep 拦截） |
| 第 13 题 bandit-nosec | 69/69 resolved | 2（报告 4 条重复） | 5/50/55（报告 5/54/59） | 9.26M（输入 9.12M / 输出 0.13M） | 94.40% | $0.1959 | 边界语义引导(`78db8945`/`794d5540`) + checklist 32 条 + notes 持久化(`e5c56267`) |
| 第 14 题 boa-eval-cancel | 17/17 resolved | 5（报告 6 条重复） | 14/338/352（报告 14/437/451） | 82.03M（输入 81.56M / 输出 0.47M） | 98.21% | $3.543 | 持久化 notes + thread hint；6 step 全自动串行；main `wait_all` 600s 自循环已修(`dbb2da40`/`da5171c8`) |
| 第 15 题 cattrs-partial | 69/69 resolved | 4（6 run；链复用 2 次） | 11/251/262（成本口径；diagnostics 88/613/701） | 31.14M（输入 31.14M / 输出 0.31M） | 97.06% | $0.4145 | 硬约束传播 + 链复用 + 否定约束误判修复(`22ad3edb`)；首次运行因 planner 非 JSON 返回失败；cleanup 延迟修复(`221aba52`) |
| 第 16 题 clack-async-autocomplete | 81/82 F2P、643/643 P2P；未 resolved | 2（5 step；链复用 2 会话） | 52/34/86 | 12.48M（输入 12.48M / 输出 0.142M） | 94.69%（子代理 93.62%） | $0.2202（main $0.0247 / 子代理 $0.1955） | 结构化证据门(`8a573dd9`) + creator flow 盖章(`71478fb6`)；两次重跑 F2P 78/82→80/82→81/82；证据门已通过，剩余 1 个 F2P 为模型补丁 AbortController 语义、finish 停在 Phase2 的 commit 指令冲突 |
| 第 17 题 claude-code-by-agents | 2/7 F2P、31/31 P2P；未 resolved | 1（2 step；链复用 1 会话 / 2 run） | 29/53/82（成本口径；diagnostics 100/190/290） | 11.66M（输入 11.66M / 输出 0.106M） | 97.5%（子代理 97.01%） | $0.1415（main $0.0267 / 子代理 $0.1148） | task-anchor 状态快照写入/清理生效，重建分支未触发；2 步线性无 join（`join_handoff=0`）；失败为模型补丁缺 context 与 unknown-agent 早停 |
| 第 18 题 cliffy-config | **37/37 F2P、451/451 P2P；resolved** | 2（2 step；step-2 rollover 新会话） | 55/75/130 | 20.61M（输入 20.61M / 输出 0.152M） | 97.09%（子代理 96.92%） | **$0.2409**（main $0.0243 / 子代理 $0.2165） | 线性链 `chain:step-1` + `chain_max_tokens` rollover；看板队列/跨卡共享未触发（0 次 board 工具，无 kanban 表） |
| 第 19 题 csstree-shorthand | 78/79 F2P、16715/16715 P2P；未 resolved | 2（3 step；2 个 child session，step-2/3 复用） | 13/96/109 | 20.77M（输入 20.77M / 输出 0.211M） | 97.04%（子代理 96.39%） | $0.2793（main $0.0364 / 子代理 $0.2429） | 0 次 code-intel 调用（退役后实际子工具面 33 个）；3/3 step done 但 flow 留 running（main 自验证循环 HALT 两次）；唯一失败为 planner 写死 outline longhand 顺序 color/style/width（仓库 mdn-data 为 width/style/color），后续 `5e98ed8d` 已修 |
| 第 20 题 dasel-html | **146/146 F2P、1012/1012 P2P；resolved** | 2（2 step；2 个 child session） | 89/34/123（main AI 消息 / 子代理 iterations；成本报告 main 口径 1/34/35 失真；diagnostics 110/546/656） | 25.38M（输入 25.38M / 输出 0.182M） | 96.12%（子代理 95.06%） | **$0.3305**（main $0.0491 / 子代理 $0.2815） | 一次性强制抽取产出 2 个技能（judge quality 9/10、grounded/reusable）；reuse arm AI 调用 89→51、工具 94→58、1400→451.8s（省 38 轮/36 工具/948.2s），但 144/146 F2P（nested list implicit li 2 项失败）；PTC prefill 打开但编译跳过（子代理写盘路径 bug），LDW 0 次触发；运行后修复 `b207979d`（project_dir 归一化 + 技能回顾并发串行）、`af2f1d2a`（LDW flow 回退） |

关键事实：

- 子代理成本占比 54–87%（除 task10 外均 >70%）；子代理贡献绝大部分 cache miss。
- 输出 token 约占账单 35–38%；cache hit 只占 23–34%；单纯压缩上下文（破坏 prefix cache）不是优先项。
- code-intel 工具在所有题中 0 次调用；相关 agent 面工具已于 2026-12-27（`608ac225` / `68468690`）退役，仅保留 `CodeIndexer` 等库代码供 `code_wiki` / graph 与测试使用。
- task10 是目前最优 case（$0.309，completion coalescing 生效，child 调用降 40%）；但仍未达 ≤$0.30 目标。
- 第 13/14/15 题均已 resolved；第 16 题最新重跑 81/82 F2P（P2P 643/643）、成本 $0.2202、未 resolved（剩余为模型补丁语义与 eval commit 指令冲突，非成本/证据门问题）；第 17 题（`claude-code-by-agents-recursive-delegation`，`20261227_112729`，dev `a7a4b15a`）2/7 F2P、31/31 P2P、未 resolved，耗时 927.2s，成本 $0.1415（当前最低；main $0.0267 / 子代理 $0.1148，子代理占 81.1%），token 11.66M（输入 11.66M / 输出 0.106M），cache hit 97.5%（子代理 97.01%），探索率 59.6%，子代理 todo 1/1，patch 22,593 B（5 文件）。flow 为 2 step 线性链（链复用同一 child session `f00a779c…`，run `7d9ebfbb…` → `27058d33…`；无 join，`join_handoff events=0`，汇聚效果仍未实测）。task-anchor 状态快照 `subagent_current_task` 在两个 step 均写入并在结束清理，checkpoint 两条任务消息分别带 `task_run_id`/`task_step_id` 元数据；5 次 T2 `compact_only` 压缩中当前 anchor 一直在保留窗口内，走的是“已存在不重复注入”分支，`task_snapshot=True` 重建分支本次未触发。5 个 F2P 失败均来自模型补丁两处实现错误（续跑缺 `ProviderChatRequest.context` 4 个、unknown-agent 提前 return 1 个），修复补丁后本地完整 verifier 7/7 F2P + 31/31 P2P、resolved=True，非 Sherry 产品问题；首跑 `20261227_105751` 因 `/tmp` 7.7G tmpfs ENOSPC 失败，改用大盘 workroot 重跑成功。第 18 题（`cliffy-config-file-parsing`，`20261227_141215`，dev `eb7cda2f`）**resolved=True**，37/37 F2P、451/451 P2P，耗时 1123.1s，成本 $0.2409（main $0.0243 / 子代理 $0.2165），输入 20.61M / 输出 0.152M token，cache hit 97.09%（子代理 96.92%），prefix breaks 0，子代理 todo 2/2，experience extraction fired；2 步线性 flow `cliffy-config` 均 done：`step-1` 为 head，`step-2` 因 `chain_max_tokens=5M` 触发 rollover 新起 child session，原 head 会话进入 `chain_retired_session_keys`。新增看板队列/跨卡共享在本题未触发（main/child 均 0 次 `board_*` 调用，sandbox `registry.db` 无 `kanban_*`/`task_attachments` 表，run 的 `board_id`/`board_task_id` 为空），本题实际验证的是常规 TaskFlow + Todo + Subagent 路径。第 19 题（`csstree-shorthand-expansion-compression`，`20261227_150550`，dev `608ac225`）78/79 F2P、16715/16715 P2P、未 resolved，耗时 1316.5s（报告 aggregate 1330.4s），成本 $0.2793（main $0.0364 / 子代理 $0.2429，子代理占 87.0%），输入 20.77M / 输出 0.211M token，cache hit 97.04%（子代理 96.39%），prefix breaks 0，子代理 todo 2/2（7 次调用），patch 55,856 B（7 文件，含 2 个临时 `tmp_*.mjs`），延续链复用（2 个 child session，`32243cdb…` 执行 step-2/3），子工具面实际 33 个工具、0 次 code-intel 调用；本题无可比同题成本基线（旧 `20261125_222727` 为 0/79、14.6s 无效早退）。唯一 F2P 失败是 `Lexer#compressShorthand` 的 `outline` 压缩期望 `2px dashed blue`、实际 `blue dashed 2px`：planner 在 step-1 任务中写死 `outline -> color, style, width`，而仓库 `mdn-data/css/properties.json` 定义顺序为 width/style/color，executor 按错误任务完成；同时 main 在 `wait_all` 后用临时脚本自验证，因 `TerminalGate` 把 `node -e` 中的 `=>` 误判为输出重定向并反复重跑相同命令，触发 ToolGuardrails HALT 两次，3/3 step 虽 done 但未调 `taskflow_finish`，flow 留 `running`；每次 terminal 命令还重复写入 `stale` 证据行（`tmp_probe.mjs` 280 条），后台记忆回顾 fork 也多次尝试被禁工具。以上已由 `5e98ed8d` 修复：planner/replan 禁止臆造有序契约并要求按仓库 metadata/spec/tests 校验，TerminalGate 忽略 `=>`/`>=`，shell 写入证据按 stat 指纹去重，后台记忆回顾提示与拒绝信息限定 memory-only；待用更新后代码重跑第 19 题验证。 第 20 题（`dasel-html-document-format`，`20261227_190558`，dev `07dcd719`）**resolved=True**：146/146 F2P、1012/1012 P2P，耗时 1400.0s（A/B aggregate 1885.3s），成本 $0.3305（main $0.0491 / 子代理 $0.2815），输入 25.38M / 输出 0.182M token，cache hit 96.12%（子代理 95.06%），prefix breaks 0，2 个 child session、无链复用/跨卡/看板触发，patch 35,140 B（`cmd/dasel/main.go` + `parsing/html/{reader,writer}.go`）。本次在 WSL 临时绕过硬编码 generalizability 预检（仅本次、跑完已还原，不提交）强制抽取成功：产出 `dasel-parsing-format-notes` 与 `format-adapter-implementation` 两个可读技能，judge quality 9/10、grounded/reusable=true；`--skill-eval` reuse arm 被 `skill_view` 载入，AI 调用 89→51、工具 94→58、耗时 1400.0→451.8s（省 38 轮/36 工具/948.2s），但 reuse 仅 144/146 F2P（`TestHTMLComplexImplicitClosing` 的 nested list implicit `li` 2 项失败，resolved=False）。本次运行暴露并修复 3 个 bug：a) TaskFlow 子代理 `writable_dirs` 用带 `agent:main:session:` 前缀的 requester key 读不到 PROJECT_DIR，回退成仓库根导致 `write_file`/`patch_file` 被拒、子代理改走 `python_repl` 并连带使 PTC 编译跳过（`b207979d` 归一化读取 + 回归测试）；b) 计划完成 hook 与 eval force 并发触发 `_run_skill_review`，两份 review 同时改写技能树（`b207979d` 增加 per-session in-flight 串行并移除 force 的锁清除，回归测试覆盖）；c) `workflow_replay` 在 flow 存在但无 todo 绑定时报 `no plan identity`（`af2f1d2a` 回退到会话最新非 superseded flow）。修复后 WSL `tests/full/test_ptc_replay_e2e.py`、LDW 单测与真实 `tests/full/test_ldw_real_plan_e2e.py`（4/4，含真实 LDW 重放/零调用重复/降级/修复）全部通过。第 13/14 轮 cost 口径仍有 `subagents_usd=0` 和链复用重复 run 汇总 bug，表中 main/sub/total 与 token 已按 unique session 去重（括号内为报告原始口径）。第 14 题 $3.543 / 82.03M token 明显偏高，主因是 main 在 `wait_all(timeout_seconds=600)` 之间反复用 terminal 自验证（190 条 AI 消息、168 次 terminal、约 17.1M input token、17 WARN/7 BLOCK/1 HALT），已由 `dbb2da40` + `da5171c8` 修复：`wait_all` 默认按最大 spawn 深度关键路径计算且为上限，显式内部 timeout 夹在 depth-1 关键路径下限与默认上限之间。

## 1. 目标

- 在不降低 DeepSWE 解题率的前提下：
  - **成功题平均成本**从 $0.356 降到约 **$0.25–$0.30**（目标 -20%~-35%）；
  - 多 step 任务总模型调用次数下降 **≥30%**；
  - 子代理成本占比从 54–86% 降到 **<45%**；
  - 保留多代理并行/隔离能力：真正独立的探索/实现分支仍可并行，不强制单代理。

## 2. 测试与验收

- 回归：
  - `uv run --no-sync pytest -q tests/agent/tools/taskflow tests/agent/tools/subagent -m "not llm_e2e"`
  - `uv run --with ruff ruff check . && uv run --with ruff ruff format --check .`
  - `uv run --no-sync basedpyright agent/ models/ config/`
- Eval 验证（按需重跑，不默认全跑）：
  - 目标：actionlint/adaptix/anko resolved 不下降，aiomonitor ≥51/53；
  - 成本：resolved 题平均 ≤$0.30；子代理成本占比 <45%；总模型调用下降 ≥30%；cache hit 不下降、prefix_breaks 仍为 0；
  - 若仅成本降但 solve rate 下降，回退/收紧该改动。

## 3. 第 9 题重跑对比（2026-12-22，最新 dev `84a32ab0`）

用当时最新 dev 默认配置重跑第 9 题（链复用当时未开启；该开关后续已在 `12cf2a7d` 移除并写死开启），结果 **23/25 F2P、1679/1679 P2P、resolved=False**（失败为两个递归 `$defs`/`$ref` 测试），耗时 **2750.8s**。本轮累计包含角色合并、iteration budget +30、任务/角色消息分离等变更，非单一变量对照。

| 指标 | 原 task9 | 重跑 | 变化 |
|---|---:|---:|---:|
| 结果 | 25/25 F2P, resolved | 23/25 F2P, unresolved | -2 F2P |
| 耗时 / 步数 / child 数 | 1877.2s / 4 / 4 | 2750.8s / 8 / 8 | +46.5% / +4 / +4 |
| 模型调用 (main/sub/total) | 142/264/406 | 209/464/673 | +65.8% |
| 工具调用 (main/sub/total) | 147/292/439 | 207/520/730 | +66.3% |
| 输入 / 输出 token | 32.76M / 0.255M | 52.25M / 0.371M | +59.5% / +45.2% |
| cache hit / miss input | 96.90% / 1.014M | 97.69% / 1.208M | +0.79pp / +19.1% |
| 总成本（主/子） | $0.4005 ($0.060/$0.340) | $0.5567 ($0.080/$0.477) | +39.0% |
| 探索调用 / 探索率 | 291 / 66.29% | 545 / 74.97% | +87.3% / +8.68pp |
| 读取 `json.ts` 的 child | 4 个 (26 次 read) | 7 个 (14 次 read) | 4 → 7 |
| 实现步首次编辑前探索 | 2 步合计 59 | 5 步合计 126 (12/14/38/28/34) | +113.6% |
| 改动文件 / patch 大小 | 1 / 23,952 B | 14 / 366,405 B | +13 / +1430% |
| rg / grep | 147 / 0 | 250 / 0 | rg +70.1% |
| prefix breaks / 经验提取 | 0 / skipped | 0 / 1 skill | — / 产出 |

结论：**重复探索仍然存在且更分散**——新 planner 拆出 5 个实现 child 各自冷启动，7/8 个 child 都读取同一个 `json.ts`，实现步骤首次编辑前探索合计从 59 翻倍到 126 次；同时改动膨胀到 14 个文件、patch 366KB，成本 +39%，并出现 2 个递归 `$ref` 回归失败。单纯的模式标签/任务消息分离没有消除跨 step 重复探索。

## 4. 第 9 题链复用开启后重跑（2026-12-22，dev `451110ec`；`12cf2a7d` 后写死开启）

本次重跑开启链复用（`451110ec` 将默认值改为开启；随后 `12cf2a7d` 将链复用写死开启并移除开关），结果 **25/25 F2P、1679/1679 P2P、resolved=True**，耗时 **1393.4s**。注意：报告里的 diagnostics 会把被链复用的同一 session 按 run 重复计一条（subagent 行重复），原始 `total_model_calls=465` / `total_tool_calls=475` 是重复口径；下表使用日志与唯一 session 去重后的实际值。

| 指标 | 原 task9 | 链复用开启重跑 | 变化 |
|---|---:|---:|---:|
| 结果 | 25/25 F2P, resolved | 25/25 F2P, resolved | 保持全通过 |
| 耗时 / 步数 / child 数 | 1877.2s / 4 / 4 | 1393.4s / 3 / 2 | -25.8% / -1 / -2 |
| 模型调用去重 (main/sub/total) | 142/264/406 | 89/227/316 | -37.3% / -14.0% / -22.2% |
| 工具调用去重 (main/sub/total) | 147/292/439 | 96/231/327 | -34.7% / -20.9% / -25.5% |
| 输入 / 输出 token | 32.76M / 0.255M | 26.37M / 0.205M | -19.5% / -19.8% |
| cache hit / miss input | 96.90% / 1.014M | 97.59% / 0.636M | +0.69pp / -37.3% |
| 总成本（主/子） | $0.4005 ($0.060/$0.340) | $0.2953 ($0.045/$0.250) | -26.3% |
| child 成本占比 | 84.9% | 84.8% | 基本持平 |
| 探索调用 / 探索率（去重） | 291 / 66.29% | 181 / 55.35% | -37.8% / -10.94pp |
| main / sub 探索率 | 70.07% / 64.38% | 43.75% / 60.17% | -26.32pp / -4.21pp |
| 读取 `json.ts` 的 child | 4 个 (26 次 read) | 2 个 (7 次 read) | 4→2 / 26→7 |
| 被 ≥2 个 child 读取的文件 | 8 个 | 1 个（仅 json.ts） | 8→1 |
| 改动文件 / patch 大小 | 1 / 23,952 B | 7 / 22,004 B | +6 / -8.1% |
| rg / grep | 147 / 0 | 109 / 0 | rg -25.9% |
| TaskFlow 调用 / continuations | 7 / 3 | 5 / 2 | -2 / -1 |
| cache min / final | 0.8771 / 0.9988 | 0.7967 / 0.9905 | 下降但无 prefix break |
| prefix breaks / 经验提取 | 0 / skipped | 0 / skipped | 保持一致 |

重复探索结论：**明显缓解但未完全消失**。链复用把 step-1→step-2 合并到同一个 child session（head→intermediate，generation 1→2），step-2 直接在既有上下文继续；只有 step-3 join 节点新建了第二个 child session，它仍重新 `read_file` `json.ts` 5 次、`composition.ts` 3 次并做 13 次首次编辑前探索。跨 child 重叠读取文件从 8 个降到 1 个、`json.ts` 的 child 读取从 26 次降到 7 次；成本降到 **$0.2953（≤$0.30 目标）** 且恢复 25/25 全通过。

## 5. 第 12 题实测指标（2026-12-22，bandit-interprocedural-taint-checks，TerminalGate）

运行在最新 dev `a10f578e`（链复用写死开启、TerminalGate 文件写拦截生效）上执行，结果 **66/66 F2P、293/293 P2P、resolved=True**（旧基线 65/66、949s），耗时 **1245.9s**；6 个 step、4 个 child session（step-1→step-2 复用 `d2fda5d3`，step-5→step-6 复用 `eebbc498`；step-3/step-4 为分支新会话）。

| 指标 | 值 |
|---|---:|
| 模型调用（诊断去重 main/sub/total） | 60 / 255 / 315（报告原始 total=456，复用 session 按 run 重复计） |
| 工具调用（去重 main/sub/total） | 68 / 280 / 348（报告原始 total=521，同上重复口径） |
| 输入 / 输出 token | 19.18M / 0.209M |
| cache hit / miss input | 94.76% / 1.005M |
| 总成本（main/child） | **$0.3307**（$0.0195 / $0.3112；child 94.1%） |
| 成本拆分 hit/miss/output | $0.0545 / $0.1507 / $0.1254 |
| 探索调用 / 探索率（去重） | 194 / 55.75% |
| 改动文件 / patch 大小 | 15 / 84,308 B |
| rg / grep | 97 / 0 |
| TerminalGate 拦截 | 8 次文件写（5 次 `>`、1 次 `echo >`、2 次 `rm`）+ 5 次 grep |
| 经验提取 | 产出 2 个 skill（`static-analysis-plugin-authoring` + `bandit-plugin-api.md`） |

结论：TerminalGate 实际拦截了 8 次终端写操作，主 Agent 与子 Agent 随后均改用 `write_file`/`patch_file`；任务仍以 66/66 全通过，较旧基线（65/66）提升 1 项且未出现写绕过。

## 6. 第 12 题第二次重跑（2026-12-22，`06e1cf18`；CodeIntel 预建索引后）

在 CodeIntel 预建索引 + TerminalGate rg nudge 版本上重跑第 12 题（`20261222_235325`），结果 **60/66 F2P、293/293 P2P、resolved=False**，耗时 **519.3s**。预建索引成功（194 files / 726 symbols，0.2s），rg nudge 进入上下文，但子代理仍 0 次调用 code-intel。

| 指标 | 值 |
|---|---:|
| 结果 | 60/66 F2P、293/293 P2P、resolved=False |
| 耗时 / child session | 519.3s / 3 |
| 输入 / 输出 token | 12.39M / 125.7k |
| cache hit | 95.17% |
| 总成本（主/子） | $0.2006（$0.0467 / $0.1539） |
| rg / code-intel | 52 / 0 |
| 改动文件 | 14（含 6 个测试路径） |

失败根因不是超时：`wait_all` 只等待当时已派发的 step-1 就返回，而 auto-resume 已派发 step-2/3；主 Agent 因此自行实现并随后 `taskflow(action="cancel")` 取消自动派发的步骤。该问题已在 2026-12-22 的 `fc60abce` / `23bde9ef` 修复：`wait_all` 改为等待整条 flow（跟随自动派发波次与 retry 替换），`replan` / `update_steps` 自动派发新 ready steps，整套文档/提示词/schema 同步更新；子 Agent 的 `todo` 引导也已加强（`ALWAYS`；EXPLORE 模式追踪文件/符号），并新增 `cost_summary.subagent_todo_usage` 与每题 `subagent_todo=used/total` 指标。第 13 题用于验证这些改动。

## 7. 第 13 题实测指标（2026-12-23，`bandit-structured-nosec-directives`，wait_all / todo 引导验证）

运行在 dev `c8b4b45d`（整流程 `wait_all` + `replan`/`update_steps` 自动派发 + 子 Agent 强化 todo 引导 + CodeIntel 预建索引）上，结果 **67/69 F2P、280/282 P2P、resolved=False**，耗时 **1386.2s**；5 个 step 全部 `done`、5 个 child session，`taskflow_finish` 通过，**未调用手动 dispatch 或 cancel**（`taskflow_calls=4`：plan → wait_all → wait_all → finish）。

| 指标 | 值 |
|---|---:|
| 结果 | 67/69 F2P、280/282 P2P、resolved=False |
| 耗时 / step / child session | 1386.2s / 5 / 5 |
| 模型调用（诊断 main/sub/total） | 81 / 231 / 312 |
| 工具调用（诊断 main/sub/total） | 86 / 237 / 323 |
| 输入 / 输出 token（合计） | 19.55M / 262.5k（main 8.70M/103.2k；children 10.85M/159.3k） |
| cache hit / prefix breaks | 95.96% / 0 |
| 总成本（按 token 表估算，main/children） | **$0.3321**（$0.1007 / $0.2314；child 69.7%） |
| `wait_all` 行为 | 第 1 次等待 600.0s 超时后继续等待整条 flow；第 2 次 314.2s 后 flow 全部完成；无波浪式提前返回 |
| 子 Agent todo 使用 | **2/5 (40%)**，总 10 次调用（child `4fce2d54` 7 次、`c2e845dc` 3 次）；main todo 12 次 |
| 链复用 | 0 次复用：step-4 的累计依赖 `[step-1, step-2, step-3]` 让 step-1/2 出度 >1，拆散前三条链；step-4→step-5 因 c2e 输入 5.6M 超过 `chain_max_tokens=5M` 滚动到新会话 |
| 改动文件 / patch 大小 | 4 / 39,593 B（仅源文件，无测试改动） |
| rg / grep / code-intel | 27 / 0 / 0 |
| 失败项 | 4 个 hidden 测试：跨语句行 region union；specific region / next-line / union 计入 `skipped_test` 的 metrics 断言 |

结论：`wait_all` 整流程语义和自动派发在真实任务中生效，5 个 step 全部自动推进完成，主 Agent 不再自行实现或取消步骤；子 Agent todo 引导把采用率提升到 2/5（长链路子 Agent 均有使用）。仍有两个待改进点：(1) 累积祖先依赖导致链复用为 0，应执行 `计划_TaskFlow规划约束与链复用质量防线_20261222.md` 的传递约简/依赖约束；(2) 4 个失败集中在 region/specific metrics 语义，需补实现。另：本轮报告生成时 `runtime_trace` 尚未接入容器 suite，`cost_summary.subagent_todo_usage` 显示为 0；随后已补上 suite 收集、state DB 回退和 ToolCallLedger 工具频率来源，后续运行会直接输出该指标。

## 8. 第 13 题失败复盘与 Agent 方改进方向（2026-12-23）

### 8.1 失败的直接原因

第 13 题 `67/69 F2P、280/282 P2P`，4 个 hidden tests 失败，集中在 `bandit/core/nosec.py` 与 `bandit/core/tester.py` 的两个语义边界：

1. **显式 selector 被误判为 blanket**（`test_069/071/073`）
   - hidden test 使用 `profile.include={"B602"}`，此时 enabled test 全集恰好只有 `{B602}`。
   - 实现以 `resolved == full_tests` 判定 blanket；`# nosec-begin B602` / `# nosec-next-line B602` 的解析集合等于 `{B602}`，于是被记为 `nosec` 而非 `skipped_tests`。
   - 正确语义：只有省略/空 selector 或字面量 `all` 才是 blanket；显式 selector 即使覆盖当前 enabled 全集也仍是 specific suppression（计入 `skipped_tests`）。
2. **`nosec-begin` 激活顺序与缩进自动结束冲突**（`test_058`）
   - `Popen(
 ... shell=True, # nosec-begin B602
)` 中，begin 在缩进参数行，下一行 `)` 缩进更小。
   - 实现在 directive 行立即 push region，下一行先执行 auto-indent-end 把 region 弹出，导致 region 从未覆盖任何行。
   - 正确语义：begin 在 `lineno + 1` 行生效；到达该行时先处理旧 region 的 auto-end，再 push 该行的 begin，并对该行计算 suppression；随后 statement-wide 检查覆盖整个多行语句。

### 8.2 Agent 方改进（按优先级）

1. **加强“验收/边界自检”提示与验证步骤**
   - 给执行 step / 验证 step 注入明确的 Edge-Case Audit：
     - 把题面每个明确约束映射到可执行断言，尤其是**受配置限制的输入**（如 profile include 只含一个 test）、**边界顺序**（directive 生效与缩进结束的先后）、**计数分类**（blanket vs specific / metrics 字段）；
     - 对题面有歧义的句子，先列出两种解释并选择更保守、更符合参考测试语义的一种，再写临时脚本验证（不修改仓库测试）。
   - 验证 step 必须读取完整原始任务（`source_task`），而不是只看前序 step 摘要；验证结果需覆盖每条验收项，而不只是“仓库现有 suite 通过”。
2. **修复链复用为 0 的规划/依赖问题**
   - 执行 `计划_TaskFlow规划约束与链复用质量防线_20261222.md`：planner 规则要求 `depends_on` 只写直接前置、禁止列出传递祖先；`compute_chains` 对累计祖先依赖做传递约简。
   - 第 13 题 step-4 写 `depends_on=[step-1,step-2,step-3]`，使 step-1/step-2 出度 >1，前三条线性链全被拆散，5 个 child session 全冷启动；修复后应恢复 step-1→2→3 同会话链，目标把 child session 从 5 降到 ≤3。
   - step-4→step-5 因输入 5.6M 超过 `chain_max_tokens=5M` 滚动到新会话；后续可评估在长链上结合压缩/阈值调优，但先改链切分，避免用调阈值掩盖虚假依赖问题。
3. **子 Agent todo 引导：先观测，再决定是否加中间件 nudge**
   - 已把 `## Task Tracking` 加强为 `ALWAYS` 并加入 EXPLORE 说明；第 13 题采用率 **2/5 (40%)**，长链路 child（`c2e845dc`、`4fce2d54`）已使用。
   - 后续连续 2–3 题继续观察 `cost_summary.subagent_todo_usage.todo_adoption_rate`；若仍低于 50%，再增加 child-side 一次性提醒（多步/多轮且未创建 todo 时），避免一开始就增加上下文与调用成本。
4. **CompletionJudge / finish gate 的“边界覆盖”增强**
   - 第 13 题 CompletionJudge 5/5 `done`、finish gate 通过，说明现有 gate 只能验证“声明与证据一致”，不能发现未覆盖语义。
   - 可要求带 `expected_evidence_chain` 的步骤在 handoff 中列出 edge cases 与对应命令/输出；对“歧义语义”类任务增加一次轻量 adversarial review（或让验证 step 的 checklist 强制包含边界项），以少量验证成本换取 hidden-test 通过率。
5. **报告指标可用性**
   - 容器 suite 已接入 `runtime_trace` + `ToolCallLedger` 工具频率 + state DB 回退；后续重跑第 13 题时报告应直接显示 `subagent_todo_usage` 与每题 `subagent_todo=2/5`，不再需要从 `diagnostics` 人工反推。

## 9. 第 13 题最终结果与当前代码状态（2026-12-24）

在 `78db8945` + `794d5540`（planner/Edge-Case/CompletionJudge 边界语义引导 + 缩进 auto-close 逻辑行规则）上，第 13 题最终重跑 `20261223_232809` 已 **resolved=True**：**69/69 F2P、282/282 P2P**（351/351 tests passed），耗时 **983.5s**。

| 指标 | 值 |
|---|---:|
| 结果 | **69/69 F2P、282/282 P2P、resolved=True** |
| 耗时 | 983.5s |
| 模型调用（报告口径 main/sub） | 5 / 54 |
| 主 Agent 工具调用 | 5（search_files 1、todo 1、taskflow 2） |
| 子 Agent todo 使用 | 4/4（报告口径；含重复 run 条目） |
| 报告总成本 | **$0.1959**（`subagents_usd=0.0` 仍是成本归属口径 bug） |
| 改动 / patch | 5 文件 / 34,507 B |
| 失败测试 | 无 |

注意：本轮报告仍有 eval 指标重复/归属问题——同一 child session 在 `runtime_trace.subagents` 中按 run 重复出现（实际 2 个 unique child session、4 条 run 记录，`0188e3f3` 被重复 3 次），所以 main/sub token 与 todo 汇总需按 session 去重后看；报告末尾的 `Provider unresponsive` 是收尾阶段 provider 中断，`invalid_run=False`，不影响 verifier 全通过。此前 4 个隐藏失败（`test_058/069/071/073`）均已通过。

代码侧在 `e5c56267` 还新增了 **私有持久化 notes（`notes` / `notes_inspect`）**：按 session 保存 `APP_HOME/plan_notes/<session>/`，压缩后自动注入 4 KB `Notes thread hint`，并在 subagent 删除/会话清理时清理；用于缓解 EXPLORE 发现跨压缩丢失和跨 step 重复探索成本。下一步用第 14 题 `boa-hierarchical-evaluation-cancellation` 观察该项与最新成本表现。

## 10. 第 14 题实测（2026-12-24，`boa-hierarchical-evaluation-cancellation`）

最新 dev `94529d7a`（含持久化 notes / thread hint）上运行 `20261224_003303`，结果 **resolved=True**：**17/17 F2P、7/7 P2P**，耗时 **3090.2s**（51.5min），报告成本 **$3.543**（`main_usd=3.543`、`subagents_usd=0.0` 仍是归属口径 bug），报告 token 18.83M input / 22.1k output，main 14 / subagents 437 model calls，子 Agent todo 5/6（83.3%），无 invalid run、无 timeout、`continuation_stop_reason=plan_complete`。

| 指标 | 值 |
|---|---:|
| 结果 | **17/17 F2P、7/7 P2P、resolved=True** |
| 耗时 | 3090.2s（51.5min） |
| 总模型调用（报告口径 main/sub） | 14 / 437 |
| 报告 token | 18.83M input / 22.1k output |
| 报告成本 | **$3.543**（subagent 归属仍显示 0） |
| 子 Agent todo | 5/6（83.3%） |
| 改动 / patch | 9 文件 / 66,281 B |
| 任务编排 | 6 step 全自动（0 手动），step-3/4 链复用，共 6 child session |

耗时复盘：6 个 step 严格串行；前 4 步 child 耗时约 7.5/12.9/5.4/9.2 min，step-5 到 01:19:40 才完成（约 8min），step-6 到 01:23:20 完成；总 child/编译时间约 43min。同时 main 反复用 `wait_all(..., timeout_seconds=600)` 每 10 分钟醒一次，随后用 terminal/read_file 自己探查，主 session 累计 **190 条 AI 消息、168 次 terminal、约 17.1M input token**，触发 **17 WARN / 7 BLOCK / 1 HALT** 和多次 `PLAN CONTINUATION`；这部分与子任务并行，但显著推高耗时/成本，且 `wait_all` 显式短超时导致 main 在流程未结束时反复插入自验证循环。

对应修复：`taskflow` 模型面 schema 不再暴露 `timeout_seconds`，并在合并分发器 `_resolve` 中丢弃该参数，使 `wait_all` 只能使用 DAG 关键路径自动超时，无法被主 Agent 的 600s 参数提前唤醒；内部 `taskflow_wait_all` 仍保留直接调用参数供测试/内部使用。

## 11. 第 15 题实测（2026-12-24，`cattrs-partial-structuring-recovery`）

### 11.1 两次运行与修复

- **首次运行**：dev `79b7a30d`，run `20261224_220304`，`resolved=False`，F2P **0/69**、P2P 7/7，126.2s，成本 **$0.509**，patch 0 B。
  - `taskflow_plan` 在 1.39s 后返回 `Error: plan generation failed (ValueError: planner returned no JSON array)`；没有创建 flow，也没有子代理。
  - 主 Agent 退化回手动 `terminal`/`read_file` 探索，随后陷入同一 terminal 结果重复循环；ToolGuardrails 先 WARN 后 BLOCK，连续 3 次无视 BLOCK 后 circuit breaker HALT；续跑后再次进入同一循环。全程未编辑任何文件。
  - 用同一份 session prompt 本地复现 planner：正常返回合法 JSON，但它暴露了新 `_plan_guard` 的误判：步骤任务中的否定句 `Do not run git commit` / `Do not modify test files` 被当成“要求 commit / 修改测试”，合法 plan 会被误拒并触发一次重试后 fail-closed。
  - 修复提交 `22ad3edb`：`_plan_guard` 改为按子句识别否定约束；`taskflow_plan` / `taskflow_replan` 对非 JSON 响应各增加一次重试。TaskFlow 全量测试 1755 passed，ruff/basedpyright 通过。
- **重跑**：dev `22ad3edb`，run `20261224_221627`，`resolved=True`，F2P **69/69**、P2P **7/7**，耗时 **2395.0s**（39.9min），成本 **$0.4145**（main $0.0336 / subagents $0.3809），patch **38,559 B**，改动 4 个文件（`docs/cattrs.rst`、`src/cattrs/__init__.py`、`src/cattrs/converters.py`、`src/cattrs/partial.py`，无测试文件）。

| 指标 | 值 |
|---|---:|
| 结果 | **69/69 F2P、7/7 P2P、resolved=True** |
| 耗时 | 2395.0s（39.9min） |
| 模型调用（成本口径 main/sub；diagnostics main/sub/total） | 11 / 251；88 / 613 / 701 |
| 总 token（输入 / 输出） | 31.14M / 0.310M（main 5.23M/13.0k；children 25.92M/297.5k） |
| cache hit / prefix breaks | 97.06% / 0（min_rate 0.856，compression/injection/unexplained breaks 均为 0） |
| 总成本（main/child） | **$0.4145**（$0.0336 / $0.3809；child 91.9%） |
| 主 Agent 工具调用 | 91（terminal 73、read_file 13、taskflow 2、taskflow_inspect 1、search_files 1、todo 1） |
| 子代理 | 4 unique session / 6 run / 614 tool calls；todo 2/4（50%）；19 次压缩 |
| TaskFlow | 1 次 plan，6 step 全部 done，6/6 CompletionJudge `done`；taskflow 相关调用 3 次 |
| 改动 / patch | 4 文件 / 38,559 B |

### 11.2 计划项实际生效情况

- **硬约束传播 + plan guard 生效**：6 个 step 的 task 实际带入了 “Do not run `git commit`”、“Do not modify test files”；最终未改测试、未 commit。`22ad3edb` 的否定子句修复是本次能接受合法 plan 的必要修复；本次 planner 首次返回即成功，非 JSON 重试未触发（首次运行证明该失败模式真实存在）。
- **链复用与 rollover 生效**：6 步 DAG 为线性链，`chain_max_steps=4` 切成 `step-1~4` 与 `step-5~6` 两链；实际 6 run 复用为 4 个 child session。`step-1→2`、`step-5→6` 复用同会话；`step-2→3`、`step-3→4` 因累计 session 输入超过 `chain_max_tokens=5M`（对应 session 总计 7.69M、6.15M、9.71M）滚动到新会话；`step-4→5` 为链边界。传递依赖削减无删边日志，最终 DAG 已是直接依赖链，应为 no-op。
- **Fork 压缩快照未触发**：任务无 outdegree>1 分支扇出，`prepare_fork_snapshot` 未被调用，本题无法评价该收益。
- **子代理 MessagePersistence 生效；cleanup 延迟根因已定位并修复**：4 个子代理会话都持久化了消息（97–213 条，日志有 child `message persistence: wrote ...`）。复核发现 cleanup 延迟不是单纯的 flow running 阻塞：`_start_announce_cleanup_flow` 在 announce/delivery 更新 registry 后仍把旧的 `run` 快照传给 `resolve_deferred_cleanup_decision`，两个 chain tail run（step-4 `f66198f4`、step-6 `32a4d777`）被误判为 `delivery_status=pending`；且 `delivery_*` 分支不排队重试，导致 6 个 run 的 `cleanup_completed_at` 全为 `None`、4 个子会话的 MesMemory 行全部保留。修复 `221aba52` 在 cleanup 决策前重新 `get_run(run_id)` 读取 post-announce 最新记录，并补回归测试 `test_cleanup_uses_latest_delivery_after_announce`；修复后 tail cleanup 在 delivery 完成后执行，并一并删除 `chain_retired_session_keys` 中的滚动旧会话。
- **心跳硬超时 / loop watchdog 未触发**：心跳计数正常重置，`wait_all` 正确走 `skip_heartbeat=True`；没有工具挂死到硬超时阈值，watchdog 未触发，路径未被本次运行实测。
- **Trajectory schema 并发锁**：4 个子会话及嵌套 spawn 运行期间无 `database schema has changed` / trajectory 丢事件，进程正常退出。
- **flow 停在 running 的直接原因**：所有 6 个 step 已完成，`taskflow_wait_all` 已返回 `step_statuses done=6` 并提示 `taskflow(action='finish')`；但下一轮模型调用前 `SubagentCompletionDrainMiddleware` 注入了 6 条 completion carrier 和 `[GATE] Completion blocked: verification evidence missing or failing`（证据表 67 条全为 `event=stale`、无 verification 行，`collect_evidence_summary` 为空，gate 触发）。主 Agent 转而手动验证，在一个断言脚本上反复执行同一条 terminal 命令；ToolGuardrails 3 次 blocked 后 circuit breaker HALT，始终未调用 `taskflow(action='finish')`，故 flow 停在 `running`、`no_progress_stop=True`、`continuations=2`、待办未完成。后续可单独关注 TaskFlow 收尾/主代理重复验证短路，以及 eval 容器路径下 verification evidence 未入账导致 gate 误触发的问题。

### 11.3 与历史 cattrs 运行对比

历史容器运行均失败：65/69（1648.3s）、63/69（2852.0s，harness failure）、47/69（544.1s）、62/69（3068.1s）。本次重跑是首次 `resolved=True`、首次 F2P 69/69，耗时 2395.0s 处于历史区间内（低于 2852/3068s、高于 1648s），成本 $0.4145 低于首次失败运行的 $0.509；总 token 31.14M、97.06% cache hit，19 次压缩均无 prefix break。综合看，近期 TaskFlow 规划约束/链复用/子代理解耦改动对第 15 题产生了明确正向影响，但 fork 快照与硬超时路径仍需在有对应结构的题目上单独验证。

## 12. 第 18 题实测与新增机制生效情况（2026-12-27，cliffy-config-file-parsing）

在最新 dev `eb7cda2f`（含持久看板队列、Dispatcher、跨卡共享及结构债基线同步）上运行 `20261227_141215`，结果 **resolved=True**：**37/37 F2P、451/451 P2P**，耗时 **1123.1s**，成本 **$0.2409**（main $0.0243 / subagents $0.2165；子代理占 89.9%），patch **50,148 B**（9 个文件）。

| 指标 | 值 |
|---|---:|
| 结果 | **37/37 F2P、451/451 P2P、resolved=True** |
| 耗时 | 1123.1s |
| 模型调用（成本口径 main/sub/total） | 55 / 75 / 130 |
| 总 token（输入 / 输出） | 20.61M / 0.152M（main 3.12M/10.0k；children 17.49M/141.7k） |
| cache hit / prefix breaks | 97.09% / 0（子代理 96.92%，cache min 0.867，dilution_drops=2） |
| 总成本（main/child） | **$0.2409**（$0.0243 / $0.2165） |
| 子代理 | 2 个 child session（2 step / 2 run）；子代理 todo 2/2（100%） |
| 主 Agent 工具调用 | 63（terminal 35、read_file 13、todo 8、taskflow 4、search_files 1、write_file 1、patch_file 1） |
| 诊断总工具调用 / 探索 | 349（exploration 337，探索率 67.9%，子代理调用 276） |
| 改动 / patch | 9 文件 / 50,148 B |
| TaskFlow | flow `cliffy-config`，2/2 step done，`todolist=8`，`taskflow=4`，orchestration compliant |

### 12.1 最新代码实际生效情况

- **TaskFlow 线性链与 rollover 生效**：两个 step 共享 `chain_id=chain:step-1`（`step-1` head、`step-2` tail）；`step-2` 因累计 session 输入超过 `chain_max_tokens=5M` 走 rollover，新起 child session `140040a5…`，原 head session `436efb4a…` 记入 `chain_retired_session_keys`，flow 正常 `done`（`terminal_reason=completed`）。
- **新增看板队列/跨卡共享未触发**：main 与 subagent 均无 `board_*` 工具调用；sandbox `stores/registry.db` 无 `kanban_tasks`/`kanban_events`/`kanban_dependencies`/`task_attachments` 表；两个 `subagent_runs` 的 `board_id`/`board_task_id` 均为 `None`。本题走常规 TaskFlow + Todo + Subagent 路径，不能用于评价 Board Dispatcher/跨卡功能；需要在显式创建并派发 board task 的单独场景中验证。（注：看板队列与跨卡共享功能已于 2026-12-30 整体移除，此条仅保留历史记录。）
- **其他运行事实**：`verify_phase1=0`、`taskflow_finish=0` 失败；main 端 0 次拦截，child 端有 `terminal_write_blocked`（echo/printf/rm）与 `grep_blocked` 拦截，最终仍 37/37 F2P；experience extraction 触发并产出 auto skill（`cliffy-command-notes`）。


## 13. 第 20 题实测与一次性强制抽取质量（2026-12-27，dasel-html-document-format）

在 dev `07dcd719`（含 LDW leaf prompt/技能前置适配）上运行 `20261227_190558`，开启 `--skill-eval`；抽取向 WSL 临时 patch 强制跳过 generalizability 预检（仅本次，运行结束已还原、未提交，不改变产品默认策略）。题目为 Go 项目新增 HTML reader/writer + CLI 接入。

| 指标 | 值 |
|---|---:|
| 结果 | **146/146 F2P、1012/1012 P2P、resolved=True** |
| 耗时 | 1400.0s（A/B aggregate 1885.3s） |
| 模型调用（main AI / 子代理 iterations / 合计） | 89 / 34 / 123（成本汇总 main 口径 1/34/35 失真；diagnostics 110/546/656） |
| 输入 / 输出 token | 25.38M / 0.182M |
| cache hit / prefix breaks | 96.12%（子代理 95.06%）/ 0 |
| 成本（main / 子代理） | **$0.3305**（$0.0491 / $0.2815，子代理 85.2%） |
| 子代理 | 2 个 child session、2 step；todo 2/2；无链复用/跨卡/看板触发 |
| 改动 / patch | 3 文件 / 35,140 B（`cmd/dasel/main.go`、`parsing/html/reader.go`、`parsing/html/writer.go`） |

### 13.1 抽取产出与复用 A/B

- 一次性强制抽取成功，产出 2 个技能：`dasel-parsing-format-notes`（63 行 / 4.9 KB，dasel 模块级 symptom→cause→avoidance 笔记）与 `format-adapter-implementation`（137 行 / 9.1 KB，通用格式适配流程）。accuracy judge：`quality=9/10`、`grounded_in_run=true`、`reusable=true`；内容结构清晰，包含 reader/writer 选项差异、registry/CLI 接线、实体转义、递归深度、独立 harness 验证与常见坑。
- reuse arm（`--skill-eval`）：`skill_view` 实际加载技能，AI 调用 **89→51**、工具调用 **94→58**、耗时 **1400.0→451.8s**（省 38 轮 / 36 工具 / 948.2s）。
- reuse 结果 **144/146 F2P、resolved=False**：2 项失败均为 `TestHTMLComplexImplicitClosing/nested_lists_with_implicit_li_closing`。对比 patch，baseline 的 `li` 关闭实现了 list scope boundary，而 reuse patch 退化为 flat `sameTypeSiblings` 同标签关闭；技能本身明确写了 “implement scope boundaries ... not a flat close same-tag check”，因此属于模型未按技能实现/采样差异，不是技能可读性或内容错误。

### 13.2 本次发现并修复的 bug

1. **`b207979d` — TaskFlow 子代理写盘 scope 错指仓库根**：`spawn/core.py` 用带 `agent:main:session:` 前缀的 requester key 查询 `PROJECT_DIR`，查不到后会话目录而回退到 `ROOT_DIR`，导致子代理 `write_file`/`patch_file` 被拒、只能改用 `python_repl`，并连带使 PTC 编译因证据无可用工具而跳过。已归一化 requester key，并加回归测试。
2. **`b207979d` — 技能回顾并发重复执行**：计划完成 hook 与 eval 强制抽取并发触发 `_run_skill_review`，两份 review 同时改写技能树；同时 `force_experience_extraction` 预先清除锁。已加 per-session in-flight 串行等待（`_claim_skill_review` / `_release_skill_review`），移除 force 清锁，并加并发回归测试。
3. **`af2f1d2a` — `workflow_replay` 找不到已存在 flow**：会话有 TaskFlow 但无 todo flow_id 绑定时返回 `no plan identity`。`_find_flow_id` 增加回退到会话最新非 superseded flow，并加单测。
4. **`07dcd719` — LDW leaf 适配**：leaf system prompt 改用共享 leaf-safe 段落并跳过 announce handoff JSON 契约；`build_step_prompt` 前置绑定 `skills`。文档同步清理了共享技能面与 LDW code-intel 旧描述。

### 13.3 修复后验证

- WSL：`tests/full/test_ptc_replay_e2e.py` + spawn/skill/LDW 单测：**136 passed**。
- WSL：真实 `tests/full/test_ldw_real_plan_e2e.py`（LDW 重放、同 variant 零调用、降级、修复重编译）：**4/4 passed**。
- 本地：Ruff 0.16.6、basedpyright、import-linter、dead-config、structure/assertion/verify parity、docs gates 全部通过；最新 `dev` CI `52106510055` success、Coverage ratchets `52106510081` success。
- 本次未用修复后代码重跑第 20 题；抽取质量/复用数据来自上述 `07dcd719` 运行，后续修复均已有定向单测与 PTC/LDW e2e 覆盖。
