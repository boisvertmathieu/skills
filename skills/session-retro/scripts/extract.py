"""Extraction déterministe : compteurs exportables et indices réservés au modèle."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from definitions import Catalogue, noter_terme
from modele import Fait, SessionLue

COMPTEURS = (
    "invocations", "appels_outils", "echecs_outils", "refus_permission",
    "messages_utilisateur", "interruptions", "erreurs", "duree_s", "tokens",
)
LONGUEUR_EXTRAIT = 240
CHRONOLOGIE_MAX = 40
CIBLES_PAR_LOT = 10  # le schéma permet 20 constats par réponse
CARACTERES_PAR_TOKEN = 3.5

# Indices fermés, déduits localement des erreurs. Jamais d'argument ou de message brut.
_INDICES_ERREUR = (
    ("commande_introuvable", re.compile(
        r"command not found|commande introuvable|is not recognized as [^\r\n]{0,80}command|no such executable|"
        r"executable file not found|not found in \$?PATH|"
        r"(?:^|[\r\n])\s*(?:/[^\s:]+/)?(?:ba|da|a|z)?sh:(?:\s*\d+:)?\s*[^:\r\n]{1,120}:\s*not found\b|"
        r"\bexit(?:ed with)? (?:code|status)\s*[:=]?\s*127\b|code de sortie\s*[:=]?\s*127\b",
        re.I,
    )),
    ("acces_refuse", re.compile(
        r"permission denied|access denied|accès refusé|operation not permitted|read-only file system|"
        r"\bEACCES\b|\bEPERM\b|\bEROFS\b",
        re.I,
    )),
    ("dependance_manquante", re.compile(
        r"no module named|cannot find (?:module|package)|module not found|\bERR_MODULE_NOT_FOUND\b|"
        r"modulenotfounderror|import ?error|package [^\r\n]{1,120}? not found|"
        r"could not find a version that satisfies|no matching distribution found|missing (?:dependency|dependencies|package)",
        re.I,
    )),
    ("fichier_absent", re.compile(
        r"no such file or directory|aucun fichier ou dossier|cannot find the (?:path|file) specified|"
        r"file not found|filenotfounderror|path does not exist|\bENOENT\b",
        re.I,
    )),
    ("delai_depasse", re.compile(r"timed? out|timeout|délai dépassé|deadline exceeded|\bETIMEDOUT\b|\bETIME\b", re.I)),
    ("option_invalide", re.compile(
        r"unknown (?:option|flag)|unrecognized (?:option|arguments?|flags?)|unexpected (?:argument|flag|option)|"
        r"invalid (?:option|argument|flag)|option inconnue|flag provided but not defined|no such option",
        re.I,
    )),
    ("erreur_syntaxe", re.compile(
        r"syntax ?error|indentationerror|taberror|invalid syntax|parse error|jsondecodeerror|"
        r"invalid json|unexpected (?:token|end of json input|eof)|erreur de syntaxe",
        re.I,
    )),
    ("authentification_requise", re.compile(
        r"unauthori[sz]ed|unauthenticated|authentication (?:failed|required)|not logged in|"
        r"invalid token|expired token|token expired|"
        r"bad credentials|invalid credentials|login required|\b(?:gh|copilot)\s+auth\s+login\b|\bcopilot\s+login\b|"
        r"\b401\s+unauthorized\b|\b403\s+forbidden\b|"
        r"(?:HTTP(?:/[0-9.]+)?|status(?:\s+code)?)\s*[:=]?\s*(?:401|403)\b",
        re.I,
    )),
    ("erreur_reseau", re.compile(
        r"connection (?:refused|reset)|\bECONNREFUSED\b|\bECONNRESET\b|\bECONNABORTED\b|"
        r"\bEHOSTUNREACH\b|\bENETUNREACH\b|\bEAI_AGAIN\b|socket hang up|"
        r"could not resolve|name or service not known|temporary failure in name resolution|getaddrinfo|"
        r"\bENOTFOUND\b|certificate verify failed|unable to get local issuer certificate|"
        r"self[- ]signed certificate|network is unreachable",
        re.I,
    )),
)

# Défense en profondeur pour les extraits facultatifs ; ce n'est pas une anonymisation.
_REMPLACEMENTS: List[Tuple["re.Pattern[str]", str]] = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY[A-Z0-9 ]*-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY[A-Z0-9 ]*-----|\Z)", re.S), "[cle_privee]"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "[secret]"),
    (re.compile(r"\b(?:[sr]k_(?:live|test)|whsec)_[A-Za-z0-9_-]{10,}"), "[secret]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), "[secret]"),
    (re.compile(r"\b(?:glpat|pypi)-[A-Za-z0-9_-]{16,}"), "[secret]"),
    (re.compile(r"\b(?:npm|hf)_[A-Za-z0-9_-]{16,}"), "[secret]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "[secret]"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[secret]"),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), "[secret]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[jeton]"),
    (re.compile(r'''(?i)("(?:proxy-)?authorization\s*:\s*)[^"\r\n]+'''), r"\1[secret]"),
    (re.compile(r'''(?i)('(?:proxy-)?authorization\s*:\s*)[^'\r\n]+'''), r"\1[secret]"),
    (re.compile(r'''(?i)\b((?:proxy-)?authorization["']\s*:\s*)(?:"[^"\r\n]*"|'[^'\r\n]*')'''), r"\1[secret]"),
    (re.compile(r'''(?i)(?<![A-Za-z0-9_"'-])((?:proxy-)?authorization\s*:\s*)(?!\[secret\](?:["']|\s|$))[^\r\n]+'''), r"\1[secret]"),
    (
        re.compile(
            r'''(?i)\b((?:proxy-)?authorization\s*=\s*)'''
            r'''(?:(?:bearer|basic|token|digest|api[_-]?key|negotiate|ntlm)\s+)?(?:"[^"]*"|'[^']*'|[^\s"']+)'''
        ),
        r"\1[secret]",
    ),
    (re.compile(r'''(?i)("(?:set-)?cookie\s*:\s*)[^"\r\n]+'''), r"\1[secret]"),
    (re.compile(r'''(?i)('(?:set-)?cookie\s*:\s*)[^'\r\n]+'''), r"\1[secret]"),
    (re.compile(r'''(?i)\b((?:set-)?cookie["']\s*:\s*)(?:"[^"\r\n]*"|'[^'\r\n]*')'''), r"\1[secret]"),
    (re.compile(r'''(?i)(?<![A-Za-z0-9_"'-])((?:set-)?cookie\s*:\s*)(?!\[secret\](?:["']|\s|$))[^\r\n]+'''), r"\1[secret]"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [secret]"),
    (
        re.compile(
            r'''(?i)((?:^|[\s(])--(?:[a-z0-9_-]{1,64}[_-])?(?:(?:api|access|account|private|secret|auth|signing|ssh|encryption|'''
            r'''master|session|jwt|hmac|subscription)[_-]?key|client[_-]?secret|password|passwd|pwd|secret|token|cookie)\s+)'''
            r'''(?:"[^"]*"|'[^']*'|[^\s"']+)'''
        ),
        r"\1[secret]",
    ),
    (
        re.compile(
            r'''(?i)((?:^|[\s(])(?:-u|--user)(?:\s+|=))'''
            r'''(?:"[^"\r\n:]+:[^"\r\n]*"|'[^'\r\n:]+:[^'\r\n]*'|[^\s"':]+:[^\s"']*)'''
        ),
        r"\1[secret]",
    ),
    (
        re.compile(
            r'''(?i)(\bcurl\b[^\r\n]{0,200}?\s-u)'''
            r'''(?:"[^"\r\n:]+:[^"\r\n]*"|'[^'\r\n:]+:[^'\r\n]*'|[^\s"':]+:[^\s"']*)'''
        ),
        r"\1[secret]",
    ),
    (
        re.compile(
            r'''(?i)(\bcurl\b[^\r\n]{0,200}?\s-b\s+)'''
            r'''(?:"[^"]*"|'[^']*'|[^\s"']+)'''
        ),
        r"\1[secret]",
    ),
    (
        re.compile(
            r'''(?i)([?&#](?:sig|signature|x-amz-signature|x-amz-security-token|x-goog-signature|'''
            r'''(?:api|access|auth|client|secret)[_-]?(?:key|token|secret)|token|key|password|secret)=)[^&\s"'<>)]+'''
        ),
        r"\1[secret]",
    ),
    (
        re.compile(
            r'''(?i)(?<![A-Za-z0-9_-])((?:[A-Za-z0-9_-]{0,64}[_-])?(?:(?:api|access|account|private|secret|auth|signing|ssh|encryption|'''
            r'''master|session|jwt|hmac|subscription)[_-]?key|client[_-]?secret|password|passwd|pwd|secret|token|'''
            r'''x-api-key|cookie|mot[_ ]de[_ ]passe))'''
            r'''(["']?\s*[:=]\s*)(?!\[(?:secret|jeton|cle_privee)\](?:$|[\s"'(),;:\]}&]))'''
            r'''(?:(?:bearer|basic|token|api[_-]?key)\s+)?(?:"[^"]*"|'[^']*'|[^\s"']+)'''
        ),
        r"\1\2[secret]",
    ),
    (re.compile(r"\b([A-Za-z][A-Za-z0-9+.-]*://)[^/\s?#]+@"), r"\1[identifiants]@"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[courriel]"),
    (re.compile(r'''(?i)(?:\\|/){2}wsl(?:\.localhost|\$)(?:\\|/)[^\\/\s"'(),;:\[\]{}<>`]+(?:\\|/)(?:home|mnt(?:\\|/)[a-z](?:\\|/)Users)(?:\\|/)[^\\/\s"'(),;:\[\]{}<>`]+'''), "~"),
    (re.compile(r'''(?i)/mnt/[a-z]/Users/[^/\s"'(),;:\[\]{}<>`]+'''), "~"),
    (re.compile(r'''(?i)\b[A-Z]:(?:\\|/)Users(?:\\|/)[^\\/\s"'(),;:\[\]{}<>`]+'''), "~"),
    (re.compile(r'''(?:/home|/Users)/[^/\s"'(),;:\[\]{}<>`]+'''), "~"),
    (re.compile(r"(?<![A-Za-z0-9+/_=-])[A-Za-z0-9+/_=-]{40,}(?![A-Za-z0-9+/_=-])"), "[valeur_longue]"),
]


def nettoyer(texte: str, longueur: int = LONGUEUR_EXTRAIT) -> str:
    for motif, remplacement in _REMPLACEMENTS:
        texte = motif.sub(remplacement, texte)
    texte = " ".join(texte.split())
    return texte if len(texte) <= longueur else texte[: longueur - 1] + "…"


def estimer_tokens(texte: str) -> int:
    return int(math.ceil(len(texte) / CARACTERES_PAR_TOKEN))


def json_compact(digest: Dict[str, Any]) -> str:
    return json.dumps(digest, ensure_ascii=False, separators=(",", ":"))


@dataclass
class Cible:
    ref: str
    type: str
    nom: str
    origine: str
    declenchement: str
    compteurs: Dict[str, int] = field(default_factory=lambda: {c: 0 for c in COMPTEURS})
    signaux: Dict[str, int] = field(default_factory=dict)
    chronologie: List[Dict[str, Any]] = field(default_factory=list)
    definition: Dict[str, Any] = field(default_factory=dict)

    def digest(self, extraits: bool, maximum: int, passages: bool = True) -> Dict[str, Any]:
        # Ni le nom de la cible ni celui des outils ne sont nécessaires au classement.
        chronologie = _borner(self.chronologie, maximum)
        if not extraits:
            chronologie = [{k: v for k, v in e.items() if k != "extrait"} for e in chronologie]
        resultat = {
            "ref": self.ref, "type": self.type, "origine": self.origine, "declenchement": self.declenchement,
            "compteurs": dict(self.compteurs), "signaux": dict(self.signaux), "chronologie": chronologie,
        }
        if self.definition:
            resultat["definition"] = {k: v for k, v in self.definition.items() if passages or k != "passages"}
        return resultat


@dataclass
class Extraction:
    identifiant_session: str
    debut: Optional[datetime]
    cibles: List[Cible]
    resume_session: Dict[str, Any]

    def digest(self, extraits: bool = False) -> Dict[str, Any]:
        return {"session": dict(self.resume_session), "cibles": [c.digest(extraits, CHRONOLOGIE_MAX) for c in self.cibles]}


def _humain(fait: Fait) -> bool:
    return fait.genre == "message_utilisateur" and not fait.get("automatique")


def _secondes(a: Optional[datetime], b: Optional[datetime]) -> int:
    if a is None or b is None:
        return 0
    return max(0, int((b - a).total_seconds()))


@dataclass
class _Occurrence:
    cible: Cible
    debut: Fait
    fin: Fait
    faits: List[Fait] = field(default_factory=list)
    bilan_agent: Optional[Fait] = None
    reaction: Optional[Fait] = None
    demande: Optional[Fait] = None
    reponse: Optional[Fait] = None


def _occurrences(session: SessionLue) -> Tuple[List[_Occurrence], int]:
    """Distribue chaque fait à l'agent et au skill actifs dans son contexte, en une passe."""
    occurrences: List[_Occurrence] = []
    groupes: Dict[Tuple[str, str], Cible] = {}
    agents: Dict[str, _Occurrence] = {}
    skills: Dict[str, _Occurrence] = {}
    instances: Dict[str, str] = {}  # agentId -> toolCallId, y compris après la fin de l'appel
    libres: set = set()
    ambigus: set = set()
    non_attribues = 0
    termines: List[_Occurrence] = []
    demande: Optional[Fait] = None

    def ouvrir(fait: Fait, type_: str, origine: str, declenchement: str) -> _Occurrence:
        cle = (type_, fait.get("nom"))
        if cle not in groupes:
            groupes[cle] = Cible(f"c{len(groupes) + 1}", type_, cle[1], origine, declenchement)
        cible = groupes[cle]
        if cible.declenchement != declenchement:
            cible.declenchement = "inconnu"
        if cible.origine == "inconnue" and origine != "inconnue":
            cible.origine = origine
        elif origine != "inconnue" and cible.origine != origine:
            cible.origine = "inconnue"
        occ = _Occurrence(cible, fait, session.faits[-1])
        if fait.genre in ("skill", "agent_debut"):
            occ.demande = demande
        occurrences.append(occ)
        return occ

    def fermer_skill(contexte: str, fin: Fait) -> None:
        if contexte in skills:
            skills.pop(contexte).fin = fin

    for fait in session.faits:
        if fait.genre == "fin":
            # Une reprise ne doit pas hériter des cibles ni des réactions en attente.
            for occ in agents.values():
                occ.fin = fait
            for occ in skills.values():
                occ.fin = fait
            agents.clear()
            skills.clear()
            instances.clear()
            libres.clear()
            ambigus.clear()
            termines.clear()
            demande = None
            continue
        if fait.genre in ("agent_selection", "agent_deselection"):
            fermer_skill("", fait)
            termines.clear()
            if "" in agents:
                agents.pop("").fin = fait
            if fait.genre == "agent_selection" and fait.get("nom"):
                origine = session.agents_connus.get(fait.get("nom"), "inconnue")
                agents[""] = ouvrir(fait, "agent", origine, "utilisateur")
            continue
        if fait.genre == "agent_debut" and fait.get("nom"):
            origine = session.agents_connus.get(fait.get("nom"), "inconnue")
            occ = ouvrir(fait, "agent", origine, "agent")
            appel = fait.get("appel")
            instance = fait.get("instance")
            if appel:
                agents[appel] = occ
                # Réserver aussi l'identifiant direct, même si son premier fait arrive en retard.
                instances[appel] = appel
                if instance and instance != appel:
                    instances[instance] = appel
                else:
                    libres.add(appel)
            continue
        if fait.genre == "agent_fin":
            appel = fait.get("appel")
            instance = fait.get("instance")
            cle_agent = None
            if appel and appel in agents:
                cle_agent = appel
            elif appel and instances.get(appel) in agents:
                cle_agent = instances[appel]
            elif instance and instances.get(instance) in agents:
                cle_agent = instances[instance]
            elif len(libres) == 1:
                ident = instance or appel
                if not ident or (ident not in instances and ident not in ambigus):
                    seul = next(iter(libres))
                    nom_fin = fait.get("nom")
                    if not nom_fin or agents[seul].cible.nom == nom_fin:
                        cle_agent = seul
                        if ident:
                            instances[ident] = cle_agent
            if cle_agent is not None:
                fermer_skill(cle_agent, fait)
                occ = agents.pop(cle_agent)
                occ.fin = occ.bilan_agent = fait
                termines.append(occ)
                libres.discard(cle_agent)
            continue
        if _humain(fait):
            demande = fait
            # Une réaction collective ne prouve rien sur un sous-agent en particulier.
            if len(termines) == 1:
                termines[0].reaction = fait
            termines.clear()
            if "" in skills:
                occ = skills.pop("")
                occ.fin = fait
                occ.faits.append(fait)
            if "" in agents:
                agents[""].faits.append(fait)
            continue

        contexte = ""  # agent principal
        if fait.agent:
            if fait.agent in agents:
                contexte = fait.agent
                libres.discard(contexte)
            elif instances.get(fait.agent) in agents:
                contexte = instances[fait.agent]
            elif len(libres) == 1 and fait.agent not in ambigus and fait.agent not in instances:
                contexte = instances[fait.agent] = libres.pop()
            else:
                # Ne jamais choisir arbitrairement entre plusieurs agents parallèles.
                ambigus.add(fait.agent)
                non_attribues += 1
                contexte = "?" + fait.agent
        if fait.genre == "skill":
            fermer_skill(contexte, fait)
            if contexte == "":
                termines.clear()
            skills[contexte] = ouvrir(fait, "skill", fait.get("origine", "inconnue"), fait.get("declenchement", "inconnu"))
        else:
            if fait.genre == "message_assistant":
                # Filtrer les tours d'outils et retenir la dernière réponse sans relire les faits.
                texte = fait.get("a_texte")
                if texte is None:
                    texte = "texte" not in fait.champs or bool((fait.get("texte") or "").strip())
                if not texte:
                    continue
                if contexte in agents:
                    agents[contexte].reponse = fait
                if contexte in skills:
                    skills[contexte].reponse = fait
            if contexte in agents:
                agents[contexte].faits.append(fait)
            if contexte in skills:
                skills[contexte].faits.append(fait)
    return occurrences, non_attribues


