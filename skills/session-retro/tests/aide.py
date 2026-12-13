"""Outils communs aux tests : environnement isolé, faux collecteur OTLP, lancement de l'orchestrateur."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

DOSSIER_TESTS = Path(__file__).resolve().parent
DOSSIER_SKILL = DOSSIER_TESTS.parent
FIXTURES = DOSSIER_TESTS / "fixtures" / "copilot-home"
sys.path.insert(0, str(DOSSIER_SKILL / "scripts"))

import otlp  # noqa: E402
import session_retro  # noqa: E402

SESSION_A = "11111111-1111-4111-8111-111111111111"
SESSION_B = "22222222-2222-4222-8222-222222222222"
SESSION_C = "33333333-3333-4333-8333-333333333333"


class CollecteurOtlp:
    """Faux collecteur OTLP/HTTP. `codes` : statuts renvoyés tour à tour, puis 200."""

    def __init__(self, codes: Optional[List[int]] = None):
        self.codes = list(codes or [])
        self.requetes: List[Dict[str, Any]] = []
        self.reponse = b"{}"
        self.redirection = ""
        collecteur = self

        class Gestionnaire(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                corps = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                collecteur.requetes.append({"chemin": self.path, "entetes": dict(self.headers), "corps": corps})
                code = collecteur.codes.pop(0) if collecteur.codes else 200
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                if collecteur.redirection:
                    self.send_header("Location", collecteur.redirection)
                self.end_headers()
                self.wfile.write(collecteur.reponse)

            def do_GET(self) -> None:  # noqa: N802
                collecteur.requetes.append({"chemin": self.path, "entetes": dict(self.headers), "corps": b""})
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_: Any) -> None:
                pass

        self.serveur = ThreadingHTTPServer(("127.0.0.1", 0), Gestionnaire)
        self.url = f"http://127.0.0.1:{self.serveur.server_address[1]}"
        threading.Thread(target=self.serveur.serve_forever, daemon=True).start()

    def charges(self) -> List[Dict[str, Any]]:
        return [json.loads(r["corps"]) for r in self.requetes]

    def fermer(self) -> None:
        self.serveur.shutdown()
        self.serveur.server_close()


def port_ferme() -> str:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return f"http://127.0.0.1:{port}"


class TestAvecEnvironnement(unittest.TestCase):
    """Chaque test reçoit un $COPILOT_HOME (copie des fixtures), un état et une configuration jetables."""

    mode_copilot = "valide"

    def setUp(self) -> None:
        self.temp = Path(tempfile.mkdtemp(prefix="session-retro-test-"))
        self.racine = self.temp / "copilot-home"
        shutil.copytree(FIXTURES, self.racine)
        # La session C (sans shutdown) doit être inactive, quelle que soit la date du poste.
        journal = self.racine / "session-state" / SESSION_C / "events.jsonl"
        journal.write_text(journal.read_text(encoding="utf-8").replace("2026-11-02T", "2001-11-02T"), encoding="utf-8")
        self.etat = self.temp / "etat"
        self.config = self.temp / "config"
        self.config.mkdir()
        (self.config / "hmac.key").write_text("0123456789abcdef" * 4 + "\n", encoding="utf-8")
        (self.config / "hmac.key").chmod(0o600)
        (self.config / "noms-autorises.txt").write_text("", encoding="utf-8")
        (self.config / "config.env").write_text("", encoding="utf-8")
        faux = DOSSIER_TESTS / "fake_copilot.py"
        faux.chmod(faux.stat().st_mode | stat.S_IXUSR)
        self.journal_copilot = self.temp / "copilot.jsonl"
        self.env = {
            "SESSION_RETRO_CONFIG": str(self.config / "config.env"),
            "SESSION_RETRO_STATE_DIR": str(self.etat),
            "SESSION_RETRO_COPILOT_HOME": str(self.racine),
            "SESSION_RETRO_GITHUB_HOME": str(self.temp / ".github"),
            "SESSION_RETRO_DEFINITION_EXCERPTS": "0",
            "SESSION_RETRO_COPILOT_BIN": str(faux),
            "SESSION_RETRO_HMAC_KEY_FILE": str(self.config / "hmac.key"),
            "SESSION_RETRO_NOMS_AUTORISES_FILE": str(self.config / "noms-autorises.txt"),
            "SESSION_RETRO_OTLP_HEADERS_FILE": str(self.config / "otlp-headers"),
            "SESSION_RETRO_DEV_ID_SOURCE": "user",
            "SESSION_RETRO_LOOKBACK_DAYS": "100000",
            "SESSION_RETRO_IDLE_HOURS": "24",
            "SESSION_RETRO_EXCERPTS": "0",
            "SESSION_RETRO_OTLP_ENDPOINT": "https://otlp.example.invalid:4318",
            "FAKE_COPILOT_JOURNAL": str(self.journal_copilot),
            "FAKE_COPILOT_MODE": self.mode_copilot,
        }
        self.patch_env = mock.patch.dict(os.environ, self.env)
        self.patch_env.start()
        self.patch_attente = mock.patch.object(otlp.time, "sleep", lambda *_: None)
        self.patch_attente.start()

    def tearDown(self) -> None:
        self.patch_attente.stop()
        self.patch_env.stop()
        shutil.rmtree(self.temp, ignore_errors=True)

    def lancer(self, *arguments: str) -> Dict[str, Any]:
        sortie, erreurs = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(sortie), contextlib.redirect_stderr(erreurs):
            code = session_retro.main(list(arguments))
        return {"code": code, "stdout": sortie.getvalue(), "stderr": erreurs.getvalue()}

    def appels_copilot(self) -> List[Dict[str, Any]]:
        if not self.journal_copilot.is_file():
            return []
        return [json.loads(l) for l in self.journal_copilot.read_text(encoding="utf-8").splitlines() if l]

    def etat_json(self) -> Dict[str, Any]:
        return json.loads((self.etat / "state.json").read_text(encoding="utf-8"))
