import * as w from "./widget.jsx"

const results = {}
const check = (name, value) => { results[name] = value }

function text(node) {
  if (node === null || node === undefined || node === false || node === true) return ""
  if (typeof node === "string" || typeof node === "number") return String(node)
  if (Array.isArray(node)) return node.map(text).join("")
  if (typeof node.type === "function") return text(node.type({...node.props, children: node.children}))
  return text(node.children)
}

function find(node, predicate) {
  if (!node || typeof node !== "object") return null
  if (Array.isArray(node)) {
    for (const child of node) { const hit = find(child, predicate); if (hit) return hit }
    return null
  }
  if (predicate(node)) return node
  return find(node.children, predicate)
}

const NOW = Date.parse("2026-12-25T12:00:00Z")
const ago = (ms) => new Date(NOW - ms).toISOString()

check("pid_ok", w.isPlaylistId("ABCDEF0123456789"))
check("pid_lower", w.isPlaylistId("abcdef0123456789"))
check("pid_short", w.isPlaylistId("ABC"))
check("pid_inject", w.isPlaylistId("ABCDEF0123456789'; rm -rf ~"))
check("plural", [w.plural(0, "titre", "titres"), w.plural(1, "titre", "titres"), w.plural(28, "titre", "titres")])
check("age", [w.relativeAge(ago(10e3), NOW), w.relativeAge(ago(5 * 60e3), NOW),
  w.relativeAge(ago(3 * 3600e3), NOW), w.relativeAge(ago(3 * 86400e3), NOW),
  w.relativeAge("", NOW), w.relativeAge("garbage", NOW), w.relativeAge(ago(-60e3), NOW)])
check("active", [w.isActive({status: "running"}), w.isActive({status: "starting"}),
  w.isActive({status: "done"}), w.isActive(null)])
check("phase", [w.discoveryPhaseLabel({status: "starting", phase: "import"}),
  w.discoveryPhaseLabel({status: "running", phase: "import"}),
  w.discoveryPhaseLabel({status: "running", phase: "???"})])
check("blocked", [w.blockedLines("ui_running", "discovery"), w.blockedLines("widget_busy", "discovery"),
  w.blockedLines("ui_running", "import"), w.blockedLines("whatever", "discovery")])
check("reasons", [w.importReasonLabel({detail: "deezer_unavailable"}),
  w.importReasonLabel({reason: "skipped_deezer_unavailable"})])
check("summary_line", [w.discoverySummaryLine({imported: 7, removed: 5, adopted: 1}, 2),
  w.discoverySummaryLine({}, 0)])

const own = "run123"
const done = {status: "done", kind: "discovery", run_id: own, finished_at: ago(60e3),
  summary: {imported: 3, removed: 1, adopted: 0, playlist_count: 30, warnings: ["favorites_unavailable"]},
  failed: [{title: "T", artist: "A", detail: "youtube_blocked"}]}
check("outcome_done", w.discoveryOutcome(done, own, NOW))
check("outcome_other_kind", w.discoveryOutcome({...done, kind: "import"}, own, NOW))
check("outcome_old_foreign", w.discoveryOutcome({...done, run_id: "x", finished_at: ago(2 * 3600e3)}, own, NOW))
check("outcome_old_own", w.discoveryOutcome({...done, finished_at: ago(2 * 3600e3)}, own, NOW) !== null)
check("outcome_running", w.discoveryOutcome({...done, status: "running"}, own, NOW))
check("outcome_error", w.discoveryOutcome({status: "error", kind: "discovery", run_id: own, error: "Trace: secret"}, own, NOW))
check("outcome_crashed", w.discoveryOutcome({status: "crashed", kind: "discovery", run_id: own, started_at: ago(1e3)}, own, NOW))
check("outcome_cancelled", w.discoveryOutcome({status: "cancelled", kind: "discovery", run_id: own, finished_at: ago(1e3), summary: {cancelled: true, imported: 1}}, own, NOW))
check("outcome_blocked", w.discoveryOutcome({status: "done", kind: "discovery", run_id: own, finished_at: ago(1e3), summary: {blocked_reason: "name_collision"}}, own, NOW))
check("outcome_playlist_failed", w.discoveryOutcome({status: "done", kind: "discovery", run_id: own, finished_at: ago(1e3), summary: {imported: 1, playlist_count: null}}, own, NOW))
check("meta", [w.discoveryMeta({track_count: 28}, {status: "done", kind: "discovery", finished_at: ago(3 * 86400e3 + 1)}, NOW),
  w.discoveryMeta({track_count: 1}, null, NOW), w.discoveryMeta(null, null, NOW),
  w.discoveryMeta({track_count: 5, last_run_at: ago(2 * 3600e3 + 1)}, null, NOW)])

