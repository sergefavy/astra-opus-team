#!/usr/bin/env python3
"""Claude Code CLI simulé pour les tests automatisés (jamais utilisé en production).

Reproduit le format réel de `claude -p --output-format stream-json --verbose
--include-partial-messages` (voir fixtures/claude_stream_real.jsonl).
Variables : FAKE_LOGGED_OUT=1, FAKE_OLD=1, FAKE_SLOW=secondes, FAKE_UNSTRUCTURED=1,
FAKE_STATE_DIR, FAKE_QUOTA=1 (limite d'usage de l'abonnement atteinte), FAKE_CREDIT_MODELS=fable (modèle soumis à crédits).
"""
import json
import os
import sys
import time
import uuid

args = sys.argv[1:]


def emit(obj):
    print(json.dumps(obj), flush=True)


if args[:1] == ["--version"]:
    print("2.1.332 (Claude Code) fake")
    sys.exit(0)
if args[:1] == ["--help"]:
    flags = "--output-format stream-json --permission-mode --permission-prompts --include-partial-messages"
    print(flags + ("" if os.environ.get("FAKE_OLD") else " --json-schema"))
    sys.exit(0)
if args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": not os.environ.get("FAKE_LOGGED_OUT"), "authMethod": "claude.ai", "email": "test@example.com"}))
    sys.exit(0)
if args[:1] == ["auth"]:
    print("Simulated auth " + " ".join(args[1:]))
    sys.exit(0)
if "-p" not in args:
    sys.exit(2)

prompt = sys.stdin.read()
state_dir = os.environ.get("FAKE_STATE_DIR", ".")
open(os.path.join(state_dir, "claude-last-argv.json"), "w").write(json.dumps(args))
open(os.path.join(state_dir, "claude.pid"), "w").write(str(os.getpid()))
session = args[args.index("--resume") + 1] if "--resume" in args else str(uuid.uuid4())
mode = args[args.index("--permission-mode") + 1]
emit({"type": "system", "subtype": "init", "session_id": session, "model": "fake-claude", "cwd": os.getcwd(), "permissionMode": mode})

slow = float(os.environ.get("FAKE_SLOW", "0") or 0)
if slow:
    time.sleep(slow)

if os.environ.get("FAKE_QUOTA"):
    emit({"type": "result", "subtype": "success", "is_error": True, "result": "Claude AI usage limit reached|1796738972",
          "session_id": session, "usage": {}, "total_cost_usd": 0})
    sys.exit(1)

model = args[args.index("--model") + 1] if "--model" in args else None
if model and model in (os.environ.get("FAKE_CREDIT_MODELS") or "").split(","):
    # Refus réel observé (déc. 2026) pour Fable sur un abonnement sans crédits d'usage.
    emit({"type": "result", "subtype": "success", "is_error": True, "session_id": session, "usage": {}, "total_cost_usd": 0,
          "result": f"{model} requires usage credits. Switch to another model, or manage usage credits at https://claude.ai/settings/usage, to continue."})
    sys.exit(1)

if os.environ.get("FAKE_ERROR_TEXT"):
    # Échec après du travail réel (outil lancé), dont le texte cite par hasard une erreur de « model ».
    emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "tu0", "name": "Bash", "input": {"command": "pytest"}}]}})
    emit({"type": "result", "subtype": "error_max_turns", "is_error": True, "session_id": session, "usage": {}, "total_cost_usd": 0,
          "result": os.environ["FAKE_ERROR_TEXT"]})
    sys.exit(1)

schema = json.loads(args[args.index("--json-schema") + 1]) if "--json-schema" in args else {}
props = schema.get("properties", {})
structured = None
text = "Réponse simulée de Claude."

if "files_created" in props:
    if mode != "acceptEdits":
        text, structured = "Mode lecture seule : rien modifié.", None
    else:
        task_id = prompt.split('"task_id": "')[1].split('"')[0] if '"task_id": "' in prompt else "TASK-000"
        path = os.path.join(os.getcwd(), "hello.txt")
        existed = os.path.exists(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"bonjour {task_id}\n")
        emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "tu1", "name": "Edit" if existed else "Write", "input": {"file_path": path}}]}})
        emit({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "ok"}]}})
        structured = {"task_id": task_id, "agent": "CLAUDE_CODE", "status": "COMPLETED",
                      "files_created": [] if existed else ["hello.txt"], "files_modified": ["hello.txt"] if existed else [],
                      "tests_executed": ["cat hello.txt"], "tests_passed": ["cat hello.txt"], "tests_failed": [],
                      "problems": [], "design_issues": [], "report": f"{task_id} réalisé : hello.txt mis à jour."}
        text = json.dumps(structured)
elif "markdown" in props:
    structured = {"title": "Rapport", "summary": "Mission simulée réussie.", "deliverables": ["hello.txt"], "tests": ["cat hello.txt"],
                  "known_issues": [], "next_steps": [], "markdown": "# Rapport final\n\nMission simulée réussie.\n"}
    text = json.dumps(structured)

if os.environ.get("FAKE_UNSTRUCTURED"):
    structured, text = None, "J'ai fini mais sans JSON."

for chunk in [text[i:i + 12] for i in range(0, len(text), 12)]:
    emit({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": chunk}}, "session_id": session})
emit({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}, "session_id": session})
emit({"type": "result", "subtype": "success", "is_error": False, "result": text, "structured_output": structured, "session_id": session,
      "total_cost_usd": 0.001, "num_turns": 1, "duration_ms": 10, "usage": {"input_tokens": 10, "output_tokens": 5}, "permission_denials": []})
