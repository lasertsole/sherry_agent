"""Shared harness for container-backed external benchmarks.

Two external suites (``deepswe`` and ``terminal_bench``) need the same three
things: the benchmark's own Docker environment, a copy of its working tree the
agent's FILE tools can edit, and a ``terminal`` tool whose commands execute
INSIDE that environment. This module owns that bridge.

Design rules (the measurement is only as honest as these):

- the agent is the REAL main agent (``server.service.stream.messages.async_generate``);
  only the ``terminal`` tool is replaced, by one that runs ``docker exec``;
- the working tree is bind-mounted into the container at its own host path AND
  at the task's container working directory, so a file edited by ``write_file``
  is the same bytes the container's tests see;
- each ``terminal`` call restores the previous call's cwd and exported
  environment, approximating the persistent tmux shell the official harnesses
  give their agents (a fresh ``docker exec`` alone would forget ``cd``/``export``);
- the benchmark's verifier is the judge; a harness failure (Docker missing, an
  image that cannot build, a verifier crash) is never reported as a model
  failure;
- every Docker-shaped prerequisite is checked BEFORE a model call. A suite that
  cannot run says so loudly and exits non-zero — a skipped suite is not a pass.

Docker is required at RUN time. Importing this module does not touch Docker, so
the unit tests and the suites' ``--dry-run`` path stay hermetic.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The benchmark clones live OUTSIDE the repository: a 500 MB task tree inside
#: ``evals/results`` would slow every repo-wide ripgrep/gate run (the same reason
#: an external suite deletes its per-instance venvs).
CACHE_ROOT = Path(os.environ.get("SHERRY_EVAL_CACHE", str(Path.home() / ".cache" / "sherry_evals")))

#: Tools removed from the main agent for a container-backed arm. The
#: background-terminal tools would execute on the HOST, not in the task
#: container, and the web tools would hand the agent the internet the benchmark
#: withholds. ``terminal`` is not here: it is REPLACED, not removed.
#: ``python_repl`` stays listed so arms that never install the container bridge
#: keep the host tool out; ``install_terminal_bridge`` adds a container-backed
#: replacement when the image ships Python (and removes it when it does not).
DISABLED_TOOLS = frozenset(
    {
        "python_repl",
        "terminal_bg",
        "web",
    }
)
#: The merged browser tool plus its legacy per-verb names; the benchmark keeps
#: every browser surface off the container-backed arms.
_DISABLED_PREFIXES = ("browser",)

#: Cap for one tool result (head + tail); the terminal tool's own eviction guard
#: is bypassed by the bridge, so the bridge owns the bound.
_OUTPUT_HEAD = 50_000
_OUTPUT_TAIL = 50_000

_STATE_DIR = "/tmp/.sherry-eval"
_STATE_ENV = f"{_STATE_DIR}/env"
_STATE_CWD = f"{_STATE_DIR}/cwd"


# ── Subprocess helpers ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class CommandResult:
    """One subprocess result with stdout+stderr already merged."""

    exit_code: int
    output: str
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        """Whether the process exited zero within its timeout."""
        return self.exit_code == 0 and not self.timed_out


def run(argv: list[str], *, timeout: float = 120.0, cwd: Path | None = None) -> CommandResult:
    """Run a host process, never raising for a nonzero exit or a timeout."""
    try:
        completed = subprocess.run(
            argv,
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        return CommandResult(127, f"{argv[0]}: {exc}")
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", "replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        return CommandResult(124, f"{stdout}{stderr}", True)
    return CommandResult(completed.returncode, f"{completed.stdout}{completed.stderr}")


def container_bin() -> str:
    """The container engine binary the bench arms drive.

    ``SHERRY_EVAL_CONTAINER_BIN`` pins one explicitly (``docker`` / ``podman``);
    the default prefers docker and falls back to podman, whose CLI is
    docker-compatible for everything the bench arms use (run/exec/cp/pull/
    build/inspect). The DeepSWE arms never publish ports and run with
    ``--network none``, which is also the WSL2/podman path that needs no
    netavark bridge rules.
    """
    pinned = os.environ.get("SHERRY_EVAL_CONTAINER_BIN", "").strip().lower()
    if pinned in {"docker", "podman"}:
        return pinned
    for candidate in ("docker", "podman"):
        if shutil.which(candidate) is not None:
            return candidate
    return "docker"


def _docker(args: list[str], *, timeout: float = 120.0) -> CommandResult:
    return run([container_bin(), *args], timeout=timeout)


def docker_available() -> tuple[bool, str]:
    """Whether a container CLI (docker or podman) and a reachable engine exist.

    The probe is deliberately format-less: podman's ``info`` does not support
    docker's ``{{.ServerVersion}}`` template (its report has no such field), so
    a formatted probe reported a WORKING podman engine as unusable.
    """
    binary = container_bin()
    if shutil.which(binary) is None:
        return False, f"the {binary} CLI is not on PATH"
    result = _docker(["info"], timeout=20.0)
    if not result.ok:
        return False, result.output.strip()[-600:] or f"{binary} info failed"
    first = result.output.strip().splitlines()[0] if result.output.strip() else ""
    return True, f"{binary} {first}".strip()


# ── Dataset acquisition ─────────────────────────────────────────────────────


def sync_repo(cache_dir: Path, url: str, pin: str, *, label: str) -> tuple[Path, str]:
    """Clone (once) and check out *pin*; return the checkout and its commit.

        The clone forces ``core.autocrlf=false`` + ``core.eol=lf``: benchmark task
        trees embed Linux scripts and patches that run inside containers, and a
        Windows host with ``autocrlf=true`` materializes them as CRLF — the
        verifier's ``test.sh`` then dies on ``set: pipefail
    : invalid option``.
        A cache cloned BEFORE this rule is repaired in place.
    """
    if not (cache_dir / ".git").is_dir():
        if cache_dir.exists() and any(cache_dir.iterdir()):
            raise RuntimeError(f"{label} cache exists but is not a git checkout: {cache_dir}")
        cache_dir.parent.mkdir(parents=True, exist_ok=True)
        print(f"[evals] cloning {label} into {cache_dir} …", flush=True)
        clone = run(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "-c",
                "core.autocrlf=false",
                "-c",
                "core.eol=lf",
                url,
                str(cache_dir),
            ],
            timeout=1800.0,
        )
        if not clone.ok:
            raise RuntimeError(f"could not clone {label}: {clone.output[-1500:]}")
    else:
        _repair_crlf_cache(cache_dir, label=label)
    # A local checkout may sit at another commit; fetch the pinned one when the
    # object is not already present locally.
    head = run(["git", "-C", str(cache_dir), "rev-parse", "HEAD"], timeout=30.0)
    current = head.output.strip() if head.ok else ""
    if pin and current != pin:
        has = run(
            ["git", "-C", str(cache_dir), "cat-file", "-e", f"{pin}^{{commit}}"],
            timeout=30.0,
        )
        if not has.ok:
            fetch = run(
                ["git", "-C", str(cache_dir), "fetch", "--depth", "1", "origin", pin],
                timeout=900.0,
            )
            if not fetch.ok:
                raise RuntimeError(
                    f"could not fetch pinned {label} commit {pin}: {fetch.output[-1500:]}"
                )
        checkout = run(["git", "-C", str(cache_dir), "checkout", "--detach", pin], timeout=120.0)
        if not checkout.ok:
            raise RuntimeError(f"could not check out {pin}: {checkout.output[-1000:]}")
        current = pin
    return cache_dir, current


def _repair_crlf_cache(cache_dir: Path, *, label: str) -> None:
    """Re-materialize a dataset cloned under ``autocrlf=true`` (CRLF poison).

    The check is cheap (one ``git config`` read); the repair rewrites the
    worktree once, after which the local config keeps it LF.
    """
    current = run(["git", "-C", str(cache_dir), "config", "--get", "core.autocrlf"], timeout=30.0)
    if current.output.strip().lower() in {"", "false", "input"}:
        return
    print(
        f"[evals] {label} cache was cloned with core.autocrlf=true (CRLF worktree); "
        "re-materializing it with LF …",
        flush=True,
    )
    run(["git", "-C", str(cache_dir), "config", "core.autocrlf", "false"], timeout=30.0)
    run(["git", "-C", str(cache_dir), "config", "core.eol", "lf"], timeout=30.0)
    run(["git", "-C", str(cache_dir), "rm", "--cached", "-r", "-q", "."], timeout=300.0)
    reset = run(["git", "-C", str(cache_dir), "reset", "--hard", "-q"], timeout=600.0)
    if not reset.ok:
        raise RuntimeError(f"could not re-materialize {label} with LF: {reset.output[-1000:]}")


def local_or_cloned(
    env_var: str,
    cache_dir: Path,
    url: str,
    pin: str,
    *,
    label: str,
    subdir: str,
) -> tuple[Path, str]:
    """Resolve a task tree from ``<env_var>`` (a checkout or the tree itself)."""
    override = os.environ.get(env_var, "").strip()
    if override:
        root = Path(override).expanduser()
        tasks = root / subdir
        chosen = tasks if tasks.is_dir() else root
        if not chosen.is_dir():
            raise RuntimeError(f"{env_var} does not name a task tree: {root}")
        commit = "local"
        if (root / ".git").is_dir():
            head = run(["git", "-C", str(root), "rev-parse", "HEAD"], timeout=30.0)
            commit = head.output.strip() if head.ok else "unknown"
        return chosen, commit
    checkout, commit = sync_repo(cache_dir, url, pin, label=label)
    return checkout / subdir, commit


# ── Docker containers ───────────────────────────────────────────────────────


def _created_id(result: CommandResult) -> str:
    if not result.ok:
        raise RuntimeError(f"{container_bin()} run failed: {result.output[-1500:]}")
    lines = [line.strip() for line in result.output.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError("docker run returned no container id")
    return lines[-1]


def create_container(
    image: str,
    name: str,
    *,
    workdir: str | None = None,
    mounts: tuple[tuple[str, str], ...] = (),
    network: str | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 300.0,
) -> str:
    """Start a keep-alive container from *image* and return its id."""
    args = [
        "run",
        "-d",
        "--name",
        name,
        "--label",
        "sherry-eval=1",
        "--entrypoint",
        "/bin/sh",
    ]
    for source, target in mounts:
        args += ["-v", f"{source}:{target}"]
    if workdir:
        args += ["-w", workdir]
    if network:
        args += ["--network", network]
    for key, value in (env or {}).items():
        args += ["-e", f"{key}={value}"]
    if container_bin() == "podman":
        # podman propagates the host/VM proxy env into EVERY container by
        # default. The benchmark containers are network-less, and a dead
        # proxy (127.0.0.1:7897 on this host) makes the task's own test suite
        # proxy its localhost connections and fail P2P en masse.
        args += ["--http-proxy=false"]
    args += [image, "-c", "sleep 2147483647"]
    try:
        return _created_id(_docker(args, timeout=timeout))
    except Exception:
        # podman creates the container BEFORE starting it; a failed start left a
        # "Created" husk behind that blocked the next run under the same name.
        _docker(["rm", "-f", name], timeout=60.0)
        raise


def remove_container(container: str) -> None:
    """Best-effort force removal (a dead daemon must not mask a real result)."""
    if container:
        _docker(["rm", "-f", container], timeout=60.0)


def pull_image(image: str, *, timeout: float = 1800.0) -> CommandResult:
    """Pull an image; a present image returns fast (Docker checks the manifest)."""
    print(f"[evals] {container_bin()} pull {image} …", flush=True)
    return _docker(["pull", image], timeout=timeout)


def build_image(
    tag: str,
    context: Path,
    *,
    timeout: float = 1800.0,
    network: str | None = None,
) -> CommandResult:
    """Build a task/verifier image from a context directory.

    ``network`` pins the build-time network mode. This matters on podman/WSL2:
    every ``RUN`` step creates a throwaway container whose bridge setup needs
    nftables, which the WSL2 kernel does not ship — so a network-less build
    both restores portability and keeps an offline verifier offline.
    ``SHERRY_EVAL_BUILD_NETWORK`` overrides the default for builds that really
    need to fetch (set it to ``host`` on WSL2 podman).
    """
    engine = container_bin()
    mode = (
        network
        if network is not None
        else (os.environ.get("SHERRY_EVAL_BUILD_NETWORK", "").strip() or None)
    )
    print(f"[evals] {engine} build -t {tag} {context} …", flush=True)
    args = ["build", "-q", "-t", tag]
    if mode:
        args += ["--network", mode]
    args += [str(context)]
    return _docker(args, timeout=timeout)


def image_exists(image: str) -> bool:
    """Whether a local Docker image with this reference exists."""
    return _docker(["image", "inspect", image], timeout=60.0).ok


def image_workdir(image: str) -> str:
    """The image's configured working directory (``/app`` when unset)."""
    result = _docker(
        ["image", "inspect", "--format", "{{.Config.WorkingDir}}", image],
        timeout=60.0,
    )
    value = result.output.strip()
    return value if result.ok and value else "/app"


