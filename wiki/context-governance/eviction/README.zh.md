# 🗜️ 驱逐、媒体与溢出

[English](README.md) · **中文** · [한국어](README.ko.md) · [日本語](README.ja.md)

> [Context Governance](../README.zh.md) 的一部分：逐边界持久化底座、三条驱逐路径、`read_file` 切片、媒体治理、溢出尾部裁剪与链式摘要过滤。

---

## 💾 逐边界持久化

`agent/middlewares/message_persistence/core.py`（`MessagePersistenceMiddleware`）是整页依赖的持久化底座。它在**两个时机**落库：

| 消息 | 落库时机 |
|---|---|
| `ToolMessage` | **工具处理器返回的瞬间**（`wrap_tool_call` / `awrap_tool_call`） |
| `HumanMessage` | 本回合的第一个模型边界（`after_model` / `aafter_model`） |
| `AIMessage`（含其 `tool_calls`） | 模型产出它之后的下一个边界 |
| HITL 拒绝（`status="error"` 的 ToolMessage） | 下一个模型边界 —— HITL 从外侧包裹本中间件，其短路永远到不了这层刷盘 |

两个时机共享同一条批处理管线：角色/标记过滤 → 水位 → HITL 拒绝消息重新配对 + 工具结果去重 → 写入 → 打标。值得注意的细节：

- **`persisted_message_ids` 水位（写一次）。** 写入前，`filter_persisted_message_ids` 丢弃查找键已在会话墓碑中的候选；写入后，`mark_message_ids_persisted` 为交给写入器的每个候选打上墓碑。水位是 SQLite 表（`context_engine/store/db.py`），跨重启存活。
- **id + 指纹双重查找。** 工具结果在返回时落库，**此时图 reducer 还没给它分配 id**；因此水位查找同时检查 LangGraph 消息 id 与 `sha1:` 内容指纹（role + content + `tool_call_id`）。下一个边界以及重启后的重放，都能落到两个键之一上（`prepare.py` 的 `_watermark_lookup_keys`）。
- **摘要对永不落库。** `_is_persistable` 丢弃所有 `additional_kwargs["lc_source"] == "summarization"` 的消息（对的 AI 半边），`HumanMessageRowBuilder.build`（`context_engine/store/core.py`）对人类半边返回 `None`。压缩产物是提示脚手架，不是对话历史。
- **失败开放。** 缺失 `session_id` 时静默跳过；写入器出错只记日志、**不**打墓碑，同一批在下一个边界重试。持久化永远不会弄坏一个回合或一条工具结果。

这正是本页后续机制可以如此激进的原因：**在任何后续阶段压缩它之前，每条载荷都已经持久化了。**

## 🗜️ 工具结果驱逐（P0-2）

`ContextEvictionMiddleware.wrap_tool_call` 在工具响应**进入图 state 之前**将其拦截（`agent/middlewares/context_eviction/core.py`；原语在 `pub/func/message/eviction.py`）：

