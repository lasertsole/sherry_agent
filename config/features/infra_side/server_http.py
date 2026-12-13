"""HTTP server tunables: log location, media handling, prompts and skills."""

from typing import TypedDict


class ServerHttpConfig(TypedDict):
    """HTTP server tunables: log location, media handling, prompts and skills."""

    log_dir: str
    media_dir_name: str
    turn_page_size: int
    audio_content_type_to_ext: dict[str, str]
    audio_default_ext: str
    image_content_type_to_ext: dict[str, str]
    image_default_ext: str
    video_content_type_to_ext: dict[str, str]
    video_default_ext: str
    knowledge_graph_allowed_ext: frozenset[str]
    skills_disk_to_category: dict[str, str]
    skills_skip_dirs: frozenset[str]
    skills_skip_suffixes: frozenset[str]
    subagent_public_fields: tuple[str, ...]
    env_group_prefixes: tuple[str, ...]
    env_model_group_prefixes: tuple[str, ...]
    env_split_out_keys: frozenset[str]
    env_panel_hidden_prefixes: tuple[str, ...]
    memory_max_content_length: int
    # The persona/system prompt files can be longer than memory entries; the
    # shipped AGENTS.md template is ~4.6K chars, so the old 2K cap rejected the
    # full preset before the session dialog could create it.
    system_prompt_max_content_length: int


SERVER_HTTP: ServerHttpConfig = {
    # Consumers join this suffix under ROOT_DIR to derive the absolute path.
    "log_dir": "/logs/output",
    "media_dir_name": "media",
    "turn_page_size": 200,
    "audio_content_type_to_ext": {
        "audio/mpeg": ".mp3",
        "audio/mp3": ".mp3",
        "audio/wav": ".wav",
        "audio/x-wav": ".wav",
        "audio/ogg": ".ogg",
        "audio/webm": ".webm",
        "audio/flac": ".flac",
        "audio/mp4": ".m4a",
        "audio/aac": ".aac",
        "audio/x-flac": ".flac",
    },
    "audio_default_ext": ".mp3",
    "image_content_type_to_ext": {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/bmp": ".bmp",
        "image/tiff": ".tiff",
    },
    "image_default_ext": ".png",
    "video_content_type_to_ext": {
        "video/mp4": ".mp4",
        "video/mpeg": ".mpeg",
        "video/webm": ".webm",
        "video/ogg": ".ogg",
        "video/quicktime": ".mov",
        "video/x-msvideo": ".avi",
        "video/x-matroska": ".mkv",
    },
    "video_default_ext": ".mp4",
    "knowledge_graph_allowed_ext": frozenset({".pdf", ".docx", ".txt", ".md"}),
    "skills_disk_to_category": {
        "builtin": "builtin",
        "auto": "auto",
        "plugins": "third_party",
        # CLI-Anything's SKILL.md ships inside site-packages; the virtual
        # ./skills/pip/<app>/ location presents it as an installed skill.
        "pip": "third_party",
    },
    "skills_skip_dirs": frozenset({"__pycache__", ".git", ".venv", "node_modules"}),
    "skills_skip_suffixes": frozenset({".pyc", ".pyo"}),
    "subagent_public_fields": (
        "run_id",
        "child_session_key",
        "requester_session_key",
        "task",
        "task_name",
        "label",
        "agent_id",
        "depth",
        "role",
        "control_scope",
        "generation",
        "swarm_group_id",
        "swarm_run_state",
        "ended_reason",
        "pause_reason",
        "execution",
        "completion",
        "delivery",
    ),
    # Display order of the environment-config groups (GET /env): the tuple order
    # wins, so it must stay in step with the block order of the tracked .env and
    # the .models.example / .network.example templates —
    # the chat model first, then the auxiliary model it delegates simple work to,
    # then TaskFlow / compression. The trailing entries double as the group order
    # for the .network groups (GET /network-config): the browser feature's
    # switches and LangSmith tracing render after the model families.
    "env_group_prefixes": (
        "MAIN_LLM_",
        "AUXILIARY_LLM_",
        "TASKFLOW_LLM_",
        "COMPRESSION_LLM_",
        "EXECUTOR_LLM_",
        "RESEARCHER_LLM_",
        "LIBRARIAN_LLM_",
        "ITTT_",
        "VTTT_",
        "TTI_",
        "RERANKER_",
        "EMBEDDING_",
        "STT_",
        # Feature switches render last, just before the catch-all "other".
        "SHERRY_BROWSER_",
        "LANGSMITH_",
    ),
    #: Groups rendered with the model-profile manager (provider / model /
    #: api_key / profile rows). Everything else in ``env_group_prefixes`` is a
    #: plain key/value card (the browser feature's switches, for one).
    "env_model_group_prefixes": (
        "MAIN_LLM_",
        "AUXILIARY_LLM_",
        "TASKFLOW_LLM_",
        "COMPRESSION_LLM_",
        "EXECUTOR_LLM_",
        "RESEARCHER_LLM_",
        "LIBRARIAN_LLM_",
        "ITTT_",
        "VTTT_",
        "TTI_",
        "RERANKER_",
        "EMBEDDING_",
        "STT_",
    ),
    #: Prefixes the env-config payload WITHHOLDS from its panel because a
    #: DEDICATED surface owns them (the Web Search tab edits the search backends
    #: through PUT /network-config and reads them from
    #: GET /sessions/search_backend): a second editor would only be a second way
    #: for the two to drift. Writes stay allowed — only the display is withheld.
    "env_panel_hidden_prefixes": ("TAVILY_", "SEARXNG_"),
    #: Keys that left .env for sherry.jsonc (application settings). The model
    #: and network keys that left for .models / .network are derived from their
    #: registries (server/service/env.py), so those stay the single source of
    #: truth.
    "env_split_out_keys": frozenset(
        {
            "TOOL_CALL_TIMEOUT_MINUTES",
            "LOG_LEVEL",
            "WORKSPACE_TEMPLATE_LANG",
        }
    ),
    "memory_max_content_length": 8000,
    "system_prompt_max_content_length": 12000,
}
