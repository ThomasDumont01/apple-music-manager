"""User-facing text — menu labels, hints, messages (French, "tu").

Every string shown to the user lives here. Rendering code never embeds
French literals: change wording here without touching layout logic.
"""

# ── Types ───────────────────────────────────────────────────────────────────

Hints = tuple[tuple[str, str], ...]
Plural = tuple[str, str]  # (singular, plural) — French: 0 and 1 are singular
"""Hint bar content: ((key, label), …) rendered as "key label · key label"."""


def french_spacing(text: str) -> str:
    """Non-breaking spaces inside « » and before : so wrapping never splits them."""
    return text.replace("« ", "«\u00a0").replace(" »", "\u00a0»").replace(" :", "\u00a0:")


# ── App ─────────────────────────────────────────────────────────────────────

APP_NAME = "Music Manager"
STATS_TRACKS: Plural = ("{count} piste", "{count} pistes")
STATS_ALBUMS: Plural = ("{count} album", "{count} albums")

# ── Menu items ──────────────────────────────────────────────────────────────
# Item format: (key, "label|badge|style"). Styles: cta, done, partial, danger.

MAIN_IDENTIFY = "Identifier la bibliothèque"
MAIN_IDENTIFY_BADGE = "{count} à identifier"
MAIN_IMPORT_ALL = "Tout traiter"
MAIN_TOOLS = "Outils"
MAIN_MAINTENANCE = "Maintenance"
MAIN_HELP = "Aide"

TOOLS_TITLE = "Outils"
MAINTENANCE_TITLE = "Maintenance"
HELP_TITLE = "Aide"

TOOLS_ITEMS: list[tuple[str, str] | None] = [
    ("modify", "Modifier une piste"),
    ("complete", "Compléter les albums"),
    ("merge_albums", "Fusionner les albums"),
    ("fix", "Corriger les métadonnées"),
    ("reset_covers", "Réinitialiser toutes les pochettes"),
    ("duplicates", "Trouver les doublons"),
    ("export", "Exporter une playlist"),
    None,
    ("back", "Retour au menu principal"),
]

MAINTENANCE_ITEMS: list[tuple[str, str] | None] = [
    ("reset_failed", "Relancer les imports échoués"),
    ("move_data", "Déplacer le dossier de données"),
    None,
    ("delete_all", "Supprimer toutes les données||danger"),
    None,
    ("back", "Retour au menu principal"),
]

BACK = "Retour"
APPLY = "Appliquer"

# ── Section labels ──────────────────────────────────────────────────────────

SECTION_PISTES = "Pistes"
SECTION_PLAYLISTS = "Playlists"

# ── Import ──────────────────────────────────────────────────────────────────

IMPORT_TITLE = "Import"
IMPORT_CSV_EMPTY = "Fichier vide."
IMPORT_TOTAL: Plural = ("{count} piste", "{count} pistes")
IMPORT_BATCH_LINE = "Import {idx}/{total} · {title} — {artist}"
IMPORT_RUNNING = "Import en cours"
IMPORT_CANCELLED = "Import interrompu — les pistes déjà importées sont conservées"
IMPORT_FAILED = "L'import a échoué — détails dans le journal"
DOWNLOAD_RUNNING = "Téléchargement en cours"
RETRY_RUNNING = "Nouvel essai en cours"

STATUS_LABELS = {
    "done": "",
    "skipped": "déjà traité",
    "not_found": "introuvable, à vérifier",
    "ambiguous": "plusieurs résultats, à vérifier",
    "mismatch": "version différente, à vérifier",
    "youtube_failed": "échec téléchargement",
    "duration_suspect": "durée suspecte, à vérifier",
    "apple_import_failed": "échec import Apple Music",
}

PLAYLIST_RESULT = "Playlist « {name} »"
PLAYLIST_ADDED: Plural = ("{count} ajoutée", "{count} ajoutées")
PLAYLIST_ALREADY: Plural = ("{count} déjà présente", "{count} déjà présentes")
PLAYLIST_UP_TO_DATE = "à jour"
PLAYLIST_ADDING = "Ajout à la playlist « {name} »…"

RATE_LIMIT_WAIT = "Limite YouTube atteinte — nouvel essai dans {wait}"
RATE_LIMIT_REASON = "{reason} — nouvel essai dans {wait}"

# ── Reason labels (shown in review) ─────────────────────────────────────────

REASON_LABELS = {
    "not_found": "Introuvable sur Deezer.",
    "ambiguous": "Plusieurs éditions trouvées.",
    "mismatch": "Édition différente de celle demandée.",
    "youtube_failed": "Aucune vidéo YouTube trouvée pour ce titre.",
    "duration_suspect": "Durée suspecte.",
}

# ── Summary labels ──────────────────────────────────────────────────────────

SUMMARY_IMPORTED: Plural = ("importée", "importées")
SUMMARY_EXISTING: Plural = ("existante", "existantes")
SUMMARY_FAILED = "à revoir"
SUMMARY_DELETED: Plural = ("supprimée", "supprimées")
SUMMARY_IGNORED: Plural = ("ignorée", "ignorées")
SUMMARY_NO_ACTION = "Aucune action"
SUMMARY_IDENTIFIED: Plural = ("identifiée", "identifiées")

