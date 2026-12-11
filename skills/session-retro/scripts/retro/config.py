"""Configuration, chemins locaux et clé HMAC."""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import re
import secrets
from pathlib import Path
from urllib.parse import urlparse

RE_CODE_EQUIPE = re.compile(r"[a-z][a-z0-9-]{1,31}")
RE_NOM_CIBLE = re.compile(r"[a-z0-9][a-z0-9._:-]{0,63}")
NOMS_RESERVES = {"principal", "hors_catalogue"}

DEFAUTS: dict = {
    "equipe": "a-valider",
    "equipes": ["a-valider"],
    "otlp": {
        "endpoint": "",
        "encodage": "json",
        "gzip": True,
        "entete_auth": "Authorization",
        "prefixe_auth": "Bearer ",
        "fichier_jeton": "~/.config/session-retro/jeton",
        "delai_s": 15,
        "tentatives": 4,
        "ca_bundle": None,
        "autoriser_http": False,
    },
    "modele": {
        "commande": ["copilot"],
        "nom": None,
        "delai_s": 240,
        "tentatives_par_session": 2,
    },
    "plafonds": {
        "sessions_par_execution": 10,
        "tokens_par_execution": 150000,
        "tokens_par_session": 20000,
    },
    "sessions": {
        "copilot_home": None,
        "inactivite_heures": 4,
        "age_max_jours": 14,
        "inclure_agent_principal": True,
    },
    "catalogue": {
        "agents": [],
        "skills": [],
        "agents_integres": ["explore", "task", "general-purpose", "code-review"],
    },
    "file_attente": {"lots_max": 500, "age_max_jours": 30},
}


class ErreurConfig(ValueError):
    pass


def dossier_config() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "session-retro"


def chemin_config(explicite: str | None = None) -> Path:
    if explicite:
        return Path(os.path.expanduser(explicite))
    if os.environ.get("SESSION_RETRO_CONFIG"):
        return Path(os.environ["SESSION_RETRO_CONFIG"])
    return dossier_config() / "config.json"


def dossier_etat() -> Path:
    if os.environ.get("SESSION_RETRO_ETAT"):
        return Path(os.environ["SESSION_RETRO_ETAT"])
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "session-retro"


def _fusion(base: dict, ajout: dict) -> dict:
    sortie = copy.deepcopy(base)
    for cle, valeur in ajout.items():
        if cle.startswith("_"):
            continue  # commentaires du fichier d'exemple
        if isinstance(valeur, dict) and isinstance(sortie.get(cle), dict):
            sortie[cle] = _fusion(sortie[cle], valeur)
        else:
            sortie[cle] = valeur
    return sortie


def charger(chemin: Path) -> dict:
    donnees = {}
    if chemin.is_file():
        try:
            donnees = json.loads(chemin.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ErreurConfig(f"configuration illisible : {chemin}") from e
        if not isinstance(donnees, dict):
            raise ErreurConfig("la configuration doit être un objet JSON")
    cfg = _fusion(DEFAUTS, donnees)
    verifier(cfg)
    return cfg


def verifier(cfg: dict) -> None:
    equipes = cfg["equipes"]
    if not isinstance(equipes, list) or not equipes or not all(isinstance(e, str) and RE_CODE_EQUIPE.fullmatch(e) for e in equipes):
        raise ErreurConfig("« equipes » : liste de codes [a-z][a-z0-9-]{1,31}")
    if cfg["equipe"] not in equipes:
        raise ErreurConfig("« equipe » doit faire partie de « equipes »")
    cat = cfg["catalogue"]
    for cle in ("agents", "skills", "agents_integres"):
        noms = cat.get(cle)
        if not isinstance(noms, list) or not all(isinstance(n, str) and RE_NOM_CIBLE.fullmatch(n) and n not in NOMS_RESERVES for n in noms):
            raise ErreurConfig(f"« catalogue.{cle} » : noms [a-z0-9][a-z0-9._:-]{{0,63}}")
    o = cfg["otlp"]
    if o["encodage"] not in ("json", "protobuf"):
        raise ErreurConfig("« otlp.encodage » : json ou protobuf")
    if o["endpoint"]:
        u = urlparse(o["endpoint"])
        local = u.hostname in ("localhost", "127.0.0.1", "::1")
        if u.scheme not in ("https", "http") or not u.hostname:
            raise ErreurConfig("« otlp.endpoint » : URL http(s) complète, se terminant par /v1/logs")
        if u.scheme == "http" and not (local or o.get("autoriser_http")):
            raise ErreurConfig("« otlp.endpoint » : https requis (http seulement en local ou avec autoriser_http)")
    m = cfg["modele"]
    if isinstance(m["commande"], str):
        m["commande"] = [m["commande"]]
    if not m["commande"] or not all(isinstance(x, str) and x for x in m["commande"]):
        raise ErreurConfig("« modele.commande » : liste non vide")
    if m["nom"] is not None and not (isinstance(m["nom"], str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", m["nom"])):
        raise ErreurConfig("« modele.nom » invalide")
    for cle, valeur in cfg["plafonds"].items():
        if not isinstance(valeur, int) or isinstance(valeur, bool) or valeur < 0:
            raise ErreurConfig(f"« plafonds.{cle} » : entier positif")


def noms_permis(cfg: dict) -> set[str]:
    cat = cfg["catalogue"]
    return set(cat["agents"]) | set(cat["skills"]) | set(cat["agents_integres"]) | NOMS_RESERVES


def lire_jeton(cfg: dict) -> str | None:
    chemin = cfg["otlp"].get("fichier_jeton")
    if not chemin:
        return None
    p = Path(os.path.expanduser(chemin))
    try:
        jeton = p.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return jeton or None


# --------------------------------------------------------------------------- #
# Clé HMAC et pseudonymes                                                      #
# --------------------------------------------------------------------------- #

def charger_cle(dossier: Path, creer: bool = True) -> bytes | None:
    """Clé HMAC locale au poste (32 octets aléatoires, 0600). Elle ne quitte jamais le poste."""
    chemin = dossier / "cle-hmac"
    if chemin.is_file():
        cle = chemin.read_bytes()
        if len(cle) >= 32:
            return cle
    if not creer:
        return None
    dossier.mkdir(parents=True, exist_ok=True, mode=0o700)
    cle = secrets.token_bytes(32)
    tmp = chemin.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(cle)
    os.replace(tmp, chemin)
    return cle


def pseudonyme(cle: bytes, espace: str, valeur: str) -> str:
    return hmac.new(cle, f"{espace}:{valeur}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]
