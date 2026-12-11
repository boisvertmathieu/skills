"""Extracteur déterministe : d'une session normalisée (modele.SessionLue) aux cibles.

Une cible est un agent ou un skill utilisé dans la session. Pour chacune,
l'extracteur calcule des compteurs (ce sont eux qui sortent du poste) et une
courte chronologie qui sert uniquement d'entrée au modèle local.

Même entrée, même sortie : aucun appel réseau, aucune horloge, aucun hasard.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from modele import Fait, SessionLue

COMPTEURS = (
    "invocations", "appels_outils", "echecs_outils", "refus_permission",
    "messages_utilisateur", "interruptions", "erreurs", "duree_s", "tokens",
)
LONGUEUR_EXTRAIT = 240
CHRONOLOGIE_MAX = 40
CARACTERES_PAR_TOKEN = 3.5

# --- Nettoyage des extraits (défense en profondeur : ils ne quittent jamais le poste
# --- autrement que vers le modèle local, et jamais vers l'export OTLP).
_REMPLACEMENTS: List[Tuple["re.Pattern[str]", str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[cle_privee]"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "[secret]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), "[secret]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[secret]"),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), "[secret]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[jeton]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer [secret]"),
    (
        re.compile(r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|authorization|mot[_ ]de[_ ]passe)(\"?\s*[:=]\s*)\S+"),
        r"\1\2[secret]",
    ),
    (re.compile(r"\b([A-Za-z][A-Za-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"), r"\1[identifiants]@"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[courriel]"),
    (re.compile(r"\b[A-Za-z0-9+/_=-]{40,}\b"), "[valeur_longue]"),
    (re.compile(r"(?:/home|/Users)/[^/\s]+"), "~"),
    (re.compile(r"(?i)\b[A-Z]:\\Users\\[^\\\s]+"), "~"),
]


def nettoyer(texte: str, longueur: int = LONGUEUR_EXTRAIT) -> str:
    """Retire les secrets évidents, les courriels et les noms d'utilisateur des chemins, puis tronque."""
    for motif, remplacement in _REMPLACEMENTS:
        texte = motif.sub(remplacement, texte)
    texte = " ".join(texte.split())
    return texte if len(texte) <= longueur else texte[: longueur - 1] + "…"


def estimer_tokens(texte: str) -> int:
    return int(math.ceil(len(texte) / CARACTERES_PAR_TOKEN))


@dataclass
class Cible:
    ref: str
    type: str
    nom: str
    origine: str
    declenchement: str
    sha256: Optional[str]
    compteurs: Dict[str, int] = field(default_factory=lambda: {c: 0 for c in COMPTEURS})
    chronologie: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class Extraction:
    identifiant_session: str
    debut: Optional[datetime]
    cibles: List[Cible]
    resume_session: Dict[str, Any]

    def digest(self, extraits: bool = True) -> Dict[str, Any]:
        """Entrée du modèle local. Les extraits sont retirés si `extraits` est faux."""
        cibles = []
        for cible in self.cibles:
            chronologie = [
                {k: v for k, v in entree.items() if extraits or k != "extrait"} for entree in cible.chronologie
            ]
            cibles.append({
                "ref": cible.ref,
                "type": cible.type,
                "nom": cible.nom,
                "origine": cible.origine,
                "declenchement": cible.declenchement,
                "compteurs": dict(cible.compteurs),
                "chronologie": chronologie,
            })
        return {"session": dict(self.resume_session), "cibles": cibles}


def _humain(fait: Fait) -> bool:
    return fait.genre == "message_utilisateur" and not fait.get("automatique")


def _secondes(a: Optional[datetime], b: Optional[datetime]) -> int:
    if a is None or b is None:
        return 0
    return max(0, int((b - a).total_seconds()))


class _Occurrence:
    """Une utilisation d'une cible : fenêtre [debut, fin] d'indices de faits."""

    def __init__(self, type_: str, nom: str, origine: str, declenchement: str, sha256: Optional[str],
                 debut: int, fin: int, contexte: Any, appel: Optional[str] = None):
        self.type, self.nom, self.origine = type_, nom, origine
        self.declenchement, self.sha256 = declenchement, sha256
        self.debut, self.fin, self.contexte, self.appel = debut, fin, contexte, appel
        self.fait_fin: Optional[Fait] = None


def _associer_instances(faits: List[Fait]) -> Dict[str, str]:
    """Associe chaque identifiant d'instance de sous-agent (Fait.agent) à un appel (toolCallId).

    Si l'identifiant d'instance est égal à l'appel, l'association est directe.
    Sinon (À VALIDER), une instance inconnue est rattachée au dernier appel ouvert
    qui n'a pas encore d'instance.
    """
    ouverts: List[str] = []
    association: Dict[str, str] = {}
    appels_associes: set = set()
    for fait in faits:
        if fait.genre == "agent_debut" and fait.get("appel"):
            ouverts.append(fait.get("appel"))
        if fait.agent and fait.agent not in association:
            if fait.agent in ouverts:
                association[fait.agent] = fait.agent
                appels_associes.add(fait.agent)
            else:
                libres = [a for a in ouverts if a not in appels_associes]
                if libres:
                    association[fait.agent] = libres[-1]
                    appels_associes.add(libres[-1])
        if fait.genre == "agent_fin" and fait.get("appel") in ouverts:
            ouverts.remove(fait.get("appel"))
    return association