# ── Review labels ───────────────────────────────────────────────────────────

REVIEW_TITLE = "À vérifier"
REVIEW_PENDING = "{count} en attente"
REVIEW_EDITION = "Quelle édition ?"
REVIEW_DEEZER = "Deezer : "
REVIEW_DURATION = "Durée : Deezer {expected} {arrow} YouTube {actual} ({pct} %)"
REVIEW_RECOMMENDED = "recommandé"
REVIEW_NO_RESULT = "Aucun résultat trouvé."
REVIEW_BATCH_ALL = "Tout accepter"
REVIEW_BATCH_REJECT = "Garder pour plus tard"
REVIEW_BATCH_ONE = "Vérifier une par une"
REVIEW_BATCH_OPTIONS: list[tuple[str, str]] = [
    (REVIEW_BATCH_ALL, "Accepte la version recommandée pour chaque piste"),
    (REVIEW_BATCH_REJECT, "Garde les pistes en attente dans le fichier"),
    (REVIEW_BATCH_ONE, "Choisis toi-même pour chaque piste"),
]

TRACKS_RATIO = "{local}/{total} pistes"

# ── Fix metadata labels ────────────────────────────────────────────────────

FIX_TITLE = "Corriger les métadonnées"
FIX_NO_IDENTIFIED = "Aucune piste identifiée."
FIX_UP_TO_DATE = "Tout est à jour."
FIX_SCANNING = "Analyse des métadonnées"
FIX_EXPLICIT_RUNNING = "Mise à jour du contenu explicite"
FIX_APPLY = "Appliquer la sélection"
FIX_SKIP = "Passer cet album"
FIX_IGNORE = "Ignorer définitivement"
FIX_COVER_UPGRADE = "{local} {arrow} 3000×3000"
FIX_COVER_BEST = "meilleure qualité disponible"
FIX_YES = "oui"
FIX_NO = "non"
FIX_SUMMARY_CORRECTED: Plural = ("album corrigé", "albums corrigés")
FIX_SUMMARY_UP_TO_DATE = "à jour"
FIX_SUMMARY_SKIPPED: Plural = ("passé", "passés")
FIX_SUMMARY_NONE = "Aucune correction"

RESET_COVERS_TITLE = "Réinitialiser toutes les pochettes"
RESET_COVERS_RUNNING = "Mise à jour de toutes les pochettes"
RESET_COVERS_FAILED = "Impossible de mettre à jour les pochettes."
RESET_COVERS_DONE = "{tracks}, {albums} mis à jour"
ALBUM_COUNT: Plural = ("{count} album", "{count} albums")
RESET_COVERS_SKIPPED: Plural = (
    "{count} piste sans album Deezer ignorée",
    "{count} pistes sans album Deezer ignorées",
)
RESET_COVERS_ALBUMS_FAILED: Plural = (
    "{count} album sans pochette disponible ou en échec",
    "{count} albums sans pochette disponible ou en échec",
)

FIELD_LABELS: dict[str, str] = {
    "title": "Titre",
    "artist": "Artiste",
    "album": "Album",
    "genre": "Genre",
    "year": "Année",
    "track_number": "N° piste",
    "disk_number": "N° disque",
    "total_tracks": "Total pistes",
    "album_artist": "Artiste album",
    "explicit": "Contenu explicite",
    "cover": "Pochette",
}

# ── Review actions ─────────────────────────────────────────────────────────

ACTION_LABELS: dict[str, str] = {
    "accept": "Accepter la version Deezer",
    "accept_audio": "Accepter cet audio",
    "skip": "Passer",
    "delete_csv": "Retirer du fichier",
    "search_deezer": "Chercher sur Deezer",
    "search_youtube": "Chercher sur YouTube",
    "retry": "Réessayer",
    "ignore_identify": "Ignorer définitivement",
    "ignore": "Ignorer définitivement",
}

REVIEW_OPTIONS: dict[str, list[str]] = {
    "not_found": ["skip", "search_deezer", "ignore", "delete_csv"],
    "mismatch": ["accept", "search_deezer", "skip", "ignore", "delete_csv"],
    "youtube_failed": ["retry", "search_youtube", "skip", "ignore", "delete_csv"],
    "duration_suspect": ["accept_audio", "search_youtube", "skip", "ignore", "delete_csv"],
}

# ── Search input ───────────────────────────────────────────────────────────

SEARCH_DEEZER_TITLE = "Chercher sur Deezer"
SEARCH_YOUTUBE_TITLE = "Chercher sur YouTube"
SEARCH_PROMPT_DEEZER = "Colle un lien Deezer (piste ou album) :"
SEARCH_PROMPT_YOUTUBE = "Colle un lien YouTube :"
SEARCH_ERROR_INVALID = "Lien invalide."
SEARCH_PLACEHOLDER = "recherche…"
LINK_PLACEHOLDER = "colle le lien ici…"

# ── Help page ──────────────────────────────────────────────────────────────

HELP_TAGLINE = "Importe ta musique dans Apple Music"
HELP_TAGLINE_2 = "pochettes HD · audio en qualité officielle"

