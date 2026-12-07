"""Quota d'abonnement épuisé : détection, relais vers ChatGPT et missions sans nouvelle tentative inutile."""

import json
import os
import time

from astra_backend.cli_adapters import ClaudeCodeAdapter, CodexAdapter, RunRequest
from astra_backend.cli_adapters.base import is_quota_error
from astra_backend.cli_adapters.codex import read_codex_quota
from conftest import wait_for

RESET = int(time.time()) + 3 * 3600


async def test_codex_quota_error_is_detected(env, monkeypatch):
    monkeypatch.setenv("FAKE_QUOTA", "1")
    res = await CodexAdapter(str(env["codex"])).run("q1", RunRequest("x", env["tmp"], "think"), lambda e: None, env["tmp"] / "w")
    assert not res.ok and res.quota_reached
    assert "usage limit" in res.error


async def test_claude_quota_error_is_detected(env, monkeypatch):
    monkeypatch.setenv("FAKE_QUOTA", "1")
    res = await ClaudeCodeAdapter(str(env["claude"])).run("q2", RunRequest("x", env["tmp"], "chat"), lambda e: None, env["tmp"] / "w")
    assert not res.ok and res.quota_reached


async def test_ordinary_failure_is_not_a_quota(env, monkeypatch):
    # Contrôle du détecteur : un échec quelconque ne doit pas être pris pour un quota.
    monkeypatch.setenv("FAKE_FAIL", "1")
    res = await CodexAdapter(str(env["codex"])).run("q3", RunRequest("x", env["tmp"], "think"), lambda e: None, env["tmp"] / "w")
    assert not res.ok and not res.quota_reached


def _rollout(path, rate_limits, extra_line=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "response_item", "payload": {"type": "message", "content": "TEXTE PRIVÉ À NE PAS LIRE"}}]
    if extra_line:
        lines.append(extra_line)
    lines.append({"type": "event_msg", "payload": {"type": "token_count", "info": {}, "rate_limits": rate_limits}})
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")


def test_read_codex_quota_uses_latest_session_only(tmp_path):
    home = tmp_path / "codex"
    old = home / "sessions/2026/12/06/rollout-a.jsonl"
    new = home / "sessions/2026/12/07/rollout-b.jsonl"
    _rollout(old, {"primary": {"used_percent": 10.0, "window_minutes": 300, "resets_at": 1}, "plan_type": "plus"})
    _rollout(new, {"limit_id": "codex", "primary": {"used_percent": 100.0, "window_minutes": 1440, "resets_at": RESET},
                   "secondary": None, "plan_type": "free", "rate_limit_reached_type": "primary"})
    os.utime(old, (time.time() + 60, time.time() + 60))  # l'ordre vient du chemin daté, pas de la date de modification
    q = read_codex_quota(home)
    assert q["used_percent"] == 100.0 and q["resets_at"] == RESET and q["window_minutes"] == 1440
    assert q["reached"] is True and q["plan_type"] == "free"
    assert "TEXTE PRIVÉ" not in json.dumps(q)


def test_read_codex_quota_after_reset_is_not_reached(tmp_path):
    home = tmp_path / "codex"
    _rollout(home / "sessions/2026/12/07/rollout-a.jsonl",
             {"primary": {"used_percent": 100.0, "window_minutes": 300, "resets_at": int(time.time()) - 60}, "rate_limit_reached_type": "primary"})
    q = read_codex_quota(home)
    assert q["reached"] is False and q["used_percent"] == 0.0


def test_read_codex_quota_absent_or_unreadable(tmp_path):
    assert read_codex_quota(tmp_path / "rien") is None
    bad = tmp_path / "c/sessions/2026/12/07/rollout-x.jsonl"
    bad.parent.mkdir(parents=True)
    bad.write_text("pas du json\n", encoding="utf-8")
    assert read_codex_quota(tmp_path / "c") is None


