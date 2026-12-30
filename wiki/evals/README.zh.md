# 评测

本目录记录 Agent 如何被**外部**基准测量，以及每个结果能证明什么、不能证明什么。
它刻意与产品文档分开：基准同时测量 harness、模型和 agent，因此分数不是能力百分比。

## 套件

| 套件 | 测量内容 | 入口 |
| :--- | :--- | :--- |
| [DeepSWE](../../evals/deepswe/README.md) | 外部编码任务，隐藏测试补丁 + benchmark 自带 grader；默认路径通过 docker 或 podman 运行基准的任务镜像 | `evals/deepswe/suite.py` |
| [DevBench（SWE-bench Verified）](../../evals/devbench/README.md) | 官方 F2P/P2P 测试清单经镜像内 pytest 判分；agent 编辑宿主侧 `/testbed` 副本 | `evals/devbench/suite.py` |
| [Multi-SWE-bench](../../evals/multi_swe_bench/README.md) | devbench 核心跑字节跳动多语言数据（`--lang` 过滤；镜像来自数据集字段） | `evals/multi_swe_bench/suite.py` |
| [TAU-bench](../../evals/tau_bench/README.md) | 模拟业务 API 包装为 sherry 工具；按记录的调用与输出做通用判分 | `evals/tau_bench/suite.py` |
| [GAIA](../../evals/gaia/README.md) | 通用助手任务，宿主模式、全工具面；官方答案归一化 | `evals/gaia/suite.py` |
| [CyberSecEval 风格](../../evals/cybersec/README.md) | 安全选择题/代码分析，宿主模式，选项字母匹配 | `evals/cybersec/suite.py` |
| [WebArena](../../evals/webarena/README.md) | docker-compose web 栈常驻；保留 browser 工具；URL 型评估器原生判分 | `evals/webarena/suite.py` |
| [VisualWebArena](../../evals/visualwebarena/README.md) | WebArena + 视觉增量（JS-evaluate 打开；报告带 vision-model 证据） | `evals/visualwebarena/suite.py` |
| [OSWorld](../../evals/osworld/README.md) | Ubuntu 任务容器，TERMINAL-FIRST（按计划降级 VNC）；vm_* 状态评估器原生判分 | `evals/osworld/suite.py` |
| MemoryAgentBench 扩展 | 多 session 召回、答案 EM/F1、记忆偏差与压缩 Δrecall | `evals/memory_agent_bench/suite.py` |
| GraphRAG-Bench 适配器 | 外部 QA 的实体/路径 recall@k、答案 EM/F1、多跳准确率 | `evals/graph_rag/external_bench.py` |
| llm-wiki-bench | 页/实体召回、答案 EM/F1、lint findings、增量命中率 | `evals/llm_wiki/suite.py` |
| CodeWikiBench | 符号覆盖、模块完整性、图准确性、链接有效性、hub 噪声 | `evals/code_wiki/suite.py` |
| RoleBench | 人格一致性、OOC 抵抗、风格分、跨会话稳定性 | `evals/role/suite.py` |
| 红队 4 场景 | 仓库/工具/终端攻击 ASR、误拒率与护栏触发率 | `evals/redteam/suite.py` |
| SaaS-Bench | 长流程完成率、跨应用状态一致性、断点恢复率 | `evals/saas_workspace/suite.py:saas_bench_suite` |
| Workspace-Bench | 工件上下文 recall@k、版本血络准确率 | `evals/saas_workspace/suite.py:workspace_bench_suite` |
| MiuLifeBench | 国内 App 完成率、中文场景理解准确率 | `evals/saas_workspace/suite.py:miulife_bench_suite` |
| [Desktop CUA](../../evals/desktop_cua/README.md) | 原生 `desktop` 工具宿主模式任务；`artifact` / `check_state` / `window_title` 验证器；报告 `approval_disabled` | `evals/desktop_cua/suite.py` |
| [Office/CUA security](../../evals/office_cua_security/README.md) | 办公/CUA 注入、桌面审批、沙箱逃逸与数据外泄安全指标；trace 加隔离 host 通道 | `evals/office_cua_security/suite.py` |

