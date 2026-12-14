"""Collecteur IMAP direct du compagnon — une source par boîte, sans logiciel de mail.

Pour toute boîte qui accepte IMAP par mot de passe (Infomaniak, OVH, Combell, Gmail avec
mot de passe d'application…). Microsoft 365 refuse : on garde l'agent Outlook.

- Relève : nouveaux messages par UID (rien n'est relu), source brute archivée en .eml +
  .json comme pour les autres collecteurs ; source_type='imap',
  source_ref='<identifiant>|<dossier>|<UIDVALIDITY>|<UID>'.
- Envoyés : en-têtes indexés (« as-tu déjà répondu ? »).
- Retour sur le SERVEUR (si 'ecriture' n'est pas désactivé) : « Traité » = lu + mot-clé
  IMAP « TraiteIAMail » (Thunderbird et Evolution l'affichent comme étiquette), et pour une
  boîte PARTAGÉE, « TraitePar_<nom> » : les collègues voient qui l'a traité, et un mail
  traité par un collègue sort aussi de ton cockpit. Dans l'autre sens, poser ou retirer le
  mot-clé ailleurs, déplacer ou supprimer le mail, suit au cockpit.
- Indésirables : MOVE vers le dossier Indésirables (attribut \\Junk ou nom usuel) + mot-clé
  $Junk ; « Pas un spam » : retour en boîte de réception + $NotJunk.
- Rien n'est jamais supprimé par IAMail (le mail reste aussi à l'archive .eml).
- Mot de passe : trousseau du système (Windows, macOS, Secret Service sous Linux), ou
  variable d'environnement ; jamais écrit dans la config.

Bibliothèque standard (imaplib, ssl) + 'keyring' pour le trousseau. La logique pure est
testée sans réseau ; l'adaptateur réseau est mince.
"""
import imaplib
import os
import re
import socket
import ssl
import sys
import unicodedata
from datetime import datetime, timedelta, timezone

from collecteur_applemail import archiver_source, envoi_depuis_entetes

SOURCE_TYPE = "imap"
JOURS_DEFAUT = 60           # premier passage : fenêtre relevée (0 = toute la boîte)
JOURS_ENVOYES_MAX = 365
JOURS_RETOUR = 30           # retour sur le serveur : mails récents (ou en attente)
PAQUET = 25
DELAI = 60
MOT_CLE_TRAITE = "TraiteIAMail"
PREFIXE_PAR = "TraitePar_"
SERVICE_TROUSSEAU = "IAMail"

PREREGLAGES = {
    "infomaniak": {"nom": "Infomaniak", "serveur": "mail.infomaniak.com", "port": 993,
                   "aide": "Identifiant = l'adresse complète. Mot de passe = celui de l'adresse "
                           "mail (Service Mail Infomaniak), pas celui du compte Infomaniak."},
    "ovh": {"nom": "OVHcloud", "serveur": "ssl0.ovh.net", "port": 993, "aide": ""},
    "combell": {"nom": "Combell", "serveur": "imap.mailprotect.be", "port": 993, "aide": ""},
    "gmail": {"nom": "Gmail", "serveur": "imap.gmail.com", "port": 993,
              "aide": "Gmail exige un mot de passe d'application (validation en deux étapes)."},
    "autre": {"nom": "Autre", "serveur": "", "port": 993, "aide": ""},
}
SERVEURS_OAUTH = ("outlook.office365.com", "imap-mail.outlook.com", "outlook.com")
SPECIAUX_EXCLUS = {"\\sent", "\\drafts", "\\trash", "\\junk", "\\all", "\\flagged",
                   "\\archive", "\\noselect", "\\nonexistent"}
NOMS_EXCLUS = {"sent", "sent items", "sent messages", "sent mail", "éléments envoyés",
               "envoyés", "messages envoyés", "drafts", "brouillons", "trash", "corbeille",
               "deleted items", "deleted messages", "éléments supprimés", "junk", "spam",
               "courrier indésirable", "indésirables", "junk e-mail", "archive", "archives",
               "templates", "modèles", "outbox", "boîte d'envoi"}
