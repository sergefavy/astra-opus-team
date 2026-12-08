# Changelog

## [Unreleased]

## [0.2.0] - 2026-12-08

### Ajouté
- Choix de chaque modèle : catalogue GPT lu sur le compte (Luna → Astra, modèles masqués compris, saisie libre) et Claude Haiku, Sonnet, Opus, Fable.
- Choix automatique du modèle et de l'effort pour chaque appel, selon la difficulté de la tâche donnée par GPT : les tâches faciles partent vers les modèles économes. Table modifiable dans Paramètres.
- Repli automatique sur un modèle plus léger quand le compte refuse un modèle (offre, crédits payants), signalé sous la réponse.
- Modèle et effort utilisés affichés sous chaque réponse.
- Génération d'images par l'outil `image_gen` de Codex, avec l'abonnement ChatGPT (offres payantes), sans clé d'API ; l'API OpenAI reste disponible.
- Application de barre de menus flottante, raccourci global ⌃⌥A (compatible AZERTY), relais vers ChatGPT quand le quota de Codex ou de Claude Code est épuisé.

### Modifié
- Appels Codex allégés (environ 15 % de contexte en moins).
- Les installateurs sont publiés dans une release complète, avec une somme de contrôle par fichier.
