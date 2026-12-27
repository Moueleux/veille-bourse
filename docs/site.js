"use strict";
const DATA = "https://raw.githubusercontent.com/Moueleux/veille-bourse/main/historique/";
const RUNS = "https://api.github.com/repos/Moueleux/veille-bourse/actions/workflows/veille.yml/runs?status=success&per_page=1";
const NAMES = {"BTC-USD": "Bitcoin", "ETH-USD": "Ether", "GC=F": "Or"};
const LABELS = {"sans_chiffre": "discours ou communiqué", "non vérifié": "prévision à vérifier"};
const $ = (id) => document.getElementById(id);
const when = (d) => new Date(d).toLocaleString("fr-FR", {weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"});

// Everything is written as text, never as HTML: names come from outside sources.
function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...children);
  return node;
}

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
  return (body || []).map((r) => Object.fromEntries(head.map((h, i) => [h, r[i] || ""])));
}

function source(r) {
  if (!/^https?:\/\//.test(r.lien)) return r.annonce;
  const a = el("a", "", r.annonce);
  a.href = r.lien;
  a.rel = "noopener noreferrer";
  a.target = "_blank";
  return a;
}

function remaining(ms) {
  const s = Math.floor(ms / 1000), d = Math.floor(s / 86400), pad = (n) => String(n).padStart(2, "0");
  const h = pad(Math.floor((s % 86400) / 3600)), m = pad(Math.floor((s % 3600) / 60));
  return d ? `${d} j ${h} h ${m}` : `${h}:${m}:${pad(s % 60)}`;
}

// Même règle dans le widget du Mac (widget-mac/veille-bourse.jsx).
function status(r, now) {
  const end = new Date(r.date_utc).getTime() + Number(r.horizon_jours || 0) * 86400000;
  if (r.etat === "annulé") {
    const left = end - new Date(r.etat_utc).getTime();
    return {cls: "annule", text: "Annulé : stop touché", timer: left > 0 ? `minuteur arrêté à ${remaining(left)}` : "minuteur arrêté"};
  }
  if (r.statut === "trop tard") return {cls: "retard", text: "Trop tard", timer: ""};
  if (now >= end) return {cls: "annule", text: "Terminé", timer: ""};
  if (r.etat === "trop tard") return {cls: "retard", text: "Trop tard", timer: remaining(end - now)};
  return {cls: "actif", text: "Actif", timer: remaining(end - now)};
}

const cards = new Map();  // card -> its update, every second
function statusLine(r) {
  const badge = el("span"), timer = el("span", "doux chiffres"), line = el("div", "statut", badge, timer);
  const update = () => {
    const s = status(r, Date.now());
    badge.className = `badge ${s.cls}`;
    if (badge.textContent !== s.text) badge.textContent = s.text;
    timer.textContent = s.timer;
  };
  update();
  cards.set(line, update);
  return line;
}

function copyButton(r) {
  const button = el("button", "copier", "Copier le Pine Script");
  const help = el("p", "doux", "À coller dans l'éditeur Pine de TradingView, sur le graphique de cet actif (1 ou 5 minutes).");
  button.type = "button";
  button.addEventListener("click", async () => {
    const script = pineScript(r);
    try {
      await navigator.clipboard.writeText(script);
      button.textContent = "Copié";
      setTimeout(() => { button.textContent = "Copier le Pine Script"; }, 2500);
    } catch (e) {  // clipboard refused by the browser: show the text, already selected
      const area = el("textarea", "script", script);
      area.readOnly = true;
      help.replaceWith(area);
      area.select();
    }
  });
  return el("div", "", button, help);
}

function list(target, items, empty) {
  $(target).replaceChildren(items.length ? el("ul", "liste", ...items) : el("div", "vide", empty));
}

function analysis(r) {
  const li = el("li");
  let title = source(r), cls = "titre";
  if (r.statut !== "aucun signal") {
    const days = `${r.horizon_jours} jour${r.horizon_jours > 1 ? "s" : ""}`;
    title = `${NAMES[r.actif] || r.nom || r.actif} en ${r.direction}, sur ${days}`;
    cls += ` ${r.direction}`;
  }
  li.append(el("div", "haut", el("span", cls, title), el("span", "doux", when(r.date_utc))));
  if (r.statut !== "aucun signal") li.append(statusLine(r));
  const detail = el("p", "doux", `[${LABELS[r.etiquette] || r.etiquette}] `);
  if (r.statut !== "aucun signal") detail.append(source(r), r.volatilite ? ` · volatilité ${r.volatilite}/10` : "", r.vote ? ` · accord de ${r.vote} IA` : "");
  if (r.campagne !== "standard") detail.append(` (${r.campagne})`);
  if (r.explication) li.append(el("p", "", r.explication));
  if (r.risque) li.append(el("p", "", el("strong", "", "Risque : "), r.risque));
  li.append(detail);
  if (r.statut === "signal") li.append(copyButton(r));
  return li;
}

function stats(rows) {
  if (!rows.length) return $("stats").replaceChildren(el("div", "vide", "Les statistiques apparaîtront après la première analyse."));
  const groups = new Map();
  for (const r of rows) {
    const key = LABELS[r.etiquette] || r.etiquette;
    const g = groups.get(key) || {"signal": 0, "trop tard": 0, "aucun signal": 0};
    g[r.statut] = (g[r.statut] || 0) + 1;
    groups.set(key, g);
  }
  const table = el("table", "", el("tr", "", ...["Étiquette", "Signaux", "Trop tard", "Sans signal"].map((t) => el("th", "", t))));
  for (const [key, g] of groups) table.append(el("tr", "", ...[key, g["signal"], g["trop tard"], g["aucun signal"]].map((t) => el("td", "", String(t)))));
  $("stats").replaceChildren(el("div", "cadre", table), el("p", "doux", "Le résultat des signaux (gagnant ou perdant) n'est pas encore mesuré."));
}

async function get(url) {
  const resp = await fetch(url, {cache: "no-cache"});
  if (!resp.ok) throw new Error(resp.status);
  return resp;
}

async function refresh() {
  await Promise.all([
    get(DATA + "signaux.csv").then((r) => r.text()).then((text) => {
      const rows = parseCsv(text).reverse();
      list("signaux", rows.filter((r) => r.statut !== "aucun signal").slice(0, 30).map(analysis), "Aucun signal pour l'instant.");
      list("sans", rows.filter((r) => r.statut === "aucun signal").slice(0, 15).map(analysis), "Aucune analyse pour l'instant.");
      stats(rows);
    }).catch(() => { for (const id of ["signaux", "sans", "stats"]) if (!$(id).children.length) list(id, [], "Données indisponibles, nouvel essai dans 5 minutes."); }),
    get(DATA + "test.csv").then((r) => r.text()).then((text) => {
      const rows = parseCsv(text).filter((r) => r.campagne === "TEST");
      list("test", rows.map(analysis), "");
      $("zone-test").hidden = !rows.length;
    }).catch(() => {}),
    get(DATA + "prochaines.json").then((r) => r.json()).then((rows) => {
      const next = rows.filter((r) => new Date(r.date_utc) > Date.now()).slice(0, 12);
      list("prochaines", next.map((r) => el("li", "",
        el("div", "haut", el("span", "titre", r.annonce), el("span", "doux", when(r.date_utc))),
        el("p", "doux", `${r.devise || ""} · impact ${r.importance === "high" ? "fort" : "moyen"} · [${LABELS[r.etiquette] || r.etiquette}]`))),
        "Aucune annonce avec prévision dans les prochains jours.");
    }).catch(() => { if (!$("prochaines").children.length) list("prochaines", [], "Données indisponibles, nouvel essai dans 5 minutes."); }),
    get(RUNS).then((r) => r.json()).then((d) => {
      const last = d.workflow_runs[0].updated_at, late = Date.now() - new Date(last) > 65 * 60000;
      $("point").className = late ? "retard" : "ok";
      $("passage").textContent = `Dernier passage réussi : ${when(last)}${late ? " (en retard)" : ""}`;
    }).catch(() => { $("passage").textContent = "Dernier passage : information indisponible."; }),
  ]);
}

refresh();
setInterval(() => { for (const [line, update] of cards) line.isConnected ? update() : cards.delete(line); }, 1000);
setInterval(() => { if (!document.hidden) refresh(); }, 5 * 60000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