NOMS_ENVOYES = ("Sent", "Sent Items", "Sent Messages", "Sent Mail", "Éléments envoyés",
                "Envoyés", "Messages envoyés")
NOMS_INDESIRABLES = ("junk", "spam", "courrier indésirable", "indésirables", "junk e-mail",
                     "bulk mail", "pourriel", "pourriels")
MOIS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

# Dernière erreur par boîte (bandeau du cockpit) ; effacée dès qu'une relève réussit.
ERREURS = {}


class ImapErreur(RuntimeError):
    pass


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


def ref(identifiant, dossier_brut, uidvalidity, uid):
    """Référence côté serveur : boîte (identifiant), dossier, UIDVALIDITY, UID. Le
    dossier peut contenir « | » : on découpe depuis la droite. Pur."""
    return f"{identifiant}|{dossier_brut}|{uidvalidity}|{uid}"


def lire_ref(r):
    """'id|dossier|uv|uid' → (id, dossier, uv, uid) ; None si illisible. Pur."""
    try:
        ident, reste = str(r).split("|", 1)
        dossier, uv, uid = reste.rsplit("|", 2)
        return ident, dossier, int(uv), int(uid)
    except (ValueError, AttributeError):
        return None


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


def _examiner(M, dossier, ecrire=False):
    """Ouvre un dossier (lecture seule par défaut) ; renvoie son UIDVALIDITY."""
    typ, data = M.select(_guillemets(dossier["brut"]), readonly=not ecrire)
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




# ───────────────────────── Réglages d'une boîte (purs) ─────────────────────────
def mot_cle_par(nom):
    """« TraitePar_ArnaudFrancois » : atome IMAP (lettres et chiffres ASCII). Pur."""
    a = unicodedata.normalize("NFKD", str(nom or "")).encode("ascii", "ignore").decode()
    a = re.sub(r"[^A-Za-z0-9]", "", a)[:40]
    return PREFIXE_PAR + a if a else ""


def cle_trousseau(p):
    return f"imap:{p['identifiant']}@{p['serveur']}"


def var_mot_de_passe(source_id):
    """Variable d'environnement de secours : IAMAIL_IMAP_MDP_<ID>. Pur."""
    return "IAMAIL_IMAP_MDP_" + re.sub(r"[^A-Z0-9]", "_", str(source_id).upper())


def parametres(source, mot_de_passe=None):
    """Réglages effectifs d'une source IMAP (dict de la config). Pur, sauf la lecture du
    mot de passe (argument, variable d'environnement, puis trousseau)."""
    i = dict(source.get("imap") or {})
    pre = PREREGLAGES.get(str(i.get("fournisseur") or "").lower(), {})
    adresse = str(i.get("adresse") or (source.get("adresses") or [""])[0] or "").strip()
    try:
        port = int(i.get("port") or pre.get("port") or 993)
    except (TypeError, ValueError):
        port = 993
    try:
        jours = int(i.get("jours") if i.get("jours") is not None else JOURS_DEFAUT)
    except (TypeError, ValueError):
        jours = JOURS_DEFAUT
    p = {
        "id": str(source.get("id") or adresse),
        "serveur": str(i.get("serveur") or pre.get("serveur") or "").strip(),
        "port": port,
        "securite": str(i.get("securite") or ("ssl" if port == 993 else "starttls")).lower(),
        "identifiant": str(i.get("identifiant") or adresse).strip(),
        "adresse": adresse,
        "dossiers": [str(d) for d in (i.get("dossiers") or []) if str(d).strip()],
        "jours": max(0, jours),
        "ecriture": source.get("ecriture", True) is not False,
        "partagee": bool(source.get("partagee")),
    }
    p["mot_de_passe"] = (mot_de_passe if mot_de_passe is not None else
                         os.environ.get(var_mot_de_passe(p["id"])) or lire_mot_de_passe(p) or "")
    return p


