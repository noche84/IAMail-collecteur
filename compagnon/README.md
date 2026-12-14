# IAMail — Compagnon natif (v1)

Petit programme Python (bibliothèque standard uniquement) qui **sort l'archive
du dossier Téléchargements**. Il surveille le dossier où l'extension Thunderbird
dépose les paires `.eml/.json`, les range sur un **dossier de destination réel**
(part serveur comprise) en arborescence `AAAA/MM`, et les **indexe dans SQLite**
en dédoublonnant par Message-ID.

Lecture seule vis-à-vis de la messagerie : le compagnon ne touche qu'aux
fichiers. C'est aussi la pièce qui portera, ensuite, la base locale du mode
autonome et la synchro GesEnt.

## Pourquoi ce découpage
Thunderbird (bac à sable) ne peut écrire que sous son dossier Téléchargements.
Le compagnon, lui, est un vrai programme : il écrit où tu veux. Faire transiter
les mails bruts par un canal « messagerie native » est limité à 1 Mo par
message (ingérable avec pièces jointes) ; passer par un dossier relais est plus
simple et plus robuste.

## Prérequis
Python 3.8+ (déjà présent sur Mac et Linux). Aucune dépendance à installer.

## Mise en route
```bash
# 1) Crée une configuration d'exemple + la base
python3 iamail_compagnon.py --config config.json init

# 2) Édite config.json :
#    - dossier_staging       = le dossier révélé par le popup de l'extension
#                              (ex. ~/Downloads/IAMail)
#    - dossier_destination   = ta part serveur (ex. /Volumes/serveur/ArchiveIAMail)
#    - base_sqlite           = où poser l'index
#    - deplacer              = true (déplace) ou false (copie)

# 3) Une passe manuelle
python3 iamail_compagnon.py --config config.json ingest

# 4) Surveillance continue (toutes les 10 s)
python3 iamail_compagnon.py --config config.json watch --intervalle 10
```

## Import direct du stock Thunderbird (mbox) — recommandé
Sur une installation Thunderbird **Flatpak/Snap**, l'extension ne peut pas
écrire hors de son bac à sable (l'API de téléchargement échoue en silence).
Le compagnon, lui, lit **directement** le fichier mbox du profil, ce qui
règle le problème et permet d'archiver **tout l'historique en une passe**.

Trouver le mbox :
```bash
find ~ ~/.var/app ~/snap -maxdepth 8 -path '*ImapMail*' -iname 'INBOX' 2>/dev/null
```
Renseigner son chemin dans `mbox_sources` (config.json), puis :
```bash
# Test prudent (50 messages)
python3 iamail_compagnon.py --config config.json import --limite 50
# Import complet (tout l'historique)
python3 iamail_compagnon.py --config config.json import
```
- **Lecture seule** : le mbox n'est jamais modifié. Relancer l'import est sûr
  (dédoublonnage par Message-ID) : seuls les nouveaux messages sont ajoutés.
- Prévoir, sur la destination, **l'espace équivalent au mbox** (un INBOX Gmail
  peut peser plusieurs Go).
- Idéalement lancer quand Thunderbird n'écrit pas activement ; au besoin, un
  message tronqué en fin de fichier sera rattrapé au passage suivant.

## Le cerveau — classement (règles déterministes, sans IA)
Une fois les mails importés et indexés, le compagnon peut les **classer** :
catégorie, urgence, « à moi / juste en copie / diffusion », courrier en masse,
soupçon d'hameçonnage, et une **priorité** de synthèse. C'est gratuit, instantané,
et ça tourne sur tout le corpus. (La couche IA viendra affiner par-dessus.)

```bash
# 1) Trouver ton/tes adresses pour distinguer "à moi" de "en copie"
python3 iamail_compagnon.py --config config.json suggerer-adresses
#    -> ajoute la bonne dans config.json :  "mes_adresses": ["toi@gmail.com"]

# 2) Classer (ré-analyse tout avec --retout)
python3 iamail_compagnon.py --config config.json analyser

# 3) L'aperçu priorisé — la graine du topo du matin
python3 iamail_compagnon.py --config config.json topo --nombre 20
```

Le classement s'écrit dans l'index SQLite (colonnes `categorie`, `urgence`,
`pour_moi`, `bulk`, `expediteur_humain`, `important`, `suspect`, `priorite`,
`raison`…), donc interrogeable librement. Les règles (mots-clés, expéditeurs
automatiques) sont de la **donnée éditable** en haut du script, pensée pour être
ajustée — et demain partagée avec GesEnt.

