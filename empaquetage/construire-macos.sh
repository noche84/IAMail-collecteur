#!/usr/bin/env bash
# Exécutable autonome IAMail pour macOS. À lancer SUR un Mac (build non croisé).
set -e
python3 -m pip install --quiet --upgrade keyring
cd "$(dirname "$0")/../compagnon"
python3 -m PyInstaller --noconfirm --onefile --name iamail \
  --add-data "../moteur:moteur" \
  --hidden-import collecteur_imap --hidden-import collecteur_applemail \
  --hidden-import keyring --hidden-import keyring.backends.macOS \
  iamail_compagnon.py
echo "✅ Exécutable : $(cd .. && pwd)/compagnon/dist/iamail"