def manque(p):
    if not p["serveur"]:
        return "serveur IMAP non renseigné"
    if not p["identifiant"]:
        return "adresse / identifiant non renseigné"
    if any(p["serveur"].lower().endswith(s) for s in SERVEURS_OAUTH):
        return ("Microsoft 365 / Outlook.com refusent la connexion IMAP par mot de passe : "
                "utilise l'agent Outlook pour cette boîte")
    if not p["mot_de_passe"]:
        return "mot de passe absent : saisis-le dans ⚙ Réglages → Boîtes"
    return ""


# ───────────────────────── Trousseau du système ─────────────────────────
def _trousseau():
    """Module keyring avec le trousseau natif choisi explicitement (dans l'exécutable,
    la découverte automatique des trousseaux ne fonctionne pas). None si indisponible."""
    try:
        import keyring
        if sys.platform.startswith("win"):
            from keyring.backends import Windows
            keyring.set_keyring(Windows.WinVaultKeyring())
        elif sys.platform == "darwin":
            from keyring.backends import macOS
            keyring.set_keyring(macOS.Keyring())
        else:
            from keyring.backends import SecretService
            keyring.set_keyring(SecretService.Keyring())
        return keyring
    except Exception:
        return None


def lire_mot_de_passe(p):
    k = _trousseau()
    if not k:
        return ""
    try:
        return k.get_password(SERVICE_TROUSSEAU, cle_trousseau(p)) or ""
    except Exception:
        return ""


def enregistrer_mot_de_passe(p, mot_de_passe):
    """Range le mot de passe dans le trousseau. Lève ImapErreur si impossible."""
    k = _trousseau()
    if not k:
        raise ImapErreur("trousseau du système indisponible : définis la variable "
                         f"{var_mot_de_passe(p['id'])} à la place")
    try:
        k.set_password(SERVICE_TROUSSEAU, cle_trousseau(p), mot_de_passe)
    except Exception as e:
        raise ImapErreur(f"trousseau du système : {e}") from None


def dossier_indesirables(dossiers):
    """Dossier Indésirables : attribut \\Junk, sinon un nom usuel. Pur."""
    for d in dossiers:
        if "\\junk" in d["attributs"]:
            return d
    for d in dossiers:
        if _feuille(d) in NOMS_INDESIRABLES and "\\noselect" not in d["attributs"]:
            return d
    return None


def decisions_serveur(rows, mon_mot_cle_par="", mots_cles=True):
    """Retour sur le serveur, sans réseau. rows : (mid, etat, tb_sync, flags | None) —
    flags = drapeaux et mots-clés actuels du mail sur le serveur, None s'il n'y est plus
    (supprimé ou déplacé). Renvoie {marquer, retirer, rouvrir, traiter, ranges, par} :
      - marquer / retirer : poser / enlever « TraiteIAMail » (+ notre TraitePar_) ;
      - traiter : le mot-clé a été posé ailleurs (autre logiciel ou collègue) ;
      - rouvrir : on l'avait posé et quelqu'un l'a retiré ;
      - ranges  : le mail n'est plus dans le dossier → traité au cockpit ;
      - par     : {mid: 'Nom'} quand un collègue l'a traité (boîte partagée).
    mots_cles=False (serveur qui refuse les mots-clés) : on ne pose que « lu »."""
    out = {"marquer": [], "retirer": [], "rouvrir": [], "traiter": [], "ranges": [], "par": {}}
    for mid, etat, tb, flags in rows:
        if flags is None:
            if etat is None:
                out["ranges"].append(mid)
            continue
        fl = {f.lower() for f in flags}
        a_cle = MOT_CLE_TRAITE.lower() in fl
        if not mots_cles:                     # serveur sans mots-clés : « lu » seulement,
            if etat == "traite" and tb != "traite":   # rien ne se lit en retour
                out["marquer"].append(mid)
            continue
        traite, applique = etat == "traite", tb == "traite"
        if traite and not applique:
            out["marquer"].append(mid)
        elif applique and not traite:
            out["retirer"].append(mid)
        if applique and not a_cle and traite:
            out["rouvrir"].append(mid)
        if a_cle and not traite and not applique:
            out["traiter"].append(mid)
            autres = [f for f in flags if f.lower().startswith(PREFIXE_PAR.lower())
                      and f.lower() != (mon_mot_cle_par or "").lower()]
            if autres:
                out["par"][mid] = autres[0][len(PREFIXE_PAR):]
    return out


