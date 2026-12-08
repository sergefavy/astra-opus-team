"""CodexAdapter — Codex CLI officiel (agent GPT, architecte).

GPT réfléchit : par défaut il tourne dans le bac à sable officiel de Codex en
lecture seule (`sandbox_mode="read-only"`) et sans demande d'élévation
(`approval_policy="never"` : toute commande hors bac à sable est refusée, pas
contournée). L'écriture n'est possible que si le workflow l'autorise.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from ..base import AgentStatus, CliAdapter, NormEvent, RunRequest, run_capture, summarize


# Exécutables de Codex qui acceptent `--disable <FEATURE>` (relevé dans `codex exec --help`).
_LEAN_OK: dict[str, bool] = {}
# Fonctions coupées à chaque appel : leurs consignes pèsent ~15 % du contexte (mesuré : 81 700 → 69 400 caractères
# pour les plugins, −3 200 pour les apps) et l'équipe ne s'en sert pas. La génération d'images reste active.
LEAN_DISABLE = ("plugins", "apps")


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

    async def _missing_features(self, exe: str) -> list[str]:
        missing = await super()._missing_features(exe)
        _, out, err = await run_capture([exe, "exec", "--help"])
        _LEAN_OK[exe] = "--disable" in out + err
        return missing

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
        if _LEAN_OK.get(exe) and req.mode != "image":  # la compétence imagegen vit dans les plugins
            for feature in LEAN_DISABLE:
                argv += ["--disable", feature]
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


# ---------------------------------------------------------------------------
# Quota de l'abonnement ChatGPT utilisé par Codex
# ---------------------------------------------------------------------------
def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()


def read_codex_quota(home: Path | str | None = None, max_files: int = 5) -> dict[str, Any] | None:
    """Dernier état de quota écrit par Codex dans ses journaux de session.

    Lecture au mieux : on ne garde que le champ `rate_limits` (pourcentage utilisé,
    fenêtre, heure de réinitialisation, offre). Le texte des conversations et les
    fichiers d'authentification ne sont jamais lus ni renvoyés.
    """
    root = (Path(home) if home else codex_home()) / "sessions"
    if not root.is_dir():
        return None
    # Chemins datés AAAA/MM/JJ/rollout-<horodatage>-… : l'ordre du chemin est l'ordre chronologique.
    files = sorted(root.glob("*/*/*/rollout-*.jsonl"), key=lambda f: f.relative_to(root).as_posix(), reverse=True)
    for f in files[:max_files]:
        try:
            with f.open("rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 512 * 1024))
                lines = fh.read().decode("utf-8", "replace").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if '"rate_limits"' not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            rl = (obj.get("payload") or {}).get("rate_limits") if isinstance(obj.get("payload"), dict) else obj.get("rate_limits")
            if not isinstance(rl, dict):
                continue
            try:
                summary = _quota_summary(rl, f.stat().st_mtime)
            except (OSError, TypeError, ValueError):
                summary = None
            if summary:
                return summary
    return None


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _quota_summary(rl: dict[str, Any], observed_at: float) -> dict[str, Any] | None:
    now = time.time()
    windows = []
    for w in (rl.get("primary"), rl.get("secondary")):
        if not isinstance(w, dict) or _num(w.get("used_percent")) is None:
            continue
        resets_at = _num(w.get("resets_at"))
        if resets_at is None and _num(w.get("resets_in_seconds")) is not None:
            resets_at = observed_at + _num(w["resets_in_seconds"])
        minutes = _num(w.get("window_minutes"))
        if resets_at is not None:
            expired = resets_at <= now
        else:  # sans heure de réinitialisation, un relevé plus vieux que sa fenêtre ne dit plus rien
            expired = minutes is None or observed_at + minutes * 60 <= now
        windows.append({"used": _num(w["used_percent"]), "resets_at": resets_at, "minutes": minutes, "expired": expired})
    if not windows:
        return None
    active = [w for w in windows if not w["expired"]]
    if not active:
        soonest = min(windows, key=lambda w: w["resets_at"] or 0)
        return {"used_percent": 0.0, "window_minutes": soonest["minutes"], "resets_at": soonest["resets_at"], "reached": False,
                "plan_type": rl.get("plan_type"), "observed_at": observed_at}
    w = max(active, key=lambda x: x["used"])
    return {
        "used_percent": w["used"],
        "window_minutes": w["minutes"],
        "resets_at": w["resets_at"],
        "reached": w["used"] >= 100 or (bool(rl.get("rate_limit_reached_type")) and len(active) == len(windows)),
        "plan_type": rl.get("plan_type"),
        "observed_at": observed_at,
    }
