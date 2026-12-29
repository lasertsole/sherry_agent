"""Filesystem path configuration (repo roots, data and skill directories)."""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from config._home import resolve_app_home, resolve_code_root
from config.sherry_settings import get_sherry_setting

ROOT_DIR = Path(__file__).parent
ROOT_DIR = ROOT_DIR / ".."
ROOT_DIR = ROOT_DIR.resolve()

#: The code root that owns the SHIPPED ``.env`` template. Under PyInstaller this
#: is ``sys._MEIPASS`` (onedir ``_internal``); the frozen module's synthetic
#: ``__file__`` is not a reliable anchor. ``ROOT_DIR`` stays untouched: it is
#: also the unconfigured default project directory and the skills/plugin root.
_ENV_TEMPLATE_ROOT = resolve_code_root(ROOT_DIR)


#: The WRITABLE app-data root. Unset (a checkout, a server, CI) keeps every
#: directory below exactly where it always was — ``ROOT_DIR`` — so nothing
#: changes for existing installs. A PACKAGED desktop build sets it (the Tauri
#: shell passes ``--sherry-home`` pointing at the OS app-data dir) because the
#: code tree ships read-only: sessions, memory, uploads, logs and the ``.env``
#: must live somewhere the user can write, and must survive an app update.
#: The resolution itself is shared with the settings modules that read
#: ``sherry.jsonc`` / ``.models`` / ``.network`` (config/_home.py).
APP_HOME = resolve_app_home(ROOT_DIR)

#: Where the local model daemons keep their pid files. The default follows the
#: cell's ``APP_HOME``; a multi-tenant host points every cell at one shared
#: directory owned by Fleet so no cell registers an atexit kill for the shared
#: daemon it happened to spawn.
_DAEMON_HOME_RAW = os.environ.get("SHERRY_DAEMON_HOME", "").strip()
DAEMON_HOME = Path(_DAEMON_HOME_RAW).expanduser().resolve() if _DAEMON_HOME_RAW else APP_HOME

#: Whether this process serves the packaged desktop app (the shell passes the
#: bare ``--sherry-desktop`` flag; the environment variable is the transitional
#: fallback, read the same way as the home above). The boot gate reads this
#: instead of reaching into the environment directly.
SHERRY_DESKTOP = "--sherry-desktop" in sys.argv or os.environ.get(
    "SHERRY_DESKTOP", ""
).strip().lower() in {"1", "true", "yes", "on"}

ENV_PATH = APP_HOME / ".env"


def _seed_env_file() -> None:
    """Seed the writable ``.env`` from the TRACKED template (desktop homes only).

    A checkout (``APP_HOME == ROOT_DIR``) stays untouched. A missing template
    is logged instead of silently skipped: a packaged build whose template root
    resolved wrong must say so, or first-run config panels only see 503s with
    no explanation.
    """
    if APP_HOME == ROOT_DIR or ENV_PATH.exists():
        return
    template = _ENV_TEMPLATE_ROOT / ".env"
    from loguru import logger

    if not template.is_file():
        logger.warning(
            ".env template not found at {} (code_root={}); seeding skipped",
            template,
            _ENV_TEMPLATE_ROOT,
        )
        return
    try:
        ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
        ENV_PATH.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    except OSError as exc:
        logger.warning("Failed to seed .env from {} to {}: {}", template, ENV_PATH, exc)


_seed_env_file()
# The model configuration (.models) and the network service configuration
# (.network) live in their own project-root files (config/models_settings.py,
# config/network_settings.py). Importing them seeds the files when missing AND
# materialises their values into os.environ. They are imported BEFORE the
# environment file is loaded on purpose: the hydration never overwrites a key
# that is already set, so writing them FIRST makes the new files outrank a
# legacy .env entry — while an operator's own environment variable (set before
# the process started) still outranks both.
from config.models_settings import hydrate_model_env  # noqa: E402
from config.network_settings import hydrate_network_env  # noqa: E402

