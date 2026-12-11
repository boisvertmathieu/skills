"""Extracteur déterministe : une session normalisée -> un dossier de métadonnées.

Le dossier ne contient que des énumérations fermées, des nombres et des booléens
(voir schema/dossier.schema.json). Les noms, empreintes et provenances des cibles restent
dans le contexte local (`ContexteCible`) et ne sont jamais envoyés au modèle.

Attribution :
- fil d'exécution : principal, ou sous-agent (via parentToolCallId, sinon agentId) ;
- cible « agent » : le sous-agent du fil, sinon l'agent choisi par /agent, sinon « principal » ;
- cible « skill » : active dans son fil depuis son invocation jusqu'au prochain message de
  l'utilisateur (fil principal) ou la fin du sous-agent.
Un même appel d'outil compte donc pour l'agent du fil et pour chaque skill actif.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import copilot_format as fmt

VERSION_DOSSIER = "1.0"
MAX_CIBLES = 12

CATEGORIES_OUTIL = ["shell", "lecture", "ecriture", "recherche", "web", "delegation", "skill",
                    "interaction", "suivi", "memoire", "mcp", "autre"]
CATEGORIES_ERREUR = ["permission_refusee", "introuvable", "delai_depasse", "syntaxe", "commande_echouee",
                     "reseau", "limite_taux", "contexte_depasse", "annule", "autre"]
INDICES_NEGATIFS = {"ECHECS_REPETES", "TAUX_ECHEC_ELEVE", "PERMISSION_REFUSEE", "INVOCATION_ECHOUEE",
                    "INVOCATION_ANNULEE", "CORRECTION_UTILISATEUR", "INTERRUPTION_UTILISATEUR",
                    "RELANCES_MULTIPLES"}
INDICES_POSITIFS = {"PREMIER_ESSAI", "SANS_ECHEC"}
INDICES_CIBLE = sorted(INDICES_NEGATIFS | INDICES_POSITIFS | {"AUCUN_OUTIL", "DUREE_ELEVEE", "TOKENS_ELEVES"})
INDICES_SESSION = ["ERREUR_SESSION", "FIN_ANORMALE", "TACHE_BLOQUEE", "COMPACTION", "INTERRUPTION"]

SEUIL_DUREE_MS = 15 * 60 * 1000
SEUIL_TOKENS = 200_000

# Heuristique locale (À VALIDER) : un message de l'utilisateur qui corrige l'agent.
# Le texte n'est lu qu'ici, en mémoire ; seul le compte sort.
_RE_CORRECTION = re.compile(
    r"^\s*(non\b|nope\b|no\b|stop\b|arr[eê]te|annule|recommence)"
    r"|c'?est (faux|pas (ça|ca|correct|bon|ce que))|(ça|ca) (ne )?(marche|fonctionne) (toujours )?pas"
    r"|tu t'?es tromp|mauvais(e)? (fichier|r[ée]ponse|approche)|pas ce que je"
    r"|\bwrong\b|that'?s not (it|right|what)|doesn'?t work|not what i|\brevert\b|\bundo\b",
    re.IGNORECASE,
)

_REGLES_ERREUR = [
    ("permission_refusee", r"permission|denied|not allowed|refus|forbidden|EACCES|EPERM|\b403\b"),
    ("limite_taux", r"rate.?limit|too many requests|\b429\b|quota"),
    ("contexte_depasse", r"context (length|window)|too long|token limit|max(imum)? tokens"),
    ("delai_depasse", r"timed? ?out|ETIMEDOUT|deadline|d[ée]lai"),
    ("introuvable", r"not found|no such file|ENOENT|does not exist|introuvable|cannot find|\b404\b"),
    ("reseau", r"ECONNREFUSED|ECONNRESET|ENOTFOUND|getaddrinfo|network|socket|connection (refused|reset)|unreachable"),
    ("syntaxe", r"syntax|parse error|unexpected token|invalid (json|yaml|argument)|malformed"),
    ("annule", r"cancel|abort|interrupt"),
]
_REGLES_ERREUR_RE = [(c, re.compile(m, re.IGNORECASE)) for c, m in _REGLES_ERREUR]


def categoriser_erreur(code: str | None, message: str, code_sortie: int | None) -> str:
    texte = f"{code or ''} {message or ''}"[:2000]
    for categorie, motif in _REGLES_ERREUR_RE:
        if motif.search(texte):
            return categorie
    if code_sortie not in (None, 0):
        return "commande_echouee"
    return "autre"


def est_correction(texte: str) -> bool:
    return bool(_RE_CORRECTION.search(texte[:500]))


@dataclass
class ContexteCible:
    """Ce que le code local sait d'une cible ; jamais envoyé au modèle."""

    cible_id: str
    type: str
    nom: str
    sha256: str | None
    sha_statut: str
    origine: str
    declencheur: str


