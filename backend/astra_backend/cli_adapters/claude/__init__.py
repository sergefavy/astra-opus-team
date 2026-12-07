"""ClaudeCodeAdapter — Claude Code CLI officiel (ingénieur principal).

Permissions, toujours via les mécanismes officiels de Claude Code :
- réflexion, revue, rapport, discussion : `--permission-mode plan` (lecture seule) ;
- développement : `--permission-mode acceptEdits` (modifications de fichiers
  dans le dossier du projet) et `--permission-prompts none` : toute action qui
  demanderait une confirmation est refusée, jamais acceptée à la place de
  l'utilisateur. Les commandes autorisées (tests, build) sont listées
  explicitement par projet via `--allowedTools`.
Jamais `bypassPermissions`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..base import AgentStatus, CliAdapter, NormEvent, RunRequest, run_capture, summarize

_TOOL_KEYS = ("file_path", "path", "command", "pattern", "url", "query", "description", "notebook_path")


class ClaudeCodeAdapter(CliAdapter):
    agent = "CLAUDE_CODE"
    display_name = "Claude Code CLI"
    executable_names = ("claude",)
    required_flags = {
        "--output-format stream-json": (["--help"], "stream-json"),
        "--json-schema": (["--help"], "--json-schema"),
        "--permission-mode": (["--help"], "--permission-mode"),
        "--permission-prompts": (["--help"], "--permission-prompts"),
        "--include-partial-messages": (["--help"], "--include-partial-messages"),
    }

    async def _auth_status(self, exe: str, st: AgentStatus) -> None:
        code, out, err = await run_capture([exe, "auth", "status"])
        try:
            info = json.loads(out)
        except ValueError:
            st.logged_in = False
            st.auth_detail = (err or out).strip()[:200] or f"code {code}"
            return
        st.logged_in = bool(info.get("loggedIn"))
        st.auth_method = info.get("authMethod")
        st.auth_detail = info.get("email") or info.get("apiProvider")

    def login_argv(self, exe: str) -> list[str]:
        # Flux officiel : ouvre le navigateur sur la page de connexion Claude.
        return [exe, "auth", "login"]

    def logout_argv(self, exe: str) -> list[str]:
        return [exe, "auth", "logout"]

    def build_argv(self, exe: str, req: RunRequest, workdir: Path) -> list[str]:
        argv = [exe, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
        if req.mode == "develop":
            argv += ["--permission-mode", "acceptEdits", "--permission-prompts", "none"]
            if req.allowed_tools:
                argv += ["--allowedTools", *req.allowed_tools]
        else:
            argv += ["--permission-mode", "plan", "--permission-prompts", "none"]
        if req.model:
            argv += ["--model", req.model]
        if req.effort:
            argv += ["--effort", req.effort]
        if req.resume_session:
            argv += ["--resume", req.resume_session]
        if req.output_schema is not None:
            argv += ["--json-schema", json.dumps(req.output_schema, separators=(",", ":"))]
        if req.system_append:
            argv += ["--append-system-prompt", req.system_append]
        return argv

    def parse_line(self, line: str, state: dict[str, Any]) -> list[NormEvent]:
        try:
            obj = json.loads(line)
        except ValueError:
            return [{"type": "warning", "message": summarize(line, 400)}]
        t = obj.get("type")
        if t == "system":
            if obj.get("subtype") == "init":
                state["session_id"] = obj.get("session_id")
                return [{"type": "session", "session_id": state["session_id"], "model": obj.get("model")}]
            return []
        if t == "stream_event":
            ev = obj.get("event") or {}
            if ev.get("type") == "content_block_delta":
                delta = ev.get("delta") or {}
                if delta.get("type") == "text_delta":
                    return [{"type": "text_delta", "text": delta.get("text", "")}]
                if delta.get("type") == "thinking_delta":
                    return [{"type": "reasoning_delta", "text": delta.get("thinking", "")}]
            return []
        if t == "assistant":
            out: list[NormEvent] = []
            for block in (obj.get("message") or {}).get("content") or []:
                if block.get("type") == "text" and block.get("text"):
                    state["text_parts"].append(block["text"])
                    out.append({"type": "text", "text": block["text"]})
                elif block.get("type") == "tool_use":
                    inp = block.get("input") or {}
                    hint = next((inp[k] for k in _TOOL_KEYS if k in inp), "")
                    name = block.get("name", "outil")
                    out.append({"type": "tool", "name": name, "summary": summarize(hint), "status": "running", "id": block.get("id")})
                    if name in ("Write", "Edit", "MultiEdit", "NotebookEdit") and hint:
                        out.append({"type": "file_change", "changes": [{"path": hint, "kind": "add" if name == "Write" else "update"}]})
            return out
        if t == "user":
            out = []
            content = (obj.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_result":
                    out.append({"type": "tool", "name": "résultat", "id": block.get("tool_use_id"),
                                "status": "error" if block.get("is_error") else "completed",
                                "summary": summarize(_flatten(block.get("content")), 200)})
            return out
        if t == "result":
            usage = obj.get("usage") or {}
            state["usage"] = {
                "input_tokens": usage.get("input_tokens", 0),
                "cache_read_input_tokens": usage.get("cache_read_input_tokens", 0),
                "cache_creation_input_tokens": usage.get("cache_creation_input_tokens", 0),
                "output_tokens": usage.get("output_tokens", 0),
                "cost_usd": obj.get("total_cost_usd"),
                "num_turns": obj.get("num_turns"),
                "duration_ms": obj.get("duration_ms"),
            }
            state["session_id"] = obj.get("session_id") or state.get("session_id")
            state["is_error"] = bool(obj.get("is_error")) or obj.get("subtype") != "success"
            state["final_text"] = obj.get("result") or ""
            structured = obj.get("structured_output")
            if isinstance(structured, str):
                try:
                    structured = json.loads(structured)
                except ValueError:
                    pass
            state["structured"] = structured
            out = [{"type": "usage", **state["usage"]}]
            denials = obj.get("permission_denials") or []
            if denials:
                names = sorted({d.get("tool_name", "?") for d in denials})
                out.append({"type": "warning", "message": f"Actions refusées par les permissions de Claude Code : {', '.join(names)}"})
            if state["is_error"]:
                state["error"] = state["final_text"] or f"Claude Code : {obj.get('subtype')}"
                out.append({"type": "error", "message": state["error"]})
            out.append({"type": "result", "text": state["final_text"], "structured": structured, "is_error": state["is_error"]})
            return out
        return []


def _flatten(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(c.get("text", "") for c in content if isinstance(c, dict))
    return ""
