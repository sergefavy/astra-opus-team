"""CodexAdapter — Codex CLI officiel (agent GPT, architecte).

GPT réfléchit : par défaut il tourne dans le bac à sable officiel de Codex en
lecture seule (`sandbox_mode="read-only"`) et sans demande d'élévation
(`approval_policy="never"` : toute commande hors bac à sable est refusée, pas
contournée). L'écriture n'est possible que si le workflow l'autorise.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..base import AgentStatus, CliAdapter, NormEvent, RunRequest, run_capture, summarize


class CodexAdapter(CliAdapter):
    agent = "GPT_CODEX"
    display_name = "Codex CLI"
    executable_names = ("codex",)
    required_flags = {
        "exec --json": (["exec", "--help"], "--json"),
        "exec --output-schema": (["exec", "--help"], "--output-schema"),
        "exec resume": (["exec", "--help"], "resume"),
    }

    def __init__(self, executable_override: str | None = None, allow_write: bool = False):
        super().__init__(executable_override)
        self.allow_write = allow_write

    async def _auth_status(self, exe: str, st: AgentStatus) -> None:
        code, out, err = await run_capture([exe, "login", "status"])
        text = (out + err).strip()
        last = text.splitlines()[-1] if text else ""
        st.logged_in = code == 0 and "logged in" in text.lower() and "not logged in" not in text.lower()
        if st.logged_in:
            st.auth_method = "ChatGPT" if "chatgpt" in text.lower() else ("Clé API" if "api key" in text.lower() else "inconnu")
        st.auth_detail = last[:200] or None

    def login_argv(self, exe: str) -> list[str]:
        # Flux officiel : ouvre le navigateur sur la page de connexion ChatGPT.
        return [exe, "login"]

    def logout_argv(self, exe: str) -> list[str]:
        return [exe, "logout"]

    def sandbox_for(self, mode: str) -> str:
        if mode == "develop" and self.allow_write:
            return "workspace-write"
        return "read-only"

    def prepare(self, req: RunRequest, workdir: Path) -> None:
        if req.output_schema is not None:
            workdir.mkdir(parents=True, exist_ok=True)
            (workdir / "output-schema.json").write_text(json.dumps(req.output_schema), encoding="utf-8")

    def build_argv(self, exe: str, req: RunRequest, workdir: Path) -> list[str]:
        argv = [exe, "exec"]
        if req.resume_session:
            argv += ["resume", req.resume_session]
        argv += [
            "--json",
            "--skip-git-repo-check",
            "-c", f'sandbox_mode="{self.sandbox_for(req.mode)}"',
            "-c", 'approval_policy="never"',
        ]
        if req.model:
            argv += ["-m", req.model]
        if req.effort:
            argv += ["-c", f'model_reasoning_effort="{req.effort}"']
        if req.output_schema is not None:
            argv += ["--output-schema", str(workdir / "output-schema.json")]
        argv.append("-")  # consigne lue sur stdin : pas de problème de guillemets
        return argv

    def stdin_payload(self, req: RunRequest) -> str:
        if req.system_append:
            return f"{req.system_append}\n\n---\n\n{req.prompt}"
        return req.prompt

    def parse_line(self, line: str, state: dict[str, Any]) -> list[NormEvent]:
        try:
            obj = json.loads(line)
        except ValueError:
            return [{"type": "warning", "message": summarize(line, 400)}]
        t = obj.get("type")
        if t == "thread.started":
            state["session_id"] = obj.get("thread_id")
            return [{"type": "session", "session_id": state["session_id"]}]
        if t == "turn.completed":
            usage = obj.get("usage") or {}
            state["usage"] = {
                "input_tokens": usage.get("input_tokens", 0),
                "cached_input_tokens": usage.get("cached_input_tokens", 0),
                "output_tokens": usage.get("output_tokens", 0),
                "reasoning_output_tokens": usage.get("reasoning_output_tokens", 0),
            }
            return [{"type": "usage", **state["usage"]}, *self._final(state)]
        if t in ("turn.failed", "error"):
            msg = (obj.get("error") or {}).get("message") if t == "turn.failed" else obj.get("message")
            state["error"] = msg or "Erreur Codex."
            state["is_error"] = True
            return [{"type": "error", "message": state["error"]}]
        if t in ("item.started", "item.updated", "item.completed"):
            return self._item(obj.get("item") or {}, t == "item.completed", state)
        return []

    def _final(self, state: dict[str, Any]) -> list[NormEvent]:
        text = state["text_parts"][-1] if state["text_parts"] else ""
        state["final_text"] = text
        structured = None
        try:
            structured = json.loads(text) if text else None
        except ValueError:
            structured = None
        state["structured"] = structured
        return [{"type": "result", "text": text, "structured": structured, "is_error": False}]

    def _item(self, item: dict[str, Any], done: bool, state: dict[str, Any]) -> list[NormEvent]:
        kind = item.get("type")
        status = "completed" if done else "running"
        if kind == "agent_message" and done:
            text = item.get("text", "")
            state["text_parts"].append(text)
            return [{"type": "text", "text": text}]
        if kind == "reasoning" and done:
            return [{"type": "reasoning", "text": item.get("text", "")}]
        if kind == "command_execution":
            return [{
                "type": "command", "status": item.get("status", status), "command": item.get("command", ""),
                "exit_code": item.get("exit_code"), "output": (item.get("aggregated_output") or "")[-2000:],
            }]
        if kind == "file_change" and done:
            return [{"type": "file_change", "changes": [
                {"path": c.get("path"), "kind": c.get("kind")} for c in item.get("changes", [])
            ]}]
        if kind == "mcp_tool_call":
            return [{"type": "tool", "name": f"{item.get('server')}/{item.get('tool')}", "summary": summarize(item.get("arguments", "")), "status": item.get("status", status)}]
        if kind == "web_search":
            return [{"type": "tool", "name": "web_search", "summary": summarize(item.get("query", "")), "status": status}]
        if kind == "todo_list":
            items = item.get("items") or []
            return [{"type": "tool", "name": "plan", "summary": summarize("; ".join(f"{'✓' if i.get('completed') else '·'} {i.get('text')}" for i in items), 300), "status": status}]
        if kind == "error" and done:
            # Codex signale aussi des avertissements non bloquants sous forme d'items « error ».
            return [{"type": "warning", "message": item.get("message", "")}]
        return []
