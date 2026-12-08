"""Routage des modèles : chaque appel prend le modèle et l'effort les plus économes qui suffisent à la tâche.

Les tâches faciles partent vers les petits modèles (Luna, Haiku), les difficiles vers les gros (Astra, Opus).
GPT : catalogue lu sur le compte (`codex debug models`) ; « @light » et « @strong » désignent le plus léger et le
plus fort des modèles que ce compte propose. Claude : alias officiels de Claude Code.
"""

from __future__ import annotations

import re
import time
from typing import Any

DIFFICULTIES = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]
LIGHT, STRONG = "@light", "@strong"

# Alias acceptés par `claude --model` (vérifiés en décembre 2026). Fable peut exiger des crédits d'usage payants.
CLAUDE_MODELS: list[dict[str, Any]] = [
    {"id": "haiku", "label": "Claude Haiku", "tier": 1, "description": "Le plus rapide et le plus économe : tâches simples."},
    {"id": "sonnet", "label": "Claude Sonnet", "tier": 2, "description": "Équilibré : développement courant."},
    {"id": "opus", "label": "Claude Opus", "tier": 3, "description": "Très capable : conception et débogage difficiles."},
    {"id": "fable", "label": "Claude Fable", "tier": 4,
     "description": "Le plus puissant. Selon l'offre, il consomme des crédits d'usage payants."},
]
CLAUDE_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
GPT_FAMILIES = {"luna": 1, "terra": 2, "astra": 3}  # du plus léger au plus fort

# Table par défaut. Fable n'y figure pas : il peut être facturé en plus de l'abonnement, on ne le choisit
# jamais automatiquement (l'utilisateur peut le mettre dans la table).
DEFAULT_ROUTES: dict[str, dict[str, str]] = {
    "gpt.chat": {"model": LIGHT, "effort": "low"},
    "gpt.plan": {"model": STRONG, "effort": "high"},
    "gpt.review": {"model": STRONG, "effort": "medium"},
    "gpt.image": {"model": STRONG, "effort": "low"},
    "claude.chat": {"model": "sonnet", "effort": "low"},
    "claude.develop.LOW": {"model": "haiku", "effort": "low"},
    "claude.develop.MEDIUM": {"model": "sonnet", "effort": "medium"},
    "claude.develop.HIGH": {"model": "opus", "effort": "high"},
    "claude.develop.CRITICAL": {"model": "opus", "effort": "xhigh"},
    "claude.report": {"model": "haiku", "effort": "low"},
}
ROUTE_LABELS = {
    "gpt.chat": "GPT — discussion", "gpt.plan": "GPT — plan d'architecture", "gpt.review": "GPT — revue du travail",
    "gpt.image": "GPT — génération d'image", "claude.chat": "Claude — discussion",
    "claude.develop.LOW": "Claude — tâche facile", "claude.develop.MEDIUM": "Claude — tâche moyenne",
    "claude.develop.HIGH": "Claude — tâche difficile", "claude.develop.CRITICAL": "Claude — tâche critique",
    "claude.report": "Claude — rapport final",
}

# Refus d'un modèle par le compte (messages réels relevés en décembre 2026) : on se replie sur un modèle plus léger.
UNAVAILABLE_RE = re.compile(
    r"requires usage credits|model is not (?:supported|available)|model [^\n]{0,60}does not exist"
    r"|(?:unknown|invalid) model\b|do(?:es)? not have access to (?:the )?model", re.I)


def is_model_unavailable(text: str | None) -> bool:
    return bool(text and UNAVAILABLE_RE.search(text))


def gpt_rank(slug: str) -> tuple[int, tuple[int, ...]]:
    """Rang d'un modèle GPT : famille (luna < terra < astra) puis génération (6 > 5.10 > 5.9). Inconnu : milieu."""
    s = slug.lower()
    family = next((r for name, r in GPT_FAMILIES.items() if name in s), 2)
    m = re.search(r"gpt-(\d+(?:\.\d+)*)", s)
    return family, tuple(int(x) for x in m.group(1).split(".")) if m else ()


def claude_tier(model: str) -> int:
    s = model.lower()
    return next((m["tier"] for m in CLAUDE_MODELS if m["id"] in s), 2)


def gpt_catalog(items: list[Any]) -> list[dict[str, Any]]:
    """Catalogue GPT lisible depuis `codex debug models` (modèles masqués compris, sauf les outils internes)."""
    out = []
    for m in items:
        if not isinstance(m, dict) or not m.get("slug") or "auto-review" in m["slug"]:
            continue
        levels = [lv.get("effort") if isinstance(lv, dict) else lv for lv in (m.get("supported_reasoning_levels") or [])]
        out.append({"id": m["slug"], "label": m.get("display_name") or m["slug"], "description": m.get("description") or "",
                    "efforts": [e for e in levels if isinstance(e, str)], "default_effort": m.get("default_reasoning_level"),
                    "hidden": m.get("visibility") != "list", "tier": gpt_rank(m["slug"])[0]})
    out.sort(key=lambda x: gpt_rank(x["id"]))
    return out


