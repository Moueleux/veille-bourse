"""Page « Actualité » : information seulement, sans IA, sans pari ni notification.

Uniquement des flux RSS dont les conditions permettent d'afficher le titre, la source, l'heure et le lien sur un site
personnel et gratuit. Aucun texte d'article ni image n'est repris. Le tri et le regroupement sont de simples règles.
"""
from __future__ import annotations

import calendar
import csv
import html
import json
import math
import re
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import feedparser
import requests

import actualites

PATH = Path(__file__).resolve().parent / "data" / "actualite.json"
KEEP = timedelta(days=7)
KEEP_OFFICIAL = timedelta(days=15)  # les organismes publics français publient peu
HOURLY = timedelta(minutes=55)  # sources lentes : une lecture par heure suffit et les ménage
MAX_BOXES = 150
AGENT = {"User-Agent": "Mozilla/5.0 (compatible; veille-bourse; lecteur RSS)"}
RC = "https://ici.radio-canada.ca/info/rss/info/"

# nom, adresse, droit d'affichage (lu sur le site de la source), zone du flux ("monde", "france" ou ""), langue
FEEDS = (
    ("Radio-Canada", RC + "international/en-continu", "rc", "monde", "fr"),
    ("Radio-Canada", RC + "economie/en-continu", "rc", "", "fr"),
    ("Radio-Canada", RC.rstrip("/"), "rc", "", "fr"),
    ("The Conversation", "https://theconversation.com/fr/international/articles.atom", "CC BY-ND", "monde", "fr"),
    ("The Conversation", "https://theconversation.com/fr/politique/articles.atom", "CC BY-ND", "france", "fr"),
    ("The Conversation", "https://theconversation.com/fr/economie/articles.atom", "CC BY-ND", "", "fr"),
    ("Basta!", "https://basta.media/spip.php?page=backend", "CC BY-NC-ND", "france", "fr"),
    ("Observatoire des multinationales", "https://multinationales.org/spip.php?page=backend&lang=fr", "CC BY-NC-ND", "france", "fr"),
    ("Voxeurop", "https://voxeurop.eu/fr/feed/", "CC BY-NC-SA", "monde", "fr"),
    ("Global Voices", "https://fr.globalvoices.org/feed/", "CC BY", "monde", "fr"),
    ("Élysée", "https://www.elysee.fr/feed", "Licence ouverte", "france", "fr"),
    ("Commission européenne", "https://ec.europa.eu/commission/presscorner/api/rss?language=fr&pagesize=50", "réutilisation libre", "monde", "fr"),
    ("BCE", "https://www.ecb.europa.eu/rss/press.html", "source citée", "", "en"),
    ("Réserve fédérale", "https://www.federalreserve.gov/feeds/press_monetary.xml", "domaine public", "", "en"),
)


# Organismes publics français : lus une fois par heure. Droit d'affichage lu sur chaque site.
OFFICIAL = ("Insee", "Vie publique", "Service Public", "Assemblée nationale", "Conseil constitutionnel", "Cour des comptes", "Sociétés cotées (DILA)")
INSEE = "https://www.insee.fr/fr/flux/1"  # Licence ouverte 2.0
VP_DEBATES = "https://www.vie-publique.fr/debats-consultations-feeds.xml"  # Licence ouverte, adresse donnée par data.gouv.fr
VP_REPORTS = "https://echanges.dila.gouv.fr/OPENDATA/RAPPORTS_PUBLICS/vp_rapports.json"  # Licence ouverte 2.0, 80 Mo : seul le début est lu
SERVICE_PUBLIC = "https://www.service-public.gouv.fr/particuliers/actualites"  # Licence etalab-2.0, lecture permise par robots.txt
AN_PRESS = "https://www.assemblee-nationale.fr/dyn/rss/communiques-de-presse.xml"  # citation et lien autorisés
AN_TEXTS = "https://www2.assemblee-nationale.fr/feeds/detail/documents-parlementaires"
COUNCIL = "https://www.conseil-constitutionnel.fr/flux/rss.xml"  # reproduction libre avec la source
AUDITORS = "https://www.ccomptes.fr/fr/rss/publications"  # reproduction autorisée avec la source
COMPANIES = "https://www.info-financiere.gouv.fr/api/explore/v2.1/catalog/datasets/flux-amf-new-prod/records"  # licence etalab-2.0


