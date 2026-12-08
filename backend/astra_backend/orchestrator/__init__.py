"""Orchestrateur : conversations, missions et coordination GPT → Claude → GPT.

Cycle d'une mission (états persistés, reprise possible après redémarrage) :

    CREATED → PLANNING → DEVELOPING → REVIEWING ─┬─ APPROVED ──→ REPORTING → COMPLETED
                             ↑                   └─ CHANGES_REQUESTED
                             └──── cycle < max ────┘   (sinon ESCALATED)

FAILED et CANCELLED sont terminaux mais « reprendre » relance l'étape en cours.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import signal
import time
from pathlib import Path
from typing import Any

from ..agents import AgentTeam, RunContext
from ..cli_adapters import RunRequest
from ..config import child_env, data_dir
from ..contracts import ContractError, cli_schema, extract_json, validate
from ..database import Database, new_id
from ..events import EventBus
from ..git_manager import GitError
from ..memory import Memory, read_context_file, write_context_file
from ..project_manager import ProjectManager
from ..routing import DIFFICULTIES
from ..security import Approvals, ProjectLocks, SecurityError, ensure_inside
from . import prompts

TERMINAL = {"COMPLETED", "CANCELLED"}
STOPPED = {"FAILED", "ESCALATED"}
ACTIVE = {"CREATED", "PLANNING", "DEVELOPING", "REVIEWING", "REPORTING"}

# Outils de Claude en développement. Pas de `cat`, `git diff` ni `git log` par Bash : ils permettent de lire ou
# d'écrire hors du projet (`git diff --output=…`) ; l'orchestrateur fournit lui-même le diff et l'état Git.
DEFAULT_CLAUDE_TOOLS = ["Read", "Edit", "Write", "MultiEdit", "Glob", "Grep", "LS", "TodoWrite",
                        "Bash(git status:*)", "Bash(ls:*)"]


class MissionCancelled(Exception):
    pass


class QuotaReached(RuntimeError):
    """Limite d'usage de l'abonnement atteinte : inutile de relancer l'agent tout de suite."""


