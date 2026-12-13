"""État local pour l'idempotence.

Fichier JSON unique (écriture atomique) dans le dossier d'état :
- sessions        : identifiant brut -> statut d'analyse (une session analysée ne l'est plus jamais) ;
- analyses        : identifiants des sessions créées par `copilot -p` pour l'analyse, à exclure ;
- exportes        : identifiants de findings déjà acceptés par le collecteur ;
- reprendre_apres : session à dépasser au prochain passage après une panne du CLI ;
- derniere_execution : résumé chiffré de la dernière exécution.

L'état reste sur le poste et ne contient aucun texte de session.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

VERSION_ETAT = 1

STATUTS_FINAUX = {"analysee", "sans_cible", "abandonnee"}


class ErreurEtat(Exception):
    pass


def maintenant() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(date: datetime) -> str:
    return date.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Etat:
    def __init__(self, dossier: Path):
        self.dossier = dossier
        self.chemin = dossier / "state.json"
        self.donnees: Dict[str, Any] = {
            "version": VERSION_ETAT, "sessions": {}, "analyses": {}, "exportes": {}, "derniere_execution": None,
            "reprendre_apres": None,
        }
        if self.chemin.is_file():
            try:
                contenu = json.loads(self.chemin.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                raise ErreurEtat(f"fichier d'état illisible : {self.chemin}") from exc
            if not isinstance(contenu, dict) or contenu.get("version") != VERSION_ETAT:
                raise ErreurEtat(f"fichier d'état corrompu ou version non prise en charge : {self.chemin}")
            for cle in ("sessions", "analyses", "exportes"):
                if cle in contenu and not isinstance(contenu[cle], dict):
                    raise ErreurEtat(f"fichier d'état corrompu ({cle}) : {self.chemin}")
            if "derniere_execution" in contenu and contenu["derniere_execution"] is not None and not isinstance(contenu["derniere_execution"], dict):
                raise ErreurEtat(f"fichier d'état corrompu (derniere_execution) : {self.chemin}")
            if "reprendre_apres" in contenu and contenu["reprendre_apres"] is not None and not isinstance(contenu["reprendre_apres"], str):
                raise ErreurEtat(f"fichier d'état corrompu (reprendre_apres) : {self.chemin}")
            for cle in self.donnees:
                if cle in contenu:
                    self.donnees[cle] = contenu[cle]

    # --- sessions analysées
    def statut(self, identifiant: str) -> Optional[Dict[str, Any]]:
        return self.donnees["sessions"].get(identifiant)

    def a_traiter(self, identifiant: str, max_tentatives: int) -> bool:
        statut = self.statut(identifiant)
        if statut is None:
            return True
        if statut.get("statut") in STATUTS_FINAUX:
            return False
        return int(statut.get("tentatives", 0)) < max_tentatives

    def marquer(self, identifiant: str, statut: str, **details: Any) -> None:
        precedent = self.donnees["sessions"].get(identifiant, {})
        entree = {"statut": statut, "le": iso(maintenant()), "tentatives": int(precedent.get("tentatives", 0))}
        entree.update(details)
        self.donnees["sessions"][identifiant] = entree

    def marquer_echec(self, identifiant: str, max_tentatives: int) -> str:
        """Compte une tentative ratée ; au-delà de max_tentatives, la session est abandonnée."""
        precedent = self.donnees["sessions"].get(identifiant, {})
        tentatives = int(precedent.get("tentatives", 0)) + 1
        statut = "abandonnee" if tentatives >= max_tentatives else "echec"
        self.donnees["sessions"][identifiant] = {"statut": statut, "le": iso(maintenant()), "tentatives": tentatives}
        return statut

    # --- sessions d'analyse à exclure
    def noter_analyse(self, identifiant: str) -> None:
        self.donnees["analyses"][identifiant] = iso(maintenant())

    def est_analyse(self, identifiant: str) -> bool:
        return identifiant in self.donnees["analyses"]

    # --- findings exportés
    def deja_exporte(self, id_finding: str) -> bool:
        return id_finding in self.donnees["exportes"]

    def noter_exporte(self, id_finding: str) -> None:
        self.donnees["exportes"][id_finding] = iso(maintenant())

    def purger(self, jours: int = 400) -> None:
        """Oublie les identifiants très anciens pour borner la taille du fichier."""
        limite = iso(maintenant() - timedelta(days=jours))
        for cle in ("analyses", "exportes"):
            self.donnees[cle] = {k: v for k, v in self.donnees[cle].items() if v >= limite}
        self.donnees["sessions"] = {
            k: v for k, v in self.donnees["sessions"].items() if str(v.get("le", "")) >= limite
        }

    def sauvegarder(self) -> None:
        self.dossier.mkdir(parents=True, exist_ok=True, mode=0o700)
        descripteur, temporaire = tempfile.mkstemp(dir=str(self.dossier), prefix=".state.", suffix=".json")
        try:
            with os.fdopen(descripteur, "w", encoding="utf-8") as fichier:
                json.dump(self.donnees, fichier, ensure_ascii=False, indent=1, sort_keys=True)
                fichier.flush()
                os.fsync(fichier.fileno())
            os.replace(temporaire, self.chemin)
        except BaseException:
            try:
                os.unlink(temporaire)
            except OSError:
                pass
            raise
