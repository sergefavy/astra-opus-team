"""Gestion Git d'un projet, par la commande `git` officielle.

Principes :
- aucune opération ne détruit de travail : « restaurer un checkpoint » crée une
  nouvelle branche à partir du checkpoint après avoir sauvegardé l'état courant ;
- la fusion vers une branche protégée et la publication distante passent par
  une autorisation explicite (voir security.approvals) ;
- jamais de `push --force`, de `reset --hard` ni de `clean`.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import child_env, which

_IDENTITY = ["-c", "user.name=Astra-Opus Team", "-c", "user.email=astra-opus@localhost"]
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,120}$")
_REMOTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def _ref(value: str) -> str:
    """Référence Git passée en argument : jamais une option (`--output=…`), jamais de caractère de contrôle."""
    if not value or value.startswith("-") or any(c in value for c in "\x00\n\r\t ") or len(value) > 250:
        raise GitError(f"Référence Git invalide : {value!r}")
    return value
CHECKPOINT_PREFIX = "astra-cp-"


class GitError(RuntimeError):
    pass


@dataclass
class GitResult:
    code: int
    out: str
    err: str


class GitRepo:
    def __init__(self, path: Path | str):
        self.path = Path(path)

    # -- exécution ----------------------------------------------------------
    def _git(self, *args: str, check: bool = True, identity: bool = False, timeout: float = 60) -> GitResult:
        exe = which("git")
        if not exe:
            raise GitError("git est introuvable. Installez Git pour utiliser les projets.")
        argv = [exe, *(self._identity_args() if identity else []), *args]
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            argv, cwd=self.path, capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=child_env({"GIT_TERMINAL_PROMPT": "0"}), timeout=timeout, stdin=subprocess.DEVNULL, **kwargs,
        )
        res = GitResult(proc.returncode, proc.stdout, proc.stderr)
        if check and proc.returncode != 0:
            raise GitError(f"git {' '.join(args[:3])} : {proc.stderr.strip() or proc.stdout.strip()}")
        return res

    def _identity_args(self) -> list[str]:
        name = self._git("config", "user.name", check=False).out.strip()
        email = self._git("config", "user.email", check=False).out.strip()
        return [] if (name and email) else _IDENTITY

    # -- état ---------------------------------------------------------------
    def is_repo(self) -> bool:
        if not self.path.is_dir():
            return False
        res = self._git("rev-parse", "--is-inside-work-tree", check=False)
        return res.code == 0 and res.out.strip() == "true"

    def init(self, initial_branch: str = "main") -> None:
        self._git("init", "-b", initial_branch)

    def has_commits(self) -> bool:
        return self._git("rev-parse", "--verify", "HEAD", check=False).code == 0

    def current_branch(self) -> str | None:
        res = self._git("symbolic-ref", "--short", "HEAD", check=False)
        return res.out.strip() or None

    def head(self) -> str | None:
        res = self._git("rev-parse", "HEAD", check=False)
        return res.out.strip() if res.code == 0 else None

    def branches(self) -> list[dict[str, Any]]:
        res = self._git("for-each-ref", "--format=%(refname:short)\t%(objectname:short)\t%(HEAD)", "refs/heads", check=False)
        out = []
        for line in res.out.splitlines():
            name, sha, head = (line.split("\t") + ["", ""])[:3]
            out.append({"name": name, "sha": sha, "current": head == "*"})
        return out

    def status(self) -> list[dict[str, str]]:
        res = self._git("status", "--porcelain=v1", "-z", "--untracked-files=all")
        entries, parts, i = [], res.out.split("\0"), 0
        while i < len(parts):
            item = parts[i]
            if len(item) < 4:
                i += 1
                continue
            code, path = item[:2], item[3:]
            if code[0] in "RC":
                i += 1  # le chemin d'origine suit
            entries.append({"path": path, "index": code[0], "worktree": code[1], "kind": _kind(code)})
            i += 1
        return entries

    def is_dirty(self) -> bool:
        return bool(self.status())

    def log(self, limit: int = 50, ref: str | None = None) -> list[dict[str, Any]]:
        if not self.has_commits():
            return []
        fmt = "%H%x1f%h%x1f%an%x1f%at%x1f%s%x1f%D%x1e"
        args = ["log", f"-n{int(limit)}", f"--format={fmt}"] + ([_ref(ref)] if ref else [])
        res = self._git(*args)
        commits = []
        for rec in res.out.split("\x1e"):
            rec = rec.strip()
            if not rec:
                continue
            sha, short, author, ts, subject, refs = (rec.split("\x1f") + [""] * 6)[:6]
            commits.append({"sha": sha, "short": short, "author": author, "time": int(ts or 0), "subject": subject, "refs": refs})
        return commits

    def diff(self, base: str | None = None, target: str | None = None, path: str | None = None, max_bytes: int = 400_000) -> str:
        args = ["diff", "--no-color", "--no-ext-diff"]
        if base:
            args.append(_ref(base))
        if target:
            args.append(_ref(target))
        if path:
            args += ["--", path]
        text = self._git(*args).out
        if base is None and target is None and not path:
            # Inclure les fichiers non suivis, que `git diff` ignore.
            for e in self.status():
                if e["index"] == "?":
                    text += f"\n+++ nouveau fichier non suivi : {e['path']}\n"
        return text if len(text) <= max_bytes else text[:max_bytes] + "\n… (diff tronqué)\n"

    def changed_files_since(self, base: str) -> dict[str, list[str]]:
        """Fichiers réellement modifiés depuis un commit (commités ou non)."""
        created, modified, deleted = set(), set(), set()
        res = self._git("diff", "--name-status", "--no-renames", base, check=False)
        for line in res.out.splitlines():
            st, _, p = line.partition("\t")
            {"A": created, "D": deleted}.get(st[:1], modified).add(p)
        for e in self.status():
            if e["index"] == "?":
                created.add(e["path"])
        return {"created": sorted(created), "modified": sorted(modified - created), "deleted": sorted(deleted)}

    def tree(self, max_entries: int = 4000) -> list[str]:
        """Fichiers suivis et non suivis non ignorés."""
        res = self._git("ls-files", "--cached", "--others", "--exclude-standard", "-z", check=False)
        files = sorted({f for f in res.out.split("\0") if f})
        return files[:max_entries]

    # -- écriture -----------------------------------------------------------
    def commit_all(self, message: str, allow_empty: bool = False) -> str | None:
        self._git("add", "-A")
        if not allow_empty and not self._git("diff", "--cached", "--quiet", check=False).code:
            return None
        args = ["commit", "-m", message, "--no-verify"] + (["--allow-empty"] if allow_empty else [])
        self._git(*args, identity=True)
        return self.head()

    def checkpoint(self, label: str) -> dict[str, Any]:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", label).strip("-")[:40] or "checkpoint"
        sha = self.commit_all(f"astra: checkpoint — {label}", allow_empty=not self.has_commits())
        sha = sha or self.head()
        if not sha:
            raise GitError("Impossible de créer un checkpoint sans commit.")
        tag = f"{CHECKPOINT_PREFIX}{time.strftime('%Y%m%d-%H%M%S')}-{safe}"
        self._git("tag", "-a", tag, "-m", label, sha, identity=True)
        return {"tag": tag, "sha": sha, "label": label}

    def checkpoints(self) -> list[dict[str, Any]]:
        res = self._git("for-each-ref", f"refs/tags/{CHECKPOINT_PREFIX}*", "--sort=-creatordate",
                        "--format=%(refname:short)\t%(*objectname:short)\t%(creatordate:unix)\t%(contents:subject)", check=False)
        out = []
        for line in res.out.splitlines():
            tag, sha, ts, label = (line.split("\t") + ["", "", ""])[:4]
            out.append({"tag": tag, "sha": sha, "time": int(ts or 0), "label": label})
        return out

    def create_branch(self, name: str, start: str | None = None, switch: bool = True) -> None:
        if not _BRANCH_RE.match(name) or ".." in name or name.startswith("-"):
            raise GitError(f"Nom de branche invalide : {name}")
        if start:
            _ref(start)
        if switch:
            self._git("switch", "-c", name, *([start] if start else []))
        else:
            self._git("branch", name, *([start] if start else []))

    def switch(self, name: str) -> None:
        if self.is_dirty():
            raise GitError("Des modifications ne sont pas enregistrées : créez un checkpoint avant de changer de branche.")
        self._git("switch", _ref(name))

    def restore_checkpoint(self, tag: str) -> dict[str, Any]:
        """Restauration non destructive : sauvegarde puis nouvelle branche au checkpoint."""
        if not tag.startswith(CHECKPOINT_PREFIX):
            raise GitError("Seuls les checkpoints Astra peuvent être restaurés ici.")
        saved = None
        if self.is_dirty():
            saved = self.checkpoint("sauvegarde avant restauration")
        branch = f"astra/restore-{time.strftime('%Y%m%d-%H%M%S')}"
        self._git("switch", "-c", branch, tag)
        return {"branch": branch, "saved": saved}

    def merge(self, source: str, target: str) -> str:
        if self.is_dirty():
            raise GitError("Arbre de travail non propre : fusion refusée.")
        _ref(source)
        self._git("switch", _ref(target))
        res = self._git("merge", "--no-ff", "-m", f"astra: fusion de {source} dans {target}", source, check=False, identity=True)
        if res.code != 0:
            self._git("merge", "--abort", check=False)
            raise GitError(f"Conflit de fusion : {res.out.strip()[-500:]} {res.err.strip()[-500:]}")
        return self.head() or ""

    def remotes(self) -> list[str]:
        return self._git("remote", check=False).out.split()

    def push(self, remote: str, branch: str) -> str:
        if not _REMOTE_RE.match(remote or ""):
            raise GitError(f"Nom de dépôt distant invalide : {remote!r}")
        if not _BRANCH_RE.match(branch or "") or branch.startswith("-") or ".." in branch:
            raise GitError(f"Nom de branche invalide : {branch!r}")
        # Référence complète et explicite : ni forçage (+), ni suppression (:x), ni autre destination.
        res = self._git("push", remote, f"refs/heads/{branch}:refs/heads/{branch}", timeout=180)
        return (res.out + res.err).strip()


def _kind(code: str) -> str:
    if code == "??":
        return "untracked"
    c = code.strip()[:1]
    return {"A": "added", "M": "modified", "D": "deleted", "R": "renamed", "C": "copied", "U": "conflict"}.get(c, "modified")
