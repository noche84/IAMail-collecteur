# Agent Outlook (Windows) — collecteur pour les collègues

Pour les postes sous **Outlook classique**. Contrairement à Thunderbird (qui exige une
extension), Outlook s'automatise en **COM** : le compagnon **est** l'agent, en un seul
processus. Il fait tout, sans que le collègue voie Python ni le terminal :

- **Relève** : lit la Boîte de réception via Outlook (déjà authentifié localement),
  reconstruit chaque mail en `.eml` standard (+ garde le `.msg` natif comme coffre-fort),
  l'archive et l'indexe. Le classement (déterministe + IA) est **le même moteur** que
  partout ailleurs.
- **Retour-mail** (bidirectionnel, en direct) : « Traité » dans le cockpit → **catégorie
  « Traité IAMail » + lu** sur le mail dans Outlook ; et si le collègue pose/retire cette
  catégorie, ou supprime/déplace le mail dans Outlook, le cockpit suit. Lire un mail ne le
  traite jamais.

Aucun enregistrement d'application dans le tenant, aucun droit administrateur : COM agit
en tant que l'utilisateur sur son Outlook local (conforme à la contrainte GDPR / Bruxelles).

## Activer

Rien à éditer : `installer-windows.cmd` (ou `installer-windows.ps1`) détecte Outlook
classique, écrit une config Windows prête (`"collecteur": "outlook"`, archive dans
`%USERPROFILE%\IAMail\Archive`, base dans `%LOCALAPPDATA%\IAMail`) et pose le démarrage
automatique **caché**. Au premier passage, les adresses du compte (`mes_adresses`) sont lues
dans Outlook et enregistrées ; une liste déjà saisie n'est jamais écrasée. Pas à pas pour
les postes : `empaquetage/DEPLOIEMENT-WINDOWS.md`.

Réglages utiles dans `%LOCALAPPDATA%\IAMail\config.json` : `outlook_dossiers` (vide = Boîte
de réception ; sinon `["Compte/Dossier", …]`).

Relève : la boîte est parcourue du plus récent au plus ancien ; après 200 mails déjà connus
d'affilée, le cycle s'arrête (le premier passage, lui, archive toute la boîte).

## Construire

`empaquetage\construire-windows.ps1` installe `pyinstaller` + `pywin32` et produit
`compagnon\dist\iamail.exe` (agent Outlook inclus).

## Architecture (pour GesEnt / maintenance)

- `collecteur_outlook.py` : adaptateur COM **mince** (pywin32, importé seulement au
  besoin) + **cœur pur testable** (`construire_eml`, `message_id_depuis`,
  `decisions_retour`, `lire_mailitem`). Le cœur est testé sans Outlook (faux `MailItem`).
- Chaque mail Outlook devient un `.eml` standard → **tout le pipeline en aval est
  identique** à Thunderbird (analyse, extrait, IA, cockpit). Aucun code spécifique en aval.
- `source_type='outlook'`, `source_ref=EntryID` : pour retrouver l'item et faire le
  retour-mail. Message-ID réel (PR_INTERNET_MESSAGE_ID), `synth-…` si absent.
- Adresses SMTP réelles, y compris expéditeurs/destinataires **Exchange** (type `EX` →
  `GetExchangeUser().PrimarySmtpAddress`).

## À valider sur un poste réel

Le cœur logique est testé, mais le code **COM** (relève, catégories, lecture/écriture)
ne peut être exercé que sur une machine **Windows + Outlook**. Comme pour l'extension
Thunderbird à ses débuts, prévoir **un ou deux allers-retours** pour ajuster les détails
de l'Object Model (variantes de version d'Outlook, comptes Exchange vs IMAP). Points à
vérifier en premier : la relève remonte bien les mails (Message-ID, SMTP, To/Cc), la
catégorie « Traité IAMail » apparaît au clic « Traité », et la suppression/déplacement
dans Outlook sort le mail du cockpit.

## Corrigé en 1.18 (toujours à valider sur un poste réel)

- COM initialisé dans le fil du service (`CoInitialize`) : sans cela la relève en
  arrière-plan échouait.
- Les **invitations et réponses de réunion** (`IPM.Schedule.Meeting.*`) sont relevées.
- Les en-têtes `Reply-To`, `List-Unsubscribe`, `List-Id`, `Precedence` sont repris
  des en-têtes de transport : détection du courrier de masse et de l'hameçonnage
  comme sous Thunderbird.
- Un mail déjà relevé (EntryID connu) n'est plus relu à chaque cycle.

## Corrigé en 1.28 (toujours à valider sur un poste réel)

- **Supprimé ou déplacé dans Outlook = traité** au cockpit, comme sous Thunderbird : le mail
  est dans les Éléments supprimés, ou dans un dossier qui n'est pas relevé. Il reste à
  l'archive (zéro perte). Un mail **introuvable** (Outlook fermé, hors ligne, suppression
  définitive) n'est jamais pris pour un rangement : il reste à traiter.
- `appliquer_retour` n'interroge plus que les mails des **30 derniers jours** et ceux dont
  l'état n'est pas encore appliqué (au lieu de toute la boîte à chaque cycle).
- **« ✍ Préparer une réponse »** : « Ouvrir la réponse dans Outlook » ouvre tout de suite la
  fenêtre *Répondre* (`MailItem.Reply()` + `Display`), brouillon au-dessus du message cité
  (HTML ou texte selon le format de la réponse). Jamais `Send` : l'utilisateur envoie lui-même.

Points à vérifier en premier sur un poste : `Parent.StoreID/EntryID` d'un mail déplacé (boîtes
Exchange en mode mis en cache), et l'avertissement de sécurité d'Outlook sur l'accès au corps
(`HTMLBody`) si l'antivirus n'est pas reconnu.

## Ajouté en 1.30 (à valider sur un poste réel)

- **Courrier indésirable** : spam/hameçonnage jugé par l'IA → `Move` vers « Courrier
  indésirable » (`olFolderJunk`) ; « Pas un spam » → Boîte de réception. `Move` rend un nouvel
  EntryID, gardé en `source_ref`. Un mail rangé ainsi n'est pas compté comme « traité ».

Reste à faire : le **client GesEnt** (protocole v1 : appairage, lots `.msg` + `champs`,
synchro « Traité » par collecteur), comme l'extension Thunderbird 2.x.