# ───────────────────────── Opérations sur une boîte ─────────────────────────
def tester(source, mot_de_passe=None):
    """Essaie la connexion ; {ok, dossiers, envoyes, indesirables, n_inbox, mots_cles,
    erreur}. Ne lit aucun message et ne modifie rien."""
    p = parametres(source, mot_de_passe)
    if manque(p):
        return {"ok": False, "erreur": manque(p)}
    try:
        M = connecter(p)
    except ImapErreur as e:
        return {"ok": False, "erreur": str(e)}
    try:
        dossiers = lister(M)
        env, junk = dossier_envoyes(dossiers), dossier_indesirables(dossiers)
        n, mots_cles = None, None
        try:
            _examiner(M, dossiers_a_relever(dossiers, p["dossiers"])[0])
            n = len(_chercher(M, critere_depuis(p["jours"])))
            _, pf = M.response("PERMANENTFLAGS")
            mots_cles = bool(pf and b"\\*" in b" ".join(x for x in pf if x))
        except Exception:
            pass
        return {"ok": True, "dossiers": [d["nom"] for d in dossiers
                                         if "\\noselect" not in d["attributs"]],
                "envoyes": env["nom"] if env else None,
                "indesirables": junk["nom"] if junk else None,
                "n_inbox": n, "jours": p["jours"], "mots_cles": mots_cles}
    except Exception as e:
        return {"ok": False, "erreur": message_erreur(e)}
    finally:
        _fermer(M)


def _session(p):
    if manque(p):
        ERREURS[p["id"]] = manque(p)
        raise ImapErreur(ERREURS[p["id"]])
    try:
        return connecter(p)
    except ImapErreur as e:
        ERREURS[p["id"]] = str(e)
        raise


def relever(source, cx, C, cfg, limite=None):
    """Nouveaux messages des dossiers de la boîte. Renvoie (nouveaux, déjà connus).
    Premier passage : fenêtre 'jours' ; ensuite seuls les UID plus grands que le dernier
    vu (rien n'est relu). Lecture seule (BODY.PEEK : rien n'est marqué lu)."""
    p = parametres(source)
    M = _session(p)
    faits, doublons = 0, 0
    try:
        dossiers = dossiers_a_relever(lister(M), p["dossiers"])
        if not dossiers:
            raise ImapErreur("aucun des dossiers demandés n'existe sur le serveur")
        cx.execute("CREATE TABLE IF NOT EXISTS imap_curseurs (cle TEXT PRIMARY KEY, "
                   "uidvalidity INTEGER, dernier_uid INTEGER)")
        for d in dossiers:
            uv = _examiner(M, d)
            try:                                  # UIDNEXT annoncé à l'ouverture du dossier
                _, un = M.response("UIDNEXT")
                uid_suivant = int((un or [b"0"])[0] or 0)
            except (TypeError, ValueError):
                uid_suivant = 0
            cle = f"{p['identifiant']}|{d['brut']}"
            cur = cx.execute("SELECT uidvalidity, dernier_uid FROM imap_curseurs WHERE cle=?",
                             (cle,)).fetchone()
            if cur and cur[0] == uv:
                uids = [u for u in _chercher(M, ["UID", f"{cur[1] + 1}:*"]) if u > cur[1]]
            else:
                uids = _chercher(M, critere_depuis(p["jours"]))
            uids.sort(reverse=True)            # le plus récent d'abord
            if limite:
                uids = uids[:max(0, limite - faits)]
            # Le curseur couvre aussi ce qui est hors fenêtre au premier passage (jamais relu).
            plus_haut = max([uid_suivant - 1] + uids + ([cur[1]] if cur and cur[0] == uv else []))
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
                                        ref(p["identifiant"], d["brut"], uv, it["uid"]), lu,
                                        d["nom"], source_type=SOURCE_TYPE)
                    if r == "archive":
                        faits += 1
                    elif r == "doublon":
                        doublons += 1
                cx.commit()
            cx.execute("INSERT OR REPLACE INTO imap_curseurs (cle, uidvalidity, dernier_uid) "
                       "VALUES (?,?,?)", (cle, uv, plus_haut))
            cx.commit()
            if limite and faits >= limite:
                break
        ERREURS.pop(p["id"], None)
        return faits, doublons
    except ImapErreur as e:
        ERREURS[p["id"]] = str(e)
        raise
    except (imaplib.IMAP4.error, OSError) as e:
        ERREURS[p["id"]] = message_erreur(e)
        raise ImapErreur(ERREURS[p["id"]]) from None
    finally:
        _fermer(M)