- 提取文本**超过 `evict_threshold_chars`（20 000 字符）**的通用结果写入 `SESSIONS_DIR/<session_id>/evicted/<tool_call_id>_<md5[:8]>.txt`，消息内容替换为携带文件路径的 head/tail 预览。
- **子代理使用完全相同的配置。** 子代理注册同一个中间件（旧的精简开关已移除）：超过同一阈值时，结果写入**子代理自己的** `evicted/` 目录，并替换为通常的 head/tail 预览。该目录属于会话私有 `SESSIONS_DIR` 树，会话语义下读写免 HITL，因此指针可恢复。人类消息开关也共享，且只匹配 `origin="user"`：子代理初始任务消息带该标记（仍受大小阈值限制），续跑/纠偏消息不带。卸载失败时回退到内存 `[output truncated: …]` 硬截断，超大载荷永远不会以原文进入 state。
- `excluded_tools`（8 个名字 —— `read_file`、`write_file`、`patch_file`、`search_files`、`list_files`、`memory`、`skill_view`、`skill_list`）原样通过：它们的载荷已在后端文件系统上或取回成本极低。`read_file` 另外走下面的切片路径。
- 替换经 `ToolMessage.model_copy` 构造，消息 `id`、`tool_call_id`、`name`、`status` 与 `additional_kwargs` 全部存活 —— 配对、净化器与水位始终匹配同一条逻辑消息。
- 多模态非文本块（图片/音频/视频）原样保留，只替换文本块。
- 安全护栏：不安全的 `session_id`（空 / `.` / `..` / 含分隔符）跳过且不碰磁盘；已带 `[evicted to: …]` 标记的消息绝不二次驱逐；预览不会比原文更小时跳过（有了下方的按字符上限回退，这只会发生在刚刚超过阈值的负载上）。
- **行窗口缩不下去的负载回退到按字符预算的预览。** 普通窗口取 5 头 + 5 尾**行**，所以行数 ≤ 10 的负载——极端例子是无换行的单行（紧凑 JSON 响应体）——头尾窗口重叠、会把原文抄两遍。回退方案把每行截到 `_PREVIEW_LINE_MAX_CHARS`（2 048）、每侧截到 `_PREVIEW_HEAD/TAIL_MAX_CHARS`（8 192），正是盘上文件预览（`terminal` 的 fd 路径）早已使用的字节预算的镜像：50 000 字符的单行会得到约 4 300 字符的预览，于是它像其它超限结果一样被驱逐，而不是整段骑在上下文窗口里。同样的上限也施加于**首选的行窗口**（它保留整行，但每行截到 2 048 字符、每侧截到 8 192）：只缩掉一两行的负载再也不能交回一个「几乎和原文一样大、还带着一整条巨行」的预览；而缩不下去时，调用方的兜底判断会原样保留原消息。
- **行内裁切会被点名，并附上能读过去的工具。** 预览对超长行是**静默**裁的（内存渲染器补 `\u2026`，盘上文件读取器把 chunk 停在 `_PREVIEW_LINE_MAX_BYTES`），而裁出来的结尾和正常行尾长得一模一样。两种预览因此在「有行被裁在中间」时追加一段说明——包括 tail 窗口的第一行：只要反向遍历停在一行内部，它就是残片——说明 `read_file` 按**行**翻页、读不到该行剩余部分，并点名能读的 `search_files` / `terminal` / `python_repl`。正常预览保持原有形状完全不变（说明是缺席而不是空行）。

预览格式（`pub/func/message/eviction.py`，`preview_head_lines = preview_tail_lines = 5`）：

```text
[evicted to: <path>]
--- head (5 lines) ---
<first 5 lines>
...
--- tail (5 lines) ---
<last 5 lines>
[full content: N chars, evicted at <ts>]

Use read_file(file_path='<path>', offset=0, limit=100) to read the full content in chunks.]
```

**三态存储** —— 驱逐后每份副本所在之处：

| 位置 | 内容 |
|---|---|
| 图 state / checkpointer / 下一次模型调用 | **仅预览** |
| MesMemory（`messages` 表） | **全文**，由内层持久化在工具返回瞬间写入 |
| `SESSIONS_DIR/<session_id>/evicted/` | 字节级一致的副本；`load_evicted()` / `read_file` 可取回 |

让这套划分成立的顺序：在 `wrap_tool_call` 链中，`MessagePersistenceMiddleware` 处于**最内层**，`ContextEvictionMiddleware` 位于其**外侧**，因此原始结果先落库，只有预览继续进入 state。水位两种情况都覆盖：`model_copy` 携带内层刷盘的进程内 `_db_persisted` 标记；当原始写入成功时，替换消息的水位键还会被额外打上墓碑（`_cover_with_watermark`）—— 这覆盖了标记丢失、预览指纹又与原始内容不再匹配的重启场景。当原始写入失败时，什么都不打墓碑，下一个边界以预览内容重试。

