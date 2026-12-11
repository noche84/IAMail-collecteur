#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""IAMail — retour d'absence (script ponctuel, hors du programme principal).

Relève une boîte IMAP qui n'est configurée dans aucun logiciel de ce poste (ex. la boîte
du travail chez Infomaniak), la fait trier par le moteur IAMail, et produit un
DÉBRIEFING de tout ce qui s'est passé depuis une date : à faire, échéances passées,
agenda, questions, pour info, déjà réglé.

- Tout vit dans SON PROPRE dossier (config, base, archive) : rien ne se mélange avec
  la boîte habituelle du compagnon, et le programme installé chez les collègues n'en
  sait rien.
- STRICTEMENT EN LECTURE SEULE sur le serveur (EXAMINE + BODY.PEEK) : rien n'est marqué
  lu, déplacé ni supprimé. Les mails t'attendent tels quels dans ta messagerie.
- Le mot de passe est demandé à chaque lancement (ou lu dans IAMAIL_IMAP_MOT_DE_PASSE) ;
  il n'est jamais écrit sur le disque.

Exemple (Infomaniak, absence depuis le 5 septembre) :
    export MISTRAL_API_KEY=…
    python3 outils/retour-absence/retour_absence.py \
        --adresse arnaud@exemple.be --depuis 2026-09-05 \
        --profil-de ~/IAMail-compagnon/config.json --cockpit

