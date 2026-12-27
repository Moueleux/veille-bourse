#!/bin/zsh
# Affiche le nom secret du canal de notifications (à ne partager avec personne).
cd "${0:A:h}"
SUJET=$(sed -n 's/^NTFY_SUJET=//p' .env)
echo "Nom du canal à saisir dans l'application ntfy : $SUJET"
echo "Sur ce Mac : la page du canal s'ouvre, clique sur « Subscribe » puis autorise les notifications."
open "https://ntfy.sh/$SUJET"
