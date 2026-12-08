#!/usr/bin/env python3
"""Codex CLI simulé pour les tests automatisés (jamais utilisé en production).

Reproduit le format JSONL réel de `codex exec --json` (voir fixtures/codex_exec_real.jsonl).
Variables : FAKE_STATE_DIR (compteurs), FAKE_REVIEW_VERDICTS (ex. "CHANGES_REQUESTED,APPROVED"),
FAKE_LOGGED_OUT=1, FAKE_OLD=1 (sans --output-schema), FAKE_SLOW=secondes, FAKE_FAIL=1,
FAKE_QUOTA=1 (limite d'usage atteinte ; texte du message non vérifié contre un vrai quota),
FAKE_UNSUPPORTED_MODELS=a,b (refus réel observé : « The 'x' model is not supported… »), FAKE_DIFFICULTY.
"""
import json
import os
import sys
import time
import uuid

args = sys.argv[1:]


def emit(obj):
    print(json.dumps(obj), flush=True)


def counter(name):
    d = os.environ.get("FAKE_STATE_DIR", ".")
    path = os.path.join(d, f"codex-{name}.count")
    n = int(open(path).read()) if os.path.exists(path) else 0
    open(path, "w").write(str(n + 1))
    return n


if args[:1] == ["--version"]:
    print("codex-cli 0.174.0-fake")
    sys.exit(0)
if args[:2] == ["login", "status"]:
    if os.environ.get("FAKE_LOGGED_OUT"):
        print("Not logged in", file=sys.stderr)
        sys.exit(1)
    print("Logged in using ChatGPT", file=sys.stderr)
    sys.exit(0)
if args[:1] in (["login"], ["logout"]):
    print("Simulated " + args[0])
    sys.exit(0)
if args[:2] == ["debug", "models"]:
    lv = [{"effort": e, "description": e} for e in ("low", "medium", "high", "xhigh")]
    print(json.dumps({"models": [
        {"slug": "gpt-9-luna", "display_name": "GPT-9-Luna", "description": "Rapide.", "visibility": "list", "supported_reasoning_levels": lv, "default_reasoning_level": "medium"},
        {"slug": "gpt-9-astra", "display_name": "GPT-9-Astra", "description": "Le plus fort.", "visibility": "list", "supported_reasoning_levels": lv, "default_reasoning_level": "high"},
        {"slug": "gpt-8-terra", "display_name": "GPT-8-Terra", "description": "Ancien.", "visibility": "hide", "supported_reasoning_levels": lv[:2], "default_reasoning_level": "medium"},
        {"slug": "codex-auto-review", "display_name": "Codex Auto Review", "visibility": "hide"}]}))
    sys.exit(0)
if args[:2] == ["exec", "--help"]:
    print("Commands:\n  resume\nOptions:\n  --json\n" + ("" if os.environ.get("FAKE_OLD") else "  --output-schema <FILE>\n  --disable <FEATURE>\n"))
    sys.exit(0)
if not args or args[0] != "exec":
    sys.exit(2)

prompt = sys.stdin.read()
counter("exec")
open(os.path.join(os.environ.get("FAKE_STATE_DIR", "."), "codex-last-argv.json"), "w").write(json.dumps(args))
thread = args[args.index("resume") + 1] if "resume" in args else str(uuid.uuid4())
emit({"type": "thread.started", "thread_id": thread})
emit({"type": "item.completed", "item": {"id": "item_0", "type": "error", "message": "avertissement non bloquant simulé"}})
emit({"type": "turn.started"})

slow = float(os.environ.get("FAKE_SLOW", "0") or 0)
if slow:
    time.sleep(slow)
if os.environ.get("FAKE_QUOTA"):
    msg = "You've hit your usage limit. Upgrade to Pro or try again in 3 hours 12 minutes."
    emit({"type": "error", "message": msg})
    emit({"type": "turn.failed", "error": {"message": msg}})
    sys.exit(1)