HELP_SECTIONS: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "Menu principal",
        [
            ("Identifier", "relier la bibliothèque à Deezer"),
            ("Importer", "ajouter les pistes d'un fichier CSV"),
            ("Découverte", "playlist de titres proches de tes goûts"),
            ("", ""),
            ("", "Dépose un fichier CSV ou un export Spotify"),
            ("", "(exportify.app) dans le dossier de données,"),
            ("", "puis choisis-le dans le menu principal."),
        ],
    ),
    (
        "Outils",
        [
            ("Compléter", "pistes manquantes d'un album"),
            ("Fusionner", "rattacher les pistes aux bonnes éditions"),
            ("Corriger", "pochettes, genres, numéros"),
            ("Pochettes", "réinitialiser toutes les pochettes"),
            ("Modifier", "édition, pochette, métadonnées"),
            ("Doublons", "trouver et gérer les copies"),
            ("Exporter", "playlist en CSV"),
        ],
    ),
    (
        "Maintenance",
        [
            ("Relancer", "réessayer les imports échoués"),
            ("Déplacer", "changer le dossier de données"),
            ("Supprimer", "effacer toutes les données"),
        ],
    ),
]

# ── Welcome screen ─────────────────────────────────────────────────────────

WELCOME_INTRO = (
    "Importe ta musique dans Apple Music avec",
    "pochettes HD et audio en qualité officielle.",
)
WELCOME_FEATURES: list[tuple[str, str]] = [
    ("♪", "Importer depuis un CSV Spotify ou Deezer"),
    ("♫", "Pochettes HD 3000×3000 automatiques"),
    ("✓", "Correction des métadonnées en un clic"),
    ("♪", "Détection et suppression des doublons"),
]
WELCOME_HOW = "Comment ça marche"
WELCOME_STEPS = [
    "On vérifie que tout est prêt",
    "On scanne ta bibliothèque Apple Music",
    "Tu déposes tes CSV dans le dossier dédié",
    "Music Manager fait le reste",
]

# ── Checks screen ──────────────────────────────────────────────────────────

CHECKS_TITLE = "Music Manager"
CHECKS_DEPS_LABEL = "Outils système"
CHECKS_APPLE_LABEL = "Apple Music"
CHECKS_DEEZER_LABEL = "Deezer"
CHECKS_YOUTUBE_LABEL = "YouTube"
CHECKS_ITUNES_LABEL = "Pochettes iTunes"
CHECKS_UNAVAILABLE = "indisponible"
CHECKS_MISSING = "manquant"
CHECKS_BREW_PROMPT = "Installer avec Homebrew ?"
CHECKS_BREW_INSTALL = "Installation"
CHECKS_BREW_FAILED = "Installation échouée."
CHECKS_ERROR_NO_BREW = (
    "Installe les outils manquants à la main :",
    "brew install ffmpeg yt-dlp",
)
CHECKS_ERROR_APPLE = (
    "Apple Music ne répond pas.",
    "Ouvre l'app Musique (dans le Dock ou Applications),",
    "puis relance Music Manager.",
)
CHECKS_UPDATE = "Mise à jour"
CHECKS_UPDATE_AVAILABLE = "v{version} disponible"
CHECKS_UPDATE_DOWNLOADED = "Mise à jour téléchargée"
CHECKS_UPDATE_FAILED = "échec du téléchargement"
CHECKS_UPDATE_INSTRUCTIONS = (
    "L'installeur s'est ouvert.",
    "Double-clique sur « Installer Music Manager » pour mettre à jour.",
    "L'app va se fermer.",
)

# ── Setup screen ───────────────────────────────────────────────────────────

SETUP_TITLE = "Premier lancement"
SETUP_SCAN_LIBRARY = "Lecture de la bibliothèque"
SETUP_SCAN_ISRC = "Lecture des identifiants"
SETUP_RESOLVE_ISRC = "Identification sur Deezer"
SETUP_DONE = "Premier lancement terminé"
SETUP_DETECTED = "{count} pistes détectées"
SETUP_IDENTIFIED: Plural = ("{count} identifiée sur Deezer", "{count} identifiées sur Deezer")
SETUP_TO_IDENTIFY = "{count} à identifier"

# ── Hint bars ───────────────────────────────────────────────────────────────

_NAV = ("↑↓", "naviguer")
_CHOOSE = ("⏎", "choisir")
_BACK = ("esc", "retour")
_TOGGLE = ("espace", "cocher")

HELP_MAIN: Hints = (_NAV, _CHOOSE, ("esc", "quitter"))
HELP_SUB: Hints = (_NAV, _CHOOSE, _BACK)
HELP_NAV: Hints = (_NAV, _CHOOSE)
HELP_CONFIRM: Hints = (_NAV, _CHOOSE, ("esc", "annuler"))
HELP_IMPORT: Hints = (("…", "import en cours"), ("esc", "interrompre"))
HELP_REVIEW: Hints = (_NAV, _CHOOSE, ("p", "écouter"))
HELP_REVIEW_START: Hints = (("⏎", "vérifier les pistes"),)
HELP_REVIEW_BATCH: Hints = (_NAV, _CHOOSE)
HELP_SEARCH_INPUT: Hints = (("⏎", "valider"), _BACK)
HELP_BACK: Hints = (("esc", "retour au menu"),)
HELP_HELP: Hints = (_BACK,)
HELP_CONTINUE: Hints = (("⏎", "continuer"),)
HELP_QUEUE_NEXT: Hints = (("⏎", "fichier suivant"), ("esc", "retour au menu"))
HELP_WORKING: Hints = ()

