"""Équipe d'agents : configuration, exécution persistée et diffusée en temps réel."""

from __future__ import annotations

import asyncio
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..cli_adapters import AgentStatus, ClaudeCodeAdapter, CliAdapter, CodexAdapter, RunRequest, RunResult
from ..cli_adapters.base import spawn
from ..cli_adapters.codex import read_codex_quota
from ..config import data_dir
from ..database import Database, new_id
from ..events import EventBus
from ..routing import CLAUDE_EFFORTS, CLAUDE_MODELS, Router, gpt_catalog, is_model_unavailable

ROLES = {
    "GPT_CODEX": {"name": "GPT", "title": "Strategic Thinker / System Architect", "tool": "Codex CLI"},
    "CLAUDE_CODE": {"name": "Claude", "title": "Principal Software Engineer", "tool": "Claude Code CLI"},
    "GPT_IMAGE": {"name": "GPT Image", "title": "Visual Designer", "tool": "OpenAI Images API"},
}

EFFORTS = {
    "GPT_CODEX": ["low", "medium", "high", "xhigh", "max"],
    "CLAUDE_CODE": ["low", "medium", "high", "xhigh", "max"],
}


@dataclass
class RunContext:
    conversation_id: str | None = None
    project_id: str | None = None
    mission_id: str | None = None
    task_id: str | None = None
    purpose: str = "chat"
    difficulty: str | None = None  # LOW, MEDIUM, HIGH, CRITICAL : choisit le modèle de développement


