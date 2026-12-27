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
var int   barAnnonce = na
var int   barFin     = na
if barstate.isfirst
    assezLoin := time_close <= publication
if time_close <= publication
    avant := close
    barAnnonce := bar_index
if time <= fin
    barFin := bar_index
if time_close <= heureSignal
    auSignal := close
    atrSignal := atrJour

float limite   = avant + sens * 0.25 * atrSignal
float stop     = auSignal - sens * 0.75 * atrSignal
float objectif = auSignal + sens * 1.50 * atrSignal
bool  pret     = bonActif and bonneUnite and assezLoin and not na(limite) and not na(stop)
bool  tropTard = pret and sens * (auSignal - limite) > 0
bool  termine  = timenow > fin

// Stop touché après le signal : le signal reste annulé, même si le cours revient.
// Dans la bougie en cours au moment du signal, seul le dernier cours compte : ses extrêmes peuvent dater d'avant.
var bool stopTouche = false
float pire = time >= heureSignal ? (sens > 0 ? low : high) : close
if pret and time_close > heureSignal and time <= fin and sens * (pire - stop) <= 0
    stopTouche := true

// Dessin seulement : les zones partent de l'annonce, ou de 30 bougies en arrière pour rester visibles marché fermé.
float annule = stop - sens * 0.50 * atrSignal
float haut   = math.max(limite, stop, objectif, annule) + 0.80 * atrSignal
float bas    = math.min(limite, stop, objectif, annule) - 0.10 * atrSignal
bool  dessin = pret and barstate.islast

// Deux points invisibles : l'échelle des prix inclut toutes les zones et laisse la place du cadre.
plot(dessin ? haut : na, "Cadrage haut", color.new(color.gray, 100), display = display.pane, editable = false)
plot(dessin ? bas : na, "Cadrage bas", color.new(color.gray, 100), display = display.pane, editable = false)

zone(int gauche, int droite, float y1, float y2, color couleur, string texte) =>
    box.new(gauche, math.max(y1, y2), droite, math.min(y1, y2), border_color = color.new(couleur, 100), bgcolor = color.new(couleur, 80), extend = termine ? extend.none : extend.right)
    label.new(droite, (y1 + y2) / 2, texte, style = label.style_label_right, color = color.new(couleur, 30), textcolor = color.white)

niveau(int gauche, int droite, float y, color couleur, string texte) =>
    line.new(gauche, y, droite, y, color = couleur, width = 2, extend = termine ? extend.none : extend.right)
    label.new(droite, y, texte + " : " + str.tostring(y, format.mintick), style = label.style_label_right, color = couleur, textcolor = color.white)

if barstate.islast
    for b in box.all
        box.delete(b)
    for l in line.all
        line.delete(l)
    for e in label.all
        label.delete(e)
if dessin
    int droite = termine ? barFin : bar_index
    int gauche = math.max(0, math.min(barAnnonce, droite - 30))
    // Si le cours a déjà trop bougé, le stop peut dépasser la limite : il n'y a alors plus de zone d'entrée.
    bool entree = sens * (limite - stop) > 0
    float debutTard = entree ? limite : stop
    if entree and not stopTouche
        zone(gauche, droite, stop, limite, color.green, "Tu peux entrer")
    if sens * (objectif - debutTard) > 0
        zone(gauche, droite, debutTard, objectif, color.orange, "Trop tard")
    zone(gauche, droite, stop, annule, color.red, "Signal annulé")
    niveau(gauche, droite, limite, color.orange, "Limite")
    niveau(gauche, droite, stop, color.red, "Stop")
    niveau(gauche, droite, objectif, color.green, "Objectif")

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
        ligne(4, stopTouche ? "Annulé : stop touché" : termine ? "Terminé" : tropTard ? "Trop tard sur ces cours" : "En cours", stopTouche ? color.red : tropTard or termine ? color.orange : color.white)
        ligne(5, "Étude seulement, aucun argent réel", color.gray)
`;
}
