#!/usr/bin/env python3
"""Validateur JSON Schema strict, bibliothèque standard seulement.

Il couvre le sous-ensemble de JSON Schema 2020-12 utilisé par
schema/finding.schema.json. Il est volontairement strict :

- un mot-clé de schéma inconnu est une erreur de schéma (rien n'est ignoré
  en silence) ;
- un booléen n'est jamais un nombre, et 1 n'est pas égal à true ;
- les motifs ancrés par « $ » refusent un saut de ligne final ;
- NaN et l'infini sont refusés.

Usage en ligne de commande :
    python3 validate.py fichier.json [--def sortie_modele] [--noms nom1,nom2]
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

DOSSIER_SKILL = Path(__file__).resolve().parent.parent
CHEMIN_SCHEMA = DOSSIER_SKILL / "schema" / "finding.schema.json"

ANNOTATIONS = {"$schema", "$id", "$comment", "title", "description", "examples", "default", "$defs"}
MOTS_CLES = ANNOTATIONS | {
    "type", "enum", "const", "pattern", "minimum", "maximum", "minLength", "maxLength",
    "minItems", "maxItems", "uniqueItems", "required", "properties", "additionalProperties",
    "items", "$ref", "allOf", "if", "then", "else",
}
MOTIF_NOM = re.compile(r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?(:[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?)?\Z")


class ErreurSchema(Exception):
    """Le schéma lui-même est invalide ou utilise un mot-clé non pris en charge."""


def charger_schema(chemin: Path = CHEMIN_SCHEMA) -> Dict[str, Any]:
    with open(chemin, encoding="utf-8") as fichier:
        return json.load(fichier)


def schema_avec_noms(schema: Dict[str, Any], noms: Iterable[str]) -> Dict[str, Any]:
    """Copie du schéma dont l'énumération fermée des noms de cible inclut `noms`."""
    copie = copy.deepcopy(schema)
    enum = copie["$defs"]["nom_cible"]["enum"]
    for nom in sorted(set(noms)):
        if MOTIF_NOM.match(nom) and nom not in enum:
            enum.append(nom)
    return copie


def charger_json_strict(texte: str) -> Any:
    """json.loads qui refuse NaN, Infinity et les clés en double."""

    def refuser_constante(valeur: str) -> Any:
        raise ValueError(f"constante JSON non autorisée : {valeur}")

    def sans_doublon(paires: List[Any]) -> Dict[str, Any]:
        resultat: Dict[str, Any] = {}
        for cle, valeur in paires:
            if cle in resultat:
                raise ValueError(f"clé en double : {cle!r}")
            resultat[cle] = valeur
        return resultat

    return json.loads(texte, parse_constant=refuser_constante, object_pairs_hook=sans_doublon)


def _type_json(valeur: Any) -> str:
    if valeur is None:
        return "null"
    if isinstance(valeur, bool):
        return "boolean"
    if isinstance(valeur, int):
        return "integer"
    if isinstance(valeur, float):
        return "number"
    if isinstance(valeur, str):
        return "string"
    if isinstance(valeur, list):
        return "array"
    if isinstance(valeur, dict):
        return "object"
    return "inconnu"


def _correspond_type(valeur: Any, attendu: str) -> bool:
    reel = _type_json(valeur)
    if attendu == "number":
        return reel in ("integer", "number") and (reel == "integer" or math.isfinite(valeur))
    if attendu == "integer":
        return reel == "integer"
    return reel == attendu


def egal_json(a: Any, b: Any) -> bool:
    """Égalité au sens JSON : true n'est pas 1, et l'ordre des clés ne compte pas."""
    ta, tb = _type_json(a), _type_json(b)
    numeriques = ("integer", "number")
    if ta in numeriques and tb in numeriques:
        return a == b
    if ta != tb:
        return False
    if ta == "array":
        return len(a) == len(b) and all(egal_json(x, y) for x, y in zip(a, b))
    if ta == "object":
        return a.keys() == b.keys() and all(egal_json(a[k], b[k]) for k in a)
    return a == b


_CACHE_MOTIFS: Dict[str, "re.Pattern[str]"] = {}


def _motif(motif: str) -> "re.Pattern[str]":
    if motif not in _CACHE_MOTIFS:
        source = motif
        if source.endswith("$") and not source.endswith("\\$"):
            source = source[:-1] + r"\Z"
        _CACHE_MOTIFS[motif] = re.compile(source)
    return _CACHE_MOTIFS[motif]


