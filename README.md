# ASTRA-OPUS TEAM

Application desktop (macOS, Windows) qui fait travailler ensemble plusieurs outils d'IA sur les mêmes projets :

| Agent | Outil officiel | Rôle | Droits par défaut |
|---|---|---|---|
| **GPT** | Codex CLI (compte ChatGPT) | Architecte : analyse, conception, découpage, revue | Lecture seule (bac à sable Codex) |
| **Claude** | Claude Code CLI (session Claude) | Ingénieur principal : code, tests, débogage, rapports | Écriture dans le projet, commandes autorisées seulement |
| **GPT Image** | API OpenAI Images (clé dédiée) | Designer visuel : images, maquettes, assets | Écrit dans `assets/images/` |

L'**orchestrateur** coordonne l'équipe : missions, tâches, branches Git, checkpoints, mémoire et historique.

```
Vous ──► GPT analyse ──► tâches (DEVELOPMENT_REQUEST) ──► Claude développe ──► rapport (DEVELOPMENT_REPORT)
                                                                                  │  vérifié par Git + tests
            ◄── corrections (≤ 3 cycles, puis escalade) ◄── GPT examine (REVIEW) ◄─┘
                                                     └──► APPROVED ──► Claude rédige le rapport final
```

## Fonctionnalités

- Application de barre de menus : fenêtre flottante au-dessus des autres, sans icône dans le Dock, ouverte de
  n'importe où avec le raccourci global **⌃⌥A** (Ctrl + Alt + A sous Windows).
- Conversation avec GPT, Claude ou toute l'équipe, en streaming, avec reprise des sessions des CLI.
- Quota de Codex ou de Claude Code épuisé : carte « Continuer dans ChatGPT » qui copie le contexte et ouvre
  chatgpt.com (votre connexion) dans une fenêtre flottante ; état du quota Codex sur la page Équipe.
- Missions complètes GPT → Claude → GPT, pause, reprise (y compris après redémarrage), annulation, relance.
- Contrats JSON validés entre agents (`backend/astra_backend/schemas/`), transmis aux CLI comme sortie structurée
  (`codex exec --output-schema`, `claude --json-schema`) puis **revérifiés** : les fichiers déclarés par Claude
  sont comparés à Git et la commande de test du projet est relancée par l'orchestrateur.
- Projets indépendants : nouveau dépôt ou dépôt existant, branche par mission, checkpoint après chaque tâche,
  restauration non destructive, comparaison, historique, fusion contrôlée.
- Mémoire persistante par projet, mémoire globale des préférences, fichier `ASTRA_OPUS.md` partagé dans chaque dépôt.
- Choix de chaque modèle (catalogue GPT du compte, Luna → Astra ; Claude Haiku → Fable) et **routage automatique** :
  chaque appel prend le modèle et l'effort les plus économes qui suffisent, selon la difficulté donnée par GPT ;
  repli automatique si le compte refuse un modèle ; modèle affiché sous chaque réponse.
- Studio d'images : génération par l'outil `image_gen` de Codex (abonnement ChatGPT payant) ou par l'API OpenAI
  (clé dédiée) ; édition à partir d'images de référence, historique, export, suivi des jetons et du budget.
- Sécurité : un seul agent écrivain par projet, dossiers système refusés, autorisation explicite pour les fusions
  protégées, la publication distante, l'écriture par GPT et le dépassement de budget ; journal d'audit ; sauvegardes.

## Architecture

```
desktop/src-tauri/   Coque Tauri 2 (Rust) : lance le backend en sidecar, relaie le JSON-RPC (aucun port ouvert)
frontend/src/        Interface React + TypeScript + Vite
backend/astra_backend/
  cli_adapters/      CodexAdapter, ClaudeCodeAdapter : détection, connexion, streaming, arrêt, normalisation
  image_service/     GPTImageAdapter (connecteur séparé)
  orchestrator/      Conversations, missions, cycles de correction, rapports
  agents/            Exécutions persistées et diffusées en temps réel
  git_manager/  project_manager/  memory/  database/ (SQLite)  security/
installers/  scripts/  documentation/  .github/workflows/
```

Détails : [documentation/ARCHITECTURE.md](documentation/ARCHITECTURE.md).

## Installer (utilisateur)

Téléchargez l'installateur dans les GitHub Releases : `.dmg` (macOS) ou `.msi` / `-setup.exe` (Windows).
Python et Node.js ne sont **pas** nécessaires : le backend est empaqueté en exécutable autonome.
Il faut en revanche installer les outils officiels des agents : [documentation/CONNEXION.md](documentation/CONNEXION.md).

> Les installateurs produits sans certificat ne sont **pas signés** : macOS affichera un avertissement Gatekeeper
> (clic droit → Ouvrir), Windows SmartScreen aussi. Voir [installers/README.md](installers/README.md).

## Développer

Prérequis : Node.js ≥ 20, Python ≥ 3.11, Rust stable, Git.

```bash
npm install
python3 -m venv backend/.venv && backend/.venv/bin/pip install -e "backend[dev]"
```

```bash
npm run app:dev          # application desktop (backend lancé depuis les sources)
```

Interface seule dans un navigateur, branchée au vrai backend :

```bash
npm run backend:dev      # WebSocket local 127.0.0.1:8765 : jeton + origine du serveur Vite uniquement
```

```bash
npm run dev:web          # http://127.0.0.1:1420
```

Tests :

```bash
npm run test:backend     # 96 tests, CLI simulées, aucun compte requis
```

```bash
npm run test:web         # tests de l'interface
```

```bash
cd backend && PYTHONPATH=tests .venv/bin/python -m pytest -m integration -q   # vraies CLI (consomme du quota)
```

Construire l'installateur de la machine courante :

```bash
npm run app:build
```

## Documentation

- [Guide utilisateur](documentation/GUIDE_UTILISATEUR.md)
- [Connexion des agents](documentation/CONNEXION.md)
- [Architecture et contrats](documentation/ARCHITECTURE.md)
- [Limitations connues](documentation/LIMITATIONS.md)
- [Construction et publication des installateurs](installers/README.md)
