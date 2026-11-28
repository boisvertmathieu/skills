#!/usr/bin/env python3
"""Valide la source JSON d'un rapport d'observation (skill observability-report-pdf).

Usage :
  python3 validate_report.py <rapport.json> [--schema <report-schema.json>] [--strict]
  python3 validate_report.py <rapport.json> --redact <rapport-masque.json>

Vérifie :
  1. la conformité au JSON Schema (sous-ensemble implémenté sans dépendance externe) ;
  2. l'unicité des identifiants (sources, constats, recommandations) ;
  3. l'intégrité référentielle (sourceId, supportingFindings, relatedFindings, images) ;
  4. la cohérence (dates ISO 8601, fenêtre de temps, rapport final validé par un humain) ;
  5. la présence de données sensibles (secrets, cartes, NAS, courriels, téléphones).

--redact écrit une copie où les données sensibles détectées sont remplacées par un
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

DEFAULT_SCHEMA = Path(__file__).resolve().parent.parent / "references" / "report-schema.json"

# --------------------------------------------------------------------------- #
# Mini validateur JSON Schema (sous-ensemble utilisé par report-schema.json)  #
# --------------------------------------------------------------------------- #
TYPE_CHECKS = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


def _resolve(schema: dict, root: dict) -> dict:
    ref = schema.get("$ref")
    if not ref:
        return schema
    if not ref.startswith("#/"):
        raise ValueError(f"$ref non supportée : {ref}")
    node = root
    for part in ref[2:].split("/"):
        node = node[part]
    return node


def validate_schema(value, schema: dict, root: dict, path: str, errors: list[str]) -> None:
    schema = _resolve(schema, root)

    if "const" in schema and value != schema["const"]:
        errors.append(f"{path} : doit valoir {schema['const']!r}")
        return
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path} : {value!r} n'est pas parmi {schema['enum']}")
        return
    expected = schema.get("type")
    if expected:
        types = expected if isinstance(expected, list) else [expected]
        if not any(TYPE_CHECKS[t](value) for t in types):
            errors.append(f"{path} : type attendu {expected}, reçu {type(value).__name__}")
            return

    if isinstance(value, str) and "maxLength" in schema and len(value) > schema["maxLength"]:
        errors.append(f"{path} : {len(value)} caractères (max {schema['maxLength']})")

    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path} : champ requis manquant « {key} »")
        props = schema.get("properties", {})
        for key, sub in value.items():
            if key in props:
                validate_schema(sub, props[key], root, f"{path}.{key}", errors)
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path} : champ non permis « {key} »")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path} : au moins {schema['minItems']} élément(s) requis")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path} : au plus {schema['maxItems']} élément(s) permis")
        prefix = schema.get("prefixItems", [])
        for i, item in enumerate(value):
            if i < len(prefix):
                validate_schema(item, prefix[i], root, f"{path}[{i}]", errors)
            elif "items" in schema:
                validate_schema(item, schema["items"], root, f"{path}[{i}]", errors)


# --------------------------------------------------------------------------- #
# Données sensibles                                                           #
# --------------------------------------------------------------------------- #
def _luhn_ok(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _card_check(m: re.Match) -> bool:
    digits = re.sub(r"\D", "", m.group(0))
    return 13 <= len(digits) <= 19 and digits[0] in "3456" and _luhn_ok(digits)


def _sin_check(m: re.Match) -> bool:
    digits = re.sub(r"\D", "", m.group(0))
    return digits[0] not in "08" and _luhn_ok(digits)


# (nom, niveau, regex, remplacement, validateur optionnel)
SENSITIVE_PATTERNS = [
    ("clé privée", "error",
     re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
     "[CLÉ PRIVÉE]", None),
    ("JWT", "error",
     re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[JETON]", None),
    ("jeton Bearer/Basic", "error",
     re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 [JETON]", None),
    ("clé d'accès AWS", "error", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), "[CLÉ AWS]", None),
    ("identifiants dans une URL", "error",
     re.compile(r"\b([a-z][a-z0-9+.-]*://)[^\s:/@]+:[^\s@/]+@"), r"\1[IDENTIFIANTS]@", None),
    ("secret clé=valeur", "error",
     re.compile(r"(?i)\b(password|passwd|pwd|mot[_ -]?de[_ -]?passe|secret|client[_-]?secret|api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|token)\b(\"?\s*[:=]\s*[\"']?)(?!\[)([^\s\"',;&]{4,})"),
     r"\1\2[SECRET]", None),
    ("numéro de carte", "error",
     re.compile(r"\b\d(?:[ -]?\d){12,18}\b"), "[CARTE]", _card_check),
    ("NAS", "error", re.compile(r"\b\d{3}[ -]\d{3}[ -]\d{3}\b"), "[NAS]", _sin_check),
    ("courriel", "error",
     re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[COURRIEL]", None),
    ("téléphone", "warning",
     re.compile(r"(?<![\d.])(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?![\d.])"), "[TÉLÉPHONE]", None),
]

# Champs où un courriel est légitime (auteur, validateur, responsable d'une action).
EMAIL_ALLOWED = re.compile(r"^\$\.(report\.(author|reviewedBy)\.[^.]+|recommendations\[\d+\]\.owner)$")


def iter_strings(node, path="$"):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from iter_strings(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from iter_strings(v, f"{path}[{i}]")
    elif isinstance(node, str):
        yield path, node


def _matches(text: str, path: str):
    for name, level, rx, repl, check in SENSITIVE_PATTERNS:
        if name == "courriel" and EMAIL_ALLOWED.match(path):
            continue
        # Les liens profonds (URL sans identifiants) ne sont pas analysés pour les numéros.
        for m in rx.finditer(text):
            if check and not check(m):
                continue
            if name in ("numéro de carte", "NAS", "téléphone") and _inside_url(text, m.start()):
                continue
            yield name, level, rx, repl, check, m


def _inside_url(text: str, pos: int) -> bool:
    start = text.rfind(" ", 0, pos) + 1
    token = text[start:pos]
    return "://" in token


def scan_sensitive(data) -> list[tuple[str, str, str]]:
    findings = []
    for path, text in iter_strings(data):
        for name, level, _rx, _repl, _check, m in _matches(text, path):
            sample = m.group(0)
            sample = sample[:4] + "…" if len(sample) > 6 else "…"
            findings.append((level, path, f"{name} détecté (« {sample} »)"))
    return findings


def redact(data):
    data = copy.deepcopy(data)

    def _redact_text(text: str, path: str) -> str:
        for name, _level, rx, repl, check in SENSITIVE_PATTERNS:
            if name == "courriel" and EMAIL_ALLOWED.match(path):
                continue

            def _sub(m, repl=repl, check=check, name=name):
                if check and not check(m):
                    return m.group(0)
                if name in ("numéro de carte", "NAS", "téléphone") and _inside_url(m.string, m.start()):
                    return m.group(0)
                return m.expand(repl)

            text = rx.sub(_sub, text)
        return text

    def _walk(node, path="$"):
        if isinstance(node, dict):
            return {k: _walk(v, f"{path}.{k}") for k, v in node.items()}
        if isinstance(node, list):
            return [_walk(v, f"{path}[{i}]") for i, v in enumerate(node)]
        if isinstance(node, str):
            return _redact_text(node, path)
        return node

    return _walk(data)


# --------------------------------------------------------------------------- #
# Vérifications de cohérence                                                  #
# --------------------------------------------------------------------------- #
def parse_dt(value: str):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def check_consistency(data: dict, base_dir: Path, errors: list[str], warnings: list[str]) -> None:
    report = data.get("report", {})
    scope = data.get("scope", {})
    sources = scope.get("sources", []) if isinstance(scope, dict) else []
    findings = data.get("findings", []) or []
    recs = data.get("recommendations", []) or []

    def unique(items, label):
        ids = [i.get("id") for i in items if isinstance(i, dict)]
        dupes = sorted({x for x in ids if ids.count(x) > 1})
        for d in dupes:
            errors.append(f"identifiant {label} en double : {d}")
        return set(ids)

    source_ids = unique(sources, "de source")
    finding_ids = unique(findings, "de constat")
    unique(recs, "de recommandation")

    # Dates
    dated = [("$.report.generatedAt", report.get("generatedAt"))]
    tw = scope.get("timeWindow", {}) if isinstance(scope, dict) else {}
    dated += [("$.scope.timeWindow.start", tw.get("start")), ("$.scope.timeWindow.end", tw.get("end"))]
    for i, ev in enumerate(data.get("timeline", []) or []):
        dated.append((f"$.timeline[{i}].time", ev.get("time")))
    for path, value in dated:
        if value is None:
            continue
        dt = parse_dt(value)
        if dt is None:
            errors.append(f"{path} : date ISO 8601 invalide ({value!r})")
        elif dt.tzinfo is None:
            warnings.append(f"{path} : date sans fuseau horaire ({value!r}) ; ajouter le décalage (ex. -05:00)")

    start, end = parse_dt(tw.get("start", "")), parse_dt(tw.get("end", ""))
    if start and end:
        try:
            if start >= end:
                errors.append("$.scope.timeWindow : start doit précéder end")
        except TypeError:
            errors.append("$.scope.timeWindow : start et end doivent tous deux avoir un fuseau, ou aucun")

    # Chronologie triée
    times = [parse_dt(ev.get("time", "")) for ev in data.get("timeline", []) or []]
    try:
        if all(times) and times != sorted(times):
            warnings.append("$.timeline : les événements ne sont pas en ordre chronologique")
    except TypeError:
        pass

    # Références aux sources
    for i, ev in enumerate(data.get("timeline", []) or []):
        sid = ev.get("sourceId")
        if sid and sid not in source_ids:
            errors.append(f"$.timeline[{i}].sourceId : source inconnue « {sid} »")

    for fi, f in enumerate(findings):
        if not isinstance(f, dict):
            continue
        for ei, ev in enumerate(f.get("evidence", []) or []):
            p = f"$.findings[{fi}].evidence[{ei}]"
            sid = ev.get("sourceId")
            if sid and sid not in source_ids:
                errors.append(f"{p}.sourceId : source inconnue « {sid} »")
            t = ev.get("type")
            required = {"query": "query", "chart": "chart", "metric": "value",
                        "log-excerpt": "excerpt", "trace": "excerpt", "link": "link", "image": "image"}
            need = required.get(t)
            if need and need not in ev and not (t == "trace" and "link" in ev):
                errors.append(f"{p} : une preuve de type « {t} » doit fournir « {need} »")
            if t == "query" and "queryLanguage" not in ev:
                warnings.append(f"{p} : préciser queryLanguage (DQL, SPL…)")
            if t in ("query", "log-excerpt", "trace") and not sid:
                warnings.append(f"{p} : préciser sourceId pour la traçabilité")
            if "excerpt" in ev and ev["excerpt"].count("\n") >= 30:
                warnings.append(f"{p}.excerpt : plus de 30 lignes ; réduire à l'essentiel")
            if "image" in ev:
                img = (base_dir / ev["image"]).resolve()
                if not img.is_file():
                    errors.append(f"{p}.image : fichier introuvable ({ev['image']})")
            chart = ev.get("chart")
            if isinstance(chart, dict):
                for si, s in enumerate(chart.get("series", []) or []):
                    for pi, pt in enumerate(s.get("points", []) or []):
                        if isinstance(pt, list) and pt and parse_dt(str(pt[0])) is None:
                            errors.append(f"{p}.chart.series[{si}].points[{pi}] : horodatage invalide ({pt[0]!r})")
                            break
                for key in ("highlight",):
                    h = chart.get(key)
                    if isinstance(h, dict):
                        for k in ("start", "end"):
                            if k in h and parse_dt(h[k]) is None:
                                errors.append(f"{p}.chart.{key}.{k} : date invalide")
                for mi, mk in enumerate(chart.get("markers", []) or []):
                    if parse_dt(mk.get("time", "")) is None:
                        errors.append(f"{p}.chart.markers[{mi}].time : date invalide")

    rc = data.get("rootCause")
    if isinstance(rc, dict):
        for fid in rc.get("supportingFindings", []) or []:
            if fid not in finding_ids:
                errors.append(f"$.rootCause.supportingFindings : constat inconnu « {fid} »")
        if not rc.get("alternatives"):
            warnings.append("$.rootCause.alternatives : aucune hypothèse alternative documentée")
    elif report.get("type") in ("incident", "investigation", "performance"):
        warnings.append("$.rootCause : absent ; si la cause est inconnue, le dire avec confidence: low")

    for ri, r in enumerate(recs):
        for fid in r.get("relatedFindings", []) or []:
            if fid not in finding_ids:
                errors.append(f"$.recommendations[{ri}].relatedFindings : constat inconnu « {fid} »")

    # Gouvernance : un rapport final doit avoir été validé par un humain.
    if report.get("status") == "final" and not report.get("reviewedBy"):
        errors.append("$.report : status « final » exige reviewedBy (validation humaine)")

    imp = data.get("impact", {})
    if isinstance(imp, dict):
        for mi, m in enumerate(imp.get("metrics", []) or []):
            if "baseline" not in m:
                warnings.append(f"$.impact.metrics[{mi}] : aucune valeur de référence (baseline)")


# --------------------------------------------------------------------------- #
def validate(data, schema: dict, base_dir: Path) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    validate_schema(data, schema, schema, "$", errors)
    if isinstance(data, dict):
        check_consistency(data, base_dir, errors, warnings)
    for level, path, msg in scan_sensitive(data):
        (errors if level == "error" else warnings).append(f"{path} : {msg}")
    return errors, warnings


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("report", type=Path)
    ap.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    ap.add_argument("--strict", action="store_true", help="les avertissements font échouer la validation")
    ap.add_argument("--redact", type=Path, metavar="SORTIE",
                    help="écrit une copie masquée du rapport, puis valide cette copie")
    args = ap.parse_args(argv)

    try:
        data = json.loads(args.report.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERREUR : lecture impossible de {args.report} : {exc}")
        return 1
    schema = json.loads(args.schema.read_text(encoding="utf-8"))
    base_dir = args.report.resolve().parent

    if args.redact:
        before = len(scan_sensitive(data))
        data = redact(data)
        args.redact.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        after = len(scan_sensitive(data))
        print(f"Copie masquée écrite dans {args.redact} ({before - after} élément(s) masqué(s)).")
        base_dir = args.redact.resolve().parent

    errors, warnings = validate(data, schema, base_dir)
    for e in errors:
        print(f"ERREUR  {e}")
    for w in warnings:
        print(f"AVERT.  {w}")
    if errors or (args.strict and warnings):
        print(f"ÉCHEC : {len(errors)} erreur(s), {len(warnings)} avertissement(s).")
        return 1
    print(f"OK ({len(warnings)} avertissement(s)).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
