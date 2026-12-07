# Connexion des agents

ASTRA-OPUS TEAM ne demande, ne lit et ne stocke **jamais** vos mots de passe ni les jetons de Codex ou de Claude Code.
La connexion passe toujours par les outils officiels, qui gèrent eux-mêmes leurs identifiants.

## GPT — Codex CLI

1. Installer : `npm install -g @openai/codex` (paquet officiel `@openai/codex`).
2. Se connecter : bouton **Se connecter** dans *Équipe d'agents*, ou dans un terminal :

   ```bash
   codex login
   ```

   Le navigateur s'ouvre sur la page de connexion ChatGPT.
3. Dans *Paramètres → Connexion Codex*, choisissez un **modèle** dans la liste lue depuis Codex.

> ⚠️ Si votre `~/.codex/config.toml` impose un modèle non disponible avec un compte ChatGPT, Codex échoue avec
> « model is not supported when using Codex with a ChatGPT account ». Choisir un modèle dans les paramètres
> de l'application suffit : il est passé à chaque exécution (`-m`) sans modifier votre configuration.

GPT tourne dans le bac à sable officiel de Codex en **lecture seule** (`sandbox_mode="read-only"`,
`approval_policy="never"` : toute commande hors bac à sable est refusée). L'écriture
(`workspace-write`) n'est activable qu'avec une autorisation explicite.

## Claude — Claude Code CLI

1. Installer Claude Code avec l'installateur officiel (voir la documentation d'Anthropic).
2. Se connecter : bouton **Se connecter**, ou :

   ```bash
   claude auth login
   ```

3. Vérifier : `claude auth status`.

Permissions (mécanismes officiels de Claude Code, jamais contournés) :

- discussion, rapports : `--permission-mode plan` (lecture seule) ;
- développement : `--permission-mode acceptEdits --permission-prompts none` : Claude modifie les fichiers du projet,
  et toute action qui demanderait une confirmation est **refusée** ;
- commandes autorisées : uniquement celles listées pour le projet (*Panneau projet → Tests*), transmises par
  `--allowedTools "Bash(commande:*)"`. La commande de test du projet y est ajoutée par défaut.

## GPT Image

1. Créez une clé API sur la plateforme OpenAI (facturation séparée de l'abonnement ChatGPT).
2. *Paramètres → GPT Image* : collez la clé. Elle est rangée dans le trousseau du système
   (Trousseau macOS, Gestionnaire d'identification Windows), jamais dans la base de données.
3. Choisissez le modèle dans la liste renvoyée par votre compte, et saisissez les tarifs publiés si vous voulez une
   estimation des coûts. Un budget mensuel peut exiger une autorisation au-delà.

## Application lancée depuis le Finder

Une application macOS lancée depuis le Finder n'hérite pas du `PATH` du terminal. L'orchestrateur interroge votre shell
de connexion pour retrouver `codex` (souvent installé via nvm) et `claude` (`~/.local/bin`). Si un outil reste
introuvable, indiquez son chemin dans *Paramètres → Exécutable*.
