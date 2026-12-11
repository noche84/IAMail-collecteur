"""Collecteur IMAP direct — relever une boîte sans qu'elle soit configurée sur le poste.

Utilisé par le script ponctuel retour_absence.py (hors du programme IAMail) : il se
connecte lui-même au serveur (Infomaniak, OVH, hébergeur de l'entreprise…) avec l'adresse
et le mot de passe donnés au lancement. Aucun logiciel de mail n'est nécessaire.

STRICTEMENT EN LECTURE SEULE :
- les dossiers sont ouverts en EXAMINE (`select(..., readonly=True)`) ;
- les messages sont lus avec BODY.PEEK[] : le serveur ne pose JAMAIS le drapeau « lu ».
Un mail non lu le reste donc dans Outlook, Thunderbird ou le webmail : on peut dégrossir
sa boîte ici, puis la lire « pour de vrai » sur un autre ordinateur (retour d'absence).
Rien n'est déplacé, marqué ni supprimé sur le serveur ; « Traité » reste propre au cockpit.

- Relève : la SOURCE brute (RFC 822) est archivée telle quelle en .eml + .json, comme un
  message lu dans un mbox Thunderbird : tout le pipeline en aval est identique.
  source_type='imap', source_ref='<dossier>|<UIDVALIDITY>|<UID>'.
- Envoyés : les en-têtes du dossier Envoyés (moteur 2.4 : « as-tu déjà répondu ? »).

Bibliothèque standard seule (imaplib, ssl). La logique (préréglages, fenêtre, analyse des
réponses du serveur, choix des dossiers) est pure et testée sans réseau.
"""
import imaplib
import os
import re
import socket
import ssl
from datetime import datetime, timedelta, timezone

from collecteur_applemail import archiver_source, envoi_depuis_entetes

SOURCE_TYPE = "imap"
JOURS_DEFAUT = 120          # fenêtre relevée (0 = toute la boîte)
JOURS_ENVOYES_MAX = 365     # les Envoyés ne sont jamais relus au-delà
PAQUET = 25                 # messages lus par commande FETCH
DELAI = 60                  # secondes avant d'abandonner une connexion muette
VAR_MOT_DE_PASSE = "IAMAIL_IMAP_MOT_DE_PASSE"

# Préréglages des hébergeurs courants (serveur, port). « autre » = saisie manuelle.
PREREGLAGES = {
    "infomaniak": {"nom": "Infomaniak", "serveur": "mail.infomaniak.com", "port": 993,
                   "aide": "Identifiant = l'adresse complète. Mot de passe = celui créé pour "
                           "l'adresse mail dans le Service Mail Infomaniak (pas celui du "
                           "compte Infomaniak)."},
    "ovh": {"nom": "OVHcloud", "serveur": "ssl0.ovh.net", "port": 993, "aide": ""},
    "combell": {"nom": "Combell", "serveur": "imap.mailprotect.be", "port": 993, "aide": ""},
    "gmail": {"nom": "Gmail", "serveur": "imap.gmail.com", "port": 993,
              "aide": "Gmail exige un mot de passe d'application (validation en deux étapes "
                      "activée)."},
    "autre": {"nom": "Autre", "serveur": "", "port": 993, "aide": ""},
}
# Microsoft 365 / Outlook.com n'acceptent plus le mot de passe en IMAP (OAuth2 obligatoire).
SERVEURS_OAUTH = ("outlook.office365.com", "imap-mail.outlook.com", "outlook.com")

# Dossiers jamais relevés comme « courrier reçu » (attributs SPECIAL-USE, RFC 6154).
SPECIAUX_EXCLUS = {"\\sent", "\\drafts", "\\trash", "\\junk", "\\all", "\\flagged",
                   "\\archive", "\\noselect", "\\nonexistent"}
NOMS_EXCLUS = {"sent", "sent items", "sent messages", "sent mail", "éléments envoyés",
               "envoyés", "messages envoyés", "drafts", "brouillons", "trash", "corbeille",
               "deleted items", "deleted messages", "éléments supprimés", "junk", "spam",
               "courrier indésirable", "indésirables", "junk e-mail", "archive", "archives",
               "templates", "modèles", "outbox", "boîte d'envoi"}