# Load environment variables early so the workspace template language below is
# read from the .env file (idempotent; already-set variables win, which is what
# shields the hydrated model / network values from a legacy .env line).
load_dotenv(ENV_PATH, override=False)


def load_env(override: bool = False) -> None:
    """(Re)apply the configuration stack: ``.models`` / ``.network``, then ``.env``.

    The replacement for bare ``load_dotenv(ENV_PATH, override=True)`` calls.
    The ORDER defines precedence: the hydrations write the new files' values
    first (skipping anything already set, which protects explicit process
    variables), and the environment file then fills only the keys still unset —
    a legacy ``.env`` copy of a moved key can never win. Runtime edits to ``.env``
    are likewise not re-applied for an already-set key (the moved keys are
    boot-read anyway); restart the process to pick one up.

    ``override=True`` is available for a caller that wants the environment file
    to win over the new files; nothing in the app does.
    """
    hydrate_model_env()
    hydrate_network_env()
    load_dotenv(ENV_PATH, override=override)


# The interpreter actually running this process. Under every
# supported launch mode (./start.sh or `uv run python -m server`) this IS the
# project venv's python — on any platform (Windows ``Scripts\``, POSIX
# ``bin/``, conda, pyenv, system python), with no hardcoded venv layout.
# Helpers spawned as subprocesses (e.g. the STT daemon) must share the running
# environment's dependencies, so the running interpreter is the correct
# target everywhere.
INTERPRETER_PATH = Path(sys.executable)
CONTEXT_ENGINE_PATH = ROOT_DIR / "context_engine"
PLUGINS_PATH = ROOT_DIR / "plugins"

SRC_DIR = APP_HOME / "src"
STATIC_DIR = APP_HOME / "static"
TEMP_DIR = APP_HOME / "temp"

MODELS_DIR = APP_HOME / "models"
WIKIS_DIR = APP_HOME / "wikis"


def _seed_mcp_folder() -> None:
    """First-boot seeding of the MCP drop folder (desktop homes only).

    The folder is the ONE writable place a user adds MCP servers (the bundled
    ``plugins/mcp_server/config.json`` sits in the read-only install tree).
    A checkout (``APP_HOME == ROOT_DIR``) stays untouched — importing config
    must not drop an untracked directory into the repository.
    """
    try:
        MCP_SERVERS_DIR.mkdir(parents=True, exist_ok=True)
        readme = MCP_SERVERS_DIR / "README.md"
        if not readme.exists():
            readme.write_text(
                "# MCP Server Drop Folder\n\n"
                "Place MCP server configs in this folder; the backend loads them after a restart. Two shapes are supported:\n\n"
                "1. Flat file: `<name>.json` — the file itself is the server spec, e.g.\n"
                "   `{\n"
                '     "command": "npx",\n'
                '     "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]\n'
                "   }\n"
                "2. Self-contained subdirectory: `<name>/config.json` — the server script can live next to the config,\n"
                '   where `$here/` in the config points at that subdirectory, e.g. `"args": ["$here/server.py"]`.\n\n'
                "User configs override built-in defaults on name collision. A single config that fails to parse is skipped without affecting other servers.\n"
                "Security: only drop MCP servers you trust (their commands run on this machine).",
                encoding="utf-8",
            )
    except OSError:
        pass  # a read-only home must never break the import


#: The user's MCP drop folder (per-user, writable). User servers layer on top
#: of the read-only bundled defaults in ``plugins/mcp_server/config.json``.
MCP_SERVERS_DIR = APP_HOME / "mcp_servers"

if APP_HOME != ROOT_DIR:
    _seed_mcp_folder()