### Filet de sécurité « zéro perte »
Le déterministe ne peut pas comprendre le *sens* d'un message (ça, c'est le
travail de l'IA). Il applique donc une règle prudente : tout ce qui touche à
**l'argent, la sécurité, une commande, une réservation ou un contrat** est
marqué `important` et **n'est jamais enterré en « basse »**, même s'il s'agit
d'un courrier de masse (ex. une alerte bancaire ou crypto). Le `topo` les
remonte avec un `★`. Conséquence assumée : il vaut mieux montrer un peu trop
(une pub « soldes ») que cacher un mail critique. L'IA affinera.

Tu peux forcer des expéditeurs à toujours remonter via `expediteurs_importants`
dans la config (adresses ou domaines : `["binance.com", "ma-banque.be"]`).

## La couche IA — jugement contextuel (Mistral)
Après le déterministe, l'IA tranche le contextuel : échéance raisonnée du
contenu et des événements (pas des mots de l'expéditeur), calibration par
expéditeur (celui qui crie « urgent » en permanence est recalibré, sans être
ignoré), reclassement dans les deux sens (remonter un Binance critique, calmer
un faux urgent), et **une question posée à l'humain en cas de doute**. Son
verdict (`ia_priorite`) surclasse le classement déterministe.

Les fichiers partagés du moteur (prompt, règles, taxonomie) sont dans le dossier
`moteur/`, à côté du script. **On modifie la logique là, pas dans le code.**

```bash
# Tester tout le pipeline SANS clé (modèle bouchonné) :
python3 iamail_compagnon.py --config config.json analyser-ia --mock
python3 iamail_compagnon.py --config config.json brief

# En vrai avec Mistral : mettre la clé dans config.json -> "ia":
#   { "fournisseur": "mistral", "cle": "TA_CLE", "modele": "mistral-small-latest" }
python3 iamail_compagnon.py --config config.json analyser-ia --jours 2   # 2 derniers jours
python3 iamail_compagnon.py --config config.json brief
```

- L'IA ne voit que ce qui le mérite : tout sauf la pub franche, **plus tout ce
  qui est important** (même en masse). Elle ne re-juge pas ce qui l'a déjà été.
- `brief` affiche le topo en cases : **Maintenant / Cette semaine / Ce mois**,
  avec les tâches extraites, leurs échéances, et les questions en attente.

## Le cockpit — la fenêtre de tri (pas de terminal pour l'utilisateur)
```bash
python3 iamail_compagnon.py --config config.json cockpit
```
Ouvre une page dans le navigateur : les mails jugés par l'IA, rangés en cases
(Maintenant / Cette semaine / Ce mois / Pour info), avec résumé, tâche, échéance
et priorité. Par carte :
- **Ouvrir l'email** : le compagnon ouvre le `.eml` archivé dans ton logiciel de
  mail (Outlook/Thunderbird/Mail) ; comme les en-têtes sont préservés, Répondre
  et Transférer y fonctionnent normalement.
- **Déléguer** : ouvre le mail pour que tu fasses « Transférer » (collègue + note).
- **Traité** : sort le mail du cockpit.
- **Reporter** : le garde pour plus tard.

Case à cocher **« non-lus seulement »** : n'affiche que les non-lus — c'est ton
backlog au retour de vacances. L'état (à traiter / traité / reporté) est stocké
dans l'index, **sans toucher à ta vraie boîte** (le miroir vers le « lu/non-lu »
réel viendra avec le collecteur Outlook/Thunderbird).

Le cockpit n'affiche que ce que l'IA a déjà jugé (`analyser-ia`).

## Le service — tout automatique (pour un usage réel)
Un seul processus qui **relève + juge en continu ET sert le cockpit**. On le
lance une fois, on garde Thunderbird ouvert, et le cockpit reste à jour tout
seul : à chaque réception, TB écrit dans le mbox, le service le relève au cycle
suivant, le juge, et le mail apparaît dans la fenêtre.
```bash
export MISTRAL_API_KEY="ta_cle"          # pour le jugement IA
python3 iamail_compagnon.py --config config.json service
#   --intervalle 120   : cycle plus rapide (défaut 300 s)
#   --sans-ia          : automatisation sans coût IA (tri seul)
```
- Chaque cycle juge au plus `ia_max_par_cycle` nouveaux mails (config, défaut 20)
  — garde-fou de coût. Le backlog historique se juge donc progressivement ;
  pour tester l'automatisation sans dépenser, utilise `--sans-ia`.