## ✂️ `read_file` 切片（P2-4）

### token 预算分页（工具先给自己封顶）

`read_file` 是**第一道**裁剪，早于任何中间件看到结果：它返回的窗口同时受 `TOOLS_TIMEOUTS["read_file_token_budget"]`（4 000，乘 `read_file_budget_ratio` 0.85）与调用方的行 `limit` 约束 —— 谁更严谁生效。预算按 CJK 感知（CJK ≈ 2 字符/token，ASCII ≈ 4，与 `token_truncation` 同一组比率），所以同一个数字在任何语言里都代表同样的上下文开销：过去 2 000 行中文的开销约为 2 000 行英文的 2.5 倍。截断永远落在**整行边界**（行号连续），而单行本身超过整页预算时（如压缩过的 bundle）就在该行内部裁切并打上 `...[N chars clipped]...` 标记、同时报 `truncated: true` —— 因此它不会发放写许可。这条单行硬上限是 `read_file_max_line_tokens`（4 000），**无论该行在页里的位置、哪怕页预算被关闭都生效** —— 压缩成一行也永远整行进不了响应。由于 `offset` 数的是**行**，`read_file` 无法在被裁行内部翻页：提示里会点名能做到的工具（`search_files` 带上下文，或 `terminal` / `python_repl`）。行数上限从注册表读取（`file_tools_read_default_limit` / `file_tools_read_max_limit`，不再是硬编码），预算设为 0 只恢复纯行数口径（单行硬上限仍在）。对已**完整读过**（许可存在且来源为 `read`）且未变化的文件再次通读，返回的是指针（`unchanged: true`）而不是内容 —— 内容本来就在模型的对话里；带 offset 的范围读（offset ≥ 2）始终返回内容。

因为工具已经给自己封顶，下面的压缩期裁切是**兜底**：载荷自称 `truncated: true` 就跳过（工具那一页和它的续读提示正是模型需要的），而 `truncated: false` 但确实很长的结果照旧裁切 —— 一次完整读可以达到预算上限，而预算比中间件自己的裁切预算大得多。

`read_file` 的结果**不**卸载 —— 文件本来就在磁盘上，再写一份纯属重复。`slice_read_file_result`（`pub/func/message/eviction.py`）则把内容替换为**前 `_READ_FILE_SLICE_CHARS`（4 000）个字符**加一条恢复提示（`"...[Output was truncated due to eviction threshold. Use read_file with offset and limit to retrieve specific portions.]"`）。不写驱逐文件，且该辅助函数幂等：已切片的（含提示的）结果原样返回。 工具已自行封顶的页（`truncated: true`）会被跳过：它的窗口就是预期大小，它自己的续读提示就是恢复路径。

这是两级压缩中的**执行期**一半。**压缩期**一半位于 `pub/func/message/target_truncation.py::_truncate_read_file_content`：压缩裁切上下文时，它按 `tool_call_id` 把每条 `ToolMessage` 解析回其 `read_file` 调用，保留 `max_tool_output_tokens`（500，≈2 000 个 ASCII 字符，CJK 感知等价）的 head 30% + tail 30%，中间替换为携带**解析器推导的 1-based 续读偏移**的恢复提示（`Use offset=<N> to continue reading…`；载荷无法解析时退化为"从头重读"）。

两级在构造上互补：压缩期后续裁切一条已被执行期切片的载荷时，截断的 JSON 不再可解析，压缩提示因此确定性地回退为重启形式 —— 永远不发出错误偏移，执行期切片辅助函数也绝不二次切片自己的输出。

## 📄 哪些工具输出走文件（fd-direct-write）

