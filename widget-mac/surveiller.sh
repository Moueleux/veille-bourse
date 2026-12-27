#!/bin/zsh
# Lancé une fois à chaque ouverture de session : ouvre Übersicht, puis vérifie son moteur toutes les 5 minutes.
# Il le relance seulement si l'application est ouverte mais bloquée ; quittée volontairement, elle reste fermée.
APP=tracesOf.Uebersicht
repond() { curl -s -o /dev/null --max-time 5 http://127.0.0.1:41416/ }
numero() { pgrep -u $UID -f '^/Applications/[^ ]*bersicht.app/Contents/MacOS/' }
ouvrir() {
  pkill -u $UID -f '^(/bin/zsh )?/Applications/[^ ]*bersicht.app/Contents/Resources/.*server.js'  # moteur resté d'un arrêt brutal
  for essai in 1 2 3; do
    open -g -b $APP
    sleep 6
    [[ -n "$(numero)" ]] && return
  done
}
[[ -n "$(numero)" ]] || ouvrir
while sleep ${INTERVALLE:-300}; do
  [[ -n "$(numero)" ]] || continue
  repond || { sleep 10; repond } && continue
  kill $(numero) 2>/dev/null
  sleep 3
  ouvrir
done