#: The workspace root: persona files (AGENTS.md / SOUL.md / USER.md / ROLE.md),
#: per-session directories, plan knowledge and the memory markdown tree.
#:
#: ``SHERRY_WORKSPACE_DIR`` overrides it for an ISOLATED run — the eval harness
#: points it at a throwaway directory so a measurement run never reads or writes
#: the live persona / sessions (and every derived path below follows, which is
#: the per-instance state isolation the coding-capability plan asks for). Like
#: every other override it must be set BEFORE this module is first imported
#: (the constant is computed once); unset, the value is byte-for-byte the
#: historical ``APP_HOME / "workspace"``.
_WORKSPACE_OVERRIDE = os.environ.get("SHERRY_WORKSPACE_DIR", "").strip()
WORKSPACE_DIR = (
    Path(_WORKSPACE_OVERRIDE).expanduser() if _WORKSPACE_OVERRIDE else APP_HOME / "workspace"
)
#: The shipped, read-only persona seeds. A packaged app's APP_HOME starts with
#: no ``workspace/template`` (it is user data), while the backend tree ships
#: this directory; read it from the bundle until a writable copy exists.
_SHIPPED_WORKSPACE_TEMPLATE_DIR = ROOT_DIR / "workspace" / "template"
WORKSPACE_TEMPLATE_DIR = WORKSPACE_DIR / "template"
if (
    not _WORKSPACE_OVERRIDE
    and APP_HOME != ROOT_DIR
    and not WORKSPACE_TEMPLATE_DIR.is_dir()
    and _SHIPPED_WORKSPACE_TEMPLATE_DIR.is_dir()
):
    WORKSPACE_TEMPLATE_DIR = _SHIPPED_WORKSPACE_TEMPLATE_DIR
KNOWLEDGE_DIR = WORKSPACE_DIR / "knowledge"
# Skill-review knowledge namespace (Tier-1 prompt injection + Tier-2 tool
# reads): one directory per plan, holding task-*.json / wave-*.json /
# plan-summary.json. Kept separate from KNOWLEDGE_INDEX_DIR (graph index).
PLAN_KNOWLEDGE_DIR = KNOWLEDGE_DIR / "plans"
MEMORY_DIR = WORKSPACE_DIR / "memory"
HEARTBEAT_PATH = WORKSPACE_DIR / "HEARTBEAT.md"
# The HEARTBEAT template is language-independent; it lives directly under the
# template dir (English text), NOT inside the locale subdirectories.
HEARTBEAT_TEMPLATE_PATH = WORKSPACE_TEMPLATE_DIR / "HEARTBEAT.md"
# Session-scoped working tree: each session owns {session_id}/ under the
# workspace (future home of {session_id}/plans/), keeping persona data in one root.
SESSIONS_DIR = WORKSPACE_DIR / "sessions"
#: Shipped skills (read-only in a packaged build).
SKILLS_DIR = ROOT_DIR / "skills"
#: Where the agent WRITES skills (curator / uploads / enable-state). In a
#: checkout this IS ``SKILLS_DIR``; a packaged build points it into APP_HOME so
#: learned and uploaded skills persist across updates. The loader scans BOTH
#: roots (``skills_loader_roots()``).
USER_SKILLS_DIR = APP_HOME / "skills"
AUTO_SKILLS_DIR = USER_SKILLS_DIR / "auto/"
PLUGIN_SKILLS_DIR = USER_SKILLS_DIR / "plugins"
#: Persisted expert definitions for the expert-panel / meeting modes
#: (``APP_HOME/experts/<name>.json``) — one JSON file per expert, shared by
#: every team and meeting that references it by name.
EXPERTS_DIR = APP_HOME / "experts"
#: Persisted expert-team definitions (Mode 2): one JSON per team under
#: ``APP_HOME/teams/<name>.json``. A team names a host persona and references
#: registered experts (by name) as members, so one expert can serve many teams.
TEAMS_DIR = APP_HOME / "teams"
#: Private skill trees for individual experts. Builtin skills stay shared in
#: SKILLS_DIR; ``auto`` / ``plugins`` under each expert name are isolated.
EXPERT_SKILLS_DIR = APP_HOME / "experts_skills"
#: Cross-agent skill repository shown in the asset library. Skills enter it
#: explicitly via "add to library" and carry a version manifest.
ASSET_LIBRARY_SKILLS_DIR = APP_HOME / "asset_library_skills"
#: Reusable TaskFlow PLAN structures (WorkMode stage 4): one JSON per template
#: (``APP_HOME/taskflow_templates/<name>.json``). Holds the step decomposition
#: (ids/tasks/deps/roles/criteria) WITHOUT runtime results or session keys —
#: distinct from PTC/LDW replay, which reuses an EXECUTION sequence.
TASKFLOW_TEMPLATES_DIR = APP_HOME / "taskflow_templates"
#: In-process WASM plugins: one self-contained directory per plugin, holding
#: ``plugin.json`` (manifest) + a compiled ``module.wasm``. Writable by
#: definition (upload/toggle/delete via the asset-library UI); in a checkout
#: this resolves under ROOT_DIR just like the other user-data trees.
WASM_PLUGINS_DIR = APP_HOME / "wasm_plugins"
SKILLS_STATE_FILE = PLUGIN_SKILLS_DIR / ".state.json"
#: Loader cache (written on every scan) — writable by definition.
SKILLS_SNAPSHOT_FILE = USER_SKILLS_DIR / "skills_snapshot.json"
# A SKILL.md is only discoverable when it lives under one of these top-level
# roots beneath SKILLS_DIR. A SKILL.md directly under skills/ or under an
# unexpected subdirectory is ignored by the loader and the skill index.
SKILL_DISCOVERY_ROOTS: tuple[str, ...] = ("builtin", "auto", "plugins")

