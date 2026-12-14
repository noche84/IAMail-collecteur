"""Collecteur Outlook classique (Windows) via COM — pour les collègues sous Outlook.

Contrairement à Thunderbird (qui exige une extension car le compagnon ne peut pas le
piloter), Outlook classique s'automatise en COM : le compagnon EST l'agent, en un seul
processus — relève ET retour-mail (catégorie « Traité IAMail » + lu), par accès direct.

Principe : chaque mail Outlook est reconstruit en `.eml` standard (+ `.msg` natif gardé
comme coffre-fort), pour que TOUT le pipeline existant (analyse déterministe, extrait,
IA, cockpit) fonctionne à l'identique, sans code spécifique en aval.

Ce module ne s'importe qu'au besoin : pywin32 n'est requis que sur Windows. Les parties
COM sont des adaptateurs minces ; la logique (construction du .eml, Message-ID, décisions
de retour-mail) est pure et testée sans Outlook.
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formatdate, parseaddr
from pathlib import Path

CATEGORIE_TRAITE = "Traité IAMail"
JOURS_RETOUR = 30     # retour-mail : on ne réinterroge que les mails récents (ou en attente)
# Relève : la boîte est parcourue du plus récent au plus ancien ; après ce nombre de mails
# déjà connus d'affilée, le reste est déjà archivé → on s'arrête (sinon chaque cycle
# reparcourait des dizaines de milliers d'items COM). Le tout premier passage lit tout.
ARRET_APRES_CONNUS = 200

# Propriétés MAPI utiles (PropertyAccessor).
PR_INTERNET_MESSAGE_ID = "http://schemas.microsoft.com/mapi/proptag/0x1035001F"
PR_TRANSPORT_HEADERS = "http://schemas.microsoft.com/mapi/proptag/0x007D001F"
OL_MSG = 3            # olMSG : format .msg pour MailItem.SaveAs
OL_FOLDER_INBOX = 6   # olFolderInbox
OL_FOLDER_SENT = 5    # olFolderSentMail
OL_FOLDER_DELETED = 3 # olFolderDeletedItems
OL_FOLDER_JUNK = 23   # olFolderJunk (Courrier indésirable)
OL_FORMAT_HTML = 2    # olFormatHTML (BodyFormat)
PR_IN_REPLY_TO_ID = "http://schemas.microsoft.com/mapi/proptag/0x1042001F"
PR_INTERNET_REFERENCES = "http://schemas.microsoft.com/mapi/proptag/0x1039001F"


# ───────────────────────── Logique pure (testable sans COM) ─────────────────────────
def nettoyer_adresses(brutes):
    """Adresses SMTP du profil : minuscules, dédoublonnées, ordre conservé ; les
    adresses Exchange internes (« /o=ExchangeLabs/… ») et les vides sont écartées."""
    out = []
    for a in brutes or []:
        a = str(a or "").strip().lower()
        if "@" in a and not a.startswith("/") and a not in out:
            out.append(a)
    return out


def message_id_depuis(brut, recu_iso, de_adresse, sujet):
    """Message-ID : chevrons retirés si présent ; sinon 'synth-' + 32 hex de
    sha256(date reçue | adresse | objet). Même esprit que le collecteur mbox."""
    mid = (brut or "").replace("<", "").replace(">", "").strip()
    if mid:
        return mid
    empreinte = hashlib.sha256(
        ((recu_iso or "") + "|" + (de_adresse or "") + "|" + (sujet or "")).encode("utf-8")
    ).hexdigest()
    return "synth-" + empreinte[:32]


def construire_eml(v):
    """Reconstruit un .eml standard (bytes) depuis les valeurs plates d'un mail Outlook.
    v : dict {de_nom, de_adresse, to[], cc[], sujet, recu_iso, corps, message_id}."""
    m = EmailMessage()
    exp = v.get("de_adresse") or ""
    nom = v.get("de_nom") or ""
    m["From"] = f"{nom} <{exp}>" if (nom and exp) else (exp or nom or "inconnu@invalide")
    if v.get("to"):
        m["To"] = ", ".join(v["to"])
    if v.get("cc"):
        m["Cc"] = ", ".join(v["cc"])
    m["Subject"] = v.get("sujet") or ""
    recu = v.get("recu_iso")
    try:
        dt = datetime.fromisoformat(recu) if recu else None
        m["Date"] = formatdate(dt.timestamp() if dt else None, localtime=bool(dt))
    except Exception:
        m["Date"] = formatdate(localtime=False)
    mid = v.get("message_id") or ""
    if mid and not mid.startswith("synth-"):
        m["Message-ID"] = "<" + mid + ">"
    # En-têtes dont dépend le tri déterministe (courrier de masse, soupçon
    # d'hameçonnage) : sans eux, sous Outlook, aucune newsletter n'était reconnue par
    # ses en-têtes et le contrôle Reply-To ≠ From ne se déclenchait jamais.
    for nom, val in (v.get("entetes") or {}).items():
        if val and nom not in m:
            try:
                m[nom] = val
            except Exception:
                pass
    m.set_content(v.get("corps") or "")
    return m.as_bytes()


ENTETES_TRI = ("Reply-To", "List-Unsubscribe", "List-Id", "Precedence", "Auto-Submitted")


def entetes_tri_depuis(brut):
    """Extrait des en-têtes de transport bruts (PR_TRANSPORT_MESSAGE_HEADERS) ceux que le
    tri utilise. Pur, testable sans Outlook. Renvoie {} si rien ou illisible."""
    if not brut:
        return {}
    try:
        from email import message_from_string
        h = message_from_string(brut)
    except Exception:
        return {}
    out = {}
    for nom in ENTETES_TRI:
        val = h.get(nom)
        if val:
            out[nom] = " ".join(str(val).split())[:900]
    return out


def est_courrier(classe_message):
    """Vrai pour un mail (IPM.Note…) ET pour une invitation ou réponse de réunion
    (IPM.Schedule.Meeting…) : ne pas louper les réunions est le premier besoin.
    Faux pour le reste (accusés de lecture REPORT.*, tâches, contacts…)."""
    c = (classe_message or "IPM.Note").upper()
    return c.startswith("IPM.NOTE") or c.startswith("IPM.SCHEDULE.MEETING")


def decisions_retour(rows, categorie=CATEGORIE_TRAITE):
    """À partir de lignes (message_id, source_ref, etat, tb_sync, a_categorie_dans_outlook
    [, lieu]), renvoie les actions de retour-mail, SANS COM — pour pouvoir les tester.
    Renvoie {marquer:[(mid,ref)], retirer:[(mid,ref)], rouvrir:[mid], traiter:[mid], ranges:[mid]}.
      - marquer : cockpit dit « traité », Outlook pas encore → poser étiquette + lu.
      - retirer : cockpit a rouvert, Outlook a encore l'étiquette → la retirer.
      - rouvrir : l'utilisateur a retiré l'étiquette dans Outlook → sortir du cockpit.
      - traiter : l'utilisateur a posé l'étiquette dans Outlook → traité au cockpit.
      - ranges  : l'utilisateur a supprimé le mail ou l'a déplacé hors des dossiers relevés
                  (lieu == "range") → traité au cockpit (il l'a géré à sa façon), comme sous
                  Thunderbird. Un mail INTROUVABLE (lieu None : Outlook fermé, hors ligne…)
                  n'est jamais pris pour un rangement.
    """
    marquer, retirer, rouvrir, traiter, ranges = [], [], [], [], []
    for row in rows:
        mid, ref, etat, tb, a_cat = row[:5]
        lieu = row[5] if len(row) > 5 else "suivi"
        if lieu == "range":
            if etat is None:
                ranges.append(mid)
            continue                              # plus dans la boîte : rien à y écrire
        traite_cockpit = (etat == "traite")
        applique = (tb == "traite")
        if traite_cockpit and not applique and ref:
            marquer.append((mid, ref))
        elif applique and not traite_cockpit and ref:
            retirer.append((mid, ref))
        if applique and a_cat is False:          # l'utilisateur a enlevé l'étiquette
            rouvrir.append(mid)
        if (a_cat is True) and not traite_cockpit and not applique:
            traiter.append(mid)                   # l'utilisateur a posé l'étiquette
    return {"marquer": marquer, "retirer": retirer, "rouvrir": rouvrir, "traiter": traiter,
            "ranges": ranges}


def lieu_item(id_dossier, ids_suivis, id_corbeille):
    """'suivi' (dans un dossier relevé), 'range' (corbeille ou autre dossier) ou None
    (inconnu). Pur : les identifiants de dossiers (StoreID/EntryID) sont lus par l'appelant."""
    if not id_dossier:
        return None
    if id_dossier == id_corbeille:
        return "range"
    return "suivi" if id_dossier in ids_suivis else "range"


def inserer_brouillon(corps_reponse, brouillon, html):
    """Place le brouillon AU-DESSUS du message cité d'une réponse Outlook (même règle que
    l'extension Thunderbird). HTML : texte échappé, paragraphes, juste après <body…>."""
    if not html:
        return brouillon + "\r\n\r\n" + (corps_reponse or "")
    import html as _h
    import re
    paras = re.split(r"\n{2,}", brouillon.replace("\r\n", "\n"))
    bloc = "<p>" + "</p><p>".join(_h.escape(p, quote=False).replace("\n", "<br>") for p in paras) + "</p>"
    b = corps_reponse or ""
    return re.sub(r"<body[^>]*>", lambda m: m.group(0) + bloc, b, count=1, flags=re.I) if re.search(r"<body[^>]*>", b, re.I) else bloc + b


# ───────────────────────── Adaptateur COM (Windows seulement) ─────────────────────────
def disponible():
    try:
        import win32com.client  # noqa: F401
        return True
    except Exception:
        return False


def _namespace():
    # Le service relève depuis un fil secondaire : COM doit y être initialisé, sinon
    # Dispatch échoue (« CoInitialize has not been called »). Sans effet si déjà fait.
    try:
        import pythoncom
        pythoncom.CoInitialize()
    except Exception:
        pass
    import win32com.client
    return win32com.client.Dispatch("Outlook.Application").GetNamespace("MAPI")


def _prop(item, tag, defaut=""):
    try:
        return item.PropertyAccessor.GetProperty(tag) or defaut
    except Exception:
        return defaut


def _smtp_expediteur(item):
    """Adresse SMTP réelle, y compris pour un expéditeur Exchange (type 'EX')."""
    try:
        if str(getattr(item, "SenderEmailType", "") or "").upper() == "EX":
            try:
                return item.Sender.GetExchangeUser().PrimarySmtpAddress or ""
            except Exception:
                return _prop(item, "http://schemas.microsoft.com/mapi/proptag/0x39FE001F",
                             str(getattr(item, "SenderEmailAddress", "") or ""))
        return str(getattr(item, "SenderEmailAddress", "") or "")
    except Exception:
        return ""


def _destinataires(item):
    """(to[], cc[]) en adresses SMTP, via la collection Recipients (Type 1=To, 2=Cc)."""
    to, cc = [], []
    try:
        for r in item.Recipients:
            adr = ""
            try:
                adr = (r.AddressEntry.GetExchangeUser().PrimarySmtpAddress
                       if (r.AddressEntry and str(r.Type) and
                           str(getattr(r.AddressEntry, "Type", "")).upper() == "EX")
                       else r.Address) or r.Address or ""
            except Exception:
                adr = getattr(r, "Address", "") or ""
            if not adr:
                continue
            (cc if int(getattr(r, "Type", 1)) == 2 else to).append(adr)
    except Exception:
        pass
    return to, cc


def _recu_iso(item):
    try:
        t = item.ReceivedTime
        if t:
            return datetime(t.year, t.month, t.day, t.hour, t.minute, t.second,
                            tzinfo=timezone.utc).isoformat()
    except Exception:
        pass
    return ""


def lire_mailitem(item):
    """Extrait les valeurs plates d'un MailItem Outlook (aucune reconstruction ici).
    Tout est en accès attribut/COM ; se teste avec un faux objet exposant les mêmes noms."""
    to, cc = _destinataires(item)
    de_adresse = _smtp_expediteur(item)
    sujet = str(getattr(item, "Subject", "") or "")
    recu = _recu_iso(item)
    mid = message_id_depuis(str(_prop(item, PR_INTERNET_MESSAGE_ID, "")), recu, de_adresse, sujet)
    pj = []
    try:
        for a in item.Attachments:
            pj.append(str(getattr(a, "FileName", "") or ""))
    except Exception:
        pass
    return {
        "de_nom": str(getattr(item, "SenderName", "") or ""),
        "de_adresse": de_adresse,
        "entetes": entetes_tri_depuis(str(_prop(item, PR_TRANSPORT_HEADERS, "") or "")),
        "to": to, "cc": cc, "sujet": sujet, "recu_iso": recu,
        "corps": str(getattr(item, "Body", "") or ""),
        "pieces_jointes": pj,
        "message_id": mid,
        "entry_id": str(getattr(item, "EntryID", "") or ""),
    }


def _envoye_iso(item):
    """Date d'envoi (SentOn) en ISO UTC ; '' si absente."""
    try:
        t = item.SentOn
        if t:
            return datetime(t.year, t.month, t.day, t.hour, t.minute, t.second,
                            tzinfo=timezone.utc).isoformat()
    except Exception:
        pass
    return ""


def lire_envoi(item):
    """Valeurs utiles d'un message ENVOYÉ (moteur 2.4) : identifiant, date, destinataires,
    objet, In-Reply-To, References. Testable avec un faux objet."""
    to, cc = _destinataires(item)
    sujet = str(getattr(item, "Subject", "") or "")
    envoye = _envoye_iso(item)
    mid = message_id_depuis(str(_prop(item, PR_INTERNET_MESSAGE_ID, "")), envoye, "", sujet)
    ids = lambda v: [x.strip() for x in str(v or "").replace(">", "> ").split()
                     if x.strip().startswith("<")]
    irt = ids(_prop(item, PR_IN_REPLY_TO_ID, ""))
    return {"message_id": mid, "date": envoye, "a": to + cc, "sujet": sujet,
            "in_reply_to": irt[0].strip("<>") if irt else "",
            "refs": [x.strip("<>") for x in ids(_prop(item, PR_INTERNET_REFERENCES, ""))]}


def relever_envoyes(cfg, cx, C, max_par_cycle=2000):
    """Indexe le dossier « Éléments envoyés » (le plus récent d'abord). S'arrête au premier
    bloc déjà connu : les cycles suivants ne relisent pas tout le dossier."""
    ns = _namespace()
    try:
        dossier = ns.GetDefaultFolder(OL_FOLDER_SENT)
    except Exception:
        return 0
    items = dossier.Items
    try:
        items.Sort("[SentOn]", True)
    except Exception:
        pass
    n, deja, lus = 0, 0, 0
    for item in items:
        lus += 1
        if lus > max_par_cycle or deja >= 50:
            break
        try:
            if not est_courrier(str(getattr(item, "MessageClass", "") or "IPM.Note")):
                continue
            v = lire_envoi(item)
        except Exception:
            continue
        if C.enregistrer_envoi(cx, v["message_id"], v["date"], v["a"], v["sujet"],
                               v["in_reply_to"], v["refs"], "outlook"):
            n += 1
            deja = 0
        else:
            deja += 1
    cx.commit()
    return n


def _dossiers_a_relever(ns, cfg):
    """Dossiers à relever : Boîte de réception par défaut, ou liste configurée
    'outlook_dossiers' (chemins 'Compte/Dossier')."""
    noms = cfg.get("outlook_dossiers") or []
    if not noms:
        return [ns.GetDefaultFolder(OL_FOLDER_INBOX)]
    dossiers = []
    for chemin in noms:
        cur = None
        for i, part in enumerate(chemin.split("/")):
            cur = (ns.Folders(part) if i == 0 else cur.Folders(part))
        if cur:
            dossiers.append(cur)
    return dossiers


def relever(cfg, cx, C, limite=None):
    """Relève COM : archive chaque nouveau mail en .eml (+ .msg coffre-fort) et l'indexe.
    Le classement (déterministe + IA) reste assuré par les commandes existantes."""
    ns = _namespace()
    dest_root = Path(cfg["dossier_destination"])
    max_ex = int(cfg.get("ia_extrait_max", C.PARAMS.get("ia_extrait_max", 4000)))
    vus = {r[0] for r in cx.execute("SELECT message_id FROM messages").fetchall()}
    # EntryID déjà relevés : on les écarte AVANT de lire l'item (corps, destinataires,
    # résolution Exchange…), sinon chaque cycle relisait toute la boîte.
    refs = {r[0] for r in cx.execute(
        "SELECT source_ref FROM messages WHERE source_ref IS NOT NULL").fetchall()}
    faits, doublons = 0, 0
    import email as _email
    for dossier in _dossiers_a_relever(ns, cfg):
        items = dossier.Items
        try:
            items.Sort("[ReceivedTime]", True)
        except Exception:
            pass
        n = 0
        connus_d_affilee = 0
        for item in items:
            if refs and connus_d_affilee >= ARRET_APRES_CONNUS:
                break                       # le reste de la boîte est déjà archivé
            try:
                if not est_courrier(str(getattr(item, "MessageClass", "") or "IPM.Note")):
                    continue
                if str(getattr(item, "EntryID", "") or "") in refs:
                    doublons += 1
                    connus_d_affilee += 1
                    continue
                v = lire_mailitem(item)
            except Exception:
                continue
            if v["message_id"] in vus:
                doublons += 1
                connus_d_affilee += 1
                continue
            connus_d_affilee = 0
            eml_bytes = construire_eml(v)
            dt = v["recu_iso"][:10].replace("-", "/") or datetime.now().strftime("%Y/%m")
            dossier_dest = dest_root / dt
            dossier_dest.mkdir(parents=True, exist_ok=True)
            base = C.nom_libre(dossier_dest,
                               f"{C._slug_expediteur(v['de_adresse'])}__{C._slug(v['sujet'])}"
                               f"__{C._hash6(v['message_id'])}", ".eml")
            base.write_bytes(eml_bytes)
            try:                                   # coffre-fort natif Outlook
                item.SaveAs(str(base.with_suffix(".msg")), OL_MSG)
            except Exception:
                pass
            msg = _email.message_from_bytes(eml_bytes)
            extrait = C._corps_texte(msg, max_ex)
            cx.execute(
                """INSERT OR IGNORE INTO messages
                   (message_id, de_adresse, destinataires, copies, date_mail, sujet,
                    fichier_eml, fichier_json, pieces_jointes, dossier_src, ingere_at,
                    extrait, source_ref, source_type)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (v["message_id"], f"{v['de_nom']} <{v['de_adresse']}>".strip(),
                 json.dumps(v["to"], ensure_ascii=False), json.dumps(v["cc"], ensure_ascii=False),
                 v["recu_iso"], v["sujet"], str(base), "",
                 json.dumps([{"nom": p} for p in v["pieces_jointes"]], ensure_ascii=False),
                 "Outlook", datetime.now(timezone.utc).isoformat(),
                 extrait, v["entry_id"], "outlook"),
            )
            vus.add(v["message_id"])
            faits += 1
            n += 1
            if limite and n >= limite:
                break
    cx.commit()
    return faits, doublons


def adresses_du_profil():
    """Adresses SMTP des comptes configurés dans Outlook (le collègue n'a rien à saisir) :
    Account.SmtpAddress, et pour Exchange l'adresse principale de l'utilisateur courant."""
    ns = _namespace()
    brutes = []
    try:
        for compte in ns.Accounts:
            try:
                brutes.append(compte.SmtpAddress)
            except Exception:
                pass
            try:
                brutes.append(compte.CurrentUser.AddressEntry.GetExchangeUser().PrimarySmtpAddress)
            except Exception:
                pass
    except Exception:
        pass
    try:
        brutes.append(ns.CurrentUser.AddressEntry.GetExchangeUser().PrimarySmtpAddress)
    except Exception:
        pass
    return nettoyer_adresses(brutes)


def _assurer_categorie(ns):
    """Crée la catégorie « Traité IAMail » (verte) si absente."""
    try:
        cats = ns.Categories
        for c in cats:
            if c.Name == CATEGORIE_TRAITE:
                return
        cats.Add(CATEGORIE_TRAITE, 4)   # 4 ≈ vert (olCategoryColorGreen)
    except Exception:
        pass


def _a_categorie(item):
    try:
        return CATEGORIE_TRAITE in [c.strip() for c in (item.Categories or "").split(",")]
    except Exception:
        return None


def appliquer_retour(cfg, cx, C):
    """Retour-mail Outlook, en un seul processus (pas d'extension) :
    cockpit → Outlook (étiquette + lu) et Outlook → cockpit (étiquette posée/retirée)."""
    ns = _namespace()
    _assurer_categorie(ns)
    appliquer_spam(ns, cx)
    # Bornage : les 30 derniers jours, plus tout ce qui attend encore d'être appliqué —
    # interroger chaque item de toute la boîte à chaque cycle était trop lent.
    depuis = (datetime.now(timezone.utc) - timedelta(days=JOURS_RETOUR)).isoformat()
    rows = cx.execute(
        "SELECT message_id, source_ref, etat, tb_sync FROM messages "
        "WHERE source_type='outlook' AND source_ref IS NOT NULL "
        "AND COALESCE(spam,'') NOT IN ('a_deplacer','deplace') "
        # Plusieurs boîtes Outlook sur le poste : chacune ne juge que ses propres mails
        # (sinon un mail de l'autre boîte, hors de ses dossiers, passerait pour « rangé »).
        "AND (? IS NULL OR COALESCE(boite, ?) = ?) "
        "AND (date_mail >= ? OR COALESCE(etat,'') != COALESCE(tb_sync,''))",
        (cfg.get("_boite"), cfg.get("_boite"), cfg.get("_boite"), depuis)).fetchall()
    try:
        suivis = {_id_dossier(f) for f in _dossiers_a_relever(ns, cfg)}
        corbeille = _id_dossier(ns.GetDefaultFolder(OL_FOLDER_DELETED))
    except Exception:
        suivis, corbeille = set(), None
    # État Outlook courant (étiquette présente ? toujours dans un dossier relevé ?).
    enrichies = []
    for mid, ref, etat, tb in rows:
        a_cat, lieu = None, None
        if ref:
            try:
                it = ns.GetItemFromID(ref)
                a_cat = _a_categorie(it)
                lieu = lieu_item(_id_dossier(it.Parent), suivis, corbeille) if suivis else "suivi"
            except Exception:
                a_cat, lieu = None, None
        enrichies.append((mid, ref, etat, tb, a_cat, lieu))
    d = decisions_retour(enrichies)

    for mid, ref in d["marquer"]:
        try:
            it = ns.GetItemFromID(ref)
            cats = [c.strip() for c in (it.Categories or "").split(",") if c.strip()]
            if CATEGORIE_TRAITE not in cats:
                cats.append(CATEGORIE_TRAITE)
            it.Categories = ", ".join(cats)
            it.UnRead = False
            it.Save()
            cx.execute("UPDATE messages SET tb_sync='traite' WHERE message_id=?", (mid,))
        except Exception:
            pass
    for mid, ref in d["retirer"]:
        try:
            it = ns.GetItemFromID(ref)
            cats = [c.strip() for c in (it.Categories or "").split(",")
                    if c.strip() and c.strip() != CATEGORIE_TRAITE]
            it.Categories = ", ".join(cats)
            it.Save()
            cx.execute("UPDATE messages SET tb_sync=NULL WHERE message_id=?", (mid,))
        except Exception:
            pass
    for mid in d["rouvrir"]:
        cx.execute("UPDATE messages SET etat=NULL, tb_sync=NULL "
                   "WHERE message_id=? AND tb_sync='traite'", (mid,))
    for mid in d["traiter"]:
        cx.execute("UPDATE messages SET etat='traite', tb_sync='traite' "
                   "WHERE message_id=? AND (etat IS NULL OR etat!='traite')", (mid,))
    for mid in d["ranges"]:
        # Supprimé ou déplacé dans Outlook : traité au cockpit ; le mail reste à l'archive.
        cx.execute("UPDATE messages SET etat='traite' WHERE message_id=? AND etat IS NULL", (mid,))
    cx.commit()
    return d


def appliquer_spam(ns, cx):
    """Courrier indésirable : 'a_deplacer' → dossier « Courrier indésirable » d'Outlook ;
    'a_restaurer' (« Pas un spam ») → Boîte de réception. Move() rend un nouvel EntryID :
    on le garde pour retrouver le mail. Rien n'est supprimé (le .eml reste à l'archive)."""
    faits = {"deplaces": [], "restaures": []}
    rows = cx.execute("SELECT message_id, source_ref, spam FROM messages WHERE source_type='outlook' "
                      "AND source_ref IS NOT NULL AND spam IN ('a_deplacer','a_restaurer')").fetchall()
    if not rows:
        return faits
    try:
        indesirables = ns.GetDefaultFolder(OL_FOLDER_JUNK)
        reception = ns.GetDefaultFolder(OL_FOLDER_INBOX)
    except Exception:
        return faits
    for mid, ref, spam in rows:
        try:
            it = ns.GetItemFromID(ref)
            if spam == "a_deplacer":
                nouveau = it.Move(indesirables)
                cx.execute("UPDATE messages SET spam='deplace', source_ref=? WHERE message_id=?",
                           (str(getattr(nouveau, "EntryID", "") or ref), mid))
                faits["deplaces"].append(mid)
            else:
                nouveau = it.Move(reception)
                cx.execute("UPDATE messages SET spam='refuse', etat=NULL, source_ref=? "
                           "WHERE message_id=?", (str(getattr(nouveau, "EntryID", "") or ref), mid))
                faits["restaures"].append(mid)
        except Exception:
            pass                                  # Outlook fermé, mail introuvable : au prochain cycle
    cx.commit()
    return faits


def _id_dossier(dossier):
    try:
        return f"{dossier.StoreID}|{dossier.EntryID}"
    except Exception:
        return None


def ouvrir_reponse(entry_id, brouillon):
    """Ouvre la fenêtre « Répondre » d'Outlook sur ce mail, brouillon au-dessus du message
    cité. N'ENVOIE RIEN : la fenêtre s'affiche, l'utilisateur relit et envoie lui-même."""
    ns = _namespace()
    rep = ns.GetItemFromID(entry_id).Reply()
    if int(getattr(rep, "BodyFormat", 0) or 0) == OL_FORMAT_HTML:
        rep.HTMLBody = inserer_brouillon(rep.HTMLBody, brouillon, True)
    else:
        rep.Body = inserer_brouillon(rep.Body, brouillon, False)
    rep.Display(False)
    return True