def relever_envoyes(source, cx, C):
    """En-têtes du dossier Envoyés (au plus JOURS_ENVOYES_MAX jours), une seule fois."""
    p = parametres(source)
    M = _session(p)
    try:
        env = dossier_envoyes(lister(M))
        if not env:
            return 0
        uv = _examiner(M, env)
        cx.execute("CREATE TABLE IF NOT EXISTS imap_envoyes_vus (ref TEXT PRIMARY KEY)")
        vus = {r[0] for r in cx.execute("SELECT ref FROM imap_envoyes_vus")}
        jours = p["jours"] if 0 < p["jours"] <= JOURS_ENVOYES_MAX else JOURS_ENVOYES_MAX
        uids = [u for u in _chercher(M, critere_depuis(jours))
                if ref(p["identifiant"], env["brut"], uv, u) not in vus]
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
                           (ref(p["identifiant"], env["brut"], uv, it["uid"]),))
            cx.commit()
        return n
    finally:
        _fermer(M)


def _store(M, uid, signe, drapeaux):
    if drapeaux:
        return M.uid("STORE", str(uid), signe + "FLAGS", "(" + " ".join(drapeaux) + ")")[0] == "OK"
    return True


def _deplacer(M, uid, dest_brut, capacites):
    """MOVE (RFC 6851). Sans MOVE : rien (on ne fait jamais COPY + suppression)."""
    if "MOVE" not in capacites:
        return False
    return M.uid("MOVE", str(uid), _guillemets(dest_brut))[0] == "OK"


def _uid_par_message_id(M, mid):
    uids = _chercher(M, ["HEADER", "Message-ID", '"' + mid.replace('"', "") + '"'])
    return uids[-1] if uids else None


