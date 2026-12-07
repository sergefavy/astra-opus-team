"""Contrats, Git, sécurité, mémoire, base de données."""

import json
from pathlib import Path

import pytest

from astra_backend.contracts import ContractError, cli_schema, extract_json, validate
from astra_backend.git_manager import GitError, GitRepo
from astra_backend.memory import CONTEXT_FILE, write_context_file
from astra_backend.security import SecurityError, ensure_inside, validate_project_dir

REQUEST = {"task_id": "TASK-001", "from": "GPT_CODEX", "to": "CLAUDE_CODE", "type": "DEVELOPMENT_REQUEST", "priority": "HIGH",
           "project": "PROJECT-001", "objective": "Développer le module de communication STM32", "context": "Voir ARCHITECTURE.md",
           "requirements": ["Utiliser C", "Respecter l'architecture existante", "Ajouter les tests"],
           "acceptance_criteria": ["Compilation réussie", "Tests réussis", "Documentation disponible"]}


def test_contract_examples_from_spec_validate():
    validate("development_request", REQUEST)
    report = {"task_id": "TASK-001", "agent": "CLAUDE_CODE", "status": "COMPLETED", "files_created": [], "files_modified": [],
              "tests_executed": [], "tests_passed": [], "tests_failed": [], "problems": [], "design_issues": [], "report": "ok"}
    validate("development_report", report)
    with pytest.raises(ContractError):
        validate("development_report", {**report, "status": "PRESQUE"})
    with pytest.raises(ContractError):
        validate("development_request", {**REQUEST, "task_id": "T1"})


def test_cli_schema_is_strict_compatible():
    s = json.dumps(cli_schema("development_request"))
    assert "pattern" not in s and "$schema" not in s


def test_extract_json_from_free_text():
    assert extract_json('Voici :\n```json\n{"a": 1}\n```\nFin') == {"a": 1}
    assert extract_json('blabla {"b": 2}') == {"b": 2}
    assert extract_json("rien") is None


def test_git_checkpoint_restore_is_non_destructive(env):
    root = env["tmp"] / "repo"
    root.mkdir()
    repo = GitRepo(root)
    repo.init()
    (root / "a.txt").write_text("v1")
    cp = repo.checkpoint("première version")
    (root / "a.txt").write_text("v2 non commité")
    res = repo.restore_checkpoint(cp["tag"])
    assert res["saved"] is not None  # l'état v2 a été sauvegardé avant
    assert (root / "a.txt").read_text() == "v1"
    assert repo.current_branch().startswith("astra/restore-")
    saved_sha = res["saved"]["sha"]
    assert "v2" in repo._git("show", f"{saved_sha}:a.txt").out
    with pytest.raises(GitError):
        repo.restore_checkpoint("main")


def test_git_changed_files_and_merge(env):
    root = env["tmp"] / "repo2"
    root.mkdir()
    repo = GitRepo(root)
    repo.init()
    (root / "a.txt").write_text("1")
    repo.commit_all("init")
    base = repo.head()
    repo.create_branch("astra/feature")
    (root / "a.txt").write_text("2")
    (root / "b.txt").write_text("new")
    changed = repo.changed_files_since(base)
    assert changed["created"] == ["b.txt"] and changed["modified"] == ["a.txt"]
    repo.commit_all("feature")
    repo.merge("astra/feature", "main")
    assert repo.current_branch() == "main" and (root / "b.txt").exists()
    with pytest.raises(GitError):
        repo.create_branch("bad..name")


def test_security_refuses_system_dirs(env):
    for bad in ["/", str(Path.home())] + (["/System", "/usr/bin"] if Path("/System").exists() else []):
        with pytest.raises(SecurityError):
            validate_project_dir(bad)
    ok = validate_project_dir(str(env["tmp"]), [str(env["tmp"])])
    assert ok == env["tmp"].resolve()
    with pytest.raises(SecurityError):
        validate_project_dir(str(env["tmp"]), [str(env["tmp"] / "autre")])
    with pytest.raises(SecurityError):
        ensure_inside(env["tmp"], "../../etc/passwd")


def test_context_file_keeps_user_text(env):
    root = env["tmp"]
    project = {"name": "Demo", "description": "But"}
    write_context_file(root, project)
    p = root / CONTEXT_FILE
    p.write_text(p.read_text(encoding="utf-8").replace("À compléter (langages", "C99 obligatoire (langages"), encoding="utf-8")
    write_context_file(root, project, "- décision A")
    write_context_file(root, project, "- décision B")
    text = p.read_text(encoding="utf-8")
    assert "C99 obligatoire" in text and "décision B" in text and "décision A" not in text
    assert text.count("ASTRA:AUTO:START") == 1


async def test_memory_is_isolated_per_project(app, env):
    p1 = app.projects.create("P1", str(env["workspace"]), "objectif 1")
    p2 = app.projects.create("P2", str(env["workspace"]), "objectif 2")
    app.memory.add(p1["id"], "decision", "Utiliser Rust")
    app.memory.add("__global__", "preference", "Réponses en français")
    d1, d2 = app.memory.digest(p1), app.memory.digest(p2)
    assert "Utiliser Rust" in d1 and "Utiliser Rust" not in d2
    assert "Réponses en français" in d1 and "Réponses en français" in d2


async def test_project_creation_and_backup(app, env):
    p = app.projects.create("Mon Projet", str(env["workspace"]), "Un test")
    root = Path(p["path"])
    assert (root / CONTEXT_FILE).exists() and (root / ".git").exists()
    assert GitRepo(root).log()[0]["subject"].startswith("chore: initialisation")
    with pytest.raises(SecurityError):
        app.projects.create("Mon Projet", str(env["workspace"]))  # dossier non vide
    backup = app.db.backup(env["tmp"] / "bk")
    assert backup.exists() and backup.stat().st_size > 0


@pytest.mark.parametrize("name", ["development_request", "development_report", "architect_plan", "review", "final_report"])
def test_cli_schema_keeps_property_names_and_required_keys(name):
    """Mode strict OpenAI : chaque clé de `required` doit exister dans `properties` (bug réel : `title`)."""
    def check(node):
        if isinstance(node, dict):
            if "required" in node:
                assert set(node["required"]) <= set(node.get("properties", {})), node["required"]
            for k, v in node.items():
                if k == "properties":
                    for sub in v.values():
                        check(sub)
                else:
                    check(v)
        elif isinstance(node, list):
            for v in node:
                check(v)
    check(cli_schema(name))


def test_database_migrates_old_missions_table(tmp_path):
    import sqlite3
    from astra_backend.database import Database
    path = tmp_path / "old.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE missions (id TEXT PRIMARY KEY, project_id TEXT, conversation_id TEXT, objective TEXT,"
                " state TEXT, paused INTEGER DEFAULT 0, cycle INTEGER DEFAULT 0, max_cycles INTEGER DEFAULT 3,"
                " branch TEXT, base_branch TEXT, plan TEXT, review TEXT, final_report TEXT, error TEXT,"
                " created_at REAL, updated_at REAL)")
    con.execute("INSERT INTO missions(id, state) VALUES ('msn_old', 'COMPLETED')")
    con.commit(); con.close()
    db = Database(path)
    row = db._conn.execute("SELECT id, merged_sha FROM missions").fetchone()
    assert row["id"] == "msn_old" and row["merged_sha"] is None
    db.close()
