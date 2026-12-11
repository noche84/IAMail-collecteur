# Retour d'absence — script ponctuel

Un cas particulier, gardé **hors du programme IAMail** : le compagnon installé chez les
collègues n'en contient rien.

Il relève une boîte IMAP **qui n'est configurée dans aucun logiciel de ce poste** (ex. la
boîte du travail chez Infomaniak, lue depuis l'ordinateur perso), la fait trier par le
moteur IAMail et produit un **débriefing** de tout ce qui s'est passé depuis une date.

- **Dossier séparé** (`~/IAMail-retour-absence` par défaut) : sa propre config, sa propre
  base, sa propre archive. Rien ne se mélange avec ta boîte habituelle.
- **Lecture seule** sur le serveur (`EXAMINE` + `BODY.PEEK`) : rien n'est marqué lu,
  déplacé ni supprimé. Tu retrouves ta boîte intacte au bureau.
- **Mot de passe** demandé à chaque lancement (ou `IAMAIL_IMAP_MOT_DE_PASSE`), jamais
  écrit sur le disque. Infomaniak : le mot de passe **créé pour l'adresse mail** dans le
  Service Mail, pas celui du compte Infomaniak.

## Utilisation
```bash
export MISTRAL_API_KEY=…            # ou --profil-de <ta config> qui contient la clé
python3 outils/retour-absence/retour_absence.py \
    --adresse toi@exemple.be --depuis 2026-09-05 \
    --profil-de ~/IAMail-compagnon/config.json --cockpit
```
1. relève la boîte depuis la date (plus 30 jours d'historique pour la mémoire des
   expéditeurs) et indexe les **Envoyés** (« tu as répondu ») ;
2. tri par les règles (gratuit), puis **annonce le nombre de mails à juger par l'IA** et
   demande confirmation avant de dépenser (`--oui` pour ne pas demander, `--sans-ia` pour
   s'en passer) ;
3. écrit `debriefing-depuis-AAAA-MM-JJ.html` et `.md` dans le dossier et ouvre la page :
   *Encore à faire* · *Échéance passée pendant ton absence* · *À venir dans ton agenda* ·
   *L'IA a besoin d'une précision* · *Pour info* · *Déjà réglé*, par conversation, avec une
   vue d'ensemble rédigée par l'IA (un seul appel) ;
4. `--cockpit` : ouvre ensuite le cockpit IAMail **sur cette base séparée**, port 8741.

Relancer plus tard ne relit que les nouveaux mails. Options : `--serveur`, `--port`,
`--identifiant`, `--dossiers INBOX "Clients"` (ou `*`), `--dossier`, `--sans-releve`.
Microsoft 365 / Outlook.com : refusés (connexion par mot de passe interdite).

Tests : `python3 -I outils/retour-absence/tests/test_retour_absence.py`.