def appliquer_retour(source, cx, C, cfg):
    """Cockpit ⇄ serveur pour une boîte : « Traité », indésirables, lu / non lu."""
    p = parametres(source)
    if not p["ecriture"]:
        return None
    M = _session(p)
    par = mot_cle_par((cfg.get("utilisateur") or {}).get("nom")) if p["partagee"] else ""
    bilan = {"marques": 0, "traites": 0, "spam": 0}
    try:
        capacites = {c.decode().upper() if isinstance(c, bytes) else str(c).upper()
                     for c in (M.capabilities or ())}
        dossiers = lister(M)
        junk = dossier_indesirables(dossiers)
        par_brut = {d["brut"]: d for d in dossiers}
        boite = str(source.get("id"))
        depuis = (datetime.now(timezone.utc) - timedelta(days=JOURS_RETOUR)).isoformat()
        # Dossiers de rangement (moteur 2.5) : déplacés d'abord, la référence suit le message.
        bilan["ranges"] = _appliquer_rangements(M, cx, p, boite, dossiers, capacites)
        rows = cx.execute(
            "SELECT message_id, source_ref, etat, tb_sync, spam FROM messages "
            "WHERE source_type=? AND boite=? AND source_ref IS NOT NULL "
            "AND (date_mail >= ? OR COALESCE(etat,'') != COALESCE(tb_sync,'') "
            "OR spam IN ('a_deplacer','a_restaurer'))", (SOURCE_TYPE, boite, depuis)).fetchall()

        groupes = {}
        for mid, r, etat, tb, spam in rows:
            lr = lire_ref(r)
            if lr and lr[0] == p["identifiant"] and lr[1] in par_brut:
                groupes.setdefault((lr[1], lr[2]), []).append((mid, lr[3], etat, tb, spam))
        for (dossier, uv), lignes in groupes.items():
            if _examiner(M, par_brut[dossier], ecrire=True) != uv:
                continue                          # UIDVALIDITY changée : références périmées
            _, pf = M.response("PERMANENTFLAGS")
            mots_cles = bool(pf and b"\\*" in b" ".join(x for x in pf if x))
            uids = [x[1] for x in lignes]
            flags, consultes = {}, set()
            for k in range(0, len(uids), 500):
                lot = uids[k:k + 500]
                typ, data = M.uid("FETCH", ",".join(map(str, lot)), "(UID FLAGS)")
                if typ == "OK":                   # un lot illisible ne vaut jamais « rangé »
                    consultes.update(lot)
                    for it in analyser_fetch(data):
                        flags[it["uid"]] = it["flags"] or []
            lignes = [x for x in lignes if x[1] in consultes]
            # Indésirables d'abord (ils quittent le dossier).
            for mid, uid, etat, tb, spam in lignes:
                if spam == "a_deplacer" and uid in flags and junk:
                    _store(M, uid, "+", ["$Junk"])
                    if _deplacer(M, uid, junk["brut"], capacites):
                        cx.execute("UPDATE messages SET spam='deplace' WHERE message_id=?", (mid,))
                        flags.pop(uid, None)
                        bilan["spam"] += 1
            d = decisions_serveur(
                [(mid, etat, tb, flags.get(uid)) for mid, uid, etat, tb, spam in lignes
                 if spam not in ("a_deplacer", "deplace")], par, mots_cles)
            uid_de = {mid: uid for mid, uid, *_ in lignes}
            cles = [MOT_CLE_TRAITE] + ([par] if par else []) if mots_cles else []
            for mid in d["marquer"]:
                if _store(M, uid_de[mid], "+", ["\\Seen"] + cles):
                    cx.execute("UPDATE messages SET tb_sync='traite', non_lu=0 WHERE message_id=?", (mid,))
                    bilan["marques"] += 1
            for mid in d["retirer"]:
                if _store(M, uid_de[mid], "-", cles):
                    cx.execute("UPDATE messages SET tb_sync=NULL WHERE message_id=?", (mid,))
            for mid in d["rouvrir"]:
                cx.execute("UPDATE messages SET etat=NULL, tb_sync=NULL WHERE message_id=? "
                           "AND tb_sync='traite'", (mid,))
            for mid in d["traiter"] + d["ranges"]:
                cx.execute("UPDATE messages SET etat='traite', tb_sync=CASE WHEN ? THEN 'traite' "
                           "ELSE tb_sync END, traite_par=? WHERE message_id=? AND etat IS NULL",
                           (mid in d["traiter"], d["par"].get(mid), mid))
                bilan["traites"] += 1
            for mid, uid, *_ in lignes:      # lu / non lu tel que sur le serveur
                if uid in flags and mid not in d["marquer"]:
                    lu = "\\seen" in {f.lower() for f in flags[uid]}
                    cx.execute("UPDATE messages SET non_lu=? WHERE message_id=?", (0 if lu else 1, mid))
        # « Pas un spam » : chercher dans les Indésirables par Message-ID, remettre en
        # boîte de réception, et noter la nouvelle référence.
        a_restaurer = [mid for mid, r, etat, tb, spam in rows if spam == "a_restaurer"]
        a_restaurer += [r[0] for r in cx.execute(
            "SELECT message_id FROM messages WHERE source_type=? AND boite=? AND spam='a_restaurer' "
            "AND date_mail < ?", (SOURCE_TYPE, boite, depuis))]
        if a_restaurer and junk:
            inbox = dossiers_a_relever(dossiers, [])[0]
            for mid in a_restaurer:
                _examiner(M, junk, ecrire=True)
                uid = _uid_par_message_id(M, mid)
                if uid is None:
                    continue
                _store(M, uid, "-", ["$Junk"])
                _store(M, uid, "+", ["$NotJunk"])
                if not _deplacer(M, uid, inbox["brut"], capacites):
                    continue
                uv = _examiner(M, inbox)
                nouveau = _uid_par_message_id(M, mid)
                cx.execute("UPDATE messages SET spam='refuse', etat=NULL, tb_sync=NULL, source_ref=? "
                           "WHERE message_id=?",
                           (ref(p["identifiant"], inbox["brut"], uv, nouveau) if nouveau else None, mid))
        cx.commit()
        ERREURS.pop(p["id"], None)
        return bilan
    except (imaplib.IMAP4.error, OSError) as e:
        ERREURS[p["id"]] = message_erreur(e)
        raise ImapErreur(ERREURS[p["id"]]) from None
    finally:
        _fermer(M)


