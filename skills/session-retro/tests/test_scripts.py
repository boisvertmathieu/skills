"""install.sh, uninstall.sh et lancer.sh : syntaxe, idempotence et verrou flock."""

import fcntl
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from aides import RACINE


@unittest.skipUnless(shutil.which("bash") and shutil.which("flock"), "bash et flock requis")
class TestScripts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(base / "home"), "COPILOT_HOME": str(base / "home" / ".copilot"),
            "XDG_CONFIG_HOME": str(base / "home" / ".config"), "XDG_STATE_HOME": str(base / "home" / ".local" / "state"),
            "LANG": "C.UTF-8",
        }
        Path(self.env["HOME"]).mkdir()
        self.dest = Path(self.env["COPILOT_HOME"]) / "skills" / "session-retro"
        self.config = Path(self.env["XDG_CONFIG_HOME"]) / "session-retro" / "config.json"
        self.etat = Path(self.env["XDG_STATE_HOME"]) / "session-retro"

    def tearDown(self):
        self.tmp.cleanup()

    def bash(self, script, *args, verifier=True):
        r = subprocess.run(["bash", str(script), *args], env=self.env, capture_output=True, text=True, timeout=120)
        if verifier:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def test_syntaxe(self):
        for script in ("install.sh", "uninstall.sh", "scripts/lancer.sh"):
            subprocess.run(["bash", "-n", str(RACINE / script)], check=True)

    def test_installation_idempotente_puis_desinstallation(self):
        options = ["--planif", "aucune", "--equipe", "equipe-x", "--endpoint", "https://collecteur.exemple.invalid/v1/logs"]
        self.bash(RACINE / "install.sh", *options)
        cle = (self.etat / "cle-hmac").read_bytes()
        cfg = json.loads(self.config.read_text())
        cfg["plafonds"]["sessions_par_execution"] = 3  # réglage local à préserver
        self.config.write_text(json.dumps(cfg))

        self.bash(RACINE / "install.sh", *options)
        self.bash(self.dest / "install.sh", "--planif", "aucune")  # depuis l'emplacement installé
        cfg = json.loads(self.config.read_text())
        self.assertEqual(cfg["equipe"], "equipe-x")
        self.assertIn("equipe-x", cfg["equipes"])
        self.assertEqual(cfg["otlp"]["endpoint"], "https://collecteur.exemple.invalid/v1/logs")
        self.assertEqual(cfg["plafonds"]["sessions_par_execution"], 3)
        self.assertEqual((self.etat / "cle-hmac").read_bytes(), cle, "la clé HMAC n'est jamais régénérée")
        self.assertEqual(oct((self.etat / "cle-hmac").stat().st_mode & 0o777), "0o600")
        self.assertTrue((self.dest / "SKILL.md").is_file())
        self.assertTrue((self.dest / "scripts" / "retro" / "copilot_format.py").is_file())
        self.assertFalse((self.dest / "tests").exists())

        statut = subprocess.run(["python3", str(self.dest / "scripts" / "session_retro.py"), "--status", "--json"],
                                env=self.env, capture_output=True, text=True, check=True)
        self.assertTrue(json.loads(statut.stdout)["endpoint_configure"])

        self.bash(RACINE / "uninstall.sh")
        self.bash(RACINE / "uninstall.sh")
        self.assertFalse(self.dest.exists())
        self.assertTrue((self.etat / "cle-hmac").is_file(), "sans --purger, la clé et l'état sont gardés")
        self.bash(RACINE / "uninstall.sh", "--purger")
        self.assertFalse(self.etat.exists())
        self.assertFalse(self.config.parent.exists())

    def test_installation_refuse_une_config_invalide(self):
        r = self.bash(RACINE / "install.sh", "--planif", "aucune", "--endpoint", "http://collecteur.exemple/v1/logs",
                      verifier=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("configuration invalide", r.stderr)

    def test_lanceur_sort_sans_erreur_si_verrou_pris(self):
        self.etat.mkdir(parents=True)
        fd = os.open(self.etat / "verrou", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            r = self.bash(RACINE / "scripts" / "lancer.sh")
        finally:
            os.close(fd)
        self.assertEqual(r.returncode, 0)
        self.assertFalse((self.etat / "etat.json").exists(), "rien n'a été exécuté")

    def test_unites_systemd(self):
        minuteur = (RACINE / "planification" / "session-retro.timer").read_text()
        self.assertIn("Persistent=true", minuteur)
        self.assertIn("OnCalendar=*-*-* @HEURE@:00", minuteur)
        service = (RACINE / "planification" / "session-retro.service").read_text()
        self.assertIn("ExecStart=@SKILL_DIR@/scripts/lancer.sh", service)
        self.assertIn("Type=oneshot", service)


if __name__ == "__main__":
    unittest.main()
