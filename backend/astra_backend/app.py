"""Assemblage des services et table des méthodes RPC exposées à l'interface."""

from __future__ import annotations

import asyncio
import inspect
import platform
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from . import __version__
from .agents import EFFORTS, ROLES, AgentTeam
from .config import data_dir, default_projects_dir, login_shell_path
from .database import Database
from .events import EventBus
from .git_manager import GitRepo
from .image_service import GPTImageAdapter, ImageServiceError
from .image_service.codex_images import generate_with_codex
from .memory import CATEGORIES, GLOBAL_SCOPE, Memory
from .orchestrator import Orchestrator, run_test_command
from .project_manager import ProjectManager
from .routing import DEFAULT_ROUTES, ROUTE_LABELS
from .security import Approvals, ProjectLocks, Secrets, SecurityError, ensure_inside

# Paramètres modifiables depuis l'interface (liste blanche).
SETTINGS_KEYS = {
    "codex.executable", "codex.model", "codex.effort", "codex.allow_write",
    "claude.executable", "claude.model", "claude.effort",
    "image.model", "image.size", "image.quality", "image.prices", "image.monthly_budget_usd", "image.base_url",
    "git.default_branch", "git.protected_branches", "git.allow_push",
    "workflow.max_cycles", "workspace.projects_dir", "security.allowed_roots", "ui.theme",
    "routing.auto", "routing.table", "image.provider",
}
# Réglages qui peuvent affaiblir la sécurité : chaque modification passe par une autorisation explicite.
SENSITIVE_SETTINGS = {
    "codex.executable", "claude.executable", "git.protected_branches", "git.allow_push", "security.allowed_roots",
    "image.base_url", "image.monthly_budget_usd", "image.prices",
}
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


_MODEL_NAME = re.compile(r"[@A-Za-z0-9][\w.:@\[\]-]{0,99}")  # avec fullmatch : ni tiret initial ni retour à la ligne


def _clean_routing_table(value: Any) -> dict[str, dict[str, str]]:
    """Ne garde que les routes connues, des noms de modèle sans espace ni tiret initial, des efforts connus."""
    if not isinstance(value, dict):
        raise RpcError("invalid", "Table de routage invalide.")
    out: dict[str, dict[str, str]] = {}
    for key, row in value.items():
        if key not in DEFAULT_ROUTES or not isinstance(row, dict):
            raise RpcError("invalid", f"Route inconnue : {key}")
        model, effort = str(row.get("model") or ""), str(row.get("effort") or "")
        if model and not _MODEL_NAME.fullmatch(model):
            raise RpcError("invalid", f"Nom de modèle invalide : {model}")
        if effort and effort not in set(EFFORTS["GPT_CODEX"]) | set(EFFORTS["CLAUDE_CODE"]):
            raise RpcError("invalid", f"Effort inconnu : {effort}")
        out[key] = {"model": model, "effort": effort}
    return out