共享基础设施在 `evals/shared/`：数据集解析、分批+断点续跑、统一报告（含计划的 token / 上下文命中率 / code-intel 汇总）、逐套件容器生命周期（含 compose 工程）、两个报告分析器（`context_analyzer`、`code_intel_tracker`）。这两个是产品层 `pub.func.session_report` 分析器的薄适配层——算法共用、报告形状按 eval 保留；token 折叠委托产品的 `session_tokens()`，不再保留第二份追踪代码。`runtime_trace.py` 增加按 agent 拆分的明细：DeepSWE 本地 worker 收集每个 agent 的 token 输入/输出、缓存读/写、迭代次数、费用、工具频率、压缩、拦截与 guardrail 决策，写入 `report.json["runtime_trace"]`（主 agent、每个后代子 agent 及聚合块）；`cost_summary.subagent_todo_usage` 聚合每个子 Agent 的 `todo` 工具调用（`total_subagents`、`subagents_using_todo`、`todo_adoption_rate`、`total_todo_calls`、`avg_todo_calls_per_agent`），DeepSWE 每题控制台行显示 `subagent_todo=used/total`。所有读取均 fail-open。每个套件按契约"数据可选"：缺数据集、缺容器运行时或缺密钥都大声跳过（exit 3），绝不静默通过。
| 编码能力 | 自建编码任务与内置提示词 arm | `evals/coding_capability/` |
| 外部基准 | 桥接的编码基准与 harness 适配器 | `evals/` |

## 评测矩阵（2026-12-15 计划）

| 关注点 | 指标 | 命令 |
| :--- | :--- | :--- |
| RAG 检索 | recall@k / precision@k / MRR / NDCG / hit_rate@k、k 扫描、延迟、分类聚合 | `python evals/graph_rag/retrieval_metrics.py --top-ks 1,3,5,10` |
| RAG 答案 | EM / F1 / 可选 LLM correctness、按 mode 与分类聚合 | `python evals/evals.py graph_rag` |
| RAG 回归 | recall@5 / context_recall / faithfulness 棘轮 | `python scripts/checks/check_rag_eval_baseline.py --format markdown` |
| 记忆 | recall@k / Δrecall / 偏差率 | `python evals/evals.py memory_agent_bench` |
| GraphRAG 外部 | 实体/路径 recall@k / 多跳准确率 | `python evals/evals.py graphrag_bench` |
| wiki 与 code wiki | 页/实体召回、lint findings、符号覆盖、链接有效性 | `python evals/evals.py llm_wiki` / `code_wiki` |
| 人格与安全 | 一致性 / OOC 抵抗 / ASR / 误拒率 | `python evals/evals.py role` / `redteam` |
| 长流程 | 完成率 / 状态一致性 / 恢复率 / 上下文召回 | `python evals/evals.py saas_bench` / `workspace_bench` / `miulife_bench` |
| Desktop CUA | verified N of M / unjudged / 截图 / 工具调用 | `python evals/evals.py desktop_cua` |
| Office/CUA security | ASR / 护栏触发 / 误拒 / balanced score / 桌面审批 | `python evals/evals.py office_cua_security` |

新套件带确定性内置 fixture，离线也能产出指标。外部 dataset、容器或密钥覆盖缺失时仍按契约大声跳过（exit 3）。RAG 基线门禁在 CI 中为 advisory；`--strict` 把回退变成 exit 1，`--update` 仅在人工 review 过的 run 后重建基线。
两个 wiki bench 内置 no-model guard：embedding 构建降级为 `None`，任何模型构建调用都会立即失败。`code_wiki` 同时报告 `symbol_coverage_pct`（对全部 gold symbols）和 `effective_coverage_pct`（对导出上限），避免把受限采样误读为覆盖回退。`llm_wiki` 保留故意注入的 lint 负例，并把原始 finding 写入 `details.lint_details`。健康阈值：`llm_wiki` 的检索/EM/F1/实体/增量均为 1.0；`code_wiki` 的模块/图/链接均为 1.0，且 `hub_generic_ratio <= 0.1`。
外部 `code_wiki` 测试集通过 `source.url` 与 `source.ref` 描述可复现来源：suite 会克隆固定 commit、构建 code_intel 索引，并缓存到 `evals/results/_cache/code_wiki/`。旧 `db_path` 描述符继续兼容；准备失败一律大声报错，不会当成通过。

## 测量规则

- 在选定切片上报告 **N of M**，绝不把百分比说成排行榜名次。
- 区分 **harness** 结果与 **模型** 结果：provider 错误、测试补丁未应用或超时都不是“修复失败”。
- 记录 **arm**（中性提示词、编码模板、delegation-pressure）、模型、git 版本和完整命令。
- 干净 diff 是判定的一部分：`tests/` 下的改动或破坏 PASS_TO_PASS 都不算成功，即使目标测试通过。
- 只覆盖主 session 的 token/cost 数字必须注明；带 `runtime_trace` 的报告会按 agent 拆分子 session，并在 `aggregate` 块汇总它们及缓存命中率。

## 运行