`terminal` 把子进程的 stdout 直接写到磁盘而不是管道：两个 spawn 点都把 FILE 交给子进程（会话目录下的 `.sherry-tmp-stdout-*.log`，stderr 合并其中）并等待它退出，超大载荷因此从不经过父进程的堆。小于 `TOOLS_TIMEOUTS["fd_write_threshold_bytes"]`（100 000 字节）时整读临时文件并删除；达到或超过时把文件改名进 `evicted/terminal-<sha256(前 64 KiB)[:16]>.log`，只有按字节封顶的头尾预览（`build_file_preview`：每侧 8 KiB，总量是 `stat().st_size` 的**字节**数——绝不数行）到达模型。超时/取消/失败都会删掉自己的临时文件；硬杀残留由 `atomic_write.py` 里同一套 `.sherry-tmp-` + `.log` 约定清扫。

决定"其他路径能不能也 fd 直写"的正是这个形状 —— **整份 stdout 是父进程只做预览的批量文本**。逐工具对照：

| 路径 | stdout 形状 | 现在的约束 | 能用 fd 直写吗 |
| --- | --- | --- | --- |
| `terminal` | 原始批量文本，从不解析 | 文件 + 驱逐预览（`run_in_background` 时为**保留**文件） | ✅ 已实现 |
| `python_repl` | 一对信封文件（stdout 信封 + stderr 兜底） | 在 `wait()` 之后读回文件；被杀掉的孙进程再也无法占住管道 | ✅ 已改 fd 直写（两个临时文件；超时路径用有界的 `reap_process`） |
| `execute_code`（PTC） | 一对 JSON 信封；真正的工具调用走 loopback RPC 桥 | 文件在 `wait()` 之后读回；父侧 `_truncate(..., max_stdout)` 仍限制模型所见 | ✅ 已改 fd 直写（两个临时文件；超时 `reap_process`，杀进程组） |
| `search_files`（ripgrep） | 流式匹配行，边到边解析 | 每次调用的上限 + `ProcessWatchdog` 提前终止 | ❌ 会**倒退**：换成文件后父进程无法在上限处叫停搜索——rg 会跑到底 |
| ast-grep（保留库，不再注入） | JSON 记录 | `ast_grep_max_matches` / 路径 / 模式上限，远低于任何阈值 | ❌ 已经有界 |
| LSP 客户端（保留库，不再注入） | JSON-RPC 帧 | 协议本身 | ❌ 根本不是文本载荷 |
| `web`（search）/ RAG | 按结果格式化的 HTTP 响应 | 提供方 + 单结果上限 | ❌ 不涉及子进程 |
| 中间件驱逐（P0-2 / P1-9 / P2-4） | 已在内存中的消息 | 中间件自身的阈值 | ➖ 它不是生产者：运行在工具**之后**，处理的数据已在堆上 |

这张表编码的规则：fd 直写适用于**整份 stdout 都是批量文本、或在进程退出后整体读回**的子进程 —— 没有父进程必须边跑边读到 EOF 的东西。必须**增量读取**或要在流中途掐断的管道（ripgrep 的提前终止），才是它们各自正确的设计。

## 📥 人类消息驱逐（P1-9）

用户可能粘贴任何工具都产不出的载荷：日志、文档、转录稿、整个代码库。`ContextEvictionMiddleware` 移植了 DeepAgents 的人类消息驱逐，并做了 Sherry 特有的划分。

