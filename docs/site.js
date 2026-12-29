"use strict";
const DATA = "https://raw.githubusercontent.com/Moueleux/veille-bourse/main/historique/";
const RUNS = "https://api.github.com/repos/Moueleux/veille-bourse/actions/workflows/veille.yml/runs?status=success&per_page=1";
const SYSTEM = "https://raw.githubusercontent.com/Moueleux/veille-bourse/etat/systeme.json";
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
    return {cls: "annule", text: "Annulé : stop touché", label: "Minuteur arrêté à", timer: remaining(Math.max(0, left) || 0)};
  }
  if (r.statut === "trop tard") return {cls: "retard", text: "Trop tard", label: "Limite dépassée dès le départ", timer: "Pas d'entrée"};
  if (now >= end) return {cls: "annule", text: "Terminé", label: "Temps restant", timer: remaining(0)};
  if (r.etat === "trop tard") return {cls: "retard", text: "Trop tard", label: "Temps restant", timer: remaining(end - now)};
  return {cls: "actif", text: "Actif", label: "Temps restant", timer: remaining(end - now)};
}

const tile = (label, value, cls = "") => el("div", `case ${cls}`, el("span", "", label), el("strong", "", value));

const cards = new Map();  // timer -> its update, every second
function liveStatus(r) {
  const badge = el("span"), timer = tile("", "", "grande"), [label, value] = timer.children;
  const update = () => {
    const s = status(r, Date.now());
    badge.className = `badge ${s.cls}`;
    for (const [node, text] of [[badge, s.text], [label, s.label], [value, s.timer]]) if (node.textContent !== text) node.textContent = text;
  };
  update();
  cards.set(timer, update);
  return [badge, timer];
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
  return [button, help];
}

function list(target, items, empty, cls = "liste") {
  $(target).replaceChildren(items.length ? el("ul", cls, ...items) : el("div", "vide", empty));
}

const label = (r) => `[${LABELS[r.etiquette] || r.etiquette}]`;
const MODES = {"essai": "source à l'essai", "étude": "étude hors délai"};
const campaign = (r) => (r.campagne !== "standard" ? ` (${r.campagne})` : "");

const dated = (li, r) => { li.dataset.date = r.date_utc; return li; };  // cible des liens de la page Actualité

function analysis(r) {
  return dated(el("li", "",
    el("div", "haut", el("span", "titre", source(r)), el("span", "doux", when(r.date_utc))),
    el("p", "doux", `${MODES[r.mode] ? `${MODES[r.mode]} · ` : ""}${label(r)}${campaign(r)}`)), r);
}

// Analyses sans signal : 12 au départ, 12 de plus à chaque clic. Une actualisation garde ce qui est déjà ouvert.
const STEP = 12;
let without = [], visible = STEP;
function showWithout() {
  const part = without.slice(0, visible);
  if (changed("sans", JSON.stringify(part))) list("sans", part.map(analysis), "Aucune analyse pour l'instant.", "colonnes");
  $("sans-suite").hidden = without.length <= STEP;
  $("voir-plus").hidden = part.length >= without.length;
  $("sans-compte").textContent = `${part.length} affichées sur ${without.length}`;
}
// Depuis la page Actualité : ouvre la liste jusqu'à l'analyse demandée et l'entoure.
let wanted = "";
function showAnalysis(date) {
  wanted = date;
  const at = without.findIndex((r) => r.date_utc === date);
  if (at >= visible) { visible = Math.ceil((at + 1) / STEP) * STEP; showWithout(); }
  const li = [...document.querySelectorAll("#signaux li,#sans li")].find((n) => n.dataset.date === date);
  if (!li) return;  // pas encore chargée : nouvel essai après la lecture des données
  wanted = "";
  document.querySelector(".visee")?.classList.remove("visee");
  li.classList.add("visee");
  li.scrollIntoView({block: "center"});
}
$("voir-plus").addEventListener("click", () => {
  const before = visible;
  visible += STEP;
  showWithout();
  const first = $("sans").querySelectorAll("li")[before];  // le clavier continue sur la première analyse ajoutée
  if (first) { first.tabIndex = -1; first.focus({preventScroll: true}); }
});