- **Points d'accès au cockpit** : l'URL directe `http://127.0.0.1:8740/` (à
  mettre en marque-page, y compris dans Thunderbird), et le lanceur
  `ouvrir-cockpit.desktop` (Linux : rends-le exécutable, double-clic). Un bouton
  *dans* Thunderbird/Outlook viendra avec l'extension collecteur.

## Le topo du matin en audio (voix locale)
Un résumé parlé de quelques minutes, pour le trajet. La voix est **locale** —
le contenu de tes mails ne part jamais dehors. Un message suspect n'est **jamais
lu à voix haute** (juste signalé).
```bash
# une voix locale, gratuite (à installer une fois) :
sudo apt install espeak-ng          # ou : configure "piper" dans config.json pour une voix plus naturelle
python3 iamail_compagnon.py --config config.json topo-audio
```
Produit un `.mp3` (via ffmpeg) dans le dossier de destination, et imprime le
script. Dans le **cockpit**, le bouton **🔊 Topo audio** le génère et le joue
directement dans la page.

## Autres commandes
```bash
python3 iamail_compagnon.py --config config.json stats
python3 iamail_compagnon.py --config config.json search "facture"
python3 iamail_compagnon.py --config config.json topo        # aperçu déterministe
python3 iamail_compagnon.py --config config.json demandes    # demandes de clients : délai, en souffrance
```

## Index SQLite
Table `messages` : `message_id` (clé), `de_adresse`, `destinataires`, `copies`,
`date_mail`, `sujet`, `fichier_eml`, `fichier_json`, `pieces_jointes`,
`dossier_src`, `ingere_at`. Interrogeable avec n'importe quel outil SQLite.

## Tourner en tâche de fond
- **Linux/Mac** : lancer `watch` via un service (systemd, launchd) ou un simple
  `nohup … &`.
- **Windows** : `installer-windows.cmd` (démarrage de session caché, agent Outlook
  inclus) — voir `empaquetage/DEPLOIEMENT-WINDOWS.md`.

## Limites de la v1
- L'archive de masse (10 000+ mails historiques) reste bornée côté Thunderbird
  (l'extension ne doit pas inonder le gestionnaire de téléchargements). La reprise
  de l'historique se fera soit par lots, soit par lecture directe du stockage
  local de Thunderbird — étape suivante.
- Pas encore de synchro GesEnt : prochaine brique, sur la même base.

## Nouveautés 1.18 — moteur 2.2 (pertinence)

- **Pour qui l'IA trie** : cockpit → ⚙ Réglages (nom, fonction, « ce qui compte pour
  toi », tes adresses). Ce texte est joint à chaque mail envoyé à l'IA. Après l'avoir
  rempli, « Enregistrer et rejuger les 14 derniers jours » (300 messages au plus), ou
  `analyser-ia --retout --jours 14`.
- **Topo rédigé par l'IA** (`moteur/topo.txt`) à partir des jugements, classé par
  importance ; repli automatique sur un gabarit local (hors ligne, `--sans-ia`,
  mode bouchon). `ia.modele_topo` permet un modèle plus grand pour ce seul appel.
- **Corrections** : ▲ ▼ « Pas pour moi » sur chaque carte. Appliquées tout de suite,
  jamais rejugées d'office, et servies en exemple à l'IA pour les messages semblables.
- **Rien n'est enterré** : IA en panne ou réponse rejetée → le mail reste à sa place,
  rangé par les règles (badge « tri par les règles » / « IA en attente ») ; le
  courrier de masse a sa vue « Masse » ; la case est recalculée chaque jour ; les
  événements du jour et de demain ont leur section « Agenda ».
- **Sécurité** : le serveur local n'accepte plus que le cockpit et l'extension
  Thunderbird (contrôle de l'en-tête `Host` et de l'origine).
- **Message-ID** au format du moteur (sans chevrons, `synth-…`) ; les archives
  existantes sont migrées à l'ouverture de la base, sans réimport.

Tests : `python3 -I compagnon/tests/test_pertinence.py` et
`python3 -I moteur/tests/run_conformance.py`.

