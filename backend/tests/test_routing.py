"""Choix des modèles et routage par difficulté : le modèle le plus économe qui suffit à chaque appel."""

import json

from astra_backend.agents import RunContext
from astra_backend.cli_adapters import RunRequest
from astra_backend.routing import DEFAULT_ROUTES, Router, gpt_rank, is_model_unavailable

unavailable = is_model_unavailable

from conftest import wait_for


def runs(app):
    return app.db.all("SELECT agent, purpose, model, effort, status FROM runs ORDER BY started_at")


async def finished_mission(app, env, name="Route", objective="Créer un fichier hello"):
    p = app.projects.create(name, str(env["workspace"]), "Projet de test")
    m = await app.orch.start_mission(p["id"], objective)
    await wait_for(lambda: app.db.get("missions", m["id"])["state"] in ("COMPLETED", "FAILED", "ESCALATED"), timeout=60)
    return app.orch.mission(m["id"])


async def test_models_lists_whole_gpt_catalog_and_every_claude_model(app):
    gpt = await app.team.models("GPT_CODEX")
    ids = [m["id"] for m in gpt]
    assert ids == ["gpt-9-luna", "gpt-8-terra", "gpt-9-astra"]  # du plus léger au plus fort, masqués compris
    assert "codex-auto-review" not in ids  # outil interne de Codex, pas un modèle de travail
    terra = next(m for m in gpt if m["id"] == "gpt-8-terra")
    assert terra["hidden"] is True and terra["efforts"] == ["low", "medium"]
    claude = [m["id"] for m in await app.team.models("CLAUDE_CODE")]
    assert claude == ["haiku", "sonnet", "opus", "fable"]


def test_gpt_rank_orders_families_then_generations():
    slugs = ["gpt-6-astra", "gpt-5.6-luna", "gpt-6-luna", "gpt-5.6-terra"]
    assert sorted(slugs, key=gpt_rank) == ["gpt-5.6-luna", "gpt-6-luna", "gpt-5.6-terra", "gpt-6-astra"]


def test_unavailable_regex_matches_real_refusals_only():
    # Messages réels relevés en décembre 2026.
    assert is_model_unavailable("The 'gpt-6-astra' model is not supported when using Codex with a ChatGPT account.")
    assert is_model_unavailable("Fable 5.2 requires usage credits. Switch to another model, or manage usage credits")
    assert is_model_unavailable("The model `gpt-x` does not exist or you do not have access to it.")  # API OpenAI
    # Ni un quota d'abonnement, ni une erreur ordinaire, ni la simple mention d'un modèle.
    assert not unavailable("You've hit your usage limit. Try again in 3 hours.")
    assert not unavailable("échec simulé")
    assert not unavailable("Model metadata for `x` not found. Defaulting to fallback metadata")


async def test_chat_uses_lightest_gpt_and_mission_uses_strongest(app, env):
    p = app.projects.create("Chat", str(env["workspace"]), "Projet de test")
    conv = app.orch.create_conversation(p["id"])
    await app.orch.send_chat(conv["id"], "Bonjour", "GPT_CODEX")
    await wait_for(lambda: app.orch._chat_tasks[conv["id"]].done())
    argv = json.loads((env["state"] / "codex-last-argv.json").read_text())
    assert argv[argv.index("-m") + 1] == "gpt-9-luna" and 'model_reasoning_effort="low"' in argv
    msg = [m for m in app.orch.messages(conv["id"]) if m["role"] == "agent"][-1]
    payload = msg["payload"] if isinstance(msg["payload"], dict) else json.loads(msg["payload"])
    assert payload["model"] == "gpt-9-luna" and payload["effort"] == "low" and payload["route"] == "gpt.chat"


