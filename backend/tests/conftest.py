import asyncio
import os
import stat
import sys
from pathlib import Path

import pytest

FAKE_DIR = Path(__file__).parent / "fake_cli"


def make_wrapper(bin_dir: Path, name: str, script: Path) -> Path:
    """Exécutable `codex` / `claude` qui lance la CLI simulée avec l'interpréteur des tests."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        path = bin_dir / f"{name}.cmd"
        path.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n')
    else:
        path = bin_dir / name
        path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


@pytest.fixture
def env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("ASTRA_DATA_DIR", str(data))
    monkeypatch.setenv("ASTRA_SECRETS_IN_MEMORY", "1")
    monkeypatch.setenv("FAKE_STATE_DIR", str(state))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))  # jamais le vrai ~/.codex de la machine
    bins = tmp_path / "bin"
    return {
        "tmp": tmp_path,
        "state": state,
        "codex": make_wrapper(bins, "codex", FAKE_DIR / "fake_codex.py"),
        "claude": make_wrapper(bins, "claude", FAKE_DIR / "fake_claude.py"),
        "workspace": tmp_path / "workspace",
    }


@pytest.fixture
async def app(env):
    from astra_backend.app import App

    a = App()
    a.db.set_setting("codex.executable", str(env["codex"]))
    a.db.set_setting("claude.executable", str(env["claude"]))
    a.db.set_setting("security.allowed_roots", [str(env["tmp"])])
    a.team.configure()
    env["workspace"].mkdir()
    events: list[tuple[str, dict]] = []
    a.bus.subscribe(lambda n, d: events.append((n, d)))
    a.events = events
    yield a
    await a.team.cancel_where()
    tasks = list(a.orch._mission_tasks.values()) + list(a.orch._chat_tasks.values())
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    a.db.close()


async def wait_for(predicate, timeout=20.0, interval=0.02):
    """Attend une condition (jamais de délai fixe)."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError("condition non atteinte dans le délai")