- **触发**（`before_model` / `abefore_model`）：`human_evict_enabled` 为真，且**最后一条**消息是 `HumanMessage`，且是真实用户输入（`is_user_message`：`metadata.origin == "user"`），且不带 `lc_evicted_to`，且其提取文本**超过 `human_evict_threshold_chars`（200 000 字符）**。只检查最后一条，因此过去的用户回合永远不会被重新检视。system reminder、workspace notice、task-intent/continuation 指令、子代理完成载体等都复用了 HumanMessage 角色，但携带其他 origin 或 provenance；正向 origin 检查是 fail-closed 的，因此它们永远不会被打标或预览截断。
- **打标 + 卸载**（`evict_human_message`）：全文写入 `SESSIONS_DIR/<session_id>/evicted/human-<msg_id|timestamp>.md`，然后钩子返回偏量 state 更新 `{"messages": [tagged]}`，其中 `tagged` 的 **id 与内容不变**，只新增 `additional_kwargs["lc_evicted_to"]`。标准 `add_messages` reducer 按 id **原地更新**该消息 —— 不重写消息列表、不依赖 `DeltaChannel`、state 侧不触发前缀缓存失效。文件先于标记写入，因此写失败永远不会留下悬空指针。
- **模型视图**（`wrap_model_call` / `awrap_model_call`）：每条携带 `lc_evicted_to` 的**用户** `HumanMessage` **仅在请求中**（`request.override(messages=...)`）被替换为基于 state 文本构建的预览：驱逐路径、head/tail 各 5 行、以及 `read_file` 恢复提示。非文本块（图片/音频/视频）原样保留（`_build_evicted_content`）—— 媒体永远不会被卸载进文本文件。
- **自愈**：驱逐文件缺失时（会话目录被清、磁盘问题），`_heal_eviction_file` 会在下一次模型调用时从 state 文本重写它 —— 但仅当目标位于该会话自己的 `evicted/` 目录；标记中的外来路径会被拒绝并告警。

### 为什么与工具结果采用相反的三态划分

| 位置 | 工具结果（P0-2） | 人类消息（P1-9） |
|---|---|---|
| 图 state / checkpointer | 仅预览 | **全文** + `lc_evicted_to` 标记 |
| MesMemory（`messages` 表） | 全文 | **全文**（标记不过滤持久化） |
| 下一次模型调用（仅请求视图） | 预览 | 预览（路径 + `read_file` 提示） |
| `SESSIONS_DIR/<session_id>/evicted/` | 字节级一致副本 | 字节级一致副本 |

不对称源于消息**何时**落库。工具结果在工具返回时由内层持久化刷盘，所以 state 可以安全地只留预览。人类消息在回合的第一个 `after_model` 边界落库 —— 若 state 只留预览，MesMemory 就会归档预览，`message_search` 与压缩都会失去真实文本。因此 state 保留全文，只截断请求视图。由于消息 id 从不改变，水位不受影响，也不会写出第二行。

## 🖼️ 媒体治理（卸载、引用与 token 分型）

媒体治理在入口与出口两侧同时进行：入口规则把无法处理的载荷挡在请求之外、让不可用的模型不被反复试探；压缩与 token 估算则绝不把 base64 当作文本。

**输入体积上限。** 每个入站媒体载荷 —— 内联 base64 / `data:` 块或远程 URL 下载 —— 都在**任何磁盘写入之前**按 `MEDIA_PIPELINE["max_media_bytes"]`（20 MiB）量度。超限载荷被跳过：不写盘、路径不进入 `MediaPaths`、warning 记录字节数，消息携带一行模型可见的 `[Uploaded media]` 说明该附件未保存、也未发送给模型。远程 URL 先看服务端声明的 `Content-Length`，没有则按 `limit + 1` 字节限量读取，因此错误的响应头无法迫使超限写入；图片、音频、视频处理器共用同一闸门（`media_handlers.py::_exceeds_media_limit` / `_record_oversize`）。恰好等于上限的载荷允许通过。

**每请求能力擦洗。** `MultimodalProcessor.wrap_model_call`（auto 模式）只重建请求副本 —— `request.override(messages=...)` —— 把服务模型缓存为 `"unsupported"` 的媒体族块逐一替换为文本占位，占位写明块类型、记录的落盘路径与对应内置技能（`image_to_text` / `speech_to_text` / `video_text_to_text`）。supported 与未探测的块原样通过，因此混合消息为受支持的族保留原生媒体、只剥离不受支持的块 —— 逐块进行。state、checkpointer 与 MesMemory 绝不写入；没有任何块需要替换时返回原请求对象。擦洗只在 `"auto"` 下运行：`"true"` 为模型保留全部块，`"false"` 在请求组装之前就走技能路径。工具结果按同一规则处理：工具原生附上的图像（浏览器截图）在模型被记为读不了图时，会被替换成指向其存盘路径的文本指针。