class Validateur:
    def __init__(self, racine: Dict[str, Any]):
        self.racine = racine

    def _resoudre(self, ref: str) -> Dict[str, Any]:
        if not ref.startswith("#/"):
            raise ErreurSchema(f"seules les références locales sont prises en charge : {ref}")
        noeud: Any = self.racine
        for morceau in ref[2:].split("/"):
            morceau = morceau.replace("~1", "/").replace("~0", "~")
            if not isinstance(noeud, dict) or morceau not in noeud:
                raise ErreurSchema(f"référence introuvable : {ref}")
            noeud = noeud[morceau]
        return noeud

    def erreurs(self, valeur: Any, schema: Optional[Dict[str, Any]] = None, chemin: str = "$") -> List[str]:
        schema = self.racine if schema is None else schema
        if not isinstance(schema, dict):
            raise ErreurSchema(f"{chemin} : un schéma doit être un objet")
        inconnus = set(schema) - MOTS_CLES
        if inconnus:
            raise ErreurSchema(f"{chemin} : mots-clés non pris en charge : {sorted(inconnus)}")
        if ("then" in schema or "else" in schema) and "if" not in schema:
            raise ErreurSchema(f"{chemin} : then/else sans if")

        erreurs: List[str] = []
        if "$ref" in schema:
            erreurs += self.erreurs(valeur, self._resoudre(schema["$ref"]), chemin)
        for sous in schema.get("allOf", []):
            erreurs += self.erreurs(valeur, sous, chemin)
        if "if" in schema:
            if not self.erreurs(valeur, schema["if"], chemin):
                if "then" in schema:
                    erreurs += self.erreurs(valeur, schema["then"], chemin)
            elif "else" in schema:
                erreurs += self.erreurs(valeur, schema["else"], chemin)

        if "type" in schema:
            types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
            if not any(_correspond_type(valeur, t) for t in types):
                return erreurs + [f"{chemin} : type {_type_json(valeur)} au lieu de {'/'.join(types)}"]
        if "const" in schema and not egal_json(valeur, schema["const"]):
            erreurs.append(f"{chemin} : valeur différente de la constante attendue")
        if "enum" in schema and not any(egal_json(valeur, e) for e in schema["enum"]):
            erreurs.append(f"{chemin} : valeur hors de l'énumération")

        if isinstance(valeur, str):
            if "pattern" in schema and not _motif(schema["pattern"]).search(valeur):
                erreurs.append(f"{chemin} : ne respecte pas le motif attendu")
            if "minLength" in schema and len(valeur) < schema["minLength"]:
                erreurs.append(f"{chemin} : trop court")
            if "maxLength" in schema and len(valeur) > schema["maxLength"]:
                erreurs.append(f"{chemin} : trop long")

        if _type_json(valeur) in ("integer", "number") and not isinstance(valeur, bool):
            if isinstance(valeur, float) and not math.isfinite(valeur):
                erreurs.append(f"{chemin} : nombre non fini")
            if "minimum" in schema and valeur < schema["minimum"]:
                erreurs.append(f"{chemin} : inférieur au minimum")
            if "maximum" in schema and valeur > schema["maximum"]:
                erreurs.append(f"{chemin} : supérieur au maximum")

        if isinstance(valeur, list):
            if "minItems" in schema and len(valeur) < schema["minItems"]:
                erreurs.append(f"{chemin} : trop peu d'éléments")
            if "maxItems" in schema and len(valeur) > schema["maxItems"]:
                erreurs.append(f"{chemin} : trop d'éléments")
            if schema.get("uniqueItems"):
                if any(egal_json(a, b) for i, a in enumerate(valeur) for b in valeur[i + 1:]):
                    erreurs.append(f"{chemin} : éléments en double")
            if "items" in schema:
                for i, element in enumerate(valeur):
                    erreurs += self.erreurs(element, schema["items"], f"{chemin}[{i}]")

        if isinstance(valeur, dict):
            for cle in schema.get("required", []):
                if cle not in valeur:
                    erreurs.append(f"{chemin} : propriété requise absente : {cle}")
            proprietes = schema.get("properties", {})
            for cle, sous_valeur in valeur.items():
                if cle in proprietes:
                    erreurs += self.erreurs(sous_valeur, proprietes[cle], f"{chemin}.{cle}")
                elif schema.get("additionalProperties") is False:
                    erreurs.append(f"{chemin} : propriété non autorisée")
                elif isinstance(schema.get("additionalProperties"), dict):
                    erreurs += self.erreurs(sous_valeur, schema["additionalProperties"], f"{chemin}.{cle}")
        return erreurs


def valider(valeur: Any, schema: Dict[str, Any], definition: Optional[str] = None) -> List[str]:
    """Liste des erreurs (vide si valide). `definition` cible une entrée de $defs."""
    validateur = Validateur(schema)
    cible = validateur._resoudre(f"#/$defs/{definition}") if definition else schema
    return validateur.erreurs(valeur, cible)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Valide un JSON contre schema/finding.schema.json.")
    parser.add_argument("fichier", help="fichier JSON à valider (- pour l'entrée standard)")
    parser.add_argument("--def", dest="definition", help="valider contre $defs/<nom>, par ex. sortie_modele")
    parser.add_argument("--noms", default="", help="noms de cible autorisés, séparés par des virgules")
    args = parser.parse_args(argv)
    try:
        texte = sys.stdin.read() if args.fichier == "-" else Path(args.fichier).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        detail = getattr(exc, "strerror", None) or "encodage UTF-8 invalide"
        print(f"fichier illisible : {detail}", file=sys.stderr)
        return 1
    try:
        valeur = charger_json_strict(texte)
    except (ValueError, RecursionError) as exc:
        print(f"JSON invalide : {exc}", file=sys.stderr)
        return 1
    schema = schema_avec_noms(charger_schema(), [n for n in args.noms.split(",") if n])
    erreurs = valider(valeur, schema, args.definition)
    for erreur in erreurs:
        print(erreur, file=sys.stderr)
    if not erreurs:
        print("valide")
    return 1 if erreurs else 0


if __name__ == "__main__":
    sys.exit(main())
