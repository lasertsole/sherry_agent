# 🛡️ 文件写入安全

[**English**](README.md) · [**中文**](README.zh.md) · [**한국어**](README.ko.md) · [**日本語**](README.ja.md)

> 并发写者——主 Agent、最多 8 个子 Agent、以及同一项目上的第二个 Sherry 进程——如何被阻止静默摧毁彼此的编辑：原子写、两层 CAS、进程内按路径锁、跨进程 `flock`、`write_file` 的先读后写许可证，以及可选的隔离工作区（其改动在锁下合并回主树）。

事实来源：`agent/tools/pub_base/atomic_write.py`、`agent/tools/pub_base/path_lock.py`、`agent/tools/pub_base/file_lock.py`、`agent/tools/pub_base/read_state.py`、`agent/tools/file_tools/write_file.py`、`agent/tools/file_tools/read_file.py`、`agent/tools/file_tools/patch_file.py`、`agent/tools/subagent/isolation/`、`agent/tools/subagent/announce/workspace_merge.py`、`agent/tools/code_intel/symbol_diff.py`。本文档中的每一个常量都已对照该代码核对。

## 目录

- [概述](#-概述)
- [各层机制](#-各层机制)
  - [1. 原子写](#1-原子写)
  - [2. 两层 CAS](#2-两层-cas)
  - [3. 按路径锁](#3-按路径锁)
  - [4. 残留清扫](#4-残留清扫)
- [先读后写许可证](#-先读后写许可证)
- [多文件 patch 模式](#-多文件-patch-模式)
- [行选择器、搜索模式与写时格式化](#-行选择器搜索模式与写时格式化)
- [Shadow git 快照](#-shadow-git-快照原-git-就绪门已移除)
- [隔离子代理工作区（git worktree）](#-隔离子代理工作区git-worktree)
- [子代理写范围（`writable_dirs`）](#-子代理写范围writable_dirs)
- [备选方案与实测](#%EF%B8%8F-备选方案与实测)
- [资源文件与编码](#%EF%B8%8F-资源文件与编码)
- [边界](#-边界)
- [测试](#-测试)
- [文件地图](#%EF%B8%8F-文件地图)

## 🎯 概述

所有文件工具与全部子 Agent 共享同一个进程，而工具又是进程级单例——所以"同一路径两个写者"是家常便饭而非边角情况。没有保护时，故障是静默的：后写者覆盖先写的编辑、两边都报告成功；读者读到半写文件；写到一半崩溃把目标截断。

七种机制按一次写入遇到它们的顺序回应这些问题：

1. `file_write_lock`——按路径的 `threading.Lock`，然后跨进程 `flock`。
2. `atomic_write_text_no_follow`——同目录临时文件、`fsync`、权限保留、`os.replace`。
3. `patch_file` 的两层 CAS——读取时指纹、`replace` 前紧贴再断言的 `expected_revision`。
4. `write_file` 的先读后写许可证——已存在的文件只能被读过它的会话覆盖（见下文对应小节）。
5. `sweep_stale_temp_files`——`kill -9` 的残留由下一次写入该目录时清扫。
6. 隔离子代理工作区——可选的 git worktree，改动在锁下合并回主树，冲突被如实报告。
7. Shadow git 快照——每轮第一次写入把项目快照到全局 `APP_HOME/checkpoints/store`；用户的 `.git` 完全不被触碰。

## 🧱 各层机制

### 1. 原子写

`atomic_write_text_no_follow`（以及其下的字节版 `atomic_write_bytes_no_follow`）把内容写进目标同目录的 `.sherry-tmp-*.swp` 文件，`fsync` 它，把目标原有权限位拷上去——脚本的执行位必须存活——然后 `os.replace` 就位。于是读者只会看到旧内容或新内容，绝不会看到撕裂文件；写到一半崩溃也不会截断目标。

两条刻意的边界：

- 路径的**每一段**都拒绝符号链接：`_open_no_follow` 从 `/` 开始用 `O_NOFOLLOW` + `dir_fd` 逐段打开父目录，临时文件、`os.replace` 与就地回退全部使用同一个已验证的父目录 fd。校验之后被换成符号链接的目录无法再把读或写重定向（中间链接在 Linux 上可能报 `ENOTDIR`）。因此该助手不能复用 `pub/func/atomic_replace.py`——后者是故意跟随链接的。
- 文件系统拒绝 rename 时，助手降级为就地写——可用性优先于原子性，并以 WARNING 记日志。

### 2. 两层 CAS

`patch_file` 读取文件、做模糊匹配，然后校验两次：读取时取下的指纹（`mtime_ns` + `size`，并带内容哈希豁免，使无实义的 `touch` 不算冲突），以及原子写在 `os.replace` 之前紧贴再断言的 `expected_revision`（`mtime:<整毫秒>:size:<字节>`）。任何其他人的改动都会被拒绝，返回"重新读取再重试"错误，而不是被覆盖。

"校验到写入"的窗口不是零，本文档也不如此宣称；它已被收窄到不引入文件系统级事务前提下的最小间隔。

### 3. 按路径锁

`path_lock.py` 维护一张引用计数的 `threading.Lock` 注册表——每个解析后路径一把——包住整个"读-改-写"周期，使本进程内的两个 Agent 串行而非竞争。`file_lock.py` 随后补上跨进程的一半：在 `src/data/locks/` 下的 sidecar 文件上取建议性 `flock`，超时返回 `FileBusyError`（可操作的错误，而不是挂起）。

一条让人意外的规则：**锁文件永不删除。** 锁住在 inode 上，因此 `unlink` 一个 sidecar——哪怕它看起来陈旧——会让下一个写入者新建文件、在没人排它的新锁上上锁；实测此时两个持有者同时进入临界区。0 字节 sidecar 是惰性的，且持有者死亡时内核会自动释放 `flock`，所以不存在需要实现的死主协议。

`terminal`、`python_repl` 与 ast-grep 重写跑在子进程里、不取任何锁：兜住它们的是 CAS，这条边界是刻意保留的。

### 4. 残留清扫

只有在临时文件创建到 replace 之间被硬杀，才可能留下 `.sherry-tmp-*.swp`；其余每个失败路径都会 unlink 它。下一次写入同一目录时会清扫其中超过 1 小时的残留（`sweep_stale_temp_files`）：活着的写者的临时文件只有几秒寿命，年龄阈值正是用来与它保持距离的。清扫从不抛异常——一次读不动目录的扫描绝不能让它所服务的那次写入失败。

## 🧩 多文件 patch 模式

`patch_file` 可以传 `patch` 文档代替 `file_path`/`old_string`/`new_string`（Codex 格式：`*** Begin Patch` … `*** End Patch`，内含 `*** Add File`、`*** Update File` + `@@` hunk、`*** Delete File`、`*** Move to`）。它仍然是同一个工具：patch 模式沿用相同的 HITL / 并发安全 / plan-mode / PTC 门禁与 metadata。

三个阶段；前两个阶段任一拒绝都**不会改动磁盘**：

1. **解析**（`file_tools/patch_parser.py`）——头部、hunk、路径校验（只允许相对路径：绝对路径、盘符路径与 `..` 一律拒绝）与上限（1 MB patch、100 个操作、每文件 100 个 hunk、2 万行新增）。
2. **预检**（`file_tools/patch_apply.py`）——每个路径都经 `resolve_tool_path`（外部 / self-path 门禁）解析，然后在内存中**模拟整个 patch**：文件存在性、二进制拒绝、目标冲突，以及每个 hunk 走同一套 11 级模糊匹配。不匹配时用最近段落给出 "Did you mean?"。
3. **提交**——逐操作执行：`file_write_lock` + `atomic_write_bytes_no_follow`（创建时 revision=`absent`）、`.py` 目标走 `_format_py_code`、`note_edit`、`sync_edited_file`、`claim_notice_for`，并为每个路径标记 evidence 失效。整个 patch 只调一次 `ensure_checkpoint`。提交失败即停止：已完成的保留，其余标记 `skipped`——不回滚。

str_replace 模式完全不变（`patch` 为空即旧路径，字段与 `_core` 相同）。patch 模式**不要求先读**——与 str_replace 一样，它的契约是两层 CAS。操作可以针对**同一个 patch 内**先前创建/删除的路径（add → update、delete → add），move 可以带 hunk。`tests/agent/tools/file_tools/test_patch_parser.py` 与 `test_patch_file_patch_mode.py` 钉住解析器、预检拒绝、提交顺序、CAS、逐操作 hook 以及"拒绝即零改动"。

## 🧾 行选择器、搜索模式与写时格式化

文件工具的三项面向模型的升级，全部在双引擎/双路径下测试：

- **`read_file` 的 GJC 行选择器**（`file_tools/line_selector.py`）：`path:50-200` 读一个区间、`:50-200,960-973` 多个、`:42` 单行、`:conflicts` git 冲突块、`:raw` 无行号全文。选择器优先于 offset/limit。单区间翻译进既有分页机制（token 预算、流式读取照旧，完整的单区间读取仍然授予写许可）；多区间与冲突视图是不连续的（`...` 连接、`selected: true`），上限两倍最大页、越界钳制并给提示、**从不授予写许可**。选择器只认最后一个冒号且后缀必须匹配语法——`C:\file.py` 仍是路径、`C:\file.py:50-200` 正确拆分——schema 的二进制检查先剥离选择器，`archive.zip:10-20` 照样拒绝。
- **`search_files` 输出模式**：`output_mode="count"` 返回每个文件一条 `{"path", "count"}`（分页按文件切），`multiline=true` 允许模式跨行（rg `-U`；walk 以 `newline=""` 读取，两引擎看到相同字节并报告起始行），`type=<语言>` 把语言名映射为两引擎同样应用的文件名 glob（21 种语言；`file_glob` 与 `type` 并集；未知语言报错并列出可选集合）。count 聚合跑在常规 `--json` match 帧上，两引擎以同样方式渲染路径，答案一致。
- **`write_file` 的写时 LSP 格式化**：非 `.py` 覆盖写会向**已获取**的语言服务器请求 `textDocument/formatting` 并应用编辑（绝不冷启动——写不能为服务器启动买单）。无服务器/方法不支持/文件过大/传输失败都保持文件原样，写许可的版本号在格式化**之后**取，描述的是格式化后的字节。`.py` 仍走 autopep8。

## 🔒 Shadow git 快照（原 git 就绪门已移除）

绑定项目目录**不再**被初始化成仓库：sherry 不在用户 `.git` 里执行 `git init` / `add` / `commit` / `reset` / `checkout` / worktree。每轮第一次写入时，`shadow_git.ensure_checkpoint()`（write_file、patch_file、terminal、python_repl）通过 `GIT_DIR` / `GIT_WORK_TREE` / `GIT_INDEX_FILE` 隔离，把项目快照到共享 bare store `APP_HOME/checkpoints/store`（每个项目一条 `refs/sherry/<hash>` 分支）。快照是 fail-open 的：store 坏了只记 warning，写入继续。

共享 store 为每个项目保存一条 `refs/sherry/<hash>` 的 `commit-tree` 快照链；store 的 `info/exclude` 在 `git add -A` 之前写入密钥、体积目录的排除规则，每条链只保留**最新**的 `SHADOW_GIT["max_snapshots"]`（100）个——链按项目根共享（含子代理），名额过小时并发扇出会把它压到最近一两步。100 是历史部分的软上限：每轮第一个快照会记下该轮的 floor（被替换掉的链尖），剪枝绝不越过仍生效的 floor（一次扇出或一次编辑消息的回滚都可能在一轮内产生超过 100 个提交），轮次结束后多保留的部分随之释放。旧的一端用 `git replace --graft` 丢弃，存活提交（含链尖）的哈希保持不变。编辑消息时把工作区回滚到被编辑轮的 floor，并删除该轮新建的文件；该轮没有快照就没有 floor，编辑照常进行、文件不动。恢复前先拍 `pre-restore` 快照（撤销的撤销），支持单文件或整棵树；该恢复仅供内部使用——面向 agent 的 `checkpoint` 工具与面板的回退路由均已移除。侧栏 git graph 读取这条快照链（分支标签 `checkpoint`），不再读用户历史。

读取路径不设门，非 git 目录也是正常结果。shadow store 是全局的（不在项目内，因此不会随 clone 走）；`SHADOW_GIT["enabled"]=False` 时所有钩子退化为 no-op。 `SHADOW_GIT["store_dir"]`（或 `SHERRY_SHADOW_GIT_DIR`）可把共享 store 指到别处；eval harness 使用 run 级目录，实例之间不会共享快照。`wait_for_idle()` 与 `freeze()` 是它的 teardown 屏障：先等正在写的快照结束，再阻止迟到的写者，然后才 revert。

## 📖 先读后写许可证

`write_file` 是盲覆盖：它从不读取目标，因此没有可带入 CAS 的 revision，可能摧毁本会话从未见过内容。`read_state.py` 补上缺失的前置条件——一张进程内 LRU 的 `(会话, 解析后路径) → revision` 映射；它由共享 `registry.db` 的 `read_licenses` 表兜底，重启后首次 `licensed()` 时惰性恢复。只由两种事件喂给：

- 一次**完整**的 `read_file`（第一页、未被截断；分页读不发放任何许可），其 revision 取自打开描述符的 `fstat`，因此读到一半被换掉的路径无法给会话没见过的字节发证；
- 本会话自己整文件的 `write_file`，因为内容出自该会话之手。

会话自己的 `append` 或 `patch_file` 只会**推进**它已持有的许可证，绝不凭空造出一张——增量不等于对整文件的认知。许可证作为 `expected_revision` 进入原子写，于是：

- 会话从未读过的已存在文件会被直接拒绝，报"先读"错误并提示 `read_file`/`patch_file`；
- 读取之后发生变化的文件会被与并发写者相同的断言拒绝；
- 尚不存在的路径按 `absent` 发证，因此被别的写者抢先创建时会被拒绝而不是覆盖；
- 目录或符号链接目标跳过门禁——它们自己的报错才是对的答案，"先读"在此毫无意义。

活跃注册表有上限（4096 条，LRU），并且**持久化**：许可证 upsert 到 `registry.db`，重启后惰性恢复，因此未变化的文件可直接覆盖，而进程停机期间被外部改过的文件仍会被 CAS 拒绝。所有数据库操作都是 fail-open——表不可读时退化为旧的"先读"回答，绝不会丢失编辑。淘汰会同时删除表行，保护保持丢失；30 天未更新的遗留行在启动时清理。删除会话会同时清除内存条目与表行。

**压缩也会终止许可证。** 摘要中间件丢弃一条 `read_file` 结果时——内容被替换成一个只提到路径、别的什么都没有的摘要——该次读取授予的许可证也一并清除，之后的 `write_file` 会答"先读"，而不是基于过期记忆盲目覆写。只有**最近一次**读取被丢弃的文件才会失去许可证：保留尾部里更新的那次读取会保住它。这次扫描是 fail-open 的——路径参数不可解析，或读取之后会话切换了项目目录，都会退化为旧行为（许可证残留）。

## 🌱 隔离子代理工作区（git worktree）

`sessions_spawn(isolation=True)` 让子代理获得项目的 **git worktree**（实现见 `agent/tools/subagent/isolation/`，工作区位于 `src/data/isolated/`，子代理的 cwd 是 `<workspace>/tree`，分支为 `sherry/<run8>`）。子代理在那里端到端工作——它的工具、它的 `terminal`、它的测试——运行进入终态时由 announce 流程把树合并回去，发生在交付完成消息之前（静默的子代理同样合并）。

**只做一层。** cwd 已经在某个隔离工作区里的 spawn 会直接复用那棵树：此时 `isolation=True` 被忽略（只打一条 info 日志），而不是拒绝。`max_spawn_depth` 为 2，所以那个 cwd 属于发起 spawn 的 ORCHESTRATOR，而它自己的树本来就会合并回项目——worktree 的 worktree 只会多一层合并、多一层冲突面、多一次 CAS 检查，却不新增任何隔离边界。检测是对 `isolated_workspaces_dir()` 的路径判断（`_is_inside_isolated_worktree`，`spawn/core.py`），不跑 git 命令，因此不依赖 git 可用性。

基线是**脏工作区**：`git stash create` 把用户尚未提交的改动变成建树所用的 revision（stash 栈不受影响），因此子代理看到的是用户手里真实的内容——不是最后一次提交，也绝不会静默回退到它。检出只带已提交内容，其余由运行按 `SUBAGENT_ISOLATION` 两张表物化（项目的 `.worktreeinclude` 可以追加，路径下一行写 `# wti=symlink|copy`）：

- **软链**——共享机器状态：`src/`、`workspace/memory`、`workspace/sessions`、`cron_jobs.json`、`skills/auto`、`client/node_modules`。所有树共用一个 inode，这正是 SQLite 的 `-wal`/`-shm` 保持一致、以及经链接取到的锁能排除父树写者的原因（这是正确语义）；
- **复制**——两棵树绝不能共享的可变状态：`.omo`（计划与进度）；
- **未跟踪文件**逐个复制：`git stash create` 从不携带它们，少了这一步子代理就看不到用户刚建的文件；
- 只有 git 真正忽略的路径才会被物化；缓存（`node_modules`、`.git`、`.venv`、`__pycache__`、`dist`、`build` 等）既不复制也不合并。

基线不是用户仓库的提交，而是项目的 **shadow 检查点**：拒入规则写在共享 store 的 `info/exclude`，worktree 注册在 shadow store 中，不创建 `.git`，也不写 `.sherry-isolation-repo` 标记。sherry 永不 push、不加 remote、不改写用户历史。

经物化链接的读取仍算隔离内部：`resolve_external_path` 只豁免该运行清单里记录过的路径，所以树内 `src/…` 不会触发 HITL「外部文件」审批，而树外任意软链依然会问。

合并就是把同一套规则反过来用，在按父根取的 `flock` 之下进行：

- 工作区清单（`snapshot.json`）记录创建时每个普通文件的 revision（成员取自检出树、revision 取自父树，并把 mtime 对齐，使未被触碰的文件不会被读成已改），外加基线 revision 与分支；
- 子代理改过的文件，只有在父树仍持有快照 revision 时才应用——否则记为**冲突**，父树文件保持原样；
- 新文件只创建到空位上；删除要求父树仍然匹配；符号链接绝不穿透合并（跳过并报告）；
- 每个被合并的代码文件（Python / TS / TSX / JS / JSX / Rust / Go）在写入前会做一次**符号级**比较——改名（同 kind、同所在类、名字距离 ≤ `SUBAGENT_ISOLATION["interface_diff_rename_levenshtein"]`）、删除与新增都会以一节 **接口变更** 出现在完成回复里，因为别的子代理的文件可能还在调用**旧名字**。这次比较是 fail-open 的（超大或无法解析的文件在那一节里注明，绝不致命），并且有上限（10 个文件、每种至多 20 条）。


### 符号面（以及绕过它的 shell）

文本 CAS 保护的是字节，不是调用方：`foo(a, b)` → `foo(a, b, *, timeout)` 能干净合并，却打断每一处 import。四项补充填上这个缺口——都不阻断写入、都 fail-open：

- **调用形状变化会被报告。** 符号 `(kind, name, parent)` 未变但参数/返回形状改变，会以 `changed: foo(a, b) → foo(a, b, *, timeout=1)` 出现在该节（当前为 Python：归一化后的参数文本 + 是否存在返回注记；空白折叠，所以纯格式化不算变更）。模块级赋值也作为 `variable` 符号进入面——模块常量改名与函数改名一样会打断 import 方。该面**仅对接口比较开启**：代码索引（callers/explore）仍只列函数/方法/类。
- **公告点名调用方。** 代码索引的 `import_edges` 通过一个**只读**、有上限的反查（`agent/tools/code_intel/indexer.py::importers_of_names`）回答"谁 import 了这个名字"。索引缺失时返回空——合并**绝不**触发索引构建。受影响的文件既列在 `affected importers` 下，也在证据账本里被标 stale，因此"只 import、从未改过该模块"的会话不再保留绿灯；否则只有路径级失效，那个会话的 PASS 行会存活。
- **可选的合并期裁决。** `EVIDENCE_REGRESSION_GATE["merge_reverify_enabled"]`（默认**关**）会把父会话中覆盖受影响 importers 的 passed 命令重放一次，上限 `merge_reverify_max_commands`（5），并追加 broken/unmark——于是"这次改名有没有打断调用方"在合并点就有答案，而不必等许多轮之后的 finish 门。安全规格与 finish 门一致：白名单可执行文件、不走 shell、一次尝试。防循环不变量由构造保证：重放只读账本行并追加事件，而追加的事件绝不触发重放或合并。
- **shell 写也记账。** `terminal` / `python_repl` 走文件工具看不见的路径（无许可、无 CAS），过去完全不写账本行，导致该会话的 `modified_files` 恒空。命令前状态已在 shadow store 里，所以对它做一次 `git diff --name-only` 就能点名命令改了什么（内容比对，`touch -d` 骗不过），每条路径再走与 `write_file` 同一条 `mark_evidence_stale` 管道。REPL 的受限 builtins 挡住 `open`，但类内省能摸到 `os`——比对看的是结果，两条路都捕获。

**回放门拒绝执行会改写文件的 formatter。** `black`、`prettier`、`ruff format` 都在白名单里，而被记录的 `black foo.py`（不带 `--check`）会在 finish 回放时**绕过整个许可/CAS 栈直写文件**。现在 formatter 只有在只读形态（`--check` / `--diff`，或 `ruff check`）下才算验证命令；裸调用被**跳过**（不是判失败），因此一条不可用的记录不会把 flow 卡死。

干净合并会注销 worktree、删除其分支并移除工作区；有冲突则保留 `<workspace>/tree` 供检查，并消费掉清单，使同一棵树永远不可能被合并两次。父代理读到的完成回复中附带报告（`applied`、`created`、`deleted`、接口变更，以及按路径列出的一一冲突），被合并的路径同时会在父会话的证据账本里标记为陈旧。

## 🤝 跨代理协作（认领 + 发现板）

上面这些层是**机械的**：它们阻止字节级丢失，却不知道任何人的意图。两个 advisory、opt-in 的面补上意图——都默认**关闭**（`COORDINATION`，环境变量 `SHERRY_COORDINATION_CLAIMS` / `SHERRY_COORDINATION_FINDINGS`）、都以读为主、都**永不拒绝写入**：

- **路径认领**（`claim_scope`）——"我即将写这些路径"。写同一路径的同伴会在工具结果里得到**一行**提示（`claim_notice`），写入照常成功；提示按 (session, path) 在 10 分钟窗口内去重（agent 层看不到 turn id——它在 server 的 turn scope 里——窗口给出同样的降噪效果，且不新增耦合）。claim 在 `COORDINATION["claim_ttl_seconds"]`（1800 秒）后过期，`release=true` 可在任务结束时释放，过期行在下一次认领写入时被清扫。
- **同伴发现**（`share_finding` / `peers_findings`）——兄弟代理共享 `FAIL`（"试过，不行"）、`FACT`（"已确认"）与 `PATCH`（"这个文件的接口变了"）；读侧是普通查询（按空白切分的每个词都要命中文本或文件路径，可选 kind 过滤，有上限）。开启该板后，合并会自动发布一条 `PATCH`，于是"谁改了什么、接口有没有动"无需再问父代理。

存储是**每项目一个** SQLite 文件 `<project>/.sherry/coordination.db`（`claims` + `findings`，`busy_timeout` 30 秒，WAL，只建当前 schema）。它懒创建，且**读绝不创建**：没有 `.sherry/` 的项目直接返回空，因此一次查询不会在用户项目里留下文件。**发现板的内容永不进入 system prompt**——它每次写入都会变，放进 prompt 会击穿前缀缓存；只能通过工具调用进出。

两个开关都关闭时，`build_main_tools()` 与不含此特性的构建**逐字节相同**，`GET /agent/catalog` 也不会列出 coordination 分组：默认工具面、其 token 成本与所有预设 payload 均不变。

子代理也能用这块板：合并后的两种模式共享完整注册的子代理工具面（含协调工具），只有 `executor` 模式可以调用 `claim_scope`，`share_finding` / `peers_findings` 两种模式都可用。工具带有 `metadata["subagent_roles"]`，由 `SubagentToolRoleGate` 在运行时按模式强制，因此只读的 `explore` 子代理不能表达写入意图。它们只在板开启时出现在子代理的工具面上，两个开关都关闭时，子代理看到的与之前完全一致。

## 🔒 子代理写范围（`writable_dirs`）

`sessions_spawn(writable_dirs=[...])` 在子代理运行记录上冻结一份目录白名单。每条写路径——`write_file`、`patch_file`（单文件与多文件 patch）以及 `terminal`（`> `、`cp`、`mv`、`tee`）——都按 `session_id` 解析调用方，并在触及文件系统**之前**拒绝白名单外的目标，以 `ToolException` 告知代理去请求父代理放宽范围。读取从不受限；启用时 OS 沙箱仍是真正的屏障：这是应用层的补充，在 `sandbox=False` 时同样生效。未传 `writable_dirs` 时，主会话 spawn 默认取项目根目录，后代继承 requester 的冻结范围（`b740c56a`）；继承的范围只能缩窄、不能扩大。

后代只能请求相同集合或其子集（`validate_writable_dirs`）；冗余的嵌套目录会被拒绝，第一层请求 `project_root` 之外的目录需经 HITL（无操作者的回合直接失败关闭）。该范围绝不是模型可以伪造的工具参数——它按 `session_id` 从运行记录中查得。失败或被杀的子代理仍会产出 handoff：`build_fallback_handoff` 把 `writable_dirs` 约束记入 `failed_branches`，`build_continuation_task` 把前一个子代理的 `success_steps` / `failed_branches` 喂给替换者，使其不必重复探索。TaskFlow 步骤在派发时把其 `allowed_paths` 映射到此范围。

## ⚖️ 备选方案与实测

**行哈希编辑（omo 的 hashline）**没有实现：它比整文件 CAS 更精细——只比对编辑触及的行——但需要改造 read 工具自身的输出格式，而上面四层已经消除了它要解决的静默丢失故障。

**rename 之后的目录 `fsync`** 没有启用。本机实测（f2fs）：一次写入带目录 `fsync` 为 1.34 ms，不带为 0.52 ms——写路径的 2.6 倍，绝对值约每个文件 0.8 ms。它买到的东西很窄：文件数据本就已 `fsync`，掉电绝不会留下撕裂文件——只可能让一次编辑静默退回先前内容，而主流编辑器同样如此。进程崩溃则完全不需要它：页缓存还在。如果某个部署将来承诺"已确认的写入必须挺过掉电"，它就是开关后的一行代码。

## 📏 超大文件

`read_file` 过去会把整个文件读进堆（再解码、再切行），最后才从中挑出 500 行——
200 MB 的日志会全程驻留内存，token 预算只在**结果生成之后**才生效。现在有三道
闸门，按调用顺序拦截：

- **schema 闸门**：`file_path` 校验器在任何 `open`/`stat` 之前拒绝二进制扩展名
  （`.zip` / `.exe` / `.db` / …）和会阻塞的设备路径（`/dev/zero` …）；拒绝文案会
  传给模型（字段级错误，agent 的 tool node 不会把它过滤成空白提示）。
- **整读拒绝**：文件达到 `TOOLS_TIMEOUTS["read_file_max_whole_read_bytes"]`
  （256 KiB）且调用方没有要求范围读（`offset=1` + 默认 limit）时直接拒绝，返回
  文件大小和 offset/limit 提示；同一文件的范围读永远不被拒绝。
- **流式读取**：达到 `read_file_fast_path_threshold_bytes`（10 MiB）时，读取器按
  `read_file_stream_chunk_bytes`（64 KiB）分块扫描，用增量解码器处理跨块的
  多字节字符，数完每一行以保证精确的 `total_lines`，只保留请求窗口（外加一行
  被裁断的行首），峰值内存是 O(块 + 窗口) 而不是 O(文件大小)。页面仍走同一个
  `_window` token 预算；结果带 `oversized: true` / `truncated: true`，且
  **不授予写许可**（分页视图不等于看过整个文件）。`truncated_by_token_cap`
  区分“token 预算到顶”与“行窗口/文件尾到顶”。

## 🗂️ 资源文件与编码

工具编辑的是**文本**，而许可证让这件事变成了承重结构：过去读一张 PNG 会给模型一屏
替换字符、随后还发一张覆盖许可证，于是图片可能被乱码覆盖。现在由
`file_utils.sniff_text_encoding` 判定，先看 BOM，再看 NUL 字节 / UTF-8 解码：

- **UTF-8、带 BOM 的 UTF-8、UTF-16（LE/BE）** 正常读写，且许可证会把编码一并带下去——
  `write_file` 与 `patch_file` 按文件**自己的**编码回写，UTF-16 配置保留 BOM 与字节序而
  不会静默变成 UTF-8，大端文件保持大端。
- **其余一律视为资源文件**：`read_file` 只回大小与 `terminal` 提示、**不发放任何许可证**，
  `patch_file` 拒绝，`write_file` 在查许可证之前就拒绝。这正是图片与归档不会被文本覆盖的
  原因：二进制文件永远拿不到许可证，也就没有任何东西能用文本写它。
- **无 BOM 的旧编码（GBK/GB18030）拒绝而不是猜测**——猜错编码去重写文件，比一次可操作的
  拒绝更糟。逃生通道是 `terminal`（cp / python）。
- **`append` 只支持 UTF-8**：往 UTF-16 文件里追加要么写入 UTF-8 字节、要么在文件中部再插
  一个 BOM，所以它回的是"读取后整文件重写"。
- 隔离工作区的合并全程按字节进行，因此资源文件能精确合并，尽管文本工具不会去编辑它们。

## 🌐 网页文件浏览器（`GET /project/file*`）

只读浏览器在会话项目目录内解析路径，并用与工具相同的 `O_NOFOLLOW` 原语打开；但它是给人看的界面，从不走 agent 的外部路径 HITL 流程。两道拒绝堵住凭据路径（2026-11-09 审计 H1）：**未绑定**项目目录的会话完全不能读文件（其回退根就是 sherry 仓库，`path=.env` 曾直接返回全部模型 API key）；即使绑定的是仓库本身，也会通过与 agent 工具同一份 `_ROOT_SENSITIVE_FILES` 名单拒绝 sherry 自己的根配置/凭据文件。树接口仍返回文件名以保持 API 对等；绑定后的**用户项目**自己的 `.env` 仍可浏览，因为那是用户的文件。测试：`tests/server/test_project_files.py` 固定了边界与上述拒绝。

## 🚧 边界

- 跨进程锁是建议性的：外部编辑器不会去取它。那里的答案是 CAS 各层。
- `terminal`、`python_repl` 与 ast-grep 重写完全绕过锁与许可证（子进程），因此通过 shell 命令写文件的 Agent 不在这份保证之内。
- 网络文件系统：`flock` 语义在 NFS 上不可靠；本地磁盘才是目标场景。
- 硬链接按设计会被断开：`os.replace` 换了 inode，指向旧内容的硬链接保留旧内容。

## 🧪 测试

选择器/搜索/格式化覆盖：`test_line_selector.py`（解析器+工具集成、Windows 盘符、写许可）、`test_search_modes.py`（双引擎的 count/multiline/type）、`test_lsp_write_format.py`（fail-open 矩阵+许可顺序）、`test_terminal_timeout_behavior.py` 与 `test_terminal_persistent_cwd.py`（超时领养+cwd/env 持久化）。

patch 模式：`test_patch_parser.py`（头部、hunk、路径/上限拒绝）与 `test_patch_file_patch_mode.py`（add/update/delete/move、多 hunk、拒绝时零改动、部分提交停止、UTF-16、hooks）。

写范围：`tests/agent/tools/subagent/test_writable_dirs.py` 钉住子集/冗余准入门、`check_writable_dir` 与 terminal 的 `cp`/`mv`/重定向/tee 拦截、提示词指令，以及兜底 handoff / 续派契约。

`tests/agent/tools/file_tools/` 钉住写路径：`test_atomic_write.py`（原子性、软链拒绝、两层 CAS、残留清扫）、`test_file_write_concurrency.py`（并发补丁、无撕裂读）、`test_file_lock_cross_process.py`（两个真实进程、`kill -9` 释放）、`test_read_before_write.py`（许可证矩阵，含重启持久化）、`tests/agent/tools/pub_base/test_read_state.py`（SQLite upsert、惰性 hydrate、淘汰、清理与过期扫描）、`tests/agent/middlewares/test_license_invalidation.py`（压缩会清掉它丢弃的那些读取的许可证）。`tests/agent/tools/subagent/test_workspace_isolation.py` 钉住脏基线、auto-init 的拒入清单、物化（软链、复制、未跟踪文件）、外部路径豁免、合并 CAS、冲突、软链跳过、接口变更报告与按父根串行化；`tests/agent/tools/code_intel/test_symbol_diff.py` 钉住符号比较器（改名配对、分组规则、创建/删除、错误路径）。

## 🗺️ 文件地图

| 路径 | 职责 |
| --- | --- |
| `agent/tools/pub_base/atomic_write.py` | 原子写、revision 标识、残留清扫 |
| `agent/tools/file_tools/patch_parser.py` | 多文件 patch 解析器：路径、hunk 与上限 |
| `agent/tools/file_tools/line_selector.py` | GJC 行选择器解析器：区间/冲突/裸文本，Windows 安全 |
| `agent/tools/file_tools/patch_apply.py` | 预检模拟 + 逐操作提交（CAS、锁、hooks） |
| `agent/tools/pub_base/path_lock.py` | 进程内按路径锁注册表 |
| `agent/tools/pub_base/file_lock.py` | `flock` sidecar、`file_write_lock`、`FileBusyError` |
| `agent/tools/pub_base/read_state.py` | 先读后写许可证注册表，持久化到 `registry.db` |
| `agent/tools/pub_base/shadow_git.py` | 共享 shadow store + 每项目 ref、自动快照、恢复与快照历史读取 |
| `agent/tools/pub_base/path_utils.py` | `writable_dirs` 范围查询（`session_writable_dirs`）与写前 `check_writable_dir` |
| `agent/tools/subagent/spawn/validation.py` | `validate_writable_dirs` 子集/冗余准入校验 |
| `agent/tools/subagent/spawn/handoff.py` | 失败运行兜底 handoff + `build_continuation_task` |
| `agent/tools/subagent/isolation/worktree.py` | 脏基线、auto-init 与拒入清单、worktree 生命周期 |
| `agent/tools/subagent/isolation/materialize.py` | 忽略/未跟踪路径物化 |
| `agent/tools/subagent/isolation/tree.py` | 工作区 worktree、清单、销毁 |
| `agent/tools/subagent/isolation/merge.py` | 加锁、CAS 校验的合并回主树 |
| `agent/tools/subagent/announce/workspace_merge.py` | 合并钩子 + 完成回复中的报告 |
| `agent/tools/code_intel/symbol_diff.py` | 同一文件两个版本之间的符号级比较 |
