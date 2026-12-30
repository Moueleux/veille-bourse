"""« Alerte info » : prévenir, sans pari, quand plusieurs médias rapportent le même événement grave et nouveau.

- Un titre compte s'il décrit un fait grave (frappes, coup d'État, mort d'un dirigeant, nucléaire, attentat, catastrophe,
  choc financier ou pétrolier), pas une menace, une hypothèse, un avis ou un rappel historique.
- Il faut plusieurs sites ET plusieurs formulations : la même dépêche recopiée par vingt sites compte pour une seule.
- Une guerre déjà en cours ne prévient pas chaque jour : il faut une hausse nette par rapport aux deux jours précédents.
- Une seule alerte par événement (même lieu, même type) tant que la presse continue d'en parler.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

PATH = Path(__file__).resolve().parent / "data" / "alertes.json"
WINDOW = timedelta(minutes=45)     # les articles réunis pour juger un événement
MEMORY = timedelta(hours=48)       # comparaison avec l'habitude
MAX_AGE = timedelta(hours=3)       # un vieil article relu ne compte pas
SILENCE = timedelta(hours=72)      # sans nouvel article pendant ce temps, l'événement est clos
MIN_SITES, MIN_WORDINGS, RISE = 4, 3, 4.0
WARM_UP = timedelta(hours=12)      # au tout début, l'habitude n'est pas encore connue : aucune alerte


def _rx(words: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{words})\b", re.I)


# lieu : (nom français, règle)
PLACES: dict[str, re.Pattern[str]] = {k: _rx(v) for k, v in {
    "Cuba": r"cuba\w*|havana", "Venezuela": r"venezuel\w+|caracas", "Mexique": r"mexic\w+", "Colombie": r"colombia\w*|bogota",
    "Brésil": r"brazil\w*", "Haïti": r"haiti\w*", "Canada": r"canad\w+|ottawa", "Panama": r"panama\w*", "Groenland": r"greenland\w*",
    "Ukraine": r"ukrain\w+|kyiv|kiev|odes+a|kharkiv", "Russie": r"russia\w*|moscow|kremlin", "Biélorussie": r"belarus\w*", "Pologne": r"poland|polish|warsaw", "Finlande": r"finland|finnish|helsinki", "Suède": r"sweden|swedish", "Norvège": r"norw(?:ay|egian)", "Danemark": r"denmark|danish", "Roumanie": r"romania\w*",
    "Pays baltes": r"estonia\w*|latvia\w*|lithuania\w*", "Moldavie": r"moldova\w*", "France": r"france|french|paris", "Allemagne": r"german\w*|berlin",
    "Royaume-Uni": r"uk|britain|british|london", "Italie": r"ital(?:y|ian)|rome", "Espagne": r"spain|spanish|madrid", "Turquie": r"turk(?:ey|iye|ish)|ankara|istanbul",
    "Israël": r"israel\w*|tel aviv|jerusalem", "Gaza": r"gaza\w*|hamas", "Liban": r"leban\w+|beirut|hezbollah|bekaa", "Syrie": r"syria\w*|damascus",
    "Iran": r"iran\w*|tehran", "Irak": r"iraq\w*|baghdad", "Yémen": r"yemen\w*|houthis?|sanaa", "Arabie saoudite": r"saudi\w*|riyadh", "Qatar": r"qatar\w*|doha",
    "Émirats arabes unis": r"uae|emirates|dubai|abu dhabi", "Koweït": r"kuwait\w*", "Jordanie": r"jordan(?:ian)?", "Égypte": r"egypt\w*|cairo", "Libye": r"libya\w*|tripoli",
    "Soudan": r"sudan\w*|khartoum", "Éthiopie": r"ethiopia\w*", "Somalie": r"somali\w*|mogadishu", "Nigeria": r"nigeria\w*", "Mali": r"mali(?:an)?|bamako", "Niger": r"niger|niamey", "Tchad": r"chad(?:ian)?", "Oman": r"oman\w*", "Pérou": r"peru\w*", "Népal": r"nepal\w*", "Sri Lanka": r"sri lanka\w*",
    "Burkina Faso": r"burkina\w*", "Congo": r"congo\w*|kinshasa|goma", "Rwanda": r"rwanda\w*", "Kenya": r"kenya\w*|nairobi", "Afrique du Sud": r"south africa\w*",
    "Inde": r"india\w*|new delhi|kashmir", "Pakistan": r"pakistan\w*|islamabad|karachi", "Afghanistan": r"afghan\w*|kabul", "Bangladesh": r"bangladesh\w*|dhaka",
    "Birmanie": r"myanmar", "Thaïlande": r"thai(?:land)?|bangkok", "Cambodge": r"cambodia\w*", "Philippines": r"philippin\w+|manila", "Indonésie": r"indonesia\w*",
    "Chine": r"chin(?:a|ese)|beijing", "Taïwan": r"taiwan\w*|taipei", "Corée du Nord": r"n(?:orth|\.) ?korea\w*|pyongyang", "Corée du Sud": r"s(?:outh|\.) ?korea\w*|seoul",
    "Japon": r"japan\w*|tokyo", "Arménie": r"armenia\w*", "Azerbaïdjan": r"azerbaijan\w*", "Serbie": r"serbia\w*", "Kosovo": r"kosovo", "Géorgie": r"tbilisi",
    "Détroit d'Ormuz": r"(?:strait of )?hormuz", "Golfe Persique": r"persian gulf", "Mer Rouge": r"red sea", "États-Unis": r"u\.?s\.?|united states|america\w*|washington|new york|california|texas|florida|white house|pentagon",
}.items()}
ACTORS = {"États-Unis", "Russie", "Israël"}  # souvent l'auteur d'une frappe : le lieu touché passe avant

_MIL = r"military|precision|air|missiles?|drones?|naval|army|navy|troops|forces"
KINDS: dict[str, re.Pattern[str]] = {
    "frappes ou attaque militaire": re.compile(
        rf"\b(?:launch\w*|carr(?:y|ies|ied) out|conducts?|conducted|order(?:s|ed)|announc\w+|confirm\w*) .{{0,40}}\b(?:air ?strikes?|strikes?|invasion|military operation|attack)\b"
        rf"|\b(?:{_MIL}) (?:strikes?|attacks?|invasion)\b|\bair ?strikes?\b|\b(?:strikes?|bombs|bombed|bombards|invades?|invaded|attacks?|attacked|hits?|struck) (?:military|targets|{_MIL}|cuba|iran|venezuela|taiwan|israel|qatar|poland|syria|lebanon|yemen|mexico)\b"
        r"|\bdeclares? war\b|\bopens? fire on\b|\b(?:kill\w*|dead)\b.{0,25}\b(?:soldiers|troops)\b.{0,40}\battack\b|\battack\b.{0,20}\bkill\w*\b.{0,25}\b(?:soldiers|troops)\b|\bexplosions? (?:heard|rock|reported|in)\b", re.I),
    "incident dans l'espace aérien d'un pays": re.compile(
        r"\bairspace\b.{0,60}\b(?:missiles?|drones?|fighter|jets?|warplanes?)\b|\b(?:missiles?|drones?|fighter|jets?|warplanes?)\b.{0,60}\bairspace\b|\b(?:shoots?|shot) down .{0,30}\b(?:jet|warplane|fighter|airliner|aircraft)\b", re.I),
    "coup d'État ou chute du pouvoir": re.compile(
        r"\b(?:military )?coup(?: d'[eé]tat)?\b(?! de)|\bmartial law\b|\bgovernment (?:collapses|falls|toppled|overthrown)\b"
        r"|\b(?:president|prime minister|supreme leader|king)\b.{0,40}\b(?:ousted|overthrown|captured|flees|toppled)\b", re.I),
    "mort ou attentat contre un dirigeant": re.compile(
        r"\b(?:president|prime minister|supreme leader|king|pope|chancellor|trump|putin|xi jinping|zelensk\w+|netanyahu|khamenei|macron|modi)\b.{0,30}\b(?:assassinat\w+|shot|dies|dead|killed)\b"
        r"|\bassassinat\w+ (?:of|attempt on) .{0,20}\b(?:president|prime minister|leader|trump|putin|king)\b", re.I),
    "événement nucléaire": _rx(r"nuclear (?:test|explosion|detonation|accident|leak|meltdown|emergency)|(?:strikes?|attacks?|hits?) .{0,30}nuclear (?:plant|sites?|facilit\w+)|radiation leak"),
    "attentat": _rx(r"terror(?:ist)? attack|suicide (?:bomb\w+|attack)|car bomb\w*|mass shooting|hostages? (?:taken|held)|bomb(?:ing)? (?:attack|blast|kills)"),
    "catastrophe": re.compile(
        r"\b(?:magnitude|m) ?-?(?:7|8|9)\.\d\b|\b(?:7|8|9)\.\d[- ]magnitude\b|\b(?:earth)?quake\b.{0,40}\b(?:kill\w*|dead)\b.{0,12}\b(?:[2-9]\d|\d{3,}|dozens)\b|\b(?:[2-9]\d|\d{3,}|dozens) (?:people )?(?:killed|dead)\b.{0,40}\b(?:earth)?quake\b|\btsunami (?:warning|hits|alert)\b|\b(?:airliner|passenger (?:plane|jet)) crash\w*\b|\bplane crash\b.{0,20}\bkill\w* (?:at least )?(?:[3-9]\d|\d{3,})\b"
        r"|\b(?:kill\w*|dead|death toll)\b.{0,40}\b(?:hundreds|thousands)\b|\b(?:hundreds|thousands) (?:killed|dead|feared dead)\b", re.I),
    "choc financier": _rx(r"bank (?:collapses?|fails|failure|run)|trading (?:halted|suspended)|circuit breakers?|(?:stock )?markets? (?:crash\w*|plunges?|meltdown)|defaults on|emergency rate cut|(?:stocks|bitcoin) (?:crash\w*|plunges?)"),
    "choc pétrolier": _rx(r"(?:oil|gas) (?:facilit\w+|refiner\w+|terminal|field|tankers?|pipeline)\b.{0,30}\b(?:attack\w*|hit|struck|explosion|ablaze|seized)|(?:clos\w+|blocks?|blockad\w+) .{0,20}hormuz|tankers? (?:attack\w*|hit|struck|seized)"),
}
NO_PLACE_NEEDED = {"choc financier"}
# Assez exceptionnels pour une alerte à part, même dans un pays déjà en guerre ou déjà signalé.
EXCEPTIONAL = {"coup d'État ou chute du pouvoir", "mort ou attentat contre un dirigeant", "événement nucléaire"}
# Menaces, hypothèses, avis, rappels, sport, faits divers : pas un fait nouveau.
_NOT_FACT = _rx(
    r"could|would|might|may|if|should|potential\w*|possible|plan(?:s|ned|ning)?|threat\w*|warn\w*|fears?|feared|looms?|looming|urg\w+|oppos\w+|against (?:attack|strike|war|military)\w*|consider\w*|charges|accus\w+|blam\w+|suspects?|safe|surviv\w+|"
    r"prepar\w+|ahead of|calls? for|rejects?|den(?:y|ies|ied)|avert\w*|prevent\w*|ceasefire|truce|talks|peace|history|historic|anniversary|years? (?:ago|after|since)|remember\w*|"
    r"and other .{0,20}news|record|opinion|editorial|op-ed|analysis|explain\w*|explainer|what to know|why|how|podcast|review|film|movie|series|book|game|games|football|soccer|cricket|nfl|nba|nhl|premier league|"
    r"trial|sentenc\w+|convicted|court|lawsuit|charged|arrested|drill|exercises?|simulat\w+|poll|workers?|unions?|labou?r|strikes? (?:deal|out|a|an|gold|oil deal)|union|nurses|teachers|pilots|hunger|lightning|"
    r"condemn\w*|react\w*|respon\w+|mourn\w*|funerals? (?:held|for|of)|investigat\w*|1[0-9]{3}|20[01][0-9]|202[0-5]")
_STOP = set("a an the of in on at to for from by with and or as is are was were be been it its his her their this that after before over amid into says say said will has have new live updates update breaking news".split())


def gravity(title: str) -> tuple[str, str] | None:
    """(type, lieu) si le titre rapporte un fait grave, sinon None."""
    kind = next((k for k, rule in KINDS.items() if rule.search(title)), None)
    if not kind or _NOT_FACT.search(title):
        return None
    if kind == "mort ou attentat contre un dirigeant" and re.search(r"\b(?:former|ex)\b", title, re.I):
        return None
    title = re.sub(r"\bkataeb hezbollah\b|\b\w+-(?:backed|led|linked|aligned|allied)\b", "", title, flags=re.I)  # « Iran-backed Houthis » : il s'agit du Yémen
    title = re.sub(r"(?i)\b\w+ (?:seafarers?|sailors?|crew|nationals?|citizens?|peacekeepers?|migrants?)\b", "", title)  # la nationalité des victimes n'est pas le lieu
    found = [p for p, rule in PLACES.items() if rule.search(title)]
    # Le lieu touché : celui qui suit « in, on, against… », sinon un pays qui n'est pas l'auteur habituel des frappes.
    hit = [p for p in found if re.search(rf"\b(?:in|on|against|off|near|hits?|strikes?|attacks?|bombs|shakes) (?:\w+ ){{0,1}}(?:{PLACES[p].pattern})", title, re.I)]
    place = next((p for p in hit + found if p not in ACTORS), found[0] if found else None)
    if not place:
        return (kind, "monde") if kind in NO_PLACE_NEEDED else None
    return kind, place


def _words(title: str) -> frozenset[str]:
    text = re.sub(r"\s+[-|–—]\s+[^-|–—]{2,40}$", "", title.lower())
    return frozenset(w for w in re.findall(r"[a-z0-9]+", text) if w not in _STOP and len(w) > 2)


def same_event(rows: list[dict[str, Any]], place: str) -> list[dict[str, Any]]:
    """Le plus grand groupe de titres qui parlent du même fait : au moins deux mots importants en commun, hors lieu."""
    rule = PLACES.get(place)
    words = [frozenset(w.rstrip("s") for w in _words(rule.sub(" ", r["titre"]) if rule else r["titre"])) for r in rows]
    best: list[int] = []
    for w in words:
        group = [i for i, x in enumerate(words) if len(w & x) >= 2]
        if len({rows[i]["site"] for i in group}) > len({rows[i]["site"] for i in best}):
            best = group
    return [rows[i] for i in best]


def wordings(titles: Iterable[str]) -> int:
    """Nombre de formulations vraiment différentes."""
    kept: list[frozenset[str]] = []
    for w in map(_words, titles):
        if w and not any(len(w & k) / len(w | k) >= 0.7 for k in kept):
            kept.append(w)
    return len(kept)


def _event(key: str) -> str:
    """Un même lieu = un même événement, sauf les cas exceptionnels, suivis à part."""
    kind, place = key.split("|")
    return key if place == "monde" or kind in EXCEPTIONAL else place


def _site(domain: str) -> str:
    return domain.lower().removeprefix("www.")


def load(path: Path = PATH) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"debut": None, "recents": [], "habitude": {}, "alertes": []}


def save(state: dict[str, Any], path: Path = PATH) -> None:
    path.parent.mkdir(exist_ok=True)
    draft = path.with_suffix(".tmp")
    draft.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    draft.replace(path)


def update(state: dict[str, Any], rows: Iterable[tuple[datetime | None, str, str]], now: datetime) -> list[dict[str, Any]]:
    """Ajoute les titres d'un fichier (publication, site, titre) et rend les nouvelles alertes."""
    stamp = lambda d: d.astimezone(timezone.utc).isoformat(timespec="seconds")
    at = datetime.fromisoformat
    state["debut"] = state.get("debut") or stamp(now)
    ready = now - at(state["debut"]) >= WARM_UP
    recent = [r for r in state["recents"] if at(r["t"]) > now - WINDOW]
    counts: dict[str, set[str]] = {}
    for published, domain, title in rows:
        if published and published < now - MAX_AGE:
            continue
        found = gravity(title)
        if found:
            key = "|".join(found)
            recent.append({"t": stamp(now), "cle": key, "site": _site(domain), "titre": title[:200]})
            counts.setdefault(key, set()).add(_site(domain))
    state["recents"] = recent
    habit = state["habitude"]
    fresh: list[dict[str, Any]] = []
    for name in sorted({_event(r["cle"]) for r in recent}):
        # Même lieu : une frappe puis une « explosion » au même endroit sont le même événement.
        mine = [r for r in recent if _event(r["cle"]) == name]
        place = mine[0]["cle"].split("|")[1]
        mine = same_event(mine, place)
        sites = {r["site"] for r in mine}
        if len(sites) < MIN_SITES or wordings(r["titre"] for r in mine) < MIN_WORDINGS:
            continue
        past = [n for t, n in habit.get(name, []) if at(t) > now - MEMORY]
        usual = sum(past) / (MEMORY / WINDOW)
        if len(sites) < RISE * usual:
            continue
        linked = {name} if name != place else {name} | {p for p, rule in PLACES.items() if p not in ACTORS and sum(bool(rule.search(r["titre"])) for r in mine) >= 0.5 * len(mine)}
        if not ready or any((a["lieu"] == name and at(a["vu_utc"]) > now - SILENCE) or (linked & set(a["lieux"]) and at(a["utc"]) > now - timedelta(hours=24))
                            for a in state["alertes"] + fresh):
            continue
        top = max({r["cle"] for r in mine}, key=lambda k: sum(r["cle"] == k for r in mine)).split("|")[0]
        fresh.append({"type": top, "lieu": name, "lieux": sorted(linked), "utc": stamp(now), "vu_utc": stamp(now), "sites": len(sites), "exemples": sorted(sites)[:6], "titres": [r["titre"] for r in mine][:6]})
    per_place: dict[str, set[str]] = {}
    for key, sites in counts.items():
        per_place.setdefault(_event(key), set()).update(sites)
    for name, sites in per_place.items():
        habit.setdefault(name, []).append([stamp(now), len(sites)])
    for a in state["alertes"]:
        if len(per_place.get(a["lieu"], ())) >= 2:
            a["vu_utc"] = stamp(now)  # la presse en parle encore : toujours le même événement
    state["habitude"] = {k: kept for k, v in habit.items() if (kept := [x for x in v if at(x[0]) > now - MEMORY])}
    state["alertes"] = [a for a in state["alertes"] if at(a["vu_utc"]) > now - timedelta(days=7)] + fresh
    return fresh


def record(rows: Iterable[tuple[datetime | None, str, str]], now: datetime | None = None, path: Path = PATH) -> None:
    """Après la lecture d'un fichier de presse mondiale. L'envoi se fait plus tard, avec les autres notifications."""
    state = load(path)
    update(state, rows, now or datetime.now(timezone.utc))
    save(state, path)


def to_send(since: datetime, path: Path = PATH) -> list[dict[str, Any]]:
    return [a for a in load(path)["alertes"] if datetime.fromisoformat(a["utc"]) >= since]
