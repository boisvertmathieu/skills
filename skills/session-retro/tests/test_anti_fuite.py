"""Anti-fuite : aucun secret, chemin, nom hors catalogue ni code dans ce qui quitte le poste
(charge OTLP, prompt du modèle) ni dans ce qui est journalisé ou conservé localement."""

import json
import tempfile
import unittest
from pathlib import Path

import aides
from generer_fixtures import FAUX_JETON_GITHUB
from aides import TOUS_LES_SECRETS, ServeurOTLP, copier_fixtures, ecrire_config, environnement, executer
from retro import config as conf
from retro import otlp
from retro.validation import ErreurValidation, verifier_charge


class BaseExecution(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dossier = Path(self.tmp.name)
        self.home = copier_fixtures(self.dossier)

    def tearDown(self):
        self.tmp.cleanup()

    def prompts(self) -> list[str]:
        journal = self.dossier / "journal-copilot.jsonl"
        if not journal.is_file():
            return []
        appels = [json.loads(l)["argv"] for l in journal.read_text().splitlines()]
        return [a[a.index("-p") + 1] for a in appels]

    def appels_copilot(self) -> list[list[str]]:
        journal = self.dossier / "journal-copilot.jsonl"
        return [json.loads(l)["argv"] for l in journal.read_text().splitlines()] if journal.is_file() else []

    def contenu_local(self) -> str:
        """Tout ce que session-retro écrit sur le poste (état, file, rejets)."""
        textes = []
        for p in (self.dossier / "etat").rglob("*"):
            if p.is_file() and p.name != "cle-hmac":
                textes.append(p.read_text(encoding="utf-8", errors="replace"))
        return "\n".join(textes)

    def verifier_absence(self, texte: str | bytes, ou: str, extra=()):
        for secret in list(TOUS_LES_SECRETS) + list(extra):
            aiguille = secret.encode() if isinstance(texte, bytes) else secret
            self.assertNotIn(aiguille, texte, f"{secret!r} trouvé dans {ou}")


class TestChargeOTLP(BaseExecution):
    def executer_avec(self, encodage):
        with ServeurOTLP() as serveur:
            ecrire_config(self.dossier, self.home, endpoint=serveur.url, encodage=encodage)
            with environnement(self.dossier, self.home):
                code, sortie, erreurs = executer([])
        self.assertEqual(code, 0, erreurs)
        self.assertTrue(serveur.requetes, "aucune requête OTLP reçue")
        return serveur, sortie, erreurs

    def test_json(self):
        serveur, sortie, erreurs = self.executer_avec("json")
        for r in serveur.requetes:
            self.verifier_absence(r["corps"], "la charge OTLP JSON", extra=["jeton-de-test"])
            charge = json.loads(r["corps"])
            verifier_charge(charge, otlp.vocabulaire(conf.charger(self.dossier / "config.json")))
            self.assertEqual(r["entetes"]["Authorization"], "Bearer jeton-de-test-ne-doit-pas-sortir-ailleurs")
        noms = {aides.attribut(e, "session_retro.cible.nom") for e in serveur.enregistrements()}
        self.assertLessEqual(noms, {"qa-test-cases", "principal", "hors_catalogue"})
        self.verifier_absence(sortie + erreurs, "la sortie du programme", extra=["jeton-de-test"])
        self.verifier_absence(self.contenu_local(), "l'état local", extra=["jeton-de-test"])

    def test_protobuf(self):
        serveur, _, _ = self.executer_avec("protobuf")
        for r in serveur.requetes:
            self.assertEqual(r["entetes"]["Content-Type"], "application/x-protobuf")
            self.verifier_absence(r["corps"], "la charge OTLP protobuf")

    def test_prompt_sans_texte_de_session(self):
        self.executer_avec("json")
        prompts = self.prompts()
        self.assertTrue(prompts)
        for p in prompts:
            self.verifier_absence(p, "le prompt envoyé au modèle", extra=["qa-test-cases", "modele-fictif"])
            dossier = p.split("## Dossier à classer", 1)[1]
            self.assertNotIn("/", dossier.replace("```", ""))

    def test_permissions_minimales_du_modele(self):
        self.executer_avec("json")
        for argv in self.appels_copilot():
            for drapeau in ("--available-tools=", "--deny-tool=shell", "--deny-tool=write", "--deny-tool=read",
                            "--deny-tool=url", "--deny-tool=memory", "--disable-builtin-mcps",
                            "--no-custom-instructions", "--no-ask-user", "--sync-session=off", "-s"):
                self.assertIn(drapeau, argv)
            i = argv.index("--disable-mcp-server")
            self.assertEqual(argv[i + 1], "serveur-interne")
            for interdit in ("--allow-all-tools", "--allow-all", "--yolo", "--allow-tool", "--allow-all-paths",
                             "--allow-all-urls", "--additional-mcp-config", "--enable-mcp-server"):
                self.assertFalse(any(a == interdit or a.startswith(interdit + "=") for a in argv), interdit)


class TestReponsesPiegees(BaseExecution):
    def test_texte_injecte_par_le_modele_ne_sort_pas(self):
        for scenario in ("champ_en_trop", "code_injecte", "texte_libre", "malforme", "erreur_sans_signal"):
            with self.subTest(scenario), ServeurOTLP() as serveur:
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                dossier = Path(tmp.name)
                home = copier_fixtures(dossier)
                ecrire_config(dossier, home, endpoint=serveur.url)
                with environnement(dossier, home, scenario=scenario):
                    code, sortie, erreurs = executer([])
                self.assertEqual(code, 0)
                if scenario != "erreur_sans_signal":
                    self.assertEqual(serveur.requetes, [], f"{scenario} : rien ne doit être envoyé")
                self.assertIn("réponse du modèle rejetée", erreurs)
                for r in serveur.requetes:
                    for fuite in ("rm -rf", "Voici", "pytest", "/home/dev", "LIMITER_ITERATIONS"):
                        self.assertNotIn(fuite.encode(), r["corps"])
                self.assertNotIn("/home/dev", erreurs + sortie)
                etat = json.loads((dossier / "etat" / "etat.json").read_text())
                self.assertIn("reponse_invalide", {s["statut"] for s in etat["sessions"].values()})


class TestGardeFou(unittest.TestCase):
    def setUp(self):
        self.cfg = conf._fusion(conf.DEFAUTS, {})
        self.vocab = otlp.vocabulaire(self.cfg)
        self.base = otlp.construire_charge([])

    def charge_avec(self, valeur):
        return {"resourceLogs": [{"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": valeur}}]},
                                  "scopeLogs": []}]}

    def test_valeurs_refusees(self):
        for valeur in ("/home/dev/app", FAUX_JETON_GITHUB, "motdepasse", "def f(x):",
                       "SELECT * FROM t", "dev@exemple.com", "Ajoute un exemple", "rm -rf /", "a\nb", "",
                       "outil-interne-confidentiel", "ABCDEF0123456789ABCDEF0123456789"):
            with self.subTest(valeur), self.assertRaises(ErreurValidation):
                verifier_charge(self.charge_avec(valeur), self.vocab)

    def test_valeurs_acceptees(self):
        for valeur in ("session-retro", "0123456789abcdef0123456789abcdef", "2026-12-11T12:00:00Z", "1.0.124",
                       "1733900000000000000", "VERIFIER_PREREQUIS", "bon_coup"):
            verifier_charge(self.charge_avec(valeur), self.vocab)

    def test_cle_inattendue(self):
        charge = self.charge_avec("session-retro")
        charge["resourceLogs"][0]["note"] = "x"
        with self.assertRaises(ErreurValidation):
            verifier_charge(charge, self.vocab)


if __name__ == "__main__":
    unittest.main()


class TestSondeDeFormat(unittest.TestCase):
    def test_la_sonde_ne_montre_que_la_structure(self):
        import subprocess
        import sys
        sortie = subprocess.run([sys.executable, str(aides.SCRIPTS / "sonder_format.py"), "--copilot-home",
                                 str(aides.fixtures_home()), "--sessions", "10"],
                                capture_output=True, text=True, check=True).stdout
        self.assertIn("[skill.invoked]", sortie)
        self.assertIn("data.toolCallId: str[", sortie)
        for secret in TOUS_LES_SECRETS:
            self.assertNotIn(secret, sortie)
