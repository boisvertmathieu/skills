"""Exporteur OTLP : structure JSON, encodage protobuf, reprises et en-têtes."""

import gzip
import json
import struct
import unittest
import urllib.error
from datetime import datetime, timezone

import aides  # noqa: F401
from retro import VERSION
from retro import config as conf
from retro import otlp

CFG = conf._fusion(conf.DEFAUTS, {"equipe": "equipe-test", "equipes": ["equipe-test"],
                                  "otlp": {"endpoint": "https://exemple.invalid/v1/logs", "tentatives": 4},
                                  "catalogue": {"skills": ["qa-test-cases"], "agents": [], "agents_integres": []}})


def constat(**champs):
    c = {
        "version_schema": "1.0", "id_finding": "a" * 32, "session": "b" * 32, "dev": "c" * 32, "equipe": "equipe-test",
        "debut_session": "2026-12-01T14:00:00Z", "fin_session": "2026-12-01T14:30:00Z",
        "date_analyse": "2026-12-11T12:15:00Z", "version_copilot": "1.0.124", "version_skill": VERSION,
        "cible": {"type": "skill", "nom": "qa-test-cases", "sha256": "d" * 64, "sha_statut": "contenu_session",
                  "origine": "projet", "declencheur": "agent"},
        "type": "erreur", "categorie": "outils", "suggestions": ["VERIFIER_PREREQUIS", "DOCUMENTER_GESTION_ERREURS"],
        "severite": "moyenne", "confiance": 0.8, "indices": ["ECHECS_REPETES"],
        "compteurs": {k: 3 for k in ("invocations", "appels_outils", "echecs_outils", "permissions_demandees",
                                     "permissions_refusees", "relances_apres_echec", "echecs_consecutifs_max",
                                     "corrections_utilisateur", "interruptions", "duree_ms", "tokens",
                                     "tours_utilisateur_session", "compactions_session")},
    }
    c.update(champs)
    return c


def lire_protobuf(donnees: bytes) -> list[tuple[int, int, object]]:
    """Décodeur de format filaire minimal : [(champ, type, valeur)]."""
    i, champs = 0, []

    def varint():
        nonlocal i
        n = decalage = 0
        while True:
            octet = donnees[i]
            i += 1
            n |= (octet & 0x7F) << decalage
            decalage += 7
            if not octet & 0x80:
                return n

    while i < len(donnees):
        cle = varint()
        champ, type_fil = cle >> 3, cle & 7
        if type_fil == 0:
            champs.append((champ, 0, varint()))
        elif type_fil == 1:
            champs.append((champ, 1, struct.unpack("<Q", donnees[i:i + 8])[0]))
            i += 8
        elif type_fil == 2:
            n = varint()
            champs.append((champ, 2, donnees[i:i + n]))
            i += n
        else:
            raise AssertionError(f"type filaire inattendu {type_fil}")
    return champs


def sous(champs, numero):
    return [v for c, _, v in champs if c == numero]


