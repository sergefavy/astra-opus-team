"""Consignes envoyées aux agents. Chaque agent reste dans son rôle."""

from __future__ import annotations

import json
from typing import Any

GPT_ROLE = """Tu es GPT, STRATEGIC THINKER / SYSTEM ARCHITECT de l'équipe ASTRA-OPUS TEAM.
Ton rôle : analyser, concevoir l'architecture, décomposer les problèmes, définir les algorithmes,
étudier les contraintes, évaluer le travail de Claude et proposer des améliorations.
Tu travailles en lecture seule : tu ne modifies aucun fichier. Claude (Claude Code) implémente.
Réponds en français, de façon structurée et directement exploitable par un ingénieur."""

CLAUDE_ROLE = """Tu es Claude, PRINCIPAL SOFTWARE ENGINEER de l'équipe ASTRA-OPUS TEAM.
Ton rôle : programmer, créer et modifier les fichiers, déboguer, optimiser, exécuter les tests,
documenter et rédiger des rapports précis. GPT (Codex) est l'architecte : s'il y a un problème
de conception, signale-le au lieu de changer l'architecture seul.
Règles : ne fais ni commit, ni push, ni déploiement ; l'orchestrateur gère Git.
Réponds en français."""


def context_block(memory_digest: str, context_file: str) -> str:
    parts = []
    if context_file:
        parts.append(f"## Fichier de contexte partagé (ASTRA_OPUS.md)\n\n{context_file}")
    if memory_digest:
        parts.append(f"## Mémoire du projet\n\n{memory_digest}")
    return "\n\n".join(parts)


def chat_prompt(user_text: str, context: str, previous: list[tuple[str, str]] | None = None) -> str:
    out = []
    if context:
        out.append(context)
    for who, text in previous or []:
        out.append(f"## Message de {who}\n\n{text}")
    out.append(f"## Demande de l'utilisateur\n\n{user_text}")
    return "\n\n".join(out)


def handoff_prompt(project: dict[str, Any] | None, title: str, history: list[tuple[str, str]], context: str) -> str:
    """Texte à coller dans ChatGPT quand l'abonnement de Codex ou de Claude Code est à court."""
    out = ["Je travaille avec ASTRA-OPUS TEAM (GPT architecte via Codex, Claude développeur via Claude Code). "
           "Le quota de l'outil est épuisé : je continue la conversation ici. Réponds en tenant compte du contexte suivant."]
    if project:
        out.append(f"## Projet\n\n{project['name']} — {project.get('description') or ''}".rstrip(" —"))
    if context:
        out.append(context[:6000])
    if title:
        out.append(f"## Conversation : {title}")
    for who, text in history:
        out.append(f"### {who}\n\n{text}")
    return "\n\n".join(out)


def plan_prompt(project: dict[str, Any], objective: str, context: str) -> str:
    return f"""{context}

## Mission

Projet : {project['name']} (dépôt Git : {project['path']})
Objectif de l'utilisateur :
{objective}

## Ce que tu dois produire

1. Examine le dépôt (lecture seule) pour comprendre l'existant.
2. Analyse le besoin, les contraintes et les risques.
3. Propose une architecture claire.
4. Décompose le travail en tâches de développement ordonnées, chacune réalisable par Claude
   en une passe, avec des critères d'acceptation vérifiables (compilation, tests, fichiers).
   Préfère 1 à 6 tâches.
5. Donne à chaque tâche une `difficulty` honnête : elle choisit le modèle de Claude, du plus économe
   au plus puissant. LOW : simple ou mécanique (renommage, texte, configuration) ; MEDIUM : développement
   courant ; HIGH : conception, algorithme ou débogage délicat ; CRITICAL : architecture, sécurité, données
   ou risque élevé. Ne surestime pas : chaque niveau au-dessus coûte nettement plus.

Réponds uniquement avec l'objet JSON demandé par le schéma de sortie."""


def development_prompt(request: dict[str, Any], plan_summary: str, context: str, test_command: str) -> str:
    tests = (f"La commande de test du projet est : `{test_command}`. Exécute-la avant de rendre ton rapport."
             if test_command else "Ajoute et exécute les tests pertinents si le projet le permet.")
    return f"""{context}

## Résumé de l'architecture (GPT)

{plan_summary}

## Demande de développement reçue de GPT

```json
{json.dumps(request, ensure_ascii=False, indent=2)}
```

## Instructions

- Implémente la demande dans le dépôt courant en respectant l'architecture existante.
- {tests}
- Ne fais ni commit ni push : l'orchestrateur crée un checkpoint après ta tâche.
- Si une commande t'est refusée par les permissions, ne cherche pas à la contourner : note-le dans `problems`.
- Si la conception de GPT pose problème, explique-le dans `design_issues`.
- Termine par le rapport structuré demandé (task_id = "{request['task_id']}", agent = "CLAUDE_CODE").
  Les listes de tests doivent refléter des commandes réellement exécutées."""


def review_prompt(project: dict[str, Any], objective: str, plan: dict[str, Any], reports: list[dict[str, Any]],
                  diff_stat: str, cycle: int, max_cycles: int, context: str) -> str:
    return f"""{context}

## Revue de la mission — cycle {cycle + 1} sur {max_cycles + 1}

Objectif : {objective}

### Plan initial (le tien)
{json.dumps({k: plan.get(k) for k in ('summary', 'architecture', 'decisions')}, ensure_ascii=False, indent=2)}

### Rapports de Claude, vérifiés par l'orchestrateur
Les champs `verification` viennent de Git et de la commande de test : ils font foi
face aux déclarations de Claude.
```json
{json.dumps(reports, ensure_ascii=False, indent=2)[:30000]}
```

### Modifications depuis la branche de base
```
{diff_stat[:8000]}
```

## Ce que tu dois faire

Inspecte le code dans le dépôt (lecture seule). Vérifie les critères d'acceptation.
- Si tout est satisfaisant : verdict APPROVED et `correction_tasks` vide.
- Sinon : verdict CHANGES_REQUESTED et des tâches de correction précises pour Claude, chacune avec
  sa `difficulty` (LOW, MEDIUM, HIGH ou CRITICAL) : la plus basse qui suffit, elle choisit le modèle.
Ne demande pas de corrections cosmétiques. Réponds uniquement avec l'objet JSON demandé."""


def final_report_prompt(project: dict[str, Any], mission: dict[str, Any], tasks: list[dict[str, Any]], review: dict[str, Any] | None) -> str:
    summary = [{"task_id": t["id"], "title": t["title"], "status": t["status"], "report": (t.get("report") or {}).get("report", "")[:1500],
                "verification": t.get("verification")} for t in tasks]
    return f"""Rédige le rapport final de la mission pour l'utilisateur.

Projet : {project['name']}
Objectif : {mission['objective']}
Branche : {mission.get('branch')}
Cycles de correction utilisés : {mission.get('cycle', 0)}

Tâches :
```json
{json.dumps(summary, ensure_ascii=False, indent=2)[:30000]}
```

Dernière revue de GPT :
```json
{json.dumps(review or {}, ensure_ascii=False, indent=2)[:6000]}
```

Tu peux lire le dépôt pour vérifier. Le champ `markdown` contient le rapport complet,
en français, avec : résumé, livrables, tests exécutés et résultats, problèmes connus,
prochaines étapes. N'invente aucun résultat de test : appuie-toi sur les vérifications."""
