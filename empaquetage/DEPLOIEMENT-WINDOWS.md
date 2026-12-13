# Déployer IAMail sur les postes Windows (Outlook classique)

Fiche pour installer IAMail chez les collègues. Aucun droit administrateur, aucun accès au
tenant Microsoft 365 : le compagnon lit Outlook **déjà ouvert sur le poste**, en tant que
l'utilisateur.

## 0. Une fois, avant la tournée

1. Sur GitHub, onglet **Actions → « Exécutables » → Run workflow**, version
   `v1.29.0` (ou la suivante). Attendre la coche verte : la release est créée.
2. Télécharger depuis la release, dans un même dossier (clé USB ou partage réseau) :
   `iamail-windows-x64.exe`, `installer-windows.ps1`, `installer-windows.cmd`,
   `config.exemple.json`, `desinstaller-windows.ps1`.
3. Facultatif : un fichier `cle-ia.txt` dans ce dossier, contenant **la clé Mistral** (une
   seule ligne). L'installeur la reprend sur chaque poste. Sans clé : tri par les règles
   seules (pas de résumés ni de topo rédigé).
   ⚠ Ce fichier donne l'accès à ta clé : partage en lecture limitée, ou clé USB.

## 1. Sur chaque poste (2 minutes)

1. Session du collègue ouverte, **Outlook classique ouvert**.
2. Double-clic sur `installer-windows.cmd`.
   - Il détecte Outlook classique → collecteur `outlook`.
   - Il crée `%LOCALAPPDATA%\IAMail\config.json` (archive dans `%USERPROFILE%\IAMail\Archive`).
   - Il démarre le compagnon caché, l'ajoute au démarrage de session, pose l'icône
     **« Cockpit IAMail »** sur le bureau, et ouvre le cockpit dans le navigateur.
3. Au **premier passage** (quelques secondes), le compagnon lit les adresses du compte
   Outlook et les enregistre : rien à saisir.
4. Le cockpit ouvre les **⚙ Réglages** : remplir avec le collègue sa **fonction** et ce qui
   compte pour lui (clients, chantiers, personnes prioritaires, ce qui ne le concerne pas).
   C'est ce texte qui rend le tri pertinent. Enregistrer.
5. Premier import : toute la Boîte de réception est archivée une fois (quelques minutes sur
   une grosse boîte, Outlook reste utilisable). L'IA ne juge que les **14 derniers jours**.

Popup Outlook « un programme tente d'accéder à vos informations » : l'antivirus n'est pas
reconnu par Outlook. Cocher « Autoriser l'accès pendant 10 minutes » ne suffit pas à long
terme → vérifier que l'antivirus du poste est à jour (Defender suffit).

## 2. Vérifier sur le premier poste (avant d'enchaîner)

- [ ] Le cockpit liste les mails récents, avec les bonnes cases « à moi » / « en copie ».
- [ ] « Traité » au cockpit → dans Outlook, catégorie verte **« Traité IAMail »** + lu.
- [ ] Poser/retirer cette catégorie dans Outlook → le cockpit suit au cycle suivant (5 min).
- [ ] Supprimer ou déplacer un mail dans Outlook → il sort du cockpit (il reste archivé).
- [ ] « ✍ Préparer une réponse » → « Ouvrir la réponse dans Outlook » ouvre la fenêtre Répondre, rien
      n'est envoyé.
- [ ] Topo audio : la voix française de Windows lit le topo.
- [ ] « 🚫 Indésirable » sur une pub → elle part dans « Courrier indésirable » d'Outlook ;
      « Pas un spam » (vue Masse) → elle revient en Boîte de réception.

Problème : le journal du compagnon n'est pas visible (lancé caché) ; pour voir ce qu'il
dit, fermer le processus `iamail.exe` dans le Gestionnaire des tâches puis lancer dans un
terminal : `%LOCALAPPDATA%\IAMail\iamail.exe --config %LOCALAPPDATA%\IAMail\config.json service`.

## 3. Cas particuliers

- **Nouvel Outlook** (une personne) : il ne se pilote pas (pas de COM). L'installeur le
  signale. Repasser à Outlook classique (bascule « Nouvel Outlook » en haut à droite →
  désactivée), puis relancer `installer-windows.cmd`.
- **Thunderbird** sous Windows : détecté si Outlook classique est absent ; installer en plus
  l'extension `.xpi` de la release pour le retour « Traité ».
- **Forcer** une source ou des adresses :
  `powershell -ExecutionPolicy Bypass -File installer-windows.ps1 -Source outlook -Adresses prenom.nom@embuild.be`

## 4. Mises à jour et retrait

- Mettre à jour : poser le nouvel `iamail-windows-x64.exe` dans le dossier et relancer
  `installer-windows.cmd` (config, base et archive gardées).
- Retirer : `desinstaller-windows.ps1` (config, base et archive gardées ; à supprimer à la
  main si voulu : `%LOCALAPPDATA%\IAMail` et `%USERPROFILE%\IAMail`). Aucun mail n'est
  jamais supprimé dans Outlook.
