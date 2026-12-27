"use strict";
// Fabrique un indicateur TradingView (Pine Script v6) pour un signal.
// Aucun cours n'y figure : la limite, le stop et l'objectif sont calculés par TradingView avec ses propres données.
function pineTarget(symbol) {
  if (symbol === "BTC-USD" || symbol === "ETH-USD") {
    const coin = symbol.slice(0, 3);
    return {open: `COINBASE:${coin}USD`, test: `syminfo.type == "crypto" and syminfo.basecurrency == "${coin}" and (syminfo.currency == "USD" or syminfo.currency == "USDT" or syminfo.currency == "USDC")`};
  }
  if (symbol === "GC=F") return {open: "COMEX:GC1!", test: `syminfo.type == "futures" and syminfo.root == "GC"`};
  if (symbol.endsWith(".PA")) {
    const code = symbol.slice(0, -3);
    return {open: `EURONEXT:${code}`, test: `syminfo.ticker == "${code}" and str.startswith(syminfo.prefix, "EURONEXT") and syminfo.currency == "EUR"`};
  }
  const code = symbol.replace("-", ".");
  return {open: code, test: `syminfo.ticker == "${code}" and syminfo.type == "stock" and syminfo.currency == "USD" and syminfo.country == "US"`};
}

function pineScript(r) {
  if (!/^[A-Z0-9.=-]{1,12}$/.test(r.actif) || !["hausse", "baisse"].includes(r.direction)) throw new Error("signal invalide");
  const signal = new Date(r.date_utc), published = new Date(signal.getTime() - Number(r.age_min) * 60000);
  const stamp = (d) => `timestamp("UTC", ${d.getUTCFullYear()}, ${d.getUTCMonth() + 1}, ${d.getUTCDate()}, ${d.getUTCHours()}, ${d.getUTCMinutes()}, ${d.getUTCSeconds()})`;
  const known = {"BTC-USD": "Bitcoin", "ETH-USD": "Ether", "GC=F": "Or"};
  const name = (known[r.actif] || r.nom || r.actif).replace(/[^\p{L}\p{N} .&'-]/gu, " ").slice(0, 50);
  const target = pineTarget(r.actif), days = Number(r.horizon_jours) === 3 ? 3 : 1;
  const test = r.campagne === "TEST" ? "TEST " : "";
  return `//@version=6
// ${test}Veille bourse : ${name} en ${r.direction}, sur ${days} jour${days > 1 ? "s" : ""}.
// Projet d'étude : aucun argent réel, aucun conseil. Tous les niveaux viennent des cours de TradingView.
indicator("${test}Veille bourse : ${name}", overlay = true)

int   publication = ${stamp(published)}
int   heureSignal = ${stamp(signal)}
int   fin         = heureSignal + ${days} * 86400000
float sens        = ${r.direction === "hausse" ? "1.0" : "-1.0"}

bool bonActif = ${target.test}
bool bonneUnite = timeframe.isintraday and timeframe.in_seconds() <= 900

// Volatilité du dernier jour entièrement terminé : elle ne change plus ensuite.
float atrJour = request.security(syminfo.tickerid, "D", ta.atr(14)[1], lookahead = barmerge.lookahead_on)

var bool  assezLoin = false
var float avant     = na
var float auSignal  = na
var float atrSignal = na
if barstate.isfirst
    assezLoin := time_close <= publication
if time_close <= publication
    avant := close
if time_close <= heureSignal
    auSignal := close
    atrSignal := atrJour

float limite   = avant + sens * 0.25 * atrSignal
float stop     = auSignal - sens * 0.75 * atrSignal
float objectif = auSignal + sens * 1.50 * atrSignal
bool  pret     = bonActif and bonneUnite and assezLoin and not na(limite) and not na(stop)
bool  tropTard = pret and sens * (auSignal - limite) > 0
bool  visible  = pret and time_close > heureSignal and time <= fin

plot(visible ? limite : na, "Limite d'entrée", color.orange, 2, plot.style_linebr)
plot(visible ? stop : na, "Stop", color.red, 2, plot.style_linebr)
plot(visible ? objectif : na, "Objectif", color.green, 2, plot.style_linebr)

var table cadre = table.new(position.top_right, 1, 6, bgcolor = color.new(color.black, 10), border_width = 1)
ligne(int n, string texte, color couleur) =>
    table.cell(cadre, 0, n, texte, text_color = couleur, text_halign = text.align_left)

if barstate.islast
    table.clear(cadre, 0, 0, 0, 5)
    ligne(0, "${test}${name} en ${r.direction}", color.white)
    if not bonActif
        ligne(1, "MAUVAIS ACTIF : " + syminfo.tickerid, color.red)
        ligne(2, "Ouvre ${target.open}", color.red)
    else if not bonneUnite
        ligne(1, "Choisis une unité de 1 à 15 minutes", color.orange)
    else if not pret
        ligne(1, "Historique trop court : choisis 5 ou 15 minutes", color.orange)
    else
        ligne(1, "Limite d'entrée : " + str.tostring(limite, format.mintick), color.orange)
        ligne(2, "Stop : " + str.tostring(stop, format.mintick), color.red)
        ligne(3, "Objectif : " + str.tostring(objectif, format.mintick), color.lime)
        ligne(4, timenow > fin ? "Terminé" : tropTard ? "Trop tard sur ces cours" : "En cours", tropTard or timenow > fin ? color.orange : color.white)
        ligne(5, "Étude seulement, aucun argent réel", color.gray)
`;
}
