"use strict";
// Menu, changement de page, et page « Actualité » (information seulement : titres, sources, heures et liens).
const NEWS = "https://raw.githubusercontent.com/Moueleux/veille-bourse/etat/actualite.json";
const PAGES = {trading: "Trading", actualite: "Actualité"};
const SECTIONS = {tout: "Tout", economie: "Économie", international: "International", france: "France"};
const NEWS_STEP = 18;
let news = null, section = "tout", newsVisible = NEWS_STEP;

// ---- Adresses : #trading, #actualite, #actualite/france, #trading/analyse/<date> ----
function route() {
  const [page, part, date] = decodeURIComponent(location.hash.slice(1)).split("/");
  const current = page in PAGES ? page : "trading", before = document.body.dataset.page;
  document.body.dataset.page = current;
  for (const p in PAGES) {
    $(`page-${p}`).hidden = $(`pied-${p}`).hidden = p !== current;
    $(`menu-${p}`).toggleAttribute("aria-current", false);
  }
  $(`menu-${current}`).setAttribute("aria-current", "page");
  $("etat").hidden = current !== "trading";
  $("etat-actu").hidden = current === "trading";
  document.title = `${PAGES[current]} – Veille bourse`;
  if (current === "actualite") {
    const wanted = part in SECTIONS ? part : "tout";
    if (wanted !== section) newsVisible = NEWS_STEP;
    section = wanted;
    $("menu-actualite").href = section === "tout" ? "#actualite" : `#actualite/${section}`;  // le filtre choisi est retrouvé au retour
    showNews();
  }
  if (part === "analyse" && date) showAnalysis(date);
  else if (before) scrollTo(0, 0);  // autre page ou autre rubrique : on repart du haut
}

function ago(date, dayOnly) {
  if (dayOnly) {
    const days = Math.round((new Date().setHours(12, 0, 0, 0) - new Date(date).setHours(12, 0, 0, 0)) / 86400000);
    return days < 1 ? "aujourd'hui" : days === 1 ? "hier" : `il y a ${days} jours`;
  }
  const min = Math.max(0, Math.round((Date.now() - new Date(date)) / 60000));
  if (min < 60) return min < 2 ? "à l'instant" : `il y a ${min} min`;
  if (min < 48 * 60) return `il y a ${Math.round(min / 60)} h`;
  return `il y a ${Math.round(min / 1440)} jours`;
}

function articleLink(a, cls) {
  const link = el("a", cls, a.titre);
  if (/^https:\/\//.test(a.lien)) link.href = a.lien;
  link.rel = "noopener noreferrer";
  link.target = "_blank";
  if (a.langue) link.lang = "en";
  return link;
}

const day = (d) => new Date(d).toLocaleDateString("fr-FR", {weekday: "short", day: "numeric", month: "short"});
const credit = (a) => [a.source, a.auteur, a.jour ? `${day(a.date_utc)} (heure non indiquée)` : when(a.date_utc), a.langue && "en anglais"].filter(Boolean).join(" · ");

const opened = new Set();  // une actualisation ne referme pas ce qui est ouvert
function newsBox(c) {
  const [first, ...others] = c.articles, time = el("span", "doux age", ago(first.date_utc, first.jour));
  time.dataset.date = first.date_utc;
  if (first.jour) time.dataset.jour = "1";
  const li = el("li", "info",
    el("div", "haut", el("span", "themes", ...c.themes.slice(0, 2).map((t) => el("span", "theme", t))), time),
    el("h3", "", articleLink(first, "")), el("p", "doux", credit(first)));
  if (others.length) {
    const more = el("details", "", el("summary", "", `${others.length} autre${others.length > 1 ? "s" : ""} article${others.length > 1 ? "s" : ""} sur cet événement`),
      el("ul", "autres", ...others.map((a) => el("li", "", articleLink(a, ""), el("p", "doux", credit(a))))));
    const key = c.articles[c.articles.length - 1].lien;
    more.open = opened.has(key);
    more.addEventListener("toggle", () => (more.open ? opened.add(key) : opened.delete(key)));
    li.append(more);
  }
  if (c.analyse_utc) {
    const link = el("a", "vers-analyse", "Voir l'analyse sur ce sujet →");
    link.href = `#trading/analyse/${c.analyse_utc}`;
    li.append(link);
  }
  return li;
}

function showNews() {
  for (const s in SECTIONS) $(`filtre-${s}`).toggleAttribute("aria-current", s === section);
  $("presse").hidden = section !== "france";
  if (!news) return;
  const inSection = (s) => news.cases.filter((c) => s === "tout" || c.rubriques.includes(s));
  for (const s in SECTIONS) $(`filtre-${s}`).querySelector("small").textContent = inSection(s).length;
  const rows = inSection(section), part = rows.slice(0, newsVisible);
  if (changed("infos", section + JSON.stringify(part))) list("infos", part.map(newsBox), "Aucune actualité récente dans cette rubrique.", "colonnes");
  $("infos-suite").hidden = rows.length <= NEWS_STEP;
  $("infos-plus").hidden = part.length >= rows.length;
  $("infos-compte").textContent = `${part.length} affichées sur ${rows.length}`;
}

$("infos-plus").addEventListener("click", () => {
  const before = newsVisible;
  newsVisible += NEWS_STEP;
  showNews();
  const first = $("infos").querySelectorAll(".info")[before];
  if (first) { first.tabIndex = -1; first.focus({preventScroll: true}); }
});

async function refreshNews() {
  try {
    news = await get(NEWS).then((r) => r.json());
    const late = minutes(news.releve_utc, Date.now()) > 65, broken = news.sources.filter((s) => !s.ok).map((s) => s.nom);
    $("point-actu").className = `point ${late ? "retard" : "ok"}`;
    $("releve").textContent = `Mise à jour : ${when(news.releve_utc)}${late ? " (en retard)" : ""}`;
    $("pannes").textContent = broken.length ? `Sources qui ne répondent pas en ce moment : ${broken.join(", ")}.` : "";
    showNews();
  } catch (e) {
    if (!news) { list("infos", [], "Actualités indisponibles, nouvel essai dans 5 minutes."); $("releve").textContent = "Mise à jour : information indisponible."; }
  }
}

addEventListener("hashchange", route);
for (const a of document.querySelectorAll("#menu a,#filtres a")) a.addEventListener("click", () => { if (a.hash === location.hash) scrollTo(0, 0); });
route();
refreshNews();
setInterval(() => { for (const n of document.querySelectorAll(".age")) n.textContent = ago(n.dataset.date, n.dataset.jour); }, 60000);
setInterval(() => { if (!document.hidden) refreshNews(); }, 5 * 60000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshNews(); });
