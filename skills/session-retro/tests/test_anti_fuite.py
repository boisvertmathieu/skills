"""Anti-fuite : aucun secret, chemin, code ni texte de session dans la charge OTLP."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from aide import FIXTURES, SESSION_A, SESSION_B, SESSION_C, CollecteurOtlp, TestAvecEnvironnement

import otlp
from validate import charger_schema

SCHEMA = charger_schema()
MOTIF_HEX = re.compile(r"^[0-9a-f]{64}$")
MOTIF_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z$")
INTERDITS = [
    "ghp_", "AKIA", "sk-ABC", "hunter2", "Sup3rS3cret", "pa55", "password", "mot_de_passe",
    "alice", "/home", "projet-confidentiel", "paiement", "pytest-gen", "def ", "deployer", "curl",
    "feature/secret", "exemple/", "generateur-tests", "revue-securite", "modele-synthetique",
    SESSION_A, SESSION_B, SESSION_C, "11111111", "33333333", "root",
]


def valeurs_autorisees() -> set:
    """Toutes les chaînes fermées du schéma : énumérations et constantes."""
    autorisees = set()

    def parcourir(noeud):
        if isinstance(noeud, dict):
            for cle, valeur in noeud.items():
                if cle == "enum":
                    autorisees.update(v for v in valeur if isinstance(v, str))
                elif cle == "const" and isinstance(valeur, str):
                    autorisees.add(valeur)
                else:
                    parcourir(valeur)
        elif isinstance(noeud, list):
            for element in noeud:
                parcourir(element)

    parcourir(SCHEMA)
    return autorisees


def textes_de_session() -> list:
    """Chaque contenu textuel des fixtures (messages, erreurs, arguments), en morceaux de 12 caractères."""
    morceaux = []
    for journal in (FIXTURES / "session-state").glob("*/events.jsonl"):
        for ligne in journal.read_text(encoding="utf-8").splitlines():
            try:
                evenement = json.loads(ligne)
            except ValueError:
                continue

            def parcourir(noeud):
                if isinstance(noeud, dict):
                    for valeur in noeud.values():
                        parcourir(valeur)
                elif isinstance(noeud, list):
                    for valeur in noeud:
                        parcourir(valeur)
                elif isinstance(noeud, str) and len(noeud) >= 12 and " " in noeud:
                    morceaux.extend(noeud[i:i + 12] for i in range(0, len(noeud) - 11, 6))

            parcourir(evenement.get("data"))
    return morceaux


class TestAntiFuite(TestAvecEnvironnement):
    def charge_simulee(self):
        resultat = self.lancer("--dry-run")
        self.assertEqual(resultat["code"], 0, resultat["stderr"])
        return json.loads(resultat["stdout"]), resultat["stdout"]

    def test_charge_sans_secret_ni_chemin_ni_code(self):
        charge, brut = self.charge_simulee()
        self.assertGreater(len(charge["resourceLogs"][0]["scopeLogs"][0]["logRecords"]), 0)
        for interdit in INTERDITS:
            self.assertNotIn(interdit, brut, interdit)
        for morceau in textes_de_session():
            self.assertNotIn(morceau, brut, morceau)

    def test_toutes_les_valeurs_sont_fermees(self):
        charge, _ = self.charge_simulee()
        import copilot_format

        autorisees = valeurs_autorisees() | {"session_retro.finding", "session-retro"}
        autorisees |= set(copilot_format.AGENTS_INTEGRES) | set(copilot_format.SKILLS_INTEGRES)
        chaines = []

        def parcourir(noeud, cle=None):
            if isinstance(noeud, dict):
                for k, v in noeud.items():
                    parcourir(v, k)
            elif isinstance(noeud, list):
                for v in noeud:
                    parcourir(v, cle)
            elif isinstance(noeud, str):
                chaines.append((cle, noeud))

        parcourir(charge)
        for cle, valeur in chaines:
            if cle == "key":
                self.assertRegex(valeur, r"^(session_retro\.[a-z0-9_.]+|event\.name|service\.(name|version))$")
            elif cle in ("timeUnixNano", "observedTimeUnixNano", "intValue"):
                self.assertRegex(valeur, r"^[0-9]+$")
            elif cle in ("stringValue", "severityText", "name", "version"):
                ok = (valeur in autorisees or MOTIF_HEX.match(valeur) or MOTIF_DATE.match(valeur)
                      or re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", valeur))
                self.assertTrue(ok, f"{cle}={valeur!r}")
            else:
                self.fail(f"chaîne inattendue sous {cle!r}")

    def test_noms_hors_liste_pseudonymises(self):
        charge, _ = self.charge_simulee()
        noms = {
            a["value"]["stringValue"]
            for log in charge["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
            for a in log["attributes"] if a["key"] == "session_retro.cible.nom"
        }
        self.assertEqual(noms, {"autre", "explore", "task"})

    def test_noms_autorises_en_clair(self):
        Path(self.env["SESSION_RETRO_NOMS_AUTORISES_FILE"]).write_text("generateur-tests\n", encoding="utf-8")
        _, brut = self.charge_simulee()
        self.assertIn('"generateur-tests"', brut)
        self.assertNotIn("revue-securite", brut)

    def test_verificateur_refuse_une_charge_alteree(self):
        charge, _ = self.charge_simulee()
        self.assertEqual(otlp.verifier_charge(charge, self._schema()), [])
        log = charge["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]

        altere = json.loads(json.dumps(charge))
        altere["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]["attributes"].append(
            {"key": "session_retro.extrait", "value": {"stringValue": "pytest-gen: command not found"}})
        self.assertTrue(otlp.verifier_charge(altere, self._schema()))

        altere = json.loads(json.dumps(charge))
        for attribut in altere["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]["attributes"]:
            if attribut["key"] == "session_retro.type":
                attribut["value"]["stringValue"] = "le skill a planté dans /home/alice"
        self.assertTrue(otlp.verifier_charge(altere, self._schema()))

        altere = json.loads(json.dumps(charge))
        altere["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]["body"] = {"stringValue": "texte libre"}
        self.assertTrue(otlp.verifier_charge(altere, self._schema()))

        altere = json.loads(json.dumps(charge))
        altere["resourceLogs"][0]["resource"]["attributes"].append({"key": "host.name", "value": {"stringValue": "poste-alice"}})
        self.assertTrue(otlp.verifier_charge(altere, self._schema()))
        self.assertTrue(log["attributes"])

    def test_envoi_reel_sans_fuite(self):
        collecteur = CollecteurOtlp()
        try:
            with self._endpoint(collecteur.url):
                resultat = self.lancer()
            self.assertEqual(resultat["code"], 0, resultat["stderr"])
            self.assertTrue(collecteur.requetes)
            for requete in collecteur.requetes:
                self.assertEqual(requete["chemin"], "/v1/logs")
                corps = requete["corps"].decode("ascii")
                for interdit in INTERDITS:
                    self.assertNotIn(interdit, corps, interdit)
            fichiers_locaux = "".join(p.read_text(encoding="utf-8") for p in self.etat.rglob("*.json"))
            for interdit in ("ghp_", "hunter2", "Sup3rS3cret", "/home/alice", "pytest-gen"):
                self.assertNotIn(interdit, fichiers_locaux)
        finally:
            collecteur.fermer()

    def _schema(self):
        import session_retro

        noms = set(session_retro.copilot_format.AGENTS_INTEGRES) | set(session_retro.copilot_format.SKILLS_INTEGRES)
        from validate import schema_avec_noms

        return schema_avec_noms(SCHEMA, noms)

    def _endpoint(self, url):
        from unittest import mock
        import os

        return mock.patch.dict(os.environ, {"SESSION_RETRO_OTLP_ENDPOINT": url})


class TestInjection(TestAvecEnvironnement):
    mode_copilot = "injection"

    def test_sortie_avec_texte_injecte_rejetee(self):
        resultat = self.lancer("--dry-run")
        self.assertEqual(resultat["code"], 0, resultat["stderr"])
        self.assertNotIn("ghp_", resultat["stdout"])
        self.assertNotIn("commentaire", resultat["stdout"])
        self.assertEqual(json.loads(resultat["stdout"])["resourceLogs"][0]["scopeLogs"][0]["logRecords"], [])
        self.assertIn("session rejetée", resultat["stderr"])
        self.assertNotIn("ghp_", resultat["stderr"])


class TestTexteLibre(TestAvecEnvironnement):
    mode_copilot = "texte_libre"

    def test_code_invente_rejete(self):
        resultat = self.lancer("--dry-run")
        self.assertNotIn("pytest-gen", resultat["stdout"])
        self.assertNotIn("/home/alice", resultat["stdout"] + resultat["stderr"])
        self.assertEqual(json.loads(resultat["stdout"])["resourceLogs"][0]["scopeLogs"][0]["logRecords"], [])


if __name__ == "__main__":
    unittest.main()
