"""Lecture du format de session de GitHub Copilot CLI : SEUL module qui le connaît.

Le format n'est pas documenté. Ce module suit ce qu'expose Copilot CLI 1.0.124
(aide intégrée `copilot help sessions` et types générés du SDK,
copilot-sdk/generated/session-events.d.ts). Tout ce qui suit est À VALIDER sur
un échantillon réel ; voir references/format-copilot.md.

Disposition observée (À VALIDER) :
    $COPILOT_HOME (défaut ~/.copilot)
      session-state/<id>/events.jsonl   journal d'événements, un objet JSON par ligne
      session-state/<id>/workspace.yaml métadonnées (non lu ici)
      session-state/<id>/session.db     base SQL propre à l'agent (non lue ici)
      session-store.db                  index de recherche ; seules les colonnes
                                        sessions.id, created_at et updated_at sont lues
      mcp-config.json                   serveurs MCP de l'utilisateur (noms seulement)
      agents/, skills/                  définitions personnelles

Enveloppe d'un événement (À VALIDER) :
    {"type": "...", "data": {...}, "id": "<uuid>", "timestamp": "<ISO 8601>",
     "parentId": "<uuid>|null", "agentId": "<sous-agent>"?, "ephemeral": bool?,
     "checkpoint": bool?}

Le module ne fait que lire : il n'écrit jamais dans $COPILOT_HOME.
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from definitions import empreinte
from modele import Fait, SessionDisque, SessionLue

VERSION_OBSERVEE = "1.0.124"
LONGUEUR_TEXTE_MAX = 4000  # borne mémoire : les textes plus longs sont tronqués à la lecture

# Noms intégrés à Copilot CLI 1.0.124 (À VALIDER) : ils peuvent sortir en clair.
AGENTS_INTEGRES = ("explore", "task", "general-purpose", "code-review", "rubber-duck")
SKILLS_INTEGRES = ("customize-cloud-agent", "discover-resources", "github-pr-media", "pr-stack")

# Outils intégrés connus (À VALIDER) : masqués au modèle pendant l'analyse.
OUTILS_INTEGRES = (
    "bash", "powershell", "read_bash", "write_bash", "stop_bash", "list_bash",
    "read_powershell", "write_powershell", "stop_powershell", "list_powershell",
    "view", "glob", "grep", "edit", "create", "apply_patch",
    "web_fetch", "web_search", "task", "list_agents", "read_agent", "write_agent",
    "skill", "sql", "store_memory", "ask_user", "update_todo",
    "fetch_copilot_cli_documentation",
)
# Règles --deny-tool couvrant chaque famille de permission (copilot help permissions).
FAMILLES_PERMISSION = ("shell", "write", "read", "url", "memory")

_SOURCE_SKILL = {
    "project": "projet",
    "inherited": "projet",
    "personal-copilot": "personnel",
    "personal-agents": "personnel",
    "custom": "personnel",
    "plugin": "plugin",
    "builtin": "integre",
    "sdk": "integre",
    "remote": "distant",
}
_DECLENCHEMENT = {
    "user-invoked": "utilisateur",
    "agent-invoked": "agent",
    "context-load": "contexte",
}

_DATE_ISO = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:?\d{2})?$"
)


def lire_date(valeur: Any) -> Optional[datetime]:
    """ISO 8601 (avec Z, fraction variable) ou millisecondes Unix -> datetime UTC."""
    if isinstance(valeur, (int, float)) and not isinstance(valeur, bool):
        try:
            return datetime.fromtimestamp(valeur / 1000.0, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(valeur, str):
        return None
    m = _DATE_ISO.match(valeur.strip())
    if not m:
        return None
    annee, mois, jour, heure, minute, seconde, fraction, fuseau = m.groups()
    micro = int((fraction or "0").ljust(6, "0")[:6])
    try:
        date = datetime(int(annee), int(mois), int(jour), int(heure), int(minute), int(seconde), micro)
    except ValueError:
        return None
    if fuseau and fuseau != "Z":
        signe = 1 if fuseau[0] == "+" else -1
        chiffres = fuseau[1:].replace(":", "")
        decalage = signe * (int(chiffres[:2]) * 60 + int(chiffres[2:]))
        if abs(decalage) >= 1440 or int(chiffres[2:]) >= 60:
            return None
        try:
            return (date - timedelta(minutes=decalage)).replace(tzinfo=timezone.utc)
        except OverflowError:
            return None
    return date.replace(tzinfo=timezone.utc)


def racine_copilot(valeur_config: str = "") -> Path:
    if valeur_config.strip():
        return Path(os.path.expanduser(valeur_config.strip()))
    env_home = os.environ.get("COPILOT_HOME", "").strip()
    if env_home:
        return Path(os.path.expanduser(env_home))
    return Path.home() / ".copilot"


def _dates_index(racine: Path) -> Dict[str, Tuple[Optional[datetime], Optional[datetime]]]:
    """(created_at, updated_at) par session depuis session-store.db, en lecture seule."""
    chemin = racine / "session-store.db"
    try:
        if not chemin.is_file():
            return {}
    except OSError:
        return {}
    uri = "file:" + urllib.parse.quote(chemin.as_posix()) + "?mode=ro"
    try:
        connexion = sqlite3.connect(uri, uri=True, timeout=2)
    except sqlite3.Error:
        return {}
    try:
        lignes = connexion.execute("SELECT id, created_at, updated_at FROM sessions").fetchall()
    except sqlite3.Error:
        return {}
    finally:
        connexion.close()
    return {str(i): (lire_date(c), lire_date(u)) for i, c, u in lignes if i}


def lister_sessions(racine: Path) -> List[SessionDisque]:
    """Sessions présentes sur disque. Le dossier fait foi ; l'index sert aux dates."""
    dossier_etat = racine / "session-state"
    try:
        if not dossier_etat.is_dir():
            return []
        entrees = sorted(dossier_etat.iterdir())
    except OSError:
        return []
    index = _dates_index(racine)
    sessions: List[SessionDisque] = []
    for dossier in entrees:
        try:
            journal = dossier / "events.jsonl"
            if not dossier.is_dir() or not journal.is_file():
                continue
            modification = datetime.fromtimestamp(journal.stat().st_mtime, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            continue
        creation, mise_a_jour = index.get(dossier.name, (None, None))
        if mise_a_jour and mise_a_jour > modification:
            modification = mise_a_jour
        sessions.append(SessionDisque(dossier.name, dossier, modification, creation))
    return sessions


def _evenements(journal: Path) -> Iterator[Tuple[Optional[Dict[str, Any]], bool]]:
    """(événement, lisible) pour chaque ligne non vide du journal."""
    with open(journal, encoding="utf-8-sig", errors="replace") as fichier:
        for ligne in fichier:
            ligne = ligne.strip()
            if not ligne:
                continue
            try:
                evenement = json.loads(ligne)
            except (ValueError, RecursionError):
                yield None, False
                continue
            yield (evenement, True) if isinstance(evenement, dict) else (None, False)


def _texte(valeur: Any) -> str:
    return valeur[:LONGUEUR_TEXTE_MAX] if isinstance(valeur, str) else ""


def _texte_contenu(valeur: Any) -> str:
    """Extrait le texte d'un champ content (chaîne ou liste de blocs structurés)."""
    if isinstance(valeur, str):
        return valeur[:LONGUEUR_TEXTE_MAX]
    if isinstance(valeur, list):
        morceaux: List[str] = []
        total = 0
        for bloc in valeur:
            if isinstance(bloc, str):
                fragment = bloc
            elif isinstance(bloc, dict) and bloc.get("type", "text") in ("text", "output_text", "input_text"):
                fragment = bloc.get("text") if isinstance(bloc.get("text"), str) else ""
            else:
                continue
            if not fragment:
                continue
            reste = LONGUEUR_TEXTE_MAX - total
            if reste <= 0:
                break
            morceaux.append(fragment[:reste])
            total += len(morceaux[-1])
        return "\n".join(morceaux)[:LONGUEUR_TEXTE_MAX]
    return ""


def _id_non_vide(valeur: Any) -> Optional[str]:
    if isinstance(valeur, str):
        propre = valeur.strip()
        return propre[:256] if propre else None
    return None


def _texte_erreur(valeur: Any) -> str:
    if isinstance(valeur, str):
        return _texte(valeur)
    if isinstance(valeur, dict):
        return _texte(valeur.get("message")) or _texte(valeur.get("code"))
    return ""


def _texte_resultat_echec(valeur: Any) -> str:
    if isinstance(valeur, str):
        return _texte(valeur)
    if isinstance(valeur, dict):
        return (
            _texte_contenu(valeur.get("content"))
            or _texte_contenu(valeur.get("detailedContent"))
            or _texte_erreur(valeur.get("error"))
        )
    return ""


def _entier(valeur: Any) -> Optional[int]:
    if type(valeur) is int or (isinstance(valeur, float) and math.isfinite(valeur)):
        return max(0, int(valeur))
    return None


def _origine_skill(donnees: Dict[str, Any], nom: str) -> str:
    if donnees.get("pluginName"):
        return "plugin"
    source = donnees.get("source")
    if isinstance(source, str):
        cle = source.strip().lower().replace("_", "-")
        if cle in _SOURCE_SKILL:
            return _SOURCE_SKILL[cle]
    return "integre" if nom.lower() in SKILLS_INTEGRES else "inconnue"


def _declenchement_skill(donnees: Dict[str, Any]) -> str:
    brut = donnees.get("trigger")
    if isinstance(brut, str):
        cle = brut.strip().lower().replace("_", "-")
        return _DECLENCHEMENT.get(cle, "inconnu")
    return "inconnu"


def _nom_agent(donnees: Dict[str, Any]) -> str:
    return (
        _texte(donnees.get("agentName")).strip()
        or _texte(donnees.get("agentType")).strip()
        or _texte(donnees.get("name")).strip()
    )


def _decision_permission(donnees: Dict[str, Any]) -> Optional[bool]:
    resultat = donnees.get("result")
    if isinstance(resultat, dict):
        brut = resultat.get("kind") or resultat.get("decision")
    elif isinstance(resultat, str):
        brut = resultat
    else:
        brut = None
    if not brut:
        brut = donnees.get("kind") or donnees.get("decision")
    if not isinstance(brut, str):
        return None
    genre = brut.strip().lower()
    if genre.startswith(("approved", "allow")):
        return True
    if genre.startswith(("denied", "deny", "reject")):
        return False
    return None


def _dossiers_projet(repertoire: str, max_niveaux: int = 8) -> List[Path]:
    """Remonte depuis cwd jusqu'à la racine Git (.git) ou quelques niveaux, sans lire de contenu."""
    try:
        maison = Path.home()
    except RuntimeError:
        maison = None
    courant = Path(repertoire)
    dossiers: List[Path] = []
    for _ in range(max_niveaux):
        if maison is not None and courant == maison:
            try:
                if (courant / ".git").exists():
                    dossiers.append(courant)
            except (OSError, ValueError):
                pass
            break
        dossiers.append(courant)
        try:
            if (courant / ".git").exists():
                break
        except (OSError, ValueError):
            break
        parent = courant.parent
        if parent == courant:
            break
        courant = parent
    return dossiers


def resoudre_agent(racine: Path, repertoire: Optional[str], nom: str) -> str:
    """Origine probable : seule la présence du fichier est vérifiée, jamais son contenu."""
    if ":" in nom:
        return "plugin"
    if nom in (".", "..") or not re.fullmatch(r"[\w.-]{1,128}", nom):
        return "inconnue"
    candidats: List[Tuple[str, Path]] = []
    for base in ("agents",):
        for suffixe in (".agent.md", ".md"):
            candidats.append(("personnel", racine / base / f"{nom}{suffixe}"))
    if repertoire:
        for dossier_projet in _dossiers_projet(repertoire):
            for sous in (".github/agents", ".claude/agents"):
                for suffixe in (".agent.md", ".md"):
                    candidats.append(("projet", dossier_projet / sous / f"{nom}{suffixe}"))
    for origine, chemin in candidats:
        try:
            if chemin.is_file():
                return origine
        except (OSError, ValueError):
            continue
    return "integre" if nom.lower() in AGENTS_INTEGRES else "inconnue"


def lire_session(session: SessionDisque, racine: Path, extraits: bool = False) -> SessionLue:
    """Traduit events.jsonl en faits normalisés (modele.Fait)."""
    faits: List[Fait] = []
    illisibles = 0
    debut: Optional[datetime] = None
    premier_horodatage: Optional[datetime] = None
    derniere: Optional[datetime] = None
    repertoire: Optional[str] = None
    outils_en_cours: Dict[str, Fait] = {}
    terminee = False
    horodatage = None

    for rang, (evenement, lisible) in enumerate(_evenements(session.dossier / "events.jsonl"), 1):
        if not lisible or evenement is None:
            illisibles += 1
            # Une ligne encore en cours d'écriture peut appartenir à une reprise.
            terminee = False
            horodatage = None
            continue
        if evenement.get("ephemeral") or evenement.get("checkpoint"):
            continue
        type_ = evenement.get("type")
        # Même une reprise non traduite en fait invalide la fermeture précédente.
        terminee = type_ == "session.shutdown"
        donnees = evenement.get("data") if isinstance(evenement.get("data"), dict) else {}
        horodatage = lire_date(evenement.get("timestamp"))
        agent = (
            _id_non_vide(evenement.get("agentId"))
            or _id_non_vide(evenement.get("subagentRunId"))
            or _id_non_vide(donnees.get("parentToolCallId"))
            or (
                None
                if isinstance(type_, str) and type_.startswith("subagent.")
                else (_id_non_vide(donnees.get("agentId")) or _id_non_vide(donnees.get("subagentRunId")))
            )
        )
        if horodatage:
            if premier_horodatage is None or horodatage < premier_horodatage:
                premier_horodatage = horodatage
            derniere = horodatage if derniere is None or horodatage > derniere else derniere

        def ajouter(genre: str, **champs: Any) -> Fait:
            fait = Fait(genre, horodatage, agent, champs)
            faits.append(fait)
            return fait

        if type_ == "session.start":
            debut_evt = lire_date(donnees.get("startTime")) or horodatage
            if debut is None and debut_evt is not None:
                debut = debut_evt
            contexte = donnees.get("context") if isinstance(donnees.get("context"), dict) else {}
            if isinstance(contexte.get("cwd"), str):
                repertoire = contexte["cwd"]
            ajouter("debut", modele=donnees.get("selectedModel"))
        elif type_ == "session.shutdown":
            outils_en_cours.clear()
            ajouter("fin", normale=donnees.get("shutdownType") == "routine")
        elif type_ == "user.message":
            ajouter(
                "message_utilisateur",
                texte=_texte_contenu(donnees.get("content")) if extraits else "",
                automatique=bool(donnees.get("isAutopilotContinuation")),
            )
        elif type_ == "assistant.message":
            contenu = _texte_contenu(donnees.get("content"))
            a_texte = bool(contenu.strip()) if "content" in donnees else not bool(donnees.get("toolRequests"))
            ajouter("message_assistant", texte=contenu if extraits else "", a_texte=a_texte, rang=rang)
        elif type_ == "skill.invoked":
            nom = _texte(donnees.get("name")).strip() or _texte(donnees.get("skillName")).strip()
            if nom:
                ajouter(
                    "skill",
                    nom=nom,
                    origine=_origine_skill(donnees, nom),
                    declenchement=_declenchement_skill(donnees),
                    chemin_declare=_texte(donnees.get("path")),
                    empreinte=empreinte(donnees.get("content")),
                )
        elif type_ == "subagent.started":
            instance = _id_non_vide(donnees.get("agentId")) or _id_non_vide(donnees.get("subagentRunId")) or ""
            appel = (
                _id_non_vide(donnees.get("toolCallId"))
                or instance
                or _id_non_vide(evenement.get("agentId"))
                or _id_non_vide(evenement.get("subagentRunId"))
                or ""
            )
            ajouter(
                "agent_debut",
                nom=_nom_agent(donnees),
                appel=appel,
                instance=instance,
            )
        elif type_ in ("subagent.completed", "subagent.failed"):
            instance = _id_non_vide(donnees.get("agentId")) or _id_non_vide(donnees.get("subagentRunId")) or ""
            appel = (
                _id_non_vide(donnees.get("toolCallId"))
                or instance
                or _id_non_vide(evenement.get("agentId"))
                or _id_non_vide(evenement.get("subagentRunId"))
                or ""
            )
            ajouter(
                "agent_fin",
                rang=rang,
                nom=_nom_agent(donnees),
                appel=appel,
                instance=instance,
                succes=type_ == "subagent.completed",
                annule=bool(donnees.get("cancelled")),
                duree_ms=_entier(donnees.get("durationMs")),
                tokens=_tokens_dict(donnees),
                appels_outils=_entier(donnees.get("totalToolCalls")),
                texte=_texte_erreur(donnees.get("error")),
            )
        elif type_ == "subagent.selected":
            ajouter("agent_selection", nom=_nom_agent(donnees))
        elif type_ == "subagent.deselected":
            ajouter("agent_deselection")
        elif type_ == "tool.execution_start":
            appel = _texte(donnees.get("toolCallId"))
            if appel:
                # Réserver la place au lancement : le skill actif peut changer avant la fin.
                outils_en_cours[appel] = ajouter(
                    "outil", nom=_texte(donnees.get("toolName")), appel=appel, rang_debut=rang, succes=None, texte="",
                )
        elif type_ in ("tool.execution_complete", "tool.execution_end"):
            appel = _texte(donnees.get("toolCallId"))
            nom_outil = _texte(donnees.get("toolName"))
            outil = outils_en_cours.pop(appel, None)
            if outil is None:
                outil = ajouter("outil", nom=nom_outil, appel=appel)
            elif nom_outil and not outil.champs.get("nom"):
                outil.champs["nom"] = nom_outil
            outil.agent = outil.agent or agent
            succes = donnees.get("success") if isinstance(donnees.get("success"), bool) else None
            texte_err = _texte_erreur(donnees.get("error"))
            if succes is None:
                if isinstance(donnees.get("isError"), bool):
                    succes = not donnees["isError"]
                elif isinstance(donnees.get("result"), dict) and isinstance(donnees["result"].get("isError"), bool):
                    succes = not donnees["result"]["isError"]
                elif texte_err.strip():
                    succes = False
                elif isinstance(donnees.get("status"), str):
                    statut_outil = donnees["status"].strip().lower()
                    if statut_outil in ("failed", "error"):
                        succes = False
                    elif statut_outil in ("success", "succeeded"):
                        succes = True
            if not texte_err and succes is False:
                texte_err = _texte_resultat_echec(donnees.get("result"))
            outil.champs.update(
                rang_fin=rang,
                succes=succes,
                texte=texte_err,
            )
        elif type_ == "permission.completed":
            accordee = _decision_permission(donnees)
            if accordee is not None:
                ajouter("permission", accordee=accordee)
        elif type_ == "abort":
            ajouter("interruption", utilisateur=donnees.get("reason") == "user_initiated")
        elif type_ == "session.error":
            texte_err = (
                _texte(donnees.get("message")).strip()
                or _texte_erreur(donnees.get("error")).strip()
                or _texte(donnees.get("errorType")).strip()
            )
            ajouter("erreur", texte=texte_err)
        elif type_ == "assistant.usage":
            total = _tokens_dict(donnees)
            ajouter("usage", tokens=total if total is not None else 0)
        elif type_ == "session.compaction_complete":
            ajouter("compaction")

    if horodatage is None and session.derniere_modification:
        # Ne pas conclure à l'inactivité sur la date d'une ancienne fermeture.
        derniere = session.derniere_modification
    lue = SessionLue(
        identifiant=session.identifiant,
        debut=debut or session.creation or premier_horodatage,
        derniere_activite=derniere or session.derniere_modification,
        terminee=terminee,
        repertoire_travail=repertoire,
        faits=faits,
        lignes_illisibles=illisibles,
    )
    for fait in faits:
        if fait.genre in ("agent_debut", "agent_selection") and fait.get("nom") and fait.get("nom") not in lue.agents_connus:
            lue.agents_connus[fait.get("nom")] = resoudre_agent(racine, repertoire, fait.get("nom"))
    return lue


def serveurs_mcp(racine: Path) -> List[str]:
    """Noms des serveurs MCP configurés par l'utilisateur, pour les désactiver pendant l'analyse."""
    chemin = racine / "mcp-config.json"
    try:
        contenu = json.loads(chemin.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    serveurs = contenu.get("mcpServers") if isinstance(contenu, dict) else None
    return sorted(str(n) for n in serveurs) if isinstance(serveurs, dict) else []


def normaliser_modele(modele: str) -> str:
    """Normalise « fusion » en minuscules tout en préservant la casse des autres modèles."""
    propre = modele.strip()
    return "fusion" if propre.lower() == "fusion" else propre


def arguments_analyse(
    racine: Path,
    modele: str,
    niveau_fusion: str,
    identifiant_session: str,
    repertoire_travail: Path,
    fichier_usage: Path,
    *,
    option_fusion: str = "--fusion-tier",
) -> List[str]:
    """Options de `copilot -p` pour une analyse sans outil, sans MCP et sans synchronisation.

    Toutes ces options figurent dans `copilot --help` 1.0.124, sauf --fusion-tier,
    présente dans le code mais absente de l'aide (À VALIDER ; repli sur --effort
    géré par llm.py si la version du CLI ne reconnaît pas --fusion-tier).
    """
    arguments = [
        "--silent",
        "--no-color",
        "--stream", "off",
        "--session-id", identifiant_session,
        "-C", str(repertoire_travail),
        "--no-custom-instructions",
        "--no-ask-user",
        "--disable-builtin-mcps",
        "--disallow-temp-dir",
        "--sync-session=off",
        "--usage-output-file", str(fichier_usage),
    ]
    modele_norm = normaliser_modele(modele)
    niveau_norm = niveau_fusion.strip().lower()
    if modele_norm:
        arguments += ["--model", modele_norm]
    if modele_norm == "fusion" and niveau_norm:
        arguments += [option_fusion, niveau_norm]
    for nom in serveurs_mcp(racine):
        arguments += ["--disable-mcp-server", nom]
    for outil in OUTILS_INTEGRES:
        arguments.append(f"--excluded-tools={outil}")
    for famille in FAMILLES_PERMISSION:
        arguments.append(f"--deny-tool={famille}")
    return arguments


def _tokens_direct(noeud: Dict[str, Any]) -> Optional[int]:
    for paires in (
        ("inputTokens", "outputTokens"),
        ("input_tokens", "output_tokens"),
        ("promptTokens", "completionTokens"),
        ("prompt_tokens", "completion_tokens"),
    ):
        valeurs = [_entier(noeud.get(c)) for c in paires]
        if any(v is not None for v in valeurs):
            return sum(v for v in valeurs if v is not None)
    for cle in ("totalTokens", "total_tokens"):
        valeur = _entier(noeud.get(cle))
        if valeur is not None:
            return valeur
    return None


def _tokens_dict(noeud: Dict[str, Any]) -> Optional[int]:
    direct = _tokens_direct(noeud)
    if direct is not None:
        return direct
    imbrique = noeud.get("usage")
    if isinstance(imbrique, dict):
        return _tokens_direct(imbrique)
    return None


def tokens_usage(fichier_usage: Path) -> Optional[int]:
    """Total des tokens d'un fichier --usage-output-file (structure À VALIDER).

    Le fichier ventile l'usage par modèle et par agent : pour ne pas compter deux
    fois, on prend les totaux de premier niveau s'ils existent, sinon la plus
    grande somme parmi les sous-arbres de premier niveau.
    """
    try:
        contenu = json.loads(fichier_usage.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None

    def somme(noeud: Any) -> Optional[int]:
        if isinstance(noeud, dict):
            direct = _tokens_dict(noeud)
            if direct is not None:
                return direct
            sous = [somme(v) for v in noeud.values()]
        elif isinstance(noeud, list):
            sous = [somme(v) for v in noeud]
        else:
            return None
        valeurs = [v for v in sous if v is not None]
        return sum(valeurs) if valeurs else None

    if not isinstance(contenu, dict):
        return None
    direct = _tokens_dict(contenu)
    if direct is not None:
        return direct
    candidats = [somme(v) for v in contenu.values()]
    candidats = [v for v in candidats if v is not None]
    return max(candidats) if candidats else None
