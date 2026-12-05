#!/usr/bin/env python3
# Tests du script de retour d'absence (bibliothèque standard, aucun appel réseau : le
# serveur IMAP et l'IA sont simulés). Lancer :
#   python3 -I outils/retour-absence/tests/test_retour_absence.py
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ICI = Path(__file__).resolve().parent
sys.path.insert(0, str(ICI.parent))
import retour_absence as R          # noqa: E402  (ajoute aussi compagnon/ au chemin)
C, I = R.C, R.imap


def jour(n):
    return (datetime.now() + timedelta(days=n)).strftime("%Y-%m-%d")


def _brut(mid, de, a, sujet, date, corps="Bonjour.", irt=None):
    from email.message import EmailMessage
    m = EmailMessage()
    m["Message-ID"], m["From"], m["To"], m["Subject"] = f"<{mid}>", de, a, sujet
    m["Date"] = date.strftime("%a, %d %b %Y %H:%M:%S +0000")
    if irt:
        m["In-Reply-To"] = f"<{irt}>"
    m.set_content(corps)
    return bytes(m)


class FauxIMAP:
    """Serveur IMAP simulé : enregistre chaque commande, refuse toute écriture."""

    def __init__(self, boites):
        self.boites, self.courant, self.cmds = boites, None, []

    def list(self):
        self.cmds.append(("LIST",))
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"',
                      b'(\\HasNoChildren \\Sent) "/" "Sent"',
                      b'(\\HasNoChildren \\Trash) "/" "Trash"',
                      b'(\\HasNoChildren) "/" "Chorale &AMk-t&AOk-"']

    def select(self, nom, readonly=False):
        self.cmds.append(("SELECT", nom, readonly))
        self.courant = nom.strip('"')
        return "OK", [str(len(self.boites.get(self.courant, {}).get("msgs", {}))).encode()]

    def response(self, code):
        return code, [str(self.boites[self.courant]["uv"]).encode()]

    def uid(self, cmd, *args):
        self.cmds.append(("UID", cmd) + args)
        msgs = self.boites[self.courant]["msgs"]
        if cmd == "SEARCH":
            return "OK", [" ".join(str(u) for u in sorted(msgs)).encode()]
        if cmd == "FETCH":
            lot, items = args
            assert "PEEK" in items, "lecture sans PEEK : le serveur marquerait lu"
            out = []
            for u in [int(x) for x in lot.split(",")]:
                brut, flags = msgs[u]
                if "HEADER.FIELDS" in items:
                    brut = brut.split(b"\n\n")[0] + b"\n\n"
                out.append((f"{u} (UID {u} FLAGS ({' '.join(flags)}) BODY[] {{{len(brut)}}}"
                            .encode(), brut))
                out.append(b")")
            return "OK", out
        raise AssertionError(f"commande d'écriture interdite : {cmd}")

    def logout(self):
        self.cmds.append(("LOGOUT",))




class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dossier = Path(self.tmp.name) / "retour"
        now = datetime.now(timezone.utc)
        self.faux = FauxIMAP({
            "INBOX": {"uv": 7, "msgs": {
                1: (_brut("a1@x", "Jean <jean@client.be>", "moi@ccl.be", "Devis chorale",
                          now - timedelta(days=40)), []),
                2: (_brut("a2@x", "Lea <lea@client.be>", "moi@ccl.be", "Réunion",
                          now - timedelta(days=3)), ["\\Seen"])}},
            "Sent": {"uv": 9, "msgs": {
                5: (_brut("s1@x", "moi@ccl.be", "lea@client.be", "Re: Réunion",
                          now - timedelta(days=2), irt="a2@x"), ["\\Seen"])}},
        })
        self._connecter = I.connecter
        I.connecter = lambda p: self.faux
        os.environ.pop(I.VAR_MOT_DE_PASSE, None)

    def tearDown(self):
        I.connecter = self._connecter
        os.environ.pop(I.VAR_MOT_DE_PASSE, None)
        self.tmp.cleanup()


