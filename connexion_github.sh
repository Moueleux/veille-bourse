#!/bin/zsh
# À lancer une seule fois : connecte GitHub, crée le dépôt public vide et y range les clés en secrets.
set -e
cd "${0:A:h}"
command -v gh >/dev/null || { echo "Installation de l'outil officiel GitHub (gh)…"; brew install gh; }
gh auth status -h github.com >/dev/null 2>&1 || gh auth login -h github.com -p https -w -s workflow
gh auth status -h github.com 2>&1 | grep -q workflow || gh auth refresh -h github.com -s workflow
REPO="$(gh api user -q .login)/veille-bourse"
gh repo view "$REPO" >/dev/null 2>&1 || gh repo create "$REPO" --public --description "Veille automatique des annonces de marché (projet d'étude, aucun argent réel)"
grep -q '^ETAT_CLE=' .env || .venv/bin/python -c "
from cryptography.fernet import Fernet
s=open('.env').read(); open('.env','a').write(('' if s.endswith('\n') else '\n')+'ETAT_CLE='+Fernet.generate_key().decode()+'\n')"
grep -q '^NTFY_SUJET=' .env || .venv/bin/python -c "
import secrets
open('.env','a').write('NTFY_SUJET=veille-'+''.join(secrets.choice('abcdefghjkmnpqrstuvwxyz23456789') for _ in range(14))+'\n')"
for K in GEMINI_API_KEY GROQ_API_KEY MISTRAL_API_KEY ETAT_CLE NTFY_SUJET; do
  .venv/bin/python -c "
import sys; from dotenv import dotenv_values
sys.stdout.write((dotenv_values('.env').get('$K') or '').strip())" | gh secret set "$K" -R "$REPO"
done
echo; echo "C'est bon : dépôt $REPO prêt. Reviens dans la conversation et écris « connecté »."