# Additional directories
KNOWLEDGE_INDEX_DIR = KNOWLEDGE_DIR / "index"

# Code intelligence symbol index (subagent-only tree-sitter tooling). The
# directory is gitignored like .codegraph/; the SQLite file inside is created
# lazily on first index build.
CODE_INTEL_DIR = APP_HOME / ".codeintel"

#: Log tree (per-type sub-directories live under it).
LOG_DIR = APP_HOME / "logs" / "output"


def app_relative(path: Path) -> Path:
    """The path relative to whichever home owns it (APP_HOME or ROOT_DIR).

    User data lives under APP_HOME in a packaged build and under ROOT_DIR in a
    checkout, so a caller that wants a short display path must not assume one
    root: this returns the first relationship that holds, and the path itself
    when neither does (a caller must never crash on a display string).
    """
    for home in (APP_HOME, ROOT_DIR):
        try:
            return path.relative_to(home)
        except ValueError:
            continue
    return path


def resolve_app_path(relative: str | Path) -> Path:
    """Map an app-relative path (the shape the skills loader reports) to a file.

    Both skill trees report the CHECKOUT shape (``skills/auto/…``) no matter
    which home they live in, so a reader asks here: the file under APP_HOME
    wins when it exists, else the shipped one under ROOT_DIR. In a checkout the
    two are the same tree and this is a plain join.
    """
    rel = Path(str(relative).lstrip("./"))
    candidate = APP_HOME / rel
    if candidate.exists():
        return candidate
    return ROOT_DIR / rel


def skills_loader_roots() -> tuple[Path, ...]:
    """Every root the skill loader scans, deduplicated.

    A checkout has one root; a packaged build has two — the shipped ``builtin``
    tree (read-only) and the writable ``auto`` / ``plugins`` tree under
    APP_HOME.
    """
    if USER_SKILLS_DIR == SKILLS_DIR:
        return (SKILLS_DIR,)
    return (SKILLS_DIR, USER_SKILLS_DIR)


_EXPERT_ID_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")