class Collecteur(Base):
    def test_parametres_infomaniak_et_garde_fous(self):
        p = I.parametres({"imap": {"fournisseur": "infomaniak", "adresse": "moi@ccl.be",
                                   "mot_de_passe": "x"}})
        self.assertEqual((p["serveur"], p["port"], p["securite"], p["identifiant"]),
                         ("mail.infomaniak.com", 993, "ssl", "moi@ccl.be"))
        self.assertEqual(I.manque(p), "")
        self.assertIn("mot de passe", I.manque(dict(p, mot_de_passe="")))
        self.assertIn("OAuth2", I.manque(dict(p, serveur="outlook.office365.com")))

    def test_logique_pure(self):
        self.assertEqual(I.date_imap(datetime(2026, 9, 5)), "05-Sep-2026")
        self.assertEqual(I.critere_depuis(0), ["ALL"])
        self.assertEqual(I.decoder_utf7("Chorale &AMk-t&AOk-"), "Chorale Été")
        ds = I.analyser_list(self.faux.list()[1])
        self.assertEqual(I.dossier_envoyes(ds)["nom"], "Sent")
        self.assertEqual([d["nom"] for d in I.dossiers_a_relever(ds, [])], ["INBOX"])
        self.assertEqual([d["nom"] for d in I.dossiers_a_relever(ds, ["*"])],
                         ["INBOX", "Chorale Été"])
        r = I.analyser_fetch([(b"1 (UID 12 BODY[] {3}", b"abc"), b" FLAGS (\\Seen))"])
        self.assertEqual((r[0]["uid"], r[0]["flags"], r[0]["corps"]), (12, ["\\Seen"], b"abc"))

    def test_connexion_ssl_sans_starttls_et_erreur_lisible(self):
        I.connecter = self._connecter
        appels = []

        class Faux:
            def __init__(self, hote, port, ssl_context=None):
                appels.append(("ouvre", hote, port))

            def starttls(self, **k):
                appels.append(("starttls",))

            def login(self, u, m):
                appels.append(("login", u))
                if m != "bon":
                    raise I.imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Authentication failed.")
        vrai = I.imaplib.IMAP4_SSL
        I.imaplib.IMAP4_SSL = Faux
        try:
            p = I.parametres({"imap": {"fournisseur": "infomaniak", "adresse": "moi@ccl.be",
                                       "mot_de_passe": "bon"}})
            I.connecter(p)
            self.assertEqual(appels, [("ouvre", "mail.infomaniak.com", 993), ("login", "moi@ccl.be")])
            with self.assertRaises(I.ImapErreur) as e:
                I.connecter(dict(p, mot_de_passe="mauvais"))
            self.assertIn("Service Mail", str(e.exception))
        finally:
            I.imaplib.IMAP4_SSL = vrai


class Script(Base):
    def lancer(self, *extra):
        os.environ[I.VAR_MOT_DE_PASSE] = "secret"
        R.main(["--depuis", jour(-90), "--adresse", "moi@ccl.be", "--dossier",
                str(self.dossier), "--sans-ia", "--pas-de-navigateur", *extra])

    def test_dossier_separe_lecture_seule_et_debriefing(self):
        self.lancer()
        cfg = json.loads((self.dossier / "config.json").read_text(encoding="utf-8"))
        self.assertNotIn("mot_de_passe", json.dumps(cfg))           # jamais sur le disque
        self.assertEqual(cfg["base_sqlite"], str(self.dossier / "index.sqlite3"))
        cx = sqlite3.connect(cfg["base_sqlite"])
        self.assertEqual(dict(cx.execute("SELECT message_id, non_lu FROM messages")),
                         {"a1@x": 1, "a2@x": 0})
        self.assertEqual(cx.execute("SELECT COUNT(*) FROM envoyes").fetchone()[0], 1)
        cx.close()
        # Toujours en EXAMINE, aucune écriture (le faux serveur refuse STORE & co).
        self.assertTrue(all(c[2] for c in self.faux.cmds if c[0] == "SELECT"))
        md = (self.dossier / f"debriefing-depuis-{jour(-90)}.md").read_text(encoding="utf-8")
        self.assertIn("Devis chorale", md)
        self.assertIn("Déjà réglé", md)          # « Réunion » : tu as répondu
        self.assertTrue((self.dossier / f"debriefing-depuis-{jour(-90)}.html").exists())
        # Relancer ne relit rien du serveur.
        self.faux.cmds.clear()
        self.lancer()
        self.assertFalse([c for c in self.faux.cmds if c[:2] == ("UID", "FETCH")])