class RpcError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class App:
    def __init__(self) -> None:
        self.shutdown_requested = asyncio.Event()
        self.bus = EventBus()
        self.db = Database(data_dir() / "astra.sqlite")
        self.secrets = Secrets()
        self.memory = Memory(self.db)
        self.projects = ProjectManager(self.db, self.memory)
        self.team = AgentTeam(self.db, self.bus)
        self.team.configure()
        self.approvals = Approvals(self.db, self.bus)
        self.locks = ProjectLocks()
        self.images = GPTImageAdapter(self.db, self.secrets)
        self.orch = Orchestrator(self.db, self.bus, self.team, self.projects, self.memory, self.approvals, self.locks)
        self.methods: dict[str, Callable[..., Any]] = self._methods()

    def request_shutdown(self) -> dict[str, Any]:
        """Demandé par la coque Tauri à la fermeture : le serveur stdio s'arrête proprement."""
        self.shutdown_requested.set()
        return {"ok": True}

    async def shutdown(self, grace_s: float = 5) -> None:
        """Coupe tous les agents (groupes de processus), laisse les missions s'arrêter, puis ferme la base.

        Les missions interrompues seront marquées « arrêtées » au prochain démarrage et pourront reprendre."""
        self.team.closing = True
        await self.team.cancel_where()
        for login in list(getattr(self.team, "_logins", {}).values()):
            try:
                await login.cancel(grace_s=1)
            except Exception:  # noqa: BLE001
                pass
        tasks = [t for t in list(self.orch._mission_tasks.values()) + list(self.orch._chat_tasks.values()) if not t.done()]
        if tasks:
            await asyncio.wait(tasks, timeout=grace_s)
        await self.team.cancel_where()  # au cas où une étape aurait relancé un agent entre-temps

    async def startup(self) -> None:
        self.orch.recover()
        self.approvals.cancel_stale()
        try:
            self.db.backup(data_dir() / "backups")
        except Exception as exc:  # noqa: BLE001
            self.bus.emit("app.warning", {"message": f"Sauvegarde impossible : {exc}"})
        # Résolution du PATH du shell en arrière-plan (lente la première fois).
        await asyncio.to_thread(login_shell_path)

    async def call(self, method: str, params: dict[str, Any] | None) -> Any:
        fn = self.methods.get(method)
        if not fn:
            raise RpcError("method_not_found", f"Méthode inconnue : {method}")
        try:
            res = fn(**(params or {}))
            if inspect.isawaitable(res):
                res = await res
            return res
        except TypeError as exc:
            raise RpcError("invalid_params", str(exc)) from None
        except (SecurityError,) as exc:
            raise RpcError("forbidden", str(exc)) from None
        except (KeyError, ValueError, ImageServiceError) as exc:
            raise RpcError("invalid", str(exc).strip("'\"")) from None
        except RpcError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise RpcError("error", str(exc)) from None

    # ------------------------------------------------------------------
    def _methods(self) -> dict[str, Callable[..., Any]]:
        o, p, t = self.orch, self.projects, self.team
        return {
            # application
            "app.info": self.info,
            "app.shutdown": self.request_shutdown,
            "app.backup": lambda: str(self.db.backup(data_dir() / "backups")),
            "settings.get": self.settings_get,
            "settings.set": self.settings_set,
            "audit.list": lambda limit=200: self.db.all("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (int(limit),)),
            "approvals.pending": self.approvals.pending,
            "approvals.decide": self.approvals.decide,
            # équipe
            "agents.status": t.statuses,
            "agents.models": t.models,
            "routing.info": self.routing_info,
            "agents.login": t.login,
            "agents.cancel_login": t.cancel_login,
            "agents.logout": t.logout,
            "agents.active": t.active,
            "agents.set_codex_write": self.set_codex_write,
            "runs.cancel": t.cancel,
            "runs.list": self.runs_list,
            "runs.events": lambda run_id: self.db.all("SELECT * FROM run_events WHERE run_id = ? ORDER BY id", (run_id,)),
            # projets
            "projects.list": p.list,
            "projects.get": self.project_get,
            "projects.create": p.create,
            "projects.open": p.open_existing,
            "projects.update": p.update,
            "projects.remove": self.project_remove,
            "projects.allowed_commands": o.allowed_commands,
            "projects.set_allowed_commands": self.set_allowed_commands,
            "projects.run_tests": self.run_tests,
            "projects.read_file": self.read_file,
            # git
            "git.status": self.git_status,
            "git.log": lambda project_id, limit=50, ref=None: p.repo(project_id).log(limit, ref),
            "git.diff": lambda project_id, base=None, target=None, path=None: p.repo(project_id).diff(base, target, path),
            "git.branches": lambda project_id: p.repo(project_id).branches(),
            "git.checkpoint": self.git_checkpoint,
            "git.checkpoints": lambda project_id: p.repo(project_id).checkpoints(),
            "git.restore": self.git_restore,
            "git.create_branch": self.git_create_branch,
            "git.switch": self.git_switch,
            "git.push": self.git_push,
            # conversations
            "conversations.list": o.conversations,
            "conversations.create": o.create_conversation,
            "conversations.rename": o.rename_conversation,
            "conversations.messages": o.messages,
            "chat.send": o.send_chat,
            "chat.stop": o.stop_chat,
            # missions
            "missions.list": o.missions,
            "missions.get": o.mission,
            "missions.start": o.start_mission,
            "missions.pause": o.pause_mission,
            "missions.resume": o.resume_mission,
            "missions.cancel": o.cancel_mission,
            "missions.relaunch": o.relaunch_mission,
            "missions.merge": o.merge_mission,
            "tasks.list": o.tasks,
            "tasks.delegate": o.delegate_task,
            # mémoire
            "memory.list": lambda scope, category=None: self.memory.list(scope, category),
            "memory.add": self.memory.add,
            "memory.remove": self.memory.remove,
            "memory.categories": lambda: list(CATEGORIES),
            # images
            "images.status": self.image_status,
            "images.set_key": self.image_set_key,
            "images.generate": self.image_generate,
            "images.edit": self.image_edit,
            "images.import": lambda project_id, source: self.images.import_reference(p.get(project_id), source),
            "images.history": self.images.history,
            "images.read": lambda project_id, path: self.images.read_base64(p.get(project_id), path),
            "images.export": lambda project_id, path, dest_dir: self.images.export(p.get(project_id), path, dest_dir),
            "images.spend": lambda: {"month_usd": self.images.month_spend(), "budget_usd": self.db.get_setting("image.monthly_budget_usd")},
        }

    # -- application ---------------------------------------------------
    def info(self) -> dict[str, Any]:
        return {"version": __version__, "python": sys.version.split()[0], "platform": platform.platform(),
                "machine": platform.machine(), "data_dir": str(data_dir()), "default_projects_dir": str(default_projects_dir()),
                "roles": ROLES, "efforts": EFFORTS, "memory_scope_global": GLOBAL_SCOPE}

    def routing_info(self) -> dict[str, Any]:
        """Table de routage : route → modèle et effort (défauts, valeurs en vigueur, libellés)."""
        r = self.team.router
        return {"auto": r.auto(), "table": r.table(), "defaults": DEFAULT_ROUTES, "labels": ROUTE_LABELS,
                "unavailable": {a: sorted(m) for a, m in r.unavailable.items()}}

    def settings_get(self) -> dict[str, Any]:
        s = self.db.all_settings()
        s.setdefault("workspace.projects_dir", str(default_projects_dir()))
        s.setdefault("workflow.max_cycles", 3)
        s.setdefault("git.protected_branches", ["main", "master"])
        s.setdefault("git.default_branch", "main")
        s.setdefault("ui.theme", "system")
        s.setdefault("routing.auto", True)
        s["image.provider"] = self.image_provider()
        s["image.configured"] = self.images.configured()
        return s

    async def settings_set(self, key: str, value: Any) -> dict[str, Any]:
        if key not in SETTINGS_KEYS:
            raise RpcError("forbidden", f"Paramètre non modifiable : {key}")
        if key == "workflow.max_cycles":
            value = max(0, min(int(value), 10))
        if key == "routing.table":
            value = _clean_routing_table(value)
        if key in ("codex.model", "claude.model") and value and not _MODEL_NAME.fullmatch(str(value)):
            raise RpcError("invalid", f"Nom de modèle invalide : {value}")
        if key in ("codex.effort", "claude.effort") and value and value not in EFFORTS["GPT_CODEX"] + EFFORTS["CLAUDE_CODE"]:
            raise RpcError("invalid", f"Effort inconnu : {value}")
        if key == "image.provider" and value not in ("codex", "api"):
            raise RpcError("invalid", "Fournisseur d'images inconnu (codex ou api).")
        if key == "codex.allow_write" and value:
            raise RpcError("forbidden", "Utilisez l'autorisation explicite pour donner l'écriture à GPT.")
        if key == "image.base_url" and value:
            url = urlparse(str(value))
            if not (url.scheme == "https" or (url.scheme == "http" and url.hostname in _LOOPBACK)) or not url.hostname:
                raise RpcError("invalid", "L'adresse de l'API d'images doit être en https (la clé API y est envoyée).")
        if key in SENSITIVE_SETTINGS:
            current = self.db.get_setting(key)
            if value != current:
                ok = await self.approvals.request("settings.security", f"Modifier le réglage « {key} »",
                                                  {"réglage": key, "avant": current, "après": value}, timeout_s=600)
                if not ok:
                    raise SecurityError("Modification refusée.")
        self.db.set_setting(key, value)
        self.db.audit("user", "settings.set", key, {})
        if key.startswith(("codex.", "claude.")):
            self.team.configure()
        if key == "workspace.projects_dir" and value:
            Path(value).expanduser().mkdir(parents=True, exist_ok=True)
        return self.settings_get()

    async def set_codex_write(self, enabled: bool) -> dict[str, Any]:
        """GPT reste en lecture seule sauf autorisation explicite de l'utilisateur."""
        if enabled:
            ok = await self.approvals.request("agent.codex_write", "Autoriser GPT (Codex) à modifier les fichiers des projets",
                                              {"sandbox": "workspace-write"}, timeout_s=600)
            if not ok:
                raise SecurityError("Autorisation refusée.")
        self.db.set_setting("codex.allow_write", bool(enabled))
        self.team.configure()
        return {"codex.allow_write": bool(enabled)}

    def runs_list(self, project_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if project_id:
            return self.db.all("SELECT * FROM runs WHERE project_id = ? ORDER BY started_at DESC LIMIT ?", (project_id, int(limit)))
        return self.db.all("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (int(limit),))

    # -- projets ---------------------------------------------------------
    def project_get(self, project_id: str) -> dict[str, Any]:
        proj = self.projects.get(project_id)
        repo = GitRepo(proj["path"])
        proj["exists"] = Path(proj["path"]).is_dir()
        proj["is_repo"] = proj["exists"] and repo.is_repo()
        proj["branch"] = repo.current_branch() if proj["is_repo"] else None
        proj["busy"] = self.locks.holder(project_id)
        return proj

    async def project_remove(self, project_id: str) -> dict[str, Any]:
        proj = self.projects.get(project_id)
        ok = await self.approvals.request("project.remove", f"Retirer « {proj['name']} » de l'application (les fichiers restent sur le disque)",
                                          {"path": proj["path"]}, timeout_s=600)
        if not ok:
            raise SecurityError("Retrait annulé.")
        self.projects.unregister(project_id)
        return {"removed": True}

    def set_allowed_commands(self, project_id: str, commands: list[str]) -> list[str]:
        self.projects.get(project_id)
        clean = [c.strip() for c in commands if c and c.strip()]
        bad = [c for c in clean if any(ch in c for ch in ";&|`$><")]
        if bad:
            raise RpcError("invalid", f"Caractères de chaînage interdits dans : {', '.join(bad)}")
        self.db.set_setting(f"project.{project_id}.allowed_commands", clean)
        self.db.audit("user", "project.allowed_commands", project_id, {"commands": clean})
        return clean

    async def run_tests(self, project_id: str) -> dict[str, Any]:
        proj = self.projects.get(project_id)
        cmd = (proj.get("test_command") or "").strip()
        if not cmd:
            raise RpcError("invalid", "Aucune commande de test configurée pour ce projet.")
        res = await run_test_command(cmd, Path(proj["path"]))
        self.db.audit("user", "project.run_tests", proj["path"], {"exit_code": res["exit_code"]})
        self.bus.emit("tests.finished", {"project_id": project_id, **res})
        return res

    def read_file(self, project_id: str, path: str, max_bytes: int = 300_000) -> dict[str, Any]:
        proj = self.projects.get(project_id)
        target = ensure_inside(Path(proj["path"]), path)
        if not target.is_file():
            raise RpcError("invalid", "Fichier introuvable.")
        raw = target.read_bytes()[:max_bytes]
        if b"\0" in raw[:4096]:
            return {"path": path, "binary": True, "size": target.stat().st_size}
        return {"path": path, "binary": False, "size": target.stat().st_size, "content": raw.decode("utf-8", "replace"),
                "truncated": target.stat().st_size > max_bytes}

    # -- git -------------------------------------------------------------
    def git_status(self, project_id: str) -> dict[str, Any]:
        repo = self.projects.repo(project_id)
        if not repo.is_repo():
            return {"is_repo": False}
        return {"is_repo": True, "branch": repo.current_branch(), "head": repo.head(), "changes": repo.status(),
                "files": repo.tree(), "remotes": repo.remotes()}

    async def git_checkpoint(self, project_id: str, label: str) -> dict[str, Any]:
        await self.locks.acquire(project_id, "checkpoint")
        try:
            cp = self.projects.repo(project_id).checkpoint(label or "checkpoint manuel")
        finally:
            self.locks.release(project_id)
        self.db.audit("user", "git.checkpoint", project_id, cp)
        return cp

    async def git_restore(self, project_id: str, tag: str) -> dict[str, Any]:
        await self.locks.acquire(project_id, "restauration")
        try:
            res = self.projects.repo(project_id).restore_checkpoint(tag)
        finally:
            self.locks.release(project_id)
        self.db.audit("user", "git.restore", project_id, {"tag": tag, **res})
        return res

    async def git_create_branch(self, project_id: str, name: str, start: str | None = None) -> dict[str, Any]:
        await self.locks.acquire(project_id, "branche")
        try:
            self.projects.repo(project_id).create_branch(name, start)
        finally:
            self.locks.release(project_id)
        self.db.audit("user", "git.branch", project_id, {"name": name})
        return {"branch": name}

    async def git_switch(self, project_id: str, name: str) -> dict[str, Any]:
        await self.locks.acquire(project_id, "changement de branche")
        try:
            self.projects.repo(project_id).switch(name)
        finally:
            self.locks.release(project_id)
        return {"branch": name}

    async def git_push(self, project_id: str, remote: str, branch: str) -> dict[str, Any]:
        if not self.db.get_setting("git.allow_push"):
            raise RpcError("forbidden", "La publication distante est désactivée dans Paramètres → Git.")
        ok = await self.approvals.request("git.push", f"Pousser {branch} vers {remote}", {"project_id": project_id})
        if not ok:
            raise SecurityError("Publication refusée.")
        out = self.projects.repo(project_id).push(remote, branch)
        self.db.audit("user", "git.push", project_id, {"remote": remote, "branch": branch})
        return {"output": out}

    # -- images ----------------------------------------------------------
    def image_set_key(self, key: str) -> dict[str, Any]:
        self.images.set_api_key(key)
        self.db.audit("user", "image.set_key", "", {"configured": bool(key.strip())})
        return {"configured": self.images.configured()}

    async def _image_budget_gate(self, prompt: str) -> None:
        if self.images.over_budget():
            ok = await self.approvals.request("image.over_budget", "Budget image du mois atteint : générer quand même ?",
                                              {"prompt": prompt[:200], "spent_usd": self.images.month_spend()}, timeout_s=600)
            if not ok:
                raise SecurityError("Génération annulée : budget atteint.")

    def image_provider(self) -> str:
        chosen = self.db.get_setting("image.provider")
        if chosen is None:  # jamais choisi : une clé d'API déjà enregistrée garde son fournisseur
            return "api" if self.images.configured() else "codex"
        return "api" if chosen == "api" else "codex"

    async def image_status(self) -> dict[str, Any]:
        """Fournisseur d'images : Codex (abonnement, par défaut) ou l'API OpenAI (clé dédiée)."""
        st = await self.images.status()
        st["provider"] = self.image_provider()
        if st["provider"] == "codex":
            codex = (await self.team.statuses()).get("GPT_CODEX", {})
            ok = codex.get("state") == "ready"
            st.update({"state": "ready" if ok else "unconfigured", "model": "Codex · image_gen", "error": None,
                       "detail": "Outil intégré de Codex, avec votre abonnement ChatGPT. Il n'est pas proposé "
                                 "sur toutes les offres : l'application le dit si Codex ne produit pas d'image."})
        return st

    async def image_generate(self, project_id: str, prompt: str, size: str = "auto", quality: str = "auto",
                             model: str | None = None, task_id: str | None = None, conversation_id: str | None = None) -> dict[str, Any]:
        return await self._image(project_id, prompt, [], size, quality, model, None, task_id, conversation_id)

    async def image_edit(self, project_id: str, prompt: str, images: list[str], size: str = "auto", quality: str = "auto",
                         model: str | None = None, parent_id: str | None = None, task_id: str | None = None,
                         conversation_id: str | None = None) -> dict[str, Any]:
        if not images:
            raise ImageServiceError("Aucune image de référence.")
        return await self._image(project_id, prompt, images, size, quality, model, parent_id, task_id, conversation_id)

    async def _image(self, project_id: str, prompt: str, refs: list[str], size: str, quality: str, model: str | None,
                     parent_id: str | None, task_id: str | None, conversation_id: str | None) -> dict[str, Any]:
        project = self.projects.get(project_id)
        self.bus.emit("image.started", {"project_id": project_id, "prompt": prompt})
        try:
            if self.image_provider() == "codex":
                row = await generate_with_codex(self.team, self.db, project, prompt, size, quality, refs, task_id,
                                                parent_id, conversation_id)
            else:
                await self._image_budget_gate(prompt)
                row = await (self.images.edit(project, prompt, refs, size, quality, model, parent_id, task_id) if refs
                             else self.images.generate(project, prompt, size, quality, model, task_id))
        finally:
            self.bus.emit("image.finished", {"project_id": project_id})
        if conversation_id:
            self.orch.add_message(conversation_id, "agent", prompt, agent="GPT_IMAGE", kind="image", payload=row)
        return row


def now() -> float:
    return time.time()
