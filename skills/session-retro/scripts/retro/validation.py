"""Validation stricte : analyse JSON, sous-ensemble de JSON Schema, garde-fou anti-fuite.

Le validateur refuse un schéma qui utilise un mot-clé qu'il ne sait pas vérifier : aucune
règle ne peut être ignorée en silence. Les motifs ancrés (^…$) sont vérifiés avec
`re.fullmatch`, donc un saut de ligne final ne passe pas.
"""

from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path

DOSSIER_SCHEMAS = Path(__file__).resolve().parents[2] / "schema"

_MOTS_CLES = {
    "$schema", "$id", "$ref", "$defs", "$comment", "title", "description", "examples",
    "type", "enum", "const", "properties", "required", "additionalProperties", "propertyNames",
    "items", "minItems", "maxItems", "uniqueItems", "minimum", "maximum", "minLength", "maxLength",
    "pattern", "maxProperties",
}
_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


class ErreurValidation(ValueError):
    """Erreur de validation. Le message ne reprend jamais la valeur fautive, seulement son chemin."""


def charger_json_strict(texte: str, taille_max: int = 200_000):
    """json.loads sans NaN/Infinity, sans clé en double, de taille bornée."""
    if len(texte) > taille_max:
        raise ErreurValidation("json: taille maximale dépassée")

    def paires(liste):
        sortie = {}
        for cle, valeur in liste:
            if cle in sortie:
                raise ErreurValidation("json: clé en double")
            sortie[cle] = valeur
        return sortie

    def constante(_):
        raise ErreurValidation("json: NaN ou Infinity interdits")

    try:
        return json.loads(texte, object_pairs_hook=paires, parse_constant=constante)
    except ErreurValidation:
        raise
    except ValueError as e:
        raise ErreurValidation("json: document invalide") from e


@lru_cache(maxsize=None)
def charger_schema(nom: str) -> dict:
    schema = json.loads((DOSSIER_SCHEMAS / nom).read_text(encoding="utf-8"))
    _verifier_mots_cles(schema, "#")
    return schema


def _verifier_mots_cles(noeud, chemin: str) -> None:
    if isinstance(noeud, dict):
        inconnus = set(noeud) - _MOTS_CLES
        if inconnus:
            raise ValueError(f"schéma {chemin}: mot-clé non pris en charge {sorted(inconnus)}")
        for cle, valeur in noeud.items():
            if cle in ("properties", "$defs"):
                for k, v in valeur.items():
                    _verifier_mots_cles(v, f"{chemin}/{cle}/{k}")
            elif cle in ("items", "additionalProperties", "propertyNames") and isinstance(valeur, dict):
                _verifier_mots_cles(valeur, f"{chemin}/{cle}")


def valider(instance, schema: dict, racine: dict | None = None, chemin: str = "$") -> None:
    racine = racine or schema
    if "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/$defs/"):
            raise ValueError(f"référence non prise en charge: {ref}")
        valider(instance, racine["$defs"][ref.split("/")[-1]], racine, chemin)
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_TYPES[t](instance) for t in types):
            raise ErreurValidation(f"{chemin}: type attendu {'|'.join(types)}")
    if "const" in schema and (instance != schema["const"] or type(instance) is not type(schema["const"])):
        raise ErreurValidation(f"{chemin}: valeur constante attendue")
    if "enum" in schema and not any(instance == e and type(instance) is type(e) for e in schema["enum"]):
        raise ErreurValidation(f"{chemin}: valeur hors énumération")
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            raise ErreurValidation(f"{chemin}: chaîne trop courte")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            raise ErreurValidation(f"{chemin}: chaîne trop longue")
        if "pattern" in schema and not _motif(schema["pattern"])(instance):
            raise ErreurValidation(f"{chemin}: format invalide")
    if _TYPES["number"](instance):
        if "minimum" in schema and instance < schema["minimum"]:
            raise ErreurValidation(f"{chemin}: inférieur au minimum")
        if "maximum" in schema and instance > schema["maximum"]:
            raise ErreurValidation(f"{chemin}: supérieur au maximum")
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            raise ErreurValidation(f"{chemin}: trop peu d'éléments")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            raise ErreurValidation(f"{chemin}: trop d'éléments")
        if schema.get("uniqueItems"):
            vus = [json.dumps(x, sort_keys=True) for x in instance]
            if len(set(vus)) != len(vus):
                raise ErreurValidation(f"{chemin}: éléments en double")
        if isinstance(schema.get("items"), dict):
            for i, x in enumerate(instance):
                valider(x, schema["items"], racine, f"{chemin}[{i}]")
    if isinstance(instance, dict):
        if "maxProperties" in schema and len(instance) > schema["maxProperties"]:
            raise ErreurValidation(f"{chemin}: trop de propriétés")
        for cle in schema.get("required", []):
            if cle not in instance:
                raise ErreurValidation(f"{chemin}: propriété requise manquante « {cle} »")
        proprietes = schema.get("properties", {})
        for cle, valeur in instance.items():
            sous = f"{chemin}.{cle}" if re.fullmatch(r"[a-z0-9_]{1,40}", cle) else f"{chemin}.<clé>"
            if "propertyNames" in schema:
                valider(cle, schema["propertyNames"], racine, f"{chemin}.<nom de propriété>")
            if cle in proprietes:
                valider(valeur, proprietes[cle], racine, sous)
            else:
                extra = schema.get("additionalProperties", True)
                if extra is False:
                    raise ErreurValidation(f"{sous if sous.endswith('<clé>') else chemin}: propriété non permise")
                if isinstance(extra, dict):
                    valider(valeur, extra, racine, sous)