async def test_chat_quota_offers_chatgpt_handoff(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_QUOTA", "1")
    p = app.projects.create("Quota", str(env["workspace"]), "Projet de test")
    conv = app.orch.create_conversation(p["id"])
    await app.orch.send_chat(conv["id"], "Comment structurer le module de paiement ?", "GPT_CODEX")
    await wait_for(lambda: app.orch._chat_tasks[conv["id"]].done())
    msgs = app.orch.messages(conv["id"])
    quota = [m for m in msgs if m["kind"] == "quota"]
    assert len(quota) == 1 and not [m for m in msgs if m["kind"] == "error"]
    payload = quota[0]["payload"]
    if isinstance(payload, str):
        payload = json.loads(payload)
    assert payload["agent"] == "GPT_CODEX"
    assert "Comment structurer le module de paiement ?" in payload["context"]
    assert "Quota" in payload["context"]  # nom du projet
    st = await app.team.statuses()
    assert st["GPT_CODEX"]["quota"]["reached"] is True


async def test_mission_stops_on_quota_without_retry(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_QUOTA", "1")
    p = app.projects.create("QuotaM", str(env["workspace"]), "Projet de test")
    m = await app.orch.start_mission(p["id"], "Créer un fichier hello")
    await wait_for(lambda: app.db.get("missions", m["id"])["state"] in ("FAILED", "COMPLETED", "ESCALATED"), timeout=30)
    row = app.db.get("missions", m["id"])
    assert row["state"] == "FAILED" and "Quota" in row["error"] and "Reprenez" in row["error"]
    assert (env["state"] / "codex-exec.count").read_text() == "1"  # pas de nouvelle tentative qui brûle le quota


def test_quota_regex_is_specific_to_subscription_limits():
    for text in ["You've hit your usage limit. Upgrade to Pro or try again in 3 hours.", "Claude AI usage limit reached|1796738972",
                 "5-hour limit reached ∙ resets 3pm", "You've hit your limit · resets 3pm (Europe/Paris)", "usage_limit_reached"]:
        assert is_quota_error(text), text
    for text in ["OSError: [Errno 122] Disk quota exceeded", "429 Too Many Requests", "rate_limit_error: retry later",
                 "Implement rate limiting on the API", "Reconnecting... 1/5", "échec simulé", None]:
        assert not is_quota_error(text), text


def test_read_codex_quota_ignores_expired_window_and_bad_values(tmp_path):
    now = int(time.time())
    home = tmp_path / "codex"
    _rollout(home / "sessions/2026/12/07/rollout-a.jsonl",
             {"primary": {"used_percent": 100.0, "window_minutes": 300, "resets_at": now - 60},
              "secondary": {"used_percent": 100.0, "window_minutes": 10080, "resets_at": now + 86400}})
    q = read_codex_quota(home)
    assert q["reached"] is True and q["resets_at"] == now + 86400 and q["window_minutes"] == 10080
    _rollout(home / "sessions/2026/12/08/rollout-b.jsonl", {"primary": {"used_percent": "beaucoup", "resets_at": "demain"}})
    assert read_codex_quota(home)["resets_at"] == now + 86400  # valeur illisible : on passe au relevé précédent


def test_read_codex_quota_supports_relative_reset(tmp_path):
    home = tmp_path / "codex"
    _rollout(home / "sessions/2026/12/07/rollout-a.jsonl", {"primary": {"used_percent": 100.0, "window_minutes": 300, "resets_in_seconds": 600}})
    q = read_codex_quota(home)
    assert q["reached"] is True and abs(q["resets_at"] - (time.time() + 600)) < 30


async def test_quota_hit_is_not_cleared_by_older_expired_snapshot(app, env, monkeypatch):
    # Relevé Codex ancien et expiré, puis refus pour quota : l'équipe doit rester « épuisée ».
    _rollout(env["tmp"] / "codex/sessions/2026/12/07/rollout-a.jsonl",
             {"primary": {"used_percent": 40.0, "window_minutes": 300, "resets_at": int(time.time()) - 60}})
    monkeypatch.setenv("FAKE_QUOTA", "1")
    p = app.projects.create("Q2", str(env["workspace"]), "")
    conv = app.orch.create_conversation(p["id"])
    await app.orch.send_chat(conv["id"], "Bonjour", "GPT_CODEX")
    await wait_for(lambda: app.orch._chat_tasks[conv["id"]].done())
    assert (await app.team.quota("GPT_CODEX"))["reached"] is True
    msg = [m for m in app.orch.messages(conv["id"]) if m["kind"] == "quota"][0]
    assert "Réinitialisation" not in msg["content"]  # heure passée : on ne l'annonce pas


async def test_quota_survives_unreadable_codex_logs(app, env, monkeypatch):
    import astra_backend.agents as agents_mod
    def boom(*a, **k):
        raise TypeError("format inattendu")
    monkeypatch.setattr(agents_mod, "read_codex_quota", boom)
    st = await app.team.statuses()
    assert st["GPT_CODEX"]["quota"]["reached"] is False