NOMS_ENVOYES = ("Sent", "Sent Items", "Sent Messages", "Sent Mail", "Éléments envoyés",
                "Envoyés", "Messages envoyés")
MOIS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class ImapErreur(RuntimeError):
    pass


# Dernière erreur rencontrée (affichée en bandeau au cockpit) ; effacée dès qu'une
# relève réussit.
DERNIERE_ERREUR = ""


# ───────────────────────── Logique pure (testable sans réseau) ─────────────────────────
def parametres(cfg):
    """Réglages IMAP effectifs : préréglage + saisie, mot de passe de la variable
    d'environnement IAMAIL_IMAP_MOT_DE_PASSE en priorité sur la config."""
    i = dict(cfg.get("imap") or {})
    pre = PREREGLAGES.get(str(i.get("fournisseur") or "").lower(), {})
    adresse = str(i.get("adresse") or "").strip()
    try:
        port = int(i.get("port") or pre.get("port") or 993)
    except (TypeError, ValueError):
        port = 993
    try:
        jours = int(i.get("jours") if i.get("jours") is not None else JOURS_DEFAUT)
    except (TypeError, ValueError):
        jours = JOURS_DEFAUT
    return {
        "serveur": str(i.get("serveur") or pre.get("serveur") or "").strip(),
        "port": port,
        "securite": str(i.get("securite") or ("ssl" if port == 993 else "starttls")).lower(),
        "identifiant": str(i.get("identifiant") or adresse).strip(),
        "mot_de_passe": os.environ.get(VAR_MOT_DE_PASSE) or str(i.get("mot_de_passe") or ""),
        "adresse": adresse,
        "dossiers": [str(d) for d in (i.get("dossiers") or []) if str(d).strip()],
        "jours": max(0, jours),
    }


def manque(p):
    """Ce qui empêche de se connecter, en clair ; '' si tout y est."""
    if not p["serveur"]:
        return "serveur IMAP non renseigné"
    if not p["identifiant"]:
        return "adresse / identifiant non renseigné"
    if not p["mot_de_passe"]:
        return f"mot de passe absent (variable {VAR_MOT_DE_PASSE} ou saisie au lancement)"
    if any(p["serveur"].lower().endswith(s) for s in SERVEURS_OAUTH):
        return ("Microsoft 365 / Outlook.com refusent la connexion IMAP par mot de passe "
                "(OAuth2 obligatoire) : utilise le collecteur Outlook ou Thunderbird")
    return ""


def date_imap(d):
    """Date au format de SEARCH SINCE (« 05-Sep-2026 », mois anglais quelle que soit la
    langue du système). Pur."""
    return f"{d.day:02d}-{MOIS[d.month - 1]}-{d.year:04d}"


def critere_depuis(jours, maintenant=None):
    """Critère SEARCH de la fenêtre : ['SINCE', '…'] ou ['ALL'] (jours = 0). Pur."""
    if not jours:
        return ["ALL"]
    now = maintenant or datetime.now(timezone.utc)
    return ["SINCE", date_imap(now - timedelta(days=jours))]


def decoder_utf7(nom):
    """Nom de dossier IMAP (UTF-7 modifié, RFC 3501 §5.1.3) → texte. Pur."""
    def remplace(m):
        brut = m.group(1)
        if brut == "":
            return "&"
        b64 = brut.replace(",", "/")
        b64 += "=" * (-len(b64) % 4)
        import base64
        try:
            return base64.b64decode(b64).decode("utf-16-be")
        except Exception:
            return m.group(0)
    return re.sub(r"&([^-]*)-", remplace, nom)


_LIGNE_LIST = re.compile(rb'^\((?P<attrs>[^)]*)\)\s+(?P<sep>"[^"]*"|NIL)\s+(?P<nom>.+)$')