def _mesurer(occ: _Occurrence, debut: Optional[datetime], outils: Dict[str, str], extraits: bool,
             termes: Optional[Set[Tuple[str, str]]] = None) -> None:
    cible = occ.cible
    compteurs, signaux = cible.compteurs, cible.signaux

    def signal(nom: str) -> None:
        signaux[nom] = signaux.get(nom, 0) + 1

    dernier_t = _secondes(debut, occ.debut.horodatage)

    def noter(fait: Fait, genre: str, texte: bool = False, outil: Optional[str] = None) -> None:
        nonlocal dernier_t
        t = _secondes(debut, fait.horodatage) if fait.horodatage is not None else dernier_t
        dernier_t = t
        entree = {"t": t, "e": genre}
        if outil:
            entree["outil"] = outil
        if texte and fait.get("texte"):
            if genre in ("erreur", "outil_echec", "agent_echec"):
                for indice, motif in _INDICES_ERREUR:
                    if motif.search(fait.get("texte")):
                        entree["indice"] = indice
                        signal(indice)
                        if termes is not None:
                            noter_terme(termes, indice, fait.get("texte"))
                        break
            if extraits:
                entree["extrait"] = nettoyer(fait.get("texte"))
        cible.chronologie.append(entree)

    compteurs["invocations"] += 1
    if extraits and occ.demande and occ.demande.get("texte"):
        noter(occ.demande, "demande_initiale", True)
    noter(occ.debut, f"{cible.type}_debut")
    appels = tokens = serie = 0
    dernier_echec = None
    fin_dernier_echec = 0
    reponse_recue = False
    # Le total déclaré par un sous-agent ne renseigne pas le succès de ses outils.
    # Relier succès et issue avant de regrouper les invocations de même nom.
    fin = occ.bilan_agent
    issue = fin if occ.debut.genre == "agent_debut" else occ.reponse
    if fin and (not fin.get("succes") or fin.get("annule")):
        issue = None
    outil_avec_issue = False
    reprise = 0
    for fait in occ.faits:
        if fait is issue:
            issue = None
        if fait.genre == "outil":
            appels += 1
            nom = fait.get("nom")
            outil = outils.get(nom)
            if nom and not outil:
                outil = outils[nom] = f"o{len(outils) + 1}"
            succes = fait.get("succes")
            if dernier_echec and fait.get("rang_debut", fin_dernier_echec) < fin_dernier_echec:
                # Lancé avant de connaître le résultat précédent : ce n'est pas une reprise.
                serie, dernier_echec = 0, None
            if succes is False:
                reprise = 0
                compteurs["echecs_outils"] += 1
                serie = serie + 1 if outil and outil == dernier_echec else 1
                dernier_echec = outil
                fin_dernier_echec = fait.get("rang_fin", 0)
                signaux["serie_echecs_max"] = max(serie, signaux.get("serie_echecs_max", 0))
                noter(fait, "outil_echec", True, outil=outil)
            else:
                if succes is True:
                    avant_issue = bool(issue and (not issue.get("rang") or fait.get("rang_fin", 0) <= issue.get("rang")))
                    outil_avec_issue |= avant_issue
                    if outil and outil == dernier_echec:
                        signal("reprises_reussies")
                        reprise = serie if avant_issue else 0
                    noter(fait, "outil_ok", outil=outil)
                else:
                    signal("outils_indetermines")
                    noter(fait, "outil_indetermine", outil=outil)
                serie, dernier_echec = 0, None
        elif fait.genre == "permission" and not fait.get("accordee"):
            reprise = 0
            compteurs["refus_permission"] += 1
            noter(fait, "permission_refusee")
        elif fait.genre == "interruption":
            reprise = 0
            compteurs["interruptions"] += 1
            if fait.get("utilisateur"):
                signal("interruptions_utilisateur")
            noter(fait, "interruption")
        elif fait.genre == "erreur":
            reprise = 0
            compteurs["erreurs"] += 1
            noter(fait, "erreur", True)
        elif fait.genre == "usage":
            tokens += fait.get("tokens") or 0
        elif fait.genre == "message_assistant":
            reponse_recue = True
            if fait is occ.reponse:
                signal("reponses_finales")
                noter(fait, "reponse_finale", True)
        elif _humain(fait):
            serie, dernier_echec = 0, None
            compteurs["messages_utilisateur"] += 1
            noter(fait, "reaction_utilisateur" if reponse_recue else "message_utilisateur", True)
            reponse_recue = False

    duree = _secondes(occ.debut.horodatage, occ.fin.horodatage)
    if fin:
        appels = max(appels, fin.get("appels_outils") or 0)
        if fin.get("duree_ms") is not None:
            duree = fin.get("duree_ms") // 1000
        if fin.get("tokens") is not None:
            tokens = fin.get("tokens")
        if fin.get("annule"):
            compteurs["interruptions"] += 1
            signal("agents_annules")
            noter(fin, "agent_annule")
        elif fin.get("succes"):
            signal("agents_termines")
            noter(fin, "agent_fin")
        else:
            compteurs["erreurs"] += 1
            signal("agents_echoues")
            noter(fin, "agent_echec", True)
    elif occ.debut.genre == "agent_debut":
        signal("agents_sans_fin")
    if outil_avec_issue:
        signal("issues_avec_outil_reussi")
    if reprise:
        signal("reprises_avec_issue")
        if reprise >= 2:
            signal("boucles_resolues")
    if occ.reaction:
        compteurs["messages_utilisateur"] += 1
        termine = fin and fin.get("succes") and not fin.get("annule")
        noter(occ.reaction, "reaction_utilisateur" if termine else "message_utilisateur", True)
    compteurs["appels_outils"] += appels
    compteurs["tokens"] += tokens
    compteurs["duree_s"] += duree


