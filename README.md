# Veille bourse

Projet d'étude : repérer les annonces qui peuvent faire bouger les marchés, les faire analyser par des IA (Gemini, Qwen et GPT-OSS, les deux dernières via Groq) et noter les signaux quand au moins deux sur trois sont d'accord. **Aucun argent réel, aucun conseil en investissement.**

- Site : https://moueleux.github.io/veille-bourse/
- Passage automatique prévu toutes les 5 minutes (lancé par cron-job.org, avec l'horaire de GitHub en secours).
- Page « Actualité » : information seulement, sans pari, sans notification et sans IA. Elle affiche le titre, la source, l'heure et le lien, et uniquement pour des sources dont les conditions le permettent.
- « Alerte info » : une notification sans pari quand au moins 4 sites, avec 3 formulations différentes, rapportent le même événement grave et nouveau. Une seule par événement ; celles de la nuit (23 h à 7 h) partent à 7 h. Ces événements passent aussi en premier pour l'analyse.
- Actifs : bitcoin, ether, or, et toute grande ou moyenne action américaine ou française (symbole, société, taille, volume et cours vérifiés).
- Règles : accord d'au moins deux IA sur trois, annonce de 15 minutes maximum, statut « trop tard » si le cours a déjà dépassé la limite d'entrée.
- Une source donne des signaux seulement si son retard médian est de 15 minutes au plus, sur au moins 10 annonces. GDELT est exclu des signaux et sert aux études hors délai. Alpaca aussi : ses actualités arrivent par lots toutes les 30 minutes et portent l'heure du lot, pas celle de la publication (retard médian réel d'environ 2 h 36, contrôlé sur 10 articles).
- Chaque analyse est vérifiée après 1 heure, 1 jour et 3 jours : [`historique/reussite.json`](historique/reussite.json).
- Résultats : [`historique/signaux.csv`](historique/signaux.csv). Les cours, prévisions, chiffres et titres de presse n'y figurent pas, car ils appartiennent à leurs sources.
- La base complète est conservée chiffrée dans la branche `etat`.

## Widget Mac

Avec [Übersicht](https://tracesof.net/uebersicht/) (gratuit) : `widget-mac/installer.sh`. Pour le retirer : `widget-mac/installer.sh retirer`.

## Sources

Calendrier : [ShowMyTrades](https://showmytrades.com/tools/economic-calendar), [biquote](https://biquote.io). Sociétés américaines : [SEC](https://www.sec.gov/search-filings). Actualité boursière : [Alpaca](https://alpaca.markets/). Presse mondiale : [The GDELT Project](https://www.gdeltproject.org/). Flux officiels : Fed, BCE, Maison-Blanche, USTR, département de la Défense des États-Unis, Commission européenne, Conseil de l'UE, gouvernement britannique (Open Government Licence), Kremlin (CC BY 4.0), VOA, NVIDIA. Cours : Yahoo Finance via yfinance. Graphique des cours sur le site : module officiel de TradingView, chargé dans le navigateur du visiteur ; la prévision est un schéma sans prix.

Page « Actualité » : Radio-Canada, The Conversation, Basta!, Observatoire des multinationales, Voxeurop, Global Voices, Élysée, Commission européenne, BCE, Réserve fédérale, SEC, Insee, Vie publique, Service Public, Assemblée nationale, Conseil constitutionnel, Cour des comptes et communiqués des sociétés cotées (DILA). franceinfo, Le Monde et Le Figaro : simples liens vers leur site.

## Utiliser sa propre copie

Secrets à créer dans GitHub : `GEMINI_API_KEY`, `GROQ_API_KEY`, `ETAT_CLE` (clé Fernet), `NTFY_SUJET` (nom secret du canal [ntfy](https://ntfy.sh/) pour les notifications). Facultatifs : `SEC_CONTACT` (adresse e-mail demandée aux robots par la SEC), `ALPACA_KEY` et `ALPACA_SECRET`. Tests hors ligne : `python -m unittest`.
