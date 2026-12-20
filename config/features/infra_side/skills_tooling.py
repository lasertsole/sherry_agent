"""Skill tooling defaults (speech daemon/server, video, wiki)."""

from typing import TypedDict


class SkillsToolingConfig(TypedDict):
    """Skill tooling defaults (speech daemon/server, video, wiki)."""

    speech_daemon_host: str
    speech_daemon_port: int
    speech_ready_wait_seconds: float
    speech_liveness_timeout_seconds: float
    speech_http_timeout_seconds: float
    video_min_duration_sec: float
    video_max_duration_sec: float
    skill_creator_max_skill_name_length: int
    wiki_subdir: str
    code_wiki_subdir: str
    code_wiki_home: str
    llm_wiki_home: str
    code_wiki_export_max_symbols: int
    code_wiki_export_max_modules: int
    code_wiki_export_max_diagram_nodes: int
    code_wiki_export_max_class_edges: int
    code_wiki_generic_symbol_names: list[str]
    wiki_lint_low_confidence_ratio: float
    llm_wiki_relevance_weights: dict[str, float]


SKILLS_TOOLING: SkillsToolingConfig = {
    "speech_daemon_host": "127.0.0.1",
    "speech_daemon_port": 9011,
    "speech_ready_wait_seconds": 8.0,
    "speech_liveness_timeout_seconds": 1.0,
    "speech_http_timeout_seconds": 60.0,
    "video_min_duration_sec": 0.0,
    "video_max_duration_sec": 60.0,
    "skill_creator_max_skill_name_length": 64,
    "wiki_subdir": "wiki",
    "code_wiki_subdir": "code-wiki",
    "code_wiki_home": "",
    "llm_wiki_home": "",
    # Deterministic code_wiki export (code_intel SQLite → markdown).
    "code_wiki_export_max_symbols": 5000,
    "code_wiki_export_max_modules": 12,
    "code_wiki_export_max_diagram_nodes": 50,
    "code_wiki_export_max_class_edges": 40,
    # Generic container/callback names dominate degree counts without telling
    # the reader anything about the subsystem; exclude them from Hub rankings.
    "code_wiki_generic_symbol_names": [
        "append",
        "add",
        "get",
        "list",
        "load",
        "parse",
        "read",
        "run",
        "set",
        "write",
    ],
    # A wiki page whose edges are mostly INFERRED is flagged for human review.
    "wiki_lint_low_confidence_ratio": 0.7,
    # Opt-in llm_wiki 4-signal relevance scoring. Defaults are deliberately
    # modest so degree-like ordering stays dominant when relevance is enabled.
    "llm_wiki_relevance_weights": {
        "direct": 1.0,
        "source_overlap": 0.5,
        "adamic_adar": 0.3,
        "type_affinity": 0.2,
    },
}