def route_key(agent: str, purpose: str, mode: str, difficulty: str | None) -> str:
    if agent == "GPT_CODEX":
        return f"gpt.{purpose}" if f"gpt.{purpose}" in DEFAULT_ROUTES else "gpt.chat"
    if purpose == "develop" or mode == "develop":
        return f"claude.develop.{difficulty if difficulty in DIFFICULTIES else 'MEDIUM'}"
    return f"claude.{purpose}" if f"claude.{purpose}" in DEFAULT_ROUTES else "claude.chat"


class Router:
    """Choisit (modèle, effort) pour un appel. `catalog` : modèles GPT du compte ; `unavailable` : refus observés."""

    def __init__(self, db: Any):
        self.db = db
        self.unavailable: dict[str, set[str]] = {"GPT_CODEX": set(), "CLAUDE_CODE": set()}
        self._refused_at: dict[tuple[str, str], float] = {}

    REFUSAL_TTL = 3600.0  # un refus est retenté au bout d'une heure : l'offre ou les crédits ont pu changer

    def refuse(self, agent: str, model: str) -> None:
        self.unavailable[agent].add(model)
        self._refused_at[(agent, model)] = time.time()

    def prune(self) -> None:
        now = time.time()
        for (agent, model), at in list(self._refused_at.items()):
            if now - at > self.REFUSAL_TTL:
                self.unavailable[agent].discard(model)
                del self._refused_at[(agent, model)]

    def auto(self) -> bool:
        v = self.db.get_setting("routing.auto")
        return True if v is None else bool(v)

    def table(self) -> dict[str, dict[str, str]]:
        user = self.db.get_setting("routing.table") or {}
        out = {}
        for key, default in DEFAULT_ROUTES.items():
            row = user.get(key) if isinstance(user, dict) else None
            row = row if isinstance(row, dict) else {}
            out[key] = {"model": str(row.get("model") or default["model"]), "effort": str(row.get("effort") or default["effort"])}
        return out

    def _choices(self, agent: str, catalog: list[dict[str, Any]]) -> list[str]:
        """Modèles utilisables automatiquement, du plus léger au plus fort (modèles masqués exclus)."""
        self.prune()
        if agent == "GPT_CODEX":
            ids = [m["id"] for m in catalog if not m.get("hidden")] or [m["id"] for m in catalog]
        else:
            ids = [m["id"] for m in CLAUDE_MODELS]
        return [i for i in ids if i not in self.unavailable[agent]]

    def resolve(self, agent: str, model: str, catalog: list[dict[str, Any]]) -> str | None:
        choices = self._choices(agent, catalog)
        if model == LIGHT:
            return choices[0] if choices else None
        if model == STRONG:
            return choices[-1] if choices else None
        if model in self.unavailable[agent]:
            # Refusé : le modèle juste en dessous, sinon (c'était déjà le plus léger) le plus léger qui reste.
            return self.lower(agent, model, catalog) or (choices[0] if choices else None)
        return model

    def lower(self, agent: str, model: str, catalog: list[dict[str, Any]]) -> str | None:
        """Le modèle le plus fort encore disponible et strictement plus léger que `model` (repli après refus)."""
        if agent == "GPT_CODEX":
            ranked = sorted(self._choices(agent, catalog), key=gpt_rank)
            below = [m for m in ranked if gpt_rank(m) < gpt_rank(model) and m != model]
        else:
            below = [m for m in self._choices(agent, catalog) if claude_tier(m) < claude_tier(model)]
        return below[-1] if below else None

    @staticmethod
    def fit_effort(model: str | None, effort: str | None, catalog: list[dict[str, Any]]) -> str | None:
        """Un effort que le modèle accepte : sinon celui par défaut du modèle (catalogue GPT)."""
        info = next((m for m in catalog if m["id"] == model), None)
        if info and info.get("efforts") and effort not in info["efforts"]:
            return info.get("default_effort") or None
        return effort

    def pick(self, agent: str, purpose: str, mode: str, difficulty: str | None,
             catalog: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not self.auto():
            return None
        key = route_key(agent, purpose, mode, difficulty)
        row = self.table()[key]
        model = self.resolve(agent, row["model"], catalog)
        if not model:
            return None
        return {"route": key, "model": model, "effort": self.fit_effort(model, row["effort"], catalog)}
