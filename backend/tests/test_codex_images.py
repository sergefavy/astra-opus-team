"""Génération d'images par l'outil intégré de Codex (abonnement ChatGPT, sans clé d'API)."""

import json
import os
from pathlib import Path

import pytest

from astra_backend.image_service import ImageServiceError
from astra_backend.image_service.codex_images import new_images


async def test_codex_image_is_copied_into_project(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_IMAGE", "1")
    p = app.projects.create("ImgCodex", str(env["workspace"]))
    conv = app.orch.create_conversation(p["id"])
    assert (await app.image_status())["provider"] == "codex"
    row = await app.image_generate(p["id"], "un logo rond", conversation_id=conv["id"])
    path = Path(p["path"]) / row["path"]
    assert row["path"].startswith("assets/images/") and path.read_bytes().startswith(b"\x89PNG")
    assert row["model"] == "codex:gpt-9-astra" and row["cost_usd"] == 0  # route gpt.image : le plus fort du compte
    assert [m for m in app.orch.messages(conv["id"]) if m["kind"] == "image"]
    assert app.images.history(p["id"])[0]["id"] == row["id"]
    argv = json.loads((env["state"] / "codex-last-argv.json").read_text())
    assert "--disable" not in argv  # la compétence imagegen (plugins) reste disponible
    assert argv[argv.index("-c") + 1] == 'sandbox_mode="read-only"'


async def test_codex_without_image_tool_says_so(app, env):
    p = app.projects.create("ImgFree", str(env["workspace"]))
    with pytest.raises(ImageServiceError, match="pas proposé pour ce modèle ou cette offre"):
        await app.image_generate(p["id"], "un logo")
    assert app.images.history(p["id"]) == []


async def test_codex_image_quota_is_explained(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_QUOTA", "1")
    p = app.projects.create("ImgQuota", str(env["workspace"]))
    with pytest.raises(ImageServiceError, match="Quota de Codex"):
        await app.image_generate(p["id"], "un logo")


async def test_codex_edit_refuses_images_outside_project(app, env, tmp_path):
    p = app.projects.create("ImgRef", str(env["workspace"]))
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"\x89PNG")
    with pytest.raises(Exception):
        await app.image_edit(p["id"], "en bleu", [str(outside)])


def test_new_images_reads_only_this_thread(tmp_path):
    root = tmp_path / "generated_images"
    (root / "fil-a").mkdir(parents=True)
    (root / "autre-codex").mkdir()
    (root / "fil-a" / "exec-1.png").write_bytes(b"x")
    (root / "autre-codex" / "exec-2.png").write_bytes(b"x")  # image d'une autre session Codex ouverte
    (root / "fil-a" / "notes.txt").write_text("x")
    since = os.path.getmtime(root / "fil-a" / "exec-1.png") - 0.5
    assert [f.name for f in new_images(since, "fil-a", tmp_path)] == ["exec-1.png"]
    assert new_images(since, None, tmp_path) == []
    assert new_images(since + 3600, "fil-a", tmp_path) == []  # ancienne image : ignorée


async def test_existing_api_key_keeps_api_provider(app):
    app.image_set_key("sk-test")
    assert app.image_provider() == "api"  # réglage jamais choisi + clé déjà enregistrée : rien ne change
    app.db.set_setting("image.provider", "codex")
    assert app.image_provider() == "codex"


async def test_cancelled_codex_image_is_reported_as_cancelled(app, env, monkeypatch):
    from astra_backend.cli_adapters import RunResult

    async def cancelled(*a, **k):
        return "run_x", RunResult(ok=False, exit_code=None, session_id=None, text="", structured=None, usage={},
                                  error="Interrompu par l'utilisateur.", cancelled=True)
    monkeypatch.setattr(app.team, "run", cancelled)
    p = app.projects.create("ImgCancel", str(env["workspace"]))
    with pytest.raises(ImageServiceError, match="annulée"):
        await app.image_generate(p["id"], "un logo")
