"""Configuration de session-retro.

La configuration vient, par ordre de priorité :
1. des variables d'environnement SESSION_RETRO_* ;
2. du fichier ~/.config/session-retro/config.env (format CLE=valeur, lu sans
   l'exécuter : aucune substitution de shell) ;
3. des valeurs par défaut ci-dessous.

Les secrets (en-têtes d'authentification OTLP, clé HMAC) vivent dans des
fichiers en mode 600, jamais dans le dépôt.
"""
from __future__ import annotations

import os
import re
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlsplit

VERSION = "1.2.0"
DOSSIER_SKILL = Path(__file__).resolve().parent.parent
AVERTISSEMENT_ENDPOINT_FICTIF = (
    "SESSION_RETRO_OTLP_ENDPOINT est encore la valeur fictive : l'export ira dans la file locale."
)


class ErreurConfig(ValueError):
    pass


def est_endpoint_fictif(url: str) -> bool:
    return "example.invalid" in url.lower()


def normaliser_modele(valeur: str) -> str:
    """Normalise « fusion » en minuscules tout en préservant la casse des autres modèles."""
    propre = valeur.strip()
    return "fusion" if propre.lower() == "fusion" else propre


def _xdg(variable: str, defaut: str) -> Path:
    valeur = os.environ.get(variable, "").strip()
    return Path(os.path.expanduser(valeur)) if valeur else Path.home() / defaut


def dossier_config() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / "session-retro"


def dossier_etat_defaut() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state") / "session-retro"


DOSSIER_CONFIG = dossier_config()
DOSSIER_ETAT = dossier_etat_defaut()

DEFAUTS: Dict[str, str] = {
    # Export OTLP/HTTP (encodage JSON). Valeurs fictives à remplacer.
    "SESSION_RETRO_OTLP_ENDPOINT": "https://otlp.example.invalid:4318",
    "SESSION_RETRO_OTLP_HEADERS_FILE": str(DOSSIER_CONFIG / "otlp-headers"),
    "SESSION_RETRO_OTLP_CA_FILE": "",
    "SESSION_RETRO_OTLP_TIMEOUT_S": "10",
    "SESSION_RETRO_OTLP_TENTATIVES": "4",
    "SESSION_RETRO_OTLP_COMPRESSION": "none",
    "SESSION_RETRO_SERVICE_NAME": "session-retro",
    # Pseudonymisation.
    "SESSION_RETRO_HMAC_KEY_FILE": str(DOSSIER_CONFIG / "hmac.key"),
    "SESSION_RETRO_DEV_ID_SOURCE": "git-email",
    "SESSION_RETRO_NOMS_AUTORISES_FILE": str(DOSSIER_CONFIG / "noms-autorises.txt"),
    # Copilot CLI (modèle Copilot Fusion High).
    "SESSION_RETRO_COPILOT_BIN": "copilot",
    "SESSION_RETRO_COPILOT_HOME": "",
    "SESSION_RETRO_GITHUB_HOME": "~/.github",
    "SESSION_RETRO_DEFINITION_EXCERPTS": "copilot",
    "SESSION_RETRO_EXTRA_PATH": "",
    "SESSION_RETRO_MODEL": "fusion",
    "SESSION_RETRO_FUSION_TIER": "high",
    "SESSION_RETRO_LLM_TIMEOUT_S": "600",
    # Plafonds.
    "SESSION_RETRO_MAX_SESSIONS": "20",
    "SESSION_RETRO_MAX_TOKENS_RUN": "150000",
    "SESSION_RETRO_MAX_TOKENS_SESSION": "20000",
    "SESSION_RETRO_LOOKBACK_DAYS": "14",
    "SESSION_RETRO_IDLE_HOURS": "24",
    "SESSION_RETRO_MAX_TENTATIVES_ANALYSE": "3",
    # Le résumé est transmis au service de modèles de Copilot. Extraits sur consentement uniquement.
    "SESSION_RETRO_EXCERPTS": "0",
    # File locale d'export hors ligne.
    "SESSION_RETRO_QUEUE_MAX_FILES": "500",
    "SESSION_RETRO_QUEUE_MAX_DAYS": "30",
    "SESSION_RETRO_STATE_DIR": str(DOSSIER_ETAT),
}


def defauts_actuels() -> Dict[str, str]:
    """Valeurs par défaut évaluées avec XDG_CONFIG_HOME / XDG_STATE_HOME courants."""
    cfg_dir = dossier_config()
    etat_dir = dossier_etat_defaut()
    valeurs = dict(DEFAUTS)
    valeurs.update({
        "SESSION_RETRO_OTLP_HEADERS_FILE": str(cfg_dir / "otlp-headers"),
        "SESSION_RETRO_HMAC_KEY_FILE": str(cfg_dir / "hmac.key"),
        "SESSION_RETRO_NOMS_AUTORISES_FILE": str(cfg_dir / "noms-autorises.txt"),
        "SESSION_RETRO_STATE_DIR": str(etat_dir),
    })
    return valeurs