def _borner(chronologie: List[Dict[str, Any]], maximum: int) -> List[Dict[str, Any]]:
    """Préserve les indices rares, puis le contexte récent, même après plusieurs réductions."""
    if len(chronologie) <= maximum:
        return chronologie
    evenements = [e for e in chronologie if e["e"] != "omis"]
    total = len(evenements) + sum(e["n"] for e in chronologie if e["e"] == "omis")
    derniers: Dict[str, int] = {}
    for i, e in enumerate(evenements):
        genre = e["e"]
        if genre in ("reaction_utilisateur", "message_utilisateur") and genre in derniers:
            # Préférer l'événement portant un extrait s'il existe.
            if e.get("extrait") or not evenements[derniers[genre]].get("extrait"):
                derniers[genre] = i
        else:
            derniers[genre] = i
    priorites = ("agent_echec", "permission_refusee", "outil_echec", "erreur", "agent_annule", "interruption",
                 "reaction_utilisateur", "message_utilisateur", "agent_fin", "reponse_finale", "demande_initiale", "outil_ok")
    indices = list(dict.fromkeys([derniers[e] for e in priorites if e in derniers] + [0]))
    gardes = set(indices[:maximum - 1])
    for i in reversed(range(len(evenements))):
        if len(gardes) == maximum - 1:
            break
        gardes.add(i)
    return [evenements[i] for i in sorted(gardes)] + [{"e": "omis", "n": total - len(gardes)}]