def _occurrences(session: SessionLue, instances: Dict[str, str]) -> List[_Occurrence]:
    faits = session.faits
    dernier = len(faits) - 1
    occurrences: List[_Occurrence] = []

    def prochain_humain(depuis: int) -> int:
        for j in range(depuis + 1, len(faits)):
            if _humain(faits[j]):
                return j
        return dernier

    for i, fait in enumerate(faits):
        if fait.genre == "skill":
            contexte = instances.get(fait.agent, fait.agent) if fait.agent else None
            occurrences.append(_Occurrence(
                "skill", fait.get("nom"), fait.get("origine", "inconnue"), fait.get("declenchement", "inconnu"),
                fait.get("sha256"), i, prochain_humain(i), contexte,
            ))
        elif fait.genre == "agent_debut" and fait.get("nom"):
            appel = fait.get("appel")
            fin = next(
                (j for j in range(i + 1, len(faits)) if faits[j].genre == "agent_fin" and faits[j].get("appel") == appel),
                dernier,
            )
            origine, sha = session.agents_connus.get(fait.get("nom"), ("inconnue", None))
            occurrence = _Occurrence("agent", fait.get("nom"), origine, "agent", sha, i, fin, appel, appel)
            occurrence.fait_fin = faits[fin] if faits[fin].genre == "agent_fin" else None
            occurrences.append(occurrence)
        elif fait.genre == "agent_selection" and fait.get("nom"):
            fin = next(
                (j - 1 for j in range(i + 1, len(faits)) if faits[j].genre in ("agent_selection", "agent_deselection")),
                dernier,
            )
            origine, sha = session.agents_connus.get(fait.get("nom"), ("inconnue", None))
            occurrences.append(_Occurrence("agent", fait.get("nom"), origine, "utilisateur", sha, i, fin, None))
    return occurrences


def _dans_contexte(fait: Fait, occurrence: _Occurrence, instances: Dict[str, str]) -> bool:
    contexte_fait = instances.get(fait.agent, fait.agent) if fait.agent else None
    return contexte_fait == occurrence.contexte


def _entree(fait: Fait, debut: Optional[datetime], evenement: str, extrait: Optional[str] = None,
            **autres: Any) -> Dict[str, Any]:
    entree: Dict[str, Any] = {"t": _secondes(debut, fait.horodatage), "e": evenement}
    entree.update({k: v for k, v in autres.items() if v not in (None, "")})
    if extrait:
        entree["extrait"] = nettoyer(extrait)
    return entree


def _mesurer(session: SessionLue, occ: _Occurrence, instances: Dict[str, str]) -> Tuple[Dict[str, int], List[Dict[str, Any]]]:
    faits = session.faits
    compteurs = {c: 0 for c in COMPTEURS}
    compteurs["invocations"] = 1
    chronologie: List[Dict[str, Any]] = []
    debut_fait = faits[occ.debut]
    chronologie.append(_entree(debut_fait, session.debut, f"{occ.type}_debut"))
    tokens_fenetre = 0
    derniere_reponse: Optional[Fait] = None

    for j in range(occ.debut + 1, occ.fin + 1):
        fait = faits[j]
        dans = _dans_contexte(fait, occ, instances)
        if fait.genre == "outil" and dans:
            compteurs["appels_outils"] += 1
            if not fait.get("succes"):
                compteurs["echecs_outils"] += 1
                chronologie.append(_entree(fait, session.debut, "outil_echec", fait.get("texte"), outil=fait.get("nom")))
            else:
                chronologie.append(_entree(fait, session.debut, "outil_ok", outil=fait.get("nom")))
        elif fait.genre == "permission" and dans and not fait.get("accordee"):
            compteurs["refus_permission"] += 1
            chronologie.append(_entree(fait, session.debut, "permission_refusee"))
        elif fait.genre == "interruption":
            compteurs["interruptions"] += 1
            chronologie.append(_entree(fait, session.debut, "interruption"))
        elif fait.genre == "erreur":
            compteurs["erreurs"] += 1
            chronologie.append(_entree(fait, session.debut, "erreur", fait.get("texte")))
        elif fait.genre == "usage" and dans:
            tokens_fenetre += int(fait.get("tokens") or 0)
        elif fait.genre == "message_assistant" and dans:
            derniere_reponse = fait
        elif _humain(fait):
            compteurs["messages_utilisateur"] += 1
            chronologie.append(_entree(fait, session.debut, "message_utilisateur", fait.get("texte")))

    if derniere_reponse is not None:
        chronologie.append(_entree(derniere_reponse, session.debut, "reponse_finale", derniere_reponse.get("texte")))

    fin = occ.fait_fin
    if fin is not None:
        compteurs["appels_outils"] = max(compteurs["appels_outils"], int(fin.get("appels_outils") or 0))
        if not fin.get("succes"):
            compteurs["erreurs"] += 1
        if fin.get("annule"):
            compteurs["interruptions"] += 1
        chronologie.append(_entree(
            fin, session.debut, "agent_echec" if not fin.get("succes") else "agent_fin",
            fin.get("texte") if not fin.get("succes") else None,
            annule=True if fin.get("annule") else None,
        ))
        # Réaction de l'utilisateur : premier message humain après la fin du sous-agent.
        reaction = next((f for f in faits[occ.fin + 1:] if _humain(f)), None)
        if reaction is not None:
            compteurs["messages_utilisateur"] += 1
            chronologie.append(_entree(reaction, session.debut, "reaction_utilisateur", reaction.get("texte")))

    chronologie.sort(key=lambda entree: entree["t"])  # tri stable : l'ordre du journal départage
    if fin is not None and fin.get("duree_ms") is not None:
        compteurs["duree_s"] = int(fin.get("duree_ms")) // 1000
    else:
        compteurs["duree_s"] = _secondes(debut_fait.horodatage, faits[occ.fin].horodatage)
    if fin is not None and fin.get("tokens") is not None:
        compteurs["tokens"] = int(fin.get("tokens"))
    else:
        compteurs["tokens"] = tokens_fenetre
    return compteurs, chronologie


