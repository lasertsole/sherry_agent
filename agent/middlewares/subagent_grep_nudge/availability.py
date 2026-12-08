"""code-intel 可用性探针：只存在于内存，绝不写入 state_register/DB/SQLite。

语义：
- 探测发生在中间件实例第一次需要判断时（每个子代理 spawn 重建实例 → 重新探测），
  主机之后装上 rg/语言服务器，下一个 spawn 会自动恢复提示；
- 运行中观察到 code-intel 工具自报不可用 → 本实例置 False（仅静默本子代理）；
- 任何异常一律视为"可用"（提示是建议，不应因探测失败而丢失）。
"""

from __future__ import annotations

from loguru import logger

#: 工具结果里出现这些标记 → 该工具自报不可用（code-intel 工具都是 fail-open 的
#: JSON 文本返回值，不会抛异常）。
UNAVAILABLE_MARKERS: tuple[str, ...] = (
    '"available": false',
    "not_installed",
    "binary_missing",
    "provisioning failed",
    "unavailable",
)


def code_intel_ready() -> bool:
    """粗探针：code-intel 是否至少有一条能出结果的路。

    tree-sitter 是 pyproject 硬依赖（tree-sitter>=0.25 + 语言包），explore/
    callers/callees 不依赖 rg；rg 只影响 explore 的降级检索与 search_files。
    顺序：tree-sitter 可导入 → True；否则 rg / ast-grep 二进制任一可用 → True。
    """
    try:
        import tree_sitter  # noqa: F401

        return True
    except Exception:  # noqa: S110 - 探针失败继续下一路，绝不因异常误判
        pass
    try:
        from agent.tools.pub_base.rg_resolver import resolve_rg

        if resolve_rg():
            return True
    except Exception:
        logger.debug("code-intel probe: rg resolver failed", exc_info=True)
    try:
        from agent.tools.code_intel.ast_grep.resolver import resolve_sg_binary

        return resolve_sg_binary() is not None
    except Exception:
        return False


def result_reports_unavailable(content: str) -> bool:
    """结果文本是否自报不可用（大小写不敏感的子串标记）。"""
    lowered = content.lower()
    return any(marker in lowered for marker in UNAVAILABLE_MARKERS)