def validate_expert_id(expert_id: str) -> str:
    """Validate an expert name used as a single filesystem segment.

    Expert ids come from the HTTP query string and from tool metadata, so the
    same rule as the expert registry must be applied before any path join —
    otherwise ``?expert_id=../../..`` could escape the private skill tree.
    """
    name = str(expert_id or "").strip()
    if not name or len(name) > 64 or not set(name) <= _EXPERT_ID_CHARS:
        raise ValueError(f"invalid expert id {expert_id!r}: use 1-64 letters, digits, ._-")
    return name


def expert_skills_dir(expert_id: str) -> Path:
    """Root of one expert's private skill tree (lazy-created by callers)."""
    return EXPERT_SKILLS_DIR / validate_expert_id(expert_id)


def expert_auto_skills_dir(expert_id: str) -> Path:
    """The ``auto`` skills an expert writes for itself."""
    return expert_skills_dir(expert_id) / "auto"


def expert_plugin_skills_dir(expert_id: str) -> Path:
    """Third-party skill copies belonging to one expert."""
    return expert_skills_dir(expert_id) / "plugins"


def expert_skills_state_file(expert_id: str) -> Path:
    """Active-state file for one expert's third-party skills."""
    return expert_plugin_skills_dir(expert_id) / ".state.json"


def asset_library_skill_dir(name: str) -> Path:
    """Directory of one skill in the central repository."""
    clean = validate_expert_id(name)
    return ASSET_LIBRARY_SKILLS_DIR / clean


# i18n workspace templates (locale code -> subdirectory under WORKSPACE_TEMPLATE_DIR).
# Kept in sync with the client locales: en (default), zh, ja, ko.
WORKSPACE_TEMPLATE_LANGS: tuple[str, ...] = ("zh", "en", "ja", "ko")
# Fallback language used when a requested locale has no template directory.
# Configurable via WORKSPACE_TEMPLATE_LANG in the project-root sherry.jsonc.
DEFAULT_WORKSPACE_TEMPLATE_LANG = str(get_sherry_setting("WORKSPACE_TEMPLATE_LANG")).strip().lower()


def resolve_workspace_template_lang(lang: str | None = None) -> str:
    """Resolve a requested template language to an available locale code.

    Falls back to ``DEFAULT_WORKSPACE_TEMPLATE_LANG`` when ``lang`` is falsy,
    not one of the supported languages, or when the matching template
    subdirectory does not exist on disk.

    Args:
        lang: Requested language code, e.g. ``"en"``. ``None`` uses the default.

    Returns:
        A locale code from ``WORKSPACE_TEMPLATE_LANGS`` that has an existing
        template subdirectory (geometry guaranteed by the default fallback).
    """
    requested = (lang or DEFAULT_WORKSPACE_TEMPLATE_LANG).strip().lower()
    # Requested first, then the default — deduplicated (the old ternary had both
    # branches identical, so a requested value equal to the default was tried
    # twice).
    candidates = [requested]
    if requested != DEFAULT_WORKSPACE_TEMPLATE_LANG:
        candidates.append(DEFAULT_WORKSPACE_TEMPLATE_LANG)
    for code in candidates:
        if code in WORKSPACE_TEMPLATE_LANGS and (WORKSPACE_TEMPLATE_DIR / code).is_dir():
            return code
    return DEFAULT_WORKSPACE_TEMPLATE_LANG


def resolve_workspace_template_dir(lang: str | None = None) -> Path:
    """Return the template directory for ``lang``, falling back to a default."""
    return WORKSPACE_TEMPLATE_DIR / resolve_workspace_template_lang(lang)