def _chemin(dossiers, nom):
    """Dossier existant donné par son nom lisible ou brut (casse ignorée) ; None sinon. Pur."""
    n = str(nom or "").strip().lower()
    return next((d for d in dossiers if d["nom"].lower() == n or d["brut"].lower() == n), None)


def _appliquer_rangements(M, cx, p, boite, dossiers, capacites):
    """Rangement → MOVE vers le dossier configuré ; « Remettre en boîte de réception » →
    MOVE retour. La référence (dossier, UID) est relue par Message-ID dans le dossier
    d'arrivée : « Traité », lu / non lu continuent de suivre le message. Jamais de
    suppression ; sans MOVE, rien n'est rangé (echec)."""
    faits = 0
    lignes = cx.execute("SELECT message_id, source_ref, rangement, rangement_vers FROM messages "
                        "WHERE source_type=? AND boite=? AND rangement IN ('a_ranger','a_remettre')",
                        (SOURCE_TYPE, boite)).fetchall()
    inbox = dossiers_a_relever(dossiers, [])[0]
    for mid, r, etat_r, vers in lignes:
        lr = lire_ref(r)
        origine = _chemin(dossiers, lr[1]) if lr else None
        cible = _chemin(dossiers, vers) if etat_r == "a_ranger" else inbox
        if "MOVE" not in capacites or not origine or not cible:
            raison = ("le serveur ne sait pas déplacer (MOVE)" if "MOVE" not in capacites
                      else f"dossier introuvable : {vers}" if not cible else "message introuvable")
            cx.execute("UPDATE messages SET rangement='echec', rangement_vers=? WHERE message_id=?",
                       ((vers or "") + " — " + raison, mid))
            continue
        _examiner(M, origine, ecrire=True)
        uid = _uid_par_message_id(M, mid) or (lr[3] if lr else None)
        if uid is None or not _deplacer(M, uid, cible["brut"], capacites):
            cx.execute("UPDATE messages SET rangement='echec' WHERE message_id=?", (mid,))
            continue
        uv = _examiner(M, cible)
        nouveau = _uid_par_message_id(M, mid)
        ref_neuve = ref(p["identifiant"], cible["brut"], uv, nouveau) if nouveau else None
        if etat_r == "a_ranger":
            cx.execute("UPDATE messages SET rangement='range', rangement_vers=?, source_ref=? "
                       "WHERE message_id=?", (cible["nom"], ref_neuve, mid))
        else:
            cx.execute("UPDATE messages SET rangement='remis', source_ref=? WHERE message_id=?",
                       (ref_neuve, mid))
        faits += 1
    cx.commit()
    return faits


def uidnext(source):
    """Prochain UID de la boîte de réception (veille légère : STATUS, aucun message lu).
    None si la boîte ne répond pas."""
    p = parametres(source)
    try:
        M = connecter(p)
    except ImapErreur:
        return None
    try:
        typ, data = M.status("INBOX", "(UIDNEXT MESSAGES)")
        if typ != "OK":
            return None
        m = re.search(rb"UIDNEXT\s+(\d+)", b" ".join(x for x in data if x))
        return int(m.group(1)) if m else None
    except Exception:
        return None
    finally:
        _fermer(M)
