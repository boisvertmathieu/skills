"""Exporteur OTLP : format des LogRecord, reprises et codes HTTP."""
from __future__ import annotations

import gzip
import json
import os
import unittest
from unittest import mock

from aide import CollecteurOtlp, port_ferme

import config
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

    def test_ressource_sans_doublon_ni_champ_cache(self):
        for attribut in ({"key": "service.name", "value": {"stringValue": "prive"}},
                         {"key": "service.name", "value": {"stringValue": "session-retro"}, "extra": "prive"}):
            charge = otlp.charge_logs([], "session-retro", "1.0.0")
            attributs = charge["resourceLogs"][0]["resource"]["attributes"]
            if "extra" in attribut:
                attributs[0] = attribut
            else:
                attributs.insert(0, attribut)
            self.assertTrue(otlp.verifier_charge(charge, charger_schema()))

    def test_sha_historique_non_exporte(self):
        ancien = finding()
        ancien["cible"]["sha256"] = "b" * 64
        charge = otlp.charge_logs([ancien], "session-retro", "1.0.0")
        self.assertNotIn("sha256", json.dumps(charge))
        self.assertNotIn("b" * 64, json.dumps(charge))

    def test_service_name_controle(self):
        schema = charger_schema()
        charge = otlp.charge_logs([], "nom avec espaces", "1.0.0")
        self.assertTrue(otlp.verifier_charge(charge, schema))

    def test_double_non_fini_et_limites_file_invalides(self):
        import tempfile
        from pathlib import Path

        charge = otlp.charge_logs([finding()], "session-retro", "1.1.0")
        for attribut in charge["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]["attributes"]:
            if attribut["key"] == "session_retro.confiance":
                attribut["value"]["doubleValue"] = float("nan")
        self.assertTrue(otlp.verifier_charge(charge, charger_schema()))
        with tempfile.TemporaryDirectory() as temp:
            file = otlp.File(Path(temp) / "file")
            with self.assertRaises(ValueError):
                file.limiter(0)
            with self.assertRaises(ValueError):
                file.purger_expires(0)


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

    def test_destinations_refusees_avant_toute_requete(self):
        with mock.patch("urllib.request.build_opener") as client:
            for url in ("http://collecteur.test", "http://127.0.0.1.exemple", "http://[::1]autre",
                        "https://alice:passe@collecteur.test", "https://:passe@collecteur.test",
                        "https://collecteur.test/?cle=passe",
                        "https://collecteur.test/#secret", "https://hote:99999", "file:///tmp/logs"):
                resultat = otlp.envoyer(url, b"{}", {})
                self.assertFalse(resultat.succes, url)
                self.assertTrue(resultat.reprendre, url)
                self.assertNotIn(url, resultat.message)
            client.assert_not_called()
        self.assertEqual(config.hote_otlp("http://[::1]:4318"), "[::1]:4318")
        self.assertEqual(config.hote_otlp("https://collecteur.test:4318/v1/logs"), "collecteur.test:4318")

    def test_redirection_non_suivie_et_aucun_proxy_sur_la_boucle_locale(self):
        autre = CollecteurOtlp()
        try:
            self.collecteur.redirection = autre.url + "/autre"
            self.collecteur.codes = [302]
            with mock.patch.dict(os.environ, {"http_proxy": autre.url, "no_proxy": "", "NO_PROXY": ""}):
                resultat = self.envoyer()
            self.assertFalse(resultat.succes)
            self.assertTrue(resultat.reprendre)
            self.assertEqual(len(self.collecteur.requetes), 1)
            self.assertFalse(autre.requetes)
        finally:
            autre.fermer()

    def test_reponse_illisible_ne_confirme_pas_les_findings(self):
        self.collecteur.reponse = b"texte confidentiel"
        resultat = self.envoyer()
        self.assertFalse(resultat.succes)
        self.assertNotIn("confidentiel", resultat.message)

    def test_seul_un_acquittement_otlp_json_confirme_la_reception(self):
        for code, corps in ((202, b"{}"), (204, b""), (200, b""), (200, b"{}" + b" " * 65535),
                            (200, b'{"error":"ingestion failed"}'), (200, b'{"status":"ok"}'),
                            (200, b'{"partialSuccess":{},"error":"failed"}'),
                            (200, b'{"partialSuccess":{"error":"failed"}}'),
                            (200, b'{"partialSuccess":{"errorMessage":false}}'),
                            (200, b'{"partialSuccess":{"rejectedLogRecords":true}}'),
                            (200, b'{"partialSuccess":{"rejectedLogRecords":"1"},"partialSuccess":{}}')):
            self.collecteur.codes = [code]
            self.collecteur.reponse = corps
            resultat = self.envoyer()
            self.assertFalse(resultat.succes)
            self.assertFalse(resultat.reprendre)

    def test_acquittements_avec_ou_sans_avertissement(self):
        for corps in (b'{}', b'{"partialSuccess":{}}',
                      b'{"partialSuccess":{"rejectedLogRecords":"0","errorMessage":"attention"}}'):
            self.collecteur.reponse = corps
            self.assertTrue(self.envoyer().succes)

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
        self.envoyer(compression="GZIP")
        self.assertEqual(self.collecteur.requetes[1]["entetes"]["Content-Encoding"], "gzip")

    def test_retry_after_unique_sans_attente_finale_ni_crash_unicode(self):
        import io
        import urllib.error
        from email.message import Message

        def err_http(code, retry_after):
            h = Message()
            h["Retry-After"] = retry_after
            return urllib.error.HTTPError("http://127.0.0.1/v1/logs", code, "err", h, io.BytesIO(b""))

        with mock.patch("urllib.request.build_opener") as op:
            op.return_value.open.side_effect = [err_http(429, "5"), err_http(429, "²"), err_http(429, "20")]
            resultat = otlp.envoyer("http://127.0.0.1:4318/v1/logs", b"{}", {}, tentatives=3, attente=self.attentes.append)
        self.assertFalse(resultat.succes)
        self.assertTrue(resultat.reprendre)
        # 5 s pour le premier Retry-After, puis 2.0 s exponentiel (pas de crash sur ², pas d'attente après le dernier essai).
        self.assertEqual(self.attentes, [5.0, 2.0])

    def test_ca_expanduser_et_compression_inconnue_signalee(self):
        import ssl

        with mock.patch("ssl.create_default_context") as ctx_mock, mock.patch("urllib.request.build_opener") as op:
            ctx = mock.MagicMock()
            ctx_mock.return_value = ctx
            op.return_value.open.side_effect = OSError("reseau")
            otlp.envoyer("https://collecteur.test/v1/logs", b"{}", {}, fichier_ca="~/ca-prive.pem", tentatives=1)
            ca_passe = ctx_mock.call_args.kwargs["cafile"]
            self.assertFalse(ca_passe.startswith("~"))
            self.assertTrue(ca_passe.endswith("ca-prive.pem"))
            if hasattr(ssl, "TLSVersion"):
                self.assertEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)
        with mock.patch.dict(os.environ, {"SESSION_RETRO_OTLP_COMPRESSION": "zstd"}):
            cfg = config.charger()
            self.assertTrue(any("SESSION_RETRO_OTLP_COMPRESSION" in a for a in cfg.avertissements))


if __name__ == "__main__":
    unittest.main()
