# 计划：pre-commit 杜绝中文注释

- 建档日期：2026-12-09
- 状态：**待执行**
- 目标：pre-commit 钩子拦截新增非英文注释，覆盖全部文件类型——后端 Python、前端 TS/Vue/JS/CSS、配置 YAML/TOML/.env/.sh。任何非英文字母（中文/日文/韩文/德文/阿拉伯文/俄文等）都被拦截，除非打豁免标记
- 非目标：不改字符串字面量中的非英文（关键词匹配 / 多语言文本——由 `计划_中文硬编码文本改英文_20261209.md` 覆盖）

---

## 0. 现状

| 类型 | 非测试 | 测试 | 合计 |
|---|---|---|---|
| 中文 `#` 注释 | 25 处 / 15 文件 | 21 处 | 46 |
| 中文 docstring | 12 处 / 10 文件 | — | 12 |

**关键词匹配文件（task_intent / media_pipeline / meeting / safety_filter）中零中文注释**——中文都在字符串字面量里（关键词列表），不在注释里。所以不存在"必须保留的中文注释"。

---

## 1. 方案

### 1.1 一次性清理

将现有 46+12=58 处中文注释/docstring 翻译为英文。这是前置工作——清理后钩子从零基线开始拦截。

### 1.2 pre-commit 钩子

新增 `scripts/checks/check_no_chinese_comments.py`，同时检查后端 Python 和前端 TS/Vue/JS：

```python
#!/usr/bin/env python3
"""Block non-English text in comments across backend and frontend.

Detects any Unicode LETTER (category L*) outside ASCII range — catches
Chinese, Japanese, Korean, German umlauts, French accents, Cyrillic,
Arabic, etc. Typographic symbols (→, —, ✓, ★, …) are NOT letters and
pass through freely.

Backend (.py):
  - # comment lines with non-ASCII letters
  - docstrings (triple-quoted strings) with non-ASCII letters
  Uses tokenize for precise comment/string distinction.

Frontend (.ts/.vue/.js/.mjs/.css/.scss):
  - // line comments with non-ASCII letters
  - /* block comments */ with non-ASCII letters
  - <!-- HTML comments --> with non-ASCII letters (Vue templates)

Config (.yml/.yaml/.toml/.env/.sh/.cfg/.ini):
  - # comment lines with non-ASCII letters

Non-ASCII letters in string literals (keyword lists, regex patterns, i18n text)
is NOT blocked — only comments.

Exemption: a line ending with `# noqa: non-en-comment` or `// noqa: non-en-comment`
is skipped.
"""
import re
import sys
import unicodedata
import tokenize
import io
import subprocess
from pathlib import Path

EXEMPTIONS = ("# noqa: non-en-comment", "// noqa: non-en-comment")


def has_non_english_letters(text: str) -> bool:
    """True if text contains any Unicode LETTER outside ASCII (a-z, A-Z)."""
    for char in text:
        if ord(char) < 128:
            continue  # ASCII — always OK
        cat = unicodedata.category(char)
        if cat.startswith("L"):  # Lu, Ll, Lt, Lm, Lo — all letter categories
            return True
    return False

# Frontend comment patterns
FE_LINE_COMMENT = re.compile(r'//.*')
FE_BLOCK_COMMENT = re.compile(r'/\*.*?\*/', re.DOTALL)
FE_HTML_COMMENT = re.compile(r'<!--.*?-->', re.DOTALL)

# Config files that use # for comments (no tokenize, just regex)
HASH_COMMENT_EXTS = {".yml", ".yaml", ".toml", ".env", ".sh", ".cfg", ".ini"}


def check_hash_comment_file(path: Path) -> list[str]:
    """Check YAML/TOML/.env/.sh files for Chinese in # comments (regex-based)."""
    violations = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return []
    for i, line in enumerate(lines, 1):
        if any(ex in line for ex in EXEMPTIONS):
            continue
        # Find # comment part (but not # inside a string/value for TOML/JSON)
        # For these config formats, # at start of line or after whitespace is a comment
        comment_start = line.find("#")
        if comment_start == -1:
            continue
        comment = line[comment_start:]
        if has_non_english_letters(comment):
            violations.append(f"{path}:{i}: {line.strip()[:80]}")
    return violations