def lire_fichier_env(chemin: Path) -> Dict[str, str]:
    """Lit un fichier CLE=valeur. Les lignes vides et les commentaires (#) sont ignorés.

    Les guillemets entourant une valeur sont retirés. Rien n'est interprété.
    """
    valeurs: Dict[str, str] = {}
    if not chemin.is_file():
        return valeurs
    try:
        texte = chemin.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ErreurConfig(f"fichier de configuration illisible : {chemin}") from exc
    for ligne in texte.splitlines():
        ligne = ligne.strip()
        if not ligne or ligne.startswith("#") or "=" not in ligne:
            continue
        cle, valeur = ligne.split("=", 1)
        cle, valeur = cle.strip(), valeur.strip()
        if cle.startswith("export "):
            cle = cle[len("export "):].strip()
        if len(valeur) >= 2 and valeur[0] == valeur[-1] and valeur[0] in "\"'":
            valeur = valeur[1:-1]
        valeurs[cle] = valeur
    return valeurs


def verifier_permissions(chemin: Path) -> Optional[str]:
    """Avertissement si un fichier secret est lisible par le groupe ou les autres."""
    try:
        mode = chemin.stat().st_mode
    except OSError:
        return None
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        return f"{chemin} est lisible par d'autres utilisateurs : chmod 600 {chemin}"
    return None


def hote_otlp(url: str) -> str:
    """Valide la destination, sans jamais inclure l'URL dans les diagnostics."""
    if any(ord(c) <= 32 or ord(c) >= 127 or c in "\\?#" for c in url):
        raise ValueError("URL OTLP invalide")
    try:
        adresse = urlsplit(url)
        hote, port = adresse.hostname, adresse.port
    except ValueError:
        raise ValueError("URL OTLP invalide") from None
    if (not hote or adresse.username is not None or adresse.password is not None
            or "@" in adresse.netloc or "%" in adresse.netloc or port == 0):
        raise ValueError("URL OTLP invalide")
    local = re.fullmatch(r"(?:127\.0\.0\.1|\[::1\])(?::[0-9]+)?", adresse.netloc)
    if adresse.scheme != "https" and not (adresse.scheme == "http" and local):
        raise ValueError("HTTPS requis hors boucle locale (127.0.0.1 ou [::1])")
    return adresse.netloc


@dataclass
class Config:
    valeurs: Dict[str, str]
    avertissements: List[str] = field(default_factory=list)
    dossier_configuration: Optional[Path] = None

    def texte(self, cle: str) -> str:
        return self.valeurs.get(cle, DEFAUTS.get(cle, ""))

    def entier(self, cle: str) -> int:
        try:
            return int(self.texte(cle))
        except ValueError:
            return int(DEFAUTS[cle])

    def chemin(self, cle: str) -> Path:
        return Path(os.path.expanduser(self.texte(cle)))

    @property
    def dossier_etat(self) -> Path:
        return self.chemin("SESSION_RETRO_STATE_DIR")

    @property
    def extraits(self) -> bool:
        # « 1 » était la valeur par défaut en 1.0, pas un consentement à l'envoi.
        return self.texte("SESSION_RETRO_EXCERPTS").strip() == "copilot"

    @property
    def extraits_definitions(self) -> bool:
        return self.texte("SESSION_RETRO_DEFINITION_EXCERPTS").strip() == "copilot"

    @property
    def modele(self) -> str:
        return normaliser_modele(self.texte("SESSION_RETRO_MODEL"))

    @property
    def niveau_fusion(self) -> str:
        return self.texte("SESSION_RETRO_FUSION_TIER").strip().lower()

    def endpoint_logs(self) -> str:
        base = self.texte("SESSION_RETRO_OTLP_ENDPOINT").rstrip("/")
        return base if base.endswith("/v1/logs") else base + "/v1/logs"

    def entetes_otlp(self) -> Dict[str, str]:
        """Uniquement le fichier dédié : ne jamais réutiliser les en-têtes OTEL du poste."""
        fichier = self.chemin("SESSION_RETRO_OTLP_HEADERS_FILE")
        if not fichier.exists():
            return {}
        if not fichier.is_file() or verifier_permissions(fichier):
            raise ValueError("fichier d'en-têtes OTLP non privé")
        reserves = {"host", "content-length", "content-type", "content-encoding", "transfer-encoding",
                    "user-agent", "proxy-authorization", "connection"}
        entetes: Dict[str, str] = {}
        for ligne in fichier.read_text(encoding="utf-8-sig").splitlines():
            if not ligne.strip() or ligne.lstrip().startswith("#"):
                continue
            nom, _, valeur = ligne.partition("=")
            nom, valeur = nom.strip(), valeur.strip()
            if (not re.fullmatch(r"[A-Za-z0-9-]+", nom) or nom.lower() in reserves
                    or not re.fullmatch(r"[ -~]+", valeur)):
                raise ValueError("en-tête OTLP invalide ou réservé")
            reserves.add(nom.lower())
            entetes[nom] = valeur
        return entetes

    def noms_autorises(self) -> List[str]:
        """Liste fermée des noms d'agents et de skills qui peuvent sortir en clair."""
        noms: List[str] = []
        for chemin in (DOSSIER_SKILL / "config" / "noms-autorises.txt", self.chemin("SESSION_RETRO_NOMS_AUTORISES_FILE")):
            if chemin.is_file():
                try:
                    lignes = chemin.read_text(encoding="utf-8-sig").splitlines()
                except (OSError, UnicodeDecodeError) as exc:
                    raise ErreurConfig(f"liste de noms autorisés illisible : {chemin}") from exc
                for ligne in lignes:
                    ligne = ligne.split("#", 1)[0].strip().lower()
                    if ligne:
                        noms.append(ligne)
        return sorted(set(noms))