@lru_cache(maxsize=None)
def _motif(motif: str):
    if motif.startswith("^") and motif.endswith("$") and not motif.endswith("\\$"):
        rx = re.compile(motif[1:-1])
        return lambda s: rx.fullmatch(s) is not None
    rx = re.compile(motif)
    return lambda s: rx.search(s) is not None


def valider_def(instance, nom_schema: str, definition: str | None = None) -> None:
    schema = charger_schema(nom_schema)
    cible = schema["$defs"][definition] if definition else schema
    valider(instance, cible, schema)


def valeurs_enum(nom_schema: str, definition: str) -> list[str]:
    return list(charger_schema(nom_schema)["$defs"][definition]["enum"])


# --------------------------------------------------------------------------- #
# Garde-fou anti-fuite sur la charge OTLP                                       #
# --------------------------------------------------------------------------- #

# Toute chaîne de la charge doit être : un pseudonyme ou une empreinte hexadécimale, une date
# UTC, un numéro de version, un nombre décimal (entiers 64 bits du JSON OTLP), ou une valeur
# du vocabulaire fermé (énumérations des schémas, clés d'attributs, noms du catalogue).
_HEX = re.compile(r"[0-9a-f]{32}|[0-9a-f]{64}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}(\.[0-9]{1,6})?")
_NOMBRE = re.compile(r"-?[0-9]{1,20}")
_JETON = re.compile(r"[a-z][a-z0-9_.:-]{0,63}|[A-Z][A-Z0-9_]{1,47}")
CLES_OTLP_JSON = frozenset({
    "resourceLogs", "resource", "attributes", "key", "value", "stringValue", "boolValue", "intValue",
    "doubleValue", "arrayValue", "values", "scopeLogs", "scope", "name", "version", "logRecords",
    "timeUnixNano", "observedTimeUnixNano", "severityNumber", "severityText", "body", "eventName",
})


def chaine_sure(s: str, vocabulaire: set[str]) -> bool:
    if _HEX.fullmatch(s) or _DATE.fullmatch(s) or _VERSION.fullmatch(s) or _NOMBRE.fullmatch(s):
        return True
    return bool(_JETON.fullmatch(s)) and s in vocabulaire


def verifier_charge(charge, vocabulaire: set[str]) -> None:
    """Vérifie une charge OTLP (forme JSON) : clés OTLP connues seulement, et chaque chaîne est
    un pseudonyme, une empreinte, une date, une version, un nombre ou une valeur du vocabulaire."""

    def parcourir(noeud, chemin: str):
        if isinstance(noeud, dict):
            for cle, valeur in noeud.items():
                if cle not in CLES_OTLP_JSON:
                    raise ErreurValidation(f"anti-fuite: clé inattendue sous {chemin}")
                parcourir(valeur, f"{chemin}.{cle}")
        elif isinstance(noeud, list):
            for i, valeur in enumerate(noeud):
                parcourir(valeur, f"{chemin}[{i}]")
        elif isinstance(noeud, str):
            if not chaine_sure(noeud, vocabulaire):
                raise ErreurValidation(f"anti-fuite: chaîne non permise sous {chemin}")
        elif isinstance(noeud, float) and not math.isfinite(noeud):
            raise ErreurValidation(f"anti-fuite: nombre non fini sous {chemin}")
        elif noeud is not None and not isinstance(noeud, (bool, int, float)):
            raise ErreurValidation(f"anti-fuite: type inattendu sous {chemin}")

    parcourir(charge, "$")
