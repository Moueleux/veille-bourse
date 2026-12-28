"use strict";
// Deux cadres par carte : le cours actuel (module officiel de TradingView) et la prévision (schéma sans aucun prix).
// Le module n'accepte ni dessin ni données extérieures : la prévision est donc dessinée à côté.
const TV_SCRIPT = "https://s3.tradingview.com/external-embedding/embed-widget-mini-symbol-overview.js";
const SVG = "http://www.w3.org/2000/svg";

function chartSymbol(symbol) {
  if (symbol === "BTC-USD" || symbol === "ETH-USD") return `COINBASE:${symbol.slice(0, 3)}USD`;
  if (symbol === "GC=F") return "TVC:GOLD";  // le contrat à terme n'est pas permis dans les modules
  if (symbol.endsWith(".PA")) return `EURONEXT:${symbol.slice(0, -3)}`;
  return symbol.replace("-", ".");
}

function priceNote(symbol) {
  if (symbol === "GC=F") return "Or au comptant, proche du contrat suivi par le programme mais pas identique.";
  return /^(BTC|ETH)-USD$/.test(symbol) ? "Cours en direct, dernières 24 heures." : "Cours en différé, dernière séance.";
}

// Chargé seulement quand la carte approche de l'écran.
const seen = "IntersectionObserver" in window && new IntersectionObserver((entries) => {
  for (const e of entries) if (e.isIntersecting) { seen.unobserve(e.target); e.target.load(); }
}, {rootMargin: "300px"});

function priceChart(r) {
  const box = el("div", "tradingview-widget-container module"), link = el("a", "", "Graphique par TradingView");
  link.href = "https://fr.tradingview.com/";
  link.rel = "noopener nofollow";
  link.target = "_blank";
  box.append(el("div", "tradingview-widget-container__widget"), el("div", "tradingview-widget-copyright", link));
  const wait = el("p", "doux attente", "Chargement du cours…");
  box.prepend(wait);
  box.addEventListener("load", (e) => { if (e.target.tagName === "IFRAME") setTimeout(() => wait.remove(), 1500); }, true);
  box.load = () => {
    const script = document.createElement("script");
    script.async = true;
    script.src = TV_SCRIPT;
    script.textContent = JSON.stringify({symbol: chartSymbol(r.actif), width: "100%", height: "100%", autosize: true, locale: "fr", dateRange: "1D",
      colorTheme: "dark", isTransparent: true, trendLineColor: "#4da3ff", underLineColor: "rgba(77, 163, 255, 0.2)", underLineBottomColor: "rgba(77, 163, 255, 0)"});
    script.onerror = () => box.replaceChildren(el("p", "doux", "Cours indisponible pour l'instant."));
    box.append(script);
  };
  if (seen) seen.observe(box); else box.load();
  return el("section", "cadran cours", el("h4", "", "Cours actuel"), box,
    el("p", "doux", priceNote(r.actif)));
}

function shape(tag, attrs, text) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text) node.textContent = text;
  return node;
}

function forecast(r) {
  const up = r.direction === "hausse", days = Number(r.horizon_jours), goal = days < 1 ? "1 heure" : days === 1 ? "1 jour" : `${days} jours`;
  const y = (v) => (up ? v : 148 - v);  // à la baisse, tout est inversé
  const band = (cls, top, bottom) => shape("rect", {class: `zone ${cls}`, x: 8, width: 304, y: Math.min(y(top), y(bottom)), height: bottom - top});
  const line = (at, cls = "") => shape("line", {class: `niveau ${cls}`, x1: 8, x2: 312, y1: y(at), y2: y(at)});
  const word = (text, x, at, cls, anchor = "start") => shape("text", {class: cls, x, y: y(at), "text-anchor": anchor, "dominant-baseline": "central"}, text);
  const svg = shape("svg", {viewBox: "0 0 320 172", role: "img", "aria-label":
    `Schéma sans prix : ${up ? "hausse" : "baisse"} attendue en ${goal}. Entrée possible entre le stop et la limite, trop tard entre la limite et l'objectif, signal annulé au-delà du stop.`});
  svg.append(band("tard", 8, 60), band("entrer", 60, 104), band("annule", 104, 140), line(8), line(60), line(104),
    word("Objectif", 14, 19, "repere"), word("Trop tard", 14, 40, "nom tard"),
    word("Limite d'entrée", 306, 50, "repere", "end"), word("Tu peux entrer", 306, 75, "nom entrer", "end"),
    word("Stop", 306, 94, "repere", "end"), word("Signal annulé", 306, 122, "nom annule", "end"));
  // Un trait droit : il montre un sens, pas un chemin.
  const from = [24, y(84)], to = [288, y(13)], angle = Math.atan2(to[1] - from[1], to[0] - from[0]) * 180 / Math.PI;
  svg.append(shape("line", {class: "prevu", x1: from[0], y1: from[1], x2: to[0] - 8, y2: to[1] + (up ? 2.2 : -2.2)}), shape("circle", {class: "depart", cx: from[0], cy: from[1], r: 5}),
    shape("path", {class: "fleche", d: "M0 0L-14 -7L-14 7Z", transform: `translate(${to.join(" ")}) rotate(${angle})`}));
  const steps = ["Signal", ...(days >= 1 ? ["1 h"] : []), ...(days > 1 ? ["1 jour"] : []), goal];
  steps.forEach((text, i) => {
    const last = i === steps.length - 1, x = 24 + 264 * i / (steps.length - 1);
    svg.append(shape("line", {class: "niveau", x1: x, x2: x, y1: 142, y2: 148}),
      shape("text", {class: last ? "but" : "repere", x: i ? (last ? 312 : x) : 8, y: 160, "text-anchor": i ? (last ? "end" : "middle") : "start", "dominant-baseline": "central"}, text));
  });
  const title = el("h4"), note = el("p", "doux"), node = el("section", "cadran prevision", title, svg, note);
  const update = () => {
    const s = status(r, Date.now()), over = s.cls === "annule", text = over ? (s.text === "Terminé" ? "Prévision terminée" : "Prévision annulée") : `Prévision : ${r.direction} en ${goal}`;
    node.classList.toggle("eteint", over);
    if (title.textContent !== text) title.textContent = text;
  };
  note.textContent = "Schéma sans prix ni échelle : le sens attendu, pas un cours prévu exact.";
  update();
  cards.set(node, update);
  return node;
}
