"""Socle commun des adaptateurs CLI.

L'interface ne parle jamais directement aux CLI : elle passe par
l'orchestrateur, qui passe par un adaptateur. Chaque adaptateur traduit la
sortie propre à son outil en événements normalisés :

    session      {session_id, model?}
    text_delta   {text}            texte en cours d'écriture
    text         {text}            message complet de l'agent
    reasoning    {text}
    tool         {name, summary, status}
    command      {command, exit_code, output}
    file_change  {changes: [{path, kind}]}
    usage        {input_tokens, output_tokens, cost_usd?, ...}
    warning      {message}
    error        {message}
    result       {text, structured, is_error}
"""

from __future__ import annotations

import asyncio
import os
import re
import signal
import subprocess
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..config import child_env, which

NormEvent = dict[str, Any]
EventSink = Callable[[NormEvent], Awaitable[None] | None]


@dataclass
class AgentStatus:
    agent: str
    display_name: str
    installed: bool = False
    executable: str | None = None
    version: str | None = None
    compatible: bool = False
    missing_features: list[str] = field(default_factory=list)
    logged_in: bool = False
    auth_method: str | None = None
    auth_detail: str | None = None
    error: str | None = None
    checked_at: float = field(default_factory=time.time)

    @property
    def state(self) -> str:
        if not self.installed:
            return "absent"
        if not self.compatible:
            return "obsolete"
        if not self.logged_in:
            return "disconnected"
        return "ready"

    def to_dict(self) -> dict[str, Any]:
        d = self.__dict__.copy()
        d["state"] = self.state
        return d


@dataclass
class RunRequest:
    prompt: str
    cwd: Path
    mode: str  # "think" | "develop" | "review" | "report" | "chat"
    model: str | None = None
    effort: str | None = None
    resume_session: str | None = None
    output_schema: dict[str, Any] | None = None
    allowed_tools: list[str] = field(default_factory=list)
    system_append: str | None = None
    timeout_s: float = 3600.0


@dataclass
class RunResult:
    ok: bool
    exit_code: int | None
    session_id: str | None
    text: str
    structured: Any | None
    usage: dict[str, Any]
    error: str | None
    cancelled: bool = False
    stderr_tail: str = ""
    events: int = 0
    quota_reached: bool = False  # limite d'usage de l'abonnement atteinte
    model: str | None = None  # modèle et effort réellement demandés (routage compris)
    effort: str | None = None
    route: str | None = None
    fallback_from: str | None = None  # modèle refusé par le compte, remplacé par `model`
    worked: bool = False  # au moins un outil, une commande ou une modification pendant le run


# Messages de limite d'usage des abonnements (Codex, Claude Code), testés seulement sur les échecs.
# Volontairement étroits : « Disk quota exceeded », un 429 passager ou « rate limit » ne sont pas un quota d'abonnement.
QUOTA_RE = re.compile(
    r"usage[ _-]?limit|hit your (?:usage |session |weekly |daily )?limit|(?:\d+[- ]hour|weekly|daily|session) limit reached", re.I)


def is_quota_error(text: str | None) -> bool:
    return bool(text and QUOTA_RE.search(text))


class CliError(RuntimeError):
    pass


class ProcessHandle:
    """Processus en cours, arrêtable avec tous ses descendants."""

    def __init__(self, proc: asyncio.subprocess.Process):
        self.proc = proc
        self.cancelled = False

    async def cancel(self, grace_s: float = 4.0) -> None:
        if self.proc.returncode is not None:
            return
        self.cancelled = True
        _signal_tree(self.proc, terminate=True)
        try:
            await asyncio.wait_for(self.proc.wait(), timeout=grace_s)
        except asyncio.TimeoutError:
            _signal_tree(self.proc, terminate=False)
            await self.proc.wait()