class AgentTeam:
    def __init__(self, db: Database, bus: EventBus):
        self.db, self.bus = db, bus
        self._status_cache: dict[str, AgentStatus] = {}
        self._active: dict[str, dict[str, Any]] = {}
        self._adapters_by_run: dict[str, CliAdapter] = {}  # l'adaptateur qui détient le processus, même après reconfiguration
        self._logins: dict[str, Any] = {}
        self._quota_hits: dict[str, dict[str, Any]] = {}  # dernier refus pour limite d'usage, par agent
        self.closing = False
        self.router = Router(db)
        self.cancelled_missions: set[str] = set()  # missions annulées (rempli par l'orchestrateur)
        self._catalog: tuple[float, list[dict[str, Any]]] | None = None  # catalogue GPT, mis en cache 10 min

    # -- adaptateurs (reconstruits à chaque appel : les paramètres peuvent changer)
    def adapter(self, agent: str) -> CliAdapter:
        if agent == "GPT_CODEX":
            return self._codex
        if agent == "CLAUDE_CODE":
            return self._claude
        raise KeyError(agent)

    def configure(self) -> None:
        self._codex = CodexAdapter(self.db.get_setting("codex.executable"), allow_write=bool(self.db.get_setting("codex.allow_write")))
        self._claude = ClaudeCodeAdapter(self.db.get_setting("claude.executable"))

    def model_for(self, agent: str) -> str | None:
        return self.db.get_setting("codex.model" if agent == "GPT_CODEX" else "claude.model") or None

    def effort_for(self, agent: str) -> str | None:
        return self.db.get_setting("codex.effort" if agent == "GPT_CODEX" else "claude.effort") or None

    async def statuses(self, refresh: bool = False) -> dict[str, Any]:
        out = {}
        for agent in ("GPT_CODEX", "CLAUDE_CODE"):
            if refresh or agent not in self._status_cache:
                self._status_cache[agent] = await self.adapter(agent).status()
            st = self._status_cache[agent].to_dict()
            st.update({"role": ROLES[agent], "model": self.model_for(agent), "effort": self.effort_for(agent),
                       "running": [r for r in self._active.values() if r["agent"] == agent],
                       "quota": await self.quota(agent)})
            out[agent] = st
        return out

    async def quota(self, agent: str) -> dict[str, Any]:
        """État du quota : refus observé par l'application, plus le relevé de Codex quand il existe."""
        snap = None
        if agent == "GPT_CODEX":
            try:
                snap = await asyncio.to_thread(read_codex_quota)
            except Exception:  # noqa: BLE001 — journaux de Codex : format non garanti, jamais bloquant
                snap = None
        hit = self._quota_hits.get(agent)
        if hit and snap:
            r, now = snap.get("resets_at"), time.time()
            reset_since_hit = isinstance(r, (int, float)) and hit["at"] < r <= now
            newer_ok = (snap.get("observed_at") or 0) > hit["at"] and not snap.get("reached")
            if reset_since_hit or newer_ok:
                self._quota_hits.pop(agent, None)  # fenêtre réinitialisée, ou Codex a de nouveau répondu depuis
                hit = None
        out: dict[str, Any] = dict(snap or {})
        out["reached"] = bool(hit) or bool(snap and snap.get("reached"))
        if hit:
            out["message"], out["hit_at"] = hit["message"], hit["at"]
        return out

    async def gpt_catalog(self, refresh: bool = False) -> list[dict[str, Any]]:
        """Modèles GPT que ce compte propose, lus sur Codex (jamais une liste inventée)."""
        if not refresh and self._catalog and time.time() - self._catalog[0] < 600:
            return self._catalog[1]
        exe = self._codex.resolve_executable()
        items: list[Any] = []
        if exe:
            from ..cli_adapters.base import run_capture
            import json
            code, out, _ = await run_capture([exe, "debug", "models"], timeout_s=30)
            if code == 0:
                try:
                    data = json.loads(out)
                    items = data.get("models", data) if isinstance(data, dict) else data
                except ValueError:
                    items = []
        catalog = gpt_catalog(items if isinstance(items, list) else [])
        # Un échec passager (Codex absent, délai) n'est pas gardé : on relira au prochain appel.
        self._catalog = (time.time(), catalog) if catalog else None
        return catalog

    async def models(self, agent: str) -> list[dict[str, Any]]:
        """Modèles proposés, avec leurs efforts. GPT : catalogue du compte ; Claude : alias officiels de Claude Code."""
        self.router.prune()
        if agent == "GPT_CODEX":
            catalog = await self.gpt_catalog(refresh=True)
        else:
            catalog = [{**m, "efforts": CLAUDE_EFFORTS, "default_effort": None, "hidden": False} for m in CLAUDE_MODELS]
        gone = self.router.unavailable.get(agent, set())
        return [{**m, "unavailable": m["id"] in gone} for m in catalog]

    # -- connexion officielle -----------------------------------------------
    async def login(self, agent: str) -> dict[str, Any]:
        adapter = self.adapter(agent)
        exe = adapter.resolve_executable()
        if not exe:
            raise RuntimeError(f"{adapter.display_name} n'est pas installé.")
        if agent in self._logins and self._logins[agent].proc.returncode is None:
            return {"started": False, "message": "Connexion déjà en cours."}
        handle = await spawn(adapter.login_argv(exe), Path.home())
        self._logins[agent] = handle
        self.db.audit("user", "agent.login", agent, {})

        async def stream() -> None:
            assert handle.proc.stdout and handle.proc.stderr
            async def pump(reader: asyncio.StreamReader) -> None:
                async for raw in reader:
                    self.bus.emit("agent.login_output", {"agent": agent, "line": raw.decode("utf-8", "replace").rstrip()})
            await asyncio.gather(pump(handle.proc.stdout), pump(handle.proc.stderr))
            code = await handle.proc.wait()
            self._status_cache.pop(agent, None)
            self.bus.emit("agent.login_finished", {"agent": agent, "exit_code": code})

        asyncio.create_task(stream())
        return {"started": True}

    async def cancel_login(self, agent: str) -> None:
        handle = self._logins.get(agent)
        if handle:
            await handle.cancel()

    async def logout(self, agent: str) -> dict[str, Any]:
        from ..cli_adapters.base import run_capture
        adapter = self.adapter(agent)
        exe = adapter.resolve_executable()
        if not exe:
            raise RuntimeError(f"{adapter.display_name} n'est pas installé.")
        code, out, err = await run_capture(adapter.logout_argv(exe), timeout_s=30)
        self._status_cache.pop(agent, None)
        self.db.audit("user", "agent.logout", agent, {"exit_code": code})
        return {"exit_code": code, "output": (out + err).strip()[-500:]}

    # -- exécution ----------------------------------------------------------
    async def run(self, agent: str, req: RunRequest, ctx: RunContext) -> tuple[str, RunResult]:
        if self.closing:
            raise RuntimeError("Application en cours de fermeture : aucun agent n'est lancé.")
        catalog = await self.gpt_catalog() if agent == "GPT_CODEX" else []
        route = None
        if not req.model:
            route = self.router.pick(agent, ctx.purpose, req.mode, ctx.difficulty, catalog)
            if route:
                req.model, req.effort = route["model"], req.effort or route["effort"]
        req.model = req.model or self.model_for(agent)
        req.effort = req.effort or self.effort_for(agent)
        run_id, result = await self._run_once(agent, req, ctx)
        if not result.ok and not result.quota_reached and not result.cancelled and not result.worked and req.model \
                and not self.closing and not (ctx.mission_id and ctx.mission_id in self.cancelled_missions) \
                and is_model_unavailable((result.error or "")[:400]):
            # Modèle refusé par le compte (absent de l'offre, crédits payants exigés) : on retient le refus
            # et on relance une fois avec le modèle disponible juste en dessous.
            refused = req.model
            self.router.refuse(agent, refused)
            lower = self.router.lower(agent, refused, catalog)
            if lower:
                req.model = lower
                req.effort = self.router.fit_effort(lower, req.effort, catalog)
                run_id, result = await self._run_once(agent, req, ctx)
                result.fallback_from = refused
        result.model, result.effort, result.route = req.model, req.effort, route and route["route"]
        return run_id, result

    async def _run_once(self, agent: str, req: RunRequest, ctx: RunContext) -> tuple[str, RunResult]:
        adapter = self.adapter(agent)
        run_id = new_id("run_")
        workdir = data_dir() / "runs" / run_id
        exe = adapter.resolve_executable() or adapter.executable_names[0]
        argv = adapter.build_argv(exe, req, workdir)
        # La consigne passe par stdin ; on n'enregistre que la commande, jamais de secret.
        self.db.insert("runs", {"id": run_id, "conversation_id": ctx.conversation_id, "project_id": ctx.project_id,
                                "mission_id": ctx.mission_id, "task_id": ctx.task_id, "agent": agent, "purpose": ctx.purpose,
                                "status": "running", "argv": _redact(argv), "session_id": req.resume_session,
                                "model": req.model, "effort": req.effort,
                                "usage": {}, "started_at": time.time()})
        info = {"run_id": run_id, "agent": agent, "purpose": ctx.purpose, "model": req.model, "effort": req.effort,
                "conversation_id": ctx.conversation_id,
                "project_id": ctx.project_id, "mission_id": ctx.mission_id, "task_id": ctx.task_id, "started_at": time.time()}
        self._active[run_id] = info
        self._adapters_by_run[run_id] = adapter
        self.bus.emit("run.started", info)
        self.db.audit(agent, "run.start", ctx.project_id or "", {"run_id": run_id, "purpose": ctx.purpose, "mode": req.mode})

        worked = False

        def sink(ev: dict[str, Any]) -> None:
            nonlocal worked
            worked = worked or ev.get("type") in ("tool", "command", "file_change")
            self.db.insert("run_events", {"run_id": run_id, "ts": time.time(), "type": ev.get("type"), "data": ev})
            self.bus.emit("run.event", {"run_id": run_id, "agent": agent, "conversation_id": ctx.conversation_id,
                                        "mission_id": ctx.mission_id, "task_id": ctx.task_id, "event": ev})

        try:
            result = await adapter.run(run_id, req, sink, workdir)
        except Exception as exc:  # noqa: BLE001
            result = RunResult(ok=False, exit_code=None, session_id=None, text="", structured=None, usage={}, error=str(exc))
        finally:
            self._active.pop(run_id, None)
            self._adapters_by_run.pop(run_id, None)
            shutil.rmtree(workdir, ignore_errors=True)
        result.worked = worked  # un refus de modèle arrive avant tout travail
        if result.quota_reached:
            self._quota_hits[agent] = {"at": time.time(), "message": (result.error or "")[:500]}
            self.db.audit(agent, "quota.reached", ctx.project_id or "", {"run_id": run_id})
            self.bus.emit("agents.quota", {"agent": agent, "reached": True})
        elif result.ok and self._quota_hits.pop(agent, None):
            self.bus.emit("agents.quota", {"agent": agent, "reached": False})
        status = "cancelled" if result.cancelled else ("completed" if result.ok else "failed")
        self.db.update("runs", "id", run_id, {"status": status, "session_id": result.session_id, "usage": result.usage,
                                              "exit_code": result.exit_code, "error": result.error, "ended_at": time.time()})
        if ctx.conversation_id and result.session_id:
            self.db.execute("INSERT INTO agent_sessions(conversation_id, agent, session_id, updated_at) VALUES (?,?,?,?) "
                            "ON CONFLICT(conversation_id, agent) DO UPDATE SET session_id = excluded.session_id, updated_at = excluded.updated_at",
                            (ctx.conversation_id, agent, result.session_id, time.time()))
        self.bus.emit("run.finished", {**info, "status": status, "error": result.error, "usage": result.usage})
        return run_id, result

    async def cancel(self, run_id: str) -> bool:
        info = self._active.get(run_id)
        if not info:
            return False
        adapter = self._adapters_by_run.get(run_id) or self.adapter(info["agent"])
        return await adapter.cancel(run_id)

    async def cancel_where(self, **match: Any) -> int:
        n = 0
        for run_id, info in list(self._active.items()):
            if all(info.get(k) == v for k, v in match.items()):
                n += int(await self.cancel(run_id))
        return n

    def active(self) -> list[dict[str, Any]]:
        return list(self._active.values())

    def session_for(self, conversation_id: str, agent: str) -> str | None:
        row = self.db.one("SELECT session_id FROM agent_sessions WHERE conversation_id = ? AND agent = ?", (conversation_id, agent))
        return row["session_id"] if row else None


def _redact(argv: list[str]) -> list[str]:
    out, skip_next = [], False
    for a in argv:
        if skip_next:
            out.append(a[:200] + ("…" if len(a) > 200 else ""))
            skip_next = False
            continue
        out.append(a)
        if a in ("--json-schema", "--append-system-prompt"):
            skip_next = True
    return out
