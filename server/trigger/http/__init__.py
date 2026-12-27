# Let top-level code run (imports needed for side-effect registration)
import server.trigger.http.auth  # noqa: F401  (side-effect route registration)
import server.trigger.http.messages
import server.trigger.http.media
import server.trigger.http.artifacts  # noqa: F401  (side-effect route registration)
import server.trigger.http.board  # noqa: F401  (side-effect route registration)
import server.trigger.http.workplace
import server.trigger.http.image
import server.trigger.http.upload_chunked  # noqa: F401  (side-effect route registration)
import server.trigger.http.audio
import server.trigger.http.video
import server.trigger.http.skills
import server.trigger.http.asset_library  # noqa: F401  (side-effect route registration)
import server.trigger.http.wasm_plugins  # noqa: F401  (side-effect route registration)
import server.trigger.http.custom_commands
import server.trigger.http.logs
import server.trigger.http.curator
import server.trigger.http.channels
import server.trigger.http.knowledge_graph
import server.trigger.http.stats
import server.trigger.http.context_usage
import server.trigger.http.access_mode
import server.trigger.http.env
import server.trigger.http.sherry_config
import server.trigger.http.safety_filter  # noqa: F401  (side-effect route registration)
import server.trigger.http.high_risk_guard  # noqa: F401  (side-effect route registration)
import server.trigger.http.models_config
import server.trigger.http.code_embedder  # noqa: F401  (side-effect route registration)
import server.trigger.http.model_downloads  # noqa: F401  (side-effect route registration)
import server.trigger.http.network_config
import server.trigger.http.memory
import server.trigger.http.memory_entries  # noqa: F401  (side-effect route registration)
import server.trigger.http.heartbeat
import server.trigger.http.cron
import server.trigger.http.subagent  # noqa: F401  (side-effect route registration)
import server.trigger.http.model_config  # noqa: F401  (side-effect route registration)
import server.trigger.http.lane  # noqa: F401  (side-effect route registration)
import server.trigger.http.session_settings  # noqa: F401  (side-effect route registration)
import server.trigger.http.side_chat  # noqa: F401  (side-effect route registration)
import server.trigger.http.meetings  # noqa: F401  (side-effect route registration)
import server.trigger.http.experts  # noqa: F401  (side-effect route registration)
import server.trigger.http.session_expert  # noqa: F401  (side-effect route registration)
import server.trigger.http.teams  # noqa: F401  (side-effect route registration)
import server.trigger.http.system_notice  # noqa: F401  (side-effect route registration)
import server.trigger.http.session_project  # noqa: F401  (side-effect route registration)
import server.trigger.http.agent_config  # noqa: F401  (side-effect route registration)
import server.trigger.http.extraction  # noqa: F401  (side-effect route registration)
import server.trigger.http.project_files  # noqa: F401  (side-effect route registration)
import server.trigger.http.git  # noqa: F401  (side-effect route registration)
import server.trigger.http.terminal  # noqa: F401  (side-effect route registration)
import server.trigger.http.browser  # noqa: F401  (side-effect route registration)
import server.trigger.http.trajectory  # noqa: F401  (side-effect route registration)
import server.trigger.http.health  # noqa: F401  (side-effect route registration)
import server.trigger.http.mcp  # noqa: F401  (side-effect route registration)
import server.trigger.http.lsp_config  # noqa: F401  (side-effect route registration)
import server.trigger.http.session_report  # noqa: F401  (side-effect route registration)
import server.trigger.http.superagent  # noqa: F401  (side-effect route registration)

# The per-turn trajectory ledger is reached by agent-side producers through the
# process-level hook registry (agent/** must not import server/**).
from server.service.stream.trajectory import install_trajectory_hooks as _install_trajectory_hooks
from server.service.stream.trajectory import install_turn_id_hook as _install_turn_id_hook

_install_trajectory_hooks()
_install_turn_id_hook()