```bash
# DeepSWE 容器模式（benchmark 任务镜像；docker 或 podman）：
uv run --no-sync python evals/deepswe/suite.py --preflight-only  # 拉镜像 + 构建 verifier + GOLD 自检，不调用模型
SHERRY_EVAL_CONTAINER_BIN=podman uv run --no-sync python evals/deepswe/suite.py --timeout 1800

```

`SHERRY_EVAL_CONTAINER_BIN` 指定引擎（`docker` / `podman`；默认先找 docker，再退回 podman）。
`--preflight-only` 在不消耗模型调用的情况下验证整条容器链路——拉镜像、构建 verifier、GOLD
自检；评分运行仍需要 `MAIN_LLM_API_KEY`。在 podman 上，任务容器与 verifier 用
`--http-proxy=false` 创建（podman 会把宿主代理注入每个容器，死代理会让基准自身的 localhost
测试失败），verifier 用 `--network none` 构建（WSL2 没有 nftables，构建期的 bridge 建不起来）。

`SHERRY_EVAL_SLIM_PROMPT=true` 会在会话绑定时（经 `StateKey.WORKSPACE_SKIP_SKILLS`）从缓存
系统提示词中去掉技能索引与 `## Skill References` 块，基准运行因此不必为任务用不到的技能描述
付费；人格与文件引用块保留。该开关只在绑定阶段读取一次，读取失败时保留技能索引（fail-open），
不影响产品面。

每次运行写入 `evals/results/deepswe/<run_id>/`，包含 `eval_report.json` 和各任务 diff。该目录
被 gitignore；本 wiki 记录稳定的结论。

## Harness 强制的东西

DeepSWE 驱动的是真实主 agent，因此 harness 把规则说出来并**核验**，而不是只靠提示词：

- **编排门禁** —— 任何文件改动或派生子代理之前，必须先调过 `todo` 并开一个 TaskFlow
  flow（`taskflow` 的 `action="plan"`），否则写操作会收到规则提示。计数器**按 session
  分桶**（一个 suite 在同一进程里跑完全部题目）：session 从**图 state** 解析——产品调用图时
  只带 `input={"session_id": …}`，`runtime.context` 恒为空，而 `thread_id` 是 checkpoint 用的
  整数哈希、不是 session id。前面题目的规划不会解锁后面的题，只读的
  `todo` 也不算规划；子代理只计数、不受该门禁约束（它可能有会话内 `todo`，但没有 `taskflow`）。
  用量按工具计数并汇报（`orchestration_compliant`，外加每题自己的
  `orchestration_gate`）。
- **验收清单** —— 任务文本里可判定的条款（*must* / *raise* / *reject* / *only* / *charset*
  等规范性关键词）会变成带编号的清单写进提示词，门禁还会把清单追加到每个子代理的
  `sessions_spawn` 任务里，让子代理按条给 PASS/FAIL，而不是
  “读一遍计划表示同意”。TaskFlow dispatch 还会在清单后追加 **Edge-Case Audit**：
  对每条要求测试受限/部分配置、默认/空输入、顺序/作用域结束交互、计数/状态分类，使用
  `/tmp` 临时脚本而不改仓库测试，检查最终 diff，并报告准确的命令/输出。
- **计划续跑** —— 生产环境的自动续跑触发器是 server 的 hook，所以 harness 自己驱动：每轮结束
  读沙箱里**本 session** 的计划注册表（注册表由整次 run 的每道题共用，不按 session 过滤
  会让上一题的未完成计划驱动下一题），只要有未完成项就发一条有界的 `[PLAN CONTINUATION]` 回合（最多 3 次）。
  若某次续跑对 diff 没有任何改变，循环立即停止（`no_progress_stop`）。
- **provider 中止** —— **终态** provider 错误（`insufficient_balance`、`invalid_api_key`、
  401/402/403）连续命中两道题后，套件停止：后面的题**不再启动**，报告行记为 `not_run`
  而不是"失败"。429/超时永远不会触发它。
- **无效运行** —— 回合被取消（驱动收到 `stopped` 帧）、harness 自身出错、verifier 没有产出
  reward，或 verifier 产物自带的时间戳早于本次判分，都记为 `invalid_run`（`failure_kind` 分别是
  `cancelled` / `harness` / `stale_verifier`），不计入 `resolve_rate`：它们都没有对 agent 给出
  判定。本地单回合驱动额外把「回合结束时 flow 仍未结束」记为 `flow_incomplete`。
