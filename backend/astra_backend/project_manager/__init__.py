"""Projets : un espace de travail indépendant = un dossier + un dépôt Git."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from ..database import Database, new_id
from ..git_manager import GitRepo
from ..memory import CONTEXT_FILE, Memory, write_context_file
from ..security import SecurityError, validate_project_dir

_GITIGNORE = """.DS_Store
Thumbs.db
"""


def _slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "-", name.strip()).strip("-")
    return s[:60] or "projet"


class ProjectManager:
    def __init__(self, db: Database, memory: Memory):
        self.db, self.memory = db, memory

    def allowed_roots(self) -> list[str] | None:
        roots = self.db.get_setting("security.allowed_roots")
        return roots or None

    def list(self) -> list[dict[str, Any]]:
        return self.db.all("SELECT * FROM projects WHERE archived = 0 ORDER BY updated_at DESC")

    def get(self, project_id: str) -> dict[str, Any]:
        p = self.db.get("projects", project_id)
        if not p:
            raise KeyError(f"Projet introuvable : {project_id}")
        return p

    def create(self, name: str, parent_dir: str, description: str = "", init_git: bool = True) -> dict[str, Any]:
        parent = validate_project_dir(parent_dir, self.allowed_roots())
        root = parent / _slug(name)
        if root.exists() and any(root.iterdir()):
            raise SecurityError(f"Le dossier existe déjà et n'est pas vide : {root}. Utilisez « Ouvrir un dépôt existant ».")
        root.mkdir(parents=True, exist_ok=True)
        repo = GitRepo(root)
        if init_git and not repo.is_repo():
            repo.init(self.db.get_setting("git.default_branch", "main"))
        project = self._register(name, root, description)
        write_context_file(root, project)
        (root / ".gitignore").write_text(_GITIGNORE, encoding="utf-8")
        (root / "README.md").write_text(f"# {name}\n\n{description}\n", encoding="utf-8")
        if init_git:
            repo.commit_all(f"chore: initialisation du projet {name} (ASTRA-OPUS TEAM)")
            self.db.update("projects", "id", project["id"], {"base_branch": repo.current_branch()})
        self.db.audit("user", "project.create", str(root), {"name": name})
        return self.get(project["id"])

    def open_existing(self, path: str, name: str | None = None, description: str = "", init_git: bool = False) -> dict[str, Any]:
        root = validate_project_dir(path, self.allowed_roots())
        existing = self.db.one("SELECT * FROM projects WHERE path = ?", (str(root),))
        if existing:
            self.db.update("projects", "id", existing["id"], {"archived": 0, "updated_at": time.time()})
            return self.get(existing["id"])
        repo = GitRepo(root)
        if not repo.is_repo():
            if not init_git:
                raise SecurityError("Ce dossier n'est pas un dépôt Git. Cochez « Initialiser Git » pour en créer un.")
            repo.init(self.db.get_setting("git.default_branch", "main"))
        project = self._register(name or root.name, root, description)
        if not (root / CONTEXT_FILE).exists():
            # Fichier de contexte créé mais pas commité : l'utilisateur décide.
            write_context_file(root, project)
        self.db.update("projects", "id", project["id"], {"base_branch": repo.current_branch()})
        self.db.audit("user", "project.open", str(root), {})
        return self.get(project["id"])

    def _register(self, name: str, root: Path, description: str) -> dict[str, Any]:
        now = time.time()
        project = {"id": new_id("prj_"), "name": name, "path": str(root), "description": description,
                   "base_branch": None, "test_command": "", "created_at": now, "updated_at": now, "archived": 0}
        self.db.insert("projects", project)
        if description:
            self.memory.add(project["id"], "objective", description)
        return project

    def update(self, project_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        allowed = {k: v for k, v in changes.items() if k in ("name", "description", "test_command", "base_branch")}
        allowed["updated_at"] = time.time()
        self.db.update("projects", "id", project_id, allowed)
        return self.get(project_id)

    def unregister(self, project_id: str) -> None:
        """Retire le projet de l'application. Les fichiers sur le disque ne sont jamais supprimés."""
        self.db.update("projects", "id", project_id, {"archived": 1, "updated_at": time.time()})

    def touch(self, project_id: str) -> None:
        self.db.update("projects", "id", project_id, {"updated_at": time.time()})

    def repo(self, project_id: str) -> GitRepo:
        return GitRepo(self.get(project_id)["path"])
