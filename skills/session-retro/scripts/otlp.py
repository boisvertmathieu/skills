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
import math
import os
import re
import secrets
import ssl
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import hote_otlp
from validate import charger_json_strict, valider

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
        # Ne pas réexporter les empreintes non salées des anciennes files.
        if champ != "sha256" and finding["cible"][champ] is not None:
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
    if genre == "doubleValue" and isinstance(valeur, float) and math.isfinite(valeur):
        return valeur
    if genre == "boolValue" and isinstance(valeur, bool):
        return valeur
    if (genre == "arrayValue" and isinstance(valeur, dict) and set(valeur) == {"values"}
            and isinstance(valeur["values"], list)):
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
    attributs = ressource["resource"]["attributes"]
    if not isinstance(attributs, list) or len(attributs) != 2 or any(set(a) != {"key", "value"} for a in attributs):
        raise ValueError("structure des attributs de ressource inattendue")
    attributs_ressource = {a["key"]: _valeur(a) for a in attributs}
    if set(attributs_ressource) != {"service.name", "service.version"}:
        raise ValueError("attributs de ressource inattendus")
    if not MOTIF_SERVICE.match(attributs_ressource["service.name"]):
        raise ValueError("service.name non conforme")
    if not MOTIF_VERSION.match(attributs_ressource["service.version"]):
        raise ValueError("service.version non conforme")
    if len(ressource["scopeLogs"]) != 1 or set(ressource["scopeLogs"][0]) != {"scope", "logRecords"}:
        raise ValueError("structure scopeLogs inattendue")
    portee = ressource["scopeLogs"][0]
    if portee["scope"] != {"name": "session-retro", "version": attributs_ressource["service.version"]}:
        raise ValueError("scope inattendu")

    if not isinstance(portee["logRecords"], list):
        raise ValueError("logRecords doit être une liste")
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
            if nom.startswith("cible.") and nom[6:] in CHAMPS_CIBLE and nom != "cible.sha256":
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
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError):
        return ["charge OTLP non conforme"]
    erreurs = []
    for i, finding in enumerate(findings):
        erreurs += [f"logRecords[{i}] {e}" for e in valider(finding, schema)]
    return erreurs


# --- Envoi HTTP