QUIT_QUESTION = "Quitter Music Manager ?"
PROMPT_QUIT: Hints = (("⏎", "quitter"), ("esc", "rester"))
IMPORT_CANCEL_QUESTION = "Interrompre l'import ?"
PROMPT_IMPORT_CANCEL: Hints = (("⏎", "interrompre"), ("esc", "continuer"))
IDENTIFY_CANCEL_QUESTION = "Interrompre l'identification ?"
PROMPT_IDENTIFY_CANCEL: Hints = PROMPT_IMPORT_CANCEL

HELP_MODIFY_SEARCH: Hints = (("…", "tape pour rechercher"), _BACK)
HELP_MODIFY_ACTIONS: Hints = (_NAV, _CHOOSE, _BACK)
HELP_MODIFY_EDITIONS: Hints = (_NAV, _CHOOSE, ("p", "écouter"), _BACK)
HELP_MODIFY_METADATA: Hints = (_NAV, ("⏎", "modifier / appliquer"), _BACK)
HELP_MODIFY_COVERS: Hints = (_NAV, _CHOOSE, ("p", "voir"), _BACK)

HELP_FIX: Hints = (_NAV, _TOGGLE, ("⏎", "appliquer"))
HELP_FIX_COVER: Hints = (_NAV, _TOGGLE, ("⏎", "appliquer"), ("p", "pochette"))

HELP_EXPORT: Hints = (_NAV, _TOGGLE, ("⏎", "exporter"))
HELP_COMPLETE: Hints = (_NAV, _TOGGLE, ("a", "tout"), ("⏎", "compléter"))
HELP_MERGE: Hints = (_NAV, _TOGGLE, ("a", "vérifiées"), _CHOOSE)

HELP_IDENTIFY: Hints = (("…", "identification en cours"), ("esc", "interrompre"))
HELP_IDENTIFY_DONE: Hints = (("⏎", "vérifier les albums"),)
HELP_IDENTIFY_PICK: Hints = (_NAV, _CHOOSE, ("p", "voir"), ("s", "passer"), _BACK)
HELP_IDENTIFY_REVIEW: Hints = (_NAV, _CHOOSE, ("p", "écouter"), ("esc", "passer"))

HELP_DUP: Hints = (_NAV, ("⏎", "garder"), ("s", "passer"), ("p", "écouter"), _BACK)
HELP_DUP_PL: Hints = (_NAV, ("⏎", "valider"), ("s", "passer"), _BACK)

HELP_CHECKS: Hints = (("⏎", "continuer"),)
HELP_CHECKS_BREW: Hints = (("⏎", "installer"), ("esc", "quitter"))
HELP_CHECKS_ERROR: Hints = (("esc", "quitter"),)
HELP_CHECKS_UPDATE: Hints = (("⏎", "télécharger la mise à jour"), ("esc", "ignorer"))
HELP_CHECKS_DOWNLOADING: Hints = (("…", "téléchargement en cours"),)
HELP_CHECKS_CLOSE: Hints = (("⏎", "fermer l'app"),)
HELP_SETUP: Hints = (("…", "lecture en cours"),)
HELP_SETUP_DONE: Hints = (("⏎", "continuer vers le menu"),)
HELP_WELCOME: Hints = (("⏎", "commencer"),)

# ── Modify track labels ────────────────────────────────────────────────────

MODIFY_TITLE = "Modifier une piste"
MODIFY_SEARCH_PROMPT = "Recherche"
MODIFY_NO_RESULTS = "Aucun résultat"
MODIFY_SECTION_TRACKS = "Pistes"
MODIFY_SECTION_ALBUMS = "Albums"

MODIFY_TRACK_ACTIONS: list[tuple[str, str] | None] = [
    ("edition", "Changer d'édition"),
    ("redownload", "Retélécharger l'audio"),
    ("replace_url", "Remplacer l'audio (lien YouTube)"),
    ("cover", "Changer la pochette"),
    ("metadata", "Modifier les métadonnées"),
    ("delete", "Supprimer la piste"),
    None,
    ("back", "Retour"),
]

MODIFY_ALBUM_ACTIONS: list[tuple[str, str] | None] = [
    ("album_edition", "Changer d'édition de l'album"),
    ("album_cover", "Changer la pochette"),
    ("album_metadata", "Modifier les métadonnées"),
    ("album_delete", "Supprimer l'album"),
    None,
    ("back", "Retour"),
]

MODIFY_STATUS = {
    "resolving": "Recherche sur Deezer",
    "importing": "Import en cours",
    "downloading": "Téléchargement",
    "deleting_old": "Suppression de l'ancienne version",
}

MODIFY_METADATA_FIELDS: list[tuple[str, str]] = [
    ("title", "Titre"),
    ("artist", "Artiste"),
    ("album", "Album"),
    ("album_artist", "Artiste album"),
    ("genre", "Genre"),
    ("year", "Année"),
    ("track_number", "N° piste"),
]