def extraire(session: SessionLue, extraits: bool = False, catalogue: Optional[Catalogue] = None) -> Extraction:
    occurrences, non_attribues = _occurrences(session)
    groupes: Dict[str, Cible] = {}
    outils: Dict[str, str] = {}
    debuts: Dict[str, List[Fait]] = {}
    termes: Dict[str, Set[Tuple[str, str]]] = {}
    for occ in occurrences:
        ref = occ.cible.ref
        if ref not in groupes:
            groupes[ref] = occ.cible
            if catalogue is not None:
                debuts[ref], termes[ref] = [], set()
        if catalogue is not None:
            debuts[ref].append(occ.debut)
        _mesurer(occ, session.debut, outils, extraits, termes.get(ref))
    for cible in groupes.values():
        if catalogue is not None:
            cible.definition = catalogue.resumer(cible, debuts[cible.ref], termes[cible.ref], nettoyer)
        cible.chronologie.sort(key=lambda entree: entree["t"])
        cible.chronologie = _borner(cible.chronologie, CHRONOLOGIE_MAX)

    faits = session.faits
    fin = faits[-1] if session.terminee and faits and faits[-1].genre == "fin" else None
    resume = {
        "duree_min": _secondes(session.debut, session.derniere_activite) // 60,
        "messages_utilisateur": sum(1 for f in faits if _humain(f)),
        "fin": "inconnue" if not fin else ("normale" if fin.get("normale") else "erreur"),
        "interruptions": sum(1 for f in faits if f.genre == "interruption"),
        "erreurs": sum(1 for f in faits if f.genre == "erreur"),
        "compactions": sum(1 for f in faits if f.genre == "compaction"),
        "lignes_illisibles": session.lignes_illisibles,
        "faits_sans_agent_identifie": non_attribues,
    }
    return Extraction(session.identifiant, session.debut, list(groupes.values()), resume)