def analyser_list(lignes):
    """Réponse de LIST → [{'brut', 'nom', 'attributs', 'sep'}]. Pur.
    'brut' est le nom tel qu'il faut le renvoyer au serveur (UTF-7 modifié, sans
    guillemets) ; 'nom' sa forme lisible."""
    out = []
    i = 0
    lignes = list(lignes or [])
    while i < len(lignes):
        l = lignes[i]
        nom_litteral = None
        if isinstance(l, tuple):           # nom envoyé en littéral {n}
            l, nom_litteral = l[0], l[1]
        i += 1
        if not isinstance(l, (bytes, bytearray)):
            continue
        m = _LIGNE_LIST.match(bytes(l).strip())
        if not m:
            continue
        attrs = {a.lower() for a in m.group("attrs").decode("ascii", "replace").split()}
        sep = m.group("sep").decode("ascii", "replace")
        sep = "" if sep == "NIL" else sep.strip('"')
        if nom_litteral is not None:
            brut = bytes(nom_litteral).decode("ascii", "replace")
        else:
            brut = m.group("nom").decode("ascii", "replace").strip()
            if brut.startswith('"') and brut.endswith('"'):
                brut = brut[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        out.append({"brut": brut, "nom": decoder_utf7(brut), "attributs": attrs, "sep": sep})
    return out


def _feuille(d):
    nom = d["nom"]
    return (nom.rsplit(d["sep"], 1)[-1] if d["sep"] else nom).strip().lower()


def dossier_envoyes(dossiers):
    """Le dossier Envoyés : attribut \\Sent, sinon un nom usuel. Pur."""
    for d in dossiers:
        if "\\sent" in d["attributs"]:
            return d
    noms = {n.lower() for n in NOMS_ENVOYES}
    for d in dossiers:
        if _feuille(d) in noms and "\\noselect" not in d["attributs"]:
            return d
    return None


def dossiers_a_relever(dossiers, demandes):
    """Dossiers de courrier reçu à relever. demandes = [] → la boîte de réception ;
    ['*'] → tous sauf Envoyés, Brouillons, Corbeille, Indésirables, Archives ; sinon
    les noms donnés (forme lisible ou brute, casse ignorée). Pur."""
    if not demandes:
        return [d for d in dossiers if d["brut"].upper() == "INBOX"] or \
            [{"brut": "INBOX", "nom": "INBOX", "attributs": set(), "sep": "/"}]
    if any(x.strip() == "*" for x in demandes):
        return [d for d in dossiers
                if not (d["attributs"] & SPECIAUX_EXCLUS) and _feuille(d) not in NOMS_EXCLUS]
    voulu = {x.strip().lower() for x in demandes}
    return [d for d in dossiers if d["nom"].lower() in voulu or d["brut"].lower() in voulu]


def ref(dossier_brut, uidvalidity, uid):
    return f"{dossier_brut}|{uidvalidity}|{uid}"


_UID = re.compile(rb"\bUID\s+(\d+)", re.I)
_FLAGS = re.compile(rb"\bFLAGS\s+\(([^)]*)\)", re.I)


def analyser_fetch(data):
    """Réponse de UID FETCH → [{'uid', 'flags', 'corps'}]. Pur.
    Tolère UID / FLAGS placés avant ou après le littéral (selon les serveurs)."""
    out, courant = [], None
    for el in data or []:
        if isinstance(el, tuple):
            entete, corps = bytes(el[0]), el[1]
            courant = {"uid": None, "flags": None, "corps": corps}
            out.append(courant)
            texte = entete
        elif isinstance(el, (bytes, bytearray)):
            texte = bytes(el)
            if courant is None or (re.match(rb"^\d+\s+\(", texte) and _UID.search(texte)):
                courant = {"uid": None, "flags": None, "corps": None}
                out.append(courant)
        else:
            continue
        m = _UID.search(texte)
        if m and courant["uid"] is None:
            courant["uid"] = int(m.group(1))
        f = _FLAGS.search(texte)
        if f and courant["flags"] is None:
            courant["flags"] = f.group(1).decode("ascii", "replace").split()
    return [x for x in out if x["uid"] is not None]


def message_erreur(e):
    """Traduit une erreur de connexion en consigne lisible. Pur."""
    t = str(e)
    tl = t.lower()
    if isinstance(e, socket.gaierror) or "name or service not known" in tl \
            or "nodename nor servname" in tl or "getaddrinfo" in tl:
        return "serveur introuvable : vérifie son nom (ex. mail.infomaniak.com)"
    if isinstance(e, (socket.timeout, TimeoutError)) or "timed out" in tl:
        return "le serveur ne répond pas (pare-feu, port ou connexion Internet ?)"
    if isinstance(e, ConnectionRefusedError) or "refused" in tl:
        return "connexion refusée : vérifie le port (993 en SSL)"
    if isinstance(e, ssl.SSLError) or "certificate" in tl or "ssl" in tl:
        return f"échec du chiffrement SSL/TLS ({t}) : vérifie le port et la sécurité"
    if "authenticationfailed" in tl or "authentication failed" in tl or "login" in tl \
            or "invalid credentials" in tl or "auth" in tl:
        return ("identifiant ou mot de passe refusé. Chez Infomaniak, c'est le mot de passe "
                "créé pour l'adresse mail (Service Mail), pas celui du compte Infomaniak.")
    return t or e.__class__.__name__


# ───────────────────────── Adaptateur réseau (mince) ─────────────────────────
def _guillemets(nom):
    return '"' + nom.replace("\\", "\\\\").replace('"', '\\"') + '"'


def connecter(p):
    """Ouvre et authentifie une session IMAP. Lève ImapErreur (message lisible)."""
    m = manque(p)
    if m:
        raise ImapErreur(m)
    ctx = ssl.create_default_context()
    try:
        socket.setdefaulttimeout(DELAI)    # Python 3.8 : pas de paramètre timeout
        try:
            if p["securite"] == "ssl":
                M = imaplib.IMAP4_SSL(p["serveur"], p["port"], ssl_context=ctx)
            else:
                M = imaplib.IMAP4(p["serveur"], p["port"])
        finally:
            socket.setdefaulttimeout(None)
        if p["securite"] == "starttls":
            M.starttls(ssl_context=ctx)
        M.login(p["identifiant"], p["mot_de_passe"])
        return M
    except ImapErreur:
        raise
    except Exception as e:
        raise ImapErreur(message_erreur(e)) from None


def _fermer(M):
    try:
        M.logout()
    except Exception:
        pass


def lister(M):
    typ, data = M.list()
    if typ != "OK":
        raise ImapErreur("le serveur refuse de lister les dossiers")
    return analyser_list(data)


def _examiner(M, dossier):
    """Ouvre un dossier en LECTURE SEULE ; renvoie son UIDVALIDITY."""
    typ, data = M.select(_guillemets(dossier["brut"]), readonly=True)
    if typ != "OK":
        raise ImapErreur(f"dossier illisible : {dossier['nom']}")
    _, v = M.response("UIDVALIDITY")
    try:
        return int((v or [b"0"])[0])
    except (TypeError, ValueError):
        return 0


def _chercher(M, critere):
    typ, data = M.uid("SEARCH", None, *critere)
    if typ != "OK":
        return []
    return [int(x) for x in b" ".join(d for d in data if d).split()]


def tester(cfg_imap):
    """Essaie la connexion avec ces réglages ; renvoie {ok, dossiers, envoyes, n_inbox,
    erreur}. Ne lit aucun message et ne modifie rien."""
    p = parametres({"imap": cfg_imap})
    try:
        M = connecter(p)
    except ImapErreur as e:
        return {"ok": False, "erreur": str(e)}
    try:
        dossiers = lister(M)
        env = dossier_envoyes(dossiers)
        n = None
        try:
            inbox = dossiers_a_relever(dossiers, [])[0]
            _examiner(M, inbox)
            n = len(_chercher(M, critere_depuis(p["jours"])))
        except Exception:
            pass
        return {"ok": True, "dossiers": [d["nom"] for d in dossiers
                                         if "\\noselect" not in d["attributs"]],
                "envoyes": env["nom"] if env else None, "n_inbox": n, "jours": p["jours"]}
    except Exception as e:
        return {"ok": False, "erreur": message_erreur(e)}
    finally:
        _fermer(M)


def relever(cfg, cx, C, limite=None):
    """Relève les nouveaux messages des dossiers configurés (fenêtre 'imap.jours').
    Renvoie (nouveaux, déjà connus). Lecture seule sur le serveur."""
    global DERNIERE_ERREUR
    p = parametres(cfg)
    try:
        M = connecter(p)
    except ImapErreur as e:
        DERNIERE_ERREUR = str(e)
        raise
    faits, doublons = 0, 0
    try:
        dossiers = dossiers_a_relever(lister(M), p["dossiers"])
        if not dossiers:
            raise ImapErreur("aucun des dossiers demandés n'existe sur le serveur")
        connus = {r[0] for r in cx.execute(
            "SELECT source_ref FROM messages WHERE source_type=? AND source_ref IS NOT NULL",
            (SOURCE_TYPE,))}
        for d in dossiers:
            uv = _examiner(M, d)
            uids = [u for u in _chercher(M, critere_depuis(p["jours"]))
                    if ref(d["brut"], uv, u) not in connus]
            doublons_d = 0
            uids.sort(reverse=True)            # le plus récent d'abord
            if limite:
                uids = uids[:max(0, limite - faits)]
            for k in range(0, len(uids), PAQUET):
                lot = ",".join(str(u) for u in uids[k:k + PAQUET])
                typ, data = M.uid("FETCH", lot, "(UID FLAGS BODY.PEEK[])")
                if typ != "OK":
                    continue
                for it in analyser_fetch(data):
                    if not it["corps"]:
                        continue
                    lu = "\\seen" in {f.lower() for f in (it["flags"] or [])}
                    r = archiver_source(cfg, cx, C, bytes(it["corps"]),
                                        ref(d["brut"], uv, it["uid"]), lu, d["nom"],
                                        source_type=SOURCE_TYPE)
                    if r == "archive":
                        faits += 1
                    elif r == "doublon":
                        doublons_d += 1
                cx.commit()
                if faits and faits % 200 < PAQUET:
                    print(f"[{C.NOM}] IMAP {d['nom']} : … {faits} archivés")
            doublons += doublons_d
            if limite and faits >= limite:
                break
        DERNIERE_ERREUR = ""
        return faits, doublons
    except ImapErreur as e:
        DERNIERE_ERREUR = str(e)
        raise
    except (imaplib.IMAP4.error, OSError) as e:
        DERNIERE_ERREUR = message_erreur(e)
        raise ImapErreur(DERNIERE_ERREUR) from None
    finally:
        _fermer(M)


def relever_envoyes(cfg, cx, C):
    """Indexe les en-têtes du dossier Envoyés (au plus JOURS_ENVOYES_MAX jours). Renvoie
    le nombre de nouveaux envois. Rien n'est archivé ni modifié."""
    p = parametres(cfg)
    M = connecter(p)
    try:
        env = dossier_envoyes(lister(M))
        if not env:
            return 0
        uv = _examiner(M, env)
        cx.execute("CREATE TABLE IF NOT EXISTS imap_envoyes_vus (ref TEXT PRIMARY KEY)")
        vus = {r[0] for r in cx.execute("SELECT ref FROM imap_envoyes_vus")}
        jours = p["jours"] if 0 < p["jours"] <= JOURS_ENVOYES_MAX else JOURS_ENVOYES_MAX
        uids = [u for u in _chercher(M, critere_depuis(jours))
                if ref(env["brut"], uv, u) not in vus]
        n = 0
        champs = "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID DATE FROM TO CC SUBJECT " \
                 "IN-REPLY-TO REFERENCES)])"
        for k in range(0, len(uids), 200):
            lot = ",".join(str(u) for u in uids[k:k + 200])
            typ, data = M.uid("FETCH", lot, champs)
            if typ != "OK":
                continue
            for it in analyser_fetch(data):
                if not it["corps"]:
                    continue
                v = envoi_depuis_entetes(bytes(it["corps"]).decode("utf-8", "replace"), C)
                if C.enregistrer_envoi(cx, v["message_id"], v["date"], v["a"], v["sujet"],
                                       v["in_reply_to"], v["refs"], SOURCE_TYPE):
                    n += 1
                cx.execute("INSERT OR IGNORE INTO imap_envoyes_vus (ref) VALUES (?)",
                           (ref(env["brut"], uv, it["uid"]),))
            cx.commit()
        return n
    finally:
        _fermer(M)