**静默降级检测。** 模型可能接受媒体块却当作从未看到。对于以 auto 模式原生尝试开始并成功返回的调用，`LLMRetryMiddleware` 用 `detect_media_blindness()`（`media_pipeline/degradation.py`）评估回复文本 —— 纯正则，en / zh / ja / ko，精确率优先：只有当盲区措辞 ±40 字符窗口内出现媒体词才计命中 —— 外加显式的「请描述媒体」请求模式。命中则把请求中实际出现的每个媒体族缓存为 `"unsupported"`，后续轮次直接走技能路径；无论命中与否都会清除本轮原生标志。`main_llm_silent_degradation_detection`（True）是总开关。归属跟随实际服务模型：`LLMRetryMiddleware` 把请求重绑到黏性回退候选时，先把本轮原生模型键改写为 `{candidate.provider}/{candidate.model_name}`，因此错误拒绝与静默拒绝都记在实际服务该调用的模型名下。

**能力缓存。** 三项入口行为共用一个进程级缓存（`agent/middlewares/llm_capability_cache.py`），键为 `"{provider}/{model_name}"`，逐媒体族取值 `"auto"`（未探测）/ `"supported"` / `"unsupported"`。它只存在于进程内：重启即清空（最多浪费一次原生探测），模型切换（改 env + 重启）天然产生新键。

**压缩期卸载。** 在 `_apply_compression` 序列化被摘要的前缀（`current_messages[:cutoff]`）之前，`offload_inline_media`（`agent/middlewares/summarization/media_offload.py`）只重写该范围内的每个内联媒体块：

- `data:` URL / base64 载荷（`image_url` / `audio_url` / `video_url`、裸 `base64` 字段、`audio_bytes` / `video_bytes`，或 Anthropic 风格的 `source.data`）被解码并写入 `SESSIONS_DIR/<session_id>/media/{sha256(raw)[:16]}{ext}`；扩展名由魔数经 `media_handlers._infer_extension` 推导；
- 相同字节只写一份 —— 以内容 hash 命名的文件名在单次及多次压缩之间去重；
- 该块变成文本指针 `[evicted to: <path>]`，与 P0-2 / P1-9 驱逐路径发出的标记一致，因此 `_collect_evicted_refs` 能收集到它，`SummaryDoc.evicted_refs` 会把路径带到摘要链上（渲染为 *Evicted References*）；
- 无法解码或写入的块变成 `<media error="failed_to_offload" />` —— fail-open，绝不崩溃。

保留窗口保持其媒体不动。两条压缩路径都会对前缀切片调用卸载 —— `_apply_compression_under_lock`（同步）与 `_aapply_compression_under_lock`（异步）。摘要提示词携带媒体引用规则：原样保留指针、不得臆测视觉/音频/视频细节、按路径取回载荷。媒体文件位于会话目录树内，因此 `clear_session()` 会把它们随 `evicted/` 与 `plans/` 一并删除。

**token 分型。** `pub/func/estimate_tokens.py` 对 content **列表**逐块计数：文本块按文本，媒体块按 `TOKEN_ESTIMATION` 的固定分型成本（`tokens_per_image_block = 85` —— 与 `langchain_core.count_tokens_approximately` 对齐；`tokens_per_audio_block = 256`；`tokens_per_video_block = 1024`；未知块取 `tokens_per_unknown_block = 85`，包括藏有 `data:` 载荷的块）。base64 绝不被序列化、绝不被计入文本：被移除的 JSON 路径会把 5 MB base64 读成约 125 万 token，单张图片就会触发压缩。`str` content、`None` 与纯文本列表保持其文本估算。