def check_py_file(path: Path) -> list[str]:
    """Check Python file for Chinese in comments/docstrings via tokenize."""
    violations = []
    try:
        source = path.read_text(encoding="utf-8")
    except Exception:
        return []
    try:
        tokens = list(tokenize.tokenize(io.BytesIO(source.encode()).readline))
    except tokenize.TokenError:
        return []
    for token in tokens:
        if token.type not in (tokenize.COMMENT, tokenize.STRING):
            continue
        if token.type == tokenize.STRING:
            val = token.string
            if not (val.startswith('"""') or val.startswith("'''")
                    or val.startswith('r"""') or val.startswith("r'''")):
                continue  # regular string — skip
        text = token.string if token.type == tokenize.STRING else token.line
        if any(ex in text for ex in EXEMPTIONS):
            continue
        if has_non_english_letters(text):
            line_no = token.start[0]
            violations.append(f"{path}:{line_no}: {text.strip()[:80]}")
    return violations


def check_fe_file(path: Path) -> list[str]:
    """Check frontend file (.ts/.vue/.js/.mjs/.css/.scss) for Chinese in comments."""
    violations = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return []

    in_block_comment = False
    for i, line in enumerate(lines, 1):
        if any(ex in line for ex in EXEMPTIONS):
            continue

        # Track /* ... */ block comments (may span lines)
        stripped = line.strip()

        # Inside a block comment from a previous line
        if in_block_comment:
            if "*/" in line:
                in_block_comment = False
                before_close = line.split("*/")[0]
                if has_non_english_letters(before_close):
                    violations.append(f"{path}:{i}: {stripped[:80]}")
            elif has_non_english_letters(line):
                violations.append(f"{path}:{i}: {stripped[:80]}")
            continue

        # Single-line block comment /* ... */
        if "/*" in line and "*/" in line:
            block = line[line.find("/*"):line.find("*/")+2]
            if has_non_english_letters(block):
                violations.append(f"{path}:{i}: {stripped[:80]}")
            # Also check rest of line for // comment
            after_block = line.split("*/", 1)[1] if "*/" in line else ""
            if "//" in after_block:
                comment = after_block[after_block.find("//"):]
                if has_non_english_letters(comment):
                    violations.append(f"{path}:{i}: {stripped[:80]}")
            continue

        # Multi-line block comment start
        if "/*" in line:
            after_open = line.split("/*", 1)[1]
            if "*/" not in after_open:
                in_block_comment = True
            if has_non_english_letters(after_open):
                violations.append(f"{path}:{i}: {stripped[:80]}")
            continue

        # HTML comment <!-- -->
        if "<!--" in line:
            html_comment = line[line.find("<!--"):]
            if "-->" in html_comment:
                html_comment = html_comment[:html_comment.find("-->")+3]
            if has_non_english_letters(html_comment):
                violations.append(f"{path}:{i}: {stripped[:80]}")
            continue

        # Line comment //
        if "//" in line:
            comment = line[line.find("//"):]
            if has_non_english_letters(comment):
                violations.append(f"{path}:{i}: {stripped[:80]}")
            continue

    return violations


