# Architecture

## Couches

```
┌──────────────── Interface React (frontend/) ────────────────┐
│ chat · missions · panneau projet · équipe · images · réglages │
└──────────────┬───────────────────────────────────────────────┘
               │ invoke("rpc") / événements "backend-event"
┌──────────────▼──────────── Coque Tauri 2 (Rust) ─────────────┐
│ lance le sidecar, relaie le JSON-RPC ligne à ligne sur stdio │
└──────────────┬───────────────────────────────────────────────┘
               │ stdin/stdout — aucun port réseau
┌──────────────▼──────── Backend Python (astra_backend) ───────┐
│ App (table RPC) → Orchestrator → AgentTeam → CliAdapter      │
│                 → ProjectManager / GitRepo / Memory          │
│                 → GPTImageAdapter      → SQLite + trousseau   │
└──────┬─────────────────────┬─────────────────────┬───────────┘
   codex exec --json    claude -p stream-json   HTTPS api.openai.com
```

L'interface n'appelle jamais une CLI. En développement, le backend peut aussi servir le même protocole sur un
WebSocket lié à `127.0.0.1` (`--ws`), pour travailler sur l'interface dans un navigateur. Il n'accepte que l'origine
du serveur Vite (`http://127.0.0.1:1420`, `http://localhost:1420`) et un jeton comparé à temps constant : une page web
ouverte dans le navigateur ne peut pas s'y connecter.

Fermeture : la coque envoie `app.shutdown` (ou le système envoie SIGTERM, ou stdin se ferme) ; le backend refuse tout
nouvel agent, tue les groupes de processus des agents en cours, laisse les missions s'arrêter puis ferme la base. La coque
ne force l'arrêt qu'après 8 s sans réponse.

## Adaptateurs CLI

| | CodexAdapter | ClaudeCodeAdapter |
|---|---|---|
| Détection | `codex --version`, options requises lues dans `exec --help` | `claude --version`, options lues dans `--help` |
| Connexion | `codex login status` / `codex login` / `codex logout` | `claude auth status` (JSON) / `auth login` / `auth logout` |
| Exécution | `codex exec [resume ID] --json -c sandbox_mode=… -c approval_policy="never" [-m] [--output-schema] -` | `claude -p --output-format stream-json --verbose --include-partial-messages --permission-mode … [--resume] [--json-schema]` |
| Consigne | stdin | stdin |
| Streaming | items `agent_message`, `command_execution`, `file_change`, `reasoning`… | `stream_event` (deltas de texte), `assistant` (outils), `result` (coût, sortie structurée) |
| Arrêt | groupe de processus (`killpg`, `taskkill /T`) | idem |

Un état « obsolète » signifie qu'une option indispensable manque dans l'aide de la CLI installée
(détection par fonctionnalité plutôt que par numéro de version).

Événements normalisés : `session`, `text_delta`, `text`, `reasoning(_delta)`, `tool`, `command`, `file_change`,
`usage`, `warning`, `error`, `result`. Les formats réels capturés servent de fixtures
(`backend/tests/fixtures/*_real.jsonl`).

## Routage des modèles

`astra_backend/routing.py` choisit (modèle, effort) pour chaque appel à partir d'une **route** : `gpt.chat`,
`gpt.plan`, `gpt.review`, `gpt.image`, `claude.chat`, `claude.develop.<LOW|MEDIUM|HIGH|CRITICAL>`, `claude.report`.
La difficulté vient du champ `difficulty` des contrats (`architect_plan`, `review`, `development_request`), donné par
GPT ; `MEDIUM` si elle manque. `@light` / `@strong` désignent le plus léger et le plus fort des modèles GPT visibles du
compte. Réglages : `routing.auto` (vrai par défaut) et `routing.table` (surcharges validées). Un modèle refusé par le
compte est mémorisé et l'appel est relancé une fois avec le modèle disponible juste en dessous
(`RunResult.fallback_from`). Le modèle et l'effort réels sont enregistrés dans `runs` et dans le message.

## Contrats entre agents

Schémas JSON Schema 2020-12 dans `backend/astra_backend/schemas/` :

- `architect_plan` — sortie de GPT en planification (résumé, analyse, architecture, décisions, risques, tâches avec
  `difficulty`) ;
- `development_request` — demande GPT → Claude (exemple du cahier des charges, `task_id` = `TASK-NNN`) ;
- `development_report` — compte rendu Claude → GPT (+ `design_issues` pour signaler un problème de conception) ;
- `review` — verdict de GPT (`APPROVED` / `CHANGES_REQUESTED`) et tâches de correction ;
- `final_report` — rapport final rédigé par Claude.

Couche de normalisation : on ne suppose jamais que la CLI a rendu le bon format. La sortie structurée est validée ;
si elle est absente ou invalide, une seconde tentative est faite, puis le rapport est reconstruit et le problème est
consigné. Les fichiers modifiés sont **toujours** relus dans Git (`verification.git`) et comparés à la déclaration de
Claude ; la commande de test du projet est relancée par l'orchestrateur (`verification.tests`).