## ⚡ 溢出尾部裁剪（P1-2）

最新的工具输出通常既是最大的上下文消耗者，也最可牺牲 —— 而且每一条都已持久化。`pub/func/message/overflow_clip.py::clip_overflow_tail` 把它变成**每条溢出路径上的第一个、零 LLM 动作**：

- **先于路由。** `Summarization._dispatch_overflow_route`（T1/T2/T3）对每个非 `fits` 路由在执行前先跑裁剪；`_forced_recovery_request`（T4/T5）在强制压缩步骤之前先跑裁剪。当裁剪**单独**把估算压到线下时，请求带着 stub 列表返回，路由根本不执行 —— 不做预算截断、不调辅助 LLM。
- **裁剪方式。** 它从尾部向前遍历**连续的 `ToolMessage` 批次**（遇到第一条非 `ToolMessage` 或已 stub 的消息即停），把每条内容经 `model_copy` 替换为紧凑 stub。没有任何消息被删除、重排或注入：`id`、`tool_call_id`、`name` 与 `additional_kwargs` 全部存活，工具调用/结果配对与持久化水位保持不变。
- **标记存活。** stub 会原样重新携带 P0-2 的 `[evicted to: …]` 指针（外加 `read_file` 提示）与 P2-4 切片通知，因此裁剪之后恢复路径依然可用。
- **幂等。** 一条 stub 会终止可扫描批次，第二次遍历即 no-op —— T4/T5 重试预算不会被相同裁剪烧掉，下一次尝试退化为压缩。
- **有界。** `overflow_clip_max_remove`（10）限制一次裁剪的 stub 条数上限；`overflow_clip_min_keep`（5）让短转录不裁剪；`overflow_clip_enabled` 是总开关。

### 零 LLM 快路径 vs. 降级路径

| 情形 | 执行内容 | LLM 调用 |
|---|---|---|
| 裁剪单独把估算压到阈值之下 | 返回 stub 列表；路由不执行 | **0** |
| 裁剪不足（或被禁用 / 无可裁批次） | 丢弃裁剪结果；既有路由在**原始列表**上运行 | 视路由而定（compact 类路由会调辅助 LLM） |
| T4/T5 提供商错误，首次恢复尝试 | 先裁剪；足够则带着 stub 列表重试提供商调用 | **0** |
| T4/T5 提供商错误，裁剪不足 | 强制压缩 + 预算截断，然后重试 | 每个 compact 步骤 1 次辅助 LLM 调用（≤ `MAX_OVERFLOW_RETRIES = 3`） |

接受条件很严格：仅当裁剪**单独**把纯本地估算压到线下时才采用（`estimate_messages_tokens(messages, reported_tokens=0)` —— 陈旧的 `usage_metadata` 永远不会驱动恢复）。不足的裁剪整份丢弃，既有路由在原样列表上运行。

## 🧵 链式摘要过滤

一次压缩用一对带 `lc_source="summarization"` 标记的 `HumanMessage` / `AIMessage` 替换历史（AI 半边在 `<summary>` 标签内携带摘要）。下一次压缩时，把旧摘要再喂回序列化的 `<conversation>` 既浪费 token，也会让摘要器困惑。

`agent/middlewares/summarization/core.py` 分两步处理：

1. `_extract_previous_summary` 从转录中取出旧摘要文本（先找最新的带标记 `AIMessage`，再找带标记的 `HumanMessage`）。
2. `_filter_summary_messages` 从将要序列化进新提示的列表中移除**每一条** `lc_source="summarization"` 消息。`_build_summary_prompt` 把提取出的文本作为 `<prior-summary>` 单独注入，与更新指令并列；模型被告知要构造一份合并摘要，且旧摘要在此之后即被丢弃。

摘要对本身也永不进入 MesMemory（见[逐边界持久化](#-逐边界持久化)）—— 原始历史保持原始。