def _borner(chronologie: List[Dict[str, Any]], maximum: int = CHRONOLOGIE_MAX) -> List[Dict[str, Any]]:
    if len(chronologie) <= maximum:
        return chronologie
    tete = maximum // 3
    queue = maximum - tete - 1
    omis = len(chronologie) - tete - queue
    return chronologie[:tete] + [{"e": "omis", "n": omis}] + chronologie[-queue:]


def extraire(session: SessionLue) -> Extraction:
    instances = _associer_instances(session.faits)
    groupes: Dict[Tuple[str, str], Cible] = {}
    for occ in _occurrences(session, instances):
        cle = (occ.type, occ.nom)
        if cle not in groupes:
            groupes[cle] = Cible(
                ref=f"c{len(groupes) + 1}", type=occ.type, nom=occ.nom, origine=occ.origine,
                declenchement=occ.declenchement, sha256=occ.sha256,
            )
        cible = groupes[cle]
        if cible.sha256 is None and occ.sha256:
            cible.sha256 = occ.sha256
        if cible.declenchement != occ.declenchement:
            cible.declenchement = cible.declenchement if occ.declenchement == "inconnu" else occ.declenchement
        compteurs, chronologie = _mesurer(session, occ, instances)
        for cle_compteur, valeur in compteurs.items():
            cible.compteurs[cle_compteur] += valeur
        cible.chronologie.extend(chronologie)
    for cible in groupes.values():
        cible.chronologie = _borner(cible.chronologie)

    faits = session.faits
    fins = [f for f in faits if f.genre == "fin"]
    resume = {
        "duree_min": _secondes(session.debut, session.derniere_activite) // 60,
        "messages_utilisateur": sum(1 for f in faits if _humain(f)),
        "fin": "inconnue" if not fins else ("normale" if fins[-1].get("normale") else "erreur"),
        "interruptions": sum(1 for f in faits if f.genre == "interruption"),
        "erreurs": sum(1 for f in faits if f.genre == "erreur"),
        "compactions": sum(1 for f in faits if f.genre == "compaction"),
        "lignes_illisibles": session.lignes_illisibles,
    }
    return Extraction(session.identifiant, session.debut, list(groupes.values()), resume)


def digest_borne(extraction: Extraction, extraits: bool, max_tokens: int) -> Tuple[Dict[str, Any], int]:
    """Digest réduit jusqu'à tenir dans `max_tokens` (estimation). Retourne (digest, tokens estimés).

    Réductions successives : chronologies plus courtes, puis sans extraits, puis
    moins de cibles. Les compteurs ne sont jamais retirés.
    """
    def taille(d: Dict[str, Any]) -> int:
        return estimer_tokens(json.dumps(d, ensure_ascii=False, separators=(",", ":")))

    digest = extraction.digest(extraits)
    for maximum in (CHRONOLOGIE_MAX, 20, 10, 4):
        for cible in digest["cibles"]:
            cible["chronologie"] = _borner(cible["chronologie"], maximum)
        if taille(digest) <= max_tokens:
            return digest, taille(digest)
    digest = extraction.digest(False)
    for cible in digest["cibles"]:
        cible["chronologie"] = _borner(cible["chronologie"], 4)
    while len(digest["cibles"]) > 1 and taille(digest) > max_tokens:
        digest["cibles"].pop()
    return digest, taille(digest)
