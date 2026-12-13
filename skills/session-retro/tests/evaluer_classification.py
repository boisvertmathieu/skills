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


def constats_fermes(constats, schema):
    """Projette les seules clés évaluées. Une annotation peut omettre les actions."""
    if not isinstance(constats, list):
        raise ValueError
    resultat = {}
    for constat in constats:
        cle = tuple(constat[k] for k in ("cible", "type", "categorie"))
        if valider(cle[0], schema, "finding_modele/properties/cible") or valider(cle[2], schema, "categorie"):
            raise ValueError
        types = "type_positif" if cle[2] == "bon_coup" else "type_negatif"
        if valider(cle[1], schema, types) or cle in resultat:
            raise ValueError
        ferme = dict(zip(("cible", "type", "categorie"), cle))
        if "suggestions" in constat:
            codes = constat["suggestions"]
            genre = "code_positif" if cle[2] == "bon_coup" else "code_correctif"
            if (valider(codes, schema, "suggestions") or any(valider(c, schema, genre) for c in codes)
                    or (not codes and cle[2] != "bon_coup") or ("AUCUNE_ACTION" in codes and len(codes) != 1)):
                raise ValueError
            ferme["suggestions"] = codes
        resultat[cle] = ferme
    return resultat


def actions(constats):
    return {(*cle, code) for cle, constat in constats.items() for code in constat.get("suggestions", [])}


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
    scores_actions = Counter()
    sessions_actions = sans_constat = abstentions = 0
    for numero, ligne in enumerate(lignes, 1):
        if not ligne.strip():
            continue
        try:
            cas = charger_json_strict(ligne)
            statut = cas.get("statut", "analysee")
            prevus = constats_fermes(cas.get("attendus", []), schema)
            produits = constats_fermes(cas.get("obtenus", []), schema)
            if "attendus" in cas and all("suggestions" in f for f in prevus.values()):
                sessions_actions += 1
                a, b = actions(prevus), actions(produits)
                scores_actions.update(vp=len(a & b), fp=len(b - a), fn=len(a - b))
            if statut in ("rejetee", "reportee"):
                if "obtenus" in cas and cas["obtenus"] != []:
                    raise ValueError
                if "attendus" in cas:
                    manques.update(t for _, t, _ in prevus)
                else:
                    sans_annotations += 1
                sessions[statut + "s"] += 1
                continue
            if statut != "analysee" or "attendus" not in cas or "obtenus" not in cas:
                raise ValueError
            attendus, obtenus = set(prevus), set(produits)
            if not attendus:
                sans_constat += 1
                abstentions += int(not obtenus)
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
            "actions": {"sessions_annotees": sessions_actions, **mesures(scores_actions)},
            "abstentions": {"attendues_sur_sessions_analysees": sans_constat, "correctes": abstentions},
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
