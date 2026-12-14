#!/usr/bin/env bash
# Construit l'exécutable autonome IAMail pour Linux (aucun Python requis ensuite).
# À lancer SUR une machine Linux : bash empaquetage/construire-linux.sh
set -e
python3 -m pip install --quiet --upgrade keyring
cd "$(dirname "$0")/../compagnon"
python3 -m PyInstaller --noconfirm --onefile --name iamail \
  --add-data "../moteur:moteur" \
  --hidden-import collecteur_imap --hidden-import collecteur_applemail \
  --hidden-import keyring --hidden-import keyring.backends.SecretService \
  --hidden-import secretstorage --hidden-import jeepney \
  --hidden-import collecteur_outlook \
  iamail_compagnon.py
echo
echo "✅ Exécutable : $(cd .. && pwd)/compagnon/dist/iamail"
echo "   Teste-le :  ./dist/iamail --config config.json service"
