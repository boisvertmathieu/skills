"""Score hors ligne d'un corpus JSONL annoté, sans charger de session ni appeler le modèle.

Une ligne par session avec les « attendus » et les « obtenus » de la classification.
En cas de rejet ou de report, remplacer « obtenus » par « statut » égal à
« rejetee » ou « reportee ». Les références sont locales à la ligne.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from validate import charger_json_strict, charger_schema, valider  # noqa: E402


def cles(constats, schema):
    if not isinstance(constats, list):
        raise ValueError
    resultat = set()
    for constat in constats:
        cle = tuple(constat[k] for k in ("cible", "type", "categorie"))
        if valider(cle[0], schema, "finding_modele/properties/cible") or valider(cle[2], schema, "categorie"):
            raise ValueError
        types = "type_positif" if cle[2] == "bon_coup" else "type_negatif"
        if valider(cle[1], schema, types) or cle in resultat:
            raise ValueError
        resultat.add(cle)
    return resultat


def mesures(comptes):
    vp, fp, fn = (comptes[k] for k in ("vp", "fp", "fn"))
    return {"vrais_positifs": vp, "faux_positifs": fp, "faux_negatifs": fn,
            "precision": vp / (vp + fp) if vp + fp else None,
            "rappel": vp / (vp + fn) if vp + fn else None}


def evaluer(lignes: Iterable[str]):
    schema = charger_schema()
    sessions = {"analysees": 0, "rejetees": 0, "reportees": 0}
    total = Counter()
    par_type = defaultdict(Counter)
    manques = Counter()
    sans_annotations = 0
    for numero, ligne in enumerate(lignes, 1):
        if not ligne.strip():
            continue
        try:
            cas = charger_json_strict(ligne)
            statut = cas.get("statut", "analysee")
            if statut in ("rejetee", "reportee"):
                if "obtenus" in cas and cas["obtenus"] != []:
                    raise ValueError
                if "attendus" in cas:
                    manques.update(t for _, t, _ in cles(cas["attendus"], schema))
                else:
                    sans_annotations += 1
                sessions[statut + "s"] += 1
                continue
            if statut != "analysee":
                raise ValueError
            attendus = cles(cas["attendus"], schema)
            obtenus = cles(cas["obtenus"], schema)
        except (ValueError, KeyError, AttributeError, TypeError, RecursionError):
            raise ValueError(f"cas invalide à la ligne {numero}") from None
        sessions["analysees"] += 1
        for genre, ensemble in (("vp", attendus & obtenus), ("fp", obtenus - attendus), ("fn", attendus - obtenus)):
            total[genre] += len(ensemble)
            for _, type_, _ in ensemble:
                par_type[type_][genre] += 1
    nombre = sum(sessions.values())
    complet = None
    if not sans_annotations:
        # Sans réponse exploitable, chaque constat attendu est manqué.
        complet = {"global": mesures(total + Counter(fn=sum(manques.values()))),
                   "par_type": {t: mesures(par_type.get(t, Counter()) + Counter(fn=manques[t]))
                                for t in sorted(set(par_type) | set(manques))}}
    return {"sessions": sessions, "taux_classification": sessions["analysees"] / nombre if nombre else None,
            "sans_annotations": sans_annotations, "corpus_complet": complet, "global": mesures(total),
            "par_type": {t: mesures(c) for t, c in sorted(par_type.items())}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    args = parser.parse_args()
    try:
        with args.corpus.open(encoding="utf-8-sig") as fichier:
            print(json.dumps(evaluer(fichier), indent=2))
    except ValueError as exc:
        parser.error(str(exc))