def _signal_tree(proc: asyncio.subprocess.Process, terminate: bool) -> None:
    try:
        if os.name == "nt":
            # /T : tout l'arbre ; /F seulement à la seconde tentative.
            args = ["taskkill", "/PID", str(proc.pid), "/T"] + ([] if terminate else ["/F"])
            subprocess.run(args, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.killpg(proc.pid, signal.SIGTERM if terminate else signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


async def spawn(argv: list[str], cwd: Path, stdin_data: str | None = None, env: dict[str, str] | None = None) -> ProcessHandle:
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        stdin=asyncio.subprocess.PIPE if stdin_data is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env or child_env(),
        limit=16 * 1024 * 1024,
        **kwargs,
    )
    if stdin_data is not None and proc.stdin:
        proc.stdin.write(stdin_data.encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()
    return ProcessHandle(proc)


async def run_capture(argv: list[str], cwd: Path | None = None, timeout_s: float = 20.0) -> tuple[int, str, str]:
    """Commande courte (version, état de connexion)."""
    handle = await spawn(argv, cwd or Path.home())
    try:
        out, err = await asyncio.wait_for(handle.proc.communicate(), timeout=timeout_s)
    except asyncio.TimeoutError:
        await handle.cancel()
        return 124, "", f"délai dépassé ({timeout_s:.0f} s)"
    except asyncio.CancelledError:
        await handle.cancel()  # pas de processus orphelin
        raise
    return handle.proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+)")


class CliAdapter(ABC):
    agent: str = ""
    display_name: str = ""
    executable_names: tuple[str, ...] = ()
    # Options indispensables : leur absence dans --help rend l'outil « obsolète ».
    required_flags: dict[str, tuple[list[str], str]] = {}

    def __init__(self, executable_override: str | None = None):
        self.executable_override = executable_override or None
        self._handles: dict[str, ProcessHandle] = {}
        self._starting: set[str] = set()        # exécutions dont le processus n'est pas encore lancé
        self._cancel_requested: set[str] = set()  # annulations arrivées avant le lancement

    # -- détection ----------------------------------------------------------
    def resolve_executable(self) -> str | None:
        if self.executable_override:
            p = Path(self.executable_override).expanduser()
            return str(p) if p.exists() else None
        for name in self.executable_names:
            found = which(name)
            if found:
                return found
        return None

    async def status(self) -> AgentStatus:
        st = AgentStatus(agent=self.agent, display_name=self.display_name)
        exe = self.resolve_executable()
        if not exe:
            st.error = f"{self.executable_names[0]} introuvable dans le PATH."
            return st
        st.installed, st.executable = True, exe
        code, out, err = await run_capture([exe, "--version"])
        match = _VERSION_RE.search(out + err)
        st.version = match.group(1) if match else (out or err).strip()[:60] or None
        if code != 0:
            st.error = f"`--version` a échoué ({code}) : {(err or out).strip()[:200]}"
            return st
        st.missing_features = await self._missing_features(exe)
        st.compatible = not st.missing_features
        try:
            await self._auth_status(exe, st)
        except Exception as exc:  # noqa: BLE001 — on remonte l'erreur à l'interface
            st.error = f"État de connexion illisible : {exc}"
        return st

    async def _missing_features(self, exe: str) -> list[str]:
        missing: list[str] = []
        cache: dict[str, str] = {}
        for feature, (help_argv, flag) in self.required_flags.items():
            key = " ".join(help_argv)
            if key not in cache:
                _, out, err = await run_capture([exe, *help_argv])
                cache[key] = out + err
            if flag not in cache[key]:
                missing.append(feature)
        return missing

    @abstractmethod
    async def _auth_status(self, exe: str, st: AgentStatus) -> None: ...

    @abstractmethod
    def login_argv(self, exe: str) -> list[str]: ...

    @abstractmethod
    def logout_argv(self, exe: str) -> list[str]: ...

    # -- exécution ----------------------------------------------------------
    @abstractmethod
    def build_argv(self, exe: str, req: RunRequest, workdir: Path) -> list[str]: ...

    @abstractmethod
    def parse_line(self, line: str, state: dict[str, Any]) -> list[NormEvent]: ...

    def stdin_payload(self, req: RunRequest) -> str:
        return req.prompt

    def prepare(self, req: RunRequest, workdir: Path) -> None:
        """Fichiers temporaires éventuels (schéma de sortie…)."""

    async def run(self, run_id: str, req: RunRequest, sink: EventSink, workdir: Path) -> RunResult:
        exe = self.resolve_executable()
        if not exe:
            raise CliError(f"{self.display_name} n'est pas installé.")
        self.prepare(req, workdir)
        argv = self.build_argv(exe, req, workdir)
        state: dict[str, Any] = {"text_parts": [], "usage": {}, "session_id": req.resume_session}
        self._starting.add(run_id)
        try:
            handle = await spawn(argv, req.cwd, stdin_data=self.stdin_payload(req))
        finally:
            self._starting.discard(run_id)
        self._handles[run_id] = handle
        if run_id in self._cancel_requested:
            # « Arrêter » cliqué pendant le lancement : on n'oublie pas la demande.
            self._cancel_requested.discard(run_id)
            await handle.cancel()
        stderr_chunks: list[str] = []
        count = 0

        async def pump_stderr() -> None:
            assert handle.proc.stderr
            async for raw in handle.proc.stderr:
                stderr_chunks.append(raw.decode("utf-8", "replace"))
                del stderr_chunks[:-200]

        async def pump_stdout() -> None:
            nonlocal count
            assert handle.proc.stdout
            async for raw in handle.proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                for ev in self.parse_line(line, state):
                    count += 1
                    res = sink(ev)
                    if asyncio.iscoroutine(res):
                        await res

        err_task = asyncio.create_task(pump_stderr())
        timed_out = False
        try:
            await asyncio.wait_for(pump_stdout(), timeout=req.timeout_s)
        except asyncio.TimeoutError:
            timed_out = True
            await handle.cancel()
        except asyncio.CancelledError:
            await handle.cancel()
            raise
        finally:
            await handle.proc.wait()
            await err_task
            self._handles.pop(run_id, None)

        code = handle.proc.returncode
        stderr_tail = "".join(stderr_chunks)[-4000:]
        error = state.get("error")
        if timed_out:
            error = f"Délai dépassé ({req.timeout_s:.0f} s)."
        elif handle.cancelled:
            error = "Interrompu par l'utilisateur."
        elif code not in (0, None) and not error:
            error = f"{self.display_name} s'est arrêté avec le code {code}. {stderr_tail.strip()[-600:]}"
        ok = not error and code == 0 and not state.get("is_error")
        quota = not ok and not timed_out and not handle.cancelled and (
            is_quota_error(error) or is_quota_error(state.get("final_text") if state.get("is_error") else None))
        return RunResult(
            ok=ok,
            exit_code=code,
            session_id=state.get("session_id"),
            text=state.get("final_text") or "\n\n".join(state["text_parts"]),
            structured=state.get("structured"),
            usage=state["usage"],
            error=error,
            cancelled=handle.cancelled,
            stderr_tail=stderr_tail,
            events=count,
            quota_reached=quota,
        )

    async def cancel(self, run_id: str) -> bool:
        handle = self._handles.get(run_id)
        if not handle:
            if run_id in self._starting:
                self._cancel_requested.add(run_id)
                return True
            return False
        await handle.cancel()
        return True

    def running(self) -> list[str]:
        return list(self._handles)


def summarize(value: Any, limit: int = 160) -> str:
    text = value if isinstance(value, str) else repr(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def is_windows() -> bool:
    return sys.platform.startswith("win")
