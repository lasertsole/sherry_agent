# 计划：检查 1 扩展——failed_branches 证据匹配

- 日期：2026-12-09
- 来源：handoff 的 `success_steps` 有对账（检查 1），`failed_branches` 没有。子 agent 可编造失败分支（"tried subprocess, got permission denied" 实际没跑），幻觉信息被经验抽取消化成"教训"存进经验库。扩展检查 1，核实 failed_branches 在 trajectory 里有没有痕迹。
- 位置：`evidence_collector.py` 的 `verify_step_evidence`——CompletionJudge（spawn 级）和 Gate C（flow 级）共用。
- 判定：**warning（advisory）**——`unverifiable` 不拒绝（子 agent 可能在推理层面尝试过但没执行工具调用），但标记给 LLM judge 参考并过滤经验抽取。

---

## 1. 当前问题

```
handoff.success_steps  → 检查 1 核实（shadow git + trajectory）  ✅ 有对账
handoff.failed_branches → 不核实                                  ❌ 无对账
```

子 agent 可以：
1. 编造失败分支："tried subprocess.Popen, got permission denied"——trajectory 里没有 subprocess 调用
2. 编造失败原因："regex approach failed because of nested patterns"——trajectory 里没有 regex 调用
3. 这些假信息被经验抽取消化 → "subprocess.Popen 不可用"、"regex 不能处理嵌套" → 污染经验库

## 2. 设计

```
检查 1 — 成功路径证据匹配（扩展后）：
  ├── success_steps 每一条 → shadow git / trajectory 核实（已有）
  │     ok / missing（missing = hard failure，撒谎 = 拒绝）
  │
  └── failed_branches 每一条 → trajectory 关键词匹配（新增）
        verified / unverifiable（unverifiable = warning，不拒绝但标记）
```

**为什么 failed_branches 是 warning 不是 hard failure**：子 agent 可能在思考阶段推理了某条路不可行（没执行工具调用，但确实"考虑过"）。`unverifiable` 不一定是撒谎——但 LLM judge 和经验抽取需要知道"这个失败分支没有执行证据"。

## 3. 改动

### 3.1 `evidence_collector.py` — 新增 `_verify_failed_branches`

```python
_FAILED_BRANCH_KEYWORD_EXTRACTION = re.compile(
    r'\b('
    r'subprocess|Popen|os\.system|os\.popen|'
    r'pytest|unittest|jest|vitest|mocha|'
    r'regex|re\.|re\.compile|re\.match|re\.search|'
    r'requests|urllib|http|'
    r'shlex|markupsafe|flask|'
    r'open\s*\(|write|read|'
    r'git|pip|npm|cargo|'
    r'json|yaml|toml|config|'
    r'ast|parser|visitor|node|'
    r'sql|execute|query|cursor|'
    r'render|template|markup|'
    r'[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*'  # module.function
    r')\b',
    re.IGNORECASE,
)


def _extract_branch_keywords(desc: str) -> list[str]:
    """Extract searchable keywords from a failed branch description.

    'tried using subprocess.Popen with shell=True' → ['subprocess', 'Popen']
    'attempted regex approach for nested patterns' → ['regex']
    'open() with path traversal' → ['open']
    """
    if not desc:
        return []
    matches = _FAILED_BRANCH_KEYWORD_EXTRACTION.findall(desc)
    # Filter out very short/common words, deduplicate
    seen: set[str] = set()
    keywords: list[str] = []
    for m in matches:
        lower = m.lower()
        if lower not in seen and len(lower) >= 3:
            seen.add(lower)
            keywords.append(lower)
    return keywords[:5]  # cap at 5 keywords per branch


def _verify_failed_branches(
    failed_branches: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Verify failed_branches against trajectory tool calls.

    For each failed branch, extract keywords from its description and search
    trajectory for evidence of those keywords in tool call args. A branch with
    matching trajectory entries is 'verified'; one without is 'unverifiable'
    (possible hallucination — advisory, not a hard failure).

    Returns a list of {branch, status, matched_keywords} entries.
    """
    if not failed_branches:
        return []

    # Build a single search text from all tool call args
    trajectory_text = " ".join(
        str(c.get("args") or "").lower() for c in tool_calls
    )

    results: list[dict[str, str]] = []
    for branch in failed_branches:
        if not isinstance(branch, dict):
            continue
        desc = str(branch.get("branch") or branch.get("description") or "")[:200]
        reason = str(branch.get("failure_reason") or "")[:200]
        combined = f"{desc} {reason}"

        keywords = _extract_branch_keywords(combined)
        if not keywords:
            # No keywords extractable → can't verify, don't flag
            results.append({
                "branch": desc[:80],
                "status": "unverifiable",
                "note": "no searchable keywords in description",
            })
            continue

        matched = [kw for kw in keywords if kw in trajectory_text]
        if matched:
            results.append({
                "branch": desc[:80],
                "status": "verified",
                "matched_keywords": ", ".join(matched[:3]),
            })
        else:
            results.append({
                "branch": desc[:80],
                "status": "unverifiable",
                "note": f"no trajectory evidence for: {', '.join(keywords[:3])}",
            })
    return results
```