def main():
    result = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"],
        capture_output=True, text=True
    )
    staged = result.stdout.splitlines()

    all_violations = []
    for f in staged:
        path = Path(f)
        if not path.exists():
            continue
        # Skip third-party / generated directories
        if any(part in path.parts for part in
               ("vendor", "__pycache__", "node_modules", ".nuxt", "dist")):
            continue

        ext = path.suffix
        if ext == ".py":
            all_violations.extend(check_py_file(path))
        elif ext in (".ts", ".vue", ".js", ".mjs", ".css", ".scss", ".rs"):
            all_violations.extend(check_fe_file(path))
        elif ext in HASH_COMMENT_EXTS:
            all_violations.extend(check_hash_comment_file(path))

    if all_violations:
        print("ERROR: Chinese characters found in comments:", file=sys.stderr)
        for v in all_violations:
            print(f"  {v}", file=sys.stderr)
        print(file=sys.stderr)
        print("Comments must be in English.", file=sys.stderr)
        print("If genuinely needed, append '# noqa: non-en-comment' (Python/config) or '// noqa: non-en-comment' (frontend).", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
```

### 1.3 为什么用 `tokenize` 而不是 `grep`

`grep '#.*[CJK]'` 会误报：
- `x = "中文"  # 这是一个注释` → `grep` 报整行有中文，但中文在字符串里不是注释里
- `"""这是 docstring"""` → `grep` 不一定匹配到（取决于行结构）

Python 的 `tokenize` 模块精确区分：
- `tokenize.COMMENT` — 真正的 `#` 注释
- `tokenize.STRING` — 字符串字面量（从中筛选 docstring：`"""` 或 `'''` 开头）
- 其他 token 不检查

### 1.4 豁免机制

极少数情况下中文注释是合理的（如注释引用了中文关键词的语义说明）。行尾加 `# noqa: non-en-comment` 豁免：

```python
# 意图关键词：实现、修复、创建  # noqa: non-en-comment
INTENT_KEYWORDS = ["实现", "修复", "创建", ...]
```

### 1.5 排除范围

| 路径 | 排除理由 |
|---|---|
| `vendor/` | 第三方代码，不可控 |
| `__pycache__/` | 字节码缓存 |
| `node_modules/` | 前端依赖 |
| `skills/builtin/**/scripts/graph_rag/vendored_*/` | vendored 第三方 |

测试文件**不排除**——测试注释也应该用英文。

---

## 2. .pre-commit-config.yaml 注册

```yaml
  # ---- no Chinese comments gate (all file types) -----------------------
  - repo: local
    hooks:
      - id: no-chinese-comments
        name: no non-English in comments (py/ts/vue/yml/toml/env/sh)
        entry: uv run --no-sync python scripts/checks/check_no_chinese_comments.py
        language: system
        types_or: [python, ts, vue, javascript, css, yaml, toml, shell, rust]
        pass_filenames: false
        stages: [pre-commit]
```

覆盖全部文件类型：

| 类型 | 后缀 | 注释格式 | 检查函数 |
|---|---|---|---|
| Python | `.py` | `#` + `"""docstring"""` | `check_py_file()`（tokenize） |
| TypeScript | `.ts` | `//` + `/* */` | `check_fe_file()`（regex） |
| Vue | `.vue` | `//` + `/* */` + `<!-- -->` | `check_fe_file()`（regex） |
| JavaScript | `.js` `.mjs` | `//` + `/* */` | `check_fe_file()`（regex） |
| Rust | `.rs` | `//` + `/* */` | `check_fe_file()`（regex） |
| CSS/SCSS | `.css` `.scss` | `/* */` | `check_fe_file()`（regex） |
| YAML | `.yml` `.yaml` | `#` | `check_hash_comment_file()`（regex） |
| TOML | `.toml` | `#` | `check_hash_comment_file()`（regex） |
| Shell | `.sh` | `#` | `check_hash_comment_file()`（regex） |
| Config | `.env` `.cfg` `.ini` | `#` | `check_hash_comment_file()`（regex） |

`.gitattributes` / `.gitignore` / `.dockerignore` 等无后缀文件不检查（内容是模式匹配不是注释）。`.json` / `.jsonc` / `.lock` 不检查（JSON 不支持注释；JSONC 的 `//` 注释属于配置内容不是代码注释）。

---

## 3. 一次性清理 + 豁免标记

### 3.1 必须保留中文的位置（追加 `# noqa: non-en-comment`）

以下位置的中文注释涉及 CJK 字符本身的文档/测试，翻译为英文会丢失语义——追加豁免标记：

| 文件 | 行 | 中文内容 | 必须保留的理由 |
|---|---|---|---|
| `tests/scripts/test_check_doc_language.py:70` | `# 这个/们 are Simplified-only` | 测试语言检测，注释必须标注具体 CJK 字符 |
| `tests/scripts/test_check_doc_language.py:83` | `# 設定 / 画面 / 実行 / 保存 are Japanese shinjitai` | 同上——标注日文字符 |
| `tests/scripts/test_check_doc_language.py:87` | `# 体/国/数/条/后/万/号 are absent` | 同上——标注共享字符 |
| `tests/scripts/test_check_doc_language.py:88` | `# ordinary Japanese words (体, 国, 数, 条, 皇后, 万歳, 番号)` | 同上 |
| `tests/scripts/test_check_doc_language.py:94` | `# 模型配置 is all shared characters` | 同上——标注具体测试用例 |
| `context_engine/core.py:263` | `# "广西 OR 桂林 OR 漓江"` | FTS5 CJK 分词示例——中文是示例数据 |
| `context_engine/core.py:312` | `# "大别山项目" becomes` | 同上——CJK token 拆分示例 |
| `context_engine/core.py:313` | `# "大 AND 别 AND 山 AND 项 AND 目"` | 同上——展示拆分结果 |

这些行追加 `# noqa: non-en-comment`：

```python
# 这个/们 are Simplified-only; a Japanese page never uses them.  # noqa: non-en-comment
```

### 3.2 可翻译为英文的中文注释（清理，不加豁免）

其余 50 处中文注释/docstring 翻译为英文。典型模式：

| 中文注释 | 英文翻译 |
|---|---|
| `# 预设角色 → 高级: experience learning` | `# Advanced preset: experience learning` |
| `# 系统配置 → 直播安全 tab` | `# System Config → Live Safety tab` |
| `# 模型联网 panel` | `# Model Network panel` |
| `# 预设 的两栏` | `# Preset tab's two columns` |
| `# 重置为默认值 button` | `# Reset to Default button` |
| `# 新会话, "New chat"` | `# "New chat" placeholder` |
| `"""Per-session agent configuration — 预设 的两栏"""` | `"""Per-session agent configuration — Preset tab's two columns."""` |
| `"""The 直播安全 settings tab's backend"""` | `"""The Live Safety settings tab's backend."""` |

**测试文件中的中文示例数据**（如 `# "我来帮你" (let me help you)`）翻译为纯英文（`(let me help you)` 已有翻译，去掉中文部分）。

### 3.4 前端中文注释清理

前端 5 处 `<!-- -->` 中文注释（Vue HTML 注释引用中文 UI 标签）：

| 文件 | 行 | 中文内容 | 英文翻译 |
|---|---|---|---|
| `pages/home/index.vue:392` | `<!-- First-run tour. 跳过 hands the user` | `<!-- First-run tour. Skip hands the user` |
| `components/ExtractionSettingsPanel.vue:2` | `<!-- The 预设角色 → 高级 tab body` | `<!-- The Advanced Preset tab body` |
| `components/MemoryPanel.vue:6` | `<!-- Target tabs (记忆 / 用户画像 / 系统事实)` | `<!-- Target tabs (Memory / User Profile / System Facts)` |
| `components/SafetyFilterPanel.vue:2` | `<!-- 系统配置 → 直播安全` | `<!-- System Config → Live Safety` |
| `components/ShortcutSettingsSection.vue:2` | `<!-- Shortcut bindings (菜单 → 系统设置 → 快捷键)` | `<!-- Shortcut bindings (Menu → System Settings → Shortcuts)` |

前端无 `//` 中文注释、无 `/* */` 中文注释、无 `# noqa` 豁免需求。

### 3.5 配置文件中文注释清理

配置文件 13 处中文 `#` 注释：

| 文件 | 中文数 | 清理方式 |
|---|---|---|
| `.github/dependabot.yml` | 6 | 翻译为英文 |
| `.env` | 5 | 翻译为英文 |
| `.pre-commit-config.yaml` | 1 | `# part2 item 九` → `# part2 item 9` |
| `pyproject.toml` | 1 | `TODO/计划_测试类型债清理` → `TODO/plan_test_type_debt_cleanup`（引用计划文件名） |

配置文件无豁免需求——全部翻译为英文。

| 类型 | 清理前 | 清理后 |
|---|---|---|
| 中文注释（翻译为英文） | ~50 处 | 0 |
| 中文注释（加 `# noqa: non-en-comment` 豁免） | 0 | 8 处 |
| 中文 docstring | 12 处 | 0 |
| 合计中文注释 | 58 | 8（全部豁免） |

---

## 4. 文件改动

### 新增

| 文件 | 说明 |
|---|---|
| `scripts/checks/check_no_chinese_comments.py` | 中文注释检测脚本（tokenize + CJK 正则 + noqa 豁免） |

### 修改

| 文件 | 改动 |
|---|---|
| `.pre-commit-config.yaml` | pre-commit 阶段追加 `no-chinese-comments` 钩子 |
| 58 处中文注释/docstring | 翻译为英文（一次性清理） |

---

## 5. 验证

```bash
# 1. 清理后扫描：确认零中文注释
python scripts/checks/check_no_chinese_comments.py
# 预期：无违规

# 2. 故意加中文注释测试钩子
echo '# 这是一个中文注释' >> agent/core.py
git add agent/core.py
uv run --no-sync python scripts/checks/check_no_chinese_comments.py
# 预期：ERROR，退出码 1

# 3. noqa 豁免测试
echo '# 这是中文  # noqa: non-en-comment' >> agent/core.py
git add agent/core.py
uv run --no-sync python scripts/checks/check_no_chinese_comments.py
# 预期：通过（豁免生效）

# 4. 字符串中的中文不被误报
echo 'x = "中文关键词"' >> agent/core.py
git add agent/core.py
uv run --no-sync python scripts/checks/check_no_chinese_comments.py
# 预期：通过（字符串字面量不检查）

# 5. docstring 中的中文被拦截
echo '"""中文 docstring"""' >> agent/core.py
git add agent/core.py
uv run --no-sync python scripts/checks/check_no_chinese_comments.py
# 预期：ERROR
```

---

## 6. 风险

| 风险 | 缓解 |
|---|---|
| tokenize 对复杂语法解析失败 | 脚本 catch `TokenizeError` 并跳过该文件（不阻塞） |
| noqa 豁免被滥用 | 每个 noqa 行在 code review 时审查；不设豁免数量上限但 reviewer 可以拒绝 |
| 清理 58 处注释工作量 | 大部分是单行注释，翻译量小；和 `计划_中文硬编码文本改英文` 同批做 |
| 误报字符串中的中文 | tokenize 精确区分 COMMENT / STRING token，不会误报字符串 |
