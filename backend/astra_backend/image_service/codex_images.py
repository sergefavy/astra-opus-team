"""Génération d'images par l'outil intégré de Codex (`image_gen`), avec l'abonnement ChatGPT et sans clé d'API.

Codex enregistre chaque image dans `$CODEX_HOME/generated_images/<thread_id>/` (relevé sur une vraie session,
offre Plus, octobre 2026). On la recopie dans `assets/images/` du projet. Selon le modèle et l'offre, l'outil
peut être absent (constaté sur l'offre gratuite avec gpt-6-luna en décembre 2026) : on le dit clairement.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any

from ..cli_adapters import RunRequest
from ..cli_adapters.codex import codex_home
from ..database import Database, new_id
from ..security import ensure_inside
from . import IMAGES_DIR, ImageServiceError

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
UNAVAILABLE_MARK = "IMAGE_TOOL_UNAVAILABLE"


def image_prompt(prompt: str, size: str, quality: str, refs: list[str]) -> str:
    lines = [
        "Génère l'image demandée avec ton outil intégré de génération d'images (image_gen).",
        "N'écris, ne crée et ne modifie aucun fichier du dépôt : l'application récupère l'image elle-même.",
        f"Si aucun outil de génération d'images n'est disponible, réponds seulement : {UNAVAILABLE_MARK}",
        "",
        "Demande :",
        prompt.strip(),
    ]
    if size and size != "auto":
        lines.append(f"Format souhaité : {size}.")
    if quality and quality != "auto":
        lines.append(f"Qualité souhaitée : {quality}.")
    if refs:
        lines.append("Images de référence (à modifier ou à suivre), chemins relatifs au dépôt :")
        lines += [f"- {r}" for r in refs]
    lines.append("Quand l'image est générée, réponds en une phrase.")
    return "\n".join(lines)


def new_images(since: float, thread_id: str | None, home: Path | None = None) -> list[Path]:
    """Images écrites par Codex depuis `since`, dans le dossier du fil de cet appel seulement.

    Sans identifiant de fil, aucune image : un autre Codex ouvert sur la machine (application de bureau)
    écrit au même endroit, et ses images ne doivent pas arriver dans le projet."""
    root = (home or codex_home()) / "generated_images"
    if not thread_id or not (root / thread_id).is_dir():
        return []
    dirs = [root / thread_id]
    found = [f for d in dirs for f in d.iterdir()
             if f.is_file() and f.suffix.lower() in IMAGE_EXTS and f.stat().st_mtime >= since - 1]
    return sorted(found, key=lambda f: f.stat().st_mtime)


async def generate_with_codex(team: Any, db: Database, project: dict[str, Any], prompt: str, size: str = "auto",
                              quality: str = "auto", refs: list[str] | None = None, task_id: str | None = None,
                              parent_id: str | None = None, conversation_id: str | None = None) -> dict[str, Any]:
    from ..agents import RunContext

    refs = refs or []
    root = Path(project["path"])
    for r in refs:
        if not ensure_inside(root, r).is_file():  # seules les images du projet sont citées
            raise ImageServiceError(f"Image introuvable : {r}")
    started = time.time()
    req = RunRequest(prompt=image_prompt(prompt, size, quality, refs), cwd=root, mode="image")
    _, res = await team.run("GPT_CODEX", req, RunContext(conversation_id, project["id"], None, task_id, "image"))
    if res.cancelled:
        raise ImageServiceError("Génération annulée.")
    if res.quota_reached:
        raise ImageServiceError("Quota de Codex atteint : réessayez après sa réinitialisation, "
                                "ou passez par la clé d'API dans Paramètres → GPT Image.")
    files = new_images(started, res.session_id)
    if not files:
        said = (res.text or res.error or "").strip()
        why = ("l'outil de génération d'images de Codex n'est pas proposé pour ce modèle ou cette offre"
               if UNAVAILABLE_MARK in said or not res.error else f"Codex a échoué : {said[:300]}")
        raise ImageServiceError(
            f"Aucune image produite : {why}. Sur l'offre gratuite, Codex n'a pas cet outil ; avec une offre "
            f"ChatGPT payante (Plus, Pro) il est inclus. Sinon : Paramètres → GPT Image → fournisseur « Clé d'API ».")
    dest_dir = root / IMAGES_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for f in files:
        image_id = new_id("img_")
        dest = dest_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{image_id[4:]}{f.suffix.lower()}"
        shutil.copyfile(f, dest)
        row = {"id": image_id, "project_id": project["id"], "task_id": task_id, "parent_id": parent_id, "prompt": prompt,
               "model": f"codex:{res.model or 'défaut'}", "size": size, "quality": quality,
               "path": dest.relative_to(root).as_posix(), "usage": res.usage, "cost_usd": 0.0, "created_at": time.time()}
        db.insert("images", row)
        db.audit("GPT_CODEX", "image.create", row["path"], {"model": row["model"], "source": "codex image_gen"})
        rows.append(row)
    return {**rows[-1], "count": len(rows), "all": [r["path"] for r in rows]}
