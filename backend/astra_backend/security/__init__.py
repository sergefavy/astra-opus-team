"""Sécurité : contrôle des répertoires, autorisations explicites, secrets, verrous."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path
from typing import Any

from ..database import Database, new_id
from ..events import EventBus

# Actions qui exigent toujours une autorisation explicite de l'utilisateur.
SENSITIVE_ACTIONS = {
    "git.merge_protected": "Fusion vers une branche protégée",
    "git.push": "Publication vers un dépôt distant",
    "project.remove": "Retrait d'un projet de l'application",
    "agent.codex_write": "Autoriser GPT à modifier des fichiers",
    "image.over_budget": "Génération d'image au-delà du budget",
}


class SecurityError(PermissionError):
    pass


def _forbidden_roots() -> list[Path]:
    roots = [Path("/"), Path.home()]
    if sys.platform == "darwin":
        roots += [Path(p) for p in ("/System", "/Library", "/Applications", "/usr", "/bin", "/sbin", "/etc", "/private")]
        roots += [Path.home() / "Library"]
    elif os.name == "nt":
        sysdrive = Path(os.environ.get("SystemDrive", "C:") + "\\")
        roots += [sysdrive, Path(os.environ.get("WINDIR", r"C:\Windows")), Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
                  Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")), Path(os.environ.get("APPDATA", sysdrive))]
    else:
        roots += [Path(p) for p in ("/usr", "/bin", "/sbin", "/etc", "/var", "/boot", "/proc", "/sys")]
    return [r.resolve() for r in roots]


def validate_project_dir(path: str | Path, allowed_roots: list[str] | None = None, must_exist: bool = True) -> Path:
    """Refuse les dossiers système, le dossier personnel lui-même et tout ce qui sort des racines autorisées."""
    p = Path(path).expanduser()
    if not p.is_absolute():
        raise SecurityError("Le chemin du projet doit être absolu.")
    resolved = p.resolve()
    if must_exist and not resolved.is_dir():
        raise SecurityError(f"Dossier introuvable : {resolved}")
    for root in _forbidden_roots():
        if resolved == root:
            raise SecurityError(f"Dossier refusé (système ou trop large) : {resolved}")
    for root in _forbidden_roots():
        if root in (Path("/").resolve(), Path.home().resolve()):
            continue
        if root in resolved.parents and not _under_any(resolved, allowed_roots):
            raise SecurityError(f"Dossier refusé (zone système) : {resolved}")
    if allowed_roots and not _under_any(resolved, allowed_roots):
        raise SecurityError(f"Dossier hors des répertoires de travail autorisés : {resolved}")
    return resolved


def _under_any(path: Path, roots: list[str] | None) -> bool:
    for r in roots or []:
        root = Path(r).expanduser().resolve()
        if path == root or root in path.parents:
            return True
    return False


def ensure_inside(base: Path, candidate: str | Path) -> Path:
    """Chemin relatif au projet, sans sortie par `..` ni lien symbolique."""
    target = (base / candidate).resolve()
    if target != base.resolve() and base.resolve() not in target.parents:
        raise SecurityError(f"Chemin hors du projet : {candidate}")
    return target


class Approvals:
    """Demandes d'autorisation explicites, tranchées par l'utilisateur dans l'interface."""

    def __init__(self, db: Database, bus: EventBus):
        self.db, self.bus = db, bus
        self._waiters: dict[str, asyncio.Future[bool]] = {}

    async def request(self, action: str, summary: str, details: dict[str, Any] | None = None, timeout_s: float = 3600) -> bool:
        if action not in SENSITIVE_ACTIONS:
            raise SecurityError(f"Action inconnue : {action}")
        approval_id = new_id("apr_")
        row = {"id": approval_id, "ts": time.time(), "action": action, "summary": summary, "details": details or {}, "status": "pending"}
        self.db.insert("approvals", row)
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._waiters[approval_id] = fut
        self.bus.emit("approval.requested", {**row, "label": SENSITIVE_ACTIONS[action]})
        try:
            approved = await asyncio.wait_for(fut, timeout=timeout_s)
        except asyncio.TimeoutError:
            approved = False
            self.db.update("approvals", "id", approval_id, {"status": "expired", "decided_at": time.time()})
        finally:
            self._waiters.pop(approval_id, None)
        self.db.audit("user", f"approval.{'granted' if approved else 'denied'}", action, {"approval_id": approval_id, "summary": summary})
        return approved

    def decide(self, approval_id: str, approved: bool) -> None:
        fut = self._waiters.get(approval_id)
        if not fut or fut.done():
            raise SecurityError("Cette demande d'autorisation n'est plus en attente.")
        self.db.update("approvals", "id", approval_id, {"status": "approved" if approved else "denied", "decided_at": time.time()})
        fut.set_result(approved)
        self.bus.emit("approval.decided", {"id": approval_id, "approved": approved})

    def pending(self) -> list[dict[str, Any]]:
        rows = self.db.all("SELECT * FROM approvals WHERE status = 'pending' ORDER BY ts")
        return [{**r, "label": SENSITIVE_ACTIONS.get(r["action"], r["action"])} for r in rows if r["id"] in self._waiters]

    def cancel_stale(self) -> None:
        self.db.execute("UPDATE approvals SET status = 'expired' WHERE status = 'pending'")


class Secrets:
    """Secrets propres à l'application (clé du connecteur image), dans le trousseau du système.

    Les jetons de Codex et de Claude Code ne sont jamais lus : ces outils gèrent
    eux-mêmes leur connexion.
    """

    SERVICE = "astra-opus-team"

    def __init__(self) -> None:
        self._memory: dict[str, str] = {}
        self.backend = "keyring"
        if os.environ.get("ASTRA_SECRETS_IN_MEMORY") == "1":  # tests uniquement
            self.backend = "memory"

    def set(self, name: str, value: str) -> None:
        if self.backend == "memory":
            self._memory[name] = value
            return
        import keyring
        keyring.set_password(self.SERVICE, name, value)

    def get(self, name: str) -> str | None:
        if self.backend == "memory":
            return self._memory.get(name)
        import keyring
        try:
            return keyring.get_password(self.SERVICE, name)
        except Exception:  # noqa: BLE001 — trousseau indisponible
            return None

    def delete(self, name: str) -> None:
        if self.backend == "memory":
            self._memory.pop(name, None)
            return
        import keyring
        try:
            keyring.delete_password(self.SERVICE, name)
        except Exception:  # noqa: BLE001
            pass

    def has(self, name: str) -> bool:
        return bool(self.get(name))


class ProjectLocks:
    """Un seul agent écrivain à la fois par projet : pas de modifications concurrentes incompatibles."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._holders: dict[str, str] = {}

    def lock(self, project_id: str) -> asyncio.Lock:
        return self._locks.setdefault(project_id, asyncio.Lock())

    def holder(self, project_id: str) -> str | None:
        lock = self._locks.get(project_id)
        return self._holders.get(project_id) if lock and lock.locked() else None

    async def acquire(self, project_id: str, holder: str, wait: bool = False) -> None:
        lock = self.lock(project_id)
        if lock.locked() and not wait:
            raise SecurityError(f"Projet occupé par : {self._holders.get(project_id, 'un autre agent')}.")
        await lock.acquire()
        self._holders[project_id] = holder

    def release(self, project_id: str) -> None:
        lock = self._locks.get(project_id)
        if lock and lock.locked():
            self._holders.pop(project_id, None)
            lock.release()
