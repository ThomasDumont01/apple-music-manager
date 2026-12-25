# Music Manager

Import de morceaux dans Apple Music avec pochettes HD et audio officiel.

```
Music Manager                                502 pistes · 34 albums
──────────────────────────────────────────────────────────────────

  ❯ ▶ Identifier la bibliothèque                       12 à identifier

  ── Pistes ───────────────────────────────────────────────────────
      requetes                                                  4/12
      ma_playlist                                                  ✓

  ── Playlists ────────────────────────────────────────────────────
      road_trip                                                  0/8

      Tout traiter

      Outils
      Maintenance
      Aide

↑↓ naviguer  ·  ⏎ choisir  ·  esc quitter
```

## Download

**[Télécharger la dernière version](https://github.com/ThomasDumont01/apple-music-manager/releases/latest)**

## Fonctionnalités

Menu principal :

- **Identifier la bibliothèque** : relier tes morceaux Apple Music à Deezer pour enrichir les métadonnées (affiché tant qu'il reste des pistes à identifier)
- **Fichiers CSV** (sections *Pistes* et *Playlists*) : importer un fichier en le sélectionnant ; **Tout traiter** les enchaîne

Outils :

- **Modifier une piste** : changer d'édition, de pochette, retélécharger ou remplacer l'audio, modifier les métadonnées
- **Compléter les albums** : importer les pistes manquantes d'albums partiels
- **Fusionner les albums** : rattacher des pistes isolées (singles, EP courts) à l'album déjà présent, après vérification des identifiants ; les éditions ambiguës te sont proposées
- **Corriger les métadonnées** : titre, artiste, album, genre, numéros, pochette HD (3000×3000), contenu explicite
- **Réinitialiser toutes les pochettes** : réappliquer en une fois la pochette de référence à toutes les pistes identifiées
- **Trouver les doublons** : copies exactes et versions proches à vérifier (acoustique, live, remaster…)
- **Exporter une playlist** : sauvegarder tes playlists Apple Music en CSV

Maintenance :

- **Relancer les imports échoués**
- **Déplacer le dossier de données**
- **Supprimer toutes les données** (ta bibliothèque Apple Music n'est pas touchée)

Et en option, un **widget bureau** (Übersicht) : recherche, import et lecture depuis le bureau.

## Prérequis

- **macOS 10.15** (Catalina) ou plus récent
- **Apple Music** installée (l'app l'ouvre automatiquement au lancement)
- **Connexion internet** pour la recherche de métadonnées et le téléchargement

## Installation

### Via le DMG (recommandé)

1. Télécharger le fichier `.dmg` depuis les [Releases](https://github.com/ThomasDumont01/apple-music-manager/releases/latest)
2. Ouvrir le DMG
3. Clic sur **Installer Music Manager**. L'app n'est pas signée par Apple, macOS peut bloquer le lancement. Si c'est le cas : **Réglages Système → Confidentialité et sécurité → Autoriser quand même → relancer le DMG**
4. L'installation est automatique (~2 minutes) :
   - Installe Homebrew si absent
   - Installe ffmpeg et yt-dlp via brew
   - Installe Music Manager dans `/Applications`
   - Installe le widget Übersicht si Übersicht est présent
5. L'app s'ouvre automatiquement à la fin

### Via la ligne de commande

```bash
brew install ffmpeg yt-dlp
uv tool install music-manager
music-manager
```

## Widget bureau (optionnel)

Un widget [Übersicht](https://tracesof.net/uebersicht/) pose Music Manager
directement sur le bureau : recherche Deezer (morceaux et playlists), aperçu
et import, dépôt de CSV Exportify, suivi d'import en direct et lecture
Apple Music. Il suit le thème clair/sombre de macOS.

Le widget pilote l'application installée — il ne duplique aucune logique.

**Installation**

1. Installer [Übersicht](https://tracesof.net/uebersicht/) et le lancer une fois
2. Lancer :

```bash
music-manager install-widget
```

3. Menu Übersicht → **Refresh all widgets**

Si tu installes Übersicht *avant* le DMG, l'installeur pose le widget tout
seul. La commande est idempotente : relance-la après chaque mise à jour pour
garder le widget synchronisé avec l'application. Un widget que tu aurais
modifié à la main est sauvegardé en `.jsx.bak` avant remplacement.

**Où vivent les fichiers**

Le widget et son cache de pochettes sont copiés dans le dossier de widgets
déclaré par Übersicht (par défaut
`~/Library/Application Support/Übersicht/widgets/`). Pour forcer un autre
emplacement, définir `MUSIC_MANAGER_WIDGET_ASSETS_DIR`.

## Premier lancement

Au premier lancement, Music Manager :

1. **Présente les fonctionnalités** et explique le fonctionnement
2. **Vérifie les dépendances** (ffmpeg, yt-dlp, Apple Music) — si tout va bien, il enchaîne tout seul
3. **Scanne ta bibliothèque** Apple Music
4. **Identifie tes pistes** en lisant leurs identifiants audio et en les retrouvant sur Deezer

## Utilisation

### Navigation

| Touche | Action |
|--------|--------|
| `↑` `↓` | Naviguer dans les menus |
| `⏎` | Choisir / Confirmer |
| `esc` | Retour (sur le menu principal : demande avant de quitter ; pendant un import : demande avant d'interrompre) |
| `espace` | Cocher / Décocher |
| `a` | Tout cocher |
| `s` | Passer un élément |
| `p` | Prévisualiser (écouter 30 s / voir la pochette) |

Les suppressions demandent toujours une confirmation, curseur placé sur **Annuler**.

### Importer des pistes

1. Place tes fichiers CSV dans le dossier de données Music Manager (les playlists dans le sous-dossier `playlists/`)
2. Sélectionne le fichier dans le menu principal (ou **Tout traiter**)
3. Music Manager cherche chaque piste sur Deezer, télécharge l'audio depuis YouTube et l'importe dans Apple Music avec les métadonnées et la pochette HD
4. Les pistes incertaines sont regroupées dans **À vérifier** : tu choisis l'édition, ou tu les gardes pour plus tard

### Format CSV

```csv
title,artist,album
Bohemian Rhapsody,Queen,A Night at the Opera
Imagine,John Lennon,Imagine
```

Les exports Spotify (via [Exportify](https://exportify.app)) et Deezer sont automatiquement convertis.

## Dépendances système

| Outil | Usage | Installation |
|-------|-------|-------------|
| ffmpeg | Conversion audio | `brew install ffmpeg` |
| yt-dlp | Téléchargement audio | `brew install yt-dlp` |
| afplay | Prévisualisation (inclus dans macOS) | — |

## Données

Toutes les données sont stockées **localement** :

- **Configuration** : `~/.config/music_manager/config.json`
- **Données** : dossier choisi au premier lancement
- **Aucune donnée** n'est envoyée à des serveurs tiers

## Dépannage

### Apple Music ne répond pas

Ouvre l'app Musique (dans le Dock ou Applications), puis relance Music Manager.

### Import échoué sur certaines pistes

Certaines pistes peuvent échouer si :
- La piste n'existe pas sur Deezer (orthographe différente, titre rare)
- YouTube n'a pas de version audio officielle
- La durée ne correspond pas (protection contre les mauvaises correspondances)

Ces pistes passent dans **À vérifier**, où tu peux choisir parmi les alternatives proposées. **Maintenance → Relancer les imports échoués** les retente.

### Tous les imports échouent avec « Apple Music a refusé … »

Apple Music copie le fichier dans son dossier Musique avant de l'ajouter à
la bibliothèque. Si ce dossier est introuvable, la copie échoue, aucune
piste n'est ajoutée et l'import s'arrête là. Apple Music affiche alors une
notification du type *« Échec de la tentative de copie sur le disque »*, avec
parfois un nom de disque vide.

Vérifie où pointe le réglage : **Musique → Réglages → Fichiers →
Emplacement du dossier Musique**. Si le dossier indiqué n'existe plus
(disque externe débranché, dossier renommé ou déplacé), corrige-le, ou
recrée le dossier manquant.

Attention : ne renomme pas un dossier qui contient déjà tes fichiers
audio, tes pistes deviendraient introuvables dans Apple Music.

## Licence

[MIT](LICENSE)