@dataclass
class _Cible:
    type: str
    nom: str
    sha256: str | None
    sha_statut: str
    origine: str
    declencheur: str
    invocations: int = 0
    appels_outils: int = 0
    echecs_outils: int = 0
    outils_appels: Counter = field(default_factory=Counter)
    outils_echecs: Counter = field(default_factory=Counter)
    erreurs: Counter = field(default_factory=Counter)
    permissions_demandees: int = 0
    permissions_refusees: int = 0
    relances_apres_echec: int = 0
    echecs_consecutifs_max: int = 0
    duree_ms: int = 0
    tokens_usage: int = 0
    tokens_declares: int = 0
    issue: str = "inconnue"
    dernier_outil: str = "aucun"
    corrections_utilisateur: int = 0
    interruptions: int = 0
    _consecutifs: int = 0
    _dernier_echec_cat: str | None = None
    _ordre: int = 0

    @property
    def tokens(self) -> int:
        return max(self.tokens_usage, self.tokens_declares)

    def indices(self) -> list[str]:
        ind = set()
        if self.echecs_consecutifs_max >= 3:
            ind.add("ECHECS_REPETES")
        if self.appels_outils >= 5 and self.echecs_outils / self.appels_outils >= 0.3:
            ind.add("TAUX_ECHEC_ELEVE")
        if self.permissions_refusees:
            ind.add("PERMISSION_REFUSEE")
        if self.issue == "echec":
            ind.add("INVOCATION_ECHOUEE")
        if self.issue == "annule":
            ind.add("INVOCATION_ANNULEE")
        if self.corrections_utilisateur:
            ind.add("CORRECTION_UTILISATEUR")
        if self.interruptions:
            ind.add("INTERRUPTION_UTILISATEUR")
        if self.relances_apres_echec >= 3:
            ind.add("RELANCES_MULTIPLES")
        if self.appels_outils == 0:
            ind.add("AUCUN_OUTIL")
        if self.duree_ms >= SEUIL_DUREE_MS:
            ind.add("DUREE_ELEVEE")
        if self.tokens >= SEUIL_TOKENS:
            ind.add("TOKENS_ELEVES")
        propre = (self.echecs_outils == 0 and self.corrections_utilisateur == 0 and self.interruptions == 0
                  and self.permissions_refusees == 0 and self.issue not in ("echec", "annule"))
        if propre and self.invocations >= 1:
            ind.add("PREMIER_ESSAI")
        if propre and self.appels_outils >= 3:
            ind.add("SANS_ECHEC")
        return sorted(ind)


@dataclass
class ResultatExtraction:
    dossier: dict
    cibles: dict[str, ContexteCible]
    debut: object
    fin: object
    version_copilot: str | None
    compteurs: dict[str, dict]