def is_allowed_skill_path(skill_file: Path, skills_dir: Path | None = None) -> bool:
    """Return True when *skill_file* lives under an allowed skill root.

    ``skills_dir`` defaults to :data:`SKILLS_DIR`; callers that override the
    skills root (e.g. tests) pass it explicitly.

    BOTH sides are resolved before the containment check: a lexically
    under-root path can still be a symlink to somewhere else, and a skill
    directory or ``SKILL.md`` plantable by a third-party install must not let
    discovery read (or a later write follow) content outside the tree. A
    symlink that resolves back INSIDE the root stays allowed, and a symlinked
    root itself works because both sides go through ``resolve()``. An
    unresolvable path (loop / permission) fails closed.
    """
    base = SKILLS_DIR if skills_dir is None else skills_dir
    try:
        rel = skill_file.resolve().relative_to(base.resolve())
    except (OSError, RuntimeError, ValueError):
        return False
    return bool(rel.parts) and rel.parts[0] in SKILL_DISCOVERY_ROOTS


# ── Plan / boulder path resolution (single source of truth) ────────────────
# Plans live in each session tree (``workspace/sessions/<session_id>/plans/``).
# Active-work state and the evidence ledger live under ``src/data/``. These
# locations are Sherry-owned by contract: no external orchestration directory
# participates in plan, boulder or ledger resolution.
# ``ROOT_DIR`` / ``SESSIONS_DIR`` / ``SRC_DIR`` are read at call time so tests
# can repoint them.


def is_safe_session_segment(session_id: str) -> bool:
    """Return True when *session_id* is a safe single path segment.

    Rejects empty, ``.`` / ``..``, and any value containing a path separator.
    Unlike :func:`pub.func.validator.session_id.is_safe_session_id`, this rule
    is path-root agnostic: plan directories anchor to ``SESSIONS_DIR``, not
    ``SRC_DIR``, so the containment check there does not apply.
    """
    if not session_id or session_id in (".", ".."):
        return False
    return "/" not in session_id and "\\" not in session_id


def session_plans_dir(session_id: str) -> Path | None:
    """Return the session's plan directory, or ``None`` for an unsafe id.

    The directory is ``SESSIONS_DIR/<session_id>/plans``. Unsafe session ids
    (empty / ``.`` / ``..`` / containing a path separator) yield ``None`` so
    callers fail open instead of escaping the sessions root.

    Note: ``clear_session`` removes ``SESSIONS_DIR/<session_id>/`` wholesale,
    so deleting a session also deletes its plans.
    """
    if not is_safe_session_segment(session_id):
        return None
    return SESSIONS_DIR / session_id / "plans"


def _is_plain_relative_ref(candidate: Path) -> bool:
    """True when a relative plan reference may be rooted at ``ROOT_DIR``.

    Plans are user-visible workspace artifacts: a reference that enters a
    hidden (dot-prefixed) tooling directory, or traverses upwards, never names
    a plan file and must not resolve.
    """
    parts = candidate.parts
    if not parts or ".." in parts:
        return False
    return not parts[0].startswith(".")


def resolve_plan_path(plan_ref: str | Path | None, session_id: str | None = None) -> Path | None:
    """Resolve a plan reference to an existing file, or ``None``.

    Accepted forms, in priority order:

    1. **Session-scoped** — a bare filename (``x.md``) or any reference whose
       basename exists under ``SESSIONS_DIR/<session_id>/plans/``.
    2. **Repo-relative** — ``ROOT_DIR / ref`` when that file exists and the
       reference is a plain (non-hidden, non-traversing) path; covers explicit
       paths (``workspace/sessions/<id>/plans/x.md``). References into hidden
       tooling directories or upwards out of the repo never resolve.

    The reference is never guessed: a missing file returns ``None``.
    """
    if plan_ref is None:
        return None
    ref = str(plan_ref).strip()
    if not ref:
        return None

    candidate = Path(ref)
    if candidate.is_absolute():
        return candidate if candidate.is_file() else None

    if session_id:
        plans_dir = session_plans_dir(session_id)
        if plans_dir is not None:
            scoped = plans_dir / candidate.name
            if scoped.is_file():
                return scoped

    rooted = ROOT_DIR / candidate
    if _is_plain_relative_ref(candidate) and rooted.is_file():
        return rooted

    return None