// Card rendering
const info = {name: "Découverte", persistent_id: "ABCDEF0123456789", track_count: 28}
const idle = w.DiscoveryCard({info, status: null, outcome: null, blocked: null, launchError: "", launching: false, cancelling: false})
check("card_idle", text(idle))
check("card_idle_play", !!find(idle, (n) => n.props && n.props.title === "Lire dans Apple Music"))
const noInfo = w.DiscoveryCard({info: null, status: null, outcome: null, blocked: null, launchError: "", launching: false, cancelling: false})
check("card_new", text(noInfo))
check("card_new_play", !!find(noInfo, (n) => n.props && n.props.title === "Lire dans Apple Music"))
const running = w.DiscoveryCard({info, status: {status: "running", kind: "discovery", phase: "import", current: 2, total: 8, current_title: "Queen — Bohemian Rhapsody", cancellable: true}, outcome: null, blocked: null, launchError: "", launching: false, cancelling: false})
check("card_running", text(running))
check("card_running_cancel", !!find(running, (n) => n.props && n.props.className && String(n.props.className).includes("icancel")))
const locked = w.DiscoveryCard({info, status: {status: "running", kind: "discovery", phase: "playlist", cancellable: false}, outcome: null, blocked: null, launchError: "", launching: false, cancelling: false})
check("card_locked_cancel", !!find(locked, (n) => n.props && n.props.className && String(n.props.className).includes("icancel")))
const blockedCard = w.DiscoveryCard({info, status: {status: "blocked", kind: "discovery"}, outcome: null, blocked: w.blockedLines("ui_running", "discovery"), launchError: "", launching: false, cancelling: false})
check("card_blocked", text(blockedCard))
const outcomeCard = w.DiscoveryCard({info, status: done, outcome: w.discoveryOutcome(done, own, NOW), blocked: null, launchError: "", launching: false, cancelling: false})
check("card_outcome", text(outcomeCard))

// Panel: card on home, refresh launch keeps the command fixed, play escapes the name.
const home = {recent: [], playlists: [], discovery: {name: "Découverte d'été", persistent_id: "ABCDEF0123456789", track_count: 28}}
const panel = w.MusicPanel({statusBlock: "{}", homeBlock: JSON.stringify(home)})
const card = find(panel, (n) => n.type === w.DiscoveryCard)
check("panel_card", !!card)
globalThis.__runReply = JSON.stringify({status: "started", run_id: "abc", kind: "discovery"})
await card.props.onRefresh()
card.props.onPlay()
check("calls", [...w.__calls])

const badHome = {recent: [], playlists: [], discovery: {name: "x", persistent_id: "nope; rm -rf ~", track_count: 1}}
w.__calls.length = 0
const badPanel = w.MusicPanel({statusBlock: "{}", homeBlock: JSON.stringify(badHome)})
const badCard = find(badPanel, (n) => n.type === w.DiscoveryCard)
check("bad_info", badCard.props.info)
badCard.props.onPlay()
check("bad_calls", [...w.__calls])

// A running discovery is not shown as an import in the sticky bar.
const discoRunning = {status: "running", kind: "discovery", run_id: "abc", phase: "plan"}
const runningPanel = w.MusicPanel({statusBlock: JSON.stringify(discoRunning), homeBlock: JSON.stringify(home)})
check("no_import_bar", !find(runningPanel, (n) => n.props && n.props.className === "import-sticky"))
// A discovery refusal does not hide the home (card explains it instead).
const blockedPanel = w.MusicPanel({statusBlock: JSON.stringify({status: "blocked", kind: "discovery", reason: "ui_running", at: new Date().toISOString()}), homeBlock: JSON.stringify(home)})
check("blocked_home", text(blockedPanel).includes("Ferme l'app pour rafraîchir la Découverte."))
check("command", w.command)
// While an import runs, "Rafraîchir" is disabled (the lock would refuse it).
const importBusy = w.DiscoveryCard({info, status: {status: "running", kind: "import"},
  outcome: null, blocked: null, launchError: "", launching: false, cancelling: false})
const refreshBtn = find(importBusy, (n) => n.props && String(n.props.className || "").startsWith("dbtn"))
check("refresh_disabled_during_import", String(refreshBtn.props.className).includes("disabled")
  && refreshBtn.props.onClick === undefined)

console.log(JSON.stringify(results))
