"""Exporteur OTLP/HTTP /v1/logs : une LogRecord par constat, JSON ou protobuf, avec reprises.

L'encodage protobuf est écrit à la main (bibliothèque standard seulement) pour le message
ExportLogsServiceRequest d'opentelemetry-proto (logs/v1). Le test test_otlp le vérifie avec le
paquet opentelemetry-proto quand il est installé.
"""

from __future__ import annotations

import gzip
import json
import random
import ssl
import struct
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

from . import VERSION
from . import config as conf
from .validation import charger_schema, verifier_charge

NOM_SERVICE = "session-retro"
NOM_EVENEMENT = "session_retro.finding"
PREFIXE = "session_retro."
SEVERITES = {"info": (9, "INFO"), "faible": (10, "INFO2"), "moyenne": (13, "WARN"),
             "elevee": (17, "ERROR"), "critique": (21, "FATAL")}
CODES_A_REPRENDRE = {408, 429, 500, 502, 503, 504}


def _ns(date_iso: str) -> str:
    d = datetime.strptime(date_iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return str(int(d.timestamp()) * 10**9)


def _texte(cle: str, valeur: str) -> dict:
    return {"key": cle, "value": {"stringValue": valeur}}


def _attributs(constat: dict) -> list[dict]:
    a = [
        _texte("event.name", NOM_EVENEMENT),
        _texte(PREFIXE + "version_schema", constat["version_schema"]),
        _texte(PREFIXE + "id_finding", constat["id_finding"]),
        _texte(PREFIXE + "session.id", constat["session"]),
        _texte(PREFIXE + "dev.id", constat["dev"]),
        _texte(PREFIXE + "equipe", constat["equipe"]),
        _texte(PREFIXE + "session.debut", constat["debut_session"]),
        _texte(PREFIXE + "session.fin", constat["fin_session"]),
        _texte(PREFIXE + "date_analyse", constat["date_analyse"]),
        _texte(PREFIXE + "version_skill", constat["version_skill"]),
        _texte(PREFIXE + "cible.type", constat["cible"]["type"]),
        _texte(PREFIXE + "cible.nom", constat["cible"]["nom"]),
        _texte(PREFIXE + "cible.sha_statut", constat["cible"]["sha_statut"]),
        _texte(PREFIXE + "cible.origine", constat["cible"]["origine"]),
        _texte(PREFIXE + "cible.declencheur", constat["cible"]["declencheur"]),
        _texte(PREFIXE + "type", constat["type"]),
        _texte(PREFIXE + "categorie", constat["categorie"]),
        _texte(PREFIXE + "severite", constat["severite"]),
        {"key": PREFIXE + "confiance", "value": {"doubleValue": float(constat["confiance"])}},
        {"key": PREFIXE + "suggestions",
         "value": {"arrayValue": {"values": [{"stringValue": s} for s in constat["suggestions"]]}}},
        {"key": PREFIXE + "indices",
         "value": {"arrayValue": {"values": [{"stringValue": s} for s in constat["indices"]]}}},
    ]
    if constat["version_copilot"]:
        a.append(_texte(PREFIXE + "version_copilot", constat["version_copilot"]))
    if constat["cible"]["sha256"]:
        a.append(_texte(PREFIXE + "cible.sha256", constat["cible"]["sha256"]))
    for cle in sorted(constat["compteurs"]):
        a.append({"key": f"{PREFIXE}compteurs.{cle}", "value": {"intValue": str(int(constat["compteurs"][cle]))}})
    return a


def construire_charge(constats: list[dict]) -> dict:
    enregistrements = []
    for c in constats:
        numero, texte = SEVERITES[c["severite"]]
        enregistrements.append({
            "timeUnixNano": _ns(c["fin_session"]),
            "observedTimeUnixNano": _ns(c["date_analyse"]),
            "severityNumber": numero,
            "severityText": texte,
            "body": {"stringValue": NOM_EVENEMENT},
            "attributes": _attributs(c),
        })
    return {"resourceLogs": [{
        "resource": {"attributes": [_texte("service.name", NOM_SERVICE), _texte("service.version", VERSION)]},
        "scopeLogs": [{"scope": {"name": NOM_SERVICE, "version": VERSION}, "logRecords": enregistrements}],
    }]}


def vocabulaire(cfg: dict) -> set[str]:
    """Valeurs textuelles permises dans la charge : énumérations du schéma, clés d'attributs,
    équipes et noms du catalogue configurés."""
    vocab = {NOM_SERVICE, NOM_EVENEMENT, "event.name", "service.name", "service.version"}
    vocab |= {t for _, t in SEVERITES.values()}
    schema = charger_schema("finding.schema.json")
    for definition in schema["$defs"].values():
        vocab |= {v for v in definition.get("enum", []) if isinstance(v, str)}
    for cle in ("version_schema", "id_finding", "session.id", "dev.id", "equipe", "session.debut", "session.fin",
                "date_analyse", "version_skill", "version_copilot", "cible.type", "cible.nom", "cible.sha256",
                "cible.sha_statut", "cible.origine", "cible.declencheur", "type", "categorie", "severite",
                "confiance", "suggestions", "indices"):
        vocab.add(PREFIXE + cle)
    vocab |= {f"{PREFIXE}compteurs.{k}" for k in schema["$defs"]["compteurs"]["properties"]}
    vocab |= set(cfg["equipes"]) | conf.noms_permis(cfg)
    return vocab


def preparer(constats: list[dict], cfg: dict) -> tuple[dict, bytes, str]:
    """Charge OTLP vérifiée par le garde-fou anti-fuite, puis encodée."""
    charge = construire_charge(constats)
    verifier_charge(charge, vocabulaire(cfg))
    if cfg["otlp"]["encodage"] == "protobuf":
        return charge, encoder_protobuf(charge), "application/x-protobuf"
    return charge, json.dumps(charge, separators=(",", ":"), ensure_ascii=True).encode("ascii"), "application/json"


# --------------------------------------------------------------------------- #
# Encodage protobuf minimal (opentelemetry/proto/collector/logs/v1)              #
# --------------------------------------------------------------------------- #

def _varint(n: int) -> bytes:
    n &= 0xFFFFFFFFFFFFFFFF
    sortie = bytearray()
    while True:
        octet = n & 0x7F
        n >>= 7
        if n:
            sortie.append(octet | 0x80)
        else:
            sortie.append(octet)
            return bytes(sortie)


def _cle(champ: int, type_fil: int) -> bytes:
    return _varint((champ << 3) | type_fil)


def _delimite(champ: int, donnees: bytes) -> bytes:
    return _cle(champ, 2) + _varint(len(donnees)) + donnees


def _chaine(champ: int, s: str) -> bytes:
    return _delimite(champ, s.encode("utf-8"))


def _any(v: dict) -> bytes:
    if "stringValue" in v:
        return _chaine(1, v["stringValue"])
    if "boolValue" in v:
        return _cle(2, 0) + _varint(1 if v["boolValue"] else 0)
    if "intValue" in v:
        return _cle(3, 0) + _varint(int(v["intValue"]))
    if "doubleValue" in v:
        return _cle(4, 1) + struct.pack("<d", float(v["doubleValue"]))
    if "arrayValue" in v:
        return _delimite(5, b"".join(_delimite(1, _any(x)) for x in v["arrayValue"].get("values", [])))
    raise ValueError("AnyValue non pris en charge")


def _kv(a: dict) -> bytes:
    return _chaine(1, a["key"]) + _delimite(2, _any(a["value"]))


def _enregistrement(r: dict) -> bytes:
    sortie = _cle(1, 1) + struct.pack("<Q", int(r["timeUnixNano"]))
    sortie += _cle(2, 0) + _varint(r["severityNumber"])
    sortie += _chaine(3, r["severityText"])
    sortie += _delimite(5, _any(r["body"]))
    sortie += b"".join(_delimite(6, _kv(a)) for a in r["attributes"])
    sortie += _cle(11, 1) + struct.pack("<Q", int(r["observedTimeUnixNano"]))
    return sortie


def encoder_protobuf(charge: dict) -> bytes:
    sortie = b""
    for rl in charge["resourceLogs"]:
        ressource = b"".join(_delimite(1, _kv(a)) for a in rl["resource"]["attributes"])
        corps = _delimite(1, ressource)
        for sl in rl["scopeLogs"]:
            portee = _chaine(1, sl["scope"]["name"]) + _chaine(2, sl["scope"]["version"])
            logs = _delimite(1, portee) + b"".join(_delimite(2, _enregistrement(r)) for r in sl["logRecords"])
            corps += _delimite(2, logs)
        sortie += _delimite(1, corps)
    return sortie


# --------------------------------------------------------------------------- #
# Envoi                                                                        #
# --------------------------------------------------------------------------- #

@dataclass
class ResultatEnvoi:
    statut: str  # ok | rejete | auth | echec
    code_http: int | None = None
    rejetes: int = 0


def envoyer(corps: bytes, type_contenu: str, cfg: dict, jeton: str | None, *, dormir=time.sleep,
            ouvrir=None) -> ResultatEnvoi:
    o = cfg["otlp"]
    entetes = {"Content-Type": type_contenu, "User-Agent": f"session-retro/{VERSION}"}
    if o.get("gzip"):
        corps = gzip.compress(corps)
        entetes["Content-Encoding"] = "gzip"
    if jeton and o.get("entete_auth"):
        entetes[o["entete_auth"]] = f"{o.get('prefixe_auth') or ''}{jeton}"
    contexte = ssl.create_default_context(cafile=o.get("ca_bundle") or None)
    ouvrir = ouvrir or (lambda req, delai: urllib.request.urlopen(req, timeout=delai, context=contexte))
    tentatives = max(1, int(o.get("tentatives", 4)))
    code = None
    for essai in range(tentatives):
        attente = None
        try:
            req = urllib.request.Request(o["endpoint"], data=corps, headers=entetes, method="POST")
            with ouvrir(req, o.get("delai_s", 15)) as rep:
                code = rep.status
                reponse = rep.read(65536)
            return ResultatEnvoi("ok", code, _rejetes(reponse, type_contenu))
        except urllib.error.HTTPError as e:
            code = e.code
            if code in (401, 403):
                return ResultatEnvoi("auth", code)
            if code not in CODES_A_REPRENDRE:
                return ResultatEnvoi("rejete", code)
            attente = _retry_after(e.headers.get("Retry-After") if e.headers else None)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            code = None
        if essai + 1 < tentatives:
            dormir(attente if attente is not None else min(60.0, 2 ** essai + random.uniform(0, 1)))
    return ResultatEnvoi("echec", code)


def _retry_after(valeur: str | None) -> float | None:
    try:
        return min(60.0, max(0.0, float(valeur))) if valeur else None
    except ValueError:
        return None


def _rejetes(reponse: bytes, type_contenu: str) -> int:
    if type_contenu != "application/json" or not reponse:
        return 0
    try:
        partiel = json.loads(reponse.decode("utf-8")).get("partialSuccess") or {}
        return int(partiel.get("rejectedLogRecords") or 0)
    except (ValueError, AttributeError, TypeError):
        return 0