def resolve_boulder_path() -> Path:
    """Return the absolute active-work pointer path (``SRC_DIR/data/boulder.json``).

    The pointer records the plan work the execution protocol is driving. A
    missing file means "no active work" — every reader treats it as a safe
    default, never as an error.
    """
    return SRC_DIR / "data" / "boulder.json"


def resolve_registry_db_path() -> Path:
    """Return the shared registry SQLite path (``SRC_DIR/data/registry.db``).

    One file holds the subagent run registry, TaskFlow flows, todos and the
    evidence ledger. They are separate tables with separate repositories; the
    shared file removes the four-file scatter and lets flow-scoped evidence be
    read without cross-database plumbing.
    """
    return SRC_DIR / "data" / "registry.db"


def resolve_evidence_ledger_path() -> Path:
    """Return the absolute evidence-ledger SQLite path (``SRC_DIR/data/registry.db``).

    The ledger deliberately stays repo-scoped (not session-scoped): it is the
    audit trail shared across sessions that verify the same plan. The legacy
    ``evidence-ledger.jsonl`` beside it is imported once on first open and then
    renamed to ``.migrated``. The ``data`` directory is created on first access.
    """
    return resolve_registry_db_path()


def subagent_model_caps_path() -> Path:
    """Return the per-model structured-output capability labels path.

    ``SRC_DIR/data/subagent_model_caps.json`` — one persisted level per
    ``(provider, model)`` so a model that rejected a structured-output strategy
    is not probed again by every later subagent. Read at call time (``SRC_DIR``
    is repointed by tests); a missing file means "every model starts at 0".
    """
    return SRC_DIR / "data" / "subagent_model_caps.json"


def model_capabilities_runtime_path() -> Path:
    """Return the learned multimodal-capability labels path.

    ``SRC_DIR/data/model_capabilities_runtime.json`` — only models NOT declared
    in the tracked catalog are learned here; a declared model always follows
    the catalog (or the ``sherry.jsonc`` override). Read at call time so tests
    can repoint ``SRC_DIR``; a missing file means "nothing learned yet".
    """
    return SRC_DIR / "data" / "model_capabilities_runtime.json"


#: Warn-once guard for an invalid configured project directory (see
#: :func:`resolve_default_project_dir`). Tool calls resolve the default on the
#: cold path, so a bad value would otherwise log per call.
_warned_invalid_project_dir = False


def validate_project_dir(value: str | os.PathLike[str]) -> Path:
    """Validate a project directory supplied by an operator or a session.

    Returns the resolved absolute directory. Raises ``ValueError`` when the
    value is empty, relative (there is no stable base to resolve it against),
    missing, unreadable, not a directory, or a symlink loop — ``Path.resolve``
    stops silently on loops, so they are surfaced here as an error instead of
    resolving to something unexpected.

    Deliberately strict for *input* validation; :func:`resolve_default_project_dir`
    wraps it with the always-boot fallback used at startup.
    """
    raw = str(value).strip()
    if not raw:
        raise ValueError("project directory is empty")
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        raise ValueError(f"project directory must be an absolute path: {raw!r}")
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as e:
        raise ValueError(f"project directory cannot be resolved: {raw!r} ({e})") from e
    if not resolved.is_dir():
        raise ValueError(f"project directory is not a directory: {raw!r}")
    return resolved