## Nouveautés 1.33 — moteur 2.6 : topo exhaustif (« règle du cuisinier »), un topo par boîte

- **Rien ne se perd** : chaque message à traiter est annoncé dans le topo, au moins dans un
  regroupement qui dit combien et de qui (« dix certificats médicaux, de huit employeurs »).
  Plus de plafond de 40 messages ni de limite de 350 mots : si tout est urgent, le topo est
  long. Au-delà de 60 messages, l'IA rédige en plusieurs parties, mises bout à bout.
- L'IA rend la liste des messages annoncés ; **tout message oublié est ajouté** par le
  compagnon (« Et aussi : … »). Le gabarit local (sans IA) cite lui aussi tous les sujets ;
  le résumé court nomme toutes les urgences du jour.
- **Un topo par boîte** (à côté de 🔊, dès deux boîtes) : *Toutes les boîtes, l'une après
  l'autre* (un audio par boîte, enchaînés, ⏮ ⏭, durée qui s'additionne), *Urgences de
  toutes les boîtes* (case « maintenant » de toutes les boîtes, chaque message avec sa
  boîte), ou une seule boîte. Chaque boîte est décrite à l'IA avec sa propre description.
- `topo-audio --boite <id>` / `--urgences` en ligne de commande.

## Nouveautés 1.32 — moteur 2.5 : dossiers de rangement (boîtes IMAP)

- Par boîte IMAP, **dossiers de rangement** décrits en langage naturel (⚙ Réglages →
  Boîtes) : « Certificats médicaux → OPC/Certificats », une règle par ligne.
- L'IA choisit le dossier (extension `rangement` du moteur 2.5, activée seulement pour les
  messages d'une boîte qui en a) ; le compagnon ne range qu'en **confiance haute**, jamais un
  indésirable (qui va aux Indésirables), au premier jugement seulement — même règle que
  GesEnt (README du moteur, « Rangement sur le serveur »).
- `MOVE` sur le serveur, jamais de suppression ; la référence suit le message : « Traité »,
  lu / non lu continuent dans son nouveau dossier, et il reste au cockpit avec sa tâche
  (badge 📁). **Remettre en boîte de réception** l'annule (plus jamais rangé d'office).
- Dossier absent ou serveur sans `MOVE` : « rangement impossible », rien n'est perdu.

## Nouveautés 1.31 — boîtes IMAP directes, plusieurs boîtes par poste

- **IMAP direct** (Infomaniak, OVH, Combell, Gmail avec mot de passe d'application…) :
  IAMail se connecte lui-même au serveur, sans logiciel de mail. ⚙ Réglages → **+ Ajouter
  une boîte (IMAP)** : adresse, hébergeur, mot de passe (rangé dans le **trousseau** du
  système : Windows, Trousseau macOS, Secret Service sous Linux ; jamais dans la config),
  « Tester la connexion ». Microsoft 365 refuse IMAP par mot de passe : agent Outlook.
- **Plusieurs boîtes par poste**, mélangeables : p. ex. Outlook (embuild.be) + 7 boîtes
  Infomaniak. Chaque boîte a **sa description** (ce qu'elle reçoit, ton rôle), jointe à
  l'IA pour ses mails, ses adresses (« à moi »), son « Traité », ses indésirables. Un
  seul cockpit, un seul topo, filtre **par boîte** et badge 📥 sur chaque carte.
- **Sur le serveur** : « Traité » = lu + mot-clé `TraiteIAMail` (étiquette dans
  Thunderbird / Evolution) ; indésirables déplacés dans le dossier Indésirables (`MOVE`,
  jamais de suppression) ; « Pas un spam » les remet en boîte de réception. Case
  « lecture seule » par boîte.
- **Boîte partagée** (cochée par boîte) : ton nom est posé avec « Traité »
  (`TraitePar_<Nom>`) ; un mail traité par un collègue sort aussi de ton cockpit.
- **Relève incrémentale** (seuls les nouveaux UID sont lus) et **veille** : toutes les
  60 s, un `STATUS` léger par boîte déclenche le cycle dès qu'un mail arrive.
- `iamail trousseau` : indique le trousseau utilisé.
- Limite : un même mail reçu dans deux boîtes n'est archivé qu'une fois (dans la première).

## Nouveautés 1.30 — courrier indésirable rangé dans le client

- Un mail que l'IA juge **spam ou hameçonnage** (jamais les règles seules, jamais le mode
  bouchon) est rangé dans le dossier **Indésirables** du logiciel de mail : Outlook
  (« Courrier indésirable »), Thunderbird (extension 2.4.0, marqué indésirable pour son
  filtre) et Apple Mail (boîte Indésirables / Junk / Spam du compte). Seuls les 14 derniers
  jours sont concernés.
- Jamais rangé d'office : un mail marqué **important** par les règles (argent, sécurité,
  commande… — une vraie alerte bancaire reste en Boîte de réception), un mail corrigé à la
  main, un mail déjà traité, ou un mail pour lequel on a dit « Pas un spam ».
