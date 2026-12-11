"""Export OTLP/HTTP des findings : une LogRecord par finding, encodage JSON.

Chaque finding validé passe d'abord par une file locale (un fichier par
session). La file est vidée vers le collecteur avec des reprises à délai
croissant. Hors ligne, elle attend la prochaine exécution.

Avant tout envoi, verifier_charge() reconstruit les findings à partir de la
charge OTLP et les revalide contre le schéma strict : une charge qui contient
autre chose que des findings valides n'est jamais envoyée.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import ssl
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from validate import valider

PREFIXE = "session_retro."
NOM_EVENEMENT = "session_retro.finding"
SEVERITES = {"info": 9, "faible": 10, "moyenne": 13, "elevee": 17, "critique": 21}
CHAMPS_TEXTE = (
    "version_schema", "id_finding", "id_session", "id_dev", "date_session", "date_analyse",
    "type", "categorie", "severite",
)
CHAMPS_CIBLE = ("type", "nom", "nom_hmac", "origine", "declenchement", "sha256")
MOTIF_SERVICE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}\Z")
MOTIF_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+\Z")
CODES_REPRISE = {408, 429, 500, 502, 503, 504}


def _nanos(date_iso: str) -> str:
    date = datetime.strptime(date_iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return str(int(date.timestamp()) * 1_000_000_000)


def _attribut(cle: str, valeur: Any) -> Dict[str, Any]:
    if isinstance(valeur, bool):
        contenu: Dict[str, Any] = {"boolValue": valeur}
    elif isinstance(valeur, int):
        contenu = {"intValue": str(valeur)}
    elif isinstance(valeur, float):
        contenu = {"doubleValue": valeur}
    elif isinstance(valeur, list):
        contenu = {"arrayValue": {"values": [{"stringValue": v} for v in valeur]}}
    else:
        contenu = {"stringValue": valeur}
    return {"key": cle, "value": contenu}


def enregistrement(finding: Dict[str, Any]) -> Dict[str, Any]:
    attributs = [_attribut("event.name", NOM_EVENEMENT)]
    for champ in CHAMPS_TEXTE:
        attributs.append(_attribut(PREFIXE + champ, finding[champ]))
    for champ in CHAMPS_CIBLE:
        if finding["cible"][champ] is not None:
            attributs.append(_attribut(f"{PREFIXE}cible.{champ}", finding["cible"][champ]))
    attributs.append(_attribut(PREFIXE + "suggestions", list(finding["suggestions"])))
    attributs.append(_attribut(PREFIXE + "confiance", float(finding["confiance"])))
    for compteur, valeur in sorted(finding["compteurs"].items()):
        attributs.append(_attribut(f"{PREFIXE}compteurs.{compteur}", int(valeur)))
    return {
        "timeUnixNano": _nanos(finding["date_session"]),
        "observedTimeUnixNano": _nanos(finding["date_analyse"]),
        "severityNumber": SEVERITES[finding["severite"]],
        "severityText": finding["severite"],
        "body": {"stringValue": NOM_EVENEMENT},
        "attributes": attributs,
    }


def charge_logs(findings: List[Dict[str, Any]], service: str, version: str) -> Dict[str, Any]:
    return {
        "resourceLogs": [{
            "resource": {"attributes": [
                _attribut("service.name", service),
                _attribut("service.version", version),
            ]},
            "scopeLogs": [{
                "scope": {"name": "session-retro", "version": version},
                "logRecords": [enregistrement(f) for f in findings],
            }],
        }]
    }


def _valeur(attribut: Dict[str, Any]) -> Any:
    contenu = attribut.get("value")
    if not isinstance(contenu, dict) or len(contenu) != 1:
        raise ValueError("valeur d'attribut mal formée")
    (genre, valeur), = contenu.items()
    if genre == "stringValue" and isinstance(valeur, str):
        return valeur
    if genre == "intValue" and isinstance(valeur, str) and re.fullmatch(r"[0-9]{1,12}", valeur):
        return int(valeur)
    if genre == "doubleValue" and isinstance(valeur, float):
        return valeur
    if genre == "boolValue" and isinstance(valeur, bool):
        return valeur
    if genre == "arrayValue" and isinstance(valeur, dict) and set(valeur) == {"values"}:
        sortie = []
        for element in valeur["values"]:
            if not (isinstance(element, dict) and set(element) == {"stringValue"} and isinstance(element["stringValue"], str)):
                raise ValueError("élément de tableau mal formé")
            sortie.append(element["stringValue"])
        return sortie
    raise ValueError("type de valeur d'attribut non autorisé")


def findings_depuis_charge(charge: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Reconstruit les findings d'une charge, en refusant toute clé inattendue."""
    if set(charge) != {"resourceLogs"} or len(charge["resourceLogs"]) != 1:
        raise ValueError("structure resourceLogs inattendue")
    ressource = charge["resourceLogs"][0]
    if set(ressource) != {"resource", "scopeLogs"} or set(ressource["resource"]) != {"attributes"}:
        raise ValueError("structure resource inattendue")
    attributs_ressource = {a["key"]: _valeur(a) for a in ressource["resource"]["attributes"]}
    if set(attributs_ressource) != {"service.name", "service.version"}:
        raise ValueError("attributs de ressource inattendus")
    if not MOTIF_SERVICE.match(str(attributs_ressource["service.name"])):
        raise ValueError("service.name non conforme")
    if not MOTIF_VERSION.match(str(attributs_ressource["service.version"])):
        raise ValueError("service.version non conforme")
    if len(ressource["scopeLogs"]) != 1 or set(ressource["scopeLogs"][0]) != {"scope", "logRecords"}:
        raise ValueError("structure scopeLogs inattendue")
    portee = ressource["scopeLogs"][0]
    if portee["scope"] != {"name": "session-retro", "version": attributs_ressource["service.version"]}:
        raise ValueError("scope inattendu")

    findings = []
    cles_enregistrement = {"timeUnixNano", "observedTimeUnixNano", "severityNumber", "severityText", "body", "attributes"}
    for log in portee["logRecords"]:
        if set(log) != cles_enregistrement or log["body"] != {"stringValue": NOM_EVENEMENT}:
            raise ValueError("enregistrement de log inattendu")
        valeurs: Dict[str, Any] = {}
        for attribut in log["attributes"]:
            if set(attribut) != {"key", "value"} or attribut["key"] in valeurs:
                raise ValueError("attribut inattendu ou en double")
            valeurs[attribut["key"]] = _valeur(attribut)
        if valeurs.pop("event.name", None) != NOM_EVENEMENT:
            raise ValueError("event.name absent")
        finding: Dict[str, Any] = {"cible": {c: None for c in CHAMPS_CIBLE}, "compteurs": {}}
        for cle, valeur in valeurs.items():
            if not cle.startswith(PREFIXE):
                raise ValueError("attribut hors espace de noms")
            nom = cle[len(PREFIXE):]
            if nom.startswith("cible.") and nom[6:] in CHAMPS_CIBLE:
                finding["cible"][nom[6:]] = valeur
            elif nom.startswith("compteurs."):
                finding["compteurs"][nom[len("compteurs."):]] = valeur
            elif nom in CHAMPS_TEXTE or nom in ("suggestions", "confiance"):
                finding[nom] = valeur
            else:
                raise ValueError("attribut inconnu")
        if log["severityText"] != finding.get("severite") or log["severityNumber"] != SEVERITES.get(finding.get("severite")):
            raise ValueError("sévérité incohérente")
        if log["timeUnixNano"] != _nanos(finding["date_session"]) or log["observedTimeUnixNano"] != _nanos(finding["date_analyse"]):
            raise ValueError("horodatage incohérent")
        findings.append(finding)
    return findings


