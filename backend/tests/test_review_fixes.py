"""Défauts trouvés par la relecture sécurité / concurrence : chaque test les reproduit."""

import asyncio
import json
import os
import signal
import socket
import sys
from pathlib import Path

import pytest

from astra_backend.git_manager import GitError, GitRepo
from astra_backend.security import SecurityError, validate_project_dir
from conftest import wait_for

posix_only = pytest.mark.skipif(os.name == "nt", reason="groupes de processus POSIX")


def mission_state(app, mid):
    return app.db.get("missions", mid)["state"]


def pid_alive(pid: int) -> bool:
    if os.name == "nt":  # os.kill(pid, 0) n'existe pas sous Windows
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # Zombie (fils non réclamé) = déjà mort.
    try:
        waited, _ = os.waitpid(pid, os.WNOHANG)
        return waited == 0
    except ChildProcessError:
        return True


async def approve_all(app):
    """Répond « oui » à toutes les autorisations en attente (simule l'utilisateur)."""
    while True:
        for a in app.approvals.pending():
            app.approvals.decide(a["id"], True)
        await asyncio.sleep(0.02)


# 1. WebSocket de développement --------------------------------------------------
async def test_ws_rejects_foreign_origin_and_bad_token(env):
    import websockets
    import websockets.exceptions
    from astra_backend.__main__ import serve_ws

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = asyncio.create_task(serve_ws(port, "s3cret"))
    uri = f"ws://127.0.0.1:{port}/?token="

    async def connect(token, origin):
        for _ in range(200):
            try:
                return await websockets.connect(uri + token, origin=origin)
            except OSError:
                await asyncio.sleep(0.05)
        raise AssertionError("serveur WS indisponible")

    try:
        with pytest.raises(websockets.exceptions.InvalidStatus):
            await connect("s3cret", "http://evil.example")
        ws = await connect("s3cretX", "http://127.0.0.1:1420")
        with pytest.raises(websockets.exceptions.ConnectionClosed):
            await asyncio.wait_for(ws.recv(), 10)
        ws = await connect("s3cret", "http://127.0.0.1:1420")
        msg = json.loads(await asyncio.wait_for(ws.recv(), 10))
        assert msg["event"] == "app.ready"
        await ws.close()
    finally:
        server.cancel()
        await asyncio.gather(server, return_exceptions=True)


# 2. Fermeture : les agents ne survivent pas au backend ----------------------------
@pytest.mark.parametrize("how", ["rpc", pytest.param("sigterm", marks=posix_only)])
async def test_backend_shutdown_kills_running_agents(env, monkeypatch, how):
    monkeypatch.setenv("FAKE_SLOW", "60")
    backend = Path(__file__).resolve().parents[1]
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "astra_backend", cwd=str(backend),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env={**os.environ},
    )
    n = 0

    async def send(method, params):
        nonlocal n
        n += 1
        proc.stdin.write((json.dumps({"id": n, "method": method, "params": params}) + "\n").encode())
        await proc.stdin.drain()
        return n

    async def read_until(pred):
        while True:
            line = await asyncio.wait_for(proc.stdout.readline(), 30)
            assert line, "le backend s'est arrêté"
            msg = json.loads(line)
            if msg.get("event") == "approval.requested":
                await send("approvals.decide", {"approval_id": msg["data"]["id"], "approved": True})
            if pred(msg):
                return msg

    await read_until(lambda m: m.get("event") == "app.ready")
    i = await send("settings.set", {"key": "claude.executable", "value": str(env["claude"])})
    await read_until(lambda m: m.get("id") == i)
    conv = await send("conversations.create", {"project_id": None})
    conv_id = (await read_until(lambda m: m.get("id") == conv))["result"]["id"]
    await send("chat.send", {"conversation_id": conv_id, "text": "Bonjour", "target": "CLAUDE_CODE"})
    pid_file = env["state"] / "claude.pid"
    await read_until(lambda m: m.get("event") == "run.started")
    for _ in range(500):
        if pid_file.exists() and pid_file.read_text():
            break
        await asyncio.sleep(0.02)
    agent_pid = int(pid_file.read_text())
    assert pid_alive(agent_pid)
    if how == "rpc":
        await send("app.shutdown", {})
    else:
        proc.send_signal(signal.SIGTERM)
    await asyncio.wait_for(proc.wait(), 20)
    # Sortie propre : pas d'abort() à la finalisation (thread de lecture de stdin bloqué).
    assert proc.returncode == 0, f"le backend s'est terminé avec le code {proc.returncode}"
    for _ in range(250):
        if not pid_alive(agent_pid):
            break
        await asyncio.sleep(0.02)
    assert not pid_alive(agent_pid), "Claude a survécu à la fermeture du backend"