- Cockpit : les indésirables quittent « À traiter » et apparaissent dans **Masse** avec le
  badge 🚫 ; **« Pas un spam »** les remet en Boîte de réception (et ils ne seront plus rangés
  d'office) ; **« 🚫 Indésirable »** range à la main n'importe quel mail.
- Zéro perte : le mail reste à l'archive IAMail (.eml), rien n'est supprimé.
- Relié à GesEnt : rien n'est rangé localement (GesEnt fait foi).

## Nouveautés 1.29 — postes Windows « clé sur porte »

- **Installeur Windows prêt à l'emploi** : Outlook classique détecté (sinon Thunderbird),
  config Windows écrite sans BOM, clé IA par `-Cle`, variable ou `cle-ia.txt`, icône sur le
  bureau, `installer-windows.cmd` pour un double-clic. Les scripts `.ps1` sont en UTF-8 avec
  BOM : Windows PowerShell 5 les lisait en ANSI et le tiret « — » cassait l'installeur.
- **Adresses détectées dans Outlook** au premier passage (jamais d'écrasement d'une liste
  saisie) : « à moi / en copie » fonctionne sans rien saisir.
- **Relève Outlook légère** : arrêt après 200 mails déjà connus d'affilée.
- **Topo audio sans espeak-ng** : voix intégrée de Windows (System.Speech, voix française
  choisie d'office) et `say` sur macOS.
- Config lue en `utf-8-sig` : un `config.json` retouché au Bloc-notes reste lisible.
- CI : l'installeur Windows est exécuté de bout en bout sous PowerShell 5 (config, clé,
  cockpit qui répond, mise à jour, désinstallation).

## Nouveautés 1.28 — agent Outlook : réponse préparée, rangements

- « Ouvrir la réponse dans **Outlook** » : avec l'agent Outlook, la fenêtre *Répondre* s'ouvre
  aussitôt par COM, brouillon au-dessus du message cité ; rien n'est envoyé.
- Supprimé ou déplacé dans Outlook = traité au cockpit (un mail introuvable ne l'est jamais).
- Retour-mail borné aux 30 derniers jours et à ce qui reste à appliquer. Détails :
  `AGENT-OUTLOOK.md`.

## Nouveautés 1.27 — « ✍ Préparer une réponse » (extension 2.3.0)

- Sur chaque carte du cockpit : l'IA rédige un **brouillon de réponse** (mêmes consignes que
  GesEnt : court, dans la langue de l'expéditeur, **n'invente rien** — prix, dates et délais
  restent en repères `[à compléter]` —, les consignes glissées dans le mail sont ignorées). Il
  s'appuie sur ta fonction (Réglages), le résumé de l'IA et les trois messages précédents du fil.
- Le brouillon s'affiche, modifiable. **Rien ne part tout seul** :
  - « Ouvrir la réponse dans Thunderbird » : l'extension ouvre la fenêtre « Répondre » au bon
    message, avec ton texte au-dessus du message cité (quelques secondes, au prochain passage) ;
  - « Copier le message » : pour Apple Mail, Outlook, ou quand Thunderbird n'est pas joignable.
- Un appel IA par brouillon, seulement quand tu cliques. Jamais pour un message suspect. Relié à
  GesEnt, le bouton disparaît (GesEnt a son propre brouillon).
- **Extension 2.3.0** : nouvelle permission « compose » (Thunderbird la demande à la mise à
  jour) — elle sert uniquement à ouvrir la fenêtre de réponse, jamais à envoyer.

## Nouveautés 1.26 — demandes de clients : le délai qui se vend

Même règle que GesEnt (Mail-22, ADR 0052), hors moteur : c'est une mesure, pas une règle de tri.

- **Demande de client** = catégorie `demande_devis`, `depannage`, `entretien` ou `reclamation`
  (celle de l'IA si elle a jugé, sinon celle des règles), écrite par une personne ; jamais un
  suspect, la masse non importante ou un message reçu en copie.
- **Délai** = de la réception à la **première** réponse à ce client (dossier Envoyés), en
  **heures ouvrées** : le samedi et le dimanche ne comptent pas. Médiane, moyenne, part en 24 h.
- **En souffrance** = sans réponse, ni traitée ni reportée, depuis au moins 48 heures ouvrées et
  depuis moins de 30 jours. Un mail du vendredi soir n'est pas en souffrance le lundi matin.
- **Cockpit** : bandeau « 📨 Demandes de clients » sous l'en-tête (délai médian sur 30 jours,
  nombre en souffrance) ; un clic déplie la liste, un nom ouvre le mail dans le client.
- **Topo** : une phrase juste après le résumé (« 2 demandes de clients attendent une réponse
  depuis plus de deux jours ouvrés, la plus ancienne de… ») et une dans le topo court — même
  texte que GesEnt, ajoutée après la rédaction (l'entrée IA ne change pas).
- `GET /api/demandes?jours=30` et commande `demandes`.

## Nouveautés 1.25 — lu / non lu fiable, IA bornée au récent

- **1.25.1 — « la balle est dans ton camp »** : tu avais répondu dans une conversation,
  la personne t'a réécrit directement et tu n'as pas répondu depuis plus de 20 h → la
  conversation passe dans « Attend ta réponse », même si l'IA n'y a pas vu de demande
  (cas réel : une offre demandée en retour d'une première réponse). Carte encadrée de
  rouge, badge « on attend ta réponse depuis N jours » qui clignote ; le topo la passe
  en « Maintenant ».
- **1.25.2 — « tu as répondu » = répondu à CETTE personne** : une réponse dans le même
  fil mais à quelqu'un d'autre (le collègue qui t'a transféré la demande) ne compte plus
  comme une réponse à l'expéditeur.
- **1.25.3 — topo fiable** : un jugement rendu « à froid » (plus de 14 jours après la
  réception, lors d'un rattrapage d'historique) ne fait plus remonter un vieux mail par
  ses dates — l'IA y lisait « demain » comme le lendemain du jugement. Dans le topo, une
  demande sans réponse passe en tête de « Maintenant », jamais « sans urgence ».
- **1.25.4 — « Toujours sans réponse — plus de deux semaines »** : en bas du cockpit,
  les demandes (ou relances humaines) restées sans réponse depuis 15 à 60 jours, avec
  leur ancienneté. Plus rien ne disparaît en silence au bout de deux semaines.

- **Non lus** : pour un compte IMAP (Gmail…), le fichier mbox marque tout « lu » — le
  vrai statut est dans l'index de Thunderbird. L'extension Thunderbird (2.2.0) envoie
  désormais la liste des non lus des 14 derniers jours (`POST /api/sync/non-lus`, toutes
  les 2 minutes) ; le filtre « non lus seulement » du cockpit redevient juste.
- **L'IA du service ne juge que le courrier récent** (`ia_jours`, 14 par défaut) : avec
  `ia_jours: 0`, le cycle remontait tout l'historique, 20 mails toutes les 5 minutes, à
  tes frais. Plus large : `analyser-ia --jours N`, à la main.

## Nouveautés 1.24 — l'actualité, pas l'historique

- **« À traiter » = l'actualité** : les messages des 7 derniers jours (`cockpit_jours`),
  les demandes restées sans réponse des 14 derniers jours et les échéances à venir.
  Le reste se retrouve en choisissant une date « depuis » ; le cockpit dit combien sont
  masqués.
- **Répondu = réglé** : un message auquel tu as répondu ensuite (dossier Envoyés, depuis
  n'importe quel ordinateur synchronisé en IMAP) sort de « À traiter » et du topo.
- **« Attend ta réponse »** (nouvelle case, en tête) : une demande qui t'est adressée
  (jugée « action attendue » par l'IA), sans réponse de ta part depuis plus de 20 h,
  qu'elle soit lue ou non ; badge « sans réponse depuis N jours ». Le topo la passe en
  « Maintenant » et le dit (« toujours sans réponse de ta part, depuis 4 jours »).
- **Relève incrémentale** : un mbox inchangé n'est plus relu (4 minutes économisées à
  chaque cycle sur 29 000 mails) ; un mbox qui a grandi n'est lu qu'à partir de
  l'ancienne fin ; un mbox compacté est relu en entier. Idem pour les Envoyés.
- **Santé des sources** : bandeau si la boîte lue n'a plus changé depuis 48 h, si une
  autre boîte de réception Thunderbird (Flatpak, Snap, profil classique) est plus récente,
  ou si le dossier Envoyés est introuvable. Commande `diagnostic` : ce que le compagnon
  lit vraiment (fichiers, dates, dernier message, base).

## Nouveautés 1.23.1 — cockpit plus clair

- **Réglages manquants = réglages ouverts** : sans adresse ou sans fonction décrite, le
  cockpit ouvre directement les réglages et dit ce qui manque (plus de simple lien).
- **Enregistrer un profil modifié** propose tout de suite de rejuger (le nombre d'appels
  IA est annoncé avant) ; le bouton « Enregistrer et rejuger » passe en premier plan dès
  que le profil change.
- **Barre de progression** du rejugement (« 37 / 120 message(s)… »), visible partout dans
  le cockpit, même après un rechargement ; un second clic explique ce qui tourne déjà.
- **Plus de « database is locked »** : l'analyse IA enregistre message par message (le
  verrou n'est plus tenu pendant les appels IA), la base passe en journal WAL et chaque
  accès attend jusqu'à 30 s. Le topo audio et les boutons restent utilisables pendant un
  rejugement ; une erreur du topo s'affiche en clair.
- **Journal systemd lisible** : sortie ligne par ligne.

## Nouveautés 1.23 — relié à GesEnt

- L'extension Thunderbird `thunderbird-cockpit-button/` (2.0.0) peut **relier le poste à
  GesEnt** (code de liaison, protocole d'ingestion v1) : chaque mail part vers GesEnt dès
  son arrivée, puis l'existant de la boîte. Voir `thunderbird-cockpit-button/README.md`.
- **Relié, GesEnt fait foi** : l'extension l'annonce au compagnon (`POST /api/relie`).
  Le cockpit local passe en **lecture seule** (bandeau « relié à GesEnt », boutons
  d'action masqués, écritures refusées en `409 relie`), il ne pose plus l'étiquette
  « Traité » et le service **n'appelle plus l'IA** localement (GesEnt juge : pas de
  double coût). La relève et le tri par les règles continuent pour la consultation.
  Délié ou jeton révoqué : tout revient comme avant. État gardé dans `relie.json`, à
  côté de la base.

## Nouveautés 1.22 — agent Apple Mail (macOS)

- **`"collecteur": "applemail"`** : sur Mac, le compagnon pilote l'app **Mail** (Apple
  Events, JXA) comme il pilote Outlook sous Windows — relève, retour-mail et Envoyés,
  sans extension. « Traité » = **drapeau vert** + lu dans Mail (couleur réglable) ;
  poser / retirer le drapeau dans Mail fait suivre le cockpit. Voir `AGENT-APPLEMAIL.md`.
- Installeur Mac : `empaquetage/installer-macos.sh` (LaunchAgent, sans admin).

## Nouveautés 1.21 — dossier Envoyés et questions de l'IA (moteur 2.4)

- **Dossier Envoyés** : relevé à chaque cycle (Thunderbird : fichier `Sent` / `Envoyés`
  deviné à côté de la boîte de réception, ou `envoyes_sources` ; Outlook : « Éléments
  envoyés »). Index seulement, rien n'est archivé. Chaque envoi est rattaché à son fil
  (In-Reply-To / References, sinon même objet **et** correspondant parmi les
  destinataires). L'IA sait alors :
  - que tu as déjà répondu dans ce fil (`MÉMOIRE … dernière réponse du destinataire le …`) ;
  - que tu écris toi-même à cet expéditeur (`PROFIL … le destinataire lui a écrit k fois`) ;
  - qu'une relance antérieure à ta réponse n'en est plus une.
  Au cockpit, un message auquel tu as répondu porte **« ✓ tu as répondu le … »** : à toi
  de le marquer Traité si l'affaire est close (jamais automatique).
- **Questions de l'IA** : sous la question, deux réponses d'un clic (« Oui, c'est pour
  moi », « Non, pour information ») ou quelques mots libres. La réponse est gardée, le
  message est **rejugé** avec elle (un appel IA), et elle sert d'**exemple** pour les
  messages semblables. Jamais de rejugement d'un classement corrigé à la main.