def verifier_charge(charge: Dict[str, Any], schema: Dict[str, Any]) -> List[str]:
    """Erreurs bloquantes d'une charge OTLP (liste vide si elle peut partir)."""
    try:
        findings = findings_depuis_charge(charge)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return [f"charge OTLP non conforme : {exc}"]
    erreurs = []
    for i, finding in enumerate(findings):
        erreurs += [f"logRecords[{i}] {e}" for e in valider(finding, schema)]
    return erreurs


# --- Envoi HTTP


class ResultatEnvoi:
    def __init__(self, succes: bool, reprendre: bool, message: str, rejetes: int = 0):
        self.succes, self.reprendre, self.message, self.rejetes = succes, reprendre, message, rejetes


def envoyer(
    url: str,
    corps: bytes,
    entetes: Dict[str, str],
    *,
    delai_s: int = 10,
    tentatives: int = 4,
    fichier_ca: str = "",
    compression: str = "none",
    attente=None,
) -> ResultatEnvoi:
    """POST OTLP/HTTP JSON avec reprises (erreurs réseau, 408, 429, 5xx)."""
    attente = attente or time.sleep
    if not url.lower().startswith(("https://", "http://")):
        return ResultatEnvoi(False, False, "endpoint OTLP invalide")
    contexte = ssl.create_default_context(cafile=fichier_ca or None) if url.lower().startswith("https://") else None
    en_tetes = {"Content-Type": "application/json", "User-Agent": "session-retro"}
    en_tetes.update(entetes)
    if compression == "gzip":
        corps = gzip.compress(corps)
        en_tetes["Content-Encoding"] = "gzip"
    dernier = "aucune tentative"
    for essai in range(max(1, tentatives)):
        if essai:
            attente(min(30.0, 2.0 ** (essai - 1)))
        requete = urllib.request.Request(url, data=corps, headers=en_tetes, method="POST")
        try:
            with urllib.request.urlopen(requete, timeout=delai_s, context=contexte) as reponse:
                contenu = reponse.read(65536)
                rejetes = 0
                try:
                    partiel = json.loads(contenu or b"{}").get("partialSuccess") or {}
                    rejetes = int(partiel.get("rejectedLogRecords") or 0)
                except (ValueError, AttributeError, TypeError):
                    rejetes = 0
                return ResultatEnvoi(True, False, f"HTTP {reponse.status}", rejetes)
        except urllib.error.HTTPError as exc:
            dernier = f"HTTP {exc.code}"
            if exc.code not in CODES_REPRISE:
                # 400/413 : cette charge est refusée et ne passera jamais.
                # Autres 4xx (401, 403, 404, 415…) : configuration à corriger, la file attend.
                return ResultatEnvoi(False, exc.code not in (400, 413), dernier)
            delai = exc.headers.get("Retry-After") if exc.headers else None
            if delai and delai.isdigit():
                attente(min(30.0, float(delai)))
        except (urllib.error.URLError, OSError, ssl.SSLError) as exc:
            dernier = f"réseau : {type(exc).__name__}"
    return ResultatEnvoi(False, True, dernier)