# 3. Reprise : retour sur la branche de mission -----------------------------------
async def test_resume_goes_back_to_mission_branch(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_REVIEW_VERDICTS", "CHANGES_REQUESTED,CHANGES_REQUESTED,APPROVED")
    p = app.projects.create("Rep", str(env["workspace"]))
    repo = GitRepo(p["path"])
    main_head = repo.head()
    m = await app.orch.start_mission(p["id"], "Objectif", max_cycles=1)
    await wait_for(lambda: mission_state(app, m["id"]) in ("COMPLETED", "FAILED", "ESCALATED"), timeout=60)
    assert mission_state(app, m["id"]) == "ESCALATED"
    repo.switch("main")
    await app.orch.resume_mission(m["id"])
    await wait_for(lambda: mission_state(app, m["id"]) in ("COMPLETED", "FAILED", "ESCALATED"), timeout=60)
    assert mission_state(app, m["id"]) == "COMPLETED"
    assert [c["sha"] for c in repo.log(ref="main")][0] == main_head, "des commits de mission sont arrivés sur main"


async def test_second_mission_from_mission_branch_targets_original_base(app, env):
    p = app.projects.create("Two", str(env["workspace"]))
    m1 = await app.orch.start_mission(p["id"], "Premier")
    await wait_for(lambda: mission_state(app, m1["id"]) in ("COMPLETED", "FAILED", "ESCALATED"), timeout=60)
    assert GitRepo(p["path"]).current_branch().startswith("astra/mission-")
    m2 = await app.orch.start_mission(p["id"], "Second")
    await wait_for(lambda: mission_state(app, m2["id"]) in ("COMPLETED", "FAILED", "ESCALATED"), timeout=60)
    assert app.orch.mission(m2["id"])["base_branch"] == "main"


async def test_prepare_branch_is_idempotent(app, env):
    p = app.projects.create("Idem", str(env["workspace"]))
    m = {"id": "msn_abcdef123456"}
    app.db.insert("missions", {"id": m["id"], "project_id": p["id"], "conversation_id": None, "state": "CREATED"})
    app.orch._prepare_branch(m, p)
    app.orch._prepare_branch(m, p)  # reprise après un arrêt entre la création et l'enregistrement
    assert GitRepo(p["path"]).current_branch() == "astra/mission-abcdef123456"


# 4. Réglages de sécurité --------------------------------------------------------
async def test_security_settings_require_approval(app):
    before = app.settings_get()["git.protected_branches"]
    task = asyncio.create_task(app.settings_set("git.protected_branches", []))
    await wait_for(lambda: app.approvals.pending())
    app.approvals.decide(app.approvals.pending()[0]["id"], False)
    with pytest.raises(SecurityError):
        await task
    assert app.settings_get()["git.protected_branches"] == before
    approver = asyncio.create_task(approve_all(app))
    try:
        await app.settings_set("git.protected_branches", ["main"])
    finally:
        approver.cancel()
    assert app.settings_get()["git.protected_branches"] == ["main"]
    # Un réglage ordinaire ne demande rien.
    await app.settings_set("ui.theme", "dark")


async def test_image_base_url_must_be_https(app):
    approver = asyncio.create_task(approve_all(app))
    try:
        with pytest.raises(Exception, match="https"):
            await app.settings_set("image.base_url", "http://evil.example/v1")
        await app.settings_set("image.base_url", "http://127.0.0.1:9/v1")  # serveur local de test accepté
    finally:
        approver.cancel()


@pytest.mark.skipif(os.name == "nt", reason="chemins POSIX")
def test_allowed_roots_cannot_unlock_system_zones(tmp_path):
    for roots in (["/"], ["~"], ["/etc"]):
        with pytest.raises(SecurityError):
            validate_project_dir("/etc/ssh", roots, must_exist=False)
    if sys.platform == "darwin":  # ~/Library n'est une zone système que sur macOS
        with pytest.raises(SecurityError):
            validate_project_dir(str(Path.home() / "Library" / "LaunchAgents"), ["~"], must_exist=False)
    # Une racine précise reste utilisable (dossiers temporaires des tests, /private/var sur macOS).
    assert validate_project_dir(str(tmp_path), [str(tmp_path)])


@pytest.mark.skipif(sys.platform != "darwin", reason="système de fichiers insensible à la casse")
def test_forbidden_zone_check_ignores_case():
    with pytest.raises(SecurityError):
        validate_project_dir(str(Path.home() / "LIBRARY" / "LaunchAgents"), must_exist=False)


# 6. Reconfiguration pendant une exécution ----------------------------------------
async def test_reconfigure_keeps_running_runs_cancellable(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_SLOW", "60")
    conv = app.orch.create_conversation(None)
    await app.orch.send_chat(conv["id"], "Bonjour", target="CLAUDE_CODE")
    await wait_for(lambda: app.team._active)
    run_id = next(iter(app.team._active))
    app.team.configure()
    assert await app.team.cancel(run_id) is True


# 7. Commande de test : groupe tué au délai -----------------------------------------
@posix_only
async def test_test_command_timeout_kills_process_group(tmp_path):
    from astra_backend.orchestrator import run_test_command
    pid_file = tmp_path / "pid"
    res = await run_test_command(f"sleep 60 & echo $! > {pid_file}; wait", tmp_path, timeout_s=1)
    assert res["passed"] is False
    pid = int(pid_file.read_text())
    for _ in range(250):
        if not pid_alive(pid):
            break
        await asyncio.sleep(0.02)
    assert not pid_alive(pid), "le processus de test est resté orphelin"


# 8-9. Arguments Git ------------------------------------------------------------
def test_git_rejects_option_like_refs(tmp_path):
    repo = GitRepo(tmp_path)
    repo._git("init", "-q", "-b", "main")
    repo.commit_all("init", allow_empty=True)
    for bad in ("+main", ":main", "main:refs/heads/x", "-f"):
        with pytest.raises(GitError):
            repo.push("origin", bad)
    with pytest.raises(GitError):
        repo.push("--upload-pack=x", "main")
    with pytest.raises(GitError):
        repo.diff(base=f"--output={tmp_path / 'pwn'}")
    with pytest.raises(GitError):
        repo.log(ref=f"--output={tmp_path / 'pwn'}")
    with pytest.raises(GitError):
        repo.create_branch("ok", start="--orphan")
    assert not (tmp_path / "pwn").exists()


# 10. Images de référence hors projet -------------------------------------------
async def test_image_edit_refuses_files_outside_project(app, env, tmp_path):
    p = app.projects.create("Img", str(env["workspace"]))
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"x")
    with pytest.raises(SecurityError):
        await app.images.edit(p, "retouche", [str(secret)])


# 11. Autorisation abandonnée --------------------------------------------------
async def test_cancelled_approval_is_marked_expired(app):
    task = asyncio.create_task(app.approvals.request("git.push", "Pousser"))
    await wait_for(lambda: app.approvals.pending())
    apr_id = app.approvals.pending()[0]["id"]
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert app.db.get("approvals", apr_id)["status"] == "expired"
    assert not app.approvals.pending()


# 12. Écritures de l'orchestrateur confinées au projet ----------------------------
@posix_only
def test_context_file_not_written_through_symlink(tmp_path):
    from astra_backend.memory import CONTEXT_FILE, write_context_file
    root = tmp_path / "proj"
    root.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("original")
    (root / CONTEXT_FILE).symlink_to(outside)
    with pytest.raises(SecurityError):
        write_context_file(root, {"name": "P"}, "auto")
    assert outside.read_text() == "original"


# 15. Jeton de dev non transmis aux CLI -------------------------------------------
def test_dev_token_not_passed_to_children(monkeypatch):
    from astra_backend.config import child_env
    monkeypatch.setenv("ASTRA_DEV_TOKEN", "secret")
    assert "ASTRA_DEV_TOKEN" not in child_env()


# Outils de Claude : pas de lecture/écriture hors projet par Bash --------------------
def test_default_claude_tools_have_no_escape_hatches():
    from astra_backend.orchestrator import DEFAULT_CLAUDE_TOOLS
    for risky in ("Bash(cat:*)", "Bash(git diff:*)", "Bash(git log:*)"):
        assert risky not in DEFAULT_CLAUDE_TOOLS


# Annulation demandée avant que le processus soit lancé (démarrage lent, fréquent sous Windows) ---
async def test_cancel_before_process_started_is_not_lost(app, env, monkeypatch):
    import astra_backend.cli_adapters.base as base
    monkeypatch.setenv("FAKE_SLOW", "60")
    gate = asyncio.Event()
    real_spawn = base.spawn

    async def slow_spawn(*a, **kw):
        await gate.wait()
        return await real_spawn(*a, **kw)

    monkeypatch.setattr(base, "spawn", slow_spawn)
    conv = app.orch.create_conversation(None)
    await app.orch.send_chat(conv["id"], "Bonjour", target="CLAUDE_CODE")
    await wait_for(lambda: app.team._active)
    run_id = next(iter(app.team._active))
    assert await app.team.cancel(run_id) is True
    gate.set()
    await wait_for(lambda: not app.team._active, timeout=20)
    assert app.db.get("runs", run_id)["status"] == "cancelled"
