"""La précision et le rappel portent sur les sessions réellement classées."""
import json
import unittest

from evaluer_classification import evaluer


class TestEvaluation(unittest.TestCase):
    def test_references_locales_et_sessions_sans_constat(self):
        a = {"cible": "c1", "type": "echec_execution", "categorie": "erreur"}
        b = {"cible": "c2", "type": "bonne_delegation", "categorie": "bon_coup"}
        cas = [{"attendus": [a, b], "obtenus": [dict(a, confiance=0.7)]},
               {"attendus": [], "obtenus": [b]}, {"attendus": [], "obtenus": []},
               {"statut": "rejetee"}, {"statut": "reportee"}]
        scores = evaluer(map(json.dumps, cas))
        self.assertEqual(scores["sessions"], {"analysees": 3, "rejetees": 1, "reportees": 1})
        self.assertEqual(scores["global"]["precision"], 0.5)
        self.assertEqual(scores["global"]["rappel"], 0.5)
        self.assertEqual(scores["par_type"]["bonne_delegation"]["faux_positifs"], 1)
        self.assertEqual(scores["par_type"]["bonne_delegation"]["faux_negatifs"], 1)
        self.assertIsNone(evaluer([])["global"]["precision"])

    def test_doublons_et_valeurs_inconnues_refuses_sans_echo(self):
        cible = {"cible": "c1", "type": "autre", "categorie": "erreur"}
        for obtenus in ([cible, cible], [dict(cible, type="texte privé")], [dict(cible, cible="?")]):
            with self.assertRaisesRegex(ValueError, "^cas invalide à la ligne 1$"):
                evaluer([json.dumps({"attendus": [], "obtenus": obtenus})])
