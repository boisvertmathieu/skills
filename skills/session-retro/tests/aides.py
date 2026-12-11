"""Outils communs aux tests (bibliothèque standard seulement)."""

from __future__ import annotations

import atexit
import contextlib
import gzip
import io
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

RACINE = Path(__file__).resolve().parents[1]
SCRIPTS = RACINE / "scripts"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
FAUX_COPILOT = Path(__file__).resolve().parent / "faux_copilot.py"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(FIXTURES) not in sys.path:
    sys.path.insert(0, str(FIXTURES))

from generer_fixtures import CWD_SECRET, SECRETS_PLANTES, generer  # noqa: E402

UTILISATEUR_PLANTE = "dev.utilisateur.secret"
TOUS_LES_SECRETS = SECRETS_PLANTES + [CWD_SECRET, UTILISATEUR_PLANTE, "/home/dev", "Hunter2", "revue-securite"]


_GENEREES: Path | None = None


def fixtures_home() -> Path:
    """Fixtures synthétiques générées une fois par processus de test, dans un dossier temporaire."""
    global _GENEREES
    if _GENEREES is None:
        racine = Path(tempfile.mkdtemp(prefix="session-retro-fixtures-"))
        atexit.register(shutil.rmtree, racine, True)
        _GENEREES = generer(racine / "copilot-home")
    return _GENEREES


def copier_fixtures(dossier: Path) -> Path:
    home = dossier / "copilot-home"
    shutil.copytree(fixtures_home(), home)
    return home


def ecrire_config(dossier: Path, home: Path, *, endpoint: str = "", encodage: str = "json", gzip_: bool = True,
                  **surcharges) -> Path:
    cfg = {
        "equipe": "equipe-test",
        "equipes": ["equipe-test", "autre-equipe"],
        "otlp": {"endpoint": endpoint, "encodage": encodage, "gzip": gzip_, "tentatives": 2, "delai_s": 5,
                 "fichier_jeton": str(dossier / "jeton")},
        "modele": {"commande": [sys.executable, str(FAUX_COPILOT)], "nom": None, "delai_s": 60},
        "sessions": {"copilot_home": str(home), "inactivite_heures": 4, "age_max_jours": 36500},
        "catalogue": {"agents": [], "skills": ["qa-test-cases"], "agents_integres": ["explore"]},
    }
    for cle, valeur in surcharges.items():
        cfg.setdefault(cle, {}).update(valeur)
    chemin = dossier / "config.json"
    chemin.write_text(json.dumps(cfg), encoding="utf-8")
    (dossier / "jeton").write_text("jeton-de-test-ne-doit-pas-sortir-ailleurs\n", encoding="utf-8")
    return chemin


@contextlib.contextmanager
def environnement(dossier: Path, home: Path, scenario: str = "valide"):
    env = {
        "SESSION_RETRO_CONFIG": str(dossier / "config.json"),
        "SESSION_RETRO_ETAT": str(dossier / "etat"),
        "COPILOT_HOME": str(home),
        "FAUX_COPILOT_JOURNAL": str(dossier / "journal-copilot.jsonl"),
        "FAUX_COPILOT_SCENARIO": scenario,
        "USER": UTILISATEUR_PLANTE,
        "LOGNAME": UTILISATEUR_PLANTE,
    }
    with mock.patch.dict(os.environ, env):
        yield


def executer(argv: list[str]) -> tuple[int, str, str]:
    import session_retro

    sortie, erreurs = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(sortie), contextlib.redirect_stderr(erreurs):
        code = session_retro.principal(argv)
    return code, sortie.getvalue(), erreurs.getvalue()


class ServeurOTLP:
    """Récepteur OTLP/HTTP minimal : capture les requêtes ; réponses programmables."""

    def __init__(self, reponses: list[int] | None = None):
        self.requetes: list[dict] = []
        self.reponses = list(reponses or [])
        parent = self

        class Gestionnaire(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                corps = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.headers.get("Content-Encoding") == "gzip":
                    corps = gzip.decompress(corps)
                parent.requetes.append({"chemin": self.path, "entetes": dict(self.headers), "corps": corps})
                code = parent.reponses.pop(0) if parent.reponses else 200
                self.send_response(code)
                if code == 503:
                    self.send_header("Retry-After", "0")
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        self.serveur = ThreadingHTTPServer(("127.0.0.1", 0), Gestionnaire)
        self.url = f"http://127.0.0.1:{self.serveur.server_address[1]}/v1/logs"
        self.fil = threading.Thread(target=self.serveur.serve_forever, daemon=True)

    def __enter__(self):
        self.fil.start()
        return self

    def __exit__(self, *exc):
        self.serveur.shutdown()
        self.serveur.server_close()

    def enregistrements(self) -> list[dict]:
        sortie = []
        for r in self.requetes:
            if r["entetes"].get("Content-Type") == "application/json":
                for rl in json.loads(r["corps"])["resourceLogs"]:
                    for sl in rl["scopeLogs"]:
                        sortie.extend(sl["logRecords"])
        return sortie


def attribut(enregistrement: dict, cle: str):
    for a in enregistrement["attributes"]:
        if a["key"] == cle:
            v = a["value"]
            return next(iter(v.values()))
    return None


def port_ferme() -> str:
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}/v1/logs"
