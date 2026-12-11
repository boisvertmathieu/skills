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

import hashlib
import json
import os
import re
import sqlite3
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from modele import Fait, SessionDisque, SessionLue

VERSION_OBSERVEE = "1.0.124"
LONGUEUR_TEXTE_MAX = 4000  # borne mémoire : les textes plus longs sont tronqués à la lecture

# Noms intégrés à Copilot CLI 1.0.124 (À VALIDER) : ils peuvent sortir en clair.
AGENTS_INTEGRES = ("explore", "task", "general-purpose", "code-review", "rubber-duck")
SKILLS_INTEGRES = ("customize-cloud-agent", "discover-resources", "github-pr-media", "pr-stack")

# Outils intégrés connus (À VALIDER) : masqués au modèle pendant l'analyse.
OUTILS_INTEGRES = (
    "bash", "powershell", "read_bash", "write_bash", "stop_bash", "list_bash",
    "view", "glob", "grep", "edit", "create", "apply_patch",
    "web_fetch", "web_search", "task", "skill", "sql", "store_memory",
    "ask_user", "update_todo", "fetch_copilot_cli_documentation",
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
        return (date - timedelta(minutes=decalage)).replace(tzinfo=timezone.utc)
    return date.replace(tzinfo=timezone.utc)


def racine_copilot(valeur_config: str = "") -> Path:
    if valeur_config:
        return Path(os.path.expanduser(valeur_config))
    if os.environ.get("COPILOT_HOME"):
        return Path(os.environ["COPILOT_HOME"])
    return Path.home() / ".copilot"


def _dates_index(racine: Path) -> Dict[str, Tuple[Optional[datetime], Optional[datetime]]]:
    """(created_at, updated_at) par session depuis session-store.db, en lecture seule."""
    chemin = racine / "session-store.db"
    if not chemin.is_file():
        return {}
    uri = "file:" + urllib.parse.quote(str(chemin)) + "?mode=ro"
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
    if not dossier_etat.is_dir():
        return []
    index = _dates_index(racine)
    sessions: List[SessionDisque] = []
    for dossier in sorted(dossier_etat.iterdir()):
        journal = dossier / "events.jsonl"
        if not dossier.is_dir() or not journal.is_file():
            continue
        modification = datetime.fromtimestamp(journal.stat().st_mtime, tz=timezone.utc)
        creation, mise_a_jour = index.get(dossier.name, (None, None))
        if mise_a_jour and mise_a_jour > modification:
            modification = mise_a_jour
        sessions.append(SessionDisque(dossier.name, dossier, modification, creation))
    return sessions


def _evenements(journal: Path) -> Iterator[Tuple[Optional[Dict[str, Any]], bool]]:
    """(événement, lisible) pour chaque ligne non vide du journal."""
    with open(journal, encoding="utf-8", errors="replace") as fichier:
        for ligne in fichier:
            ligne = ligne.strip()
            if not ligne:
                continue
            try:
                evenement = json.loads(ligne)
            except ValueError:
                yield None, False
                continue
            yield (evenement, True) if isinstance(evenement, dict) else (None, False)


def _texte(valeur: Any) -> str:
    return valeur[:LONGUEUR_TEXTE_MAX] if isinstance(valeur, str) else ""


def _entier(valeur: Any) -> Optional[int]:
    if isinstance(valeur, bool) or not isinstance(valeur, (int, float)):
        return None
    return max(0, int(valeur))


def _sha256_fichier(chemin: Path) -> Optional[str]:
    try:
        return hashlib.sha256(chemin.read_bytes()).hexdigest()
    except OSError:
        return None


def _sha256_skill(donnees: Dict[str, Any]) -> Optional[str]:
    contenu = donnees.get("content")
    if isinstance(contenu, str) and contenu:
        return hashlib.sha256(contenu.encode("utf-8")).hexdigest()
    chemin = donnees.get("path")
    if isinstance(chemin, str) and chemin:
        return _sha256_fichier(Path(chemin))
    return None


def _origine_skill(donnees: Dict[str, Any], nom: str) -> str:
    if donnees.get("pluginName"):
        return "plugin"
    source = donnees.get("source")
    if isinstance(source, str) and source in _SOURCE_SKILL:
        return _SOURCE_SKILL[source]
    return "integre" if nom in SKILLS_INTEGRES else "inconnue"


def resoudre_agent(racine: Path, repertoire: Optional[str], nom: str) -> Tuple[str, Optional[str]]:
    """(origine, sha256 de la définition) d'un agent, d'après les emplacements connus (À VALIDER)."""
    if ":" in nom:
        return "plugin", None
    candidats: List[Tuple[str, Path]] = []
    for base in ("agents",):
        for suffixe in (".agent.md", ".md"):
            candidats.append(("personnel", racine / base / f"{nom}{suffixe}"))
    if repertoire:
        for sous in (".github/agents", ".claude/agents"):
            for suffixe in (".agent.md", ".md"):
                candidats.append(("projet", Path(repertoire) / sous / f"{nom}{suffixe}"))
    for origine, chemin in candidats:
        if chemin.is_file():
            return origine, _sha256_fichier(chemin)
    if nom in AGENTS_INTEGRES:
        return "integre", None
    return "inconnue", None


def lire_session(session: SessionDisque, racine: Path) -> SessionLue:
    """Traduit events.jsonl en faits normalisés (modele.Fait)."""
    faits: List[Fait] = []
    illisibles = 0
    debut: Optional[datetime] = None
    derniere: Optional[datetime] = None
    repertoire: Optional[str] = None
    noms_outils: Dict[str, str] = {}

    for evenement, lisible in _evenements(session.dossier / "events.jsonl"):
        if not lisible or evenement is None:
            illisibles += 1
            continue
        if evenement.get("ephemeral") or evenement.get("checkpoint"):
            continue
        type_ = evenement.get("type")
        donnees = evenement.get("data") if isinstance(evenement.get("data"), dict) else {}
        horodatage = lire_date(evenement.get("timestamp"))
        agent = evenement.get("agentId") if isinstance(evenement.get("agentId"), str) else None
        if horodatage:
            derniere = horodatage if derniere is None or horodatage > derniere else derniere

        def ajouter(genre: str, **champs: Any) -> None:
            faits.append(Fait(genre, horodatage, agent, champs))

        if type_ == "session.start":
            debut = lire_date(donnees.get("startTime")) or horodatage
            contexte = donnees.get("context") if isinstance(donnees.get("context"), dict) else {}
            if isinstance(contexte.get("cwd"), str):
                repertoire = contexte["cwd"]
            ajouter("debut", modele=donnees.get("selectedModel"))
        elif type_ == "session.shutdown":
            ajouter("fin", normale=donnees.get("shutdownType") == "routine")
        elif type_ == "user.message":
            ajouter(
                "message_utilisateur",
                texte=_texte(donnees.get("content")),
                automatique=bool(donnees.get("isAutopilotContinuation")),
            )
        elif type_ == "assistant.message":
            ajouter("message_assistant", texte=_texte(donnees.get("content")))
        elif type_ == "skill.invoked":
            nom = str(donnees.get("name") or "").strip()
            if nom:
                ajouter(
                    "skill",
                    nom=nom,
                    origine=_origine_skill(donnees, nom),
                    declenchement=_DECLENCHEMENT.get(str(donnees.get("trigger")), "inconnu"),
                    sha256=_sha256_skill(donnees),
                )
        elif type_ == "subagent.started":
            ajouter("agent_debut", nom=str(donnees.get("agentName") or ""), appel=donnees.get("toolCallId"))
        elif type_ in ("subagent.completed", "subagent.failed"):
            ajouter(
                "agent_fin",
                nom=str(donnees.get("agentName") or ""),
                appel=donnees.get("toolCallId"),
                succes=type_ == "subagent.completed",
                annule=bool(donnees.get("cancelled")),
                duree_ms=_entier(donnees.get("durationMs")),
                tokens=_entier(donnees.get("totalTokens")),
                appels_outils=_entier(donnees.get("totalToolCalls")),
                texte=_texte(donnees.get("error")),
            )
        elif type_ == "subagent.selected":
            ajouter("agent_selection", nom=str(donnees.get("agentName") or ""))
        elif type_ == "subagent.deselected":
            ajouter("agent_deselection")
        elif type_ == "tool.execution_start":
            if isinstance(donnees.get("toolCallId"), str):
                noms_outils[donnees["toolCallId"]] = str(donnees.get("toolName") or "")
        elif type_ == "tool.execution_complete":
            erreur = donnees.get("error") if isinstance(donnees.get("error"), dict) else {}
            appel = donnees.get("toolCallId")
            ajouter(
                "outil",
                nom=noms_outils.get(appel, "") if isinstance(appel, str) else "",
                appel=appel,
                succes=donnees.get("success") is True,
                texte=_texte(erreur.get("message")),
            )
        elif type_ == "permission.completed":
            resultat = donnees.get("result") if isinstance(donnees.get("result"), dict) else {}
            genre = str(resultat.get("kind") or "")
            if genre.startswith("approved"):
                ajouter("permission", accordee=True)
            elif genre.startswith("denied"):
                ajouter("permission", accordee=False)
        elif type_ == "abort":
            ajouter("interruption")
        elif type_ == "session.error":
            ajouter("erreur", texte=_texte(donnees.get("message")))
        elif type_ == "assistant.usage":
            total = (_entier(donnees.get("inputTokens")) or 0) + (_entier(donnees.get("outputTokens")) or 0)
            ajouter("usage", tokens=total)
        elif type_ == "session.compaction_complete":
            ajouter("compaction")

    indices_fin = [i for i, f in enumerate(faits) if f.genre == "fin"]
    terminee = bool(indices_fin) and indices_fin[-1] == len(faits) - 1
    lue = SessionLue(
        identifiant=session.identifiant,
        debut=debut or session.creation,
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
        contenu = json.loads(chemin.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    serveurs = contenu.get("mcpServers") if isinstance(contenu, dict) else None
    return sorted(str(n) for n in serveurs) if isinstance(serveurs, dict) else []


def arguments_analyse(
    racine: Path,
    modele: str,
    niveau_fusion: str,
    identifiant_session: str,
    repertoire_travail: Path,
    fichier_usage: Path,
) -> List[str]:
    """Options de `copilot -p` pour une analyse sans outil, sans MCP et sans synchronisation.

    Toutes ces options figurent dans `copilot --help` 1.0.124, sauf --fusion-tier,
    présente dans le code mais absente de l'aide (À VALIDER).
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
    if modele:
        arguments += ["--model", modele]
    if modele == "fusion" and niveau_fusion:
        arguments += ["--fusion-tier", niveau_fusion]
    for nom in serveurs_mcp(racine):
        arguments += ["--disable-mcp-server", nom]
    for outil in OUTILS_INTEGRES:
        arguments.append(f"--excluded-tools={outil}")
    for famille in FAMILLES_PERMISSION:
        arguments.append(f"--deny-tool={famille}")
    return arguments


def tokens_usage(fichier_usage: Path) -> Optional[int]:
    """Total des tokens d'un fichier --usage-output-file (structure À VALIDER).

    Le fichier ventile l'usage par modèle et par agent : pour ne pas compter deux
    fois, on prend les totaux de premier niveau s'ils existent, sinon la plus
    grande somme parmi les sous-arbres de premier niveau.
    """
    try:
        contenu = json.loads(fichier_usage.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

    def nombre(valeur: Any) -> Optional[int]:
        return int(valeur) if isinstance(valeur, (int, float)) and not isinstance(valeur, bool) else None

    def somme(noeud: Any) -> Optional[int]:
        if isinstance(noeud, dict):
            direct = [nombre(noeud.get(c)) for c in ("inputTokens", "outputTokens")]
            if any(v is not None for v in direct):
                return sum(v for v in direct if v is not None)
            sous = [somme(v) for v in noeud.values()]
        elif isinstance(noeud, list):
            sous = [somme(v) for v in noeud]
        else:
            return None
        valeurs = [v for v in sous if v is not None]
        return sum(valeurs) if valeurs else None

    if not isinstance(contenu, dict):
        return None
    direct = [nombre(contenu.get(c)) for c in ("inputTokens", "outputTokens")]
    if any(v is not None for v in direct):
        return sum(v for v in direct if v is not None)
    candidats = [somme(v) for v in contenu.values()]
    candidats = [v for v in candidats if v is not None]
    return max(candidats) if candidats else None
