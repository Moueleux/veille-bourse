#!/bin/zsh
# Range un réglage dans .env et dans les secrets GitHub, sans jamais l'afficher.
#   ./reglage.sh sec      adresse e-mail de contact demandée par la SEC
#   ./reglage.sh alpaca   clé et secret du compte Alpaca de simulation
set -e
cd "${0:A:h}"
export PATH="/opt/homebrew/bin:$PATH"
REPO="$(git remote get-url origin | sed -E 's#.*github.com[:/]##; s#\.git$##')"
ranger() {  # nom ; la valeur arrive par l'entrée, jamais dans la ligne de commande
  local valeur="$(cat)"
  print -rn -- "$valeur" | gh secret set "$1" -R "$REPO" >/dev/null
  print -rn -- "$valeur" | .venv/bin/python -c "
import sys; from dotenv import set_key
set_key('.env', '$1', sys.stdin.read())"
}
case "$1" in
  sec)
    read -r "MAIL?Adresse e-mail de contact pour la SEC : "
    [[ "$MAIL" =~ '^[A-Za-z0-9._+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$' ]] || { echo "Cette adresse n'est pas valable. Relance la commande."; exit 1; }
    print -rn -- "$MAIL" | ranger SEC_CONTACT
    echo "C'est bon : adresse enregistrée. Reviens dans la conversation et écris « adresse faite »." ;;
  alpaca)
    read -rs "CLE?Colle la clé (Key), puis Entrée (rien ne s'affiche) : "; echo
    read -rs "SECRET?Colle le secret (Secret), puis Entrée (rien ne s'affiche) : "; echo
    [[ "$CLE" =~ '^[A-Za-z0-9]{16,}$' && "$SECRET" =~ '^[A-Za-z0-9/+]{30,}$' ]] || { echo "La clé ou le secret semble incomplet. Relance la commande."; exit 1; }
    print -rn -- "$CLE" | ranger ALPACA_KEY
    print -rn -- "$SECRET" | ranger ALPACA_SECRET
    echo "C'est bon : clé Alpaca enregistrée. Reviens dans la conversation et écris « alpaca fait »." ;;
  *) echo "Usage : ./reglage.sh sec  ou  ./reglage.sh alpaca"; exit 1 ;;
esac