## Workflow d'une mission

1. Branche `astra/mission-<id>` créée depuis la branche courante (le travail non commité y est enregistré).
2. **PLANNING** — GPT (lecture seule) produit un `architect_plan` ; décisions et architecture vont en mémoire.
3. Création des tâches (`DEVELOPMENT_REQUEST` validées).
4. **DEVELOPING** — pour chaque tâche : Claude (`acceptEdits`) → rapport normalisé → vérification Git + tests →
   checkpoint (commit + tag `astra-cp-…`).
5. **REVIEWING** — GPT relit le code et les rapports vérifiés. `CHANGES_REQUESTED` → tâches `CORRECTION_REQUEST`,
   cycle suivant ; au-delà de `workflow.max_cycles` (3 par défaut) → **ESCALATED** (décision de l'utilisateur).
6. **REPORTING** — Claude (lecture seule) rédige le rapport, enregistré dans `docs/astra/reports/<mission>.md`,
   `ASTRA_OPUS.md` est mis à jour, checkpoint final.
7. **COMPLETED** — la fusion vers la branche de base est une action séparée : tests relancés, autorisation explicite
   si la branche est protégée.

Pause : l'étape en cours se termine, la suivante attend. Annulation : les processus des agents sont arrêtés.
Après une fermeture de l'application, les missions interrompues passent en « Arrêtée » et se reprennent à l'étape
où elles étaient (les tâches déjà faites ne sont pas refaites).

## Concurrence et sécurité

- Verrou par projet : une mission, une discussion en mode développement ou une opération Git d'écriture à la fois.
  GPT en lecture seule n'en a pas besoin.
- Une mission (re)prise revient toujours sur sa branche `astra/mission-…` (refus si le dépôt a des modifications non
  enregistrées) : aucun checkpoint ne peut atterrir sur `main` sans passer par la fusion autorisée. Une mission lancée
  depuis la branche d'une autre en reprend le travail et vise la même branche de base.
- Arguments Git : toute référence commençant par `-` est refusée ; `push` envoie `refs/heads/X:refs/heads/X`
  (ni forçage `+`, ni suppression `:X`).
- Outils de Claude en développement : lecture/édition, `git status`, `ls` et les commandes listées pour le projet.
  Pas de `cat`, `git diff` ni `git log` par Bash (ils peuvent lire ou écrire hors du projet).
- Commande de test : exécutée dans son propre groupe de processus, tué entièrement en cas de délai dépassé ou d'annulation.
- Dossiers refusés : racine, dossier personnel lui-même, dossiers système (comparaison insensible à la casse sur macOS
  et Windows). Une racine autorisée ne lève une zone système que si elle est située strictement dedans : `/`, `~` ou
  `/etc` ne lèvent rien.
- Chemins lus ou écrits par l'orchestrateur confinés au projet (`ensure_inside`, liens symboliques résolus) :
  fichiers affichés, images de référence envoyées à l'API (d'abord copiées dans le projet), rapport, `ASTRA_OPUS.md`.
- Actions sensibles soumises à autorisation : `git.merge_protected`, `git.push`, `project.remove`,
  `agent.codex_write`, `image.over_budget`, `settings.security` (exécutables des CLI, branches protégées, publication,
  racines autorisées, adresse, tarifs et budget de l'API d'images). L'adresse de l'API d'images doit être en https.
  Toutes les décisions vont au journal d'audit ; une demande abandonnée ou expirée est enregistrée comme telle.
- Secrets de l'application (clé GPT Image) dans le trousseau du système ; jamais de lecture des jetons des CLI.
- Quota : un échec dont le message parle de limite d'usage marque le run `quota_reached` ; l'orchestrateur ne relance
  pas l'agent (pas de seconde tentative de sortie structurée), remet la tâche en attente et arrête la mission.
  L'état affiché vient du dernier champ `rate_limits` des journaux de session de Codex (`$CODEX_HOME/sessions`) :
  seul ce champ est extrait, jamais le texte des conversations ni `auth.json`.
- Fenêtres : seule la fenêtre `main` peut appeler le backend (`rpc`, redémarrage). La fenêtre ChatGPT charge le site
  officiel, sans accès aux commandes de l'application.
- Variables d'environnement internes retirées avant de lancer une CLI.
- Sauvegarde SQLite à chaque démarrage (10 dernières conservées) et à la demande.

## Données

`~/Library/Application Support/AstraOpusTeam/` (macOS), `%APPDATA%\AstraOpusTeam\` (Windows) :
`astra.sqlite` (projets, conversations, messages, exécutions et leurs événements, missions, tâches, images, mémoire,
audit, autorisations), `backups/`, `runs/` (fichiers temporaires des exécutions, supprimés à la fin).
