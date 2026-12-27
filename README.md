# Veille bourse

Projet d'étude : repérer les annonces qui peuvent faire bouger les marchés, les faire analyser par des IA (Gemini, Groq, et Mistral si son API est accessible) et noter les signaux quand au moins deux sur trois sont d'accord. **Aucun argent réel, aucun conseil en investissement.**

- Site : https://moueleux.github.io/veille-bourse/
- Passage automatique prévu toutes les 5 minutes (lancé par cron-job.org, avec l'horaire de GitHub en secours).
- Actifs : bitcoin, ether, or, et toute grande ou moyenne action américaine ou française (symbole, société, taille, volume et cours vérifiés).
- Règles : accord d'au moins deux IA sur trois, annonce de 15 minutes maximum, statut « trop tard » si le cours a déjà dépassé la limite d'entrée.
- Résultats : [`historique/signaux.csv`](historique/signaux.csv). Les cours, prévisions, chiffres et titres de presse n'y figurent pas, car ils appartiennent à leurs sources.
- La base complète est conservée chiffrée dans la branche `etat`.

## Widget Mac

Avec [Übersicht](https://tracesof.net/uebersicht/) (gratuit) : `widget-mac/installer.sh`. Pour le retirer : `widget-mac/installer.sh retirer`.

## Sources

Calendrier : [ShowMyTrades](https://showmytrades.com/tools/economic-calendar), [biquote](https://biquote.io). Presse mondiale : [The GDELT Project](https://www.gdeltproject.org/). Flux officiels : Fed, BCE, Maison-Blanche, USTR, département de la Défense des États-Unis, Commission européenne, Conseil de l'UE, gouvernement britannique (Open Government Licence), Kremlin (CC BY 4.0), VOA, NVIDIA. Cours : Yahoo Finance via yfinance.

## Utiliser sa propre copie

Secrets à créer dans GitHub : `GEMINI_API_KEY`, `GROQ_API_KEY`, `MISTRAL_API_KEY` (facultatif), `ETAT_CLE` (clé Fernet), `NTFY_SUJET` (nom secret du canal [ntfy](https://ntfy.sh/) pour les notifications). Tests hors ligne : `python -m unittest`.