function card(r) {
  const known = NAMES[r.actif], up = r.direction === "hausse";
  const [badge, timer] = liveStatus(r);
  const name = el("h3", "", known || r.nom || r.actif);
  if (!known && r.nom) name.append(" ", el("span", "symbole", r.actif));
  const li = el("li", "carte",
    el("div", "tete", el("div", "", name, el("p", `sens ${r.direction}`, `${up ? "↑" : "↓"} En ${r.direction}`)), badge),
    el("div", "mesures", timer,
      tile("Durée visée", `${r.horizon_jours} jour${r.horizon_jours > 1 ? "s" : ""}`),
      tile("Accord IA", r.vote || "–"),
      tile("Volatilité", r.volatilite ? `${r.volatilite}/10` : "–")),
    el("div", "graphes", priceChart(r), forecast(r)));
  if (r.explication) li.append(el("p", "", r.explication));
  if (r.risque) li.append(el("p", "", el("strong", "", "Risque : "), r.risque));
  li.append(el("p", "doux", `${when(r.date_utc)} · ${label(r)} `, source(r), campaign(r)));
  if (r.statut === "signal") li.append(el("div", "pied", ...copyButton(r)));
  return dated(li, r);
}

function stats(all) {
  const rows = all.filter((r) => !r.mode), apart = all.length - rows.length;
  const note = apart ? [el("p", "doux", `À part : ${apart} analyse${apart > 1 ? "s" : ""} à l'essai ou hors délai, sans signal possible.`)] : [];
  if (!rows.length) return $("stats").replaceChildren(el("div", "vide", "Aucune analyse à temps pour l'instant."), ...note);
  const groups = new Map();
  for (const r of rows) {
    const key = LABELS[r.etiquette] || r.etiquette;
    const g = groups.get(key) || {"signal": 0, "trop tard": 0, "aucun signal": 0};
    g[r.statut] = (g[r.statut] || 0) + 1;
    groups.set(key, g);
  }
  const table = el("table", "", el("tr", "", ...["Étiquette", "Signaux", "Trop tard", "Sans signal"].map((t) => el("th", "", t))));
  for (const [key, g] of groups) table.append(el("tr", "", ...[key, g["signal"], g["trop tard"], g["aucun signal"]].map((t) => el("td", "", String(t)))));
  $("stats").replaceChildren(el("div", "cadre", table), ...note);
}

// Good answers / checks. Below 10 checks a percentage would mean nothing: the count is shown alone.
function success(d) {
  const steps = [["1h", "1 h"], ["1j", "1 jour"], ["3j", "3 jours"]];
  const cell = ([good, n]) => (!n ? "–" : n < 10 ? `${good} sur ${n}` : `${Math.round(100 * good / n)} % (${good}/${n})`);
  const table = (title, rows) => el("div", "cadre", el("table", "",
    el("tr", "", ...[title, ...steps.map((s) => s[1])].map((t) => el("th", "", t))),
    ...rows.map((r) => el("tr", "", ...[r.nom, ...steps.map((s) => cell(r[s[0]]))].map((t) => el("td", "", t))))));
  $("reussite").replaceChildren(table("Avis commun (2 IA ou plus)", d.accord), table("Chaque IA seule", d.ia),
    el("p", "doux", `Nombre de fois où le cours est allé dans le sens annoncé. Le même pari (même actif, même sens) refait en moins de 3 heures compte une seule fois. Un tirage au hasard donne environ 50 %. Pourcentage affiché à partir de 10 vérifications.${d.en_attente ? ` En attente : ${d.en_attente}.` : ""}`));
}

// ---- État du système ----
function svg(tag, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}

// Half-circle gauge. Without a known limit there is no needle: its position would be invented.
function gauge(c) {
  const known = Number(c.limite) > 0, share = known ? Math.min(1, c.utilise / c.limite) : 0;
  const pic = svg("svg", {viewBox: "0 0 120 68", role: "img", "aria-label": known ? `${Math.round(share * 100)} % utilisés` : "Limite inconnue"});
  const arc = (from, to, color, extra = {}) => {
    const at = (p) => `${60 - 50 * Math.cos(Math.PI * p)} ${60 - 50 * Math.sin(Math.PI * p)}`;
    pic.append(svg("path", {d: `M${at(from)}A50 50 0 0 1 ${at(to)}`, fill: "none", stroke: `var(--${color})`, "stroke-width": 9, ...extra}));
  };
  if (known) {
    arc(0, .69, "hausse"); arc(.71, .89, "attente"); arc(.91, 1, "baisse");
    pic.append(svg("line", {x1: 60, y1: 60, x2: 60, y2: 20, stroke: "var(--texte)", "stroke-width": 3, "stroke-linecap": "round", transform: `rotate(${180 * share - 90} 60 60)`}),
      svg("circle", {cx: 60, cy: 60, r: 5, fill: "var(--texte)"}));
  } else arc(0, 1, "doux", {"stroke-dasharray": "5 5", opacity: .6});
  return el("div", "case compteur", el("b", "", c.nom), pic,
    el("strong", "", String(c.utilise), el("small", "", ` / ${known ? c.limite : "inconnue"}`)), el("p", "doux", c.note));
}

