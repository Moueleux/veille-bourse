#!/bin/zsh
# Arrête tout et retire le lancement automatique. Les données et le journal sont gardés.
LABEL=com.veille-bourse.lanceur
launchctl bootout gui/$UID/$LABEL 2>/dev/null
rm -f ~/Library/LaunchAgents/$LABEL.plist
for i in {1..10}; do launchctl print gui/$UID/$LABEL >/dev/null 2>&1 || { echo "Lancement automatique arrêté."; exit 0; }; sleep 1; done
echo "Le lanceur est encore actif : réessaie dans une minute."; exit 1
