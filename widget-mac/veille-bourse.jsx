// Widget de bureau pour Übersicht. Il lit seulement les données déjà publiées par GitHub.
import { run } from "uebersicht";

const SITE = "https://moueleux.github.io/veille-bourse/";
const DATA = "https://raw.githubusercontent.com/Moueleux/veille-bourse/main/historique/";
const RUNS = "https://api.github.com/repos/Moueleux/veille-bourse/actions/workflows/veille.yml/runs?status=success&per_page=1";
const CUT = "=====";
const NAMES = { "BTC-USD": "Bitcoin", "ETH-USD": "Ether", "GC=F": "Or" };
const SHOWN = 3;

export const refreshFrequency = 5 * 60 * 1000;
export const command = [DATA + "signaux.csv", DATA + "prochaines.json", RUNS]
  .map((url) => `curl -fsSL --max-time 15 '${url}'`)
  .join(` ; echo; echo '${CUT}'; `) + " ; true";

export const initialState = { signals: null, upcoming: null, lastRun: null, offline: false, now: Date.now() };

// One clock tick per second for the countdowns; the network is only used every 5 minutes.
export const init = (dispatch) => setInterval(() => dispatch({ type: "TICK" }), 1000);

function parseCsv(text) {
  const rows = [[""]];
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i], row = rows[rows.length - 1];
    if (quoted) {
      if (c !== '"') row[row.length - 1] += c;
      else if (text[i + 1] === '"') { row[row.length - 1] += c; i++; }
      else quoted = false;
    } else if (c === '"') quoted = true;
    else if (c === ",") row.push("");
    else if (c === "\n") rows.push([""]);
    else if (c !== "\r") row[row.length - 1] += c;
  }
  const [head, ...body] = rows.filter((r) => r.length > 1);
  return body.map((r) => Object.fromEntries(head.map((h, i) => [h, r[i] || ""])));
}

const attempt = (fn) => { try { return fn(); } catch (e) { return null; } };

export const updateState = (event, previous) => {
  if (event.type === "TICK") return { ...previous, now: Date.now() };
  const [csv = "", json = "", runs = ""] = (event.output || "").split(CUT);
  const signals = csv.trim().startsWith("date_utc")
    ? parseCsv(csv).filter((r) => r.statut !== "aucun signal").reverse().slice(0, SHOWN) : null;
  const upcoming = attempt(() => JSON.parse(json));
  const lastRun = attempt(() => JSON.parse(runs).workflow_runs[0].updated_at);
  // Without network, keep what was known and say so.
  return {
    signals: signals || previous.signals,
    upcoming: upcoming || previous.upcoming,
    lastRun: lastRun || previous.lastRun,
    offline: !signals || !upcoming || !lastRun,
    now: Date.now(),
  };
};

const pad = (n) => String(n).padStart(2, "0");
const clock = (d) => new Date(d).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
const day = (d) => new Date(d).toLocaleDateString("fr-FR", { weekday: "short", day: "numeric", month: "short" });

function remaining(ms) {
  const s = Math.floor(ms / 1000), d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return d ? `${d} j ${pad(h)} h ${pad(m)}` : `${pad(h)}:${pad(m)}:${pad(s % 60)}`;
}

// Même règle sur le site (docs/site.js).
function status(r, now) {
  const end = new Date(r.date_utc).getTime() + Number(r.horizon_jours || 0) * 86400000;
  if (r.etat === "annulé") {
    const left = end - new Date(r.etat_utc).getTime();
    return { cls: "inactif", text: "Annulé : stop touché", timer: left > 0 ? `arrêté à ${remaining(left)}` : "arrêté" };
  }
  if (r.statut === "trop tard") return { cls: "tard", text: "trop tard", timer: "" };
  if (now >= end) return { cls: "inactif", text: "inactif", timer: "terminé" };
  if (r.etat === "trop tard") return { cls: "tard", text: "trop tard", timer: remaining(end - now) };
  return { cls: "actif", text: "actif", timer: remaining(end - now) };
}

function Signal({ r, now }) {
  const s = status(r, now);
  return (
    <div className="signal">
      <div className="ligne">
        <strong>{NAMES[r.actif] || r.nom || r.actif} {r.direction === "hausse" ? "↑" : "↓"} {r.direction}</strong>
        <span className={s.cls}>{s.text}</span>
      </div>
      <div className="ligne doux">
        <span>Volatilité {r.volatilite || "?"}/10{r.vote ? ` · ${r.vote} IA` : ""}</span>
        <span className="chiffres">{s.timer}</span>
      </div>
      {r.explication && <div className="texte">{r.explication}</div>}
      {r.risque && <div className="texte"><b>Risque :</b> {r.risque}</div>}
    </div>
  );
}

export const render = ({ signals, upcoming, lastRun, offline, now }) => {
  const next = (upcoming || []).find((e) => new Date(e.date_utc).getTime() > now);
  const stale = lastRun && now - new Date(lastRun).getTime() > 65 * 60000;
  return (
    <div className="carte" title="Ouvrir le site Veille bourse" onClick={() => run(`open '${SITE}'`)}>
      <div className="ligne entete">
        <strong>Veille bourse</strong>
        <span className={stale ? "attente" : "doux"}>{lastRun ? `Passage ${clock(lastRun)}${stale ? " (en retard)" : ""}` : "Passage inconnu"}</span>
      </div>
      {signals && signals.length ? signals.map((r, i) => <Signal key={i} r={r} now={now} />)
        : <div className="signal doux">{signals ? "Aucun signal pour l'instant" : "Chargement des signaux…"}</div>}
      <div className="signal">
        <div className="doux">Prochaine annonce</div>
        {next ? <div><div>{next.annonce}</div><div className="doux">{day(next.date_utc)} à {clock(next.date_utc)}</div></div>
          : <div>{upcoming ? "Aucune prévue" : "Inconnue"}</div>}
      </div>
      {offline && signals && <div className="signal attente">Mise à jour incomplète, nouvel essai dans 5 min</div>}
    </div>
  );
};

export const className = `
  top: 28px; left: 28px; width: 290px;
  font: 13px/1.45 -apple-system, sans-serif; color: #eef4f1;
  .carte { background: rgba(16, 24, 21, .88); border: 1px solid rgba(255, 255, 255, .12); border-radius: 14px; padding: 12px 16px; cursor: pointer; user-select: none; }
  .carte:hover { border-color: rgba(255, 255, 255, .35); }
  .ligne { display: flex; justify-content: space-between; gap: 10px; }
  .entete { padding-bottom: 9px; }
  .signal { border-top: 1px solid rgba(255, 255, 255, .12); padding: 8px 0; }
  .signal:last-child { padding-bottom: 0; }
  .doux { color: #a9b8b1; font-size: 12px; }
  .texte { font-size: 12px; margin-top: 3px; display: -webkit-box; -webkit-line-clamp: 5; -webkit-box-orient: vertical; overflow: hidden; }
  .ligne > span { white-space: nowrap; }
  .chiffres { font-variant-numeric: tabular-nums; }
  .actif { color: #4fd896; font-weight: 600; }
  .inactif { color: #ff8478; font-weight: 600; }
  .tard { color: #e8b95a; font-weight: 600; }
  .attente { color: #e8b95a; font-size: 12px; }
`;