def resolve_default_project_dir() -> Path:
    """The process-level default project directory.

    Precedence: ``SHERRY_PROJECT_DIR`` (read at call time — tests and operators
    repoint it, the same contract as :func:`resolve_approval_store_path`) →
    the ``project_dir`` key of ``sherry.jsonc`` → ``ROOT_DIR``. The final
    fallback keeps the pre-project-binding behaviour byte-for-byte.

    A configured value that fails :func:`validate_project_dir` never raises
    here — the server must always boot — but the fallback is *visible*: one
    warning per process naming the bad value, so a typo cannot silently leave
    the agent working inside the sherry checkout.
    """
    global _warned_invalid_project_dir
    configured = os.environ.get("SHERRY_PROJECT_DIR", "").strip()
    source = "SHERRY_PROJECT_DIR"
    if not configured:
        configured = str(get_sherry_setting("project_dir") or "").strip()
        source = "sherry.jsonc project_dir"
    if not configured:
        return ROOT_DIR
    try:
        return validate_project_dir(configured)
    except ValueError as e:
        if not _warned_invalid_project_dir:
            _warned_invalid_project_dir = True
            from loguru import logger

            logger.warning(
                "Invalid {} value ignored (falling back to the repository root {}): {}",
                source,
                ROOT_DIR,
                e,
            )
        return ROOT_DIR


def resolve_approval_store_path() -> Path:
    """Return the absolute tool-approval store path (``SRC_DIR/data/approvals.json``).

    The store is Sherry-owned runtime state — the same repo-scoped ``src/data``
    tree as the boulder pointer and the evidence ledger — so it never leaks into
    the tracked persona workspace. ``SRC_DIR`` is read at call time (tests
    repoint it), and the ``SHERRY_APPROVAL_STORE_PATH`` environment variable
    overrides the location outright (tests and operators). A missing file means
    "no recorded decisions", never an error.
    """
    override = os.environ.get("SHERRY_APPROVAL_STORE_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return SRC_DIR / "data" / "approvals.json"


def resolve_command_rules_path() -> Path:
    """Return the user-level JSON command-rules path.

    Sherry-owned runtime state (``SRC_DIR/data/command_rules.json``) with the
    ``SHERRY_COMMAND_RULES_PATH`` override, mirroring the other ``SRC_DIR/data``
    stores.  Project directories are never consulted: there is no project trust
    model, so a cloned repository cannot authorize commands.
    """
    override = os.environ.get("SHERRY_COMMAND_RULES_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return SRC_DIR / "data" / "command_rules.json"


def resolve_high_risk_guard_path() -> Path:
    """Return the absolute high-risk guard SQLite path.

    ``SRC_DIR/data/high_risk_guard.db`` holds both the keyword table and the
    executed-operation ledger. It is Sherry-owned runtime state (same tree as
    the boulder pointer and the evidence ledger), read at call time so tests can
    repoint ``SRC_DIR``; ``SHERRY_HIGH_RISK_GUARD_PATH`` overrides it outright.
    """
    override = os.environ.get("SHERRY_HIGH_RISK_GUARD_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return SRC_DIR / "data" / "high_risk_guard.db"


def file_locks_dir() -> Path:
    """Return the cross-process file-lock directory (``SRC_DIR/data/locks``).

    The file tools' advisory ``flock`` files live here — one per canonical
    target path — instead of beside the sources, so a project tree never gains
    lock-file litter. ``SRC_DIR`` is read at call time (tests repoint it), and
    ``SHERRY_FILE_LOCKS_DIR`` overrides the location outright (tests need a
    scratch directory per case). The lock helper creates the directory on
    demand; nothing needs to pre-create it.
    """
    override = os.environ.get("SHERRY_FILE_LOCKS_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return SRC_DIR / "data" / "locks"


def isolated_workspaces_dir() -> Path:
    """Return the isolated-workspace directory (``SRC_DIR/data/isolated``).

    An isolated subagent works in ``<here>/<run slug>/tree`` — a copy of the
    parent's project directory — and the merge reads it back on completion.
    Keeping it under ``src/data`` means an isolation copy never lands inside the
    user's project. ``SRC_DIR`` is read at call time (tests repoint it), and
    ``SHERRY_ISOLATED_WORKSPACES_DIR`` overrides the location outright.
    """
    override = os.environ.get("SHERRY_ISOLATED_WORKSPACES_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return SRC_DIR / "data" / "isolated"