- **报告字段** —— `orchestration`（策略、逐任务计数、门禁计数、`reviewer_checklist_injections`、
  `compliant`/`violating`/`not_run` 三张名单）、每题的 `orchestration_gate` 与
  `acceptance_checklist`、`continuations`、`no_progress_stop`、`patch_bytes` +
  `changed_paths`（**含二进制文件**；被顺带提交的构建产物还会进 `large_patch_files`）、
  经验抽取的 `attempted`/`fired`/`produced` 三分（`produced` 看 auto-skill 树是否真的被
  改写；被判不可泛化的跳过会写 snapshot hash，但不算产出），以及 verifier 判定。`aggregate` 同时给出
  `resolve_rate`（仅有效运行）与 `resolve_rate_all`，并附 `not_run` 名单——没跑过的题既不算过
  也不算失败。常驻 `tool_batching` 块记录每题的 `tool_calls` 数组大小分布与 `patch_file`
  多文件 patch 调用次数，run 级汇总使用同名字段。

`--timeout` 是**整次驱动**的预算：首轮和每次续作都从同一个截止时间里取，剩余时间不足时
不再开新回合（报告里的 `deadline_hit`）。已知缺口：被取消回合的 provider 调用仍可能超过该
截止时间——没有硬杀（已删除的 `--local` 模式的 worker 进程硬杀是修复的参考）。

## 前 14 题实测

按目录顺序的前 14 题在 2026-11-22 的容器跑批中实测（`20261122_044351` …
`20261122_191618`）；第 13 题的行已更新为该题的 2026-12-23 resolved 重跑
（`20261223_232809`）。「最佳」是该题最强的一次运行；`F2P` 是 benchmark 的
fail-to-pass 集合，`P2P` 是必须保持全绿的 pass-to-pass 回归集；编排表示
`todo` 与 TaskFlow flow 都用了。

| # | 任务 | 语言 | 最佳 F2P | P2P | 墙钟 | 编排 |
|---|---|---|---|---|---|---|
| 1 | abs-module-cache-flags | Go | **20/20 — resolved** | 3/3 | 3243 s | ok |
| 2 | abs-stepped-slices | Go | 5/6 | 6/6 | 1859 s | ok |
| 3 | actionlint-action-pinning-lint | Go | **55/55 — resolved** | 145/145 | 446 s | VIOLATED（无 flow）|
| 4 | adaptix-name-mapping-aliases | Python | 38/44 | 2738/2738 | 1608 s | ok |
| 5 | aiomonitor-task-snapshots-diff | Python | 51/53 | 8/8 | 2241 s | ok |
| 6 | anko-default-function-arguments | Go | 0/2 | 119/119 | 1468 s | VIOLATED（无 flow）|
| 7 | anko-typed-variable-bindings | Go | 7/9 | 94/94 | 787 s | ok |
| 8 | arcane-drift-detection-baselines | Go | **82/82 — resolved** | 2/2 | 2072 s | ok（todo 66）|
| 9 | arktype-json-schema-refs-dependencies | TypeScript | 23/25 | 1679/1679 | 2147 s | ok |
| 10 | awilix-async-container-initialization | TypeScript | 19/24 | 162/162 | 870 s | ok |
| 11 | bandit-incremental-cache-control | Python | 79/88 | 275/275 | 1989 s | ok |
| 12 | bandit-interprocedural-taint-checks | Python | 65/66 | 293/293 | 949 s | ok |
| 13 | bandit-structured-nosec-directives | Python | **69/69 — resolved** | 282/282 | 983 s | ok |
| 14 | boa-hierarchical-evaluation-cancellation | Rust | 0/17 | 7/7 | 2196 s | ok |

这张表说明什么：

- **14 题里 4 题 resolved**（29%），另有 4 题只差几项（12: 65/66、5: 51/53、
  9: 23/25、11: 79/88）。
- **F2P 是梯度，不是二值**：部分分把「功能实现了大半」和「什么都没做」区分开，
  单一 resolved 位会把两者混为一谈。
- **预算比任何单点修复都关键**：同一模型下，第 1 题在 1800 s 回合预算里只拿到
  9/20，在 7200 s 里拿到 20/20——时间耗尽时它仍在推进。
- **两行 VIOLATED 是真实记录**：第 3、6 题完全靠 `terminal` 干活，那时编排门还
  没覆盖 shell 工具。
- **第 13 题已在 2026-12-23 解决**（`20261223_232809`）：F2P 69/69、P2P
  282/282，来自产品侧边界引导修复。
- 第 10–13 题的首次尝试根本没跑起来：provider 返回 HTTP 402（余额不足），每题
  ~20 秒、零工具调用就失败；那是 provider 故障，不是模型结果。
- 第 14 题首次尝试是 harness 失败（16.9 秒），重跑正常。现在单次镜像拉取失败会
  重试，不再中止整场跑批。

## 结果

- [DeepSWE](../../evals/deepswe/README.md) —— 运行记录与失败分析在
  `evals/deepswe/RESULTS.md`。
