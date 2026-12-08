"""Connecteur image (serveur HTTP local simulé) et protocole RPC du backend."""

import asyncio
import base64
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from astra_backend.image_service import ImageServiceError

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()


class FakeOpenAI(BaseHTTPRequestHandler):
    calls: list = []

    def log_message(self, *a):
        pass

    def _reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        FakeOpenAI.calls.append(("GET", self.path, self.headers.get("Authorization")))
        self._reply(200, {"data": [{"id": "gpt-image-2"}, {"id": "gpt-text"}]})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        FakeOpenAI.calls.append(("POST", self.path, self.headers.get("Content-Type"), body[:200]))
        if self.headers.get("Authorization") != "Bearer sk-test":
            return self._reply(401, {"error": {"message": "bad key"}})
        self._reply(200, {"data": [{"b64_json": PNG}], "usage": {"input_tokens": 50, "output_tokens": 1000}, "output_format": "png"})


@pytest.fixture
def fake_api():
    srv = HTTPServer(("127.0.0.1", 0), FakeOpenAI)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    FakeOpenAI.calls = []
    yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    srv.shutdown()


async def test_image_generation_saved_in_project_with_cost(app, env, fake_api):
    p = app.projects.create("Img", str(env["workspace"]))
    st = await app.images.status()
    assert st["state"] == "unconfigured"
    with pytest.raises(ImageServiceError):
        await app.images.generate(p, "un logo")
    app.db.set_setting("image.base_url", fake_api)
    app.db.set_setting("image.provider", "api")  # fournisseur par défaut : Codex ; ici, la clé d'API
    app.image_set_key("sk-test")
    st = await app.images.status()
    assert st["state"] == "ready" and st["models"] == ["gpt-image-2"]
    app.db.set_setting("image.prices", {"gpt-image-2": {"input_per_mtok": 10, "output_per_mtok": 40}})
    conv = app.orch.create_conversation(p["id"])
    row = await app.image_generate(p["id"], "un logo", conversation_id=conv["id"])
    assert (Path(p["path"]) / row["path"]).read_bytes().startswith(b"\x89PNG")
    assert row["path"].startswith("assets/images/") and row["cost_usd"] == pytest.approx(0.0405)
    assert app.orch.messages(conv["id"])[-1]["agent"] == "GPT_IMAGE"
    edited = await app.image_edit(p["id"], "en bleu", [row["path"]], parent_id=row["id"])
    assert edited["parent_id"] == row["id"]
    assert any(c[1] == "/v1/images/edits" and c[2].startswith("multipart/form-data") for c in FakeOpenAI.calls)
    # Budget dépassé → autorisation explicite exigée.
    app.db.set_setting("image.monthly_budget_usd", 0.01)
    gen = asyncio.create_task(app.image_generate(p["id"], "encore"))
    from conftest import wait_for
    await wait_for(lambda: app.approvals.pending())
    app.approvals.decide(app.approvals.pending()[0]["id"], False)
    with pytest.raises(Exception):
        await gen
    # La clé n'est jamais stockée dans la base.
    assert "sk-test" not in json.dumps(app.db.all_settings())


async def test_rpc_stdio_protocol(env):
    backend = Path(__file__).resolve().parents[1]
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "astra_backend", cwd=str(backend),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env={**os.environ},
    )

    async def read_until(pred):
        while True:
            line = await asyncio.wait_for(proc.stdout.readline(), 30)
            assert line, "le backend s'est arrêté"
            msg = json.loads(line)
            if msg.get("event") == "approval.requested":
                # Réglage de sécurité : l'utilisateur doit l'autoriser explicitement.
                assert msg["data"]["action"] == "settings.security"
                proc.stdin.write((json.dumps({"id": "apr", "method": "approvals.decide",
                                              "params": {"approval_id": msg["data"]["id"], "approved": True}}) + "\n").encode())
                await proc.stdin.drain()
            if pred(msg):
                return msg

    ready = await read_until(lambda m: m.get("event") == "app.ready")
    assert ready["data"]["version"]
    for i, (method, params) in enumerate([("settings.set", {"key": "security.allowed_roots", "value": [str(env["tmp"])]}),
                                          ("projects.create", {"name": "Rpc", "parent_dir": str(env["workspace"])}),
                                          ("settings.set", {"key": "codex.allow_write", "value": True}),
                                          ("unknown.method", {})], start=1):
        env["workspace"].mkdir(exist_ok=True)
        proc.stdin.write((json.dumps({"id": i, "method": method, "params": params}) + "\n").encode())
        await proc.stdin.drain()
        res = await read_until(lambda m: m.get("id") == i)
        if i == 2:
            assert res["result"]["name"] == "Rpc"
        if i == 3:
            assert res["error"]["code"] == "forbidden"  # GPT ne reçoit pas l'écriture par un simple paramètre
        if i == 4:
            assert res["error"]["code"] == "method_not_found"
    proc.stdin.close()
    await asyncio.wait_for(proc.wait(), 15)
    assert proc.returncode == 0


async def test_rpc_stdio_answers_pending_request_then_exits_on_eof(env):
    """Tauri ferme stdin à la sortie : le backend répond aux requêtes en vol puis s'arrête."""
    backend = Path(__file__).resolve().parents[1]
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "astra_backend", cwd=str(backend),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    proc.stdin.write(b'{"id": 7, "method": "agents.status"}\n')
    await proc.stdin.drain()
    proc.stdin.close()
    out, _ = await asyncio.wait_for(proc.communicate(), 60)
    replies = [json.loads(l) for l in out.decode().splitlines() if l.strip()]
    assert any(r.get("id") == 7 and "result" in r for r in replies)
    assert proc.returncode == 0
