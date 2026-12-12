"""Pseudonymisation HMAC-SHA256 des identifiants.

Chaque identifiant est préfixé par son espace de noms (session:, dev:, nom:,
finding:) avant le HMAC : un même texte donne un pseudonyme différent selon
son rôle, et un pseudonyme ne peut pas être rejoué dans un autre champ.
"""
from __future__ import annotations

import getpass
import hashlib
import hmac
import os
import secrets
import subprocess
from pathlib import Path
from typing import Optional

from config import verifier_permissions

LONGUEUR_CLE_MIN = 32


class ErreurCle(Exception):
    pass


def generer_cle(chemin: Path) -> bool:
    """Crée une clé aléatoire (mode 600) si elle n'existe pas. Retourne True si créée."""
    if chemin.exists():
        return False
    chemin.parent.mkdir(parents=True, exist_ok=True)
    descripteur = os.open(str(chemin), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descripteur, "w", encoding="utf-8") as fichier:
        fichier.write(secrets.token_hex(32) + "\n")
    return True


def lire_cle(chemin: Path) -> bytes:
    if verifier_permissions(chemin):
        raise ErreurCle("clé HMAC non privée (chmod 600 requis)")
    try:
        cle = chemin.read_text(encoding="utf-8-sig").strip().encode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        detail = getattr(exc, "strerror", None) or "encodage UTF-8 invalide"
        raise ErreurCle(f"clé HMAC illisible : {chemin} ({detail})") from exc
    if len(cle) < LONGUEUR_CLE_MIN:
        raise ErreurCle(f"clé HMAC trop courte dans {chemin} (minimum {LONGUEUR_CLE_MIN} caractères)")
    return cle


class Pseudonymiseur:
    def __init__(self, cle: bytes):
        self._cle = cle

    def _hmac(self, espace: str, valeur: str) -> str:
        message = f"{espace}:{valeur}".encode("utf-8")
        return hmac.new(self._cle, message, hashlib.sha256).hexdigest()

    def session(self, identifiant: str) -> str:
        return self._hmac("session", identifiant.strip().lower())

    def dev(self, identifiant: str) -> str:
        return self._hmac("dev", identifiant.strip().lower())

    def nom(self, type_cible: str, nom: str) -> str:
        return self._hmac("nom", f"{type_cible}/{nom.strip().lower()}")

    def finding(self, *parties: str) -> str:
        return self._hmac("finding", "|".join(parties))


def identifiant_dev(source: str = "git-email") -> str:
    """Identifiant brut du développeur, à pseudonymiser avant toute sortie.

    git-email : `git config --global user.email`, sinon le nom d'utilisateur.
    user      : nom d'utilisateur du système.
    """
    if source == "git-email":
        courriel: Optional[str] = None
        try:
            resultat = subprocess.run(
                ["git", "config", "--global", "user.email"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            courriel = resultat.stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            courriel = None
        if courriel:
            return courriel
    return getpass.getuser()