const WORDS = {vert: "Vert", jaune: "Jaune", rouge: "Rouge", "": "Inconnu"};
function light(color, name, text) {
  const dot = el("i", `voyant ${color}`);
  dot.setAttribute("role", "img");
  dot.setAttribute("aria-label", WORDS[color]);
  return el("li", "", dot, el("div", "", el("b", "", name), el("span", "doux", text)));
}

const clock = (d) => new Date(d).toLocaleTimeString("fr-FR", {hour: "2-digit", minute: "2-digit"});
const minutes = (from, to) => (new Date(to) - new Date(from)) / 60000;

const span = (min) => (min < 60 ? `${Math.round(min)} min` : `${Math.floor(min / 60)} h ${String(Math.round(min % 60)).padStart(2, "0")}`);
function right(d) {
  if (!d) return "";
  const delay = d.mediane === null ? "retard pas encore mesuré" : `retard médian ${span(d.mediane)} (${d.mesures} mesure${d.mesures > 1 ? "s" : ""})`;
  return `. ${{autorisée: "Signaux autorisés", essai: "À l'essai, sans signal", lente: "Trop lente, sans signal", retirée: "Retirée des signaux"}[d.etat]}, ${delay}`;
}

function sourceLight(s, report, stale) {
  if (s.inactive) return light("", s.nom, "pas encore branchée");
  if (!s.verif_utc) return light("jaune", s.nom, "pas encore vérifiée");
  if (!s.ok) {
    const recent = s.succes_utc && minutes(s.succes_utc, report) <= 60;
    return light(recent ? "jaune" : "rouge", s.nom, s.succes_utc ? `en échec, dernière réponse : ${when(s.succes_utc)}` : "en échec, aucune réponse");
  }
  const old = stale || minutes(s.verif_utc, report) > 65;
  return light(old ? "jaune" : "vert", s.nom, (old ? `à revérifier, vue le ${when(s.verif_utc)}` : `répond à ${clock(s.verif_utc)}`) + right(s.retard));
}

function runLight(last) {
  if (!last) return light("", "Dernier passage GitHub", "information indisponible");
  const age = minutes(last, Date.now());
  return light(age <= 15 ? "vert" : age <= 65 ? "jaune" : "rouge", "Dernier passage GitHub", `réussi : ${when(last)}`);
}

function tokenLight(day) {
  const name = "Clé GitHub de cron-job.org";
  if (!day) return light("", name, "expiration inconnue");
  const today = new Date(), end = new Date(`${day}T00:00:00`);
  const left = Math.round((end - new Date(today.getFullYear(), today.getMonth(), today.getDate())) / 86400000);
  const date = end.toLocaleDateString("fr-FR", {day: "numeric", month: "long", year: "numeric"});
  return light(left > 30 ? "vert" : left > 7 ? "jaune" : "rouge", name,
    left > 0 ? `${left} jour${left > 1 ? "s" : ""} restant${left > 1 ? "s" : ""}, expire le ${date}` : `expirée le ${date}`);
}