class Orchestrator:
    def __init__(self, db: Database, bus: EventBus, team: AgentTeam, projects: ProjectManager, memory: Memory,
                 approvals: Approvals, locks: ProjectLocks):
        self.db, self.bus, self.team, self.projects, self.memory = db, bus, team, projects, memory
        self.approvals, self.locks = approvals, locks
        self._mission_tasks: dict[str, asyncio.Task[None]] = {}
        self._resume_events: dict[str, asyncio.Event] = {}
        self._cancel_flags: set[str] = team.cancelled_missions  # partagé : l'équipe ne relance pas une mission annulée
        self._chat_tasks: dict[str, asyncio.Task[None]] = {}

    # ======================================================================
    # Conversations et messages
    # ======================================================================
    def create_conversation(self, project_id: str | None, title: str = "Nouvelle conversation", kind: str = "chat") -> dict[str, Any]:
        now = time.time()
        conv = {"id": new_id("cnv_"), "project_id": project_id, "title": title[:120], "kind": kind, "created_at": now, "updated_at": now}
        self.db.insert("conversations", conv)
        self.bus.emit("conversation.created", conv)
        return conv

    def conversations(self, project_id: str | None = None) -> list[dict[str, Any]]:
        if project_id:
            return self.db.all("SELECT * FROM conversations WHERE project_id = ? ORDER BY updated_at DESC", (project_id,))
        return self.db.all("SELECT * FROM conversations ORDER BY updated_at DESC LIMIT 300")

    def rename_conversation(self, conversation_id: str, title: str) -> None:
        self.db.update("conversations", "id", conversation_id, {"title": title[:120]})

    def messages(self, conversation_id: str) -> list[dict[str, Any]]:
        return self.db.all("SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at", (conversation_id,))

    def add_message(self, conversation_id: str, role: str, content: str, agent: str | None = None, kind: str = "text",
                    payload: Any = None, run_id: str | None = None, mission_id: str | None = None) -> dict[str, Any]:
        msg = {"id": new_id("msg_"), "conversation_id": conversation_id, "role": role, "agent": agent, "kind": kind,
               "content": content, "payload": payload, "run_id": run_id, "mission_id": mission_id, "created_at": time.time()}
        self.db.insert("messages", msg)
        self.db.update("conversations", "id", conversation_id, {"updated_at": msg["created_at"]})
        self.bus.emit("message.created", msg)
        return msg

    def _context(self, project: dict[str, Any] | None) -> str:
        if not project:
            return ""
        return prompts.context_block(self.memory.digest(project), read_context_file(Path(project["path"])))

    # ======================================================================
    # Discussion libre avec l'équipe
    # ======================================================================
    async def send_chat(self, conversation_id: str, text: str, target: str = "GPT_CODEX", develop: bool = False) -> dict[str, Any]:
        conv = self.db.get("conversations", conversation_id)
        if not conv:
            raise KeyError("Conversation introuvable.")
        if conversation_id in self._chat_tasks and not self._chat_tasks[conversation_id].done():
            raise SecurityError("Une réponse est déjà en cours dans cette conversation.")
        if target not in ("GPT_CODEX", "CLAUDE_CODE", "TEAM"):
            raise ValueError("Destinataire inconnu.")
        msg = self.add_message(conversation_id, "user", text, payload={"target": target, "develop": develop})
        if conv["title"] in ("Nouvelle conversation", "") and text.strip():
            self.rename_conversation(conversation_id, text.strip().splitlines()[0][:60])
            self.bus.emit("conversation.updated", {"id": conversation_id})
        task = asyncio.create_task(self._chat(conv, text, target, develop))
        self._chat_tasks[conversation_id] = task
        return msg

    async def _chat(self, conv: dict[str, Any], text: str, target: str, develop: bool) -> None:
        project = self.projects.get(conv["project_id"]) if conv.get("project_id") else None
        try:
            if target == "TEAM":
                gpt = await self._chat_one(conv, project, "GPT_CODEX", text, False, [])
                if gpt is not None:
                    await self._chat_one(conv, project, "CLAUDE_CODE", text, develop, [("GPT (architecte)", gpt)])
            else:
                await self._chat_one(conv, project, target, text, develop and target == "CLAUDE_CODE", [])
        except asyncio.CancelledError:
            self.add_message(conv["id"], "system", "Réponse interrompue.", kind="status")
        except Exception as exc:  # noqa: BLE001
            self.add_message(conv["id"], "system", f"Erreur : {exc}", kind="error")

    async def _chat_one(self, conv: dict[str, Any], project: dict[str, Any] | None, agent: str, text: str,
                        develop: bool, previous: list[tuple[str, str]]) -> str | None:
        session = self.team.session_for(conv["id"], agent)
        context = "" if session else self._context(project)
        cwd = Path(project["path"]) if project else _chat_sandbox(conv["id"])
        req = RunRequest(prompt=prompts.chat_prompt(text, context, previous), cwd=cwd,
                         mode="develop" if develop else "chat", resume_session=session,
                         system_append=prompts.GPT_ROLE if agent == "GPT_CODEX" else prompts.CLAUDE_ROLE,
                         allowed_tools=self._claude_tools(project) if develop else [])
        if agent == "GPT_CODEX" and session:
            req.system_append = None  # déjà dans la session reprise
        locked = False
        if develop and project:
            await self.locks.acquire(project["id"], f"discussion {conv['title']}")
            locked = True
        try:
            base = self.projects.repo(project["id"]).head() if (develop and project) else None
            run_id, res = await self.team.run(agent, req, RunContext(conv["id"], project and project["id"], purpose="chat"))
        finally:
            if locked:
                self.locks.release(project["id"])
        if res.quota_reached:
            # Codex ou Claude Code a atteint la limite de l'abonnement : on propose de continuer dans
            # ChatGPT (site officiel, connexion de l'utilisateur) avec le contexte prêt à coller.
            quota = await self.team.quota(agent)
            handoff = prompts.handoff_prompt(project, conv.get("title") or "", self._history(conv["id"]), self._context(project))
            self.add_message(conv["id"], "system", self._quota_text(agent, quota, mission=False), kind="quota", run_id=run_id,
                             payload={"agent": agent, "resets_at": quota.get("resets_at"), "context": handoff, "error": res.error})
            return None
        if res.ok:
            payload: dict[str, Any] = {"usage": res.usage, **_model_info(res)}
            if develop and project and base:
                payload["changes"] = self.projects.repo(project["id"]).changed_files_since(base)
            self.add_message(conv["id"], "agent", res.text or "(réponse vide)", agent=agent, run_id=run_id, payload=payload)
            return res.text
        self.add_message(conv["id"], "system", f"{_agent_name(agent)} : {res.error or 'échec'}", kind="error", run_id=run_id)
        return None

    def _history(self, conversation_id: str, limit: int = 12, max_chars: int = 12000) -> list[tuple[str, str]]:
        """Derniers échanges lisibles de la conversation (utilisateur et agents), du plus ancien au plus récent."""
        rows = [m for m in self.messages(conversation_id) if m["role"] in ("user", "agent") and m["kind"] in ("text", None)]
        out: list[tuple[str, str]] = []
        total = 0
        for m in reversed(rows[-limit:]):
            who = "Utilisateur" if m["role"] == "user" else _agent_name(m.get("agent") or "")
            text = (m["content"] or "")[:3000]
            if total + len(text) > max_chars and out:
                break
            total += len(text)
            out.append((who, text))
        return list(reversed(out))

    def _quota_text(self, agent: str, quota: dict[str, Any], mission: bool) -> str:
        tool = "Codex" if agent == "GPT_CODEX" else "Claude Code"
        when = ""
        if isinstance(quota.get("resets_at"), (int, float)) and quota["resets_at"] > time.time():
            t = time.localtime(quota["resets_at"])
            same_day = time.strftime("%Y%m%d", t) == time.strftime("%Y%m%d")
            when = f" Réinitialisation prévue {'à' if same_day else 'le'} {time.strftime('%H:%M' if same_day else '%d/%m à %H:%M', t)}."
        if mission:
            return f"Quota {tool} épuisé (limite de l'abonnement).{when} Reprenez la mission quand le quota est rétabli."
        return f"Quota {tool} épuisé (limite de l'abonnement).{when} Vous pouvez continuer dans ChatGPT avec le contexte copié."

    async def _raise_quota(self, agent: str) -> None:
        raise QuotaReached(self._quota_text(agent, await self.team.quota(agent), mission=True))

    async def stop_chat(self, conversation_id: str) -> None:
        await self.team.cancel_where(conversation_id=conversation_id, purpose="chat")
        task = self._chat_tasks.get(conversation_id)
        if task and not task.done():
            task.cancel()

    def _claude_tools(self, project: dict[str, Any] | None) -> list[str]:
        tools = list(DEFAULT_CLAUDE_TOOLS)
        if project:
            for cmd in self.allowed_commands(project["id"]):
                tools.append(f"Bash({cmd}:*)")
        return tools

    def allowed_commands(self, project_id: str) -> list[str]:
        cmds = self.db.get_setting(f"project.{project_id}.allowed_commands")
        if cmds is None:
            test = (self.projects.get(project_id).get("test_command") or "").strip()
            cmds = [test] if test else []
        return [c.strip() for c in cmds if c and c.strip() and not any(ch in c for ch in ";&|`$><")]

    # ======================================================================
    # Missions
    # ======================================================================
    def missions(self, project_id: str | None = None) -> list[dict[str, Any]]:
        if project_id:
            return self.db.all("SELECT * FROM missions WHERE project_id = ? ORDER BY created_at DESC", (project_id,))
        return self.db.all("SELECT * FROM missions ORDER BY created_at DESC LIMIT 200")

    def mission(self, mission_id: str) -> dict[str, Any]:
        m = self.db.get("missions", mission_id)
        if not m:
            raise KeyError("Mission introuvable.")
        m["tasks"] = self.tasks(mission_id)
        m["running"] = mission_id in self._mission_tasks and not self._mission_tasks[mission_id].done()
        return m

    def tasks(self, mission_id: str) -> list[dict[str, Any]]:
        return self.db.all("SELECT * FROM tasks WHERE mission_id = ? ORDER BY seq", (mission_id,))

    async def start_mission(self, project_id: str, objective: str, conversation_id: str | None = None,
                            max_cycles: int | None = None) -> dict[str, Any]:
        project = self.projects.get(project_id)
        if not objective.strip():
            raise ValueError("Objectif vide.")
        holder = self.locks.holder(project_id)
        if holder:
            raise SecurityError(f"Projet occupé : {holder}.")
        if max_cycles is None:
            max_cycles = int(self.db.get_setting("workflow.max_cycles", 3))
        conv_id = conversation_id or self.create_conversation(project_id, f"Mission : {objective.strip()[:50]}", "mission")["id"]
        now = time.time()
        mission = {"id": new_id("msn_"), "project_id": project_id, "conversation_id": conv_id, "objective": objective.strip(),
                   "state": "CREATED", "paused": 0, "cycle": 0, "max_cycles": max(0, min(int(max_cycles), 10)),
                   "branch": None, "base_branch": None, "plan": None, "review": None, "final_report": None, "error": None,
                   "created_at": now, "updated_at": now}
        self.db.insert("missions", mission)
        self.add_message(conv_id, "user", objective.strip(), kind="mission", mission_id=mission["id"])
        self.db.audit("user", "mission.start", project["path"], {"mission_id": mission["id"]})
        self._launch(mission["id"])
        return self.mission(mission["id"])

    def _launch(self, mission_id: str) -> None:
        ev = self._resume_events.setdefault(mission_id, asyncio.Event())
        ev.set()
        self._cancel_flags.discard(mission_id)
        self._mission_tasks[mission_id] = asyncio.create_task(self._run_mission(mission_id))

    def pause_mission(self, mission_id: str) -> None:
        self._set(mission_id, paused=1)
        self._resume_events.setdefault(mission_id, asyncio.Event()).clear()
        self._status(mission_id, "Mission en pause : l'étape en cours se termine, la suivante attendra.")

    async def resume_mission(self, mission_id: str) -> dict[str, Any]:
        m = self.mission(mission_id)
        if m["state"] == "COMPLETED":
            raise ValueError("Mission déjà terminée.")
        changes: dict[str, Any] = {"paused": 0, "error": None}
        if m["state"] in STOPPED or m["state"] == "CANCELLED":
            if m["state"] == "ESCALATED":
                # Reprendre après escalade = accorder un cycle de correction supplémentaire.
                changes["max_cycles"] = m["max_cycles"] + 1
                changes["state"] = "DEVELOPING" if self._pending_tasks(mission_id) else "REVIEWING"
            else:
                changes["state"] = self._resume_state(m)
        self._set(mission_id, **changes)
        ev = self._resume_events.setdefault(mission_id, asyncio.Event())
        ev.set()
        if not m["running"]:
            self._launch(mission_id)
        self._status(mission_id, "Mission reprise.")
        return self.mission(mission_id)

    def _resume_state(self, m: dict[str, Any]) -> str:
        if not m.get("plan"):
            return "PLANNING" if m.get("branch") else "CREATED"
        if self._pending_tasks(m["id"]):
            return "DEVELOPING"
        if not m.get("review") or (m["review"] or {}).get("verdict") != "APPROVED":
            return "REVIEWING"
        return "REPORTING"

    async def cancel_mission(self, mission_id: str) -> None:
        self._cancel_flags.add(mission_id)
        self._resume_events.setdefault(mission_id, asyncio.Event()).set()
        await self.team.cancel_where(mission_id=mission_id)
        task = self._mission_tasks.get(mission_id)
        if task and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=10)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                task.cancel()
                # Attendre la fin réelle : une reprise immédiate ne doit pas croire la mission encore en cours.
                await asyncio.gather(task, return_exceptions=True)
        m = self.db.get("missions", mission_id)
        if m and m["state"] not in TERMINAL:
            self._set(mission_id, state="CANCELLED")
            self._status(mission_id, "Mission annulée. Le travail déjà fait reste sur la branche de mission.")

    async def relaunch_mission(self, mission_id: str) -> dict[str, Any]:
        m = self.mission(mission_id)
        return await self.start_mission(m["project_id"], m["objective"], m["conversation_id"], m["max_cycles"])

    def recover(self) -> None:
        """Au démarrage : les missions coupées par une fermeture passent en pause."""
        for m in self.db.all("SELECT * FROM missions WHERE state IN ('CREATED','PLANNING','DEVELOPING','REVIEWING','REPORTING')"):
            self.db.update("missions", "id", m["id"], {"paused": 1, "state": "FAILED",
                                                       "error": f"Interrompue pendant l'étape {m['state']} (application fermée). Reprenez la mission."})
            self.db.execute("UPDATE tasks SET status = 'PENDING' WHERE mission_id = ? AND status = 'IN_PROGRESS'", (m["id"],))
        self.db.execute("UPDATE runs SET status = 'interrupted' WHERE status = 'running'")

    # -- helpers d'état -----------------------------------------------------
    def _set(self, mission_id: str, **changes: Any) -> None:
        changes["updated_at"] = time.time()
        self.db.update("missions", "id", mission_id, changes)
        self.bus.emit("mission.updated", {"id": mission_id, **{k: v for k, v in changes.items() if k in ("state", "paused", "cycle", "error", "branch")}})

    def _status(self, mission_id: str, text: str, kind: str = "status", payload: Any = None) -> None:
        m = self.db.get("missions", mission_id)
        if m:
            self.add_message(m["conversation_id"], "system", text, kind=kind, payload=payload, mission_id=mission_id)

    async def _gate(self, mission_id: str) -> None:
        if mission_id in self._cancel_flags:
            raise MissionCancelled()
        ev = self._resume_events.setdefault(mission_id, asyncio.Event())
        if not ev.is_set():
            self._set(mission_id, paused=1)
            await ev.wait()
        if mission_id in self._cancel_flags:
            raise MissionCancelled()

    def _pending_tasks(self, mission_id: str) -> list[dict[str, Any]]:
        return self.db.all("SELECT * FROM tasks WHERE mission_id = ? AND status IN ('PENDING','IN_PROGRESS') ORDER BY seq", (mission_id,))

    # -- boucle principale --------------------------------------------------
    async def _run_mission(self, mission_id: str) -> None:
        m = self.db.get("missions", mission_id)
        project = self.projects.get(m["project_id"])
        try:
            await self.locks.acquire(project["id"], f"mission {mission_id}")
        except SecurityError as exc:
            self._set(mission_id, state="FAILED", error=str(exc))
            self._status(mission_id, str(exc), kind="error")
            return
        try:
            self._ensure_mission_branch(mission_id, project)
            while True:
                await self._gate(mission_id)
                m = self.db.get("missions", mission_id)
                state = m["state"]
                if state == "CREATED":
                    self._prepare_branch(m, project)
                    self._set(mission_id, state="PLANNING")
                elif state == "PLANNING":
                    await self._plan(m, project)
                elif state == "DEVELOPING":
                    await self._develop(m, project)
                elif state == "REVIEWING":
                    await self._review(m, project)
                elif state == "REPORTING":
                    await self._report(m, project)
                else:
                    break
        except MissionCancelled:
            self._set(mission_id, state="CANCELLED")
            self._status(mission_id, "Mission annulée. Le travail déjà fait reste sur la branche de mission.")
        except _Stop:
            pass  # escalade : la mission attend la décision de l'utilisateur
        except asyncio.CancelledError:
            self._set(mission_id, state="CANCELLED")
            raise
        except Exception as exc:  # noqa: BLE001
            self._set(mission_id, state="FAILED", error=str(exc))
            self._status(mission_id, f"Mission arrêtée : {exc}", kind="error")
        finally:
            self.locks.release(project["id"])
            self.bus.emit("mission.updated", {"id": mission_id})

    # -- étapes ---------------------------------------------------------------
    def _ensure_mission_branch(self, mission_id: str, project: dict[str, Any]) -> None:
        """À chaque (re)prise : travailler sur la branche de la mission, jamais sur celle où le dépôt a été laissé."""
        m = self.db.get("missions", mission_id)
        if not m or not m.get("branch"):
            return
        repo = self.projects.repo(project["id"])
        if repo.current_branch() == m["branch"]:
            return
        if repo.is_dirty():
            raise GitError(f"Le dépôt est sur `{repo.current_branch()}` avec des modifications non enregistrées : "
                           f"créez un checkpoint avant de reprendre la mission sur `{m['branch']}`.")
        repo.switch(m["branch"])
        self._status(mission_id, f"Retour sur la branche de mission `{m['branch']}`.")

    def _prepare_branch(self, m: dict[str, Any], project: dict[str, Any]) -> None:
        repo = self.projects.repo(project["id"])
        if not repo.is_repo():
            raise GitError("Le projet n'est pas un dépôt Git.")
        if not repo.has_commits():
            repo.commit_all("chore: commit initial (ASTRA-OPUS TEAM)", allow_empty=True)
        current = repo.current_branch() or "HEAD"
        branch = f"astra/mission-{m['id'][4:]}"
        if current == branch:
            # Reprise après un arrêt entre la création de la branche et son enregistrement.
            base = self.db.get_setting("git.default_branch") or "main"
        else:
            base = current
            if current.startswith("astra/mission-"):
                # Nouvelle mission lancée depuis la branche d'une autre : elle en reprend le travail,
                # mais sa fusion vise la même base (et passe donc par la même protection).
                prev = self.db.one("SELECT base_branch FROM missions WHERE branch = ?", (current,))
                base = (prev or {}).get("base_branch") or self.db.get_setting("git.default_branch") or "main"
            if branch in {b["name"] for b in repo.branches()}:
                repo.switch(branch)
            else:
                repo.create_branch(branch)
        saved = repo.commit_all(f"chore(astra): travail en cours au lancement de la mission {m['id']}")
        self._set(m["id"], branch=branch, base_branch=base)
        note = " Les modifications non enregistrées ont été commitées sur cette branche." if saved else ""
        self._status(m["id"], f"Branche de travail créée : `{branch}` (depuis `{base}`).{note}")

    async def _plan(self, m: dict[str, Any], project: dict[str, Any]) -> None:
        self._status(m["id"], "GPT analyse la demande et conçoit l'architecture…")
        req = RunRequest(prompt=prompts.plan_prompt(project, m["objective"], self._context(project)), cwd=Path(project["path"]),
                         mode="think", output_schema=cli_schema("architect_plan"), system_append=prompts.GPT_ROLE)
        plan = await self._structured("GPT_CODEX", req, "architect_plan", m, purpose="plan")
        self._set(m["id"], plan=plan)
        self.add_message(m["conversation_id"], "agent", plan["summary"], agent="GPT_CODEX", kind="plan", payload=plan, mission_id=m["id"])
        for d in plan.get("decisions", []):
            self.memory.add(project["id"], "decision", d)
        if plan.get("architecture"):
            self.memory.add(project["id"], "architecture", plan["architecture"][:4000])
        self._create_tasks(m, project, plan["tasks"], cycle=0, kind="DEVELOPMENT_REQUEST")
        self._set(m["id"], state="DEVELOPING")

    def _create_tasks(self, m: dict[str, Any], project: dict[str, Any], items: list[dict[str, Any]], cycle: int, kind: str) -> None:
        row = self.db.one("SELECT COUNT(*) AS n FROM tasks WHERE project_id = ?", (project["id"],))
        seq0 = (row["n"] if row else 0)
        for i, t in enumerate(items, start=1):
            task_id = f"TASK-{seq0 + i:03d}"
            request = {"task_id": task_id, "from": "GPT_CODEX", "to": "CLAUDE_CODE", "type": kind, "priority": t.get("priority", "MEDIUM"),
                       "difficulty": t.get("difficulty") if t.get("difficulty") in DIFFICULTIES else "MEDIUM",
                       "project": project["id"], "objective": t["objective"], "context": t.get("context", ""),
                       "requirements": t.get("requirements", []), "acceptance_criteria": t.get("acceptance_criteria") or ["Travail vérifié par GPT"]}
            validate("development_request", request)
            now = time.time()
            self.db.insert("tasks", {"id": f"{project['id']}:{task_id}", "mission_id": m["id"], "project_id": project["id"], "seq": seq0 + i,
                                     "cycle": cycle, "title": t["title"], "request": request, "status": "PENDING", "assigned_to": "CLAUDE_CODE",
                                     "report": None, "verification": None, "delegation": None, "created_at": now, "updated_at": now})
            self.memory.add(project["id"], "task", f"{task_id} — {t['title']}")
        self.bus.emit("tasks.updated", {"mission_id": m["id"]})

    async def _develop(self, m: dict[str, Any], project: dict[str, Any]) -> None:
        repo = self.projects.repo(project["id"])
        plan_summary = (m.get("plan") or {}).get("summary", "") + "\n\n" + (m.get("plan") or {}).get("architecture", "")
        for task in self._pending_tasks(m["id"]):
            await self._gate(m["id"])
            req_payload = task["request"]
            self._task(task["id"], status="IN_PROGRESS")
            self.add_message(m["conversation_id"], "agent", f"{req_payload['task_id']} — {task['title']}", agent="GPT_CODEX",
                             kind="dev_request", payload=req_payload, mission_id=m["id"])
            base_sha = repo.head()
            req = RunRequest(prompt=prompts.development_prompt(req_payload, plan_summary[:6000], self._context(project), project.get("test_command") or ""),
                             cwd=Path(project["path"]), mode="develop", output_schema=cli_schema("development_report"),
                             allowed_tools=self._claude_tools(project), system_append=prompts.CLAUDE_ROLE)
            run_id, res = await self.team.run("CLAUDE_CODE", req, RunContext(m["conversation_id"], project["id"], m["id"], task["id"], "develop",
                                                                difficulty=req_payload.get("difficulty")))
            if res.cancelled or m["id"] in self._cancel_flags:
                self._task(task["id"], status="PENDING")
                raise MissionCancelled()
            if res.quota_reached:
                self._task(task["id"], status="PENDING")  # la tâche sera reprise telle quelle
                await self._raise_quota("CLAUDE_CODE")
            report, problems = self._normalize_report(req_payload["task_id"], res)
            verification = await self._verify(project, base_sha, report)
            if verification["mismatch"]:
                problems.append("Écart entre les fichiers déclarés et les fichiers réellement modifiés (voir verification).")
            report["problems"] = list(dict.fromkeys(report["problems"] + problems))
            validate("development_report", report)
            checkpoint = None
            try:
                checkpoint = repo.checkpoint(f"{req_payload['task_id']} {task['title']}")
            except GitError as exc:
                report["problems"].append(f"Checkpoint impossible : {exc}")
            verification["checkpoint"] = checkpoint
            status = {"COMPLETED": "DONE", "PARTIAL": "DONE"}.get(report["status"], "FAILED")
            self._task(task["id"], status=status, report=report, verification=verification)
            self.add_message(m["conversation_id"], "agent", report["report"][:4000] or "(rapport vide)", agent="CLAUDE_CODE",
                             kind="dev_report", payload={"report": report, "verification": verification, **_model_info(res)}, run_id=run_id, mission_id=m["id"])
            for issue in report["design_issues"]:
                self.memory.add(project["id"], "issue", f"[{req_payload['task_id']}] {issue}")
            if not res.ok and not res.structured:
                raise RuntimeError(f"Claude n'a pas pu traiter {req_payload['task_id']} : {res.error}")
        self._set(m["id"], state="REVIEWING")

    def _normalize_report(self, task_id: str, res: Any) -> tuple[dict[str, Any], list[str]]:
        """Couche de normalisation : on ne suppose jamais que la CLI a rendu le bon format."""
        problems: list[str] = []
        data = res.structured if isinstance(res.structured, dict) else extract_json(res.text)
        if isinstance(data, dict):
            data = {**data, "task_id": task_id, "agent": "CLAUDE_CODE"}
            data.setdefault("design_issues", [])
            try:
                return validate("development_report", data), problems
            except ContractError as exc:
                problems.append(f"Rapport de Claude non conforme au contrat : {exc}")
        else:
            problems.append("Claude n'a pas rendu de rapport structuré ; rapport reconstruit par l'orchestrateur.")
        report = {"task_id": task_id, "agent": "CLAUDE_CODE", "status": "COMPLETED" if res.ok else "FAILED",
                  "files_created": [], "files_modified": [], "tests_executed": [], "tests_passed": [], "tests_failed": [],
                  "problems": [], "design_issues": [], "report": (res.text or res.error or "")[:8000]}
        if isinstance(data, dict):
            for k in report:
                if k in data and isinstance(data[k], type(report[k])):
                    report[k] = data[k]
            if report["status"] not in ("COMPLETED", "PARTIAL", "BLOCKED", "FAILED"):
                report["status"] = "PARTIAL"
        return report, problems

    async def _verify(self, project: dict[str, Any], base_sha: str | None, report: dict[str, Any]) -> dict[str, Any]:
        repo = self.projects.repo(project["id"])
        actual = repo.changed_files_since(base_sha) if base_sha else {"created": [], "modified": [], "deleted": []}
        declared = set(report["files_created"]) | set(report["files_modified"])
        real = set(actual["created"]) | set(actual["modified"]) | set(actual["deleted"])
        verification: dict[str, Any] = {"git": actual, "undeclared": sorted(real - declared), "missing": sorted(declared - real),
                                        "mismatch": bool(declared - real), "tests": None}
        if not declared and real:
            report["files_created"], report["files_modified"] = actual["created"], actual["modified"]
        cmd = (project.get("test_command") or "").strip()
        if cmd:
            verification["tests"] = await run_test_command(cmd, Path(project["path"]))
        return verification

    async def _review(self, m: dict[str, Any], project: dict[str, Any]) -> None:
        self._status(m["id"], f"GPT examine le travail de Claude (cycle {m['cycle'] + 1}).")
        repo = self.projects.repo(project["id"])
        tasks = self.tasks(m["id"])
        reports = [{"task_id": t["request"]["task_id"], "title": t["title"], "status": t["status"], "cycle": t["cycle"],
                    "acceptance_criteria": t["request"]["acceptance_criteria"], "report": t["report"], "verification": t["verification"]} for t in tasks]
        diff_stat = ""
        if m.get("base_branch"):
            try:
                diff_stat = repo._git("diff", "--stat", f"{m['base_branch']}...HEAD", check=False).out
            except GitError:
                diff_stat = ""
        req = RunRequest(prompt=prompts.review_prompt(project, m["objective"], m.get("plan") or {}, reports, diff_stat, m["cycle"],
                                                      m["max_cycles"], self._context(project)),
                         cwd=Path(project["path"]), mode="review", output_schema=cli_schema("review"), system_append=prompts.GPT_ROLE)
        review = await self._structured("GPT_CODEX", req, "review", m, purpose="review")
        self._set(m["id"], review=review)
        self.add_message(m["conversation_id"], "agent", review["summary"], agent="GPT_CODEX", kind="review", payload=review, mission_id=m["id"])
        if review["verdict"] == "APPROVED":
            self._set(m["id"], state="REPORTING")
            return
        if not review["correction_tasks"]:
            review["correction_tasks"] = [{"title": "Corrections demandées par GPT", "objective": "; ".join(review["issues"])[:2000] or review["summary"],
                                           "context": review["summary"], "requirements": review["issues"], "acceptance_criteria": ["Problèmes signalés corrigés"], "priority": "HIGH",
                                           "difficulty": "MEDIUM"}]
        if m["cycle"] >= m["max_cycles"]:
            self._set(m["id"], state="ESCALATED", error=f"Limite de {m['max_cycles']} cycles de correction atteinte.")
            self._status(m["id"], f"Escalade : GPT demande encore des corrections après {m['max_cycles']} cycles. "
                                  "Décidez : reprendre pour un cycle de plus, ou terminer vous-même.", kind="error")
            self._create_tasks(m, project, review["correction_tasks"], cycle=m["cycle"] + 1, kind="CORRECTION_REQUEST")
            self._set(m["id"], cycle=m["cycle"] + 1)
            raise _Stop()
        self._set(m["id"], cycle=m["cycle"] + 1)
        self._create_tasks(m, project, review["correction_tasks"], cycle=m["cycle"] + 1, kind="CORRECTION_REQUEST")
        self._set(m["id"], state="DEVELOPING")

    async def _report(self, m: dict[str, Any], project: dict[str, Any]) -> None:
        self._status(m["id"], "Claude rédige le rapport final…")
        tasks = self.tasks(m["id"])
        req = RunRequest(prompt=prompts.final_report_prompt(project, m, tasks, m.get("review")), cwd=Path(project["path"]),
                         mode="report", output_schema=cli_schema("final_report"), system_append=prompts.CLAUDE_ROLE)
        report = await self._structured("CLAUDE_CODE", req, "final_report", m, purpose="report")
        root = Path(project["path"])
        rel = Path("docs") / "astra" / "reports" / f"{m['id']}.md"
        ensure_inside(root, rel.parent).mkdir(parents=True, exist_ok=True)  # aucun lien symbolique vers l'extérieur
        ensure_inside(root, rel).write_text(report["markdown"], encoding="utf-8")
        self.memory.add(project["id"], "report", f"{m['id']} : {report['summary'][:1500]}")
        for issue in report.get("known_issues", []):
            self.memory.add(project["id"], "issue", issue)
        self.memory.set_state(project["id"], f"Mission {m['id']} terminée sur la branche {m['branch']}. {report['summary'][:800]}")
        write_context_file(root, project, self._auto_context(project))
        repo = self.projects.repo(project["id"])
        repo.checkpoint(f"rapport final {m['id']}")
        self._set(m["id"], final_report=report, state="COMPLETED")
        self.add_message(m["conversation_id"], "agent", report["markdown"], agent="CLAUDE_CODE", kind="final_report",
                         payload={**report, "path": str(rel)}, mission_id=m["id"])
        self._status(m["id"], f"Mission terminée. Branche `{m['branch']}` prête : vous pouvez la comparer puis la fusionner dans `{m['base_branch']}`.")

    def _auto_context(self, project: dict[str, Any]) -> str:
        lines = []
        decisions = self.memory.list(project["id"], "decision", 15)
        if decisions:
            lines.append("### Décisions\n" + "\n".join(f"- {d['content'][:300]}" for d in reversed(decisions)))
        issues = self.memory.list(project["id"], "issue", 10)
        if issues:
            lines.append("### Problèmes connus\n" + "\n".join(f"- {i['content'][:300]}" for i in reversed(issues)))
        state = self.memory.list(project["id"], "state", 1)
        if state:
            lines.append("### État actuel\n" + state[0]["content"][:1000])
        return "\n\n".join(lines) or "Aucune décision enregistrée."

    async def _structured(self, agent: str, req: RunRequest, schema: str, m: dict[str, Any], purpose: str) -> dict[str, Any]:
        """Exécute un agent et exige une sortie conforme au contrat (une nouvelle tentative si besoin)."""
        last_error = ""
        for attempt in range(2):
            run_id, res = await self.team.run(agent, req, RunContext(m["conversation_id"], m["project_id"], m["id"], None, purpose))
            if res.cancelled or m["id"] in self._cancel_flags:
                raise MissionCancelled()
            if res.quota_reached:
                await self._raise_quota(agent)  # pas de nouvelle tentative : elle consommerait le reste du quota
            data = res.structured if isinstance(res.structured, dict) else extract_json(res.text)
            if res.ok or data:
                try:
                    return validate(schema, data)
                except ContractError as exc:
                    last_error = str(exc)
            else:
                last_error = res.error or "réponse vide"
            if attempt == 0:
                self._status(m["id"], f"Réponse de {_agent_name(agent)} non conforme ({last_error[:300]}). Nouvelle tentative.", kind="warning")
                req.prompt += f"\n\nTa réponse précédente était invalide : {last_error[:800]}. Respecte exactement le schéma."
                req.resume_session = None
        raise RuntimeError(f"{_agent_name(agent)} n'a pas produit de {schema} valide : {last_error[:500]}")

    def _task(self, task_id: str, **changes: Any) -> None:
        changes["updated_at"] = time.time()
        self.db.update("tasks", "id", task_id, changes)
        self.bus.emit("tasks.updated", {"task_id": task_id})

    def delegate_task(self, task_id: str, to_agent: str, reason: str) -> None:
        """Exception au partage des rôles : enregistrée et tracée."""
        if to_agent not in ("GPT_CODEX", "CLAUDE_CODE", "GPT_IMAGE"):
            raise ValueError("Agent inconnu.")
        self._task(task_id, assigned_to=to_agent, delegation={"to": to_agent, "reason": reason, "ts": time.time()})
        self.db.audit("user", "task.delegate", task_id, {"to": to_agent, "reason": reason})

    # ======================================================================
    # Fusion de la branche de mission
    # ======================================================================
    async def merge_mission(self, mission_id: str) -> dict[str, Any]:
        m = self.mission(mission_id)
        if m["state"] != "COMPLETED":
            raise ValueError("Seule une mission terminée peut être fusionnée.")
        if m.get("merged_sha"):
            raise ValueError(f"Mission déjà fusionnée ({m['merged_sha'][:8]}).")
        project = self.projects.get(m["project_id"])
        repo = self.projects.repo(project["id"])
        if repo.is_dirty():
            raise GitError("Arbre de travail non propre : créez un checkpoint avant de fusionner.")
        checks: dict[str, Any] = {}
        cmd = (project.get("test_command") or "").strip()
        await self.locks.acquire(project["id"], f"fusion {mission_id}")
        try:
            if repo.current_branch() != m["branch"]:
                repo.switch(m["branch"])
            if cmd:
                checks["tests"] = await run_test_command(cmd, Path(project["path"]))
                if not checks["tests"]["passed"]:
                    raise GitError("Les tests échouent sur la branche de mission : fusion refusée.")
            protected = self.db.get_setting("git.protected_branches", ["main", "master"]) or []
            if m["base_branch"] in protected:
                ok = await self.approvals.request("git.merge_protected", f"Fusionner {m['branch']} dans {m['base_branch']}",
                                                  {"project": project["name"], "mission": mission_id, "checks": checks})
                if not ok:
                    raise SecurityError("Fusion refusée par l'utilisateur.")
            sha = repo.merge(m["branch"], m["base_branch"])
        finally:
            self.locks.release(project["id"])
        self.db.update("missions", "id", mission_id, {"merged_sha": sha, "updated_at": time.time()})
        self.db.audit("user", "git.merge", project["path"], {"mission": mission_id, "sha": sha})
        self._status(mission_id, f"Branche `{m['branch']}` fusionnée dans `{m['base_branch']}` ({sha[:8]}).")
        return {"sha": sha, "checks": checks}


