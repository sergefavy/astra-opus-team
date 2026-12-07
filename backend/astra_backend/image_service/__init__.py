"""GPTImageAdapter — connecteur image OpenAI, indépendant de Codex CLI.

- Clé API propre à ce connecteur, saisie par l'utilisateur dans les paramètres
  et rangée dans le trousseau du système (jamais dans la base ni en clair).
- Les modèles proposés sont ceux que l'API renvoie pour ce compte.
- Les jetons consommés sont enregistrés ; le coût est estimé à partir des tarifs
  que l'utilisateur saisit (aucun tarif inventé), et un budget mensuel peut
  imposer une autorisation explicite.
"""

from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from ..database import Database, new_id
from ..security import Secrets, ensure_inside

SECRET_NAME = "openai-image-api-key"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-image-2"
IMAGES_DIR = Path("assets") / "images"


class ImageServiceError(RuntimeError):
    pass


class GPTImageAdapter:
    agent = "GPT_IMAGE"
    display_name = "GPT Image"

    def __init__(self, db: Database, secrets: Secrets):
        self.db, self.secrets = db, secrets

    # -- configuration -------------------------------------------------------
    @property
    def base_url(self) -> str:
        return (self.db.get_setting("image.base_url") or DEFAULT_BASE_URL).rstrip("/")

    @property
    def model(self) -> str:
        return self.db.get_setting("image.model") or DEFAULT_MODEL

    def configured(self) -> bool:
        return self.secrets.has(SECRET_NAME)

    def set_api_key(self, key: str) -> None:
        key = key.strip()
        if not key:
            self.secrets.delete(SECRET_NAME)
            return
        self.secrets.set(SECRET_NAME, key)

    def _key(self) -> str:
        key = self.secrets.get(SECRET_NAME)
        if not key:
            raise ImageServiceError("GPT Image n'est pas configuré : ajoutez une clé API OpenAI dans Paramètres → GPT Image.")
        return key

    # -- HTTP -----------------------------------------------------------------
    def _request(self, method: str, path: str, body: bytes | None = None, content_type: str | None = None, timeout: float = 300) -> dict[str, Any]:
        req = urllib.request.Request(f"{self.base_url}{path}", data=body, method=method)
        req.add_header("Authorization", f"Bearer {self._key()}")
        if content_type:
            req.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — URL https configurée
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            try:
                detail = json.loads(detail).get("error", {}).get("message", detail)
            except ValueError:
                pass
            raise ImageServiceError(f"API image ({exc.code}) : {detail[:500]}") from None
        except urllib.error.URLError as exc:
            raise ImageServiceError(f"API image injoignable : {exc.reason}") from None

    async def status(self) -> dict[str, Any]:
        st = {"agent": self.agent, "display_name": self.display_name, "configured": self.configured(),
              "model": self.model, "models": [], "state": "unconfigured", "error": None}
        if not st["configured"]:
            return st
        try:
            st["models"] = await self.list_models()
            st["state"] = "ready"
        except ImageServiceError as exc:
            st["state"], st["error"] = "error", str(exc)
        return st

    async def list_models(self) -> list[str]:
        data = await asyncio.to_thread(self._request, "GET", "/models", None, None, 30)
        ids = sorted(m.get("id", "") for m in data.get("data", []))
        return [i for i in ids if "image" in i]

    # -- coût et budget -------------------------------------------------------
    def estimate_cost(self, model: str, usage: dict[str, Any]) -> float | None:
        prices = (self.db.get_setting("image.prices") or {}).get(model)
        if not prices or not usage:
            return None
        inp = usage.get("input_tokens", 0) or 0
        out = usage.get("output_tokens", 0) or 0
        return round(inp / 1e6 * float(prices.get("input_per_mtok", 0)) + out / 1e6 * float(prices.get("output_per_mtok", 0)), 6)

    def month_spend(self) -> float:
        start = time.mktime(time.strptime(time.strftime("%Y-%m-01"), "%Y-%m-%d"))
        row = self.db.one("SELECT COALESCE(SUM(cost_usd), 0) AS s FROM images WHERE created_at >= ?", (start,))
        return float(row["s"] if row else 0)

    def over_budget(self) -> bool:
        budget = self.db.get_setting("image.monthly_budget_usd")
        return bool(budget) and self.month_spend() >= float(budget)

    # -- génération -----------------------------------------------------------
    async def generate(self, project: dict[str, Any], prompt: str, size: str = "auto", quality: str = "auto",
                       model: str | None = None, task_id: str | None = None) -> dict[str, Any]:
        model = model or self.model
        body = json.dumps({"model": model, "prompt": prompt, "size": size, "quality": quality, "n": 1}).encode()
        data = await asyncio.to_thread(self._request, "POST", "/images/generations", body, "application/json")
        return self._store(project, data, prompt, model, size, quality, task_id, None)

    async def edit(self, project: dict[str, Any], prompt: str, image_paths: list[str], size: str = "auto",
                   quality: str = "auto", model: str | None = None, parent_id: str | None = None,
                   task_id: str | None = None) -> dict[str, Any]:
        if not image_paths:
            raise ImageServiceError("Aucune image de référence.")
        model = model or self.model
        root = Path(project["path"])
        files = []
        for p in image_paths:
            path = ensure_inside(root, p)  # seules les images du projet partent vers l'API
            if not path.is_file():
                raise ImageServiceError(f"Image introuvable : {p}")
            files.append(path)
        fields = {"model": model, "prompt": prompt, "size": size, "quality": quality, "n": "1"}
        body, ctype = _multipart(fields, [("image[]", f) for f in files])
        data = await asyncio.to_thread(self._request, "POST", "/images/edits", body, ctype)
        return self._store(project, data, prompt, model, size, quality, task_id, parent_id)

    def import_reference(self, project: dict[str, Any], source: str) -> dict[str, Any]:
        src = Path(source).expanduser()
        if not src.is_file() or (mimetypes.guess_type(src.name)[0] or "").split("/")[0] != "image":
            raise ImageServiceError("Fichier image invalide.")
        dest_dir = Path(project["path"]) / IMAGES_DIR / "references"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{uuid.uuid4().hex[:8]}-{src.name}"
        dest.write_bytes(src.read_bytes())
        row = {"id": new_id("img_"), "project_id": project["id"], "task_id": None, "parent_id": None, "prompt": f"Référence importée : {src.name}",
               "model": "import", "size": "", "quality": "", "path": dest.relative_to(project["path"]).as_posix(), "usage": {}, "cost_usd": 0, "created_at": time.time()}
        self.db.insert("images", row)
        return row

    def _store(self, project: dict[str, Any], data: dict[str, Any], prompt: str, model: str, size: str, quality: str,
               task_id: str | None, parent_id: str | None) -> dict[str, Any]:
        items = data.get("data") or []
        if not items or not items[0].get("b64_json"):
            raise ImageServiceError("Réponse de l'API sans image.")
        raw = base64.b64decode(items[0]["b64_json"])
        dest_dir = Path(project["path"]) / IMAGES_DIR
        dest_dir.mkdir(parents=True, exist_ok=True)
        image_id = new_id("img_")
        ext = (data.get("output_format") or "png").lower()
        dest = dest_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{image_id[4:]}.{ext}"
        dest.write_bytes(raw)
        usage = data.get("usage") or {}
        row = {"id": image_id, "project_id": project["id"], "task_id": task_id, "parent_id": parent_id, "prompt": prompt,
               "model": model, "size": data.get("size") or size, "quality": data.get("quality") or quality,
               "path": dest.relative_to(project["path"]).as_posix(), "usage": usage,
               "cost_usd": self.estimate_cost(model, usage), "created_at": time.time()}
        self.db.insert("images", row)
        self.db.audit("GPT_IMAGE", "image.create", row["path"], {"model": model, "usage": usage})
        return row

    def history(self, project_id: str) -> list[dict[str, Any]]:
        return self.db.all("SELECT * FROM images WHERE project_id = ? ORDER BY created_at DESC", (project_id,))

    def read_base64(self, project: dict[str, Any], rel_path: str) -> dict[str, str]:
        path = ensure_inside(Path(project["path"]), rel_path)
        mime = mimetypes.guess_type(path.name)[0] or "image/png"
        return {"mime": mime, "data": base64.b64encode(path.read_bytes()).decode()}

    def export(self, project: dict[str, Any], rel_path: str, dest_dir: str) -> str:
        src = ensure_inside(Path(project["path"]), rel_path)
        dest = Path(dest_dir).expanduser()
        if not dest.is_dir():
            raise ImageServiceError("Dossier d'export introuvable.")
        out = dest / src.name
        out.write_bytes(src.read_bytes())
        return str(out)


def _multipart(fields: dict[str, str], files: list[tuple[str, Path]]) -> tuple[bytes, str]:
    boundary = f"----astra{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    for name, path in files:
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{path.name}"\r\nContent-Type: {mime}\r\n\r\n'.encode())
        parts.append(path.read_bytes() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"