MODIFY_SEARCHING_EDITIONS = "Recherche des éditions"
MODIFY_NO_OTHER_EDITION = "Aucune autre édition disponible."
MODIFY_NO_EDITION = "Aucune édition trouvée."
MODIFY_REDOWNLOADING = "Nouveau téléchargement"
MODIFY_PASTE_YOUTUBE = "Colle le lien YouTube :"
MODIFY_DOWNLOAD_IMPORT = "Téléchargement et import"
MODIFY_SEARCHING_COVERS = "Recherche des pochettes"
MODIFY_NO_COVER = "Aucune pochette disponible."
MODIFY_APPLYING_COVER = "Application de la pochette"
MODIFY_APPLYING_CHANGES = "Application des modifications"
MODIFY_IMPORT_PROGRESS = "Import {current}/{total}"
MODIFY_DONE = "Modification effectuée"
MODIFY_CURRENT = "actuelle"
MODIFY_DELETE_TRACK = "Supprimer cette piste ?"
MODIFY_DELETE_ALBUM = "Supprimer cet album ({tracks}) ?"
MODIFY_DELETE = "Supprimer"
MODIFY_CANCEL = "Annuler"
MODIFY_KEEP = "Conserver"
MODIFY_UNMATCHED: Plural = (
    "{count} piste absente de la nouvelle édition :",
    "{count} pistes absentes de la nouvelle édition :",
)
MODIFY_UNMATCHED_ASK = "Supprimer ces pistes d'Apple Music ?"
MODIFY_ALBUM_HEADER = "{album} — {artist}"

MODIFY_ERRORS: dict[str, str] = {
    "deezer_resolve_failed": "Introuvable sur Deezer — vérifie l'orthographe",
    "youtube_failed": "Échec YouTube — vérifie ta connexion",
    "youtube_download_failed": "Échec YouTube — vérifie ta connexion",
    "cover_download_failed": "Échec pochette — réessaie plus tard",
    "no_deezer_id": "Piste non identifiée — identifie la bibliothèque d'abord",
    "track_not_found": "Piste introuvable dans la bibliothèque",
    "no_fields": "Aucun champ à modifier",
    "album_tracklist_empty": "Album vide sur Deezer",
    "all_skipped": "Toutes les pistes déjà à jour",
    "import_failed": "Échec import — vérifie qu'Apple Music est ouvert",
    "unexpected_error": "Erreur inattendue — détails dans le journal",
    "duration_suspect": "La durée du son trouvé ne correspond pas — piste conservée",
    "playlists_unreadable": "Playlists illisibles — vérifie qu'Apple Music est ouvert",
    "playlist_rewrite_failed": "Playlists non modifiables — piste d'origine conservée",
    "no_isrc": "Identifiant manquant — identifie la bibliothèque d'abord",
    "apple_artwork_failed": "Apple Music a refusé la pochette — réessaie",
    "apple_update_failed": "Apple Music a refusé la modification — réessaie",
    "apple_import_failed": "Apple Music a refusé l'import — vérifie qu'il est ouvert",
    "import_error": "Échec import — détails dans le journal",
    "apple_file_missing": "Fichier introuvable après l'import dans Apple Music",
    "not_on_deezer": "Introuvable sur Deezer",
    "deezer_unavailable": "Deezer ne répond pas — réessaie plus tard",
    "youtube_not_found": "Introuvable sur YouTube",
    "youtube_blocked": "YouTube bloque le téléchargement — mets à jour l'outil de téléchargement",
    "youtube_unavailable": "Vidéo YouTube indisponible",
    "youtube_rate_limited": "YouTube limite les téléchargements — réessaie plus tard",
    "youtube_cookies_needed": "YouTube demande une connexion — active les cookies",
    "youtube_timeout": "YouTube ne répond pas — vérifie ta connexion",
    "youtube_error": "Échec YouTube — vérifie ta connexion",
}
MODIFY_ERROR_UNKNOWN = "Erreur inconnue"

# ── Maintenance labels ─────────────────────────────────────────────────────

MAINT_CONFIRM_DELETE = "Supprimer toutes les données Music Manager ?"
MAINT_CONFIRM_DELETE_DETAIL = "Ta bibliothèque Apple Music n'est pas touchée."
MAINT_CONFIRM = "Supprimer"
MAINT_CANCEL = "Annuler"
MAINT_RESET_DONE: Plural = (
    "{count} import en échec réinitialisé",
    "{count} imports en échec réinitialisés",
)
MAINT_MOVE_CANCELLED = "Déplacement annulé"
MAINT_MOVE_FAILED = "Déplacement impossible (même dossier ?)"
MAINT_MOVE_CONFLICT = "Ce dossier contient déjà des données Music Manager. Les remplacer ?"
MAINT_MOVE_CONFLICT_DETAIL = "Les données actuelles de ce dossier seront supprimées."
MAINT_MOVE_OVERWRITE = "Remplacer"
MAINT_MOVE_ERROR = "Déplacement impossible — vérifie l'espace disque et les droits du dossier"

# ── Errors ──────────────────────────────────────────────────────────────────

