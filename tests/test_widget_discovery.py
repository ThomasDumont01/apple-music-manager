"""Übersicht widget — Découverte card, shared run_id protocol, shell safety.

Static checks always run. Behaviour checks evaluate the real JSX under Deno
(stubbed React + ``run``) when ``deno`` is installed, and are skipped otherwise.
"""

import json
import os
import re
import shutil
import subprocess  # noqa: S404 — runs the local deno binary on a temp copy
from pathlib import Path

import pytest

WIDGET = Path(__file__).resolve().parent.parent / "music_manager" / "widget" / "music-manager.jsx"

_STUB = """
const __calls = []
globalThis.__runReply = ""
const React = {
  useState: (value) => [typeof value === "function" ? value() : value, () => {}],
  useEffect: () => {},
  useRef: (value) => ({current: value}),
  createElement: (type, props, ...children) => ({type, props: props || {}, children}),
  Fragment: "fragment",
}
const run = async (cmd) => { __calls.push(cmd); return globalThis.__runReply }
"""

_EXPORTS = """
export {
  __calls, escapeShellArg, isPlaylistId, plural, relativeAge, isActive, isDiscovery,
  blockedLines, discoveryPhaseLabel, discoverySummaryLine, discoveryOutcome, discoveryMeta,
  DiscoveryCard, IMPORT_REASONS, importReasonLabel, MusicPanel,
}
"""

RUNNER = Path(__file__).resolve().parent / "data" / "widget_discovery_runner.mjs"

# ── Static checks ───────────────────────────────────────────────────────────


def _source() -> str:
    return WIDGET.read_text(encoding="utf-8")


def test_widget_refresh_command_is_fixed_and_detached() -> None:
    source = _source()
    assert "discovery-refresh --detach" in source
    # Never a real (non dry-run) refresh without --detach from the widget.
    for match in re.finditer(r"discovery-refresh[^`]*`", source):
        assert "--detach" in match.group(0)


def test_widget_play_and_ids_are_guarded() -> None:
    source = _source()
    assert "const PLAYLIST_ID_RE = /^[A-F0-9]{16}$/" in source
    assert "play-playlist -- ${escapeShellArg(name)}" in source
    # Every ${…} interpolated into a run() command is a constant or escaped.
    for command in re.findall(r"run\(\s*`([^`]*)`", source):
        # \${…} is a shell variable inside the JS template, not interpolation.
        for expression in re.findall(r"(?<!\\)\$\{([^}]*)\}", command):
            # cmd / pidArg / nameArg are assembled from escapeShellArg() parts.
            assert expression in ("MM_RUN", "cmd") or expression.startswith(
                ("escapeShellArg(", "pidArg", "nameArg")
            ), (command, expression)


def test_widget_labels_deezer_unavailable() -> None:
    source = _source()
    assert 'deezer_unavailable: "Deezer ne répond pas' in source
    assert 'skipped_deezer_unavailable: "Deezer ne répond pas' in source
    assert "parsed.skipped_deezer_unavailable" in source


def test_widget_keeps_run_id_for_discovery() -> None:
    source = _source()
    start = source.index("async function launchDiscovery()")
    body = source[start : source.index("function playDiscovery", start)]
    assert 'runIdRef.current = reply.run_id || ""' in body
    assert 'runKindRef.current = "discovery"' in body
    assert 'reply.status === "blocked"' in body