def charger(fichier: Optional[Path] = None) -> Config:
    cfg_dir = dossier_config()
    env_cfg = os.environ.get("SESSION_RETRO_CONFIG", "").strip()
    chemin_fichier = (
        Path(fichier) if fichier is not None else (
            Path(os.path.expanduser(env_cfg)) if env_cfg else cfg_dir / "config.env"
        )
    )
    valeurs = defauts_actuels()
    valeurs.update(lire_fichier_env(chemin_fichier))
    for cle in DEFAUTS:
        if cle in os.environ:
            valeurs[cle] = os.environ[cle]
    valeurs["SESSION_RETRO_MODEL"] = normaliser_modele(valeurs["SESSION_RETRO_MODEL"])
    valeurs["SESSION_RETRO_FUSION_TIER"] = valeurs["SESSION_RETRO_FUSION_TIER"].strip().lower()
    config = Config(valeurs, dossier_configuration=chemin_fichier.parent)
    if not config.chemin("SESSION_RETRO_GITHUB_HOME").is_absolute():
        raise ErreurConfig("SESSION_RETRO_GITHUB_HOME doit être un chemin absolu ou commencer par ~/.")
    if config.extraits_definitions:
        config.avertissements.append(
            "Copilot peut recevoir des passages des définitions locales. "
            "Utilisez SESSION_RETRO_DEFINITION_EXCERPTS=0 pour les désactiver."
        )
    elif config.texte("SESSION_RETRO_DEFINITION_EXCERPTS").strip() != "0":
        config.avertissements.append("SESSION_RETRO_DEFINITION_EXCERPTS ignoré, passages désactivés.")
    if config.extraits:
        config.avertissements.append("extraits activés : le résumé destiné à Copilot peut contenir du texte de session.")
    elif config.texte("SESSION_RETRO_EXCERPTS").strip() != "0":
        config.avertissements.append(
            "SESSION_RETRO_EXCERPTS ignoré : extraits désactivés. Utilisez 0 ou, avec accord explicite, copilot."
        )
    if config.texte("SESSION_RETRO_OTLP_COMPRESSION").strip().lower() not in ("none", "gzip"):
        config.avertissements.append(
            "SESSION_RETRO_OTLP_COMPRESSION inconnu : envoi sans compression (valeurs reconnues : none, gzip)."
        )
    if (config.modele == "fusion"
            and config.niveau_fusion
            and config.niveau_fusion not in ("standard", "high", "max")):
        config.avertissements.append(
            "SESSION_RETRO_FUSION_TIER inhabituel pour fusion (valeurs attendues : standard, high, max)."
        )
    for cle_entier in (
        "SESSION_RETRO_OTLP_TIMEOUT_S", "SESSION_RETRO_OTLP_TENTATIVES", "SESSION_RETRO_LLM_TIMEOUT_S",
        "SESSION_RETRO_MAX_SESSIONS", "SESSION_RETRO_MAX_TOKENS_RUN", "SESSION_RETRO_MAX_TOKENS_SESSION",
        "SESSION_RETRO_LOOKBACK_DAYS", "SESSION_RETRO_IDLE_HOURS", "SESSION_RETRO_MAX_TENTATIVES_ANALYSE",
        "SESSION_RETRO_QUEUE_MAX_FILES", "SESSION_RETRO_QUEUE_MAX_DAYS",
    ):
        try:
            int(config.texte(cle_entier))
        except ValueError:
            config.avertissements.append(
                f"{cle_entier} non numérique : valeur par défaut utilisée ({DEFAUTS[cle_entier]})."
            )
    if est_endpoint_fictif(config.texte("SESSION_RETRO_OTLP_ENDPOINT")):
        config.avertissements.append(AVERTISSEMENT_ENDPOINT_FICTIF)
    return config


def avertir(config: Config, *, ignorer_endpoint_fictif: bool = False) -> None:
    for message in config.avertissements:
        if ignorer_endpoint_fictif and message == AVERTISSEMENT_ENDPOINT_FICTIF:
            continue
        print(f"avertissement : {message}", file=sys.stderr)
    config.avertissements.clear()
