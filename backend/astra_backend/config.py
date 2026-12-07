"""Chemins de l'application et environnement des processus enfants."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

APP_NAME = "AstraOpusTeam"


def data_dir() -> Path:
    """Dossier des données locales (base SQLite, sauvegardes, journaux)."""
    override = os.environ.get("ASTRA_DATA_DIR")
    if override:
        path = Path(override)
    elif sys.platform == "darwin":
        path = Path.home() / "Library" / "Application Support" / APP_NAME
    elif os.name == "nt":
        path = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP_NAME
    else:
        path = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_projects_dir() -> Path:
    return Path.home() / "AstraOpus" / "Projects"


def schemas_dir() -> Path:
    # PyInstaller dépose les données dans sys._MEIPASS.
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    candidate = base / "astra_backend" / "schemas"
    if candidate.exists():
        return candidate
    return Path(__file__).resolve().parent / "schemas"


@lru_cache(maxsize=1)
def login_shell_path() -> str:
    """PATH du shell de connexion.

    Une application lancée depuis le Finder ne reçoit pas le PATH du terminal,
    donc `codex` (nvm, npm global) et `claude` (~/.local/bin) seraient
    introuvables. On interroge le shell de connexion une seule fois.
    """
    current = os.environ.get("PATH", "")
    if os.name == "nt":
        return current
    shell = os.environ.get("SHELL") or "/bin/zsh"
    try:
        out = subprocess.run(
            [shell, "-ilc", "printf '__ASTRA_PATH__%s' \"$PATH\""],
            capture_output=True, text=True, timeout=8, stdin=subprocess.DEVNULL,
        ).stdout
        marker = out.rfind("__ASTRA_PATH__")
        shell_path = out[marker + len("__ASTRA_PATH__"):].strip() if marker >= 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        shell_path = ""
    extra = [str(Path.home() / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin"]
    parts: list[str] = []
    for chunk in (shell_path.split(os.pathsep) + current.split(os.pathsep) + extra):
        if chunk and chunk not in parts:
            parts.append(chunk)
    return os.pathsep.join(parts)


# Variables qu'on ne transmet jamais aux CLI : elles feraient croire à une
# session Claude Code imbriquée ou exposeraient des jetons internes.
_STRIPPED_ENV_PREFIXES = ("ASTRA_INTERNAL_",)
_STRIPPED_ENV_KEYS = {"CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT", "ASTRA_DEV_TOKEN"}


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        k: v for k, v in os.environ.items()
        if k not in _STRIPPED_ENV_KEYS and not k.startswith(_STRIPPED_ENV_PREFIXES)
    }
    env["PATH"] = login_shell_path()
    env.setdefault("NO_COLOR", "1")
    if extra:
        env.update(extra)
    return env


def which(name: str) -> str | None:
    return shutil.which(name, path=login_shell_path())
