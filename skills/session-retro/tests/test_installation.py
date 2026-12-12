"""Installation dans un HOME temporaire, sans accès aux planificateurs du poste."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from aide import DOSSIER_SKILL


class TestPlanification(unittest.TestCase):
    def test_aucun_ne_confirme_pas_un_retrait_windows_impossible(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            marqueur = home / ".config/session-retro/planificateur"
            marqueur.parent.mkdir(parents=True)
            marqueur.write_text("tâche Windows session-retro via wsl.exe", encoding="utf-8")
            for nom in ("systemctl", "powershell.exe", "wslpath"):
                programme = home / nom
                programme.write_text("#!/bin/sh\nexit " + ("1" if nom == "powershell.exe" else "0") + "\n")
                programme.chmod(0o700)
            env = {"HOME": temp, "PATH": f"{home}:/usr/bin:/bin", "WSL_DISTRO_NAME": "test", "LANG": "C.UTF-8"}
            for mode in ("aucun", "systemd", "aucun"):
                resultat = subprocess.run(
                    ["bash", str(DOSSIER_SKILL / "scripts/install.sh"), "--planificateur", mode],
                    env=env, capture_output=True, text=True,
                )
                self.assertNotEqual(resultat.returncode, 0)
                self.assertIn("Windows", resultat.stderr)
                self.assertIn("Windows", marqueur.read_text(encoding="utf-8"))
                self.assertNotIn("aucun planificateur", resultat.stdout)
                self.assertFalse((home / ".config/systemd/user/session-retro.timer").exists())
                if mode == "systemd":
                    (home / "powershell.exe").unlink()
            resultat = subprocess.run(
                ["bash", str(DOSSIER_SKILL / "scripts/uninstall.sh")],
                env=env, capture_output=True, text=True,
            )
            self.assertNotEqual(resultat.returncode, 0)
            self.assertIn("Windows", marqueur.read_text(encoding="utf-8"))
            self.assertTrue((home / ".copilot/skills/session-retro/scripts/run.sh").exists())
            (home / "systemctl").write_text("#!/bin/sh\necho ActiveState=active\n")
            statut = subprocess.run(
                ["python3", str(DOSSIER_SKILL / "scripts/session_retro.py"), "--status"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("systemd actif", statut.stdout)
            self.assertIn("Retrait non confirmé de la tâche Windows", statut.stdout)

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
            self.assertIn("-Utilisateur ", appels.read_text(encoding="utf-8"))
            appels.unlink()
            installer("aucun")
            self.assertIn("-Supprimer", appels.read_text(encoding="utf-8"))
            installer("aucun")
            self.assertIn("SESSION_RETRO_EXCERPTS=1", config.read_text(encoding="utf-8"))
            self.assertEqual((home / ".config/session-retro/noms-autorises.txt").stat().st_mode & 0o777, 0o600)

    def test_nouvelle_installation_fusion_high_et_purge_etat_avec_guillemets(self):
        with tempfile.TemporaryDirectory(prefix="retro & #test ") as temp:
            home = Path(temp)
            binaires = home / "bin"
            binaires.mkdir()
            for nom in ("systemctl",):
                programme = binaires / nom
                programme.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                programme.chmod(0o700)
            env = {"HOME": temp, "PATH": f"{binaires}:/usr/bin:/bin", "LANG": "C.UTF-8"}
            subprocess.run(
                ["bash", str(DOSSIER_SKILL / "scripts/install.sh"), "--planificateur", "systemd"],
                env=env, capture_output=True, text=True, check=True,
            )
            cfg = home / ".config/session-retro/config.env"
            self.assertIn("SESSION_RETRO_FUSION_TIER=high", cfg.read_text(encoding="utf-8"))
            service = (home / ".config/systemd/user/session-retro.service").read_text(encoding="utf-8")
            self.assertIn(f'ExecStart=/bin/bash "{home}/.copilot/skills/session-retro/scripts/run.sh"', service)
            etat_perso = home / "mon etat"
            etat_perso.mkdir()
            (etat_perso / "state.json").write_text("{}", encoding="utf-8")
            with cfg.open("a", encoding="utf-8") as f:
                f.write(f'export SESSION_RETRO_STATE_DIR="{etat_perso}"\n')
            subprocess.run(
                ["bash", str(DOSSIER_SKILL / "scripts/uninstall.sh"), "--purger"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertFalse(etat_perso.exists())
            self.assertFalse((home / ".config/session-retro").exists())

    def test_reinstallation_preserve_extra_path_et_purge_protege_home(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            env = {"HOME": temp, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
            subprocess.run(
                ["bash", str(DOSSIER_SKILL / "scripts/install.sh"), "--planificateur", "aucun"],
                env=env, capture_output=True, text=True, check=True,
            )
            cfg = home / ".config/session-retro/config.env"
            with cfg.open("a", encoding="utf-8") as f:
                f.write("SESSION_RETRO_EXTRA_PATH=/mon/dossier/perso\n")
            subprocess.run(
                ["bash", str(DOSSIER_SKILL / "scripts/install.sh"), "--planificateur", "aucun"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("/mon/dossier/perso", cfg.read_text(encoding="utf-8"))
            with cfg.open("a", encoding="utf-8") as f:
                f.write("SESSION_RETRO_STATE_DIR=~\n")
            resultat = subprocess.run(
                ["bash", str(DOSSIER_SKILL / "scripts/uninstall.sh"), "--purger"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertTrue(home.exists())
            self.assertIn("chemin non purgé par sécurité", resultat.stderr)
