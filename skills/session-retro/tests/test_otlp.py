"""Exporteur OTLP : format des LogRecord, reprises et codes HTTP."""
from __future__ import annotations

import gzip
import json
import unittest

from aide import CollecteurOtlp, port_ferme

import otlp
from validate import charger_schema

HEX = "c" * 64


def finding():
    return {
        "version_schema": "1.0", "id_finding": HEX, "id_session": HEX, "id_dev": HEX,
        "date_session": "2026-11-02T09:00:00Z", "date_analyse": "2026-12-11T12:00:00Z",
        "cible": {"type": "agent", "nom": "explore", "nom_hmac": HEX, "origine": "integre",
                  "declenchement": "agent", "sha256": None},
        "type": "bonne_delegation", "categorie": "bon_coup", "suggestions": ["PRATIQUE_A_CONSERVER"],
        "severite": "info", "confiance": 1,
        "compteurs": {k: 3 for k in ("invocations", "appels_outils", "echecs_outils", "refus_permission",
                                     "messages_utilisateur", "interruptions", "erreurs", "duree_s", "tokens")},
    }


class TestFormat(unittest.TestCase):
    def test_une_logrecord_par_finding(self):
        charge = otlp.charge_logs([finding(), finding()], "session-retro", "1.0.0")
        logs = charge["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
        self.assertEqual(len(logs), 2)
        log = logs[0]
        self.assertEqual(log["timeUnixNano"], "1793610000000000000")
        self.assertEqual(log["severityNumber"], 9)
        self.assertEqual(log["severityText"], "info")
        attributs = {a["key"]: a["value"] for a in log["attributes"]}
        self.assertEqual(attributs["session_retro.compteurs.tokens"], {"intValue": "3"})
        self.assertEqual(attributs["session_retro.confiance"], {"doubleValue": 1.0})
        self.assertEqual(attributs["session_retro.suggestions"],
                         {"arrayValue": {"values": [{"stringValue": "PRATIQUE_A_CONSERVER"}]}})
        self.assertNotIn("session_retro.cible.sha256", attributs)  # null : attribut omis
        self.assertEqual(attributs["event.name"], {"stringValue": "session_retro.finding"})

    def test_aller_retour(self):
        schema = charger_schema()
        from validate import schema_avec_noms

        charge = otlp.charge_logs([finding()], "session-retro", "1.0.0")
        self.assertEqual(otlp.verifier_charge(charge, schema_avec_noms(schema, ["explore"])), [])
        reconstruit = otlp.findings_depuis_charge(charge)[0]
        attendu = finding()
        attendu["confiance"] = 1.0
        self.assertEqual(reconstruit, attendu)

    def test_service_name_controle(self):
        schema = charger_schema()
        charge = otlp.charge_logs([], "nom avec espaces", "1.0.0")
        self.assertTrue(otlp.verifier_charge(charge, schema))


class TestEnvoi(unittest.TestCase):
    def setUp(self):
        self.collecteur = CollecteurOtlp()
        self.attentes = []

    def tearDown(self):
        self.collecteur.fermer()

    def envoyer(self, **options):
        return otlp.envoyer(self.collecteur.url + "/v1/logs", b'{"resourceLogs": []}', {"Authorization": "Bearer x"},
                            attente=self.attentes.append, **options)

    def test_succes_et_entetes(self):
        resultat = self.envoyer()
        self.assertTrue(resultat.succes)
        entetes = self.collecteur.requetes[0]["entetes"]
        self.assertEqual(entetes["Content-Type"], "application/json")
        self.assertEqual(entetes["Authorization"], "Bearer x")

    def test_reprises_sur_503_et_429(self):
        self.collecteur.codes = [503, 429]
        resultat = self.envoyer(tentatives=4)
        self.assertTrue(resultat.succes)
        self.assertEqual(len(self.collecteur.requetes), 3)
        self.assertEqual(self.attentes, [1.0, 2.0])

    def test_abandon_apres_tentatives(self):
        self.collecteur.codes = [503] * 10
        resultat = self.envoyer(tentatives=3)
        self.assertFalse(resultat.succes)
        self.assertTrue(resultat.reprendre)
        self.assertEqual(len(self.collecteur.requetes), 3)

    def test_400_non_repris(self):
        self.collecteur.codes = [400]
        resultat = self.envoyer()
        self.assertFalse(resultat.succes)
        self.assertFalse(resultat.reprendre)
        self.assertEqual(len(self.collecteur.requetes), 1)

    def test_401_garde_en_file(self):
        self.collecteur.codes = [401]
        resultat = self.envoyer()
        self.assertFalse(resultat.succes)
        self.assertTrue(resultat.reprendre)

    def test_hors_ligne(self):
        resultat = otlp.envoyer(port_ferme() + "/v1/logs", b"{}", {}, tentatives=2, attente=self.attentes.append)
        self.assertFalse(resultat.succes)
        self.assertTrue(resultat.reprendre)

    def test_gzip(self):
        self.envoyer(compression="gzip")
        requete = self.collecteur.requetes[0]
        self.assertEqual(requete["entetes"]["Content-Encoding"], "gzip")
        self.assertEqual(json.loads(gzip.decompress(requete["corps"])), {"resourceLogs": []})


if __name__ == "__main__":
    unittest.main()
