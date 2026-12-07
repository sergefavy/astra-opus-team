# Guide utilisateur

## 1. Premier lancement

1. Ouvrez **Équipe d'agents** : GPT (Codex) et Claude (Claude Code) doivent être « Connecté ».
   Sinon, cliquez sur **Se connecter** (navigateur, connexion officielle) — voir [CONNEXION.md](CONNEXION.md).
2. Dans **Paramètres**, choisissez le modèle de GPT si votre configuration Codex n'en fixe pas un compatible.

## 2. Créer ou ouvrir un projet

**Nouveau projet** → *Nouveau dépôt* (crée le dossier, `git init`, `README.md`, `ASTRA_OPUS.md`, premier commit)
ou *Dépôt existant* (aucun fichier n'est commité à votre place).

Renseignez une **commande de test** (`npm test`, `pytest -q`…) : l'orchestrateur la lance après chaque tâche de
Claude et avant toute fusion, et Claude est autorisé à l'exécuter.

## 3. Discuter avec l'équipe

Dans le compositeur, mode **Discussion** :

- **Équipe** : GPT répond d'abord, puis Claude répond en tenant compte de l'avis de GPT ;
- **GPT** ou **Claude** seuls ;
- case **Claude peut modifier le projet** : Claude passe en mode développement (sinon lecture seule).

Les réponses s'affichent en direct, avec les commandes, outils et fichiers touchés. **Arrêter** interrompt l'agent.
Chaque conversation reprend la session de chaque CLI : le contexte est conservé d'un message à l'autre.

## 4. Lancer une mission

Mode **Mission**, décrivez l'objectif, **Lancer la mission**. La carte de mission montre les étapes
(analyse GPT → développement → revue GPT → rapport final), les tâches et leur état, la branche de travail.

- **Pause** / **Reprendre** ; **Annuler** (le travail fait reste sur la branche) ; **Relancer** (nouvelle mission,
  même objectif).
- En cas d'**escalade** (trop de cycles de correction), choisissez « Un cycle de plus » ou reprenez la main.
- **Fusionner dans main** : tests relancés, puis autorisation demandée si `main` est protégée.

Chaque message structuré (plan, demande, rapport, revue) a un bouton **JSON** pour voir le contrat exact échangé.

## 5. Panneau du projet

| Onglet | Contenu |
|---|---|
| Modifications | Fichiers modifiés (clic = diff), création de checkpoint |
| Fichiers | Arborescence filtrable, aperçu |
| Tâches | Missions récentes et tâches, résultats de tests |
| Git | Branches (créer, basculer), checkpoints (restaurer), commits (diff) |
| Tests | Commande de test, exécution, commandes autorisées pour Claude |
| Mémoire | Objectifs, décisions, problèmes connus… injectés dans les consignes des agents |

**Restaurer un checkpoint** ne supprime rien : l'état actuel est sauvegardé, puis une nouvelle branche
`astra/restore-…` est créée au checkpoint.

## 6. Images

**Studio d'images** : choisissez le projet, décrivez l'image, **Générer**. Ajoutez des images de référence pour
**Modifier**. Les fichiers vont dans `assets/images/` du projet. L'historique garde le prompt, le modèle, les jetons et
le coût estimé.

## 7. Historique et audit

**Historique** : toutes les conversations, chaque exécution d'agent (commande, session, événements, jetons, coût
déclaré par la CLI) et le journal d'audit (créations, connexions, autorisations, opérations Git).
