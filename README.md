# Music Manager

Import de morceaux dans Apple Music avec pochettes HD et audio officiel.

```
Music Manager                                502 pistes · 34 albums

  ─── Pistes ──────────────────────────────────────────────────────

  ❯ requetes                                                  4/12
    ma_playlist                                                  ✓

  ─── Playlists ───────────────────────────────────────────────────

    road_trip                                                  0/8

  ───
    Outils
    Maintenance
    Aide

↑↓  naviguer    ⏎  sélectionner    esc  quitter
```

## Download

**[Telecharger la derniere version](https://github.com/ThomasDumont01/apple-music-manager/releases/latest)**

## Fonctionnalites

- **Importer des pistes** depuis un fichier CSV (export Spotify/Deezer/playlist)
- **Identifier la bibliotheque** : lier vos morceaux Apple Music a Deezer pour enrichir les metadonnees
- **Corriger les metadonnees** : titre, artiste, album, pochette HD (3000x3000)
- **Réinitialiser toutes les pochettes** : reappliquer en une fois la pochette de reference a toutes les pistes identifiees
- **Completer les albums** : importer les pistes manquantes d'albums partiels
- **Fusionner les albums** : rattacher jusqu'a trois pistes locales d'une edition a un album deja present apres verification par ISRC, proposer les editions ambiguës et signaler les editions proches
- **Trouver les doublons** : detecter les copies exactes et les versions proches a verifier (acoustique, live, remaster...)
- **Modifier une piste** : changer d'edition, de pochette, re-telecharger l'audio
- **Exporter une playlist** : sauvegarder vos playlists Apple Music en CSV
- **Widget bureau** (optionnel) : recherche, import et lecture depuis le bureau, via Ubersicht

## Pre-requis

- **macOS 10.15** (Catalina) ou plus recent
- **Apple Music** installee (l'app l'ouvre automatiquement au lancement)
- **Connexion internet** pour la recherche de metadonnees et le telechargement

## Installation

### Via le DMG (recommande)

1. Telecharger le fichier `.dmg` depuis les [Releases](https://github.com/ThomasDumont01/apple-music-manager/releases/latest)
2. Ouvrir le DMG
3. Clic sur **Installer Music Manager**. L'app n'est pas signee Apple, macOS peu bloquer le lancement. Si c'est le cas : **Reglages Systeme → Confidentialite et securite → Autoriser quand meme → Relancer le dmg**
4. L'installation est automatique (~2 minutes) :
   - Installe Homebrew si absent
   - Installe ffmpeg et yt-dlp via brew
   - Installe Music Manager dans `/Applications`
   - Installe le widget Ubersicht si Ubersicht est present
5. L'app s'ouvre automatiquement a la fin

### Via la ligne de commande

```bash
brew install ffmpeg yt-dlp
uv tool install music-manager
music-manager
```

## Widget bureau (optionnel)

Un widget [Ubersicht](https://tracesof.net/uebersicht/) pose Music Manager
directement sur le bureau : recherche Deezer (morceaux et playlists), apercu
et import, depot de CSV Exportify, suivi d'import en direct et lecture
Apple Music.

Le widget pilote l'application installee — il ne duplique aucune logique.

**Installation**

1. Installer [Ubersicht](https://tracesof.net/uebersicht/) et le lancer une fois
2. Lancer :

```bash
music-manager install-widget
```

3. Menu Ubersicht -> **Refresh all widgets**

Si vous installez Ubersicht *avant* le DMG, l'installeur pose le widget tout
seul. La commande est idempotente : relancez-la apres chaque mise a jour pour
garder le widget synchronise avec l'application. Un widget que vous auriez
modifie a la main est sauvegarde en `.jsx.bak` avant remplacement.

**Ou vivent les fichiers**

Le widget et son cache de pochettes sont copies dans le dossier de widgets
declare par Ubersicht (par defaut
`~/Library/Application Support/Übersicht/widgets/`). Pour forcer un autre
emplacement, definir `MUSIC_MANAGER_WIDGET_ASSETS_DIR`.

## Premier lancement

Au premier lancement, Music Manager :

1. **Presente les fonctionnalites** et explique le fonctionnement
2. **Verifie les dependances** (ffmpeg, yt-dlp, Apple Music)
3. **Scanne votre bibliotheque** Apple Music
4. **Identifie vos pistes** en lisant les identifiants audio et en les resolvant sur Deezer

## Utilisation

### Navigation

| Touche | Action |
|--------|--------|
| `↑` `↓` | Naviguer dans les menus |
| `⏎` | Selectionner / Confirmer |
| `esc` | Retour / Quitter |
| `espace` | Cocher / Decocher |
| `s` | Passer un element |
| `p` | Previsualiser (ecouter 30s / voir pochette) |

### Importer des pistes

1. Placez vos fichiers CSV dans le dossier Music Manager
2. Selectionnez **Importer des pistes** dans le menu
3. Music Manager cherche chaque piste sur Deezer, telecharge l'audio depuis YouTube, et l'importe dans Apple Music avec les metadonnees et la pochette HD

### Format CSV

```csv
title,artist,album
Bohemian Rhapsody,Queen,A Night at the Opera
Imagine,John Lennon,Imagine
```

Les exports Spotify (via [Exportify](https://exportify.net)) et Deezer sont automatiquement convertis.

## Dependances systeme

| Outil | Usage | Installation |
|-------|-------|-------------|
| ffmpeg | Conversion audio | `brew install ffmpeg` |
| yt-dlp | Telechargement audio | `brew install yt-dlp` |
| afplay | Previsualisation (inclus dans macOS) | — |

## Donnees

Toutes les donnees sont stockees **localement** :

- **Configuration** : `~/.config/music_manager/config.json`
- **Donnees** : dossier choisi au premier lancement
- **Aucune donnee** n'est envoyee a des serveurs tiers

## Depannage

### Apple Music ne repond pas

Ouvrez l'app Music (dans le Dock ou Applications), puis relancez Music Manager.

### Import echoue sur certaines pistes

Certaines pistes peuvent echouer si :
- La piste n'existe pas sur Deezer (orthographe differente, titre rare)
- YouTube n'a pas de version audio officielle
- La duree ne correspond pas (protection contre les mauvais matches)

Ces pistes passent en **revue manuelle** ou vous pouvez choisir parmi les alternatives proposees.

### Tous les imports echouent avec "Apple Music a refuse ..."

Apple Music copie le fichier dans son dossier Musique avant de l'ajouter a
la bibliotheque. Si ce dossier est introuvable, la copie echoue, aucune
piste n'est ajoutee et l'import s'arrete la. Apple Music affiche alors une
notification du type *"Echec de la tentative de copie sur le disque"*, avec
parfois un nom de disque vide.

Verifiez ou pointe le reglage : **Musique -> Reglages -> Fichiers ->
Emplacement du dossier Musique**. Si le dossier indique n'existe plus
(disque externe debranche, dossier renomme ou deplace), corrigez-le, ou
recreez le dossier manquant.

Attention : ne renommez pas un dossier qui contient deja vos fichiers
audio, vos pistes deviendraient introuvables dans Apple Music.

## Licence

[MIT](LICENSE)