class _SansRedirection(urllib.request.HTTPRedirectHandler):
    """Ne transférer ni données ni en-têtes vers une autre destination."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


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
    try:
        hote_otlp(url)
        local = url.lower().startswith("http://")
        ca = os.path.expanduser(fichier_ca) if fichier_ca else None
        contexte = None if local else ssl.create_default_context(cafile=ca)
        if contexte is not None and hasattr(ssl, "TLSVersion"):
            contexte.minimum_version = ssl.TLSVersion.TLSv1_2
    except (ValueError, OSError):
        return ResultatEnvoi(False, True, "destination ou autorité de certification OTLP invalide")
    # Une requête HTTP locale ne doit pas transiter par un proxy du poste.
    proxy = urllib.request.ProxyHandler({}) if local else urllib.request.ProxyHandler()
    client = urllib.request.build_opener(proxy, _SansRedirection(), urllib.request.HTTPSHandler(context=contexte))
    en_tetes = {"Content-Type": "application/json", "User-Agent": "session-retro"}
    en_tetes.update(entetes)
    if compression.strip().lower() == "gzip":
        corps = gzip.compress(corps)
        en_tetes["Content-Encoding"] = "gzip"
    dernier = "aucune tentative"
    nb_tentatives = max(1, tentatives)
    prochaine_attente: Optional[float] = None
    for essai in range(nb_tentatives):
        if essai:
            attente(prochaine_attente if prochaine_attente is not None else min(30.0, 2.0 ** (essai - 1)))
            prochaine_attente = None
        requete = urllib.request.Request(url, data=corps, headers=en_tetes, method="POST")
        try:
            with client.open(requete, timeout=delai_s) as reponse:
                # L'acquittement OTLP/HTTP JSON est un HTTP 200 avec un objet (au minimum {}).
                if reponse.status != 200:
                    return ResultatEnvoi(False, False, f"réception incertaine (HTTP {reponse.status})")
                contenu = reponse.read(65537)
                try:
                    if len(contenu) > 65536:
                        raise ValueError
                    # Une passerelle peut renvoyer sa propre enveloppe d'erreur avec HTTP 200.
                    acquittement = charger_json_strict(contenu.decode("utf-8"))
                    if not isinstance(acquittement, dict) or set(acquittement) - {"partialSuccess"}:
                        raise ValueError
                    partiel = acquittement.get("partialSuccess", {})
                    if (not isinstance(partiel, dict) or set(partiel) - {"rejectedLogRecords", "errorMessage"}
                            or not isinstance(partiel.get("errorMessage", ""), str)):
                        raise ValueError
                    nombre = partiel.get("rejectedLogRecords", 0)
                    if not re.fullmatch(r"[0-9]{1,19}", str(nombre)):
                        raise ValueError
                    rejetes = int(nombre)
                except (ValueError, AttributeError, TypeError, RecursionError):
                    return ResultatEnvoi(False, False, "réponse OTLP illisible")
                if rejetes:
                    # OTLP ne donne pas les identifiants refusés. Pas de rejeu automatique.
                    return ResultatEnvoi(False, False, f"succès partiel ({rejetes} rejet(s))", rejetes)
                return ResultatEnvoi(True, False, f"HTTP {reponse.status}")
        except urllib.error.HTTPError as exc:
            dernier = f"HTTP {exc.code}"
            exc.close()
            if exc.code not in CODES_REPRISE:
                # 400/413 : cette charge est refusée et ne passera jamais.
                # Autres 4xx (401, 403, 404, 415…) : configuration à corriger, la file attend.
                return ResultatEnvoi(False, exc.code not in (400, 413), dernier)
            delai = (exc.headers.get("Retry-After") or "").strip() if exc.headers else ""
            if delai and delai.isascii() and delai.isdigit():
                prochaine_attente = min(30.0, float(delai))
        except (urllib.error.URLError, OSError, HTTPException, ValueError) as exc:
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
        horodatage = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        chemin = self.dossier / f"{horodatage}-{cle[:16]}.json"
        if chemin.exists():
            chemin = self.dossier / f"{horodatage}-{cle[:16]}-{secrets.token_hex(4)}.json"
        descripteur, temporaire = tempfile.mkstemp(dir=str(self.dossier), prefix=".file.")
        try:
            with os.fdopen(descripteur, "w", encoding="utf-8") as fichier:
                json.dump({"findings": findings}, fichier, ensure_ascii=False, sort_keys=True)
                fichier.flush()
                os.fsync(fichier.fileno())
            os.replace(temporaire, chemin)
        except BaseException:
            try:
                os.unlink(temporaire)
            except OSError:
                pass
            raise
        return chemin

    def fichiers(self) -> List[Path]:
        if not self.dossier.is_dir():
            return []
        return sorted(p for p in self.dossier.glob("*.json") if not p.name.startswith("."))

    def lire(self, chemin: Path) -> List[Dict[str, Any]]:
        lot = charger_json_strict(chemin.read_text(encoding="utf-8"))
        if (not isinstance(lot, dict) or set(lot) != {"findings"} or not isinstance(lot["findings"], list)
                or not all(isinstance(f, dict) for f in lot["findings"])):
            raise ValueError("lot de findings illisible")
        return lot["findings"]

    def rejeter(self, chemin: Path) -> None:
        self.rejets.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.replace(chemin, self.rejets / chemin.name)

    def purger_expires(self, max_jours: int) -> int:
        """Ne jamais transmettre un lot au-delà de sa durée de conservation."""
        if max_jours < 1:
            raise ValueError("max_jours doit être strictement positif")
        limite = datetime.now(timezone.utc) - timedelta(days=max_jours)
        supprimes = 0
        for chemin in self.fichiers():
            if datetime.fromtimestamp(chemin.stat().st_mtime, tz=timezone.utc) < limite:
                chemin.unlink()
                supprimes += 1
        return supprimes

    def limiter(self, max_fichiers: int) -> int:
        """Limiter uniquement ce qui reste en attente après la tentative d'export."""
        if max_fichiers < 1:
            raise ValueError("max_fichiers doit être strictement positif")
        surplus = self.fichiers()[:-max_fichiers]
        for chemin in surplus:
            chemin.unlink()
        return len(surplus)

    def compter(self) -> Tuple[int, int]:
        fichiers = self.fichiers()
        total = 0
        for chemin in fichiers:
            try:
                total += len(self.lire(chemin))
            except (OSError, ValueError, RecursionError):
                pass
        return len(fichiers), total


def resultat_texte(resultat: Optional[ResultatEnvoi]) -> str:
    return "aucun envoi" if resultat is None else resultat.message
