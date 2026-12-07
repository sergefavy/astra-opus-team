"""Workflow complet GPT → Claude → GPT avec CLI simulées."""

import asyncio
import json
from pathlib import Path

import pytest

from astra_backend.git_manager import GitRepo
from astra_backend.security import SecurityError
from conftest import wait_for


def mission_state(app, mid):
    return app.db.get("missions", mid)["state"]


async def test_full_mission_with_one_correction_cycle(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_REVIEW_VERDICTS", "CHANGES_REQUESTED,APPROVED")
    p = app.projects.create("Demo", str(env["workspace"]), "Projet de test")
    m = await app.orch.start_mission(p["id"], "Créer un fichier hello")
    await wait_for(lambda: mission_state(app, m["id"]) in ("COMPLETED", "FAILED", "ESCALATED"), timeout=60)
    full = app.orch.mission(m["id"])
    assert full["state"] == "COMPLETED", full["error"]
    assert full["cycle"] == 1
    tasks = full["tasks"]
    assert [t["request"]["type"] for t in tasks] == ["DEVELOPMENT_REQUEST", "CORRECTION_REQUEST"]
    assert all(t["status"] == "DONE" for t in tasks)
    # Les fichiers déclarés par Claude sont vérifiés par Git.
    assert tasks[0]["verification"]["git"]["created"] == ["hello.txt"]
    assert tasks[1]["verification"]["git"]["modified"] == ["hello.txt"]
    root = Path(p["path"])
    assert (root / "hello.txt").read_text().count("bonjour") == 2
    assert (root / "docs/astra/reports" / f"{m['id']}.md").exists()
    repo = GitRepo(root)
    assert repo.current_branch() == full["branch"] and not repo.is_dirty()
    assert len([c for c in repo.checkpoints()]) >= 3  # une par tâche + rapport
    kinds = [msg["kind"] for msg in app.orch.messages(full["conversation_id"])]
    for k in ("mission", "plan", "dev_request", "dev_report", "review", "final_report"):
        assert k in kinds
    # GPT n'a tourné qu'en lecture seule.
    argv = json.loads((env["state"] / "codex-last-argv.json").read_text())
    assert 'sandbox_mode="read-only"' in argv
    # Fusion vers main : branche protégée → autorisation demandée.
    merge = asyncio.create_task(app.orch.merge_mission(m["id"]))
    await wait_for(lambda: app.approvals.pending())
    app.approvals.decide(app.approvals.pending()[0]["id"], True)
    res = await asyncio.wait_for(merge, 20)
    assert res["sha"] and repo.current_branch() == "main" and (root / "hello.txt").exists()
    # La mission garde la trace de la fusion et refuse une seconde fusion.
    assert app.orch.mission(m["id"])["merged_sha"] == res["sha"]
    with pytest.raises(ValueError, match="déjà fusionnée"):
        await app.orch.merge_mission(m["id"])


async def test_escalation_after_max_cycles_then_resume(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_REVIEW_VERDICTS", "CHANGES_REQUESTED,CHANGES_REQUESTED,APPROVED")
    p = app.projects.create("Esc", str(env["workspace"]))
    m = await app.orch.start_mission(p["id"], "Objectif", max_cycles=1)
    await wait_for(lambda: mission_state(app, m["id"]) in ("COMPLETED", "FAILED", "ESCALATED"), timeout=60)
    assert mission_state(app, m["id"]) == "ESCALATED"
    await app.orch.resume_mission(m["id"])
    await wait_for(lambda: mission_state(app, m["id"]) in ("COMPLETED", "FAILED", "ESCALATED"), timeout=60)
    assert mission_state(app, m["id"]) == "COMPLETED"


async def test_unstructured_report_is_normalized(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_UNSTRUCTURED", "1")
    p = app.projects.create("Norm", str(env["workspace"]))
    m = await app.orch.start_mission(p["id"], "Objectif")
    await wait_for(lambda: app.orch.tasks(m["id"]) and app.orch.tasks(m["id"])[0]["report"], timeout=60)
    report = app.orch.tasks(m["id"])[0]["report"]
    assert any("structuré" in pb for pb in report["problems"])
    await app.orch.cancel_mission(m["id"])


async def test_pause_and_cancel(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_SLOW", "1")
    p = app.projects.create("Pause", str(env["workspace"]))
    m = await app.orch.start_mission(p["id"], "Objectif")
    # Pause pendant que GPT planifie : l'étape en cours se termine, la suivante attend.
    await wait_for(lambda: any(r["agent"] == "GPT_CODEX" for r in app.team.active()))
    app.orch.pause_mission(m["id"])
    await wait_for(lambda: app.db.get("missions", m["id"])["plan"] is not None, timeout=30)
    # En pause après la planification : aucune tâche ne démarre.
    await wait_for(lambda: app.db.get("missions", m["id"])["paused"] == 1)
    assert all(t["status"] == "PENDING" for t in app.orch.tasks(m["id"]))
    assert not any(r["agent"] == "CLAUDE_CODE" for r in app.team.active())
    await app.orch.cancel_mission(m["id"])
    assert mission_state(app, m["id"]) == "CANCELLED"
    assert app.locks.holder(p["id"]) is None


async def test_project_lock_blocks_concurrent_writers(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_SLOW", "2")
    p = app.projects.create("Lock", str(env["workspace"]))
    m = await app.orch.start_mission(p["id"], "Objectif")
    await wait_for(lambda: app.locks.holder(p["id"]))
    with pytest.raises(SecurityError):
        await app.orch.start_mission(p["id"], "Autre")
    with pytest.raises(SecurityError):
        await app.git_checkpoint(p["id"], "pendant la mission")
    await app.orch.cancel_mission(m["id"])


async def test_chat_team_streams_and_resumes_sessions(app, env):
    p = app.projects.create("Chat", str(env["workspace"]))
    conv = app.orch.create_conversation(p["id"])
    await app.orch.send_chat(conv["id"], "Que proposes-tu ?", "TEAM")
    await wait_for(lambda: len([m for m in app.orch.messages(conv["id"]) if m["role"] == "agent"]) == 2)
    agents = [m["agent"] for m in app.orch.messages(conv["id"]) if m["role"] == "agent"]
    assert agents == ["GPT_CODEX", "CLAUDE_CODE"]
    deltas = [d for n, d in app.events if n == "run.event" and d["event"]["type"] == "text_delta"]
    assert deltas and all(d["conversation_id"] == conv["id"] for d in deltas)
    s1 = app.team.session_for(conv["id"], "CLAUDE_CODE")
    await wait_for(lambda: app.orch._chat_tasks[conv["id"]].done())
    await app.orch.send_chat(conv["id"], "Et ensuite ?", "CLAUDE_CODE")
    await wait_for(lambda: len([m for m in app.orch.messages(conv["id"]) if m["role"] == "agent"]) == 3)
    argv = json.loads((env["state"] / "claude-last-argv.json").read_text())
    assert argv[argv.index("--resume") + 1] == s1


async def test_restart_recovery_marks_missions_resumable(app, env):
    p = app.projects.create("Rec", str(env["workspace"]))
    app.db.insert("missions", {"id": "msn_x", "project_id": p["id"], "conversation_id": None, "objective": "o", "state": "DEVELOPING",
                               "paused": 0, "cycle": 0, "max_cycles": 3, "created_at": 0, "updated_at": 0})
    app.orch.recover()
    m = app.db.get("missions", "msn_x")
    assert m["state"] == "FAILED" and "Reprenez" in m["error"]
