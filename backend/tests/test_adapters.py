"""Détection des CLI et normalisation de leurs sorties (formats réels capturés)."""

import json
from pathlib import Path

from astra_backend.cli_adapters import ClaudeCodeAdapter, CodexAdapter, RunRequest

FIX = Path(__file__).parent / "fixtures"


def parse_all(adapter, name):
    state = {"text_parts": [], "usage": {}, "session_id": None}
    events = []
    for line in (FIX / name).read_text().splitlines():
        events += adapter.parse_line(line, state)
    return events, state


def test_codex_real_output_is_normalized():
    events, state = parse_all(CodexAdapter(), "codex_exec_real.jsonl")
    types = [e["type"] for e in events]
    assert types[0] == "session" and state["session_id"]
    assert "warning" in types  # l'item « error » non bloquant devient un avertissement
    assert state["structured"] == {"answer": "ok"}
    assert state["usage"]["input_tokens"] > 0
    assert not state.get("is_error")


def test_claude_real_output_is_normalized():
    events, state = parse_all(ClaudeCodeAdapter(), "claude_stream_real.jsonl")
    types = [e["type"] for e in events]
    assert types[0] == "session"
    assert "text_delta" in types and "usage" in types and types[-1] == "result"
    assert state["final_text"] == "ok"
    assert state["usage"]["cost_usd"] > 0
    assert not state["is_error"]


def test_codex_argv_is_read_only_by_default(tmp_path):
    a = CodexAdapter()
    argv = a.build_argv("codex", RunRequest("x", tmp_path, "develop", model="m", effort="high", output_schema={}), tmp_path)
    assert 'sandbox_mode="read-only"' in argv and 'approval_policy="never"' in argv
    assert "--dangerously-bypass-approvals-and-sandbox" not in argv
    assert argv[-1] == "-"  # consigne par stdin
    resumed = a.build_argv("codex", RunRequest("x", tmp_path, "think", resume_session="abc"), tmp_path)
    assert resumed[:4] == ["codex", "exec", "resume", "abc"]


def test_claude_argv_never_bypasses_permissions(tmp_path):
    a = ClaudeCodeAdapter()
    dev = a.build_argv("claude", RunRequest("x", tmp_path, "develop", allowed_tools=["Bash(npm test:*)"]), tmp_path)
    assert dev[dev.index("--permission-mode") + 1] == "acceptEdits"
    assert dev[dev.index("--permission-prompts") + 1] == "none"
    assert "bypassPermissions" not in dev and "--dangerously-skip-permissions" not in dev
    chat = a.build_argv("claude", RunRequest("x", tmp_path, "chat"), tmp_path)
    assert chat[chat.index("--permission-mode") + 1] == "plan"


async def test_detection_ready(env):
    st = await CodexAdapter(str(env["codex"])).status()
    assert st.state == "ready" and st.version == "0.174.0" and st.auth_method == "ChatGPT"
    st = await ClaudeCodeAdapter(str(env["claude"])).status()
    assert st.state == "ready" and st.logged_in


async def test_detection_absent_obsolete_disconnected(env, monkeypatch):
    assert (await CodexAdapter(str(env["tmp"] / "nope")).status()).state == "absent"
    monkeypatch.setenv("FAKE_OLD", "1")
    st = await CodexAdapter(str(env["codex"])).status()
    assert st.state == "obsolete" and "exec --output-schema" in st.missing_features
    monkeypatch.delenv("FAKE_OLD")
    monkeypatch.setenv("FAKE_LOGGED_OUT", "1")
    assert (await CodexAdapter(str(env["codex"])).status()).state == "disconnected"
    assert (await ClaudeCodeAdapter(str(env["claude"])).status()).state == "disconnected"


async def test_streaming_events_arrive_in_order(env):
    a = ClaudeCodeAdapter(str(env["claude"]))
    seen = []
    res = await a.run("r1", RunRequest("Bonjour", env["tmp"], "chat"), seen.append, env["tmp"] / "w")
    types = [e["type"] for e in seen]
    assert res.ok and res.session_id
    assert types[0] == "session" and types.count("text_delta") >= 2 and types[-1] == "result"
    assert "".join(e["text"] for e in seen if e["type"] == "text_delta") == res.text


async def test_cancel_kills_process(env, monkeypatch):
    import asyncio
    monkeypatch.setenv("FAKE_SLOW", "30")
    a = CodexAdapter(str(env["codex"]))
    task = asyncio.create_task(a.run("r2", RunRequest("x", env["tmp"], "think"), lambda e: None, env["tmp"] / "w"))
    from conftest import wait_for
    await wait_for(lambda: "r2" in a.running())
    assert await a.cancel("r2")
    res = await asyncio.wait_for(task, 10)
    assert res.cancelled and not res.ok and "Interrompu" in res.error


async def test_resume_passes_session(env):
    a = ClaudeCodeAdapter(str(env["claude"]))
    res = await a.run("r3", RunRequest("x", env["tmp"], "chat", resume_session="sess-42"), lambda e: None, env["tmp"] / "w")
    argv = json.loads((env["state"] / "claude-last-argv.json").read_text())
    assert argv[argv.index("--resume") + 1] == "sess-42" and res.session_id == "sess-42"