SAVE_FAILED = (
    "Sauvegarde impossible — disque plein ? Libère de la place, rien n'est perdu pour l'instant."
)

# ── Export playlist labels ─────────────────────────────────────────────────

EXPORT_TITLE = "Exporter une playlist"
EXPORT_NO_PLAYLISTS = "Aucune playlist trouvée."
EXPORT_APPLY = "Exporter la sélection"
EXPORT_BACK = "Retour"
EXPORT_DONE = "{playlists}, {tracks}"
EXPORT_PLAYLISTS: Plural = ("{count} playlist exportée", "{count} playlists exportées")
EXPORT_NONE = "Aucune playlist exportée"

# ── Complete albums labels ─────────────────────────────────────────────────

COMPLETE_TITLE = "Compléter les albums"
COMPLETE_NO_IDENTIFIED = "Aucune piste identifiée."
COMPLETE_NONE_FOUND = "Tous les albums sont complets."
COMPLETE_APPLY = "Compléter la sélection"
COMPLETE_BACK = "Retour"
COMPLETE_META = "{albums} · {missing}"
COMPLETE_MISSING: Plural = ("{count} piste manquante", "{count} pistes manquantes")
COMPLETE_PROGRESS_META = "album {idx}/{total}"
COMPLETE_SUMMARY_IMPORTED: Plural = ("piste importée", "pistes importées")
COMPLETE_SUMMARY_FAILED: Plural = ("échouée", "échouées")
COMPLETE_SUMMARY_NONE = "Aucune piste à importer"

# ── Merge albums labels ───────────────────────────────────────────────────

MERGE_TITLE = "Fusionner les albums"
MERGE_SCANNING = "Recherche des singles et EP courts à rattacher"
MERGE_NONE_FOUND = "Aucune fusion d'album proposée."
MERGE_APPLY = "Fusionner la sélection"
MERGE_BACK = "Retour"
MERGE_VERIFIED_SECTION = "Fusions vérifiées"
MERGE_REVIEW_SECTION = "Éditions à choisir"
MERGE_RELATED_SECTION = "Éditions proches — à vérifier"
MERGE_META: Plural = ("{count} proposition", "{count} propositions")
MERGE_RUNNING = "Fusion des albums"
MERGE_PROGRESS = "Fusion"
MERGE_FAILED = "Impossible de fusionner les albums."
MERGE_DONE: Plural = (
    "{count} piste rattachée à un album",
    "{count} pistes rattachées à un album",
)
MERGE_NOT_APPLIED: Plural = (
    "{count} proposition non appliquée",
    "{count} propositions non appliquées",
)

# ── YouTube session (Safari) ─────────────────────────────────────────────

COOKIES_FOUND = "Compte YouTube détecté dans Safari. Utiliser cette session ?"
COOKIES_NOT_FOUND = "Connexion YouTube requise pour cette vidéo."
COOKIES_WAIT_LOGIN = "Connecte-toi à YouTube dans Safari, puis appuie sur Entrée"
COOKIES_ACTIVATED = "Session YouTube de Safari activée"
COOKIES_FAILED = "Session Safari refusée par YouTube — vidéo ignorée"
COOKIES_DECLINED = "Vidéos restreintes ignorées pour cette session"
COOKIES_USE = "Utiliser ma session Safari"
COOKIES_OPEN_SAFARI = "Ouvrir Safari pour me connecter"
COOKIES_IGNORE = "Ignorer"


def plural(count: int, forms: Plural) -> str:
    """Pick the singular/plural form for count and fill {count} if present."""
    form = forms[0] if count <= 1 else forms[1]
    return form.format(count=count) if "{count}" in form else form


def track_count(count: int) -> str:
    """'1 piste' / '12 pistes' (0 → '0 piste')."""
    return f"{count} piste" if count <= 1 else f"{count} pistes"


def format_wait(seconds: int) -> str:
    """Format seconds into human-readable wait time (30s, 2min, 30min, 1h)."""
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        minutes = seconds // 60
        return f"{minutes}min"
    hours = seconds // 3600
    return f"{hours}h"


# ── Identify labels ────────────────────────────────────────────────────────

IDENTIFY_TITLE = "Identifier la bibliothèque"
IDENTIFY_CRUMB = "Identifier"
IDENTIFY_SCANNING = "Identification en cours"
IDENTIFY_SCAN_LIBRARY = "Lecture de la bibliothèque"
IDENTIFY_SEARCHING = "Recherche sur Deezer"
IDENTIFY_SEARCHING_ALBUMS = "Recherche des albums sur Deezer"
IDENTIFY_SEARCHING_ALBUM = "Recherche : {album}"
IDENTIFY_MATCHING = "Correspondance des pistes"
IDENTIFY_SEARCHING_TRACKS = "Recherche sur Deezer ({count} pistes)"
IDENTIFY_ERROR = "Erreur pendant l'identification."
IDENTIFY_UP_TO_DATE = "Bibliothèque à jour"
IDENTIFY_DONE = "Identification terminée"
IDENTIFY_PENDING = "en attente ({albums})"
IDENTIFY_PENDING_ALBUMS: Plural = ("album en attente", "albums en attente")
IDENTIFY_SKIP = "Passer"

# ── Duplicates labels ─────────────────────────────────────────────────────

