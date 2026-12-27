#!/bin/zsh
# Installe ou met à jour le widget et son lancement à l'ouverture du Mac.
# Retirer : ./installer.sh retirer
cd "${0:A:h}"
LABEL=com.veille-bourse.widget
PLIST=~/Library/LaunchAgents/$LABEL.plist
DOSSIER=$(ls -d ~/Library/Application\ Support/*bersicht/widgets)
launchctl bootout gui/$UID/$LABEL 2>/dev/null
if [[ "$1" == retirer ]]; then
  rm -f "$PLIST" "$DOSSIER/veille-bourse.jsx"
  echo "Widget retiré. Übersicht peut être supprimé avec : brew uninstall --cask ubersicht"
  exit 0
fi
cmp -s veille-bourse.jsx "$DOSSIER/veille-bourse.jsx" || cp veille-bourse.jsx "$DOSSIER/"
cat > "$PLIST" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$LABEL</string>
<key>ProgramArguments</key><array><string>/bin/zsh</string><string>${PWD}/surveiller.sh</string></array>
<key>RunAtLoad</key><true/>
</dict></plist>
P
plutil -lint -s "$PLIST" && launchctl bootstrap gui/$UID "$PLIST" && echo "Widget installé, lancé à chaque ouverture du Mac."
