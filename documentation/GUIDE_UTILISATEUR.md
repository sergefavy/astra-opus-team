# Guide utilisateur

## 1. Premier lancement

ASTRA fonctionne comme une palette : pas d'icône dans le Dock, pas de barre de titre ni de
bouton de fermeture. On la pilote au clavier :

- **⌃⌥A** (Contrôle + Option + A ; Ctrl + Alt + A sous Windows), depuis n'importe quelle application : l'affiche au
  premier plan ; un second appui la masque ;
- **Échap** ou **⌘W** : la masque (Échap ferme d'abord une boîte de dialogue ouverte).

La fenêtre flotte au-dessus des autres et vous suit d'un bureau à l'autre ; déplacez-la en la glissant par sa barre du
haut. L'icône de la barre de menus sert de secours : clic pour afficher/masquer, clic droit pour le menu (Garder au
premier plan, Ouvrir ChatGPT, et tout en bas **Quitter**, qui arrête l'application et ses agents). Si une autre
application utilise déjà ⌃⌥A, seul ce clic ouvre ASTRA.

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

### Quand le quota de Codex ou de Claude Code est épuisé

Les abonnements limitent l'usage de Codex et de Claude Code, alors que la conversation sur chatgpt.com reste
disponible. Quand une CLI répond « limite atteinte », ASTRA affiche une carte **Quota épuisé** (avec l'heure de
réinitialisation quand Codex la fournit) :

- **Continuer dans ChatGPT** copie un résumé prêt à coller (projet, mémoire, derniers échanges, votre demande) et ouvre
  ChatGPT dans une fenêtre flottante. Vous vous y connectez vous-même ; collez avec ⌘V.
- **Copier le contexte** / **Voir le contexte** : pour le coller ailleurs ou le relire.

ASTRA ne lit pas, ne remplit pas et ne pilote pas la fenêtre ChatGPT : c'est le site officiel, utilisé par vous.
La page **Équipe d'agents** affiche l'état du quota de Codex (pourcentage utilisé, fenêtre, réinitialisation).
Une mission qui atteint le quota s'arrête (« Quota … épuisé ») sans nouvelle tentative ; **Reprendre** la relance au
même endroit une fois le quota rétabli.

### Choix des modèles (économie de jetons)

Par défaut, l'application choisit **pour chaque appel** le modèle et l'effort les plus économes qui suffisent
(Paramètres → **Choix automatique des modèles**) :

| Appel | Modèle par défaut | Effort |
|---|---|---|
| GPT — discussion | le plus léger du compte (Luna) | low |
| GPT — plan d'architecture | le plus fort du compte (Astra si votre offre l'a) | high |
| GPT — revue du travail | le plus fort du compte | medium |
| GPT — génération d'image | le plus fort du compte | low |
| Claude — discussion | Sonnet | low |
| Claude — tâche facile / moyenne / difficile / critique | Haiku / Sonnet / Opus / Opus | low / medium / high / xhigh |
| Claude — rapport final | Haiku | low |

Dans son plan, GPT donne une **difficulté** à chaque tâche (facile, moyenne, difficile, critique) : c'est elle qui
choisit le modèle de Claude. Chaque ligne se change dans la table (bouton **Défaut** pour revenir). Le modèle et
l'effort utilisés s'affichent sous chaque réponse.

- **Tous les modèles** : la liste GPT est lue sur votre compte (modèles masqués compris) ; **Autre…** accepte un nom
  qui n'y figure pas (ex. `gpt-6-astra` sur une offre qui le propose). Claude : Haiku, Sonnet, Opus, Fable.
- **Repli automatique** : si votre compte refuse un modèle (offre insuffisante, crédits payants exigés), l'appel est
  relancé une fois avec le modèle disponible juste en dessous, et la réponse l'indique.
- **Fable** n'est jamais choisi d'office : selon l'offre, il consomme des crédits d'usage payants.
- Décochez le choix automatique pour revenir à un modèle fixe par agent (champs « Modèle fixe »).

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

Deux fournisseurs (Paramètres → **GPT Image**) :

- **Codex (par défaut)** : l'outil intégré `image_gen` de Codex, avec votre connexion ChatGPT, sans clé ni coût en
  plus de l'abonnement. Il faut une offre ChatGPT payante (Plus, Pro…) : l'offre gratuite ne propose pas l'outil, et
  l'application le dit clairement si Codex ne produit pas d'image.
- **Clé d'API OpenAI** : l'API Images, avec une clé rangée dans le trousseau, un budget mensuel et les tarifs.

## 7. Historique et audit

**Historique** : toutes les conversations, chaque exécution d'agent (commande, session, événements, jetons, coût
déclaré par la CLI) et le journal d'audit (créations, connexions, autorisations, opérations Git).
