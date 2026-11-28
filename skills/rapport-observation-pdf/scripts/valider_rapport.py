#!/usr/bin/env python3
"""Valide la source JSON d'un rapport d'observation (skill rapport-observation-pdf).

Usage :
  python3 valider_rapport.py <rapport.json> [--schema <schema-rapport.json>] [--strict]
  python3 valider_rapport.py <rapport.json> --masquer <rapport-masque.json>

Vérifie :
  1. la conformité au schéma JSON (sous-ensemble implémenté sans dépendance externe) ;
  2. l'unicité des identifiants (sources, constats, recommandations, sections) ;
  3. le plan : sections connues, sans doublon, avec du contenu ;
  4. les références croisées (sources, constats, images) ;
  5. la cohérence (dates ISO 8601, fenêtre de temps, rapport final validé par un humain,
     sections attendues selon le type de rapport) ;
  6. la présence de données sensibles (secrets, cartes, NAS, courriels, téléphones).

--masquer écrit une copie où les données sensibles détectées sont remplacées par un
jeton explicite ([COURRIEL], [CARTE], [JETON]…), puis valide cette copie.

Code de sortie : 0 si aucune erreur (avertissements permis, sauf avec --strict), 1 sinon.
Bibliothèque standard uniquement.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from datetime import datetime
from pathlib import Path

SCHEMA_DEFAUT = Path(__file__).resolve().parent.parent / "references" / "schema-rapport.json"

# Sections standard qui peuvent figurer dans le plan (le résumé est toujours en tête).
SECTIONS_STANDARD = ["impact", "conceptsCles", "portee", "chronologie", "constats",
                     "causeRacine", "recommandations", "limites", "questionsOuvertes"]

# Plan par défaut selon le type de rapport. Les sections personnalisées sont insérées
# après « constats » ; les sections sans contenu sont ignorées.
PLANS_PAR_DEFAUT = {
    "incident": ["impact", "conceptsCles", "portee", "chronologie", "constats", "causeRacine",
                 "recommandations", "limites", "questionsOuvertes"],
    "investigation": ["conceptsCles", "portee", "impact", "constats", "causeRacine", "chronologie",
                      "recommandations", "limites", "questionsOuvertes"],
    "performance": ["impact", "conceptsCles", "portee", "constats", "causeRacine", "chronologie",
                    "recommandations", "limites", "questionsOuvertes"],
    "bilan-sante": ["impact", "portee", "constats", "recommandations", "conceptsCles",
                    "limites", "questionsOuvertes", "chronologie", "causeRacine"],
    "capacite": ["impact", "conceptsCles", "portee", "constats", "recommandations",
                 "limites", "questionsOuvertes", "chronologie", "causeRacine"],
    "validation-changement": ["impact", "portee", "chronologie", "constats", "recommandations",
                              "conceptsCles", "limites", "questionsOuvertes", "causeRacine"],
}

# Sections attendues (avertissement si absentes) selon le type de rapport.
SECTIONS_ATTENDUES = {
    "incident": ["impact", "chronologie", "causeRacine", "recommandations"],
    "investigation": ["causeRacine", "recommandations"],
    "performance": ["impact", "causeRacine", "recommandations"],
    "bilan-sante": ["impact"],
    "capacite": ["impact", "recommandations"],
    "validation-changement": ["chronologie"],
}

# --------------------------------------------------------------------------- #
# Mini validateur de schéma JSON (sous-ensemble utilisé par schema-rapport.json)
# --------------------------------------------------------------------------- #
TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


def _resoudre(schema: dict, racine: dict) -> dict:
    ref = schema.get("$ref")
    if not ref:
        return schema
    if not ref.startswith("#/"):
        raise ValueError(f"$ref non prise en charge : {ref}")
    noeud = racine
    for partie in ref[2:].split("/"):
        noeud = noeud[partie]
    return noeud


def valider_schema(valeur, schema: dict, racine: dict, chemin: str, erreurs: list[str]) -> None:
    schema = _resoudre(schema, racine)

    if "const" in schema and valeur != schema["const"]:
        erreurs.append(f"{chemin} : doit valoir {schema['const']!r}")
        return
    if "enum" in schema and valeur not in schema["enum"]:
        erreurs.append(f"{chemin} : {valeur!r} n'est pas parmi {schema['enum']}")
        return
    attendu = schema.get("type")
    if attendu:
        types = attendu if isinstance(attendu, list) else [attendu]
        if not any(TYPES[t](valeur) for t in types):
            erreurs.append(f"{chemin} : type attendu {attendu}, reçu {type(valeur).__name__}")
            return

    if isinstance(valeur, str):
        if "maxLength" in schema and len(valeur) > schema["maxLength"]:
            erreurs.append(f"{chemin} : {len(valeur)} caractères (max. {schema['maxLength']})")
        if "pattern" in schema and not re.search(schema["pattern"], valeur):
            erreurs.append(f"{chemin} : {valeur!r} ne respecte pas le format {schema['pattern']}")

    if isinstance(valeur, dict):
        for cle in schema.get("required", []):
            if cle not in valeur:
                erreurs.append(f"{chemin} : champ requis manquant « {cle} »")
        proprietes = schema.get("properties", {})
        for cle, sous in valeur.items():
            if cle in proprietes:
                valider_schema(sous, proprietes[cle], racine, f"{chemin}.{cle}", erreurs)
            elif schema.get("additionalProperties") is False:
                erreurs.append(f"{chemin} : champ non permis « {cle} »")

    if isinstance(valeur, list):
        if "minItems" in schema and len(valeur) < schema["minItems"]:
            erreurs.append(f"{chemin} : au moins {schema['minItems']} élément(s) requis")
        if "maxItems" in schema and len(valeur) > schema["maxItems"]:
            erreurs.append(f"{chemin} : au plus {schema['maxItems']} élément(s) permis")
        prefixe = schema.get("prefixItems", [])
        for i, element in enumerate(valeur):
            if i < len(prefixe):
                valider_schema(element, prefixe[i], racine, f"{chemin}[{i}]", erreurs)
            elif "items" in schema:
                valider_schema(element, schema["items"], racine, f"{chemin}[{i}]", erreurs)


# --------------------------------------------------------------------------- #
# Données sensibles                                                           #
# --------------------------------------------------------------------------- #
def _luhn(chiffres: str) -> bool:
    total, parite = 0, len(chiffres) % 2
    for i, c in enumerate(chiffres):
        d = int(c)
        if i % 2 == parite:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _est_carte(m: re.Match) -> bool:
    chiffres = re.sub(r"\D", "", m.group(0))
    return 13 <= len(chiffres) <= 19 and chiffres[0] in "3456" and _luhn(chiffres)


def _est_nas(m: re.Match) -> bool:
    chiffres = re.sub(r"\D", "", m.group(0))
    return chiffres[0] not in "08" and _luhn(chiffres)


# (nom, niveau, expression, remplacement, vérification facultative)
MOTIFS_SENSIBLES = [
    ("clé privée", "erreur",
     re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
     "[CLÉ PRIVÉE]", None),
    ("JWT", "erreur",
     re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[JETON]", None),
    ("jeton Bearer/Basic", "erreur",
     re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 [JETON]", None),
    ("clé d'accès AWS", "erreur", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), "[CLÉ AWS]", None),
    ("identifiants dans une URL", "erreur",
     re.compile(r"\b([a-z][a-z0-9+.-]*://)[^\s:/@]+:[^\s@/]+@"), r"\1[IDENTIFIANTS]@", None),
    ("secret clé=valeur", "erreur",
     re.compile(r"(?i)\b(password|passwd|pwd|mot[_ -]?de[_ -]?passe|secret|client[_-]?secret|api[_-]?key|apikey|"
                r"access[_-]?token|refresh[_-]?token|token|jeton)\b(\"?\s*[:=]\s*[\"']?)(?!\[)([^\s\"',;&]{4,})"),
     r"\1\2[SECRET]", None),
    ("numéro de carte", "erreur", re.compile(r"\b\d(?:[ -]?\d){12,18}\b"), "[CARTE]", _est_carte),
    ("NAS", "erreur", re.compile(r"\b\d{3}[ -]\d{3}[ -]\d{3}\b"), "[NAS]", _est_nas),
    ("courriel", "erreur",
     re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[COURRIEL]", None),
    ("téléphone", "avertissement",
     re.compile(r"(?<![\d.])(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?![\d.])"), "[TÉLÉPHONE]", None),
]

# Champs où un courriel est légitime (auteur, validateur, responsable d'une action).
COURRIEL_PERMIS = re.compile(r"^\$\.(rapport\.(auteur|valideePar)\.[^.]+|recommandations\[\d+\]\.responsable)$")
NUMERIQUES = ("numéro de carte", "NAS", "téléphone")


def _dans_url(texte: str, pos: int) -> bool:
    debut = texte.rfind(" ", 0, pos) + 1
    return "://" in texte[debut:pos]


def _ignorer(nom: str, chemin: str, m: re.Match, verif) -> bool:
    if nom == "courriel" and COURRIEL_PERMIS.match(chemin):
        return True
    if verif and not verif(m):
        return True
    return nom in NUMERIQUES and _dans_url(m.string, m.start())


def parcourir_textes(noeud, chemin="$"):
    if isinstance(noeud, dict):
        for k, v in noeud.items():
            yield from parcourir_textes(v, f"{chemin}.{k}")
    elif isinstance(noeud, list):
        for i, v in enumerate(noeud):
            yield from parcourir_textes(v, f"{chemin}[{i}]")
    elif isinstance(noeud, str):
        yield chemin, noeud


def detecter_sensibles(donnees) -> list[tuple[str, str, str]]:
    resultats = []
    for chemin, texte in parcourir_textes(donnees):
        for nom, niveau, expr, _rempl, verif in MOTIFS_SENSIBLES:
            for m in expr.finditer(texte):
                if _ignorer(nom, chemin, m, verif):
                    continue
                apercu = m.group(0)[:4] + "…" if len(m.group(0)) > 6 else "…"
                resultats.append((niveau, chemin, f"{nom} détecté (« {apercu} »)"))
    return resultats


def masquer(donnees):
    def _masquer_texte(texte: str, chemin: str) -> str:
        for nom, _niveau, expr, rempl, verif in MOTIFS_SENSIBLES:
            def _sub(m, nom=nom, rempl=rempl, verif=verif):
                return m.group(0) if _ignorer(nom, chemin, m, verif) else m.expand(rempl)
            texte = expr.sub(_sub, texte)
        return texte

    def _parcourir(noeud, chemin="$"):
        if isinstance(noeud, dict):
            return {k: _parcourir(v, f"{chemin}.{k}") for k, v in noeud.items()}
        if isinstance(noeud, list):
            return [_parcourir(v, f"{chemin}[{i}]") for i, v in enumerate(noeud)]
        if isinstance(noeud, str):
            return _masquer_texte(noeud, chemin)
        return noeud

    return _parcourir(copy.deepcopy(donnees))


# --------------------------------------------------------------------------- #
# Plan des sections                                                           #
# --------------------------------------------------------------------------- #
def section_a_du_contenu(donnees: dict, cle: str) -> bool:
    valeur = donnees.get(cle)
    return bool(valeur)


def plan_effectif(donnees: dict) -> list[str]:
    """Ordre réel des sections après le résumé (standard et personnalisées)."""
    perso = [s.get("id") for s in donnees.get("sections", []) or [] if isinstance(s, dict)]
    if donnees.get("plan"):
        plan = list(donnees["plan"])
    else:
        type_rapport = donnees.get("rapport", {}).get("type", "incident")
        plan = list(PLANS_PAR_DEFAUT.get(type_rapport, PLANS_PAR_DEFAUT["incident"]))
        pos = plan.index("constats") + 1 if "constats" in plan else len(plan)
        plan[pos:pos] = perso
    return [c for c in plan if c in perso or section_a_du_contenu(donnees, c)]


# --------------------------------------------------------------------------- #
# Vérifications de cohérence                                                  #
# --------------------------------------------------------------------------- #
def lire_date(valeur: str):
    try:
        return datetime.fromisoformat(valeur.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def _verifier_graphique(g: dict, p: str, erreurs: list[str]) -> None:
    for si, s in enumerate(g.get("series", []) or []):
        for pi, pt in enumerate(s.get("points", []) or []):
            if isinstance(pt, list) and pt and lire_date(str(pt[0])) is None:
                erreurs.append(f"{p}.series[{si}].points[{pi}] : horodatage invalide ({pt[0]!r})")
                break
    sl = g.get("surlignage")
    if isinstance(sl, dict):
        for k in ("debut", "fin"):
            if k in sl and lire_date(sl[k]) is None:
                erreurs.append(f"{p}.surlignage.{k} : date invalide")
    for ri, r in enumerate(g.get("reperes", []) or []):
        if lire_date(r.get("heure", "")) is None:
            erreurs.append(f"{p}.reperes[{ri}].heure : date invalide")


def _verifier_tableau(bloc: dict, p: str, erreurs: list[str]) -> None:
    n = len(bloc.get("colonnes", []) or [])
    for li, ligne in enumerate(bloc.get("lignes", []) or []):
        if isinstance(ligne, list) and len(ligne) != n:
            erreurs.append(f"{p}.lignes[{li}] : {len(ligne)} cellule(s) pour {n} colonne(s)")


def verifier_coherence(donnees: dict, dossier: Path, erreurs: list[str], avert: list[str]) -> None:
    rapport = donnees.get("rapport", {})
    portee = donnees.get("portee", {}) if isinstance(donnees.get("portee"), dict) else {}
    sources = portee.get("sources", []) or []
    constats = donnees.get("constats", []) or []
    recos = donnees.get("recommandations", []) or []
    sections = donnees.get("sections", []) or []

    def uniques(elements, libelle):
        ids = [e.get("id") for e in elements if isinstance(e, dict)]
        for d in sorted({x for x in ids if ids.count(x) > 1}):
            erreurs.append(f"identifiant {libelle} en double : {d}")
        return set(ids)

    ids_sources = uniques(sources, "de source")
    ids_constats = uniques(constats, "de constat")
    uniques(recos, "de recommandation")
    ids_sections = uniques(sections, "de section")
    for sid in ids_sections & set(SECTIONS_STANDARD):
        erreurs.append(f"$.sections : l'id « {sid} » est réservé à une section standard")

    # Plan
    plan = donnees.get("plan")
    if plan:
        for d in sorted({x for x in plan if plan.count(x) > 1}):
            erreurs.append(f"$.plan : section en double « {d} »")
        for c in plan:
            if c not in SECTIONS_STANDARD and c not in ids_sections:
                erreurs.append(f"$.plan : section inconnue « {c} » (standard : {', '.join(SECTIONS_STANDARD)})")
            elif c in SECTIONS_STANDARD and not section_a_du_contenu(donnees, c):
                erreurs.append(f"$.plan : la section « {c} » est au plan mais n'a pas de contenu")
        for c in SECTIONS_STANDARD:
            if section_a_du_contenu(donnees, c) and c not in plan:
                if c in ("constats", "limites"):
                    erreurs.append(f"$.plan : la section obligatoire « {c} » doit figurer au plan")
                else:
                    avert.append(f"$.plan : « {c} » a du contenu mais n'est pas au plan ; elle ne sera pas affichée")
        for sid in ids_sections - set(plan):
            avert.append(f"$.plan : la section personnalisée « {sid} » n'est pas au plan ; elle ne sera pas affichée")

    for c in SECTIONS_ATTENDUES.get(rapport.get("type"), []):
        if not section_a_du_contenu(donnees, c):
            msg = {"causeRacine": "si la cause est inconnue, le dire avec confiance « faible »"}.get(c, "à ajouter si pertinent")
            avert.append(f"$.{c} : section habituelle pour un rapport « {rapport.get('type')} » ; {msg}")

    # Dates
    fen = portee.get("fenetre", {}) if isinstance(portee.get("fenetre"), dict) else {}
    datees = [("$.rapport.genereLe", rapport.get("genereLe")),
              ("$.portee.fenetre.debut", fen.get("debut")), ("$.portee.fenetre.fin", fen.get("fin"))]
    if rapport.get("valideePar"):
        datees.append(("$.rapport.valideePar.date", rapport["valideePar"].get("date")))
    for i, ev in enumerate(donnees.get("chronologie", []) or []):
        datees.append((f"$.chronologie[{i}].heure", ev.get("heure")))
    for chemin, valeur in datees:
        if valeur is None:
            continue
        dt = lire_date(valeur)
        if dt is None:
            erreurs.append(f"{chemin} : date ISO 8601 invalide ({valeur!r})")
        elif dt.tzinfo is None and len(valeur) > 10:
            avert.append(f"{chemin} : date sans fuseau horaire ({valeur!r}) ; ajouter le décalage (ex. -05:00)")

    debut, fin = lire_date(fen.get("debut", "")), lire_date(fen.get("fin", ""))
    if debut and fin:
        try:
            if debut >= fin:
                erreurs.append("$.portee.fenetre : debut doit précéder fin")
        except TypeError:
            erreurs.append("$.portee.fenetre : debut et fin doivent tous deux avoir un fuseau, ou aucun")

    heures = [lire_date(ev.get("heure", "")) for ev in donnees.get("chronologie", []) or []]
    try:
        if all(heures) and heures != sorted(heures):
            avert.append("$.chronologie : les événements ne sont pas en ordre chronologique")
    except TypeError:
        pass

    # Références aux sources et aux constats
    def verifier_source(sid, chemin):
        if sid and sid not in ids_sources:
            erreurs.append(f"{chemin}.source : source inconnue « {sid} »")

    for i, ev in enumerate(donnees.get("chronologie", []) or []):
        verifier_source(ev.get("source"), f"$.chronologie[{i}]")

    requis = {"requete": "requete", "graphique": "graphique", "mesure": "valeur", "extrait-journal": "extrait",
              "trace": "extrait", "lien": "lien", "image": "image", "tableau": "lignes"}
    for ci, c in enumerate(constats):
        if not isinstance(c, dict):
            continue
        for pi, pr in enumerate(c.get("preuves", []) or []):
            p = f"$.constats[{ci}].preuves[{pi}]"
            verifier_source(pr.get("source"), p)
            t = pr.get("type")
            champ = requis.get(t)
            if champ and champ not in pr and not (t == "trace" and "lien" in pr):
                erreurs.append(f"{p} : une preuve de type « {t} » doit fournir « {champ} »")
            if t == "tableau":
                if "colonnes" not in pr:
                    erreurs.append(f"{p} : une preuve de type « tableau » doit fournir « colonnes »")
                _verifier_tableau(pr, p, erreurs)
            if t == "requete" and "langageRequete" not in pr:
                avert.append(f"{p} : préciser langageRequete (DQL, SPL…)")
            if t in ("requete", "extrait-journal", "trace") and not pr.get("source"):
                avert.append(f"{p} : préciser la source pour la traçabilité")
            if "extrait" in pr and pr["extrait"].count("\n") >= 30:
                avert.append(f"{p}.extrait : plus de 30 lignes ; réduire à l'essentiel")
            if "image" in pr and not (dossier / pr["image"]).resolve().is_file():
                erreurs.append(f"{p}.image : fichier introuvable ({pr['image']})")
            if isinstance(pr.get("graphique"), dict):
                _verifier_graphique(pr["graphique"], f"{p}.graphique", erreurs)

    champs_bloc = {"texte": ["texte"], "liste": ["elements"], "tableau": ["colonnes", "lignes"],
                   "indicateurs": ["indicateurs"], "graphique": ["graphique"], "requete": ["requete"],
                   "extrait": ["extrait"], "encadre": ["texte"], "image": ["image"]}
    for si, s in enumerate(sections):
        if not isinstance(s, dict):
            continue
        for bi, b in enumerate(s.get("blocs", []) or []):
            p = f"$.sections[{si}].blocs[{bi}]"
            for champ in champs_bloc.get(b.get("type"), []):
                if champ not in b:
                    erreurs.append(f"{p} : un bloc « {b.get('type')} » doit fournir « {champ} »")
            verifier_source(b.get("source"), p)
            if b.get("type") == "tableau":
                _verifier_tableau(b, p, erreurs)
            if "image" in b and not (dossier / b["image"]).resolve().is_file():
                erreurs.append(f"{p}.image : fichier introuvable ({b['image']})")
            if isinstance(b.get("graphique"), dict):
                _verifier_graphique(b["graphique"], f"{p}.graphique", erreurs)

    cr = donnees.get("causeRacine")
    if isinstance(cr, dict):
        for cid in cr.get("constatsAppui", []) or []:
            if cid not in ids_constats:
                erreurs.append(f"$.causeRacine.constatsAppui : constat inconnu « {cid} »")
        if not cr.get("alternatives"):
            avert.append("$.causeRacine.alternatives : aucune hypothèse alternative documentée")

    for ri, r in enumerate(recos):
        for cid in r.get("constatsLies", []) or []:
            if cid not in ids_constats:
                erreurs.append(f"$.recommandations[{ri}].constatsLies : constat inconnu « {cid} »")

    # Gouvernance : un rapport final doit avoir été validé par un humain.
    if rapport.get("statut") == "final" and not rapport.get("valideePar"):
        erreurs.append("$.rapport : le statut « final » exige valideePar (validation humaine)")

    imp = donnees.get("impact")
    if isinstance(imp, dict):
        for ii, ind in enumerate(imp.get("indicateurs", []) or []):
            if "reference" not in ind:
                avert.append(f"$.impact.indicateurs[{ii}] : aucune valeur de référence")


# --------------------------------------------------------------------------- #
def valider(donnees, schema: dict, dossier: Path) -> tuple[list[str], list[str]]:
    erreurs: list[str] = []
    avert: list[str] = []
    valider_schema(donnees, schema, schema, "$", erreurs)
    if isinstance(donnees, dict):
        verifier_coherence(donnees, dossier, erreurs, avert)
    for niveau, chemin, msg in detecter_sensibles(donnees):
        (erreurs if niveau == "erreur" else avert).append(f"{chemin} : {msg}")
    return erreurs, avert


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rapport", type=Path, help="source JSON du rapport")
    ap.add_argument("--schema", type=Path, default=SCHEMA_DEFAUT)
    ap.add_argument("--strict", action="store_true", help="les avertissements font échouer la validation")
    ap.add_argument("--masquer", type=Path, metavar="SORTIE",
                    help="écrit une copie masquée du rapport, puis valide cette copie")
    args = ap.parse_args(argv)

    try:
        donnees = json.loads(args.rapport.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERREUR  lecture impossible de {args.rapport} : {exc}")
        return 1
    schema = json.loads(args.schema.read_text(encoding="utf-8"))
    dossier = args.rapport.resolve().parent

    if args.masquer:
        avant = len(detecter_sensibles(donnees))
        donnees = masquer(donnees)
        args.masquer.write_text(json.dumps(donnees, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        apres = len(detecter_sensibles(donnees))
        print(f"Copie masquée écrite dans {args.masquer} ({avant - apres} élément(s) masqué(s)).")
        dossier = args.masquer.resolve().parent

    erreurs, avert = valider(donnees, schema, dossier)
    for e in erreurs:
        print(f"ERREUR  {e}")
    for a in avert:
        print(f"AVERT.  {a}")
    if erreurs or (args.strict and avert):
        print(f"ÉCHEC : {len(erreurs)} erreur(s), {len(avert)} avertissement(s).")
        return 1
    if isinstance(donnees, dict) and not erreurs:
        print("Plan : résumé → " + " → ".join(plan_effectif(donnees)))
    print(f"OK ({len(avert)} avertissement(s)).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
