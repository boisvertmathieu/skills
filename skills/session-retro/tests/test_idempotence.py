"""Idempotence, file d'attente hors ligne, essai à blanc, plafonds et verrou."""

import json
import tempfile
import unittest
from pathlib import Path

from aides import ServeurOTLP, attribut, copier_fixtures, ecrire_config, environnement, executer, port_ferme
from generer_fixtures import S3
from retro.etat import verrou


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dossier = Path(self.tmp.name)
        self.home = copier_fixtures(self.dossier)

    def tearDown(self):
        self.tmp.cleanup()

    def appels_modele(self) -> int:
        j = self.dossier / "journal-copilot.jsonl"
        return len(j.read_text().splitlines()) if j.is_file() else 0

    def lots(self) -> list[Path]:
        return sorted((self.dossier / "etat" / "file").glob("lot-*.json"))

    def etat(self) -> dict:
        return json.loads((self.dossier / "etat" / "etat.json").read_text())

    def lancer(self, *argv, endpoint="", scenario="valide", **surcharges):
        ecrire_config(self.dossier, self.home, endpoint=endpoint, **surcharges)
        with environnement(self.dossier, self.home, scenario=scenario):
            return executer(list(argv))


class TestIdempotence(Base):
    def test_deux_executions_n_envoient_qu_une_fois(self):
        with ServeurOTLP() as serveur:
            code, _, erreurs = self.lancer(endpoint=serveur.url)
            self.assertEqual(code, 0, erreurs)
            premiers = [attribut(e, "session_retro.id_finding") for e in serveur.enregistrements()]
            appels = self.appels_modele()
            self.assertEqual(appels, 4, "4 sessions terminées : S1, S2, S4, S5 (S3 est ouverte)")
            self.assertEqual(len(premiers), len(set(premiers)))
            self.assertGreater(len(premiers), 0)

            code, _, _ = self.lancer(endpoint=serveur.url)
            self.assertEqual(code, 0)
            self.assertEqual(self.appels_modele(), appels, "aucune session réanalysée")
            self.assertEqual(len(serveur.enregistrements()), len(premiers), "aucun constat renvoyé")
        statuts = {s["statut"] for s in self.etat()["sessions"].values()}
        self.assertLessEqual(statuts, {"envoyee", "sans_constat"})
        self.assertEqual(self.lots(), [])

    def test_sessions_d_analyse_ignorees(self):
        with ServeurOTLP() as serveur:
            self.lancer(endpoint=serveur.url)
            sessions_copilot = len(list((self.home / "session-state").iterdir()))
            self.assertGreater(sessions_copilot, 6, "le faux copilot crée une session par analyse")
            self.lancer(endpoint=serveur.url)
        self.assertEqual(self.appels_modele(), 4)
        self.assertEqual(len(self.etat()["internes"]), 4)

    def test_file_hors_ligne_puis_envoi(self):
        code, _, erreurs = self.lancer(endpoint=port_ferme())
        self.assertEqual(code, 0)
        self.assertIn("récepteur injoignable", erreurs)
        lots = self.lots()
        self.assertGreater(len(lots), 0)
        en_file = [c["id_finding"] for p in lots for c in json.loads(p.read_text())["findings"]]
        self.assertIn("en_file", {s["statut"] for s in self.etat()["sessions"].values()})
        appels = self.appels_modele()

        with ServeurOTLP() as serveur:
            code, _, _ = self.lancer(endpoint=serveur.url)
            self.assertEqual(code, 0)
            envoyes = [attribut(e, "session_retro.id_finding") for e in serveur.enregistrements()]
        self.assertEqual(sorted(envoyes), sorted(en_file))
        self.assertEqual(self.appels_modele(), appels, "la file est envoyée sans réanalyse")
        self.assertEqual(self.lots(), [])

    def test_reprise_apres_503_et_rejet_400(self):
        with ServeurOTLP(reponses=[503, 200, 400]) as serveur:
            code, _, erreurs = self.lancer(endpoint=serveur.url)
        self.assertEqual(code, 0)
        self.assertGreaterEqual(len(serveur.requetes), 3)
        self.assertIn("HTTP 400", erreurs)
        self.assertEqual(len(list((self.dossier / "etat" / "rejets").glob("lot-*.json"))), 1)

    def test_authentification_refusee_garde_la_file(self):
        with ServeurOTLP(reponses=[401] * 10) as serveur:
            self.lancer(endpoint=serveur.url)
        self.assertEqual(len(serveur.requetes), 1, "on s'arrête au premier refus d'authentification")
        self.assertGreater(len(self.lots()), 0)

    def test_reponses_invalides_reessayees_puis_abandonnees(self):
        for _ in range(3):
            self.lancer(scenario="malforme")
        self.assertEqual(self.appels_modele(), 8, "4 sessions x 2 tentatives au plus")
        tentatives = {s["tentatives"] for s in self.etat()["sessions"].values()}
        self.assertEqual(tentatives, {2})


