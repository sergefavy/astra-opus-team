# Installateurs

| Plateforme | Format | Construit par |
|---|---|---|
| macOS Apple Silicon | `.dmg` (+ `.app`) | `npm run app:build` sur un Mac arm64, ou CI `macos-latest` |
| macOS Intel | `.dmg` | CI `macos-15-intel` (PyInstaller ne produit pas de binaire x86_64 depuis un Python arm64) |
| Windows 10/11 x64 | `.msi` (WiX) et `-setup.exe` (NSIS, installation par utilisateur, désinstallation propre) | CI `windows-latest` |

Le backend Python est empaqueté par PyInstaller en un exécutable autonome (`scripts/build-sidecar.mjs`) et embarqué
comme sidecar Tauri : l'utilisateur n'installe ni Python ni Node.js.

## Publier une version

```bash
git tag v0.2.0
```

```bash
git push origin v0.2.0
```

Le workflow `.github/workflows/release.yml` teste et construit les trois installateurs, puis, seulement si les trois
ont réussi, les publie dans la GitHub Release du tag avec un fichier `.sha256` pour chacun.

## Signature et notarisation

**Non effectuées tant que les certificats ne sont pas fournis.** Les installateurs sont alors non signés :

- macOS : Gatekeeper bloque le premier lancement → clic droit sur l'application → *Ouvrir*.
- Windows : SmartScreen affiche « Windows a protégé votre ordinateur » → *Informations complémentaires* → *Exécuter quand même*.

Pour signer et notariser sur macOS, ajoutez ces secrets au dépôt GitHub : `APPLE_CERTIFICATE` (p12 en base64),
`APPLE_CERTIFICATE_PASSWORD`, `APPLE_SIGNING_IDENTITY`, `APPLE_ID`, `APPLE_PASSWORD` (mot de passe d'application),
`APPLE_TEAM_ID`. Le bundler Tauri les utilise automatiquement.

Pour Windows, renseignez `bundle.windows.certificateThumbprint` (ou `signCommand`) dans
`desktop/src-tauri/tauri.conf.json` avec votre certificat de signature de code.