class BudgetInsuffisant(ValueError):
    pass


def digests_bornes(extraction: Extraction, extraits: bool, max_tokens: int,
                   max_octets: int) -> List[Tuple[Dict[str, Any], int]]:
    """Planifie tous les lots avant le premier appel. Aucune cible n'est supprimée."""
    lots: List[Tuple[Dict[str, Any], int]] = []

    def ajouter(cibles: List[Cible]) -> None:
        variantes = [(extraits, n, True) for n in (CHRONOLOGIE_MAX, 20, 10, 4)]
        if any("passages" in c.definition for c in cibles):
            variantes.append((extraits, 4, False))
        if extraits:
            variantes.append((False, 4, False))
        for inclure, maximum, passages in variantes:
            digest = {"session": extraction.resume_session, "cibles": [c.digest(inclure, maximum, passages) for c in cibles]}
            texte = json_compact(digest)
            taille = estimer_tokens(texte)
            if taille <= max_tokens and len(texte.encode("utf-8")) <= max_octets:
                lots.append((digest, taille))
                return
        if len(cibles) <= 1:
            raise BudgetInsuffisant("budget de résumé insuffisant pour une cible")
        milieu = len(cibles) // 2
        ajouter(cibles[:milieu])
        ajouter(cibles[milieu:])

    if not extraction.cibles:
        ajouter([])
    for i in range(0, len(extraction.cibles), CIBLES_PAR_LOT):
        ajouter(extraction.cibles[i:i + CIBLES_PAR_LOT])
    return lots
