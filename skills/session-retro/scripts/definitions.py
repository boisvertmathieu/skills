"""Rapprochement local des indices d'exécution avec les définitions installées."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set, Tuple

from modele import Fait

if TYPE_CHECKING:
    from extract import Cible

MAX_OCTETS = 128 * 1024
# Un repère est une mention, pas une preuve du sens de la consigne.
_REPERES = {
    "description": r"^\s*description\s*:",
    "outils": r"^\s*(?:tools|allowed-tools)\s*:",
    "prerequis": r"\b(?:pr[ée][- ]?requis|prerequisites?|requirements?|install(?:er|ation|ed)?|dépendances?)\b",
    "permissions": r"\b(?:permissions?|autorisations?|accès|access|approval)\b",
    "verification": r"\b(?:vérifi\w*|valid[ea]\w*|verify|check|tests?)\b",
    "arret": r"\b(?:arrêt\w*|stop|abandon\w*|tentatives?|retries|retry)\b",
    "sortie": r"\b(?:sortie|output|format|schéma|schema)\b",
}
_REPERES = {k: re.compile(v, re.I) for k, v in _REPERES.items()}
# Ne retenir les termes que localement, dans des messages d'erreur reconnaissables.
_TERMES = {
    "commande_introuvable": re.compile(r"([\w.+-]{1,80}):\s*(?:command not found|commande introuvable|not found)\b", re.I),
    "dependance_manquante": re.compile(r"(?:no module named|cannot find (?:module|package))\s+['\"]?([\w.-]{1,80})", re.I),
    "option_invalide": re.compile(r"(?:option|arguments?|flags?)\s*[:=]?\s*['\"]?(--?[\w-]{1,80})", re.I),
}


def empreinte(texte: Any) -> Optional[str]:
    """Comparaison en mémoire uniquement. Ne pas confondre contenu absent et identique."""
    if isinstance(texte, str) and texte.strip():
        return hashlib.sha256(texte.replace("\r\n", "\n").strip().encode("utf-8", "replace")).hexdigest()
    return None


def noter_terme(termes: Set[Tuple[str, str]], indice: str, erreur: str) -> None:
    if indice in _TERMES and len(termes) < 16:
        match = _TERMES[indice].search(erreur)
        if match:
            termes.add((indice, match[1]))


@dataclass
class Document:
    lignes: List[str]
    empreinte: str
    reperes: Dict[str, int]

    def rapprocher(self, termes: Set[Tuple[str, str]]) -> Dict[str, int]:
        """Localise une option, dépendance ou commande effectivement citée dans l'erreur."""
        correspondances: Dict[str, int] = {}
        if termes:
            par_terme = {mot: indice for indice, mot in sorted(termes)}
            for numero, ligne in enumerate(self.lignes, 1):
                for mot in re.findall(r"[\w.+-]+", ligne):
                    indice = par_terme.get(mot.rstrip("."))
                    if indice:
                        correspondances.setdefault(indice, numero)
                        if indice != "option_invalide" and _REPERES["prerequis"].search(ligne):
                            correspondances.setdefault("prerequis_cite", numero)
        return correspondances


def _lire(racine: Path, type_: str, nom: str) -> Tuple[str, Optional[Document]]:
    possibles = ([racine / "skills" / nom / "SKILL.md"] if type_ == "skill" else
                 [racine / "agents" / (nom + suffixe) for suffixe in (".agent.md", ".md")])
    try:
        fichiers = [p for p in possibles if p.is_file()]
        if not fichiers:
            return "absente", None
        if len(fichiers) > 1:
            return "ambigue", None
        chemin = fichiers[0].resolve(strict=True)
        chemin.relative_to(racine.resolve(strict=True))
        with chemin.open("rb") as fichier:
            brut = fichier.read(MAX_OCTETS + 1)
        if len(brut) > MAX_OCTETS:
            return "trop_grande", None
        texte = brut.decode("utf-8-sig")
    except (OSError, ValueError, RuntimeError):
        return "illisible", None
    signature = empreinte(texte)
    if not signature or "\0" in texte:
        return "illisible", None
    lignes = texte.splitlines()
    reperes: Dict[str, int] = {}
    for numero, ligne in enumerate(lignes, 1):
        for cle, motif in _REPERES.items():
            if cle not in reperes and motif.search(ligne):
                reperes[cle] = numero
    return "actuelle", Document(lignes, signature, reperes)


class Catalogue:
    """Une seule lecture par (type, nom) et par exécution, y compris les absences."""

    def __init__(self, racine: Path, passages: bool = False):
        self.racine = racine
        self.passages = passages
        self.cache: Dict[Tuple[str, str], Tuple[str, Optional[Document]]] = {}

    def resumer(self, cible: Cible, debuts: List[Fait], termes: Set[Tuple[str, str]],
                nettoyer: Callable[[str], str]) -> Dict[str, Any]:
        nom = cible.nom
        if not re.fullmatch(r"[\w][\w.-]{0,127}", nom):
            return {"etat": "hors_perimetre"}
        # N'ouvrir aucun chemin issu du journal, même si l'origine est « projet ».
        attendu = self.racine / "skills" / nom / "SKILL.md"
        for debut in debuts:
            origine = debut.get("origine", cible.origine)
            if origine == "projet" and debut.genre == "skill" and debut.get("chemin_declare") == str(attendu):
                continue
            if origine not in ("personnel", "inconnue"):
                return {"etat": "hors_perimetre"}

        cle = (cible.type, nom)
        if cle not in self.cache:
            self.cache[cle] = _lire(self.racine, *cle)
        etat, doc = self.cache[cle]
        if doc is None:
            return {"etat": etat}
        signatures = {d.get("empreinte") for d in debuts}
        if signatures == {doc.empreinte}:
            etat = "identique"
        elif signatures - {None, doc.empreinte}:
            etat = "differente"
        elif any(d.get("chemin_declare") and d.get("chemin_declare") != str(attendu) for d in debuts):
            etat = "autre_chemin"

        liens = doc.rapprocher(termes)
        resume: Dict[str, Any] = {"etat": etat, "mentions": doc.reperes, "correspondances": liens}
        if self.passages:
            priorites = ["description"]
            if cible.compteurs["refus_permission"] or cible.signaux.get("acces_refuse"):
                priorites += ["permissions", "outils"]
            if cible.signaux.get("serie_echecs_max", 0) >= 2:
                priorites.append("arret")
            if termes:
                priorites.append("prerequis")
            priorites += ["verification", "sortie", "outils"]
            numeros = list(liens.values()) + [doc.reperes[k] for k in priorites if k in doc.reperes]
            # En l'absence de mots-clés, inclure aussi le début des instructions.
            numeros.extend(i for i, ligne in enumerate(doc.lignes, 1)
                           if ligne.strip() and not re.match(r"^\s*(?:---|#|name\s*:)", ligne))
            resume["passages"] = [nettoyer(doc.lignes[i - 1]) for i in list(dict.fromkeys(numeros))[:4]]
        return resume