Bibliothèque standard seule ; réutilise le compagnon (compagnon/iamail_compagnon.py)
comme bibliothèque, sans le modifier.
"""
import argparse
import getpass
import json
import os
import sqlite3
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

ICI = Path(__file__).resolve().parent
sys.path.insert(0, str(ICI))
sys.path.insert(1, str(ICI.parent.parent / "compagnon"))

import iamail_compagnon as C          # noqa: E402  (le compagnon, utilisé comme bibliothèque)
import collecteur_imap as imap        # noqa: E402

DOSSIER_DEFAUT = Path.home() / "IAMail-retour-absence"
CONTEXTE_JOURS = 30   # historique relevé AVANT la date d'absence (mémoire des expéditeurs)


SECTIONS_DEBRIEF = [
    ("a_faire", "Encore à faire"),
    ("echeance_passee", "Échéance passée pendant ton absence — vérifier si quelqu'un s'en est chargé"),
    ("agenda", "À venir dans ton agenda"),
    ("questions", "L'IA a besoin d'une précision"),
    ("info", "Pour info — ce qui s'est passé"),
    ("regle", "Déjà réglé — tu as répondu"),
]


def _depuis_iso(depuis):
    """'AAAA-MM-JJ' (ou ISO) → ISO UTC du début de ce jour (heure locale)."""
    d = datetime.strptime(str(depuis)[:10], "%Y-%m-%d")
    return d.astimezone(timezone.utc).isoformat() if d.tzinfo else \
        d.replace(tzinfo=datetime.now().astimezone().tzinfo).astimezone(timezone.utc).isoformat()


def elements_debrief(cx, cfg, depuis, aujourdhui=None):
    """Matière du débriefing de retour d'absence, regroupée par CONVERSATION.

    Une conversation = les messages reçus du même fil depuis 'depuis'. On garde son état
    le plus récent (le dernier message dit où en est l'affaire), et :
    - réglé : l'utilisateur a répondu après le dernier message (dossier Envoyés) ;
    - à faire / échéance passée : une action est attendue (jugement IA, ou à défaut tri
      par les règles « à moi » / important) ;
    - agenda : un événement annoncé à partir d'aujourd'hui ;
    - pour info : le reste. Jamais la masse non importante ni les suspects (comptés)."""
    auj = aujourdhui or datetime.now().strftime("%Y-%m-%d")
    plancher = _depuis_iso(depuis)
    cols = ["message_id", "de_adresse", "sujet", "date_mail", "ia_source", "ia_urgence",
            "ia_echeance", "ia_action", "ia_tache", "ia_resume", "ia_question",
            "ia_categorie", "ia_extensions", "urgence", "pour_moi", "important", "suspect",
            "etat", "non_lu", "bulk", "fichier_eml"]
    rows = [dict(zip(cols, r)) for r in cx.execute(
        "SELECT " + ", ".join(cols) + " FROM messages WHERE categorie IS NOT NULL "
        "AND date_mail >= ? ORDER BY date_mail", (plancher,)).fetchall()]
    envois = C.index_envoyes(cx)
    n_masse, n_suspects, n_total = 0, 0, len(rows)
    fils = {}
    for m in rows:
        juge = C._juge_par_ia(m["ia_source"]) and bool(m["ia_urgence"])
        if m["suspect"] == 1 or (juge and m["ia_categorie"] == "hameconnage"):
            n_suspects += 1
            continue
        if m["bulk"] == 1 and m["important"] != 1 and not juge:
            n_masse += 1
            continue
        if juge and m["ia_categorie"] in ("newsletter", "spam", "reponse_auto", "prospection") \
                and not m["ia_action"]:
            n_masse += 1
            continue
        m["juge"] = juge
        cle = C._sujet_fil(m["sujet"]) or m["message_id"]
        fils.setdefault(cle, []).append(m)

    sections = {k: [] for k, _ in SECTIONS_DEBRIEF}
    n_juges = 0
    for cle, msgs in fils.items():
        dernier = msgs[-1]
        juges = [m for m in msgs if m["juge"]]
        n_juges += len(juges)
        ref = juges[-1] if juges else dernier
        exts = [C._ext_json(m["ia_extensions"]) for m in juges]

        def a_action(m):
            if m["juge"]:
                return bool(m["ia_action"]) and C._ext_json(m["ia_extensions"]).get("concerne") != "autre"
            return m["pour_moi"] == 1 or m["important"] == 1
        action = any(a_action(m) for m in msgs)
        urg = [(m["ia_urgence"] if m["juge"] else (m["urgence"] or "normale")) for m in msgs]
        urgence = min(urg, key=lambda u: C.NIVEAU_RANG.get(u, 2))
        eches = [m["ia_echeance"] for m in juges if m["ia_echeance"] not in (None, "", "aucune")]
        echeance = eches[-1] if eches else None
        taches = [m["ia_tache"] for m in juges if m["ia_tache"] and a_action(m)]
        evts = [e.get("evenement") for e in exts
                if isinstance(e.get("evenement"), dict) and not e["evenement"].get("annule")
                and (e["evenement"].get("date") or "") >= auj]
        noms = []
        for m in msgs:
            n = C._nom_affiche(m["de_adresse"])
            if n not in noms:
                noms.append(n)
        rep = C.repondu_apres({"sujet": dernier["sujet"], "de_adresse": dernier["de_adresse"],
                             "date_mail": dernier["date_mail"]}, envois)
        d = C._local(C._dt_message(dernier["date_mail"]))
        e = {
            "id": dernier["message_id"], "sujet": C._sujet_court(dernier["sujet"] or "(sans objet)"),
            "qui": noms[:4], "n": len(msgs), "date": d.strftime("%d/%m") if d else "",
            "date_iso": dernier["date_mail"] or "", "urgence": urgence,
            "resume": ref["ia_resume"] if ref["juge"] else None,
            "tache": taches[-1] if taches else None, "echeance": echeance,
            "question": ref["ia_question"] if ref["juge"] else None,
            "juge": bool(juges), "traite": all(m["etat"] == "traite" for m in msgs),
            "non_lus": sum(1 for m in msgs if m["non_lu"] == 1),
            "repondu": (C._local(C._dt_message(rep)).strftime("%d/%m") if rep else None),
            "fichier_eml": dernier["fichier_eml"],
        }
        for ev in evts:
            sections["agenda"].append({**e, "evenement": ev})
        if e["question"] and not rep:
            sections["questions"].append(e)
        if rep or e["traite"]:
            sections["regle"].append(e)
        elif action and echeance and echeance < auj:
            sections["echeance_passee"].append(e)
        elif action:
            sections["a_faire"].append(e)
        else:
            sections["info"].append(e)

    # Tris stables : le plus récent d'abord, puis le plus urgent (et l'échéance la plus
    # proche) devant.
    for k in ("a_faire", "echeance_passee", "questions", "info", "regle"):
        sections[k].sort(key=lambda e: e["date_iso"], reverse=True)
    for k in ("a_faire", "echeance_passee", "questions"):
        sections[k].sort(key=lambda e: (C.NIVEAU_RANG.get(e["urgence"], 2),
                                        e["echeance"] or "9999-99-99"))
    sections["info"].sort(key=lambda e: C.NIVEAU_RANG.get(e["urgence"], 2))
    sections["agenda"].sort(key=lambda e: (e["evenement"].get("date") or "",
                                           e["evenement"].get("heure") or "99:99"))
    # Qui a le plus écrit pendant l'absence (hors masse) : une vue d'ensemble rapide.
    compte = {}
    for msgs in fils.values():
        for m in msgs:
            n = C._nom_affiche(m["de_adresse"])
            compte[n] = compte.get(n, 0) + 1
    top = sorted(compte.items(), key=lambda x: -x[1])[:8]
    a_juger = sum(1 for msgs in fils.values() for m in msgs if not m["juge"])
    return {"depuis": str(depuis)[:10], "aujourdhui": auj, "sections": sections,
            "chiffres": {"messages": n_total, "conversations": len(fils), "masse": n_masse,
                         "suspects": n_suspects, "a_juger": a_juger, "juges": n_juges},
            "expediteurs": top}


def _ligne_debrief(e, avec_resume=True):
    t = f"{e['sujet']} — {', '.join(e['qui'])}"
    if e["n"] > 1:
        t += f" ({e['n']} messages)"
    t += f", dernier le {e['date']}"
    out = [t]
    if e.get("evenement"):
        ev = e["evenement"]
        out.append(f"📅 {ev.get('date', '')}{(' à ' + ev['heure']) if ev.get('heure') else ''}"
                   + (f" — {ev['lieu']}" if ev.get("lieu") else ""))
    if e["tache"]:
        out.append(f"→ {e['tache']}")
    if e["echeance"]:
        out.append(f"échéance {e['echeance']}")
    if avec_resume and e["resume"]:
        out.append(e["resume"])
    if e.get("question"):
        out.append(f"❓ {e['question']}")
    if e["repondu"]:
        out.append(f"tu as répondu le {e['repondu']}")
    if not e["juge"]:
        out.append("(pas encore jugé par l'IA : classé par les règles)")
    return out


def debrief_markdown(d, synthese=None, maxi_info=40):
    """Débriefing en Markdown (fichier à garder, à imprimer, à relire au bureau)."""
    c = d["chiffres"]
    L = [f"# Débriefing — depuis le {d['depuis']}", "",
         f"{c['messages']} messages reçus, {c['conversations']} conversations ; "
         f"{c['masse']} newsletters et publicités mises de côté, "
         f"{c['suspects']} message(s) suspect(s) écartés."]
    if c["a_juger"]:
        L.append(f"⚠ {c['a_juger']} message(s) pas encore jugés par l'IA : "
                 f"lance « analyser-ia --jours N » pour un débriefing complet.")
    if synthese:
        L += ["", "## Vue d'ensemble", "", synthese]
    for cle, titre in SECTIONS_DEBRIEF:
        items = d["sections"][cle]
        if not items:
            continue
        L += ["", f"## {titre} ({len(items)})", ""]
        lim = maxi_info if cle in ("info", "regle") else None
        for e in items[:lim]:
            lignes = _ligne_debrief(e, avec_resume=cle != "regle")
            L.append(f"- **[{e['urgence']}]** {lignes[0]}")
            L += [f"  - {x}" for x in lignes[1:]]
        if lim and len(items) > lim:
            L.append(f"- … et {len(items) - lim} autre(s) (voir le cockpit)")
    if d["expediteurs"]:
        L += ["", "## Qui a le plus écrit", "",
              ", ".join(f"{n} ({k})" for n, k in d["expediteurs"])]
    return "\n".join(L) + "\n"


PROMPT_DEBRIEF = """Tu prépares le retour d'absence de {utilisateur_ou_quelquun}.
Ses mails depuis le {depuis} ont déjà été triés : tu reçois, par conversation, le résumé,
la tâche et l'échéance établis pour chacun. Écris en français une VUE D'ENSEMBLE de 8 à 15
lignes, en texte simple (pas de titres ni de listes à puces) :
1. ce qui l'attend en priorité à son retour (les affaires urgentes ou qui le visent),
2. les échéances dépassées pendant son absence qu'il devra vérifier,
3. les grands sujets et ce qui s'est passé, en une ou deux phrases.
N'invente rien : appuie-toi uniquement sur les éléments fournis. Cite les personnes par
leur nom. Réponds en JSON : {{"synthese": "…"}}"""


def entree_debrief_ia(d, maxi=60):
    L = [f"DATE DU JOUR : {d['aujourdhui']} — ABSENCE DEPUIS : {d['depuis']}"]
    for cle, titre in SECTIONS_DEBRIEF:
        if cle in ("regle", "questions"):
            continue
        items = d["sections"][cle][:maxi]
        if not items:
            continue
        L += ["", f"[{titre.upper()}]"]
        for e in items:
            if not e["juge"]:
                continue
            L.append(" | ".join(x for x in [
                e["sujet"], ", ".join(e["qui"]), f"urgence {e['urgence']}",
                f"tâche : {e['tache']}" if e["tache"] else "",
                f"échéance : {e['echeance']}" if e["echeance"] else "",
                (f"événement : {e['evenement'].get('date')}" if e.get("evenement") else ""),
                e["resume"] or ""] if x))
    return "\n".join(L)


def rediger_debrief_ia(cfg, d):
    """Vue d'ensemble rédigée par l'IA (un seul appel ; seuls des résumés déjà produits
    partent chez le fournisseur). None si pas d'IA ou réponse inutilisable."""
    cfg_ia = C._config_ia(cfg)
    if cfg_ia.get("fournisseur", "mock") == "mock" or not cfg_ia.get("cle"):
        return None
    u = cfg.get("utilisateur") or {}
    qui = (u.get("nom") or "la personne") + (f", {u['fonction']}" if u.get("fonction") else "")
    systeme = PROMPT_DEBRIEF.format(utilisateur_ou_quelquun=qui, depuis=d["depuis"])
    try:
        res = C._extraire_json(C.appeler_mistral(cfg_ia, systeme, entree_debrief_ia(d),
                                             modele=cfg_ia.get("modele_topo") or None,
                                             temperature=0.2))
        t = (res.get("synthese") if isinstance(res, dict) else "") or ""
        t = t.strip()
        return t if 40 <= len(t) <= 6000 else None
    except Exception as e:
        print(f"[{C.NOM}] vue d'ensemble IA indisponible ({e}).", file=sys.stderr)
        return None




def _h(x):
    return C._html_lib.escape(str(x if x is not None else ""))




def page_html(d, synthese=None):
    """Le débriefing en page HTML autonome (s'ouvre dans le navigateur, s'imprime)."""
    c = d["chiffres"]
    L = []
    for cle, titre in SECTIONS_DEBRIEF:
        items = d["sections"][cle]
        if not items:
            continue
        ouvert = " open" if cle in ("a_faire", "echeance_passee", "agenda", "questions") else ""
        L.append(f'<details class="sec"{ouvert}><summary>{_h(titre)} '
                 f'<span class="n">{len(items)}</span></summary>')
        for e in items[:300]:
            lignes = _ligne_debrief(e, avec_resume=cle != "regle")
            L.append(f'<div class="it u-{_h(e["urgence"])}"><div class="t">{_h(lignes[0])}</div>'
                     + "".join(f'<div class="l">{_h(x)}</div>' for x in lignes[1:]) + "</div>")
        L.append("</details>")
    vue = f'<div class="vue"><b>Vue d\'ensemble</b><br>{_h(synthese)}</div>' if synthese else ""
    alerte = (f'<div class="alerte">⚠ {c["a_juger"]} message(s) pas encore jugés par l\'IA : '
              f'classés par les seules règles.</div>') if c["a_juger"] else ""
    exp = ", ".join(f"{_h(n)} ({k})" for n, k in d["expediteurs"]) or "—"
    return f"""<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Débriefing depuis le {_h(d['depuis'])}</title><style>
body{{font:15px/1.45 system-ui,sans-serif;margin:0;background:#f6f7f9;color:#1d2433}}
main{{max-width:860px;margin:0 auto;padding:16px}}h1{{font-size:20px}}.m{{color:#555}}
.alerte,.vue{{border-radius:10px;padding:10px 14px;margin:10px 0;white-space:pre-wrap}}
.alerte{{background:#fffaeb;border:1px solid #fedf89}}.vue{{background:#fff;border:1px solid #e3e6ea}}
.sec{{background:#fff;border:1px solid #e3e6ea;border-radius:10px;margin:10px 0;padding:6px 14px}}
summary{{font-weight:600;cursor:pointer;padding:6px 0}}.n{{background:#eef;border-radius:10px;padding:1px 8px;font-size:13px}}
.it{{border-left:4px solid #d0d5dd;padding:6px 0 6px 10px;margin:6px 0}}.u-critique{{border-left-color:#d92d20}}
.u-haute{{border-left-color:#f79009}}.u-basse{{border-left-color:#98a2b3}}.t{{font-weight:500}}
.l{{color:#475467;font-size:14px}}@media print{{details{{display:block}}}}
</style></head><body><main>
<h1>📋 Débriefing — depuis le {_h(d['depuis'])}</h1>
<p class="m">{c['messages']} messages reçus, {c['conversations']} conversations ; {c['masse']}
newsletters et publicités mises de côté ; {c['suspects']} suspect(s) écarté(s).</p>
{alerte}{vue}{''.join(L)}
<p class="m">Qui a le plus écrit : {exp}</p>
<p class="m">Rien n'a été marqué comme lu sur le serveur : tes mails t'attendent tels quels.</p>
</main></body></html>"""


# ── Mise en œuvre ────────────────────────────────────────────────────────────
def preparer_dossier(args):
    """Crée (ou relit) la config PROPRE au retour d'absence, dans son dossier."""
    dossier = Path(args.dossier).expanduser()
    dossier.mkdir(parents=True, exist_ok=True)
    chemin = dossier / "config.json"
    cfg = json.loads(chemin.read_text(encoding="utf-8")) if chemin.exists() else {}
    cfg.update({
        "dossier_staging": str(dossier / "staging"),
        "dossier_destination": str(dossier / "archive"),
        "base_sqlite": str(dossier / "index.sqlite3"),
        "collecteur": "imap",
    })
    i = dict(cfg.get("imap") or {})
    for k, v in (("adresse", args.adresse), ("serveur", args.serveur), ("port", args.port),
                 ("identifiant", args.identifiant)):
        if v:
            i[k] = v
    if args.dossiers:
        i["dossiers"] = args.dossiers
    i.setdefault("fournisseur", "infomaniak")
    i.pop("mot_de_passe", None)                 # jamais sur le disque
    cfg["imap"] = i
    if i.get("adresse") and i["adresse"].lower() not in [a.lower() for a in cfg.get("mes_adresses", [])]:
        cfg.setdefault("mes_adresses", []).append(i["adresse"].lower())
    if args.profil_de:
        # Reprend « pour qui l'IA trie » et le réglage IA de la config habituelle,
        # sans rien y écrire.
        src = json.loads(Path(args.profil_de).expanduser().read_text(encoding="utf-8"))
        for k in ("utilisateur", "ia", "ia_extrait_max", "expediteurs_importants", "tts"):
            if k in src and k not in cfg:
                cfg[k] = src[k]
        for a in src.get("mes_adresses") or []:
            if a.lower() not in [x.lower() for x in cfg.setdefault("mes_adresses", [])]:
                cfg["mes_adresses"].append(a.lower())
    if "ia" not in cfg and os.environ.get("MISTRAL_API_KEY"):
        cfg["ia"] = {"fournisseur": "mistral", "endpoint": C.CONFIG_DEFAUT["ia"]["endpoint"],
                     "cle": "", "modele": "mistral-small-latest"}
    chemin.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    return chemin


def releve(cfg, depuis, mot_de_passe):
    jours = (datetime.now() - datetime.strptime(depuis, "%Y-%m-%d")).days + 1 + CONTEXTE_JOURS
    cfg = dict(cfg, imap=dict(cfg["imap"], jours=jours, mot_de_passe=mot_de_passe))
    p = imap.parametres(cfg)
    print(f"[retour] Connexion à {p['serveur']} ({p['identifiant']}) — lecture seule…")
    cx = C.connexion(cfg["base_sqlite"])
    C._assurer_colonnes(cx)
    try:
        faits, doublons = imap.relever(cfg, cx, C)
        print(f"[retour] {faits} nouveau(x) message(s) archivé(s), {doublons} déjà connu(s).")
        try:
            n = imap.relever_envoyes(cfg, cx, C)
            print(f"[retour] Envoyés : {n} nouvel(s) envoi(s) indexé(s).")
        except Exception as e:
            print(f"[retour] Envoyés illisibles ({e}) : « tu as répondu » sera incomplet.",
                  file=sys.stderr)
    finally:
        cx.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description="IAMail — débriefing de retour d'absence (IMAP, lecture seule)")
    ap.add_argument("--depuis", required=True, help="premier jour d'absence, AAAA-MM-JJ")
    ap.add_argument("--adresse", help="adresse mail de la boîte (la 1re fois)")
    ap.add_argument("--serveur", help="serveur IMAP (défaut : mail.infomaniak.com)")
    ap.add_argument("--port", type=int, help="port (défaut 993, SSL)")
    ap.add_argument("--identifiant", help="identifiant s'il diffère de l'adresse")
    ap.add_argument("--dossiers", nargs="*", help="dossiers à relever (défaut : boîte de "
                    "réception ; * = tous sauf Envoyés, Brouillons, Corbeille, Indésirables)")
    ap.add_argument("--dossier", default=str(DOSSIER_DEFAUT),
                    help=f"dossier de travail séparé (défaut : {DOSSIER_DEFAUT})")
    ap.add_argument("--profil-de", dest="profil_de",
                    help="config.json habituelle du compagnon : reprend ton profil et le réglage IA")
    ap.add_argument("--sans-releve", action="store_true", help="ne pas se connecter (déjà relevé)")
    ap.add_argument("--sans-ia", action="store_true", help="tri par les règles seulement (gratuit)")
    ap.add_argument("--oui", action="store_true", help="ne pas demander confirmation du coût IA")
    ap.add_argument("--pas-de-navigateur", action="store_true", dest="pas_de_navigateur",
                    help="ne pas ouvrir le débriefing dans le navigateur")
    ap.add_argument("--cockpit", action="store_true",
                    help="ouvre ensuite le cockpit sur CETTE base (port 8741)")
    args = ap.parse_args(argv)
    try:
        datetime.strptime(args.depuis, "%Y-%m-%d")
    except ValueError:
        raise SystemExit("--depuis : date attendue au format AAAA-MM-JJ")

    chemin = preparer_dossier(args)
    cfg = C.charger_config(chemin)
    C.charger_moteur(cfg)

    if not args.sans_releve:
        mdp = os.environ.get(imap.VAR_MOT_DE_PASSE) or getpass.getpass(
            "Mot de passe de l'adresse mail (Infomaniak : celui créé pour l'adresse dans le "
            "Service Mail) : ")
        try:
            releve(cfg, args.depuis, mdp)
        except imap.ImapErreur as e:
            raise SystemExit(f"IMAP : {e}")

    C.cmd_analyser(types.SimpleNamespace(config=str(chemin), retout=False, silencieux=True))

    if not args.sans_ia:
        jours = (datetime.now() - datetime.strptime(args.depuis, "%Y-%m-%d")).days + 1
        cx = sqlite3.connect(cfg["base_sqlite"])
        C._assurer_colonnes(cx)
        n = len(C.selection_ia(cx, False, jours))
        cx.close()
        cfg_ia = C._config_ia(cfg)
        if n and cfg_ia.get("fournisseur", "mock") == "mock":
            print("[retour] IA en mode bouchon : passe --profil-de <ta config> ou exporte "
                  "MISTRAL_API_KEY pour un vrai jugement.", file=sys.stderr)
        elif n:
            ok = args.oui or input(f"[retour] {n} message(s) à faire juger par l'IA "
                                   f"({n} appel(s) payant(s)). Continuer ? [o/N] ").strip().lower() in ("o", "oui", "y")
            if ok:
                C.cmd_analyser_ia(types.SimpleNamespace(config=str(chemin), mock=False,
                                                        retout=False, limite=None, jours=jours,
                                                        compter=False))

    cx = sqlite3.connect(cfg["base_sqlite"])
    d = elements_debrief(cx, cfg, args.depuis)
    cx.close()
    synthese = None if args.sans_ia else rediger_debrief_ia(cfg, d)
    dossier = Path(chemin).parent
    md = dossier / f"debriefing-depuis-{args.depuis}.md"
    html = md.with_suffix(".html")
    md.write_text(debrief_markdown(d, synthese), encoding="utf-8")
    html.write_text(page_html(d, synthese), encoding="utf-8")
    print(f"\n[retour] Débriefing : {html}\n[retour]             {md}")
    if not args.pas_de_navigateur:
        try:
            import webbrowser
            webbrowser.open(html.as_uri())
        except Exception:
            pass
    if args.cockpit:
        C.cmd_cockpit(types.SimpleNamespace(config=str(chemin), port=8741,
                                            pas_de_navigateur=args.pas_de_navigateur))


if __name__ == "__main__":
    main()
