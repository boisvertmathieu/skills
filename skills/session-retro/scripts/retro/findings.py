"""Réponse du modèle -> constats validés.

Le modèle ne produit que des jugements (cible_id, type, catégorie, codes, sévérité,
confiance). Les identifiants, noms, empreintes, compteurs et dates sont ajoutés ici par du
code déterministe. Toute réponse qui s'écarte du schéma ou des règles est rejetée en entier.
"""

from __future__ import annotations

from datetime import datetime

from . import config as conf
from .etat import maintenant_iso
from .extracteur import INDICES_NEGATIFS, INDICES_POSITIFS, ResultatExtraction
from .modele import extraire_json
from .validation import ErreurValidation, charger_json_strict, valider_def

SCHEMA = "finding.schema.json"
CODES_BON_COUP = {"CONSERVER_PRATIQUE", "PARTAGER_PRATIQUE"}
CONFIANCE_MIN = 0.4
MAX_PAR_CIBLE = 3
INDICES_SESSION_NEGATIFS = {"ERREUR_SESSION", "FIN_ANORMALE", "TACHE_BLOQUEE"}


def lire_reponse(texte: str) -> dict:
    reponse = charger_json_strict(extraire_json(texte), taille_max=20_000)
    valider_def(reponse, SCHEMA, "reponse_modele")
    return reponse


def signaux(dossier: dict) -> tuple[set[str], set[str], set[str]]:
    """(identifiants, cibles avec signal négatif, cibles avec signal positif) d'un dossier."""
    session_negative = bool(set(dossier["session"]["indices"]) & INDICES_SESSION_NEGATIFS)
    ids, negatifs, positifs = set(), set(), set()
    for c in dossier["cibles"]:
        ids.add(c["cible_id"])
        indices = set(c["indices"])
        if indices & INDICES_NEGATIFS or c["echecs_outils"] > 0 or session_negative:
            negatifs.add(c["cible_id"])
        if indices & INDICES_POSITIFS:
            positifs.add(c["cible_id"])
    return ids, negatifs, positifs


def controler(reponse: dict, dossier: dict) -> list[dict]:
    """Règles qu'un schéma ne peut pas exprimer. Lève ErreurValidation à la première faute."""
    ids, negatifs, positifs = signaux(dossier)
    vus, par_cible = set(), {}
    for i, j in enumerate(reponse["findings"]):
        ou = f"$.findings[{i}]"
        cid = j["cible_id"]
        if cid not in ids:
            raise ErreurValidation(f"{ou}.cible_id: cible inconnue du dossier")
        cle = (cid, j["type"], j["categorie"])
        if cle in vus:
            raise ErreurValidation(f"{ou}: constat en double pour la même cible, le même type et la même catégorie")
        vus.add(cle)
        par_cible[cid] = par_cible.get(cid, 0) + 1
        if par_cible[cid] > MAX_PAR_CIBLE:
            raise ErreurValidation(f"{ou}: plus de {MAX_PAR_CIBLE} constats pour une cible")
        codes = set(j["suggestions"])
        if j["type"] == "bon_coup":
            if not codes <= CODES_BON_COUP:
                raise ErreurValidation(f"{ou}.suggestions: un bon_coup n'utilise que CONSERVER_PRATIQUE ou PARTAGER_PRATIQUE")
            if j["severite"] != "info":
                raise ErreurValidation(f"{ou}.severite: un bon_coup a la sévérité info")
            if cid not in positifs:
                raise ErreurValidation(f"{ou}: bon_coup sans indice PREMIER_ESSAI ou SANS_ECHEC")
        else:
            if codes & CODES_BON_COUP:
                raise ErreurValidation(f"{ou}.suggestions: code réservé aux bons coups")
            if j["severite"] == "info":
                raise ErreurValidation(f"{ou}.severite: info est réservé aux bons coups")
        if j["type"] == "erreur" and cid not in negatifs:
            raise ErreurValidation(f"{ou}: erreur sans aucun signal négatif dans le dossier")
    return [j for j in reponse["findings"] if j["confiance"] >= CONFIANCE_MIN]


def assembler(jugements: list[dict], extraction: ResultatExtraction, *, cle: bytes, id_session: str, dev: str,
              cfg: dict, version_skill: str, quand: datetime, repli: datetime) -> list[dict]:
    session = conf.pseudonyme(cle, "session", id_session)
    debut = maintenant_iso(extraction.debut or repli)
    fin = maintenant_iso(extraction.fin or extraction.debut or repli)
    permis = conf.noms_permis(cfg)
    constats = []
    for j in jugements:
        c = extraction.cibles[j["cible_id"]]
        identite = f"{id_session}|{c.type}|{c.nom}|{c.sha256 or ''}|{j['type']}|{j['categorie']}"
        dossier_cible = next(x for x in extraction.dossier["cibles"] if x["cible_id"] == c.cible_id)
        constat = {
            "version_schema": "1.0",
            "id_finding": conf.pseudonyme(cle, "finding", identite),
            "session": session,
            "dev": dev,
            "equipe": cfg["equipe"],
            "debut_session": debut,
            "fin_session": fin,
            "date_analyse": maintenant_iso(quand),
            "version_copilot": extraction.version_copilot,
            "version_skill": version_skill,
            "cible": {"type": c.type, "nom": c.nom, "sha256": c.sha256, "sha_statut": c.sha_statut,
                      "origine": c.origine, "declencheur": c.declencheur},
            "type": j["type"],
            "categorie": j["categorie"],
            "suggestions": list(j["suggestions"]),
            "severite": j["severite"],
            "confiance": round(float(j["confiance"]), 2),
            "indices": list(dossier_cible["indices"]),
            "compteurs": dict(extraction.compteurs[c.cible_id]),
        }
        valider_constat(constat, cfg, permis)
        constats.append(constat)
    return constats


def valider_constat(constat: dict, cfg: dict, permis: set[str] | None = None) -> None:
    valider_def(constat, SCHEMA)
    if constat["equipe"] not in cfg["equipes"]:
        raise ErreurValidation("$.equipe: équipe hors de la liste configurée")
    if constat["cible"]["nom"] not in (permis or conf.noms_permis(cfg)):
        raise ErreurValidation("$.cible.nom: nom hors catalogue")
