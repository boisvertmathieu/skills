"""Vérifie la couverture et les scores avec et sans les échecs de classification."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from evaluer_classification import evaluer


class TestEvaluation(unittest.TestCase):
    def test_bon_diagnostic_mauvaise_action_et_abstentions(self):
        a = dict(cible="c1", type="echec_execution", categorie="erreur", suggestions=["COMMANDE_A_CORRIGER"])
        b = dict(a, suggestions=["PREREQUIS_A_DOCUMENTER"])
        scores = evaluer(map(json.dumps, [
            {"attendus": [a], "obtenus": [b]}, {"attendus": [a], "obtenus": [a]},
            {"attendus": [a], "statut": "reportee"}, {"attendus": [], "obtenus": []},
            {"attendus": [], "obtenus": [a]}, {"attendus": [], "statut": "rejetee"},
        ]))
        self.assertEqual(scores["global"]["vrais_positifs"], 2)
        self.assertEqual(scores["actions"]["precision"], 1 / 3)
        self.assertEqual(scores["actions"]["rappel"], 1 / 3)
        self.assertEqual(scores["abstentions"], {"attendues_sur_sessions_analysees": 2, "correctes": 1})
        for codes in (["texte privé"], ["PRATIQUE_A_CONSERVER"], ["COMMANDE_A_CORRIGER"] * 2):
            with self.assertRaisesRegex(ValueError, "^cas invalide à la ligne 1$"):
                evaluer([json.dumps({"attendus": [dict(a, suggestions=codes)], "obtenus": []})])

    def test_corpus_de_pertinence_avec_classifieur_naif(self):
        tests = Path(__file__).resolve().parent
        racine = tests / "fixtures/pertinence"
        reponse = subprocess.run(
            [sys.executable, str(tests / "produire_corpus.py"), str(racine / "annotations.jsonl"),
             "--racine", str(racine), "--github", str(racine / "github")],
            capture_output=True, text=True, check=True, env={"PATH": os.environ["PATH"], "LANG": "C.UTF-8"},
        )
        scores = evaluer(reponse.stdout.splitlines())
        self.assertEqual(scores["actions"]["sessions_annotees"], 4)
        self.assertEqual(scores["actions"]["faux_negatifs"], 3)
        self.assertEqual(scores["corpus_complet"]["global"]["faux_negatifs"], 2)
        for texte in ("synthese", "exporter", "--compact", "description"):
            self.assertNotIn(texte, reponse.stdout)

    def test_references_locales_et_sessions_sans_constat(self):
        a = {"cible": "c1", "type": "echec_execution", "categorie": "erreur"}
        b = {"cible": "c2", "type": "bonne_delegation", "categorie": "bon_coup"}
        cas = [{"attendus": [a, b], "obtenus": [dict(a, confiance=0.7)]},
               {"attendus": [], "obtenus": [b]}, {"attendus": [], "obtenus": []},
               {"statut": "rejetee"}, {"statut": "reportee"}]
        scores = evaluer(map(json.dumps, cas))
        self.assertEqual(scores["sessions"], {"analysees": 3, "rejetees": 1, "reportees": 1})
        self.assertEqual(scores["taux_classification"], 0.6)
        self.assertEqual(scores["sans_annotations"], 2)
        self.assertIsNone(scores["corpus_complet"])
        self.assertEqual(scores["global"]["precision"], 0.5)
        self.assertEqual(scores["global"]["rappel"], 0.5)
        self.assertEqual(scores["par_type"]["bonne_delegation"]["faux_positifs"], 1)
        self.assertEqual(scores["par_type"]["bonne_delegation"]["faux_negatifs"], 1)
        self.assertIsNone(evaluer([])["global"]["precision"])
        self.assertIsNone(evaluer([])["taux_classification"])

    def test_rejet_et_report_comptent_dans_le_rappel_du_corpus(self):
        attendu = {"cible": "c1", "type": "echec_execution", "categorie": "erreur"}
        cas = [{"attendus": [attendu], "obtenus": [attendu]},
               {"attendus": [attendu], "statut": "rejetee"},
               {"attendus": [attendu], "statut": "reportee"}]
        scores = evaluer(map(json.dumps, cas))
        self.assertEqual(scores["global"]["rappel"], 1)
        self.assertEqual(scores["corpus_complet"]["global"]["rappel"], 1 / 3)
        self.assertEqual(scores["corpus_complet"]["par_type"]["echec_execution"]["faux_negatifs"], 2)

    def test_production_hors_ligne_sur_sessions_annotees(self):
        dossier = Path(__file__).resolve().parent
        for mode, statut in (("valide", "analysee"), ("prose", "rejetee"), ("echec", "reportee")):
            reponse = subprocess.run(
                [sys.executable, str(dossier / "produire_corpus.py"), str(dossier / "fixtures/annotations.jsonl")],
                capture_output=True, text=True, check=True,
                env={"PATH": os.environ["PATH"], "FAKE_COPILOT_MODE": mode, "LANG": "C.UTF-8"},
            )
            lignes = reponse.stdout.splitlines()
            self.assertEqual([json.loads(l)["statut"] for l in lignes], [statut, statut])
            scores = evaluer(lignes)
            if mode == "valide":
                self.assertEqual([f["cible"] for f in json.loads(lignes[0])["obtenus"]], ["c1", "c2"])
                self.assertEqual(scores["corpus_complet"]["global"]["vrais_positifs"], 2)
            else:
                self.assertEqual(scores["corpus_complet"]["global"]["faux_negatifs"], 4)
            for interdit in ("11111111-", "id_finding", "extrait", "pytest-gen"):
                self.assertNotIn(interdit, reponse.stdout)

    def test_doublons_et_valeurs_inconnues_refuses_sans_echo(self):
        cible = {"cible": "c1", "type": "autre", "categorie": "erreur"}
        for obtenus in ([cible, cible], [dict(cible, type="texte privé")], [dict(cible, cible="?")]):
            with self.assertRaisesRegex(ValueError, "^cas invalide à la ligne 1$"):
                evaluer([json.dumps({"attendus": [], "obtenus": obtenus})])

    def test_produire_corpus_avec_bom_utf8(self):
        import tempfile

        dossier = Path(__file__).resolve().parent
        contenu = (dossier / "fixtures/annotations.jsonl").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as temp:
            ann = Path(temp) / "annotations-bom.jsonl"
            ann.write_text("\ufeff" + contenu, encoding="utf-8")
            reponse = subprocess.run(
                [sys.executable, str(dossier / "produire_corpus.py"), str(ann)],
                capture_output=True, text=True, check=True,
                env={"PATH": os.environ["PATH"], "FAKE_COPILOT_MODE": "valide", "LANG": "C.UTF-8"},
            )
            lignes = reponse.stdout.splitlines()
            self.assertEqual(len(lignes), 2)
            self.assertEqual([json.loads(l)["statut"] for l in lignes], ["analysee", "analysee"])
