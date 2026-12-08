# Limitations connues

Liste honnête de ce qui n'est pas fait ou pas vérifié dans la version 0.1.0.

## Vérifié / non vérifié

| Élément | État |
|---|---|
| macOS Apple Silicon : backend, interface, mission réelle Codex → Claude → Codex, fusion protégée | Vérifié sur machine réelle (Codex CLI 0.174, Claude Code 2.1) |
| Installateur macOS arm64 (`.dmg`) | Construit, installé depuis le DMG et lancé localement (signature ad hoc seulement) |
| macOS Intel | Construit seulement par la CI (`macos-15-intel`), jamais lancé |
| Windows (`.msi`, `-setup.exe`) | Construit seulement par la CI ; **aucun test manuel** sur Windows |
| GPT Image | Testé contre un faux serveur local reproduisant l'API ; **jamais appelé sur la vraie API** (aucune clé fournie) |
| Linux | Non visé (le code n'utilise rien de spécifique, mais aucun paquet n'est produit) |

## Intégrations

- **Formats des CLI** : les sorties `codex exec --json` et `claude -p --output-format stream-json` ne sont pas des
  API stables. Une mise à jour peut changer un champ ; la normalisation tolère les événements inconnus, mais un
  changement profond demandera une mise à jour de l'adaptateur. Les fixtures réelles sont dans `backend/tests/fixtures/`.
- **Modèle Codex** : si `~/.codex/config.toml` impose un modèle indisponible pour un compte ChatGPT, il faut choisir
  un modèle dans les paramètres de l'application.
- **Catalogue et refus des modèles** : la liste GPT vient de `codex debug models` (non documentée comme API stable).
  Le repli après refus repose sur le texte des erreurs réellement observées en décembre 2026 (« The 'gpt-6-astra'
  model is not supported when using Codex with a ChatGPT account », « Fable 5.2 requires usage credits ») ; un autre
  libellé ferait échouer l'appel normalement, sans repli. Le classement des modèles GPT est déduit de leur nom
  (luna < terra < astra, puis numéro de version).
- **Génération d'images par Codex** : chemin relevé sur une vraie session (offre Plus, octobre 2026 : images dans
  `$CODEX_HOME/generated_images/<fil>/`). Sur l'offre gratuite (décembre 2026), Codex n'a pas l'outil : l'application
  le signale. Le parcours complet dans l'application n'a été vérifié qu'avec une Codex simulée, faute d'offre payante
  sur le compte de test.
- **Allègement de Codex** : `--disable plugins --disable apps` (≈ 15 % de contexte en moins par appel, mesuré) si la CLI
  connaît l'option ; pas en génération d'images, où la compétence `imagegen` des plugins reste disponible.
- **Sortie structurée stricte côté OpenAI** : les schémas sont simplifiés pour Codex (`pattern`, `minItems`… retirés),
  puis la sortie est revalidée contre le schéma complet par l'orchestrateur.
- **Windows + `claude.cmd`** : le schéma JSON est passé en argument (`--json-schema`). Si Claude Code est installé
  comme script `.cmd`, les guillemets d'un long argument peuvent être mal transmis par `cmd.exe`. Non testé.
- **Commandes de Claude** : seules les commandes listées pour le projet sont autorisées ; toute autre demande est
  refusée par Claude Code et apparaît comme avertissement (exemple réel : `python -m py_compile` refusé).
- **Lectures de Claude hors du projet** : l'outil `Read` est accordé sans restriction de chemin ; ce sont les règles de
  Claude Code qui encadrent la lecture en dehors du dossier de travail. Non vérifié par un test automatique.
- **Écriture par GPT** : possible (`workspace-write`) mais désactivée par défaut et soumise à autorisation ; le
  workflow standard ne l'utilise pas.

## Coûts et quotas

- Le coût affiché pour Claude est celui déclaré par Claude Code (`total_cost_usd`). Codex ne fournit que les jetons.
- Le coût des images n'est estimé que si vous saisissez les tarifs : l'application n'invente aucun prix.
- Les missions consomment le quota de vos abonnements ChatGPT et Claude.
- **Détection du quota épuisé** : fondée sur le texte des erreurs (« usage limit », « hit your limit », « 5-hour limit reached »… ; volontairement pas
  « quota » ni « rate limit », pour ne pas confondre un disque plein ou un 429 passager) et sur
  le champ `rate_limits` des journaux de Codex. Vérifiée avec des CLI simulées et contre un vrai relevé `rate_limits`
  à 20 % ; **jamais observée sur un vrai quota épuisé**. Si Codex ou Claude Code changent leur message, la carte
  « Quota épuisé » peut ne pas apparaître (l'erreur s'affiche alors normalement). Les journaux de Codex ne sont pas une
  API stable.
- **Relais ChatGPT** : copie de contexte + site officiel dans une fenêtre flottante. Aucune réponse de ChatGPT ne
  revient automatiquement dans ASTRA (pas d'API officielle pour piloter le chat d'un abonnement). La connexion Google
  peut être refusée dans une fenêtre intégrée ; utilisez alors l'e-mail ou le navigateur habituel.

## Produit

- Démarrage d'environ 3 s : le backend est un exécutable PyInstaller « un fichier » qui se décompresse à chaque
  lancement. Un empaquetage en dossier (`--onedir`) le réduirait ; non fait dans cette version.
- Pas de mise à jour automatique de l'application.
- Pas de signature ni de notarisation tant que les certificats ne sont pas fournis (voir `installers/README.md`).
- Application de barre de menus sur macOS (pas d'icône dans le Dock). Raccourci ⌃⌥A fixe : pas encore modifiable dans
  les paramètres ; s'il est déjà pris par une autre application, seul le clic sur l'icône ouvre ASTRA. La touche « A »
  est cherchée dans la disposition du clavier au lancement (AZERTY, QWERTY…) : après un changement de disposition,
  relancez ASTRA. Sous Windows, l'icône va dans la zone de notification ; non testé.
- Une fenêtre principale ; pas de synchronisation entre machines.
- La publication distante (`git push`) existe mais reste désactivée par défaut et demande une autorisation.
- Interface en français uniquement.