def plain(text: str) -> str:
    """Lower case, without accents nor curly quotes: the form used by every rule below."""
    text = unicodedata.normalize("NFKD", html.unescape(text or "").replace("’", "'").replace("œ", "oe").lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def rule(words: str) -> re.Pattern:
    return re.compile(rf"\b(?:{words})\b")


THEMES = {  # thème : (rubrique, règle)
    "Droits de douane": ("economie", rule(r"droits? de douane|droits? additionnels|douaniers?|douanieres?|surtaxes?|(?:guerres?|treves?) commerciales?|restriction des exportations|protectionnis\w+|libre-echange|accords? commercia\w+")),
    "Résultats d'entreprises": ("economie", rule(r"resultats? (?:trimestriels?|annuels?|financiers?|publies)|benefices?|chiffre d'affaires|profits?|pertes? nettes?|dividendes?|ventes trimestrielles")),
    "Banques centrales": ("economie", rule(r"banques? centrales?|bce|la fed|reserve federale|taux directeurs?|taux d'interet|banque du canada|banque d'angleterre|politique monetaire|inflation|monetary policy|interest rates?|federal open market committee|fomc|discount rate")),
    "Marchés": ("economie", rule(r"bourses?(?! d'etudes?)|marches? (?:financiers?|boursiers?|obligataires?|petroliers?)|wall street|cac 40|nasdaq|dow jones|tsx|petrole|cours de l'or|bitcoin|cryptomonnaies?|dette publique|obligations d'etat|recession|krach|volatilite|investisseurs?|dollar|pib|croissance economique|entree en bourse")),
    "Guerre et frappes": ("international", rule(r"guerres?(?! (?:culturelles?|commerciales?|des prix))|frappes?|missiles?|bombard\w+|drones?|attaques?(?! (?:informatiques?|cardiaques?))|offensives?|invasion|envahi\w*|cessez-le-feu|treves?(?! commerciales?)|troupes|forces armees|armee|militaires?|otan|nucleaires?|conflits?(?! d'interets?)|combats|belliger\w+|front")),
    "Diplomatie": ("international", rule(r"diploma\w+|sommet|negociations?|pourparlers|accord de paix|paix|ambassad\w+|sanctions?|onu|nations unies|conseil de securite|affaires etrangeres|g7|g20|traite|relations (?:avec|entre)|maison-blanche|kremlin|conseil europeen")),
    "Chefs d'État": ("international", rule(r"president(?:e|s|iel\w*)?|premiers? ministres?|premiere ministre|chanceliere?|chefs? d'etat|chefs? de gouvernement|trump|poutine|zelensky|xi jinping|netanyahou|netanyahu|starmer|merz|meloni|erdogan|modi|lula|von der leyen|macron|carney")),
    "Partis": ("france", rule(r"partis? politiques?|rassemblement national|extreme droite|extreme gauche|lfi|la france insoumise|parti socialiste|les republicains|renaissance|ecologistes|parti communiste|reconquete|le pen|bardella|melenchon|retailleau|lisnard|presidentielle|municipales|legislatives|la gauche|la droite|candidat\w*")),
    "Gouvernement": ("france", rule(r"gouvernement|conseil des ministres|ministres?|premier ministre|matignon|elysee|macron|president de la republique|assemblee nationale|senat|projet de loi|loi|budget|49\.3|remaniement|reforme|prefets?|decret")),
    "Manifestations": ("france", rule(r"manifest(?:ation|ations|ants?|antes?|er|ent)|mobilisations?|mobilises?|rassemblements?(?! national)|mouvement social|emeutes?|blocages?|cortege")),
    "Parlement et lois": ("france", rule(r"propositions? de (?:loi|resolution)|commission d'enquete|deputes?|senateurs?|conseil constitutionnel")),
    "Grèves": ("france", rule(r"greves?|grevistes?|preavis|debrayages?|intersyndicale|syndicats?|cgt|cfdt")),
}

# Thèmes donnés par la source elle-même, sans règle sur les mots.
GIVEN = {"Économie française": ("economie", "france"), "Finances publiques": ("economie", "france"), "Grandes entreprises": ("economie",),
         "Projets de textes": ("france",), "Rapports publics": ("france",), "Droits et démarches": ("france",)}
ORDER = [*THEMES, *GIVEN]


def sections(kinds: set[str]) -> list[str]:
    return sorted({s for t in kinds for s in (GIVEN[t] if t in GIVEN else (THEMES[t][0],))})


FRANCE = rule(r"france|francais\w*|paris|macron|elysee|matignon|hexagone|marseille|lyon|guyane|mayotte|corse|nouvelle-caledonie|martinique|guadeloupe")
# Lieu ou acteur principal : la clé sert à regrouper un même événement et à retrouver une analyse (articles en anglais).
PLACES = {
    "cuba": r"cuba\w*|havane|havana", "ukraine": r"ukrain\w*|kiev|kyiv|zelensky\w*", "russie": r"russ\w+|moscou|moscow|kremlin|poutine|putin",
    "gaza": r"gaza|hamas|palestin\w*|cisjordanie", "israel": r"israel\w*|netanyahou|netanyahu", "iran": r"iran\w*|teheran|tehran",
    "liban": r"liban\w*|lebanon|lebanese|hezbollah|beyrouth", "syrie": r"syri\w*|damas", "yemen": r"yemen\w*|houthis?", "chine": r"chin(?:e|a|ois\w*|ese)|pekin|beijing|xi jinping",
    "taiwan": r"taiwan\w*|taipei", "coree": r"corees?|coreen\w*|korean?|pyongyang|seoul", "japon": r"japon\w*|japan\w*|tokyo", "inde": r"inde|india\w*|indien\w*|new delhi|modi",
    "pakistan": r"pakistan\w*", "afghanistan": r"afghan\w*|talibans?", "venezuela": r"venezuel\w*|maduro|caracas", "mexique": r"mexi\w+", "bresil": r"bresil\w*|brazil\w*|lula",
    "groenland": r"groenland\w*|greenland\w*", "turquie": r"turqu\w+|turkey|turkish|erdogan", "allemagne": r"allem\w+|german\w*|berlin|merz", "royaume-uni": r"royaume-uni|britanni\w+|britain|british|londres|starmer",
    "italie": r"itali\w*|meloni", "espagne": r"espagn\w*|spain|spanish", "pologne": r"polo(?:gne|nais\w*)|poland|polish", "finlande": r"finland\w*|finnish", "soudan": r"soudan\w*|sudan\w*",
    "congo": r"congo\w*|rdc", "haiti": r"haiti\w*", "colombie": r"colombi\w*", "serbie": r"serb\w*", "somalie": r"somali\w*", "irak": r"irak\w*|iraq\w*",
    "france": r"france|francais\w*|french|macron|elysee", "etats-unis": r"etats-unis|etats-unien\w*|americain\w*|u\.s\.|trump\w*|maison-blanche|white house|washington|congres",
    "canada": r"canad\w*|ottawa|carney|quebec\w*|ontario|alberta|manitoba|saskatchewan|montreal|toronto|colombie-britannique",
}
PLACES = {k: rule(v) for k, v in PLACES.items()}
BROAD = {"etats-unis", "canada", "france"}  # trop fréquents pour réunir deux articles à eux seuls
STOP = set("""le la les un une des du de d l et ou a au aux en dans sur sous par pour avec sans ce cet cette ces son sa ses leur leurs il elle ils elles on nous vous
que qui quoi dont est sont ete etre ont avoir fait faire plus moins tres pas ne n s se si y c qu j m t apres avant entre vers chez contre comme mais donc car
face quand comment pourquoi quel quelle quels quelles tout tous toute toutes deux trois selon encore deja aussi peut veut doit va vont annee annees jour jours""".split())


def stems(text: str) -> set[str]:
    """Significant words cut to six letters: enough to bring « frappes » and « frappé » together."""
    return {w[:6].rstrip("s") for w in re.findall(r"[a-z0-9]{3,}", plain(text)) if w not in STOP}


def places(text: str) -> list[str]:
    text = plain(text)
    found = [(m.start(), k) for k, p in PLACES.items() if (m := p.search(text))]
    return [k for _, k in sorted(found)]


def themes(title: str, zone: str) -> list[str]:
    text, where = plain(title), places(title)
    abroad = any(p not in ("france", "canada") for p in where)
    french = bool(FRANCE.search(text)) or (zone == "france" and not any(p != "france" for p in where))
    kept = []
    for name, (section, pattern) in THEMES.items():
        if not pattern.search(text):
            continue
        if section == "international" and not (abroad or zone == "monde"):
            continue
        if section == "france" and not french:
            continue
        kept.append(name)
    return kept


def when(entry: Any) -> datetime | None:
    stamp = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime.fromtimestamp(calendar.timegm(stamp), timezone.utc) if stamp else None


def parse(content: bytes, feed: tuple, now: datetime) -> list[dict[str, Any]]:
    name, _, _, zone, lang = feed
    items = []
    for e in feedparser.parse(content).entries:
        title = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", e.get("title") or ""))).strip()
        link, at = (e.get("link") or "").strip(), when(e)
        if not title or not link.startswith("https://") or not at or not now - KEEP < at <= now + timedelta(minutes=10):
            continue
        if lang == "fr" and name == "Commission européenne" and re.search(r"\b(?:the|of|and|by|on)\b", title.lower()):
            continue  # communiqué pas encore traduit
        kept = themes(title, zone)
        if name in ("BCE", "Réserve fédérale"):
            kept = ["Banques centrales"]
        if kept:
            author = (e.get("author") or "").strip() if name == "The Conversation" else ""  # demandé par la licence
            items.append({"titre": title, "lien": link, "source": name, "date_utc": at.isoformat(timespec="seconds"), "themes": kept,
                          **({"auteur": author.split(",")[0]} if author else {}), **({"langue": "anglais"} if lang == "en" else {})})
    return items


def sec_results(now: datetime) -> list[dict[str, Any]]:
    """Quarterly results filed at the SEC by large companies (item 2.02). The French title is ours."""
    companies, items = actualites._sec_sizes().get("cik", {}), []
    for e in feedparser.parse(actualites._sec_get(actualites.SEC_FEED).content).entries:
        found, at = re.match(r"8-K - (.+?) \((\d+)\)", e.get("title") or ""), when(e)
        if not found or not at or "2.02" not in (e.get("summary") or "") or found[2].lstrip("0") not in {str(c).lstrip("0") for c in companies}:
            continue
        name = re.sub(r"(?i),? (?:inc|corp|co|ltd|plc|corporation)\b\.?.*$", "", found[1]).strip()
        items.append({"titre": f"{name.title() if name.isupper() else name} publie ses résultats (document officiel)", "lien": e.get("link"),
                      "source": "SEC", "date_utc": at.isoformat(timespec="seconds"), "themes": ["Résultats d'entreprises"], "langue": "anglais"})
    return items


MONTHS = ("janvier", "fevrier", "mars", "avril", "mai", "juin", "juillet", "aout", "septembre", "octobre", "novembre", "decembre")
KEY_FIGURES = rule(r"prix a la consommation|inflation|climat des affaires(?! dans)|climat de l'emploi|chomage|emploi salarie|pib|produit interieur brut|croissance|"
                   r"dette publique|production manufacturiere|consommation des menages|confiance des menages|creations d'entreprises|prix des logements|salaires|defaillances|deficit")
LARGE = rule(r"totalenergies|lvmh|hermes|l'oreal|loreal|airbus|sanofi|schneider|bnp paribas|axa|safran|vinci|air liquide|essilor\w*|danone|saint-gobain|kering|engie|orange|"
             r"societe generale|credit agricole|capgemini|michelin|legrand|pernod ricard|thales|renault|stellantis|stmicroelectronics|veolia|publicis|bouygues|carrefour|accor|"
             r"dassault \w+|eurofins\w*|edenred|unibail\w*|arcelormittal|teleperformance|alstom|worldline|eiffage|rexel|bureau veritas|getlink|air france\w*|ubisoft\w*|atos|"
             r"casino\w*|lagardere|vivendi|canal\+?|valeo|forvia|euronext|edf|orano|sncf|la poste|adp|aeroports de paris|fdj\w*|soitec|biomerieux|ipsen|sodexo|amundi|klepierre")


def french_day(text: str) -> datetime | None:
    found = re.search(rf"\b(\d{{1,2}})(?:er)? ({'|'.join(MONTHS)}) (20\d\d)", plain(text))
    return datetime(int(found[3]), MONTHS.index(found[2]) + 1, int(found[1]), 11, tzinfo=timezone.utc) if found else None


def clean(text: Any) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", str(text or "")))).strip()


def official(name: str, title: str, link: str, at: datetime | None, theme: str, now: datetime, day_only: bool = False) -> list[dict[str, Any]]:
    link = re.sub(r"^http://", "https://", link or "")
    if not title or not at or not link.startswith("https://") or not now - KEEP_OFFICIAL < at <= now + timedelta(hours=12 if day_only else 0, minutes=10):
        return []
    return [{"titre": title, "lien": link, "source": name, "date_utc": min(at, now).isoformat(timespec="seconds"), "themes": [theme], **({"jour": True} if day_only else {})}]


def fetch(url: str, **options: Any) -> requests.Response:
    resp = requests.get(url, headers=AGENT | options.pop("headers", {}), timeout=20, **options)
    resp.raise_for_status()
    return resp


def entries(url: str) -> list[Any]:
    found = feedparser.parse(fetch(url).content).entries
    if not found:
        raise ValueError("flux vide")
    return found


def insee(now: datetime) -> list[dict[str, Any]]:
    """Only the short-term figures that move the economic news, not the hundreds of tables."""
    return [i for e in entries(INSEE) if re.match(r"(?:en|au|a la fin|forte|nouvelle|entre) ", plain(clean(e.title))) and KEY_FIGURES.search(plain(clean(e.title)))
            for i in official("Insee", clean(e.title), e.link, when(e), "Économie française", now)]


def debates(now: datetime) -> list[dict[str, Any]]:
    wanted = rule(r"projets? de (?:loi|decret|ordonnance)|debat public|consultation citoyenne|assises|etats generaux")
    return [i for e in entries(VP_DEBATES) if wanted.search(plain(clean(e.title)))
            for i in official("Vie publique", clean(e.title), e.link, when(e), "Projets de textes", now, day_only=True)]


def reports(now: datetime) -> list[dict[str, Any]]:
    """The file starts with the latest reports: its first 200 kB are enough."""
    with requests.get(VP_REPORTS, headers=AGENT | {"Range": "bytes=0-200000"}, timeout=20, stream=True) as resp:
        resp.raise_for_status()
        text = resp.raw.read(200_001, decode_content=True).decode("utf-8", "ignore")
    items, decoder, at = [], json.JSONDecoder(), text.find("{")
    while at >= 0:
        try:
            r, end = decoder.raw_decode(text, at)
        except ValueError:
            break  # le dernier rapport est coupé
        day = datetime.fromisoformat(f"{r['mise_en_ligne'] or r['date_diffusion']}T11:00:00+00:00")
        items += official("Vie publique", clean(r["titre"]), re.sub(r"\?.*$", "", r["url"]), day, "Rapports publics", now, day_only=True)
        at = text.find("{", end)
    if at < 0 and not items and len(text) < 1000:
        raise ValueError("fichier vide")
    return items


PUBLIC_LIFE = rule(r"election\w*|presidentielle|procuration|vote|ce qui change|reglementation|loi|decret|reforme|impots?|retraites?|prime|smic|allocations?|budget|gouvernement|greve|nouveautes")


def service_public(now: datetime) -> list[dict[str, Any]]:
    """Changes of rules and elections only: practical advice (sales, school calendars) is left out."""
    found = re.findall(r'<a\s+href="(https://www\.service-public\.gouv\.fr/particuliers/actualites/A\d+)"[^>]*>(.*?)</a>(.{0,400})', fetch(SERVICE_PUBLIC).text, flags=re.S)
    if not found:
        raise ValueError("page changée")
    return [i for link, title, after in found if PUBLIC_LIFE.search(plain(clean(title))) for i in official("Service Public", clean(title), link, french_day(clean(after)), "Droits et démarches", now, day_only=True)]


def assembly(now: datetime) -> list[dict[str, Any]]:
    items = [i for e in entries(AN_PRESS) for i in official("Assemblée nationale", clean(e.title), e.link, when(e), "Parlement et lois", now)]
    return items + [i for e in entries(AN_TEXTS) for i in official("Assemblée nationale", clean(e.title), e.link, when(e), "Parlement et lois", now, day_only=True)]


def council(now: datetime) -> list[dict[str, Any]]:
    """This feed has no date: the date of the decision, written in its title, is used."""
    return [i for e in entries(COUNCIL) if "communique de presse" in plain(clean(e.title))
            for i in official("Conseil constitutionnel", clean(e.title), e.link, french_day(clean(e.title)), "Parlement et lois", now, day_only=True)]


def auditors(now: datetime) -> list[dict[str, Any]]:
    local = re.compile(r"\([^)]+\)\s*$|^(?:commune|communaute|syndicat|departement|region|centre (?:hospitalier|departemental|communal)|controle coordonne|sas|sem|metropole|ville)\b")
    return [i for e in entries(AUDITORS) if not local.search(plain(clean(e.title)))
            for i in official("Cour des comptes", clean(e.title), e.link, when(e), "Finances publiques", now)]


def companies(now: datetime) -> list[dict[str, Any]]:
    """Regulated news of large French companies, without the weekly declarations on their own shares."""
    routine = rule(r"actions propres|rachats? d'actions|droits de vote|contrat de liquidite|mise a disposition|document d'enregistrement|assemblee generale|autres communiques|informations privilegiees")
    since = (now - KEEP).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = fetch(COMPANIES, params={"limit": 100, "order_by": "uin_dat_amf desc", "where": f"informationdeposee_inf_lng_inf=\"Français\" and uin_dat_amf>date'{since}' and not startswith(sous_type_d_information,\"Acquisition\") and not startswith(sous_type_d_information,\"Total\")",
            "select": "uin_dat_amf,identificationsociete_iso_nom_soc,informationdeposee_inf_tit_inf,url_de_recuperation"}).json()["results"]
    items = []
    for r in rows:
        title, firm = clean(r["informationdeposee_inf_tit_inf"]), clean(r["identificationsociete_iso_nom_soc"])
        if not LARGE.search(plain(firm)) or routine.search(plain(title)):
            continue
        if not _shares_word(firm, title):
            title = f"{re.sub(r'(?i) (?:se|sa|s\\.a\\.|sca|nv)$', '', firm).title()} : {title}"
        kind = "Résultats d'entreprises" if THEMES["Résultats d'entreprises"][1].search(plain(title)) or re.search(r"\bresultats?\b|rapport financier", plain(title)) else "Grandes entreprises"
        items += official("Sociétés cotées (DILA)", title, r["url_de_recuperation"], datetime.fromisoformat(r["uin_dat_amf"]), kind, now)
    return items


def _shares_word(firm: str, title: str) -> bool:
    return any(len(w) > 2 and w in plain(title) for w in re.findall(r"[a-z0-9]+", plain(firm)))


HOURLY_JOBS = (("Insee", insee), ("Vie publique", debates), ("Vie publique", reports), ("Service Public", service_public), ("Assemblée nationale", assembly),
               ("Conseil constitutionnel", council), ("Cour des comptes", auditors), ("Sociétés cotées (DILA)", companies))


def read(feed: tuple, now: datetime) -> list[dict[str, Any]]:
    resp = requests.get(feed[1], headers=AGENT, timeout=15)
    resp.raise_for_status()
    if not feedparser.parse(resp.content).entries:
        raise ValueError("flux vide")
    return parse(resp.content, feed, now)


def group(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """One box per event: close titles, or the same place at war on the same days."""
    items = sorted(items, key=lambda i: i["date_utc"], reverse=True)
    words = [stems(i["titre"]) for i in items]
    count = Counter(w for s in words for w in s)
    weight = {w: math.log(1 + len(items) / n) for w, n in count.items()}
    norm = [sum(weight[w] ** 2 for w in s) ** .5 or 1 for s in words]
    where = [next((p for p in places(i["titre"]) if p not in BROAD), None) for i in items]  # lieu principal
    boxes: list[list[int]] = []
    for n, item in enumerate(items):
        best, target = 0.0, None
        for box in boxes:
            for o in box:
                gap = abs(datetime.fromisoformat(items[o]["date_utc"]) - datetime.fromisoformat(item["date_utc"]))
                if gap > timedelta(hours=48) or item["source"] in ("SEC", "Service Public") or "langue" in item or (item["source"] in OFFICIAL) != (items[o]["source"] in OFFICIAL):
                    continue
                score = sum(weight[w] ** 2 for w in words[n] & words[o]) / (norm[n] * norm[o])
                war = "Guerre et frappes" in item["themes"] and "Guerre et frappes" in items[o]["themes"]
                if where[n] and where[n] == where[o] and war:
                    score += .3
                elif where[n] and where[o] and where[n] != where[o]:
                    score -= .15  # deux pays différents : rarement le même événement
                if score > best:
                    best, target = score, box
        if target is not None and best >= .34:
            target.append(n)
        else:
            boxes.append([n])
    return [[items[n] for n in box] for box in boxes]


ANALYSIS_THEMES = {"droits de douane": "Droits de douane", "guerre": "Guerre et frappes", "sanctions": "Diplomatie", "chef d'État": "Chefs d'État", "banque centrale": "Banques centrales"}


def link_key(url: str) -> str:
    return re.sub(r"[?#].*$", "", re.sub(r"^https?://(?:www\.)?", "", url or "")).replace("/detail/en/", "/detail/fr/").rstrip("/").lower()


def find_analysis(box: list[dict[str, Any]], rows: list[dict[str, str]]) -> str | None:
    """Date of our latest analysis of the same article, else of the same place and theme less than 24 hours apart."""
    links = {link_key(i["lien"]) for i in box}
    where = {p for i in box for p in places(i["titre"])} - BROAD
    kinds = {t for i in box for t in i["themes"]}
    at = [datetime.fromisoformat(i["date_utc"]) for i in box]
    for r in sorted(rows, key=lambda r: r["date_utc"], reverse=True):
        if r["lien"] and link_key(r["lien"]) in links:
            return r["date_utc"]
    for r in sorted(rows, key=lambda r: r["date_utc"], reverse=True):
        day = datetime.fromisoformat(r["date_utc"])
        slug = re.sub(r"[-_/+%]", " ", re.sub(r"^https?://[^/]+", "", r["lien"]))
        kind = ANALYSIS_THEMES.get(r["annonce"].removeprefix("nouvelle imprévue : "))
        if kind in kinds and where & (set(places(slug)) - BROAD) and min(abs(day - a) for a in at) < timedelta(hours=24):
            return r["date_utc"]
    return None


def build(previous: dict[str, Any] | None = None, analyses: list[dict[str, str]] = (), now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    last = {s["nom"]: s for s in (previous or {}).get("sources", [])}
    fresh = lambda n: last.get(n, {}).get("ok") and datetime.fromisoformat(last[n].get("lu_utc", "2000-01-01T00:00:00+00:00")) > now - HOURLY
    jobs = [(f[0], lambda f=f: read(f, now)) for f in FEEDS] + [("SEC", lambda: sec_results(now))] + [(n, lambda j=j: j(now)) for n, j in HOURLY_JOBS if not fresh(n)]
    state: dict[str, dict[str, Any]] = {n: last[n] for n in OFFICIAL if fresh(n)}
    items = {i["lien"]: i for box in (previous or {}).get("cases", []) for i in box["articles"]
             if datetime.fromisoformat(i["date_utc"]) > now - (KEEP_OFFICIAL if i["source"] in OFFICIAL else KEEP)}  # un flux en panne ne vide pas la page
    with ThreadPoolExecutor(6) as pool:
        results = [(name, pool.submit(job)) for name, job in jobs]
        for name, future in results:
            try:
                for i in future.result():
                    old = items.get(i["lien"])
                    if old:  # le même article dans deux flux
                        i["themes"] = [t for t in ORDER if t in {*old["themes"], *i["themes"]}]
                    items[i["lien"]] = i
                state[name] = {"nom": name, "ok": state.get(name, {"ok": True})["ok"], "lu_utc": now.isoformat(timespec="seconds")}
            except Exception:  # le détail n'est jamais publié
                state[name] = {"nom": name, "ok": False, "lu_utc": now.isoformat(timespec="seconds")}
    unique = {(i["source"], plain(i["titre"])): i for i in sorted(items.values(), key=lambda i: i["date_utc"])}  # republié : le plus récent
    boxes = []
    for box in group(list(unique.values()))[:MAX_BOXES]:
        kinds = {t for i in box for t in i["themes"]}
        found = find_analysis(box, list(analyses))
        boxes.append({"rubriques": sections(kinds), "themes": [t for t in ORDER if t in kinds],
                      **({"analyse_utc": found} if found else {}), "articles": box})
    return {"releve_utc": now.isoformat(timespec="seconds"), "sources": list(state.values()), "cases": boxes}


def write(analyses: list[dict[str, str]] = (), path: Path = PATH) -> dict[str, Any]:
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = None
    report = build(previous, analyses)
    path.parent.mkdir(exist_ok=True)
    draft = path.with_suffix(".tmp")  # arrêté en pleine écriture, le passage garde l'ancien fichier entier
    draft.write_text(json.dumps(report, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    draft.replace(path)
    return report


def main() -> None:
    history = PATH.parent.parent / "historique" / "signaux.csv"
    rows = []
    if history.exists():
        with history.open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
    write(rows)


if __name__ == "__main__":
    main()