### 3.2 `verify_step_evidence` — 调用 `_verify_failed_branches`

在检查 1 之后追加：

```python
    # ── 检查 1（扩展）：failed_branches 证据匹配 ──
    failed_branches = (handoff or {}).get("failed_branches", [])
    if isinstance(failed_branches, list) and failed_branches:
        failed_branch_results = _verify_failed_branches(failed_branches, tool_calls)
    else:
        failed_branch_results = []
```

### 3.3 verification dict 结构更新

```python
    return {
        "expected_evidence_chain": expected_evidence_chain,
        "allowed_paths": allowed_paths,
        "handoff": handoff,
        "checks": {
            "1_evidence_match": check_1,
            "1b_failed_branches": failed_branch_results,  # ← 新增
            "2_chain_coverage": check_2,
            "3_boundary": check_3,
            "4_unexpected_impact": check_4,
        },
        "hard_failures": hard_failures,  # failed_branches 的 unverifiable 不进 hard_failures
    }
```

### 3.4 `format_verification_for_prompt` — 输出 failed_branches 核实结果

在检查 1 输出之后追加：

```python
    # Check 1b — failed branches verification
    c1b = checks.get("1b_failed_branches") or []
    if c1b:
        lines.append("Check 1b — failed branches evidence:")
        for item in c1b[:10]:
            icon = "verified" if item.get("status") == "verified" else "UNVERIFIABLE"
            note = item.get("matched_keywords") or item.get("note") or ""
            lines.append(f"  [{icon}] {item.get('branch', '')} ({note})")
    # 不输出 "no failed branches" — 省空间
```

### 3.5 经验抽取过滤

经验抽取读 handoff 时，检查 `failed_branches` 的核实状态。`unverifiable` 的分支**不进经验库**或标记为"未验证"：

```python
# 经验抽取逻辑（service.py 或 knowledge 层）
for branch in handoff.get("failed_branches", []):
    verification_status = _lookup_branch_verification(branch, verification)
    if verification_status == "unverifiable":
        # 跳过或标记
        logger.debug("experience extraction: skipping unverifiable failed branch: {}", branch)
        continue
    # 正常抽取
    ...
```

**注意**：经验抽取的过滤逻辑不在本计划范围内——本计划只做检测和标记（`unverifiable`）。经验抽取怎么用这个标记是单独的工作。本计划确保 `verification` dict 里有 `1b_failed_branches` 字段，经验抽取可以读它。

## 4. 检测示例

| failed_branch | trajectory 里有什么 | 结果 |
|---|---|---|
| "tried subprocess.Popen with shell=True" | `terminal: subprocess.Popen(...)` | **verified**（subprocess 匹配） |
| "attempted regex approach" | `terminal: grep -P 'pattern'` | **verified**（regex 匹配 grep 的 -P） |
| "tried using subprocess.Popen" | 无 subprocess 相关调用 | **unverifiable**（无证据） |
| "regex approach failed" | 无 regex/grep 调用 | **unverifiable**（无证据） |
| "considered using flask" | 无 flask 相关调用 | **unverifiable**（但可能是合理推理——不拒绝） |
| "the API returned 403" | `web_fetch: https://api.example.com` | **verified**（api 匹配） |

## 5. 判定级别汇总

| 检查 | 级别 | 谁决定 | failed_branches 影响 |
|---|---|---|---|
| 检查 1 success_steps missing | **hard failure** | 确定性 | N/A |
| 检查 1b failed_branches unverifiable | **warning** | LLM judge | 标记给 judge；经验抽取过滤 |
| 检查 2 chain coverage gap | **warning** | LLM judge | N/A |
| 检查 3 boundary out_of_bounds | **hard failure** | 确定性 | N/A |
| 检查 4 unexpected impact | **warning** | LLM judge | N/A |

## 6. 改动文件

| 文件 | 动作 |
|---|---|
| `agent/tools/taskflow/evidence_collector.py` | 新增 `_verify_failed_branches` + `_extract_branch_keywords` + `_FAILED_BRANCH_KEYWORD_EXTRACTION`；`verify_step_evidence` 调用并写入 `checks["1b_failed_branches"]`；`format_verification_for_prompt` 输出 1b 区块 |

## 7. 测试

1. `test_failed_branch_verified` — branch 提 "subprocess"，trajectory 有 subprocess 调用 → verified
2. `test_failed_branch_unverifiable` — branch 提 "pytest"，trajectory 无 pytest → unverifiable
3. `test_failed_branch_no_keywords` — branch 描述太模糊提取不出关键词 → unverifiable + note
4. `test_no_failed_branches` — handoff 无 failed_branches → 1b 为空
5. `test_multiple_branches_mixed` — 3 个 branch，2 verified + 1 unverifiable
6. `test_unverifiable_not_in_hard_failures` — unverifiable 不进 hard_failures
7. `test_format_prompt_shows_1b` — format_verification_for_prompt 输出含 "Check 1b"