class TestModesSansEffet(Base):
    def test_dry_run_n_ecrit_rien(self):
        with ServeurOTLP() as serveur:
            code, sortie, erreurs = self.lancer("--dry-run", endpoint=serveur.url)
        self.assertEqual(code, 0, erreurs)
        self.assertEqual(serveur.requetes, [])
        charge = json.loads(sortie)
        self.assertGreater(len(charge["resourceLogs"][0]["scopeLogs"][0]["logRecords"]), 0)
        self.assertFalse((self.dossier / "etat" / "etat.json").exists())
        self.assertFalse((self.dossier / "etat" / "cle-hmac").exists())
        self.assertEqual(self.lots(), [])

    def test_extraire_n_appelle_pas_le_modele(self):
        code, sortie, _ = self.lancer("--extraire")
        self.assertEqual(code, 0)
        self.assertEqual(self.appels_modele(), 0)
        self.assertEqual(len(json.loads(sortie)), 4)

    def test_session_ouverte_ciblee_en_essai(self):
        code, sortie, _ = self.lancer("--extraire", "--session", S3)
        self.assertEqual(len(json.loads(sortie)), 1)

    def test_status(self):
        self.lancer(endpoint=port_ferme())
        code, sortie, _ = self.lancer("--status", "--json")
        self.assertEqual(code, 0)
        statut = json.loads(sortie)
        self.assertGreater(statut["file_attente"], 0)
        self.assertTrue(statut["cle_hmac_presente"])
        self.assertEqual(statut["sessions_sur_disque"], 9)
        code, sortie, _ = self.lancer("--status")
        self.assertIn("file d'attente", sortie)


class TestPlafonds(Base):
    def test_plafond_de_sessions(self):
        self.lancer(plafonds={"sessions_par_execution": 2})
        self.assertEqual(self.appels_modele(), 2)
        self.lancer(plafonds={"sessions_par_execution": 2})
        self.assertEqual(self.appels_modele(), 4)

    def test_plafond_de_tokens_par_execution(self):
        code, _, erreurs = self.lancer(plafonds={"tokens_par_execution": 1000})
        self.assertEqual(self.appels_modele(), 0)
        self.assertIn("plafond_tokens", erreurs)

    def test_plafond_de_tokens_par_session(self):
        self.lancer(plafonds={"tokens_par_session": 100})
        self.assertEqual(self.appels_modele(), 0)
        self.assertEqual({s["statut"] for s in self.etat()["sessions"].values()}, {"trop_grosse"})


class TestVerrou(Base):
    def test_execution_concurrente_refusee_sans_erreur(self):
        ecrire_config(self.dossier, self.home)
        with verrou(self.dossier / "etat"):
            with environnement(self.dossier, self.home):
                code, _, erreurs = executer([])
        self.assertEqual(code, 0)
        self.assertIn("déjà en cours", erreurs)
        self.assertEqual(self.appels_modele(), 0)


if __name__ == "__main__":
    unittest.main()