async def test_mission_routes_each_call_by_purpose_and_difficulty(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_DIFFICULTY", "LOW")
    monkeypatch.setenv("FAKE_REVIEW_VERDICTS", "CHANGES_REQUESTED,APPROVED")
    full = await finished_mission(app, env)
    assert full["state"] == "COMPLETED", full["error"]
    assert [t["request"]["difficulty"] for t in full["tasks"]] == ["LOW", "LOW"]
    got = [(r["purpose"], r["model"], r["effort"]) for r in runs(app)]
    assert got == [("plan", "gpt-9-astra", "high"), ("develop", "haiku", "low"), ("review", "gpt-9-astra", "medium"),
                   ("develop", "haiku", "low"), ("review", "gpt-9-astra", "medium"), ("report", "haiku", "low")]


async def test_hard_task_goes_to_opus(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_DIFFICULTY", "HIGH")
    full = await finished_mission(app, env)
    assert full["state"] == "COMPLETED", full["error"]
    dev = [r for r in runs(app) if r["purpose"] == "develop"]
    assert [(r["model"], r["effort"]) for r in dev] == [("opus", "high")]
    report = [m for m in app.orch.messages(full["conversation_id"]) if m["kind"] == "dev_report"][0]
    payload = report["payload"] if isinstance(report["payload"], dict) else json.loads(report["payload"])
    assert payload["model"] == "opus" and payload["route"] == "claude.develop.HIGH"


async def test_user_table_overrides_a_route(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_DIFFICULTY", "LOW")
    app.db.set_setting("routing.table", {"claude.develop.LOW": {"model": "sonnet", "effort": "medium"}})
    await finished_mission(app, env)
    dev = [r for r in runs(app) if r["purpose"] == "develop"]
    assert [(r["model"], r["effort"]) for r in dev] == [("sonnet", "medium")]


async def test_auto_off_uses_the_fixed_models(app, env):
    app.db.set_setting("routing.auto", False)
    app.db.set_setting("codex.model", "gpt-8-terra")
    app.db.set_setting("codex.effort", "medium")
    await finished_mission(app, env)
    plan = [r for r in runs(app) if r["purpose"] == "plan"][0]
    assert (plan["model"], plan["effort"]) == ("gpt-8-terra", "medium")
    dev = [r for r in runs(app) if r["purpose"] == "develop"][0]
    assert dev["model"] is None  # défaut de Claude Code, aucun --model imposé
    argv = json.loads((env["state"] / "claude-last-argv.json").read_text())
    assert "--model" not in argv


async def test_refused_gpt_model_falls_back_to_next_lighter(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_UNSUPPORTED_MODELS", "gpt-9-astra")
    full = await finished_mission(app, env)
    assert full["state"] == "COMPLETED", full["error"]
    plans = [r for r in runs(app) if r["purpose"] == "plan"]
    # Repli sur le plus fort des modèles visibles restants (les masqués ne sont jamais choisis automatiquement).
    assert [(r["model"], r["status"]) for r in plans] == [("gpt-9-astra", "failed"), ("gpt-9-luna", "completed")]
    assert "gpt-9-astra" in app.team.router.unavailable["GPT_CODEX"]
    # Le refus est retenu : la revue ne retente pas le modèle refusé.
    reviews = [r["model"] for r in runs(app) if r["purpose"] == "review"]
    assert reviews and "gpt-9-astra" not in reviews


async def test_paid_claude_model_falls_back_and_says_so(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_CREDIT_MODELS", "fable")
    app.db.set_setting("routing.table", {"claude.chat": {"model": "fable", "effort": "high"}})
    conv = app.orch.create_conversation(None)
    await app.orch.send_chat(conv["id"], "Bonjour", "CLAUDE_CODE")
    await wait_for(lambda: app.orch._chat_tasks[conv["id"]].done())
    msg = [m for m in app.orch.messages(conv["id"]) if m["role"] == "agent"][-1]
    payload = msg["payload"] if isinstance(msg["payload"], dict) else json.loads(msg["payload"])
    assert payload["model"] == "opus" and payload["fallback_from"] == "fable"
    models = {m["id"]: m for m in await app.team.models("CLAUDE_CODE")}
    assert models["fable"]["unavailable"] is True and models["opus"]["unavailable"] is False


async def test_explicit_model_in_request_is_not_rerouted(app, env):
    run_id, res = await app.team.run("GPT_CODEX", RunRequest(prompt="x", cwd=env["workspace"], mode="chat", model="gpt-8-terra"),
                                     RunContext(purpose="plan"))
    assert res.ok and res.model == "gpt-8-terra" and res.route is None


def test_default_table_never_picks_fable_automatically():
    assert all(r["model"] != "fable" for r in DEFAULT_ROUTES.values())


def test_router_ignores_garbage_in_user_table(app):
    app.db.set_setting("routing.table", {"gpt.chat": "pas un objet", "claude.report": {"model": "", "effort": None}})
    t = Router(app.db).table()
    assert t["gpt.chat"] == DEFAULT_ROUTES["gpt.chat"] and t["claude.report"] == DEFAULT_ROUTES["claude.report"]


async def test_routing_table_setting_is_validated(app):
    from astra_backend.app import RpcError
    import pytest

    await app.settings_set("routing.table", {"claude.develop.LOW": {"model": "sonnet", "effort": "medium"}})
    assert app.routing_info()["table"]["claude.develop.LOW"] == {"model": "sonnet", "effort": "medium"}
    for bad in ({"inconnue": {"model": "x"}}, {"gpt.chat": {"model": "--dangerously-skip-permissions"}},
                {"gpt.chat": {"model": "a b"}}, {"gpt.chat": {"effort": "ultra-max"}}, "texte"):
        with pytest.raises(RpcError):
            await app.settings_set("routing.table", bad)
    assert app.settings_get()["routing.auto"] is True


async def test_codex_calls_are_lightened_when_supported(app, env, monkeypatch):
    await app.team.statuses(refresh=True)
    await app.team.run("GPT_CODEX", RunRequest(prompt="x", cwd=env["workspace"], mode="chat"), RunContext())
    argv = json.loads((env["state"] / "codex-last-argv.json").read_text())
    assert argv[argv.index("--disable") + 1] == "plugins" and "apps" in argv


async def test_old_codex_is_not_given_unknown_flags(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_OLD", "1")
    await app.team.statuses(refresh=True)
    await app.team.run("GPT_CODEX", RunRequest(prompt="x", cwd=env["workspace"], mode="chat"), RunContext())
    argv = json.loads((env["state"] / "codex-last-argv.json").read_text())
    assert "--disable" not in argv


# --- corrections après relecture -------------------------------------------------------------

async def test_model_word_in_a_failed_answer_does_not_trigger_fallback(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_ERROR_TEXT", "Les tests échouent : django.core.exceptions.FieldError: Invalid model User")
    run_id, res = await app.team.run("CLAUDE_CODE", RunRequest(prompt="x", cwd=env["workspace"], mode="develop"),
                                     RunContext(purpose="develop", difficulty="HIGH"))
    assert not res.ok and res.fallback_from is None and res.model == "opus"
    assert app.team.router.unavailable["CLAUDE_CODE"] == set()
    assert len(runs(app)) == 1  # pas de seconde exécution sur un arbre déjà modifié


async def test_refusals_expire_after_an_hour(app, monkeypatch):
    import astra_backend.routing as routing
    r = app.team.router
    r.refuse("CLAUDE_CODE", "fable")
    assert {m["id"]: m for m in await app.team.models("CLAUDE_CODE")}["fable"]["unavailable"] is True
    later = routing.time.time() + r.REFUSAL_TTL + 1
    monkeypatch.setattr(routing.time, "time", lambda: later)  # horloge avancée, pas d'attente réelle
    assert {m["id"]: m for m in await app.team.models("CLAUDE_CODE")}["fable"]["unavailable"] is False


async def test_empty_catalog_is_not_cached(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_LOGGED_OUT", "1")
    app.team._catalog = None
    real = app.team._codex.resolve_executable
    app.team._codex.resolve_executable = lambda: None  # Codex introuvable un instant
    assert await app.team.gpt_catalog() == []
    app.team._codex.resolve_executable = real
    assert [m["id"] for m in await app.team.gpt_catalog()]  # relu tout de suite, pas 10 min de vide


def test_lightest_refused_model_goes_one_up(app):
    r = Router(app.db)
    r.refuse("CLAUDE_CODE", "haiku")
    assert r.pick("CLAUDE_CODE", "report", "report", None, [])["model"] == "sonnet"


def test_gpt_rank_compares_versions_as_numbers():
    assert gpt_rank("gpt-5.10-luna") > gpt_rank("gpt-5.9-luna")


async def test_fixed_models_and_efforts_are_validated(app):
    from astra_backend.app import RpcError
    import pytest

    for key, bad in [("codex.model", "-x"), ("claude.model", "opus\n"), ("codex.effort", "turbo"),
                     ("routing.table", {"gpt.chat": {"model": "opus\n"}})]:
        with pytest.raises(RpcError):
            await app.settings_set(key, bad)
    await app.settings_set("codex.model", "gpt-6-astra")
    await app.settings_set("claude.model", None)
    await app.settings_set("claude.effort", "xhigh")


async def test_no_fallback_run_after_mission_cancel(app, env, monkeypatch):
    monkeypatch.setenv("FAKE_UNSUPPORTED_MODELS", "gpt-9-astra")
    app.team.cancelled_missions.add("mis_x")  # annulée pendant le premier essai
    _, res = await app.team.run("GPT_CODEX", RunRequest(prompt="x", cwd=env["workspace"], mode="think"),
                                RunContext(mission_id="mis_x", purpose="plan"))
    assert not res.ok and res.fallback_from is None and len(runs(app)) == 1
