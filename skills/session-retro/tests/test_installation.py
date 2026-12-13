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

    def test_bom_utf8_install_run_uninstall_tilde_extra_path_et_nvm_numerique(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            # NVM avec v9 et v22 : install.sh doit choisir v22 et non v9.
            for ver in ("v9.0.0", "v22.1.0"):
                b = home / ".nvm" / "versions" / "node" / ver / "bin"
                b.mkdir(parents=True)
                for outil in ("copilot", "node"):
                    p = b / outil
                    p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                    p.chmod(0o700)
            cfg_dir = home / ".config" / "session-retro"
            cfg_dir.mkdir(parents=True)
            cfg = cfg_dir / "config.env"
            etat_perso = home / "etat-bom"
            cfg.write_text(
                "\ufeffSESSION_RETRO_COPILOT_BIN=copilot\n"
                "SESSION_RETRO_STATE_DIR=~/etat-bom\n"
                "SESSION_RETRO_EXTRA_PATH=~/extra-a:~/extra-b\n",
                encoding="utf-8",
            )
            env = {"HOME": temp, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
            subprocess.run(
                ["bash", str(DOSSIER_SKILL / "scripts/install.sh"), "--planificateur", "aucun"],
                env=env, capture_output=True, text=True, check=True,
            )
            contenu = cfg.read_text(encoding="utf-8")
            self.assertFalse(contenu.startswith("\ufeff"))
            self.assertEqual(contenu.count("SESSION_RETRO_COPILOT_BIN="), 1)
            self.assertIn(f"SESSION_RETRO_COPILOT_BIN={home}/.nvm/versions/node/v22.1.0/bin/copilot", contenu)
            self.assertIn("~/extra-a:~/extra-b", contenu)

            # run.sh doit développer ~ au début et après : dans SESSION_RETRO_EXTRA_PATH, même avec BOM.
            (home / "extra-a").mkdir()
            (home / "extra-b").mkdir()
            faux_py = home / "extra-a" / "python3"
            faux_py.write_text(
                '#!/bin/sh\nprintf "%s|%s|%s\\n" "$SESSION_RETRO_LOCK_HELD" "$(command -v outil-b)" "$PATH"\n',
                encoding="utf-8",
            )
            faux_py.chmod(0o700)
            outil_b = home / "extra-b" / "outil-b"
            outil_b.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            outil_b.chmod(0o700)
            cfg.write_text(
                "\ufeffSESSION_RETRO_STATE_DIR=~/etat-bom\n"
                "SESSION_RETRO_EXTRA_PATH=~/extra-a:~/extra-b\n",
                encoding="utf-8",
            )
            run_env = dict(env)
            run_env["SESSION_RETRO_CONFIG"] = str(cfg)
            sortie_run = subprocess.run(
                ["bash", str(DOSSIER_SKILL / "scripts/run.sh")],
                env=run_env, capture_output=True, text=True, check=True,
            )
            verrou_lu, outil_b_lu, path_lu = sortie_run.stdout.strip().split("|", 2)
            self.assertEqual(verrou_lu, "1")
            self.assertEqual(outil_b_lu, str(outil_b))
            self.assertTrue((etat_perso / "session-retro.lock").exists())
            self.assertTrue(path_lu.startswith(f"{home}/extra-a:{home}/extra-b:"))
            self.assertNotIn("~", path_lu)

            # uninstall.sh --purger doit lire SESSION_RETRO_STATE_DIR même avec BOM en tête de config.env.
            etat_perso.mkdir(exist_ok=True)
            (etat_perso / "state.json").write_text("{}", encoding="utf-8")
            subprocess.run(
                ["bash", str(DOSSIER_SKILL / "scripts/uninstall.sh"), "--purger"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertFalse(etat_perso.exists())

    def test_install_cle_hmac_validee_et_mise_shims_detecte(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            mise = home / ".local" / "share" / "mise" / "shims"
            mise.mkdir(parents=True)
            (mise / "copilot").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (mise / "copilot").chmod(0o700)
            env = {"HOME": temp, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}

            cle_courte = home / "courte.key"
            cle_courte.write_text("trop-courte\n", encoding="utf-8")
            echec = subprocess.run(
                ["bash", str(DOSSIER_SKILL / "scripts/install.sh"), "--planificateur", "aucun", "--cle-hmac", str(cle_courte)],
                env=env, capture_output=True, text=True,
            )
            self.assertNotEqual(echec.returncode, 0)
            self.assertIn("32", echec.stderr)
            self.assertFalse((home / ".config/session-retro/hmac.key").exists())

            cle_ok = home / "ok.key"
            cle_ok.write_text("\ufeff" + "a" * 32 + "\n", encoding="utf-8")
            ok = subprocess.run(
                ["bash", str(DOSSIER_SKILL / "scripts/install.sh"), "--planificateur", "aucun", "--cle-hmac", str(cle_ok)],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertEqual(ok.returncode, 0)
            cfg = (home / ".config/session-retro/config.env").read_text(encoding="utf-8")
            self.assertIn(f"SESSION_RETRO_COPILOT_BIN={mise}/copilot", cfg)

    def test_aide_scripts_tilde_strict_et_garde_fou_purge_normalise(self):
        for script in ("install.sh", "uninstall.sh"):
            aide = subprocess.run(
                ["bash", str(DOSSIER_SKILL / "scripts" / script), "--help"],
                capture_output=True, text=True, check=True,
            )
            self.assertNotIn("set -euo pipefail", aide.stdout, script)

        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            home.mkdir()
            (home / "temoin.txt").write_text("conserver", encoding="utf-8")
            cfg_dir = home / ".config" / "session-retro"
            cfg_dir.mkdir(parents=True)
            cfg = home / "ma-config.env"
            (home / "bin-run").mkdir()
            faux_py = home / "bin-run" / "python3"
            faux_py.write_text('#!/bin/sh\nprintf "%s\\n" "$PATH"\n', encoding="utf-8")
            faux_py.chmod(0o700)
            cfg.write_text(
                "SESSION_RETRO_STATE_DIR=~/etat-tilde\n"
                "SESSION_RETRO_EXTRA_PATH=~/bin-run:~autre/bin\n",
                encoding="utf-8",
            )
            env = {
                "HOME": str(home),
                "PATH": "/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "SESSION_RETRO_CONFIG": "~/ma-config.env",
            }
            sortie_run = subprocess.run(
                ["bash", str(DOSSIER_SKILL / "scripts/run.sh")],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertTrue((home / "etat-tilde" / "session-retro.lock").exists())
            self.assertIn(f"{home}/bin-run:~autre/bin:", sortie_run.stdout)
            self.assertNotIn(f"{home}autre", sortie_run.stdout)

            # uninstall.sh --purger ne doit jamais supprimer $HOME même avec //, /., ou sub/..
            for dangereux in (f"{home}//", f"{home}/.", f"{home}/sub/..", "."):
                cfg_dir.mkdir(parents=True, exist_ok=True)
                (cfg_dir / "config.env").write_text(f"SESSION_RETRO_STATE_DIR={dangereux}\n", encoding="utf-8")
                res = subprocess.run(
                    ["bash", str(DOSSIER_SKILL / "scripts/uninstall.sh"), "--purger"],
                    env={"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                    capture_output=True, text=True, check=True,
                )
                self.assertTrue((home / "temoin.txt").exists(), dangereux)
                self.assertIn("chemin non purgé par sécurité", res.stderr, dangereux)

    def test_script_windows_ascii_pur_et_crlf(self):
        brut = (DOSSIER_SKILL / "windows/register-task.ps1").read_bytes()
        self.assertTrue(all(octet < 128 for octet in brut), "register-task.ps1 doit rester en ASCII pur")
        self.assertGreater(brut.count(b"\r\n"), 0)
        self.assertEqual(brut.count(b"\n"), brut.count(b"\r\n"), "register-task.ps1 doit utiliser CRLF")

    def test_install_sur_place_preserve_permissions_modules_lib(self):
        import shutil
        import stat

        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            home = base / "home"
            home.mkdir()
            copie = base / "session-retro"
            shutil.copytree(DOSSIER_SKILL, copie)
            (copie / "scripts/config.py").chmod(0o644)
            (copie / "scripts/planification.sh").chmod(0o644)
            env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
            subprocess.run(
                ["bash", str(copie / "scripts/install.sh"), "--sur-place", "--planificateur", "aucun"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertFalse((copie / "scripts/config.py").stat().st_mode & stat.S_IXUSR)
            self.assertFalse((copie / "scripts/planification.sh").stat().st_mode & stat.S_IXUSR)
            for nom in ("install.sh", "uninstall.sh", "run.sh", "session_retro.py", "validate.py"):
                self.assertTrue((copie / "scripts" / nom).stat().st_mode & stat.S_IXUSR, nom)
