"""Anti-fuite : aucun secret, chemin, code ni texte de session dans la charge OTLP."""
from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from aide import FIXTURES, SESSION_A, SESSION_B, SESSION_C, CollecteurOtlp, TestAvecEnvironnement

import config
import llm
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

    def test_texte_et_noms_absents_du_resume_par_defaut(self):
        self.assertFalse(config.Config({}).extraits)
        self.assertFalse(config.Config({"SESSION_RETRO_EXCERPTS": "erreur"}).extraits)
        exemple = config.lire_fichier_env(FIXTURES.parents[2] / "config" / "config.example.env")
        self.assertFalse(config.Config(exemple).extraits)
        with mock.patch.object(llm, "appeler_copilot", wraps=llm.appeler_copilot) as appel:
            self.lancer("--dry-run", "--session", SESSION_A)
        prompt = appel.call_args.args[0]
        resume = prompt.split("## Résumé de la session à classer", 1)[1].split("```json\n")[1].split("\n```")[0]
        for texte in INTERDITS + ["bash", "grep", "explore", "extrait"]:
            self.assertNotIn(texte, resume)
        self.assertIn("commande_introuvable", resume)

    def test_ancien_defaut_ne_vaut_pas_consentement(self):
        fichier = self.config / "config.env"
        fichier.write_text("SESSION_RETRO_EXCERPTS=1\n", encoding="utf-8")
        with mock.patch.dict(os.environ):
            del os.environ["SESSION_RETRO_EXCERPTS"]
            statut = self.lancer("--status")
            self.assertIn("Extraits transmis à Copilot : non", statut["stdout"])
            self.assertIn("extraits désactivés", statut["stderr"])
            with mock.patch.object(llm, "appeler_copilot", wraps=llm.appeler_copilot) as appel:
                self.lancer("--dry-run", "--session", SESSION_A)
            self.assertNotIn("pytest-gen", appel.call_args.args[0])
            fichier.write_text("SESSION_RETRO_EXCERPTS=copilot\n", encoding="utf-8")
            self.assertTrue(config.charger().extraits)
            for valeur in ("0", "1", "yes"):
                os.environ["SESSION_RETRO_EXCERPTS"] = valeur
                self.assertFalse(config.charger().extraits)

    def test_extraits_autorises_vers_copilot_jamais_vers_otlp(self):
        with mock.patch.dict(os.environ, {"SESSION_RETRO_EXCERPTS": "copilot"}):
            self.assertIn("pytest-gen", self.lancer("--digest", SESSION_A)["stdout"])
            _, brut = self.charge_simulee()
        for texte in INTERDITS + ["commande_introuvable", "signaux", "chronologie", "sha256"]:
            self.assertNotIn(texte, brut)

    def test_identifiants_dans_url_masques_et_lot_conserve(self):
        with self._endpoint("https://usager:passe-prive@collecteur.test"):
            statut = self.lancer("--status")
            resultat = self.lancer("--session", SESSION_A)
        self.assertNotIn("passe-prive", str(statut) + str(resultat))
        self.assertIn("invalide", statut["stdout"])
        self.assertEqual(len(list((self.etat / "file").glob("*.json"))), 1)

    def test_secrets_dedies_et_prives(self):
        with mock.patch.dict(os.environ, {"OTEL_EXPORTER_OTLP_HEADERS": "Authorization=autre-application"}):
            cfg = config.charger()
            self.assertEqual(cfg.entetes_otlp(), {})
            self.assertNotIn("OTEL_EXPORTER_OTLP_HEADERS", llm._environnement())
            self.assertNotIn("SESSION_RETRO_OTLP_ENDPOINT", llm._environnement())
        fichier = cfg.chemin("SESSION_RETRO_OTLP_HEADERS_FILE")
        fichier.write_text("Authorization=Bearer abc,123=\n", encoding="utf-8")
        fichier.chmod(0o644)
        with self.assertRaises(ValueError):
            cfg.entetes_otlp()
        fichier.chmod(0o600)
        self.assertEqual(cfg.entetes_otlp(), {"Authorization": "Bearer abc,123="})
        for valeur in ("Host=autre", "Content-Type=texte", "Authorization=x\nauthorization=y", "invalide"):
            fichier.write_text(valeur, encoding="utf-8")
            with self.assertRaises(ValueError):
                cfg.entetes_otlp()
        cfg.chemin("SESSION_RETRO_HMAC_KEY_FILE").chmod(0o644)
        self.assertEqual(self.lancer("--dry-run")["code"], 2)
        self.assertFalse(self.appels_copilot())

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

    def test_rapport_local_jamais_otlp_et_sans_secret(self):
        collecteur = CollecteurOtlp()
        try:
            with self._endpoint(collecteur.url), mock.patch.dict(os.environ, {"SESSION_RETRO_EXCERPTS": "copilot"}):
                resultat = self.lancer("--rapport")
            self.assertEqual(resultat["code"], 0, resultat["stderr"])
            self.assertEqual(collecteur.requetes, [])
            self.assertEqual(list((self.etat / "file").glob("*.json")), [])
            self.assertEqual(self.etat_json()["sessions"], {})
            self.assertIn("generateur-tests", resultat["stdout"])
            self.assertIn("PREREQUIS_A_DOCUMENTER", resultat["stdout"])
            self.assertIn("fusion high", resultat["stdout"])
            for secret in ("ghp_", "AKIA", "sk-ABC", "hunter2", "Sup3rS3cret", "alice@example.com", "/home/alice", "pytest-gen"):
                self.assertNotIn(secret, resultat["stdout"])
            appels = self.appels_copilot()
            self.assertTrue(appels)
            self.assertIn("high", appels[0]["arguments"])
        finally:
            collecteur.fermer()

    def test_diagnostic_copilot_ferme_sans_echo_stderr(self):
        cas = [
            (b"error: unknown option '--fusion-tier' secret=ghp_12345", b"", "option CLI"),
            (b"", b"flag provided but not defined: --fusion-tier token=hunter2", "option CLI"),
            (b"Not logged in: run copilot login (token=hunter2)", b"", "authentification"),
            (b"429 Too Many Requests for alice@example.com", b"", "limite d'appels"),
            (b"Error: unsupported model fusion for secret-org", b"", "modèle indisponible"),
        ]
        for err, out, attendu in cas:
            indice = llm._diagnostic_copilot(err, out)
            self.assertIn(attendu, indice)
            for secret in ("ghp_", "hunter2", "alice@example.com", "secret-org"):
                self.assertNotIn(secret, indice)
        self.assertTrue(llm._option_fusion_inconnue(b"", b"unknown flag: --fusion-tier"))
        self.assertTrue(llm._option_fusion_inconnue(b"flag provided but not defined: -fusion-tier", b""))
        self.assertTrue(llm._option_fusion_inconnue(b"Unknown argument: fusion-tier", b""))
        self.assertTrue(llm._option_fusion_inconnue(b"error: unrecognized arguments: --fusion-tier high", b""))

    def test_delegation_wsl_filtre_variables(self):
        import session_retro

        with mock.patch.object(session_retro.subprocess, "run", side_effect=OSError):
            env = session_retro._env_vers_wsl({
                "PATH": "C:\\Windows",
                "OTEL_EXPORTER_OTLP_HEADERS": "Authorization=secret",
                "SESSION_RETRO_MODEL": "fusion",
                "SESSION_RETRO_WSL_DISTRO": "Ubuntu",
                "SESSION_RETRO_CONFIG": r"C:\Users\dev\config.env",
                "SESSION_RETRO_COPILOT_HOME": "~/.copilot",
                "WSLENV": "EXISTANT/u:OTEL_EXPORTER_OTLP_HEADERS:SESSION_RETRO_CONFIG/p:SESSION_RETRO_WSL_DISTRO",
            })
        entrees_wsl = env["WSLENV"].split(":")
        self.assertIn("EXISTANT/u", entrees_wsl)
        self.assertIn("SESSION_RETRO_MODEL", entrees_wsl)
        self.assertIn("SESSION_RETRO_CONFIG", entrees_wsl)
        self.assertNotIn("SESSION_RETRO_CONFIG/p", entrees_wsl)
        self.assertNotIn("OTEL_EXPORTER_OTLP_HEADERS", env["WSLENV"])
        self.assertNotIn("SESSION_RETRO_WSL_DISTRO", env["WSLENV"])
        self.assertEqual(env["SESSION_RETRO_CONFIG"], "/mnt/c/Users/dev/config.env")
        self.assertEqual(env["SESSION_RETRO_COPILOT_HOME"], "~/.copilot")
        self.assertEqual(
            session_retro._distro_depuis_unc(Path(r"\\wsl.localhost\Ubuntu-24.04\home\dev\session_retro.py")),
            "Ubuntu-24.04",
        )
        self.assertEqual(
            session_retro._chemin_windows_vers_wsl(Path(r"\\wsl.localhost\Ubuntu\home\dev\session_retro.py")),
            "/home/dev/session_retro.py",
        )
        with mock.patch.object(session_retro.subprocess, "run", side_effect=OSError):
            self.assertEqual(
                session_retro._chemin_windows_vers_wsl(Path(r"C:\Users\dev\skills\session_retro.py")),
                "/mnt/c/Users/dev/skills/session_retro.py",
            )

    def test_delegation_wsl_utilise_exec_sans_shell(self):
        import session_retro

        appels = []

        def faux_run(cmd, **kwargs):
            appels.append(cmd)
            res = mock.MagicMock()
            res.returncode = 0
            res.stdout = "/mnt/c/Users/dev/my$dir/session_retro.py\n" if "wslpath" in cmd else ""
            return res

        with mock.patch.object(session_retro.subprocess, "run", side_effect=faux_run):
            code = session_retro._deleguer_wsl(
                ["--digest", "$(echo pwned)"],
                script=Path(r"C:\Users\dev\my$dir\session_retro.py"),
                distro="Ubuntu",
            )
        self.assertEqual(code, 0)
        self.assertEqual(len(appels), 2)
        for cmd in appels:
            self.assertIn("--exec", cmd)
            self.assertNotIn("--", cmd)
        self.assertEqual(appels[0], ["wsl.exe", "-d", "Ubuntu", "--exec", "wslpath", "-a", r"C:\Users\dev\my$dir\session_retro.py"])
        self.assertEqual(
            appels[1],
            ["wsl.exe", "-d", "Ubuntu", "--exec", "python3", "-X", "utf8",
             "/mnt/c/Users/dev/my$dir/session_retro.py", "--digest", "$(echo pwned)"],
        )

    def test_bom_utf8_config_entetes_noms_cle(self):
        from pseudo import lire_cle

        (self.config / "config.env").write_text("\ufeffSESSION_RETRO_SERVICE_NAME=mon-service\n", encoding="utf-8")
        (self.config / "otlp-headers").write_text("\ufeffAuthorization=Bearer jeton\n", encoding="utf-8")
        (self.config / "otlp-headers").chmod(0o600)
        (self.config / "noms-autorises.txt").write_text("\ufeffmon-skill\n", encoding="utf-8")
        (self.config / "hmac.key").write_text("\ufeff" + "a" * 64 + "\n", encoding="utf-8")
        (self.config / "hmac.key").chmod(0o600)
        cfg = config.charger()
        self.assertEqual(cfg.texte("SESSION_RETRO_SERVICE_NAME"), "mon-service")
        self.assertEqual(cfg.entetes_otlp(), {"Authorization": "Bearer jeton"})
        self.assertIn("mon-skill", cfg.noms_autorises())
        self.assertEqual(lire_cle(self.config / "hmac.key"), b"a" * 64)

    def _schema(self):
        import session_retro

        noms = set(session_retro.copilot_format.AGENTS_INTEGRES) | set(session_retro.copilot_format.SKILLS_INTEGRES)
        from validate import schema_avec_noms

        return schema_avec_noms(SCHEMA, noms)

    def _endpoint(self, url):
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
