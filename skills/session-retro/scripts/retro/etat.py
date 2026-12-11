"""État local (idempotence), verrou d'exécution et file d'attente hors ligne."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

STATUTS_FINAUX = {"envoyee", "en_file", "sans_constat", "sans_cible", "trop_grosse", "abandonnee"}


class DejaEnCours(RuntimeError):
    pass


def _ecrire_atomique(chemin: Path, contenu: str) -> None:
    chemin.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = chemin.with_name(f".{chemin.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(contenu)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, chemin)


@contextlib.contextmanager
def verrou(dossier: Path):
    """Verrou flock non bloquant propre au processus Python (le planificateur ajoute le sien)."""
    dossier.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(dossier / "verrou-execution", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise DejaEnCours("une exécution est déjà en cours") from e
        yield
    finally:
        os.close(fd)


class Etat:
    """etat.json : {sessions: {pseudo: {statut, le, tentatives}}, internes: [pseudo], totaux, derniere_execution}."""

    def __init__(self, dossier: Path):
        self.chemin = dossier / "etat.json"
        self.donnees = {"version": 1, "sessions": {}, "internes": [], "totaux": {}, "derniere_execution": None}
        if self.chemin.is_file():
            try:
                lu = json.loads(self.chemin.read_text(encoding="utf-8"))
                if isinstance(lu, dict) and lu.get("version") == 1:
                    self.donnees.update(lu)
            except ValueError:
                pass  # état corrompu : on repart à vide (pire cas : une session réanalysée)

    def statut(self, pseudo: str) -> dict | None:
        return self.donnees["sessions"].get(pseudo)

    def a_ignorer(self, pseudo: str, tentatives_max: int) -> bool:
        if pseudo in self.donnees["internes"]:
            return True
        s = self.statut(pseudo)
        if not s:
            return False
        return s["statut"] in STATUTS_FINAUX or s.get("tentatives", 0) >= tentatives_max

    def marquer(self, pseudo: str, statut: str, *, tentative: bool = False) -> None:
        s = self.donnees["sessions"].setdefault(pseudo, {"tentatives": 0})
        s["statut"] = statut
        s["le"] = maintenant_iso()
        if tentative:
            s["tentatives"] = s.get("tentatives", 0) + 1

    def ajouter_interne(self, pseudo: str) -> None:
        if pseudo not in self.donnees["internes"]:
            self.donnees["internes"].append(pseudo)
            self.donnees["internes"] = self.donnees["internes"][-2000:]

    def incrementer(self, cle: str, n: int = 1) -> None:
        self.donnees["totaux"][cle] = self.donnees["totaux"].get(cle, 0) + n

    def purger(self, jours: int = 180) -> None:
        limite = time.time() - jours * 86400
        garder = {}
        for pseudo, s in self.donnees["sessions"].items():
            try:
                quand = datetime.strptime(s.get("le", ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                quand = time.time()
            if quand >= limite:
                garder[pseudo] = s
        self.donnees["sessions"] = garder

    def sauvegarder(self) -> None:
        _ecrire_atomique(self.chemin, json.dumps(self.donnees, ensure_ascii=False, indent=1, sort_keys=True))


class FileAttente:
    """Lots de constats validés en attente d'envoi : un fichier JSON par session analysée."""

    def __init__(self, dossier: Path):
        self.dossier = dossier / "file"
        self.rejets = dossier / "rejets"

    def ajouter(self, session: str, findings: list[dict]) -> Path:
        nom = f"lot-{time.time_ns():020d}-{secrets.token_hex(3)}.json"
        chemin = self.dossier / nom
        _ecrire_atomique(chemin, json.dumps({"version": 1, "session": session, "cree_le": maintenant_iso(),
                                             "findings": findings}, ensure_ascii=False))
        return chemin

    def lots(self) -> list[Path]:
        if not self.dossier.is_dir():
            return []
        return sorted(p for p in self.dossier.glob("lot-*.json") if p.is_file())

    @staticmethod
    def lire(chemin: Path) -> dict | None:
        try:
            lot = json.loads(chemin.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(lot, dict) or not isinstance(lot.get("findings"), list):
            return None
        return lot

    def retirer(self, chemin: Path) -> None:
        with contextlib.suppress(FileNotFoundError):
            chemin.unlink()

    def rejeter(self, chemin: Path) -> None:
        self.rejets.mkdir(parents=True, exist_ok=True, mode=0o700)
        with contextlib.suppress(FileNotFoundError):
            os.replace(chemin, self.rejets / chemin.name)

    def purger(self, lots_max: int, age_max_jours: int) -> int:
        lots = self.lots()
        limite = time.time_ns() - age_max_jours * 86400 * 10**9
        retires = 0
        for i, p in enumerate(lots):
            try:
                horodatage = int(p.name.split("-")[1])
            except (IndexError, ValueError):
                horodatage = 0
            if horodatage < limite or i < len(lots) - lots_max:
                self.retirer(p)
                retires += 1
        return retires

    def nombre_rejets(self) -> int:
        return len(list(self.rejets.glob("lot-*.json"))) if self.rejets.is_dir() else 0


def maintenant_iso(quand: datetime | None = None) -> str:
    quand = quand or datetime.now(timezone.utc)
    return quand.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