class _Stop(Exception):
    pass


async def run_test_command(cmd: str, cwd: Path, timeout_s: float = 900) -> dict[str, Any]:
    """Commande de test configurée par l'utilisateur, exécutée par l'orchestrateur (preuve indépendante)."""
    shell = ["cmd", "/c", cmd] if os.name == "nt" else [os.environ.get("SHELL", "/bin/sh"), "-lc", cmd]
    kwargs: dict[str, Any] = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {"start_new_session": True}
    started = time.time()
    proc = await asyncio.create_subprocess_exec(*shell, cwd=str(cwd), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                                                stdin=asyncio.subprocess.DEVNULL, env=child_env(), **kwargs)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        code = proc.returncode
    except BaseException as exc:  # délai dépassé ou annulation : tuer tout le groupe, pas seulement le shell
        _kill_tree(proc.pid)
        await proc.wait()
        if not isinstance(exc, asyncio.TimeoutError):
            raise
        out, code = f"(délai de {int(timeout_s)} s dépassé : commande arrêtée)".encode(), -1
    text = out.decode("utf-8", "replace")
    return {"command": cmd, "exit_code": code, "passed": code == 0, "duration_s": round(time.time() - started, 1), "output_tail": text[-4000:]}


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _chat_sandbox(conversation_id: str) -> Path:
    path = data_dir() / "chat-sandbox" / conversation_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _model_info(res: Any) -> dict[str, Any]:
    """Modèle et effort réellement utilisés, affichés sous le message (et le repli éventuel)."""
    info = {k: getattr(res, k, None) for k in ("model", "effort", "route", "fallback_from")}
    return {k: v for k, v in info.items() if v}


def _agent_name(agent: str) -> str:
    return {"GPT_CODEX": "GPT", "CLAUDE_CODE": "Claude", "GPT_IMAGE": "GPT Image"}.get(agent, agent)