model = args[args.index("-m") + 1] if "-m" in args else None
if model and model in (os.environ.get("FAKE_UNSUPPORTED_MODELS") or "").split(","):
    msg = f"The '{model}' model is not supported when using Codex with a ChatGPT account."
    emit({"type": "error", "message": msg})
    emit({"type": "turn.failed", "error": {"message": msg}})
    sys.exit(1)
if os.environ.get("FAKE_FAIL"):
    emit({"type": "turn.failed", "error": {"message": "échec simulé"}})
    sys.exit(1)

schema = {}
if "--output-schema" in args:
    schema = json.load(open(args[args.index("--output-schema") + 1]))
props = schema.get("properties", {})


def strict_errors(node):
    """Règle du mode strict de l'API : chaque clé requise doit être une propriété."""
    errs = []
    if isinstance(node, dict):
        if "required" in node:
            extra = set(node["required"]) - set(node.get("properties", {}))
            errs += [f"Extra required key '{k}' supplied." for k in extra]
        for k, v in node.items():
            errs += strict_errors(list(v.values()) if k == "properties" else v)
    elif isinstance(node, list):
        for v in node:
            errs += strict_errors(v)
    return errs


if strict_errors(schema):
    emit({"type": "turn.failed", "error": {"message": "Invalid schema for response_format: " + " ".join(strict_errors(schema))}})
    sys.exit(1)

emit({"type": "item.completed", "item": {"id": "item_1", "type": "reasoning", "text": "Analyse simulée"}})
emit({"type": "item.completed", "item": {"id": "item_2", "type": "command_execution", "command": "ls", "aggregated_output": "README.md\n", "exit_code": 0, "status": "completed"}})

if "tasks" in props:
    out = {"summary": "Plan simulé : un module hello.", "analysis": "Besoin simple.", "architecture": "Un fichier hello.txt.",
           "decisions": ["Utiliser un fichier texte"], "risks": [],
           "tasks": [{"title": "Créer hello", "objective": "Créer hello.txt", "context": "", "requirements": ["Texte UTF-8"],
                      "acceptance_criteria": ["hello.txt existe"], "priority": "HIGH",
                      "difficulty": os.environ.get("FAKE_DIFFICULTY") or "HIGH"}]}
elif "verdict" in props:
    verdicts = (os.environ.get("FAKE_REVIEW_VERDICTS") or "APPROVED").split(",")
    v = verdicts[min(counter("review"), len(verdicts) - 1)]
    out = {"verdict": v, "summary": f"Revue simulée : {v}", "issues": [] if v == "APPROVED" else ["Ajouter une ligne"],
           "correction_tasks": [] if v == "APPROVED" else [{"title": "Corriger hello", "objective": "Ajouter une ligne à hello.txt",
                                                             "context": "", "requirements": [], "acceptance_criteria": ["2 lignes"], "priority": "MEDIUM",
                                                             "difficulty": "LOW"}]}
else:
    out = None

if "image_gen" in prompt:
    # Outil image_gen : présent seulement avec FAKE_IMAGE=1 (comme sur une offre payante), absent sinon (offre gratuite).
    if os.environ.get("FAKE_IMAGE"):
        import base64
        img_dir = os.path.join(os.environ["CODEX_HOME"], "generated_images", thread)
        os.makedirs(img_dir, exist_ok=True)
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
        open(os.path.join(img_dir, f"exec-{uuid.uuid4()}.png"), "wb").write(png)
        out_text = "Image générée."
    else:
        out_text = "IMAGE_TOOL_UNAVAILABLE"
    emit({"type": "item.completed", "item": {"id": "item_3", "type": "agent_message", "text": out_text}})
    emit({"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 0, "output_tokens": 20, "reasoning_output_tokens": 5}})
    sys.exit(0)

text = json.dumps(out) if out is not None else f"Réponse simulée de GPT à : {prompt.strip().splitlines()[-1][:80]}"
emit({"type": "item.completed", "item": {"id": "item_3", "type": "agent_message", "text": text}})
emit({"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 0, "output_tokens": 20, "reasoning_output_tokens": 5}})