# --- File locale


class File:
    """File d'export : un fichier JSON de findings validés par session analysée."""

    def __init__(self, dossier: Path):
        self.dossier = dossier
        self.rejets = dossier.parent / "rejets"

    def ajouter(self, findings: List[Dict[str, Any]], cle: str) -> Path:
        self.dossier.mkdir(parents=True, exist_ok=True, mode=0o700)
        horodatage = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        chemin = self.dossier / f"{horodatage}-{cle[:16]}.json"
        descripteur, temporaire = tempfile.mkstemp(dir=str(self.dossier), prefix=".file.")
        with os.fdopen(descripteur, "w", encoding="utf-8") as fichier:
            json.dump({"findings": findings}, fichier, ensure_ascii=False, sort_keys=True)
        os.replace(temporaire, chemin)
        return chemin

    def fichiers(self) -> List[Path]:
        if not self.dossier.is_dir():
            return []
        return sorted(p for p in self.dossier.glob("*.json") if not p.name.startswith("."))

    def lire(self, chemin: Path) -> List[Dict[str, Any]]:
        return json.loads(chemin.read_text(encoding="utf-8"))["findings"]

    def rejeter(self, chemin: Path) -> None:
        self.rejets.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.replace(chemin, self.rejets / chemin.name)

    def purger(self, max_fichiers: int, max_jours: int) -> int:
        """Supprime les fichiers trop vieux ou en trop (les plus anciens). Retourne le nombre supprimé."""
        limite = datetime.now(timezone.utc) - timedelta(days=max_jours)
        supprimes = 0
        fichiers = self.fichiers()
        for i, chemin in enumerate(fichiers):
            trop_vieux = datetime.fromtimestamp(chemin.stat().st_mtime, tz=timezone.utc) < limite
            en_trop = i < len(fichiers) - max_fichiers
            if trop_vieux or en_trop:
                chemin.unlink()
                supprimes += 1
        return supprimes

    def compter(self) -> Tuple[int, int]:
        fichiers = self.fichiers()
        total = 0
        for chemin in fichiers:
            try:
                total += len(self.lire(chemin))
            except (OSError, ValueError, KeyError):
                pass
        return len(fichiers), total


def resultat_texte(resultat: Optional[ResultatEnvoi]) -> str:
    return "aucun envoi" if resultat is None else resultat.message