# ── Behaviour under Deno ────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def widget_results(tmp_path_factory) -> dict:
    deno = shutil.which("deno")
    if not deno:
        pytest.skip("deno not installed")
    workdir = tmp_path_factory.mktemp("widget")
    source = _source()
    header = 'import { React, run } from "uebersicht"'
    assert header in source
    (workdir / "widget.jsx").write_text(source.replace(header, _STUB) + _EXPORTS, encoding="utf-8")
    shutil.copy(RUNNER, workdir / "runner.mjs")
    env = {**os.environ, "DENO_DIR": str(workdir / ".deno"), "NO_COLOR": "1"}
    completed = subprocess.run(  # noqa: S603
        [deno, "run", "--quiet", "--no-remote", "--no-config", str(workdir / "runner.mjs")],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=workdir,
        env=env,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_widget_helpers(widget_results: dict) -> None:
    results = widget_results
    assert results["pid_ok"] is True
    assert results["pid_lower"] is False
    assert results["pid_short"] is False
    assert results["pid_inject"] is False
    assert results["plural"] == ["0 titre", "1 titre", "28 titres"]
    assert results["age"] == [
        "à l'instant",
        "il y a 5 min",
        "il y a 3 h",
        "il y a 3 j",
        "",
        "",
        "à l'instant",
    ]
    assert results["active"] == [True, True, False, False]
    assert results["phase"] == ["Démarrage…", "Ajout des nouveaux titres", "Démarrage…"]
    assert results["blocked"][0] == [
        "Music Manager est ouvert.",
        "Ferme l'app pour rafraîchir la Découverte.",
    ]
    assert results["blocked"][1][0] == "Une autre tâche est en cours."
    assert results["blocked"][2][1] == "Ferme l'app pour importer depuis le widget."
    assert results["blocked"][3] == results["blocked"][1]
    assert results["reasons"] == ["Deezer ne répond pas — réessaie plus tard"] * 2
    assert results["summary_line"] == [
        "7 ajoutés · 5 retirés · 1 gardé · 2 échecs",
        "Rien n'a changé",
    ]


def test_widget_discovery_outcomes(widget_results: dict) -> None:
    results = widget_results
    done = results["outcome_done"]
    assert done["kind"] == "warn"
    assert done["title"] == "3 ajoutés · 1 retiré · 1 échec"
    assert "Je n'ai pas pu lire tes favoris : aucun titre retiré." in done["lines"]
    assert results["outcome_other_kind"] is None
    assert results["outcome_old_foreign"] is None
    assert results["outcome_old_own"] is True
    assert results["outcome_running"] is None
    error = results["outcome_error"]
    assert error["kind"] == "error"
    assert "secret" not in json.dumps(error)  # raw tracebacks never reach the UI
    assert results["outcome_crashed"]["title"] == "Le rafraîchissement s'est arrêté avant la fin."
    assert "Interrompu" in results["outcome_cancelled"]["lines"][0]
    assert "renomme-la" in results["outcome_blocked"]["lines"][0]
    assert "n'a pas pu être mise à jour" in results["outcome_playlist_failed"]["lines"][0]
    assert results["meta"] == [
        "28 titres · rafraîchie il y a 3 j",
        "1 titre",
        "pas encore créée",
        "5 titres · rafraîchie il y a 2 h",  # home "last_run_at" (discovery.json)
    ]


def test_widget_discovery_card(widget_results: dict) -> None:
    results = widget_results
    assert "Découverte" in results["card_idle"] and "Rafraîchir" in results["card_idle"]
    assert results["card_idle_play"] is True
    assert "Créer" in results["card_new"] and "pas encore créée" in results["card_new"]
    assert results["card_new_play"] is False
    assert "Ajout des nouveaux titres 2/8" in results["card_running"]
    assert "Queen — Bohemian Rhapsody" in results["card_running"]
    assert results["card_running_cancel"] is True
    assert results["card_locked_cancel"] is False
    assert "Ferme l'app pour rafraîchir la Découverte." in results["card_blocked"]
    assert "3 ajoutés · 1 retiré · 1 échec" in results["card_outcome"]
    assert "YouTube a refusé le téléchargement" in results["card_outcome"]


def test_widget_panel_commands(widget_results: dict) -> None:
    results = widget_results
    assert results["panel_card"] is True
    calls = results["calls"]
    assert any(call.endswith("discovery-refresh --detach 2>/dev/null") for call in calls)
    # By persistent ID: a user playlist may share the name.
    assert any(
        "play-playlist --persistent-id 'ABCDEF0123456789' 2>/dev/null" in call for call in calls
    )
    assert not any("play-playlist -- 'Découverte" in call for call in calls)
    assert results["bad_info"] is None
    assert results["bad_calls"] == []
    assert results["no_import_bar"] is True
    assert results["blocked_home"] is True
    assert "home --recent-limit 5" in results["command"]
    assert results["refresh_disabled_during_import"] is True


def test_cancel_label_explains_apple_music_import() -> None:
    """Cancel during an Apple Music import: the card says what it waits for."""
    source = WIDGET.read_text(encoding="utf-8")
    assert 'status.import_phase === "importing_apple"' in source
    assert "Apple Music termine l'import…" in source
    assert source.count("? cancellingLabel(status)") == 2  # import card + Découverte card
    assert '{cancelling ? "Annulation…"' not in source


def test_widget_retry_sends_retry_flag() -> None:
    """Regression: only "Réessayer" may send the recorded-playlist signal."""
    source = _source()
    retry_fn = source[source.index("async function retryFailed") :]
    retry_fn = retry_fn[: retry_fn.index("\n  }\n")]
    assert "retry: true" in retry_fn and "force: true" in retry_fn
    assert 'if (retry) cmd += " --retry"' in source
    # The plain stack import and the preview import never send it.
    assert source.count("retry: true") == 1


def test_widget_labels_playlist_add_failed() -> None:
    assert 'playlist_add_failed: "Importé, mais pas ajouté à la playlist"' in _source()
