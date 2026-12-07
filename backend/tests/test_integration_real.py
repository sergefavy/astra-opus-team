"""Tests d'intégration avec les VRAIES CLI connectées.

Exclus par défaut (consomment du quota). Lancement explicite :

    cd backend
    ASTRA_CODEX_MODEL=gpt-6-luna PYTHONPATH=tests .venv/bin/python -m pytest -m integration -q

Prérequis : `codex login` et `claude auth login` faits avec les outils officiels.
"""

import os

import pytest

from astra_backend.cli_adapters import ClaudeCodeAdapter, CodexAdapter, RunRequest
from astra_backend.contracts import cli_schema, validate

pytestmark = pytest.mark.integration


async def test_real_detection():
    for adapter in (CodexAdapter(), ClaudeCodeAdapter()):
        st = await adapter.status()
        assert st.state == "ready", f"{adapter.display_name} : {st.state} {st.error or ''}"


async def test_real_codex_structured_review(tmp_path):
    req = RunRequest("Fais une revue d'un dépôt vide : verdict APPROVED, rien à corriger.", tmp_path, "review",
                     model=os.environ.get("ASTRA_CODEX_MODEL"), effort="low", output_schema=cli_schema("review"))
    res = await CodexAdapter().run("it-codex", req, lambda e: None, tmp_path / "w")
    assert res.ok, res.error
    validate("review", res.structured)


async def test_real_claude_streams_and_respects_plan_mode(tmp_path):
    events = []
    req = RunRequest("Crée un fichier interdit.txt contenant 'x', puis réponds 'fini'.", tmp_path, "chat", model="haiku")
    res = await ClaudeCodeAdapter().run("it-claude", req, events.append, tmp_path / "w")
    assert res.ok, res.error
    assert any(e["type"] == "text_delta" for e in events)
    assert not (tmp_path / "interdit.txt").exists()  # mode plan : lecture seule respectée
