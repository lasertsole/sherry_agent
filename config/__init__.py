import os
from collections.abc import Mapping

from .path import (
    ROOT_DIR as ROOT_DIR,
    ENV_PATH as ENV_PATH,
    INTERPRETER_PATH as INTERPRETER_PATH,
    CONTEXT_ENGINE_PATH as CONTEXT_ENGINE_PATH,
    PLUGINS_PATH as PLUGINS_PATH,
    SRC_DIR as SRC_DIR,
    STATIC_DIR as STATIC_DIR,
    TEMP_DIR as TEMP_DIR,
    MODELS_DIR as MODELS_DIR,
    SESSIONS_DIR as SESSIONS_DIR,
    SKILLS_DIR as SKILLS_DIR,
    AUTO_SKILLS_DIR as AUTO_SKILLS_DIR,
    PLUGIN_SKILLS_DIR as PLUGIN_SKILLS_DIR,
    SKILLS_STATE_FILE as SKILLS_STATE_FILE,
    SKILLS_SNAPSHOT_FILE as SKILLS_SNAPSHOT_FILE,
    SKILL_DISCOVERY_ROOTS as SKILL_DISCOVERY_ROOTS,
    USER_SKILLS_DIR as USER_SKILLS_DIR,
    EXPERTS_DIR as EXPERTS_DIR,
    TEAMS_DIR as TEAMS_DIR,
    EXPERT_SKILLS_DIR as EXPERT_SKILLS_DIR,
    ASSET_LIBRARY_SKILLS_DIR as ASSET_LIBRARY_SKILLS_DIR,
    WASM_PLUGINS_DIR as WASM_PLUGINS_DIR,
    validate_expert_id as validate_expert_id,
    expert_skills_dir as expert_skills_dir,
    expert_auto_skills_dir as expert_auto_skills_dir,
    expert_plugin_skills_dir as expert_plugin_skills_dir,
    expert_skills_state_file as expert_skills_state_file,
    asset_library_skill_dir as asset_library_skill_dir,
    TASKFLOW_TEMPLATES_DIR as TASKFLOW_TEMPLATES_DIR,
    APP_HOME as APP_HOME,
    DAEMON_HOME as DAEMON_HOME,
    LOG_DIR as LOG_DIR,
    MCP_SERVERS_DIR as MCP_SERVERS_DIR,
    is_allowed_skill_path as is_allowed_skill_path,
    resolve_app_path as resolve_app_path,
    app_relative as app_relative,
    skills_loader_roots as skills_loader_roots,
    WORKSPACE_DIR as WORKSPACE_DIR,
    WORKSPACE_TEMPLATE_DIR as WORKSPACE_TEMPLATE_DIR,
    KNOWLEDGE_DIR as KNOWLEDGE_DIR,
    PLAN_KNOWLEDGE_DIR as PLAN_KNOWLEDGE_DIR,
    MEMORY_DIR as MEMORY_DIR,
    HEARTBEAT_PATH as HEARTBEAT_PATH,
    HEARTBEAT_TEMPLATE_PATH as HEARTBEAT_TEMPLATE_PATH,
    KNOWLEDGE_INDEX_DIR as KNOWLEDGE_INDEX_DIR,
    WORKSPACE_TEMPLATE_LANGS as WORKSPACE_TEMPLATE_LANGS,
    DEFAULT_WORKSPACE_TEMPLATE_LANG as DEFAULT_WORKSPACE_TEMPLATE_LANG,
    resolve_workspace_template_lang as resolve_workspace_template_lang,
    resolve_workspace_template_dir as resolve_workspace_template_dir,
)
from .features import GATEWAY as GATEWAY

# Bind address for the Robyn backend. Both are sourced from the gateway
# registry, which reads API_HOST/API_PORT from the environment at import so
# the server can bind 0.0.0.0 inside containers (Dockerfile sets API_HOST);
# defaults keep loopback for local development.
API_HOST: str = GATEWAY["api_host"]
API_PORT: int = GATEWAY["api_port"]


def resolve_public_base_url(source: Mapping[str, str] | None = None) -> str:
    """The origin clients use to reach this deployment.

    ``PUBLIC_BASE_URL`` wins (an Ingress/reverse-proxy origin); unset keeps the
    historical ``http://API_HOST:API_PORT`` so a checkout is unchanged. Media
    URLs must never expose the loopback bind address to a remote client.
    """
    env = os.environ if source is None else source
    configured = str(env.get("PUBLIC_BASE_URL", "")).strip().rstrip("/")
    return configured or f"http://{API_HOST}:{API_PORT}"


PUBLIC_BASE_URL: str = resolve_public_base_url()