def extraire(session: fmt.SessionLue, home: Path, *, catalogue: set[str], agents_integres: set[str],
             inclure_principal: bool = True) -> ResultatExtraction:
    cibles: dict[tuple, _Cible] = {}
    appels: dict[str, dict] = {}          # toolCallId -> {categorie, cles}
    sous_agents: dict[str, tuple] = {}    # toolCallId du sous-agent -> clé de cible
    sous_agents_actifs: list[str] = []
    agent_vers_appel: dict[str, str] = {}
    skills_actifs: dict[str | None, list[tuple]] = {}
    debuts_skill: dict[tuple, object] = {}   # (fil, clé) -> horodatage d'invocation
    permissions: dict[str, list[tuple]] = {}
    agent_choisi: tuple | None = None
    tour_actives: set[tuple] = set()
    sess = Counter()
    erreurs_session: Counter = Counter()
    fin_type = "inconnue"
    tache = "inconnue"
    premier_message_vu = False

    def cible(type_: str, nom: str, sha: str | None = None, *, origine="inconnue", declencheur="inconnu",
              sha_statut="introuvable") -> tuple:
        cle = (type_, nom, sha)
        if cle not in cibles:
            cibles[cle] = _Cible(type_, nom, sha, sha_statut, origine, declencheur, _ordre=len(cibles))
        return cle

    def cible_agent(nom: str, declencheur: str) -> tuple:
        if nom in agents_integres:
            return cible("agent", nom, None, origine="integre", declencheur=declencheur, sha_statut="integre")
        chemin, origine = fmt.chercher_fichier_agent(nom, session.cwd, home)
        sha = fmt.sha256_fichier(chemin) if chemin else None
        return cible("agent", nom, sha, origine=origine, declencheur=declencheur,
                     sha_statut="fichier_actuel" if sha else "introuvable")

    def principal() -> tuple:
        return cible("agent", "principal", None, origine="integre", declencheur="defaut", sha_statut="integre")

    def fermer_skills(f: str | None, quand) -> None:
        for c in skills_actifs.pop(f, []):
            debut = debuts_skill.pop((f, c), None)
            if debut is not None and quand is not None and quand >= debut:
                cibles[c].duree_ms += int((quand - debut).total_seconds() * 1000)

    def fil(evt: fmt.Evt) -> str | None:
        parent = evt.d.get("parent")
        if parent and parent in sous_agents:
            return parent
        if evt.agent:
            if evt.agent in agent_vers_appel:
                return agent_vers_appel[evt.agent]
            if sous_agents_actifs:  # À VALIDER : agentId -> dernier sous-agent actif
                agent_vers_appel[evt.agent] = sous_agents_actifs[-1]
                return sous_agents_actifs[-1]
        return None

    def cles_du_fil(f: str | None) -> list[tuple]:
        if f is not None:
            agent = sous_agents.get(f)
        else:
            agent = agent_choisi or (principal() if inclure_principal else None)
        cles = [agent] if agent else []
        cles.extend(c for c in skills_actifs.get(f, []) if c not in cles)
        return cles

    for evt in session.evenements:
        g = evt.genre
        if g == "message_utilisateur":
            if evt.d.get("automatique"):
                continue
            sess["tours_utilisateur"] += 1
            if premier_message_vu and est_correction(evt.d.get("texte", "")):
                sess["corrections_utilisateur"] += 1
                for c in tour_actives:
                    cibles[c].corrections_utilisateur += 1
            premier_message_vu = True
            tour_actives = set()
            fermer_skills(None, evt.ts)
        elif g == "outil_debut":
            f = fil(evt)
            cles = cles_du_fil(f)
            categorie = evt.d.get("categorie") or "autre"
            if evt.d.get("id_appel"):
                appels[evt.d["id_appel"]] = {"categorie": categorie, "cles": cles}
            for c in cles:
                x = cibles[c]
                if x._dernier_echec_cat == categorie:
                    x.relances_apres_echec += 1
                x.appels_outils += 1
                x.outils_appels[categorie] += 1
                tour_actives.add(c)
        elif g == "outil_fin":
            appel = appels.get(evt.d.get("id_appel") or "")
            cles = appel["cles"] if appel else cles_du_fil(fil(evt))
            categorie = appel["categorie"] if appel else "autre"
            for c in cles:
                x = cibles[c]
                if evt.d.get("succes"):
                    x._consecutifs = 0
                    x._dernier_echec_cat = None
                    x.dernier_outil = "succes"
                else:
                    x.echecs_outils += 1
                    x.outils_echecs[categorie] += 1
                    x.erreurs[categoriser_erreur(evt.d.get("code"), evt.d.get("message", ""),
                                                 evt.d.get("code_sortie"))] += 1
                    x._consecutifs += 1
                    x.echecs_consecutifs_max = max(x.echecs_consecutifs_max, x._consecutifs)
                    x._dernier_echec_cat = categorie
                    x.dernier_outil = "echec"
        elif g == "skill":
            nom = evt.d.get("nom") or ""
            if not nom:
                continue
            sha = evt.d.get("sha256")
            c = cible("skill", nom, sha, origine=evt.d.get("origine", "inconnue"),
                      declencheur=evt.d.get("declencheur", "inconnu"),
                      sha_statut="contenu_session" if sha else "introuvable")
            cibles[c].invocations += 1
            f = fil(evt)
            actifs = skills_actifs.setdefault(f, [])
            if c not in actifs:
                actifs.append(c)
                debuts_skill[(f, c)] = evt.ts
            tour_actives.add(c)
        elif g == "sous_agent_debut":
            nom = evt.d.get("nom") or ""
            id_appel = evt.d.get("id_appel")
            if not nom or not id_appel:
                continue
            c = cible_agent(nom, "delegation")
            cibles[c].invocations += 1
            sous_agents[id_appel] = c
            sous_agents_actifs.append(id_appel)
            tour_actives.add(c)
        elif g == "sous_agent_fin":
            id_appel = evt.d.get("id_appel") or ""
            c = sous_agents.get(id_appel)
            if c is None:
                continue
            x = cibles[c]
            x.duree_ms += evt.d.get("duree_ms") or 0
            x.tokens_declares += evt.d.get("tokens") or 0
            if not evt.d.get("succes"):
                x.issue = "echec"
            elif evt.d.get("annule") and x.issue != "echec":
                x.issue = "annule"
            elif x.issue == "inconnue":
                x.issue = "reussite"
            if id_appel in sous_agents_actifs:
                sous_agents_actifs.remove(id_appel)
            fermer_skills(id_appel, evt.ts)
        elif g == "agent_choisi":
            nom = evt.d.get("nom") or ""
            if nom:
                agent_choisi = cible_agent(nom, "selection")
                cibles[agent_choisi].invocations += 1
        elif g == "agent_retire":
            agent_choisi = None
        elif g == "permission_demandee":
            cles = cles_du_fil(fil(evt))
            if evt.d.get("id_requete"):
                permissions[evt.d["id_requete"]] = cles
            for c in cles:
                cibles[c].permissions_demandees += 1
        elif g == "permission_reponse":
            if not evt.d.get("refus"):
                continue
            cles = permissions.get(evt.d.get("id_requete") or "")
            if cles is None:
                appel = appels.get(evt.d.get("id_appel") or "")
                cles = appel["cles"] if appel else cles_du_fil(fil(evt))
            for c in cles:
                cibles[c].permissions_refusees += 1
        elif g == "usage":
            for c in cles_du_fil(fil(evt))[:1]:
                cibles[c].tokens_usage += evt.d.get("tokens") or 0
            sess["tokens"] += evt.d.get("tokens") or 0
        elif g == "erreur_session":
            erreurs_session[_categorie_erreur_session(evt.d.get("type_erreur", ""), evt.d.get("message", ""),
                                                      evt.d.get("code_http"))] += 1
        elif g == "interruption":
            sess["interruptions"] += 1
            for c in tour_actives:
                cibles[c].interruptions += 1
        elif g == "compaction":
            sess["compactions"] += 1
        elif g == "tache":
            tache = evt.d.get("resultat", "inconnue")
        elif g == "fin":
            fin_type = "normale" if evt.d.get("normale") else "erreur"
        elif g == "echec_modele":
            sess["echecs_modele"] += 1

    for f in list(skills_actifs):
        fermer_skills(f, session.derniere_activite)
    duree_session = 0
    if session.debut and session.derniere_activite:
        duree_session = max(0, int((session.derniere_activite - session.debut).total_seconds() * 1000))
    cle_principal = ("agent", "principal", None)
    if cle_principal in cibles:
        cibles[cle_principal].duree_ms = duree_session
        cibles[cle_principal].invocations = max(1, cibles[cle_principal].invocations)
        if cibles[cle_principal].appels_outils == 0 and sess["tours_utilisateur"] == 0:
            del cibles[cle_principal]

    retenues = sorted(cibles.values(), key=lambda x: (-(x.appels_outils + x.invocations), x._ordre))[:MAX_CIBLES]
    retenues.sort(key=lambda x: x._ordre)

    contexte: dict[str, ContexteCible] = {}
    dossier_cibles = []
    compteurs = {}
    for i, x in enumerate(retenues, start=1):
        cid = f"c{i}"
        nom = x.nom if (x.nom in catalogue or x.nom in agents_integres or x.nom == "principal") else "hors_catalogue"
        contexte[cid] = ContexteCible(cid, x.type, nom, x.sha256, x.sha_statut, x.origine, x.declencheur)
        indices = x.indices()
        outils = {cat: {"appels": x.outils_appels[cat], "echecs": x.outils_echecs[cat]}
                  for cat in CATEGORIES_OUTIL if x.outils_appels[cat] or x.outils_echecs[cat]}
        entree = {
            "cible_id": cid, "type": x.type, "origine": x.origine, "declencheur": x.declencheur,
            "invocations": x.invocations, "appels_outils": x.appels_outils, "echecs_outils": x.echecs_outils,
            "outils": outils, "erreurs": {k: v for k, v in sorted(x.erreurs.items()) if v},
            "permissions_demandees": x.permissions_demandees, "permissions_refusees": x.permissions_refusees,
            "relances_apres_echec": x.relances_apres_echec, "echecs_consecutifs_max": x.echecs_consecutifs_max,
            "corrections_utilisateur": x.corrections_utilisateur, "interruptions": x.interruptions,
            "duree_ms": x.duree_ms, "tokens": x.tokens, "issue": x.issue, "dernier_outil": x.dernier_outil,
            "indices": indices,
        }
        dossier_cibles.append(entree)
        compteurs[cid] = {k: entree[k] for k in (
            "invocations", "appels_outils", "echecs_outils", "permissions_demandees", "permissions_refusees",
            "relances_apres_echec", "echecs_consecutifs_max", "corrections_utilisateur", "interruptions",
            "duree_ms", "tokens")}

    ind_session = set()
    if erreurs_session:
        ind_session.add("ERREUR_SESSION")
    if fin_type == "erreur":
        ind_session.add("FIN_ANORMALE")
    if tache == "bloquee":
        ind_session.add("TACHE_BLOQUEE")
    if sess["compactions"]:
        ind_session.add("COMPACTION")
    if sess["interruptions"]:
        ind_session.add("INTERRUPTION")
    dossier = {
        "version": VERSION_DOSSIER,
        "session": {
            "duree_ms": duree_session, "tours_utilisateur": sess["tours_utilisateur"],
            "corrections_utilisateur": sess["corrections_utilisateur"], "interruptions": sess["interruptions"],
            "compactions": sess["compactions"], "echecs_modele": sess["echecs_modele"],
            "erreurs": {k: v for k, v in sorted(erreurs_session.items()) if v},
            "fin": fin_type, "tache": tache, "tokens": sess["tokens"], "indices": sorted(ind_session),
        },
        "cibles": dossier_cibles,
    }
    for cid in compteurs:
        compteurs[cid]["tours_utilisateur_session"] = sess["tours_utilisateur"]
        compteurs[cid]["compactions_session"] = sess["compactions"]
    return ResultatExtraction(dossier, contexte, session.debut, session.derniere_activite,
                              session.version_copilot, compteurs)


def _categorie_erreur_session(type_erreur: str, message: str, code_http: int | None) -> str:
    correspondances = {"rate_limit": "limite_taux", "quota": "limite_taux", "context_limit": "contexte_depasse",
                       "authentication": "permission_refusee", "authorization": "permission_refusee",
                       "policy": "permission_refusee"}
    if type_erreur in correspondances:
        return correspondances[type_erreur]
    return categoriser_erreur(type_erreur, message, None)