DUP_TITLE = "Trouver les doublons"
DUP_NO_IDENTIFIED = "Aucune piste identifiée."
DUP_NONE_FOUND = "Aucun doublon trouvé."
DUP_KEEP = "Garder cette version"
DUP_NEAR_MATCH = "Versions proches — à vérifier avant suppression"
DUP_SKIP = "Passer"
DUP_IGNORE = "Ignorer définitivement"
DUP_REMOVING = "Suppression en cours"

DUP_PL_HEADER = "Playlist : {name}"
DUP_PL_FOLDER_HEADER = "Playlist : {folder} / {name}"
DUP_PL_DEDUPE = "Retirer les doublons de la playlist"
DUP_PL_REMOVING = "Dédoublonnage en cours"
DUP_SUMMARY_REMOVED: Plural = ("doublon supprimé", "doublons supprimés")
DUP_SUMMARY_PL_REMOVED: Plural = ("retiré des playlists", "retirés des playlists")
DUP_SUMMARY_SKIPPED: Plural = ("passé", "passés")
DUP_SUMMARY_IGNORED: Plural = ("ignoré", "ignorés")
DUP_SUMMARY_NONE = "Aucun doublon"
YOUTUBE_URL_PLACEHOLDER = "lien YouTube…"

# ── Découverte ─────────────────────────────────────────────────────────────

MAIN_DISCOVERY = "Découverte"
DISCOVERY_TITLE = "Découverte"
DISCOVERY_SETTINGS_TITLE = "Réglages"
DISCOVERY_BADGE_NEW = "nouveau"
DISCOVERY_TRACKS: Plural = ("{count} titre", "{count} titres")
DISCOVERY_GENRES: Plural = ("{count} genre", "{count} genres")
DISCOVERY_AGE_NOW = "à l'instant"
DISCOVERY_AGE_MINUTES = "il y a {count} min"
DISCOVERY_AGE_HOURS = "il y a {count} h"
DISCOVERY_AGE_DAYS = "il y a {count} j"

DISCOVERY_LOADING = "Je prépare ta prochaine Découverte…"
DISCOVERY_LOADING_DETAIL = "Lecture de tes écoutes et recherche de titres proches"
DISCOVERY_NO_APPLE = french_spacing(
    "Apple Music ne répond pas : ouvre l'app Musique, puis réessaie."
)
DISCOVERY_PREVIEW_FAILED = "Impossible de préparer la Découverte — détails dans le journal"

DISCOVERY_KEEP = "Garder {count}"
DISCOVERY_KEEP_DETAIL = "gardés : aimés ou ajoutés à une playlist"
DISCOVERY_REPLACE = "Remplacer {count}"
DISCOVERY_ADD = "Ajouter {count}"
DISCOVERY_NOTHING = "Rien à changer pour l'instant"
DISCOVERY_UNDECIDED: Plural = (
    "{count} titre encore à l'essai : il reste",
    "{count} titres encore à l'essai : ils restent",
)
DISCOVERY_DEFERRED: Plural = (
    "{count} titre gardé en attendant un remplaçant",
    "{count} titres gardés en attendant un remplaçant",
)
DISCOVERY_SECTION_GENRES = "Genres"
DISCOVERY_SECTION_TRACKS = "Au programme"
DISCOVERY_REASON_RELATED = "proche de {seeds}"
DISCOVERY_REASON_RELATED_ANY = "proche de tes artistes"
DISCOVERY_REASON_SEED = "un artiste que tu écoutes"
DISCOVERY_NO_GENRES = french_spacing(
    "Pas encore assez d'écoutes pour te proposer des titres : "
    "écoute un peu plus de musique, puis reviens."
)
DISCOVERY_NO_TRACKS = "Aucun nouveau titre à proposer pour l'instant."

DISCOVERY_BLOCKED: dict[str, str] = {
    key: french_spacing(message)
    for key, message in {
        "name_collision": (
            "Tu as déjà une playlist « Découverte » : "
            "renomme-la pour que je puisse créer la mienne."
        ),
        "apple_music_unavailable": DISCOVERY_NO_APPLE,
    }.items()
}
DISCOVERY_BLOCKED_UNKNOWN = "La Découverte ne peut pas être mise à jour pour l'instant."

DISCOVERY_WARNINGS: dict[str, str] = {
    key: french_spacing(message)
    for key, message in {
        "favorites_unavailable": "Je n'ai pas pu lire tes favoris : aucun titre ne sera retiré.",
        "playlists_unavailable": "Je n'ai pas pu lire tes playlists : aucun titre ne sera retiré.",
        "library_scan_suspect": "Ta bibliothèque semble incomplète : aucun titre ne sera retiré.",
        "playlist_missing": (
            "La playlist « Découverte » a été supprimée : je la recrée, sans rien retirer."
        ),
        "cancelled": "Préparation interrompue.",
    }.items()
}

