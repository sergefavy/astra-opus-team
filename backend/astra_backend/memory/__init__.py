"""Mémoire persistante : par projet, globale, et fichier de contexte partagé ASTRA_OPUS.md."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..database import Database, new_id
from ..security import ensure_inside

GLOBAL_SCOPE = "__global__"
CATEGORIES = ("objective", "architecture", "decision", "task", "agent_history", "important_file", "report", "issue", "state", "preference", "note")

CONTEXT_FILE = "ASTRA_OPUS.md"
_AUTO_START = "<!-- ASTRA:AUTO:START -->"
_AUTO_END = "<!-- ASTRA:AUTO:END -->"


class Memory:
    def __init__(self, db: Database):
        self.db = db

    def add(self, scope: str, category: str, content: str) -> dict[str, Any]:
        if category not in CATEGORIES:
            raise ValueError(f"Catégorie inconnue : {category}")
        row = {"id": new_id("mem_"), "scope": scope, "category": category, "content": content.strip(), "created_at": time.time()}
        return self.db.insert("memory_entries", row)

    def list(self, scope: str, category: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        if category:
            return self.db.all("SELECT * FROM memory_entries WHERE scope = ? AND category = ? ORDER BY created_at DESC LIMIT ?", (scope, category, limit))
        return self.db.all("SELECT * FROM memory_entries WHERE scope = ? ORDER BY created_at DESC LIMIT ?", (scope, limit))

    def remove(self, entry_id: str) -> None:
        self.db.execute("DELETE FROM memory_entries WHERE id = ?", (entry_id,))

    def set_state(self, scope: str, content: str) -> None:
        self.db.execute("DELETE FROM memory_entries WHERE scope = ? AND category = 'state'", (scope,))
        self.add(scope, "state", content)

    def digest(self, project: dict[str, Any], max_chars: int = 6000) -> str:
        """Résumé injecté dans les consignes des agents. Pas de mélange entre projets."""
        scope = project["id"]
        lines = [f"Projet : {project['name']}", f"Description : {project.get('description') or '—'}"]
        for cat, title in (("objective", "Objectifs"), ("architecture", "Architecture"), ("decision", "Décisions"),
                           ("issue", "Problèmes connus"), ("important_file", "Fichiers importants"), ("state", "État actuel")):
            items = self.list(scope, cat, limit=15)
            if items:
                lines.append(f"\n{title} :")
                lines += [f"- {i['content'][:500]}" for i in reversed(items)]
        prefs = self.list(GLOBAL_SCOPE, "preference", limit=20)
        if prefs:
            lines.append("\nPréférences générales de l'utilisateur :")
            lines += [f"- {p['content'][:300]}" for p in reversed(prefs)]
        text = "\n".join(lines)
        return text if len(text) <= max_chars else text[: max_chars - 20] + "\n… (tronqué)"


def context_template(project: dict[str, Any]) -> str:
    return f"""# {project['name']} — contexte partagé ASTRA-OPUS TEAM

Ce fichier est lu par tous les agents de l'équipe avant chaque mission.
Vous pouvez modifier librement tout ce qui est hors du bloc automatique.

## But du projet

{project.get('description') or 'À compléter.'}

## Rôles

| Agent | Identité | Responsabilités | Droits |
|---|---|---|---|
| GPT (Codex CLI) | Architecte, stratège | Analyse, architecture, découpage en tâches, revue des résultats | Lecture seule du dépôt |
| Claude (Claude Code CLI) | Ingénieur logiciel principal | Code, tests, débogage, documentation, rapports | Écriture dans le dépôt, commandes autorisées seulement |
| GPT Image | Designer visuel | Images, maquettes, illustrations, assets | Écrit dans `assets/images/` |
| Orchestrateur | Coordination | Tâches, branches, checkpoints, historique | — |

## Conventions

- Une mission = une branche `astra/mission-…`. Un checkpoint Git après chaque tâche.
- Les échanges entre agents suivent des contrats JSON validés (DEVELOPMENT_REQUEST, DEVELOPMENT_REPORT, REVIEW).
- Claude signale à GPT tout problème de conception dans `design_issues` plutôt que de changer l'architecture seul.
- Aucun agent ne publie, ne déploie ni ne pousse vers un dépôt distant.

## Contraintes

À compléter (langages, plateformes, normes, performances…).

{_AUTO_START}
{_AUTO_END}
"""


def write_context_file(root: Path, project: dict[str, Any], auto_section: str | None = None) -> Path:
    path = ensure_inside(root, CONTEXT_FILE)  # un lien symbolique ne doit pas faire écrire hors du projet
    text = path.read_text(encoding="utf-8") if path.exists() else context_template(project)
    if auto_section is not None:
        block = f"{_AUTO_START}\n## Décisions et état (mis à jour par l'orchestrateur)\n\n{auto_section.strip()}\n{_AUTO_END}"
        if _AUTO_START in text and _AUTO_END in text:
            head, _, rest = text.partition(_AUTO_START)
            _, _, tail = rest.partition(_AUTO_END)
            text = head + block + tail
        else:
            text = text.rstrip() + "\n\n" + block + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def read_context_file(root: Path, max_chars: int = 12000) -> str:
    path = root / CONTEXT_FILE
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    return text[:max_chars]