function system(s, last) {
  const stale = minutes(s.releve_utc, Date.now()) > 65, m = s.mois, d = m.detail;
  const lights = (title, items) => el("div", "", el("h3", "", title), el("ul", "voyants", ...items));
  const of = (kind) => s.sources.filter((x) => x.genre === kind).map((x) => sourceLight(x, s.releve_utc, stale));
  const month = new Date(`${m.mois}-15T12:00:00`).toLocaleDateString("fr-FR", {month: "long", year: "numeric"});
  $("systeme").replaceChildren(el("div", "bloc",
    el("div", "", el("h3", "", "Appels du jour : utilisés / limite gratuite"),
      el("p", "doux", `Relevé : ${when(s.releve_utc)}. Remise à zéro vers 9 h, heure de Paris.`),
      el("div", "quatre", ...s.compteurs.map(gauge))),
    lights("Fonctionnement", [runLight(last), tokenLight(s.jeton_expire)]),
    lights("Sources d'annonces", of("annonces")),
    lights("Source de cours", of("cours")),
    el("div", "", el("h3", "", `Bilan de ${month}`),
      el("div", "quatre", tile("Annonces lues", String(m.annonces)), tile("Analyses", String(m.analyses)),
        tile("Signaux", String(m.signaux)), tile("Signaux annulés", String(m.annules))),
      el("p", "doux", `Hors tests${m.depuis_utc ? `, depuis le ${new Date(m.depuis_utc).toLocaleDateString("fr-FR", {day: "numeric", month: "long"})}` : ""}. Annonces : ${d.calendrier} du calendrier, ${d.banques} de la Fed et de la BCE, ${d.imprevues} imprévues retenues par le filtre.${m.a_part ? ` Analyses à l'essai ou hors délai : ${m.a_part}.` : ""}`))));
}

async function get(url) {
  const resp = await fetch(url, {cache: "no-cache"});
  if (!resp.ok) throw new Error(resp.status);
  return resp;
}

const shown = {};  // same data: keep the cards, otherwise every refresh would reload the TradingView charts
const changed = (id, text) => shown[id] !== text && ((shown[id] = text), true);

async function refresh() {
  const runs = get(RUNS).then((r) => r.json());
  let real = false;  // a real signal exists: the TEST section disappears
  const history = get(DATA + "signaux.csv").then((r) => r.text());
  await Promise.all([
    history.then((text) => {
      const rows = parseCsv(text).reverse(), signals = rows.filter((r) => r.statut !== "aucun signal").slice(0, 30);
      if (changed("signaux", JSON.stringify(signals))) list("signaux", signals.map(card), "Aucun signal pour l'instant.", "cartes");
      without = rows.filter((r) => r.statut === "aucun signal");
      showWithout();
      stats(rows);
      if (wanted) showAnalysis(wanted);
    }).catch(() => { for (const id of ["signaux", "sans", "stats"]) if (!$(id).children.length) list(id, [], "Données indisponibles, nouvel essai dans 5 minutes."); }),
    get(DATA + "reussite.json").then((r) => r.json()).then(success)
      .catch(() => { if (!$("reussite").children.length) list("reussite", [], "Aucune vérification pour l'instant."); }),
    history.then((text) => { real = parseCsv(text).some((r) => r.statut === "signal"); }, () => {}).then(() => {
      if (real) throw new Error("tests over");
      return get(DATA + "test.csv");
    }).then((r) => r.text()).then((text) => {
      if (!changed("test", text)) return;
      const rows = parseCsv(text).filter((r) => r.campagne === "TEST");
      list("test", rows.map(card), "", "cartes");
      $("zone-test").hidden = !rows.length;
    }).catch((e) => { if (real || e.message === "404") { $("zone-test").hidden = true; $("test").replaceChildren(); shown.test = ""; } }),
    get(DATA + "prochaines.json").then((r) => r.json()).then((rows) => {
      const next = rows.filter((r) => new Date(r.date_utc) > Date.now()).slice(0, 12);
      list("prochaines", next.map((r) => el("li", "",
        el("div", "haut", el("span", "titre", r.annonce), el("span", "doux", when(r.date_utc))),
        el("p", "doux", `${r.devise || ""} · impact ${r.importance === "high" ? "fort" : "moyen"} · [${LABELS[r.etiquette] || r.etiquette}]`))),
        "Aucune annonce avec prévision dans les prochains jours.");
    }).catch(() => { if (!$("prochaines").children.length) list("prochaines", [], "Données indisponibles, nouvel essai dans 5 minutes."); }),
    Promise.all([get(SYSTEM).then((r) => r.json()), runs.then((d) => d.workflow_runs[0].updated_at).catch(() => null)])
      .then(([s, last]) => system(s, last))
      .catch(() => { if (!$("systeme").children.length) list("systeme", [], "Données indisponibles, nouvel essai dans 5 minutes."); }),
    runs.then((d) => {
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