DISCOVERY_PHASES: list[tuple[str, str]] = [
    ("scan", "Lecture de ta bibliothèque"),
    ("plan", "Choix des titres"),
    ("classify", "Bilan des titres écoutés"),
    ("import", "Ajout des nouveaux titres"),
    ("remove", "Retrait des titres non retenus"),
    ("playlist", "Mise à jour de la playlist"),
]
DISCOVERY_PROGRESS_FAILED: Plural = ("{count} échec", "{count} échecs")
DISCOVERY_CANCELLING = "Arrêt après le titre en cours…"
APPLE_IMPORT_FINISHING = "Apple Music termine l'import…"
DISCOVERY_CANCEL_QUESTION = "Interrompre la Découverte ?"
PROMPT_DISCOVERY_CANCEL: Hints = (("⏎", "interrompre"), ("esc", "continuer"))

DISCOVERY_SUMMARY_IMPORTED: Plural = ("ajouté", "ajoutés")
DISCOVERY_SUMMARY_REMOVED: Plural = ("retiré", "retirés")
DISCOVERY_SUMMARY_ADOPTED: Plural = ("gardé", "gardés")
DISCOVERY_SUMMARY_FAILED: Plural = ("échec", "échecs")
DISCOVERY_SUMMARY_NONE = "Rien n'a changé"
DISCOVERY_SUMMARY_COUNT: Plural = (
    "La playlist compte {count} titre",
    "La playlist compte {count} titres",
)
DISCOVERY_SUMMARY_PLAYLIST_FAILED = french_spacing(
    "La playlist n'a pas pu être mise à jour dans Apple Music : réessaie plus tard."
)
DISCOVERY_SUMMARY_VANISHED: Plural = (
    "{count} titre que tu as supprimé n'est plus suivi",
    "{count} titres que tu as supprimés ne sont plus suivis",
)
DISCOVERY_CANCELLED = "Découverte interrompue — les titres déjà ajoutés restent"
DISCOVERY_FAILED = "La Découverte a échoué — détails dans le journal"
DISCOVERY_SECTION_FAILED = "Pas ajoutés"
DISCOVERY_MORE: Plural = ("et {count} autre", "et {count} autres")

DISCOVERY_FAILURE_LABELS: dict[str, str] = {
    "youtube_not_found": "introuvable sur YouTube",
    "youtube_blocked": "téléchargement refusé",
    "youtube_unavailable": "vidéo indisponible",
    "youtube_rate_limited": "YouTube limite les téléchargements",
    "youtube_cookies_needed": "vérification YouTube nécessaire",
    "youtube_timeout": "téléchargement trop long",
    "youtube_error": "échec du téléchargement",
    "youtube_failed": "échec du téléchargement",
    "not_on_deezer": "introuvable sur Deezer",
    "deezer_unavailable": "Deezer ne répond pas",
    "skipped_deezer_unavailable": "Deezer ne répond pas",
    "duration_suspect": "durée inattendue",
    "apple_import_failed": "refusé par Apple Music",
    "import_error": "erreur pendant l'ajout",
    "no_apple_id": "Apple Music n'a pas répondu",
    "recently_failed": "déjà tenté récemment",
}
DISCOVERY_FAILURE_UNKNOWN = "échec"

DISCOVERY_SETTING_SIZE = "Taille de la playlist"
DISCOVERY_SETTING_IMPORTS = "Imports max par rafraîchissement"
DISCOVERY_SETTING_RANGE = "De {low} à {high} titres · {default} par défaut"
DISCOVERY_SETTING_INVALID = "Choisis un nombre entre {low} et {high}."
DISCOVERY_SETTINGS_SAVE_FAILED = "Réglages non enregistrés — vérifie l'espace disque."

MENU_WARN_SCAN_FAILED = "Bibliothèque illisible au démarrage : aucune synchro"
MENU_WARN_REMOVAL_BLOCKED = "Bibliothèque incomplète au démarrage : aucune piste retirée"
MENU_WARN_DETAIL = "Ouvre l'app Musique, puis relance Music Manager."

HELP_DISCOVERY_LOADING: Hints = (("…", "préparation"), _BACK)
HELP_DISCOVERY_PREVIEW: Hints = (
    ("↑↓", "parcourir"),
    ("⏎", "lancer"),
    ("s", "réglages"),
    _BACK,
)
HELP_DISCOVERY_EMPTY: Hints = (("⏎", "lancer"), ("s", "réglages"), _BACK)
HELP_DISCOVERY_BLOCKED: Hints = (("⏎", "réessayer"), ("s", "réglages"), _BACK)
HELP_DISCOVERY_RUNNING: Hints = (("…", "Découverte en cours"), ("esc", "interrompre"))
HELP_DISCOVERY_LOCKED: Hints = (("…", "mise à jour de la playlist"),)
HELP_DISCOVERY_SETTINGS: Hints = (
    ("↑↓", "choisir"),
    ("←→", "ajuster"),
    ("⏎", "enregistrer"),
    _BACK,
)


def format_age(seconds: float) -> str:
    """'à l'instant' / 'il y a 5 min' / 'il y a 3 h' / 'il y a 2 j' (negative → now)."""
    value = int(seconds)
    if value < 60:
        return DISCOVERY_AGE_NOW
    if value < 3600:
        return DISCOVERY_AGE_MINUTES.format(count=value // 60)
    if value < 86400:
        return DISCOVERY_AGE_HOURS.format(count=value // 3600)
    return DISCOVERY_AGE_DAYS.format(count=value // 86400)