class Debriefing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        p = d / "config.json"
        p.write_text(json.dumps({"dossier_staging": str(d / "in"), "dossier_destination": str(d / "a"),
                                 "base_sqlite": str(d / "i.sqlite3"), "mes_adresses": ["moi@ccl.be"]}),
                     encoding="utf-8")
        self.cfg = C.charger_config(p)
        C.charger_moteur(self.cfg)
        self.cx = C.connexion(self.cfg["base_sqlite"])
        C._assurer_colonnes(self.cx)

    def tearDown(self):
        self.cx.close()
        self.tmp.cleanup()

    def ins(self, mid, de="Jean Dupont <jean.dupont@client.be>", sujet="Sujet", jours=0, **k):
        d = (datetime.now(timezone.utc) - timedelta(days=jours, minutes=len(mid))).isoformat()
        base = {"categorie": "autre", "urgence": "normale", "pour_moi": 1, "bulk": 0,
                "important": 0, "suspect": 0, "expediteur_humain": 1}
        base.update(k)
        self.cx.execute("INSERT INTO messages (message_id,de_adresse,sujet,date_mail,"
                        "destinataires,copies,pieces_jointes) VALUES (?,?,?,?,?,?,?)",
                        (mid, de, sujet, d, '["moi@ccl.be"]', "[]", "[]"))
        for c, v in base.items():
            self.cx.execute(f"UPDATE messages SET {c}=? WHERE message_id=?", (v, mid))

    def juge(self, mid, urgence="normale", action=1, echeance="aucune", **k):
        v = {"ia_source": "mistral", "ia_urgence": urgence, "ia_action": action,
             "ia_echeance": echeance, "ia_categorie": "autre", "ia_tache": "Faire X",
             "ia_resume": "Résumé de X"}
        v.update(k)
        for c, val in v.items():
            self.cx.execute(f"UPDATE messages SET {c}=? WHERE message_id=?", (val, mid))

    def test_sections_du_retour_d_absence(self):
        self.ins("vieux", sujet="Avant l'absence", jours=120)
        self.ins("f1", sujet="Devis salle", jours=30)
        self.juge("f1", urgence="haute", ia_tache="Envoyer le devis", echeance=jour(5))
        self.ins("f2", sujet="Rapport annuel", jours=60)
        self.juge("f2", echeance=jour(-20), ia_tache="Rendre le rapport")
        self.ins("f3", sujet="Nouvelles du chantier", jours=10)
        self.juge("f3", action=0, urgence="basse", ia_tache=None,
                  ia_extensions=json.dumps({"evenement": {"date": jour(3), "heure": "10:00"}}))
        self.ins("nl", de="news@mail.pub.com", sujet="Soldes", bulk=1, categorie="newsletter", jours=5)
        self.ins("x1", sujet="Facture", suspect=1, jours=4)
        self.ins("r1", de="Lea <lea@client.be>", sujet="Réunion", jours=20)
        self.juge("r1")
        C.enregistrer_envoi(self.cx, "s1@x", (datetime.now(timezone.utc) - timedelta(days=19)).isoformat(),
                            ["lea@client.be"], "Re: Réunion", "r1")
        self.cx.commit()
        d = R.elements_debrief(self.cx, self.cfg, jour(-90))
        ids = {k: [e["id"] for e in v] for k, v in d["sections"].items()}
        self.assertEqual((ids["a_faire"], ids["echeance_passee"], ids["info"], ids["agenda"],
                          ids["regle"]), (["f1"], ["f2"], ["f3"], ["f3"], ["r1"]))
        self.assertEqual((d["chiffres"]["masse"], d["chiffres"]["suspects"]), (1, 1))
        md = R.debrief_markdown(d)
        self.assertIn("Envoyer le devis", md)
        self.assertNotIn("Avant l'absence", md)
        self.assertIn("Devis salle", R.page_html(d, "Synthèse."))


if __name__ == "__main__":
    unittest.main(verbosity=1)
