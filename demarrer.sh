#!/bin/zsh
# Installe et démarre le lancement automatique (sans droits administrateur).
set -e
DIR=${0:A:h}; LABEL=com.veille-bourse.lanceur; PLIST=~/Library/LaunchAgents/$LABEL.plist
mkdir -p "$DIR/journal" ~/Library/LaunchAgents
launchctl bootout gui/$UID/$LABEL 2>/dev/null && sleep 2 || true
cat > "$PLIST" <<X
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array>
    <string>$DIR/.venv/bin/python</string><string>$DIR/lanceur.py</string>
  </array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>StartInterval</key><integer>300</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$DIR/journal/launchd.log</string>
  <key>StandardErrorPath</key><string>$DIR/journal/launchd.log</string>
</dict></plist>
X
plutil -lint -s "$PLIST"
launchctl bootstrap gui/$UID "$PLIST"
echo "Lancement automatique démarré. Journal : $DIR/journal/veille.log"