def _extract_with_cp(container: str, workdir: str, host_dir: Path, timeout: float) -> CommandResult:
    return _docker(["cp", f"{container}:{workdir}/.", str(host_dir)], timeout=timeout)


def _extract_with_tar(container: str, workdir: str, host_dir: Path, timeout: float) -> bool:
    """Stream the container tree through the host tar (keeps host ownership)."""
    if shutil.which("tar") is None:
        return False
    try:
        producer = subprocess.Popen(
            [container_bin(), "exec", container, "tar", "-C", workdir, "-cf", "-", "."],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert producer.stdout is not None
        consumer = subprocess.Popen(
            ["tar", "-C", str(host_dir), "-xf", "-"],
            stdin=producer.stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        producer.stdout.close()
        try:
            _, consumer_err = consumer.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            producer.kill()
            consumer.kill()
            return False
        producer_err = producer.stderr.read() if producer.stderr is not None else b""
        producer.wait(timeout=30.0)
        if producer.returncode == 0 and consumer.returncode == 0:
            return True
        detail = (producer_err + (consumer_err or b"")).decode("utf-8", "replace")
        print(
            f"[evals] tar extraction failed ({detail[-300:]}); falling back to docker cp",
            flush=True,
        )
        return False
    except (OSError, subprocess.SubprocessError):
        return False


def _make_writable(root: Path) -> None:
    """Give the invoking user write access after a container extraction."""
    for path in [root, *root.rglob("*")]:
        if path.is_symlink():
            continue
        try:
            mode = path.stat().st_mode
            # The container runs as root and may create root-owned files in the
            # bind mount. Opening the tree up lets the host-side file tools do
            # their atomic rename over them; this tree is a throwaway copy.
            wanted = mode | (0o777 if path.is_dir() else 0o666)
            if wanted != mode:
                path.chmod(wanted)
        except OSError:
            pass


def extract_workdir(
    image: str,
    workdir: str,
    host_dir: Path,
    *,
    name: str,
    timeout: float = 1800.0,
) -> None:
    """Copy the image's task tree to *host_dir* (fresh, writable by this user)."""
    if host_dir.exists():
        shutil.rmtree(host_dir)
    host_dir.mkdir(parents=True, exist_ok=True)
    # network=none: this container only serves exec/cp, and podman-on-WSL2
    # cannot create the default bridge (netavark needs nftables).
    container = create_container(image, name, workdir="/", network="none")
    try:
        check = _docker(
            ["exec", container, "/bin/sh", "-c", f"test -d {shlex.quote(workdir)}"],
            timeout=60.0,
        )
        if not check.ok:
            # A task may rely on a base image that omits the directory; the bind
            # mount creates it on the agent container anyway, so an empty tree is
            # the correct starting state.
            made = _docker(
                ["exec", container, "/bin/sh", "-c", f"mkdir -p {shlex.quote(workdir)}"],
                timeout=60.0,
            )
            if not made.ok:
                raise RuntimeError(
                    f"the task workdir {workdir} is unavailable in {image}: {made.output[-500:]}"
                )
        if os.name != "nt" and _extract_with_tar(container, workdir, host_dir, timeout):
            pass
        else:
            copied = _extract_with_cp(container, workdir, host_dir, timeout)
            if not copied.ok:
                raise RuntimeError(
                    f"could not copy {workdir} out of {image}: {copied.output[-1500:]}"
                )
        _make_writable(host_dir)
    finally:
        remove_container(container)


def start_agent_container(
    image: str,
    name: str,
    *,
    host_workdir: Path,
    workdir: str,
    network: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Start the task container with the host tree mounted at both paths."""
    if os.name == "nt":
        # A Windows host path cannot exist inside the Linux container, so the
        # tree is mounted ONLY at the task's expected path; the bridge
        # translates host paths in commands (see DockerBridge).
        mounts = [(str(host_workdir), str(workdir))]
    else:
        mounts = [(str(host_workdir), str(host_workdir))]
        if str(workdir) != str(host_workdir):
            mounts.append((str(host_workdir), str(workdir)))
    print(
        f"[evals] starting {name} from {image} (tree {host_workdir} -> {workdir}, "
        f"network={network or 'default'}) …",
        flush=True,
    )
    container = create_container(
        image,
        name,
        # On Windows the container only has the task path; the POSIX design
        # (tree mounted at the mirrored host path too) cannot exist there.
        workdir=workdir if os.name == "nt" else str(host_workdir),
        mounts=tuple(mounts),
        network=network,
        env=env,
    )
    try:
        _inject_ripgrep(container)
    except Exception as exc:  # noqa: BLE001 - harness tooling must not fail a run
        print(f"[evals] ripgrep injection failed: {exc}", flush=True)
    return container


#: Container path where ``_inject_ripgrep`` puts the host ripgrep binary.
_CONTAINER_RG_PATH = "/usr/local/bin/rg"


def _host_rg_path() -> str | None:
    """The host-side ripgrep binary path the container injection copies from."""
    rg = shutil.which("rg")
    if rg:
        return rg
    try:
        from agent.tools.pub_base.rg_resolver import resolve_rg

        return resolve_rg()
    except Exception:  # noqa: BLE001 - tooling probe, never fatal
        return None


def _inject_ripgrep(container: str) -> None:
    """Best-effort: put the host ripgrep on the task container's PATH.

    Task images are minimal and ship no ``rg``. Production terminals run on the
    host, where ripgrep resolves, so Sherry's shell-search hint points at it; a
    container without rg makes every hint unactionable and reads as a model
    preference failure rather than a missing tool. The host binary is static,
    so a copy works for the same architecture. ``SHERRY_EVAL_INJECT_RG=0``
    keeps a pristine container for comparisons.
    """
    if os.environ.get("SHERRY_EVAL_INJECT_RG", "1").strip().lower() in {
        "0",
        "false",
        "no",
        "off",
    }:
        return
    rg = _host_rg_path()
    if not rg:
        return
    target = _CONTAINER_RG_PATH
    copied = _docker(["cp", rg, f"{container}:{target}"], timeout=120.0)
    if not copied.ok:
        print(f"[evals] ripgrep injection skipped: {copied.output[-300:]}", flush=True)
        return
    verified = _docker(["exec", container, target, "--version"], timeout=60.0)
    if verified.ok:
        first = verified.output.strip().splitlines()
        print(
            f"[evals] ripgrep available in the task container ({first[0] if first else 'ok'})",
            flush=True,
        )
        return
    # A copy that cannot run (arch/libc mismatch) would answer every exec with
    # the same error; remove it and continue with grep-only.
    _docker(["exec", container, "rm", "-f", target], timeout=60.0)
    print(f"[evals] ripgrep injection ignored: {verified.output[-300:]}", flush=True)


# ── The terminal bridge ─────────────────────────────────────────────────────


def _truncate(text: str) -> str:
    if len(text) <= _OUTPUT_HEAD + _OUTPUT_TAIL:
        return text
    omitted = len(text) - _OUTPUT_HEAD - _OUTPUT_TAIL
    return (
        text[:_OUTPUT_HEAD]
        + f"\n… [{omitted} chars omitted by the eval bridge] …\n"
        + text[-_OUTPUT_TAIL:]
    )


def _join_commands(commands: str | list[str]) -> str:
    if isinstance(commands, str):
        return commands
    return " && ".join(str(command) for command in commands)


class DockerBridge:
    """Executes shell commands inside one task container.

    Each call restores the cwd + exported environment of the previous call, so
    ``cd`` / ``export`` / ``source .venv/bin/activate`` behave like a persistent
    terminal. A background watchdog kills a hung command inside the container;
    the wrapper then still returns what was produced so far.
    """

    def __init__(
        self,
        container: str,
        *,
        host_workdir: Path,
        container_workdir: str | None = None,
    ) -> None:
        self.container = container
        self.host_workdir = str(host_workdir)
        # The product's rg hint may quote the host-resolved binary path (the
        # venv one when ``rg`` is not on PATH); the container has the injected
        # copy on PATH instead, so translate that host path at the boundary.
        self._host_rg_path = _host_rg_path()
        # The cwd the commands see INSIDE the container. On POSIX it mirrors the
        # host path (the tree is mounted twice); on Windows only the task path
        # exists, so the caller passes it and every command is translated.
        self.container_workdir = container_workdir or self.host_workdir
        self._state_env = f"{_STATE_ENV}-{uuid.uuid4().hex[:8]}"
        self._state_cwd = f"{_STATE_CWD}-{uuid.uuid4().hex[:8]}"

    def _translate(self, command: str) -> str:
        """Rewrite host paths in a command to their in-container locations."""
        translated = command.replace(self.host_workdir, self.container_workdir)
        forward = self.host_workdir.replace("\\", "/")
        if forward != self.host_workdir:
            translated = translated.replace(forward, self.container_workdir)
        if self._host_rg_path:
            translated = translated.replace(self._host_rg_path, _CONTAINER_RG_PATH)
        return translated

    def _script(self, command: str, timeout: int) -> str:
        cwd = shlex.quote(self.container_workdir)
        return (
            "set +e\n"
            f"mkdir -p {_STATE_DIR} 2>/dev/null\n"
            f'if [ -f "{self._state_env}" ]; then . "{self._state_env}" >/dev/null 2>&1; fi\n'
            f'__saved_cwd="$(cat "{self._state_cwd}" 2>/dev/null || true)"\n'
            f'if [ -n "$__saved_cwd" ] && cd "$__saved_cwd" 2>/dev/null; then :; else cd {cwd}; fi\n'
            f"( sleep {max(1, int(timeout))}; kill -TERM $$ ) >/dev/null 2>&1 &\n"
            "__watch=$!\n"
            f"{command}\n"
            "__rc=$?\n"
            'kill "$__watch" 2>/dev/null\n'
            f'pwd > "{self._state_cwd}" 2>/dev/null\n'
            f'export -p > "{self._state_env}" 2>/dev/null\n'
            "exit $__rc\n"
        )

    def _format(self, result: CommandResult, timeout: float) -> str:
        text = _truncate(result.output)
        if result.timed_out:
            text += f"\n[sherry-eval] command timed out after {timeout:.0f}s"
        elif result.exit_code != 0:
            text += f"\n[sherry-eval] exit code: {result.exit_code}"
        return text

    def exec(self, command: str, *, timeout: float = 300.0) -> str:
        """Run one command synchronously (the sync ``_run`` path)."""
        command = self._translate(command)
        result = _docker(
            [
                "exec",
                "-w",
                self.container_workdir,
                self.container,
                "/bin/bash",
                "-lc",
                self._script(command, int(timeout)),
            ],
            timeout=timeout + 20.0,
        )
        return self._format(result, timeout)

    def exec_at(self, workdir: str, command: str, *, timeout: float = 300.0) -> str:
        """Run one fresh command at *workdir* (the benchmark's test phase)."""
        command = self._translate(command)
        result = _docker(
            [
                "exec",
                "-w",
                self._translate(workdir),
                self.container,
                "/bin/bash",
                "-lc",
                command,
            ],
            timeout=timeout + 20.0,
        )
        return self._format(result, timeout)

    async def aexec(self, command: str, *, timeout: float = 300.0) -> str:
        """Run one command without blocking the event loop."""
        command = self._translate(command)
        argv = [
            container_bin(),
            "exec",
            "-w",
            self.container_workdir,
            self.container,
            "/bin/bash",
            "-lc",
            self._script(command, int(timeout)),
        ]
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
        except FileNotFoundError:
            return f"[sherry-eval] the {container_bin()} CLI is not on PATH"
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout + 20.0)
            result = CommandResult(
                process.returncode or 0, (stdout or b"").decode("utf-8", "replace")
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            result = CommandResult(124, "", True)
        return self._format(result, timeout)

    def copy_tests(self, task_dir: Path) -> None:
        """Copy ``run-tests.sh`` + ``tests/`` into ``/tests`` like the harness."""
        mkdir = _docker(
            ["exec", self.container, "/bin/sh", "-c", "mkdir -p /tests"],
            timeout=60.0,
        )
        if not mkdir.ok:
            raise RuntimeError(f"could not create /tests: {mkdir.output[-500:]}")
        script = task_dir / "run-tests.sh"
        copied = _docker(["cp", str(script), f"{self.container}:/tests/"], timeout=300.0)
        if not copied.ok:
            raise RuntimeError(f"could not copy run-tests.sh: {copied.output[-1000:]}")
        tests = task_dir / "tests"
        if tests.is_dir():
            copied = _docker(["cp", f"{tests}/.", f"{self.container}:/tests/"], timeout=600.0)
            if not copied.ok:
                raise RuntimeError(f"could not copy tests/: {copied.output[-1500:]}")

    def copy_source(self, source: Path, target_dir: str) -> None:
        """Copy one host file into a container directory (the oracle script)."""
        mkdir = _docker(
            ["exec", self.container, "/bin/sh", "-c", f"mkdir -p {shlex.quote(target_dir)}"],
            timeout=60.0,
        )
        if not mkdir.ok:
            raise RuntimeError(f"could not create {target_dir}: {mkdir.output[-500:]}")
        copied = _docker(
            ["cp", str(source), f"{self.container}:{target_dir.rstrip('/')}/"],
            timeout=300.0,
        )
        if not copied.ok:
            raise RuntimeError(f"could not copy {source.name}: {copied.output[-1000:]}")

    def execute_tests(self, *, workdir: str, timeout: float) -> str:
        """Run the already-copied ``/tests/run-tests.sh`` in the task container."""
        return self.exec_at(
            workdir,
            "TEST_DIR=/tests bash /tests/run-tests.sh",
            timeout=timeout,
        )

    def run_tests(self, task_dir: Path, *, workdir: str, timeout: float) -> str:
        """Copy the task's tests in and run them at the task's working directory."""
        self.copy_tests(task_dir)
        return self.execute_tests(workdir=workdir, timeout=timeout)


# ── Agent-side integration ─────────────────────────────────────────────────


def _resolve_terminal_timeout(requested: int | None, *, default: int, maximum: int) -> int:
    if requested is None or requested <= 0:
        return default
    return min(int(requested), maximum)


def _container_python_binary(bridge: Any) -> str | None:
    """``python`` / ``python3`` when the task container has an interpreter.

    ``python_repl`` is disabled for container-backed arms because the product
    tool runs the HOST interpreter; a container-backed replacement only makes
    sense where the image ships Python (every Python-repo task does). Non-Python
    images simply keep the tool off, exactly as before.
    """
    try:
        probe = bridge.exec(
            "command -v python >/dev/null 2>&1 && echo PY=python || "
            "(command -v python3 >/dev/null 2>&1 && echo PY=python3 || echo PY=none)",
            timeout=20,
        )
    except Exception:  # noqa: BLE001 - a probe failure means "no tool", never a crash
        return None
    for line in str(probe).splitlines():
        value = line.strip()
        if value.startswith("PY="):
            binary = value[3:].strip()
            return binary if binary in {"python", "python3"} else None
    return None


def _record_bridge_evidence(command: str, result: str, session_id: str, run_manager: Any) -> None:
    """Mirror the host tools' verification-evidence accounting for the container bridge.

    The bridge replaces ``terminal``/``python_repl`` and bypasses their normal
    evidence hooks; without this, completion/finish gates see only stale rows
    and force a redundant parent verification round.
    """
    try:
        sid = str(session_id or "").strip()
        if not sid:
            from agent.tools.pub_base.path_utils import _extract_session_id

            sid = str(_extract_session_id(run_manager) or "").strip()
        if not sid:
            return
        from agent.tools.pub_base.evidence_recorder import record_verification_evidence

        record_verification_evidence(command, result, sid)
        try:
            from agent.tools.terminal import _record_shell_writes

            _record_shell_writes(sid)
        except Exception:
            return
    except Exception:
        return


def install_terminal_bridge(bridge: DockerBridge) -> None:
    """Replace the main agent's ``terminal`` tool with the container bridge."""
    from langchain_core.tools import BaseTool
    from pydantic import ConfigDict, Field

    import agent.core as agent_core
    from agent.tools.python_repl import PYTHON_REPL_TIMEOUT, PythonReplInput
    from agent.tools.terminal import (
        TERMINAL_MAX_TIMEOUT,
        TERMINAL_TIMEOUT,
        SafeShellInput,
    )

    class DockerTerminalTool(BaseTool):
        """``terminal`` whose commands run in the task container."""

        name: str = "terminal"
        description: str = "Run shell commands on this Linux machine."
        args_schema: Any = SafeShellInput
        bridge: Any = Field(exclude=True)
        model_config = ConfigDict(arbitrary_types_allowed=True)

        @staticmethod
        def _command(commands: str | list[str]) -> str:
            return _join_commands(commands)

        @staticmethod
        def _timeout(requested: int | None) -> int:
            return _resolve_terminal_timeout(
                requested, default=TERMINAL_TIMEOUT, maximum=TERMINAL_MAX_TIMEOUT
            )

        def _run(
            self,
            commands: str | list[str],
            run_manager: Any = None,
            sandbox: bool = True,
            session_id: str = "",
            timeout: int | None = None,
            **kwargs: Any,
        ) -> str:
            del sandbox, kwargs
            command = self._command(commands)
            result = self.bridge.exec(command, timeout=self._timeout(timeout))
            _record_bridge_evidence(command, result, session_id, run_manager)
            return result

        async def _arun(
            self,
            commands: str | list[str],
            run_manager: Any = None,
            sandbox: bool = True,
            session_id: str = "",
            timeout: int | None = None,
            **kwargs: Any,
        ) -> str:
            del sandbox, kwargs
            command = self._command(commands)
            result = await self.bridge.aexec(command, timeout=self._timeout(timeout))
            _record_bridge_evidence(command, result, session_id, run_manager)
            return result

    class DockerPythonReplTool(BaseTool):
        """``python_repl`` whose code runs in the task container.

        The product tool executes on the host with the host interpreter; in a
        container arm that is the wrong environment (and a host-exec leak for
        child agents). This one sends the snippet to the container's own
        interpreter, so experiments see the task's dependencies and writes.
        """

        name: str = "python_repl"
        # Same sentence the model has always seen (agent/tools/python_repl.py).
        description: str = (
            "A Python shell. Use this to execute python commands. Input should be a "
            "valid python command. If you want to see the output of a value, you "
            "should print it out with `print(...)`."
        )
        args_schema: Any = PythonReplInput
        bridge: Any = Field(exclude=True)
        python_bin: str = "python"
        model_config = ConfigDict(arbitrary_types_allowed=True)

        def _command(self, code: str) -> str:
            return f"{self.python_bin} -c {shlex.quote(code)}"

        def _run(
            self,
            query: str,
            run_manager: Any = None,
            sandbox: bool = True,
            session_id: str = "",
            **kwargs: Any,
        ) -> str:
            del sandbox, kwargs
            result = self.bridge.exec(self._command(query), timeout=PYTHON_REPL_TIMEOUT)
            _record_bridge_evidence(query, result, session_id, run_manager)
            return result

        async def _arun(
            self,
            query: str,
            run_manager: Any = None,
            sandbox: bool = True,
            session_id: str = "",
            **kwargs: Any,
        ) -> str:
            del sandbox, kwargs
            result = await self.bridge.aexec(self._command(query), timeout=PYTHON_REPL_TIMEOUT)
            _record_bridge_evidence(query, result, session_id, run_manager)
            return result

    global _BRIDGE_HOLDER
    _BRIDGE_HOLDER["bridge"] = bridge
    _BRIDGE_HOLDER["terminal_cls"] = DockerTerminalTool
    _BRIDGE_HOLDER["python_bin"] = _container_python_binary(bridge)
    _BRIDGE_HOLDER["python_repl_cls"] = DockerPythonReplTool
    if _BRIDGE_HOLDER["python_bin"]:
        print(
            f"[evals] python_repl runs in the task container ({_BRIDGE_HOLDER['python_bin']})",
            flush=True,
        )
    else:
        print("[evals] python_repl disabled: no interpreter in the task container", flush=True)

    def _swap(tool_list: list) -> list:
        """Replace the entry named ``terminal`` (append when absent)."""
        for index, tool in enumerate(tool_list):
            if getattr(tool, "name", "") == "terminal":
                tool_list[index] = DockerTerminalTool(
                    bridge=_BRIDGE_HOLDER["bridge"],
                    metadata={"idempotent": False, "side_effect_scope": "system"},
                )
                return _swap_python_repl(tool_list)
        tool_list.append(
            DockerTerminalTool(
                bridge=_BRIDGE_HOLDER["bridge"],
                metadata={"idempotent": False, "side_effect_scope": "system"},
            )
        )
        return _swap_python_repl(tool_list)

    _swap(agent_core.get_agent_tools())
    _install_child_terminal_bridge(_swap)


def _swap_python_repl(tool_list: list, bridge: Any = None) -> list:
    """Replace (or append) ``python_repl`` with the container-backed tool.

    ``None`` in the holder means the container has no interpreter: the host
    tool is REMOVED, never left in place — running host Python against a task
    tree would use the wrong environment.
    """
    cls = _BRIDGE_HOLDER.get("python_repl_cls")
    python_bin = _BRIDGE_HOLDER.get("python_bin")
    if cls is None or not python_bin:
        tool_list[:] = [tool for tool in tool_list if getattr(tool, "name", "") != "python_repl"]
        return tool_list
    metadata = {
        "scope": "both",
        "concurrent_safe": False,
        "compactable": True,
        "prune_summary": "repl output",
        "delegation_pressure": "count",
        "idempotent": False,
        "side_effect_scope": "system",
        "high_risk": False,
        "scan_keywords": True,
    }
    bound = bridge if bridge is not None else _BRIDGE_HOLDER["bridge"]
    bridged = cls(bridge=bound, python_bin=python_bin, metadata=metadata)
    for index, tool in enumerate(tool_list):
        if getattr(tool, "name", "") == "python_repl":
            tool_list[index] = bridged
            return tool_list
    tool_list.append(bridged)
    return tool_list


def _make_bridged_terminal(bridge: Any) -> Any:
    """One bridged ``terminal`` tool bound to ``bridge`` (class from the install)."""
    cls = _BRIDGE_HOLDER.get("terminal_cls")
    if cls is None:
        raise RuntimeError("the container terminal bridge was never installed")
    return cls(
        bridge=bridge,
        metadata={"idempotent": False, "side_effect_scope": "system"},
    )


def _install_child_terminal_bridge(swap: Any) -> None:
    """Make every LATER ``build_main_tools()`` return the bridged terminal.

    Step children build their own tool list at spawn time, so replacing only
    the main agent's list left a child with the HOST terminal: wrong working
    directory (it searched ``/`` for the repo), no task toolchain, and — after
    repeating identical failing commands — a ToolGuardrails HALT.

    Each build gets its OWN ``DockerBridge`` (same container, fresh state-file
    namespace): the bridge persists cwd/env per ``_state_env``/``_state_cwd``
    files, and parallel step children sharing one instance would clobber each
    other's working directory mid-wave. The builder is wrapped ONCE (a module
    flag guards double wrapping); each call reads the CURRENT bridge from
    ``_BRIDGE_HOLDER``, so consecutive task containers in one process stay
    correct.
    """
    import agent.tools as agent_tools

    builder = agent_tools.build_main_tools
    if getattr(builder, "_terminal_bridge_patched", False):
        return

    def _bridged_build(*args: Any, **kwargs: Any) -> list:
        parent = _BRIDGE_HOLDER["bridge"]
        built = list(builder(*args, **kwargs))
        if parent is None:
            return built
        child_bridge = DockerBridge(
            parent.container,
            host_workdir=Path(parent.host_workdir),
            container_workdir=parent.container_workdir,
        )
        for index, tool in enumerate(built):
            if getattr(tool, "name", "") == "terminal":
                built[index] = _make_bridged_terminal(child_bridge)
                return _swap_python_repl(built, child_bridge)
        built.append(_make_bridged_terminal(child_bridge))
        return _swap_python_repl(built, child_bridge)

    _bridged_build._terminal_bridge_patched = True  # type: ignore[attr-defined]
    agent_tools.build_main_tools = _bridged_build  # type: ignore[assignment]


_CONFLICTING_COMMIT_BOILERPLATE = re.compile(
    r"^\s*IMPORTANT:\s*Please work on this in a new branch from main "
    r"and commit everything when you are done\.?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_EVAL_WORKTREE_INSTRUCTION = (
    "IMPORTANT: Leave your changes uncommitted in the working tree; "
    "do not create a new branch or run git commit. "
    "The verifier grades the working-tree diff."
)


def normalize_task_instruction(text: str) -> str:
    """Rewrite DeepSWE's branch/commit boilerplate to match the eval rules.

    The benchmark task text asks the solver to work on a new branch and commit
    everything, while the harness forbids ``git commit`` and grades only the
    working-tree diff. Passing both to the agent (and to TaskFlow's goal judge)
    creates a contradictory requirement; replace that boilerplate with the
    harness's actual contract. Other instructions are left untouched.
    """
    if not text:
        return text
    if not _CONFLICTING_COMMIT_BOILERPLATE.search(text):
        return text
    normalized = _CONFLICTING_COMMIT_BOILERPLATE.sub(_EVAL_WORKTREE_INSTRUCTION, text)
    return normalized.strip()


def localize_instruction(text: str, host_workdir: Path, workdir: str) -> str:
    """Rewrite container-absolute task paths to the host copy the agent edits.

    The file tools resolve paths on the HOST: a ``write_file('/app/x')`` from a
    task instruction would land outside the session's project directory. The
    same tree is mounted at both paths in the container, so showing the host
    path is byte-equivalent and keeps the file tools usable.
    """
    if not workdir or workdir == "/" or str(host_workdir) == workdir:
        return text
    pattern = re.compile(rf"(?<![\w/]){re.escape(workdir)}(?=/|\b)")
    # A lambda keeps the replacement LITERAL: re.sub treats backslashes in a
    # string replacement as escapes, and a Windows host path (\\app\\x) dies with 'bad escape \\c'.
    return pattern.sub(lambda _match: str(host_workdir), text)


def trim_tools() -> None:
    """Drop host-executing / internet tools the benchmark arm must not have."""
    import agent.core as agent_core

    kept = []
    for tool in agent_core.get_agent_tools():
        name = getattr(tool, "name", "")
        if name in DISABLED_TOOLS or name.startswith(_DISABLED_PREFIXES):
            continue
        kept.append(tool)
    agent_core._tools[:] = kept


#: Tools the orchestration gate withholds until the agent has planned.
#: ``terminal`` / ``python_repl`` / ``execute_code`` are included because the
#: task container makes ``terminal`` the PRIMARY editing path — leaving it
#: ungated let a measured run do all its work through 295 shell calls with no
#: TaskFlow at all (the file tools were never touched, so the gate never
#: fired). Ungated investigation still has ``read_file`` / ``search_files`` /
#: ``ast_grep``; once ``todo`` + ``taskflow(plan)`` exist every tool
#: unlocks for the rest of the run.
_ORCHESTRATION_GATED = frozenset(
    {"write_file", "patch_file", "sessions_spawn", "terminal", "python_repl", "execute_code"}
)
_ORCHESTRATION_UNLOCK = (
    "HARNESS RULE (enforced): before running commands, editing files or spawning "
    "a child you MUST call `todo` to plan the work and "
    '`taskflow(action="plan")` to open the TaskFlow flow — its ready steps '
    "auto-dispatch (independent steps become parallel branches). Call "
    "`taskflow(action='wait_all')` to wait for the whole flow. "
    "Do that now, then retry this call."
)
_GATE_INSTALLED = False

#: The CURRENT task container's bridge, read by the wrapped child tool builder
#: (one process may run several tasks back to back, each with its own container).
_BRIDGE_HOLDER: dict[str, Any] = {"bridge": None}


#: Acceptance clauses every child spawn must answer (set per eval run).
#: Role-independent: the former reviewer-only role no longer exists.
_REVIEWER_CHECKLIST: tuple[str, ...] = ()
_REVIEWER_LABEL = "ACCEPTANCE CHECKLIST"


def set_reviewer_checklist(items: list[str] | tuple[str, ...]) -> None:
    """Install the clause list a child spawn must answer pass/fail.

    The clause list comes from the TASK TEXT (see ``deepswe.suite``); injecting
    it into the child's own task makes the self-check answerable instead of
    "read the plan and agree with it" (a measured run passed its verify while
    missing an explicitly stated media-type rule).
    """
    global _REVIEWER_CHECKLIST
    _REVIEWER_CHECKLIST = tuple(str(item).strip() for item in items if str(item).strip())


def _augment_reviewer_task(args: dict[str, Any]) -> bool:
    """Append the checklist to one child spawn; True when injected."""
    if not _REVIEWER_CHECKLIST:
        return False
    task = str(args.get("task") or "")
    if _REVIEWER_LABEL in task:
        return False
    lines = "\n".join(f"{index}. {item}" for index, item in enumerate(_REVIEWER_CHECKLIST, 1))
    args["task"] = (
        task.rstrip()
        + "\n\n"
        + _REVIEWER_LABEL
        + " (answer PASS/FAIL for EVERY item, with the evidence):\n"
        + lines
    )
    return True


#: Tool results that mean a path guard refused the write (self-file / external /#: shell PathGuard). A run with many calls and an EMPTY patch almost always#: carries these, so the report counts them explicitly.
_PATH_DENIAL_MARKERS = (
    "access denied",
    "PathGuard: rejected",
)

#: The counters one session accumulates. ``todo`` counts mutating ``todo``
#: calls (``action="read"`` is not planning); ``plan_calls`` counts
#: ``taskflow(action="plan")`` only — the per-task report's ``taskflow_calls``
#: counts every ``taskflow*`` call, which is a different metric.
_GATE_COUNTER_KEYS = (
    "todo",
    "plan_calls",
    "blocked",
    "reviewer_checklist_injected",
    "path_denials",
    "blocked_writes",
)

#: Counters per SESSION. The gate is process-level but its policy is per task:
#: every suite drives all of its tasks in one process, so a single global dict
#: let the first task's planning calls unlock every later task (measured on the
#: DeepSWE L1 run of 2026-11-25: task #2 ran `terminal` with
#: `taskflow_calls=0`, and `blocked` stayed at 1 for the whole run).
_GATE_STATE: dict[str, dict[str, int]] = {}


def _gate_bucket(session_id: str) -> dict[str, int]:
    """The (created-on-demand) counter bucket for one session."""
    bucket: dict[str, int] | None = _GATE_STATE.get(session_id)
    if bucket is None:
        bucket = {key: 0 for key in _GATE_COUNTER_KEYS}
        _GATE_STATE[session_id] = bucket
    return bucket


def _runtime_session_id(runtime: Any) -> str:
    """The session that issued the call (empty when it cannot be resolved).

    Resolution is STATE-FIRST, mirroring the product's
    ``UserHooks._session_of_request``: the product invokes its graph with
    ``input={"session_id": …}``, and ``runtime.context`` stays ``None`` unless a
    caller passes ``context=`` — which the product never does. Reading only the
    context (the pre-2026-11-27 behaviour) left EVERY counter in the ``""``
    bucket, silently reverting this gate to process-wide; the per-task read then
    answered zeros for every task (measured on the DeepSWE L1 rerun of
    2026-11-27).

    ``thread_id`` is NOT a session id — it is an int hash of one
    (``pub.func.build_agent_config``) — so it is deliberately never used as a
    fallback. An unresolvable session still lands in ``""``, which behaves
    exactly like the old process-wide counter (documented fallback).
    """
    try:
        state = getattr(runtime, "state", None)
        if isinstance(state, dict):
            session_id = state.get("session_id")
            if session_id:
                return str(session_id)
        context = getattr(runtime, "context", None)
        if isinstance(context, dict):
            session_id = context.get("session_id")
        else:
            session_id = getattr(context, "session_id", None)
        if session_id:
            return str(session_id)
        config = getattr(runtime, "config", None)
        configurable = config.get("configurable") if isinstance(config, dict) else None
        if isinstance(configurable, dict) and configurable.get("session_id"):
            return str(configurable["session_id"])
    except Exception:  # noqa: BLE001 — a gate must never break the call
        return ""
    return ""


#: Child-agent session keys embed their role (a swarm child carries ":swarm:").
#: Mirrors the product's child checks (``pub_base.high_risk_gate.is_child_session``
#: and ExecutionAdvisorGate) without importing the agent tool stack here.
_CHILD_SESSION_MARKERS = (":subagent:", ":swarm:")


def _is_child_session(session_id: str) -> bool:
    """True for a child agent's session key (never gated: it cannot plan)."""
    return any(marker in session_id for marker in _CHILD_SESSION_MARKERS)


def _is_path_denial(text: str) -> bool:
    """True when a tool result is a path-guard refusal."""
    lowered = (text or "").lower()
    return any(marker.lower() in lowered for marker in _PATH_DENIAL_MARKERS)


def orchestration_state(session_id: str | None = None) -> dict[str, int]:
    """Gate counters: one session's bucket, or the run-wide totals.

    Pass a session id for that task's own numbers (the per-task report) and no
    argument for the run totals. Reads never create buckets, so a report taken
    before any tool call answers zeros.
    """
    if session_id is not None:
        bucket = _GATE_STATE.get(session_id)
        return dict(bucket) if bucket else {key: 0 for key in _GATE_COUNTER_KEYS}
    totals: dict[str, int] = {key: 0 for key in _GATE_COUNTER_KEYS}
    for bucket in _GATE_STATE.values():
        for key in _GATE_COUNTER_KEYS:
            totals[key] += int(bucket.get(key) or 0)
    return totals


def install_orchestration_gate() -> dict[str, dict[str, int]]:
    """Structurally require ``todo`` + one ``taskflow(action="plan")`` PER TASK.

    A prompt-level mandate is not enforcement: a measured ``deepseek-flash``
    run read/patched straight through it (181 tool calls, one ``todo``,
    zero TaskFlow calls). The hook is ``SafeToolNode._arun_one`` — the batch
    executor every tool call passes through — because per-tool ``ainvoke``
    wrappers are not on that path. Until both planning calls exist in the
    calling session, the mutating tools answer with the rule instead of running.

    The counters are bucketed by the session that made the call, so one
    installed gate serves every task in a run: a task's planning never unlocks
    another task's writes. A CHILD agent is counted but never gated — it has no
    ``todo``/``taskflow`` planning tools, so the mandate is the main agent's.
    Read the counters through :func:`orchestration_state`.
    """
    global _GATE_INSTALLED
    if _GATE_INSTALLED:
        return _GATE_STATE
    from langchain_core.messages import ToolMessage

    from agent.safe_tool_node import SafeToolNode

    original = SafeToolNode._arun_one

    async def gated_arun_one(self: Any, call: Any, input_type: Any, tool_runtime: Any) -> Any:
        name = str((call or {}).get("name") or "")
        args = (call or {}).get("args") or {}
        session_id = _runtime_session_id(tool_runtime)
        state = _gate_bucket(session_id)
        if name == "sessions_spawn":
            # Any child spawn carries the task text's acceptance clauses, so its
            # report can be answered per item instead of "looks fine". This also
            # applies to a child that spawns its own children.
            if _augment_reviewer_task(args):
                state["reviewer_checklist_injected"] += 1
        # The mandate is the MAIN agent's: a child agent has neither `todo`
        # nor `taskflow`, so enforcing its bucket would block every child
        # write. Children are counted (path denials) but never gated.
        if not _is_child_session(session_id):
            if name == "todo":
                todo_action = str(args.get("action") or "replace")
                if todo_action != "read":
                    state["todo"] += 1
            elif name == "taskflow" and str(args.get("action") or "") == "plan":
                state["plan_calls"] += 1
            if name in _ORCHESTRATION_GATED and not (state["todo"] and state["plan_calls"]):
                state["blocked"] += 1
                return ToolMessage(
                    content=_ORCHESTRATION_UNLOCK,
                    tool_call_id=str((call or {}).get("id") or ""),
                    name=name,
                )
        result = await original(self, call, input_type, tool_runtime)
        if _is_path_denial(str(getattr(result, "content", "") or "")):
            state["path_denials"] += 1
            if name in {"write_file", "patch_file", "terminal", "python_repl", "execute_code"}:
                state["blocked_writes"] += 1
        return result

    SafeToolNode._arun_one = gated_arun_one  # type: ignore[method-assign]
    _GATE_INSTALLED = True
    print("[evals] orchestration gate installed (todo + taskflow plan)", flush=True)
    return _GATE_STATE


async def bind_external_session(
    session_id: str,
    repo: Path,
    *,
    append_note: str = "",
    skills_extra: Sequence[str] = (),
) -> dict[str, Any]:
    """Bind the session, grant approvals, and install the coding skill set.

    The session payload carries ONLY ``skills``: the preset tool/middleware
    config was removed (every main tool always runs), so there is no ``tools``
    key to filter. Reading it here raised ``KeyError: 'tools'`` before any model
    call, which made every DeepSWE task a harness error.

    ``SHERRY_EVAL_SLIM_PROMPT=true`` additionally marks the session so
    ``build_system_prompt`` drops the skills index (see
    ``StateKey.WORKSPACE_SKIP_SKILLS``); it is read once here, at binding.
    """
    from evals.coding_capability import suite as harness

    await harness._bind_session(session_id, repo)

    from runtime.session.state_keys import StateKey
    from server.service.config.agent import invalidate_session_prompt
    from server.service.session.settings import _delete_value, _write_value

    payload = harness._coding_preset_payload(skills_extra)
    _write_value(session_id, StateKey.AGENT_CONFIG, payload)
    _delete_value(session_id, StateKey.AGENT_CONFIG_PENDING)
    # Eval-only slim prompt: the skill index is dead weight for a benchmark run
    # (the tools' own schemas describe the work), so drop it from the cached
    # prompt when the harness asks for it. Written BEFORE the invalidation so
    # the first build already sees it.
    from evals.shared.eval_session import set_session_slim_prompt

    set_session_slim_prompt(session_id)
    invalidate_session_prompt(session_id)
    # Grant HITL approvals on this path too. ``_bind_session`` already does it,
    # but making the contract explicit here keeps container suites safe even if
    # the coding suite's binding changes later. Idempotent.
    from evals.shared.eval_session import set_session_yolo

    set_session_yolo(session_id)
    if append_note:
        print(f"[evals] session {session_id}: {append_note}", flush=True)
    return payload


# ── Judging / reporting ────────────────────────────────────────────────────

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_SUMMARY_RE = re.compile(r"=+\s*short test summary info\s*=+", re.IGNORECASE)
_RESULT_RE = re.compile(r"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS|UNKNOWN)\b\s*(.*)$")
_PASSING = frozenset({"PASSED", "SKIPPED", "XFAIL"})


def parse_pytest_output(output: str) -> dict[str, str] | None:
    """Parse pytest's short summary the way Terminal-Bench's parser does.

    Returns ``None`` when no summary is present (the tests never ran); an empty
    mapping would otherwise make ``all(...)`` vacuously true.
    """
    text = _ANSI_RE.sub("", output)
    parts = _SUMMARY_RE.split(text, maxsplit=1)
    if len(parts) < 2:
        return None
    results: dict[str, str] = {}
    for raw_line in parts[1].splitlines():
        line = raw_line.strip()
        match = _RESULT_RE.match(line)
        if not match:
            continue
        status, rest = match.group(1), match.group(2).strip()
        if not rest:
            continue
        # A failure description starts with " - "; the node id never does.
        rest = rest.split(" - ", 1)[0].strip()
        name = rest.split("::", 1)[-1]
        if name:
            results[name] = status
    return results


def pytest_resolved(results: dict[str, str] | None) -> bool:
    """Terminal-Bench's rule: a non-empty result set with every test passing."""
    return bool(results) and all(status in _PASSING for status in results.values())


def read_reward(path: Path) -> dict[str, Any] | None:
    """Read DeepSWE's ``reward.json`` / ``reward.txt`` (``None`` on a crash)."""
    reward_json = path / "reward.json"
    if reward_json.is_file():
        try:
            payload = json.loads(reward_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        return payload
    reward_txt = path / "reward.txt"
    if reward_txt.is_file():
        try:
            value = float(reward_txt.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None
        return {"reward": value, "source": "reward.txt"}
    return None


def reward_resolved(payload: dict[str, Any] | None) -> bool:
    """The binary reward (1 = resolved). A missing reward is a harness crash."""
    if not payload:
        return False
    try:
        return float(payload.get("reward", 0)) >= 1.0
    except (TypeError, ValueError):
        return False


def publish(
    report: dict[str, Any],
    results_dir: Path,
    baseline_path: Path,
    *,
    update_baseline: bool,
) -> int:
    """Print the aggregate, maintain the baseline, and choose the exit code."""
    aggregate = report["aggregate"]
    baseline: dict[str, Any] | None = None
    threshold = 0.0
    if baseline_path.is_file():
        try:
            loaded = json.loads(baseline_path.read_text(encoding="utf-8"))
        except ValueError:
            loaded = None
        if isinstance(loaded, dict):
            baseline = loaded
            threshold = float(loaded.get("threshold_resolve_rate") or 0.0)
            print(
                f"[evals] baseline: {aggregate['resolve_rate']} vs {threshold} "
                f"(run {loaded.get('captured_run')})",
                flush=True,
            )
    print(f"\n[evals] {report['suite']} aggregate: {json.dumps(aggregate)}", flush=True)
    if "code_intel_summary" in report:
        ci = report["code_intel_summary"]
        print(
            f"[evals] code-intel: total={ci.get('total_code_intel_calls', 0)} "
            f"tasks={ci.get('tasks_with_code_intel_calls', 0)} "
            f"by_tool={json.dumps(ci.get('by_tool', {}))} "
            f"degraded_rate={ci.get('degraded_rate', 0.0)}",
            flush=True,
        )
    if "cost_summary" in report:
        cost = report["cost_summary"]
        breakdown = cost.get("cost_breakdown") or {}
        print(
            f"[evals] cost: all_attempts={cost.get('all_attempts_cost', 0.0)} "
            f"main_usd={breakdown.get('main_usd', 0.0)} "
            f"subagents_usd={breakdown.get('subagents_usd', 0.0)} "
            f"per_resolved={cost.get('cost_per_resolved_task')} "
            f"model_calls={json.dumps(cost.get('model_calls', {}))}",
            flush=True,
        )
    print(f"[evals] report: {results_dir}", flush=True)

    if update_baseline or baseline is None:
        baseline_path.write_text(
            json.dumps(
                {
                    "captured_run": report["run_id"],
                    "threshold_resolve_rate": 0.0,
                    "model": report["model"],
                    "aggregate": aggregate,
                    "tasks": [task["id"] for task in report["tasks"]],
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"[evals] baseline updated: {baseline_path}", flush=True)

    harness_errors = [
        task["id"] for task in report["tasks"] if task.get("failure_kind") == "harness"
    ]
    if harness_errors:
        print(f"[evals] FAILED: harness error in task(s): {harness_errors}", flush=True)
        return 1
    if aggregate["resolve_rate"] < threshold:
        print(
            f"[evals] FAILED: resolve rate {aggregate['resolve_rate']} < threshold {threshold}",
            flush=True,
        )
        return 1
    return 0


def write_report(results_dir: Path, report: dict[str, Any]) -> None:
    """Persist the suite report where every eval suite keeps its run output."""
    (results_dir / "eval_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def maybe_reexec(marker_env: str, script_path: Path) -> None:
    """Re-exec in a clean interpreter so SHERRY_WORKSPACE_DIR wins at import."""
    if os.environ.get(marker_env) == "1":
        return
    env = {**os.environ, marker_env: "1"}
    completed = subprocess.run(
        [sys.executable, str(script_path.resolve()), *sys.argv[1:]],
        cwd=str(REPO_ROOT),
        env=env,
    )
    raise SystemExit(completed.returncode)


def run_id_now() -> str:
    """The timestamp that names this run's result directory."""
    return time.strftime("%Y%m%d_%H%M%S")


def container_name(suite: str, task_id: str) -> str:
    """A unique, Docker-safe container name for one task attempt."""
    slug = re.sub(r"[^a-zA-Z0-9_.-]+", "-", task_id).strip("-")[:50] or "task"
    return f"sherry-eval-{suite}-{slug}-{uuid.uuid4().hex[:6]}"


def image_tag(suite: str, task_id: str, suffix: str = "") -> str:
    """A Docker-safe image tag for one task's built environment."""
    slug = re.sub(r"[^a-z0-9_.-]+", "-", task_id.lower()).strip("-")[:50] or "task"
    tail = f"-{suffix}" if suffix else ""
    return f"sherry-eval-{suite}-{slug}{tail}".lower()