class TestCharge(unittest.TestCase):
    def test_une_log_record_par_constat(self):
        charge, corps, type_contenu = otlp.preparer([constat(), constat(id_finding="e" * 32, severite="elevee")], CFG)
        self.assertEqual(type_contenu, "application/json")
        enregistrements = charge["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
        self.assertEqual(len(enregistrements), 2)
        r = enregistrements[0]
        self.assertEqual((r["severityNumber"], r["severityText"]), (13, "WARN"))
        self.assertEqual(enregistrements[1]["severityText"], "ERROR")
        attendu = int(datetime(2026, 12, 1, 14, 30, tzinfo=timezone.utc).timestamp()) * 10**9
        self.assertEqual(r["timeUnixNano"], str(attendu))
        attributs = {a["key"]: a["value"] for a in r["attributes"]}
        self.assertEqual(attributs["event.name"], {"stringValue": "session_retro.finding"})
        self.assertEqual(attributs["session_retro.compteurs.tokens"], {"intValue": "3"})
        self.assertEqual(attributs["session_retro.confiance"], {"doubleValue": 0.8})
        self.assertEqual(len(attributs["session_retro.suggestions"]["arrayValue"]["values"]), 2)
        self.assertEqual(json.loads(corps), charge)
        corps.decode("ascii")

    def test_cle_sha_et_version_absentes_si_nulles(self):
        c = constat(version_copilot=None)
        c["cible"].update(sha256=None, sha_statut="introuvable")
        charge, _, _ = otlp.preparer([c], CFG)
        cles = {a["key"] for a in charge["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]["attributes"]}
        self.assertNotIn("session_retro.cible.sha256", cles)
        self.assertNotIn("session_retro.version_copilot", cles)


class TestProtobuf(unittest.TestCase):
    def setUp(self):
        self.cfg = conf._fusion(CFG, {"otlp": {"encodage": "protobuf"}})
        self.charge, self.corps, self.type = otlp.preparer([constat()], self.cfg)

    def test_structure_filaire(self):
        self.assertEqual(self.type, "application/x-protobuf")
        requete = lire_protobuf(self.corps)
        (resource_logs,) = sous(requete, 1)
        rl = lire_protobuf(resource_logs)
        ressource = lire_protobuf(sous(rl, 1)[0])
        cles_ressource = [lire_protobuf(kv)[0][2].decode() for kv in sous(ressource, 1)]
        self.assertEqual(cles_ressource, ["service.name", "service.version"])
        (scope_logs,) = sous(rl, 2)
        sl = lire_protobuf(scope_logs)
        portee = lire_protobuf(sous(sl, 1)[0])
        self.assertEqual(sous(portee, 1)[0].decode(), "session-retro")
        (log_record,) = sous(sl, 2)
        lr = lire_protobuf(log_record)
        self.assertEqual(sous(lr, 1)[0], int(self.charge["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]["timeUnixNano"]))
        self.assertEqual(sous(lr, 2)[0], 13)
        self.assertEqual(sous(lr, 3)[0].decode(), "WARN")
        corps_log = lire_protobuf(sous(lr, 5)[0])
        self.assertEqual(sous(corps_log, 1)[0].decode(), "session_retro.finding")
        self.assertEqual(len(sous(lr, 6)), len(self.charge["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]["attributes"]))
        confiance = next(lire_protobuf(kv) for kv in sous(lr, 6) if lire_protobuf(kv)[0][2] == b"session_retro.confiance")
        valeur = lire_protobuf(confiance[1][2])
        self.assertEqual(struct.unpack("<d", struct.pack("<Q", valeur[0][2]))[0], 0.8)

    def test_equivalence_avec_opentelemetry_proto(self):
        try:
            from google.protobuf import json_format
            from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
        except ImportError:
            self.skipTest("opentelemetry-proto non installé (pip install opentelemetry-proto)")
        attendu = json_format.ParseDict(self.charge, ExportLogsServiceRequest())
        obtenu = ExportLogsServiceRequest.FromString(self.corps)
        self.assertEqual(obtenu, attendu)


class FausseReponse:
    def __init__(self, status=200, corps=b"{}"):
        self.status, self.corps = status, corps

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        return self.corps


class TestEnvoi(unittest.TestCase):
    def envoyer(self, sequence, jeton="secret", **cfg_otlp):
        cfg = conf._fusion(CFG, {"otlp": cfg_otlp})
        requetes, attentes = [], []

        def ouvrir(req, delai):
            requetes.append(req)
            etape = sequence.pop(0)
            if isinstance(etape, Exception):
                raise etape
            if etape >= 400:
                raise urllib.error.HTTPError(req.full_url, etape, "x", {"Retry-After": "7"} if etape == 429 else {}, None)
            return FausseReponse(etape, b'{"partialSuccess": {"rejectedLogRecords": 1}}')

        r = otlp.envoyer(b'{"resourceLogs": []}', "application/json", cfg, jeton, dormir=attentes.append, ouvrir=ouvrir)
        return r, requetes, attentes

    def test_succes_et_rejets_partiels(self):
        r, requetes, _ = self.envoyer([200])
        self.assertEqual((r.statut, r.rejetes), ("ok", 1))
        req = requetes[0]
        self.assertEqual(req.get_header("Authorization"), "Bearer secret")
        self.assertEqual(req.get_header("Content-encoding"), "gzip")
        self.assertEqual(json.loads(gzip.decompress(req.data)), {"resourceLogs": []})

    def test_reprises(self):
        r, requetes, attentes = self.envoyer([urllib.error.URLError("hors ligne"), 503, 429, 200])
        self.assertEqual(r.statut, "ok")
        self.assertEqual(len(requetes), 4)
        self.assertEqual(attentes[2], 7.0, "Retry-After respecté")

    def test_echec_apres_tentatives(self):
        r, requetes, attentes = self.envoyer([503, 503, 503, 503])
        self.assertEqual((r.statut, len(requetes), len(attentes)), ("echec", 4, 3))

    def test_codes_terminaux(self):
        self.assertEqual(self.envoyer([401])[0].statut, "auth")
        self.assertEqual(self.envoyer([403])[0].statut, "auth")
        self.assertEqual(self.envoyer([400])[0].statut, "rejete")
        self.assertEqual(self.envoyer([413])[0].statut, "rejete")

    def test_sans_gzip_ni_jeton(self):
        _, requetes, _ = self.envoyer([200], jeton=None, gzip=False)
        self.assertIsNone(requetes[0].get_header("Authorization"))
        self.assertIsNone(requetes[0].get_header("Content-encoding"))


if __name__ == "__main__":
    unittest.main()
