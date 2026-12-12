"""Installation dans un HOME temporaire, sans accès aux planificateurs du poste."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from aide import DOSSIER_SKILL


class TestPlanification(unittest.TestCase):
    def test_aucun_retire_la_planification_et_preserve_la_configuration(self):
        with tempfile.TemporaryDirectory(prefix="retro test ") as temp:
            home = Path(temp)
            binaires = home / "bin"
            binaires.mkdir()
            for nom in ("systemctl", "powershell.exe", "wslpath"):
                programme = binaires / nom
                programme.write_text(
                    '#!/bin/sh\necho "${0##*/} $*" >> "$HOME/appels"\n', encoding="utf-8",
                )
                programme.chmod(0o700)
            environnement = {"HOME": temp, "PATH": f"{binaires}:/usr/bin:/bin", "WSL_DISTRO_NAME": "test",
                             "LANG": "C.UTF-8"}
            config = home / ".config/session-retro/config.env"
            config.parent.mkdir(parents=True)
            config.write_text("SESSION_RETRO_EXCERPTS=1\n", encoding="utf-8")
            appels = home / "appels"
            unites = home / ".config/systemd/user"

            def installer(mode):
                resultat = subprocess.run(
                    ["bash", str(DOSSIER_SKILL / "scripts/install.sh"), "--planificateur", mode],
                    env=environnement, capture_output=True, text=True, check=True,
                )
                self.assertIn("Extraits transmis à Copilot : non", resultat.stdout)

            installer("systemd")
            self.assertTrue((unites / "session-retro.timer").is_file())
            service = (unites / "session-retro.service").read_text(encoding="utf-8")
            self.assertIn(f'ExecStart=/bin/bash "{home}/.copilot/skills/session-retro/scripts/run.sh"', service)
            appels.unlink()
            installer("aucun")
            self.assertIn("systemctl --user disable --now session-retro.timer", appels.read_text(encoding="utf-8"))
            self.assertFalse(list(unites.glob("session-retro.*")))
            installer("windows")
            appels.unlink()
            installer("aucun")
            self.assertIn("-Supprimer", appels.read_text(encoding="utf-8"))
            installer("aucun")
            self.assertIn("SESSION_RETRO_EXCERPTS=1", config.read_text(encoding="utf-8"))
