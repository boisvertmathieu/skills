"""Lecture du format disque de GitHub Copilot CLI.

C'est le SEUL module qui connaît ce format. Le reste du code manipule les
événements normalisés (`Evt`) et les sessions lues (`SessionLue`) définis ici.
Si une version de Copilot CLI change son format, on ne modifie que ce fichier.

Sources :
- Observé (Copilot CLI 1.0.124, lancé dans un $COPILOT_HOME vide) :
  session-state/<id>/workspace.yaml (id, cwd, client_name, created_at, updated_at…),
  session-state/<id>/checkpoints/, files/, research/, et session-state/.session-operation-locks/.
- Documenté par `copilot help sessions` / `copilot help config` (1.0.124) :
  events.jsonl (journal d'événements), plan.md, session.db (base de l'outil sql de
  l'agent), session-store.db (index de recherche des sessions), agents/ et skills/.
- Déduit du schéma public `dist/generated/session-events.d.ts` du paquet npm
  @github/copilot-sdk 1.0.34 : enveloppe {id, timestamp, parentId, type, data,
  agentId?, checkpoint?, ephemeral?} et champs des événements lus ci-dessous.

À VALIDER sur un poste réel : la présence et le contenu exact des événements dans
events.jsonl (aucun journal réel n'a pu être observé, faute d'authentification),
la correspondance entre `agentId` et le `toolCallId` d'un sous-agent, les noms des
outils intégrés (`CATEGORIES_OUTILS`) et le fait que session-store.db ne contienne
rien d'utile qui manque à events.jsonl (il n'est pas lu).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

FICHIER_EVENEMENTS = "events.jsonl"
FICHIER_WORKSPACE = "workspace.yaml"
RE_ID_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
RE_NOM_AGENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")

# Noms d'outils de Copilot CLI regroupés par catégorie fermée. À VALIDER : la liste des
# outils intégrés évolue d'une version à l'autre ; un outil inconnu tombe dans « autre ».
CATEGORIES_OUTILS: dict[str, frozenset[str]] = {
    "shell": frozenset({"bash", "powershell", "local_shell", "shell", "write_bash", "read_bash",
                        "stop_bash", "list_bash", "write_powershell", "read_powershell",
                        "stop_powershell", "list_powershell"}),
    "lecture": frozenset({"view", "read", "read_file", "show_file"}),
    "ecriture": frozenset({"edit", "create", "write", "str_replace", "str_replace_editor",
                           "apply_patch", "write_file", "multi_edit", "insert"}),
    "recherche": frozenset({"grep", "glob", "search", "rg", "find", "search_code", "list_dir", "lsp"}),
    "web": frozenset({"web_fetch", "fetch", "web_search", "url"}),
    "delegation": frozenset({"task", "agent", "run_subagent", "read_agent", "list_agents", "write_agent"}),
    "skill": frozenset({"skill"}),
    "interaction": frozenset({"ask_user"}),
    "suivi": frozenset({"report_intent", "update_todo", "todo", "sql", "think", "exit_plan_mode"}),
    "memoire": frozenset({"store_memory", "memory", "vote_memory"}),
}

# Provenance d'un skill (champ data.source de skill.invoked) -> origine normalisée.
ORIGINES_SKILL = {
    "project": "projet", "inherited": "projet", "personal-copilot": "personnel",
    "personal-agents": "personnel", "plugin": "plugin", "custom": "autre",
    "builtin": "integre", "sdk": "integre", "mcp": "mcp",
}
DECLENCHEURS_SKILL = {"user-invoked": "utilisateur", "agent-invoked": "agent", "context-load": "contexte"}

# Résultat d'une demande de permission (data.result.kind de permission.completed).
REFUS_PERMISSION = {
    "denied-by-rules": "regle",
    "denied-no-approval-rule-and-could-not-request-from-user": "sans_approbation",
    "denied-interactively-by-user": "utilisateur",
    "denied-by-content-exclusion-policy": "politique",
    "denied-by-permission-request-hook": "hook",
    "cancelled": "annule",
}


@dataclass
class RefSession:
    """Une session trouvée sur disque, pas encore lue."""

    id: str
    evenements: Path
    workspace: Path | None
    mtime: float
    taille: int


@dataclass
class Evt:
    """Événement normalisé, indépendant du format disque.

    genre : debut, reprise, fin, message_utilisateur, outil_debut, outil_fin, skill,
    sous_agent_debut, sous_agent_fin, agent_choisi, agent_retire, permission_demandee,
    permission_reponse, usage, erreur_session, interruption, compaction, tache, echec_modele.
    agent : identifiant d'instance de sous-agent (None pour le fil principal).
    d : champs propres au genre (voir `_normaliser`). Les rares champs texte
    (`message`, `texte`) ne servent qu'à des calculs locaux et ne sortent jamais d'ici
    autrement que sous forme d'énumérations ou de nombres.
    """

    genre: str
    ts: datetime | None
    agent: str | None
    d: dict = field(default_factory=dict)


@dataclass
class SessionLue:
    id: str
    cwd: str | None
    version_copilot: str | None
    debut: datetime | None
    derniere_activite: datetime | None
    fin_enregistree: bool
    evenements: list[Evt]
    lignes_invalides: int
    types_inconnus: int
    mtime: float
    taille: int


def copilot_home(explicite: str | None = None) -> Path:
    if explicite:
        return Path(os.path.expanduser(explicite))
    env = os.environ.get("COPILOT_HOME")
    return Path(env) if env else Path.home() / ".copilot"


def lister_sessions(home: Path) -> list[RefSession]:
    """Sessions de `home/session-state` : dossiers <id>/events.jsonl, ou ancien format <id>.jsonl."""
    racine = home / "session-state"
    if not racine.is_dir():
        return []
    refs: list[RefSession] = []
    for entree in sorted(racine.iterdir()):
        if entree.name.startswith("."):  # .session-operation-locks, fichiers de verrou
            continue
        try:
            if entree.is_dir():
                ev = entree / FICHIER_EVENEMENTS
                if not ev.is_file() or not RE_ID_SESSION.fullmatch(entree.name):
                    continue
                ws = entree / FICHIER_WORKSPACE
                st = ev.stat()
                refs.append(RefSession(entree.name, ev, ws if ws.is_file() else None, st.st_mtime, st.st_size))
            elif entree.suffix == ".jsonl" and entree.is_file() and RE_ID_SESSION.fullmatch(entree.stem):
                st = entree.stat()
                refs.append(RefSession(entree.stem, entree, None, st.st_mtime, st.st_size))
        except OSError:
            continue
    return refs


def lire_workspace(chemin: Path | None) -> dict[str, str]:
    """Lecture minimale de workspace.yaml (clés de premier niveau), sans dépendance YAML."""
    sortie: dict[str, str] = {}
    if chemin is None:
        return sortie
    try:
        texte = chemin.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return sortie
    for ligne in texte.splitlines():
        if not ligne or ligne[0] in " \t#-" or ":" not in ligne:
            continue
        cle, _, valeur = ligne.partition(":")
        sortie[cle.strip()] = valeur.strip().strip("'\"")
    return sortie


def lire_session(ref: RefSession) -> SessionLue:
    """Lit et normalise une session. Tolérant : ligne tronquée ou type inconnu ne lèvent rien."""
    evenements: list[Evt] = []
    invalides = inconnus = 0
    debut = derniere = None
    version = None
    cwd = None
    derniere_significative = None
    try:
        fh = ref.evenements.open("r", encoding="utf-8", errors="replace")
    except OSError:
        fh = None
    if fh is not None:
        with fh:
            for ligne in fh:
                ligne = ligne.strip()
                if not ligne:
                    continue
                try:
                    brut = json.loads(ligne)
                except ValueError:
                    invalides += 1  # ligne tronquée (session en cours d'écriture, arrêt brutal)
                    continue
                if not isinstance(brut, dict) or not isinstance(brut.get("type"), str):
                    invalides += 1
                    continue
                evt = _normaliser(brut)
                if evt is None:
                    if brut.get("type") not in _TYPES_IGNORES and not brut.get("checkpoint"):
                        inconnus += 1
                    continue
                evenements.append(evt)
                if evt.ts is not None:
                    debut = debut or evt.ts
                    derniere = evt.ts
                if evt.genre == "debut":
                    version = evt.d.get("version_copilot") or version
                    cwd = evt.d.get("cwd") or cwd
                    debut = evt.d.get("debut") or debut
                derniere_significative = evt.genre
    workspace = lire_workspace(ref.workspace)
    cwd = cwd or workspace.get("cwd") or None
    maj = _date(workspace.get("updated_at"))
    if maj and (derniere is None or maj > derniere):
        derniere = maj
    return SessionLue(
        id=ref.id, cwd=cwd, version_copilot=version, debut=debut, derniere_activite=derniere,
        fin_enregistree=derniere_significative == "fin", evenements=evenements,
        lignes_invalides=invalides, types_inconnus=inconnus, mtime=ref.mtime, taille=ref.taille,
    )


def est_terminee(session: SessionLue, maintenant: datetime, inactivite_heures: float) -> bool:
    """Terminée si le dernier événement est session.shutdown, ou sans activité depuis N heures."""
    if session.fin_enregistree:
        return True
    reference = datetime.fromtimestamp(session.mtime, tz=timezone.utc)
    if session.derniere_activite and session.derniere_activite > reference:
        reference = session.derniere_activite
    return (maintenant - reference).total_seconds() >= inactivite_heures * 3600


def categorie_outil(nom: str | None, mcp: bool) -> str:
    if mcp:
        return "mcp"
    nom = (nom or "").lower()
    for categorie, noms in CATEGORIES_OUTILS.items():
        if nom in noms:
            return categorie
    return "autre"


def chercher_fichier_agent(nom: str, cwd: str | None, home: Path) -> tuple[Path | None, str]:
    """Fichier d'un agent personnalisé et son origine (personnel, projet, plugin), selon
    `copilot help agents` : ~/.copilot/agents/, puis .github/agents/ et .claude/agents/ du
    dossier de départ et de ses parents jusqu'à la racine du dépôt. Plugins : <plugin>:<fichier>."""
    if not RE_NOM_AGENT.fullmatch(nom):
        return None, "inconnue"
    if ":" in nom:  # À VALIDER : disposition des agents de plugins installés
        plugin, fichier = nom.split(":", 1)
        base = home / "installed-plugins"
        if base.is_dir() and plugin and fichier:
            for motif in (f"**/{plugin}/**/agents/{fichier}.agent.md", f"**/{plugin}/**/agents/{fichier}.md"):
                for chemin in sorted(base.glob(motif))[:1]:
                    return chemin, "plugin"
        return None, "plugin"
    noms = (f"{nom}.agent.md", f"{nom}.md")
    for n in noms:
        chemin = home / "agents" / n
        if chemin.is_file():
            return chemin, "personnel"
    if cwd:
        try:
            depart = Path(cwd)
            maison = Path.home()
            for dossier in (depart, *depart.parents):
                for sous in (".github/agents", ".claude/agents"):
                    for n in noms:
                        chemin = dossier / sous / n
                        if chemin.is_file():
                            return chemin, "projet"
                if (dossier / ".git").exists() or dossier == maison:
                    break
        except OSError:
            pass
    return None, "inconnue"


def serveurs_mcp_utilisateur(home: Path) -> list[str]:
    """Noms des serveurs MCP de l'utilisateur ($COPILOT_HOME/mcp-config.json, clé mcpServers),
    pour les désactiver un par un pendant l'analyse."""
    try:
        donnees = json.loads((home / "mcp-config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    serveurs = donnees.get("mcpServers") if isinstance(donnees, dict) else None
    if not isinstance(serveurs, dict):
        return []
    return sorted(n for n in serveurs if isinstance(n, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,63}", n))


def sha256_fichier(chemin: Path) -> str | None:
    try:
        return hashlib.sha256(chemin.read_bytes()).hexdigest()
    except OSError:
        return None


def sha256_texte(texte: str) -> str:
    return hashlib.sha256(texte.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Normalisation des événements                                                 #
# --------------------------------------------------------------------------- #

# Types connus mais sans intérêt pour la rétro : ignorés sans être comptés comme inconnus.
_TYPES_IGNORES = frozenset({
    "assistant.turn_start", "assistant.turn_end", "assistant.message", "assistant.message_start",
    "assistant.message_delta", "assistant.streaming_delta", "assistant.reasoning",
    "assistant.reasoning_delta", "assistant.intent", "assistant.idle", "tool.execution_partial_result",
    "tool.execution_progress", "tool.shell_output", "session.idle", "session.info", "session.warning",
    "session.title_changed", "session.model_change", "session.mode_changed", "session.usage_info",
    "session.context_changed", "session.compaction_start", "session.skills_loaded",
    "session.custom_agents_updated", "session.tools_updated", "system.message", "system.notification",
    "pending_messages.modified", "hook.start", "hook.end", "hook.progress", "subagent.configured",
})


def _normaliser(brut: dict) -> Evt | None:
    if brut.get("checkpoint") is True or brut.get("ephemeral") is True:
        return None  # enregistrement de relecture : ne jamais recompter
    t = brut["type"]
    d = brut.get("data") if isinstance(brut.get("data"), dict) else {}
    ts = _date(brut.get("timestamp"))
    agent = _s(brut.get("agentId"))

    def evt(genre: str, **champs) -> Evt:
        return Evt(genre, ts, agent, champs)

    if t == "session.start":
        ctx = d.get("context") if isinstance(d.get("context"), dict) else {}
        return evt("debut", version_copilot=_version(d.get("copilotVersion")),
                   cwd=_s(ctx.get("cwd")), debut=_date(d.get("startTime")) or ts)
    if t == "session.resume":
        return evt("reprise")
    if t == "session.shutdown":
        return evt("fin", normale=d.get("shutdownType") != "error")
    if t == "user.message":
        source = _s(d.get("source")) or ""
        automatique = (d.get("isAutopilotContinuation") is True or agent is not None
                       or source.startswith(("skill-", "agent-", "system")))
        return evt("message_utilisateur", texte=_s(d.get("content")) or "", automatique=automatique)
    if t == "tool.execution_start":
        mcp = bool(d.get("mcpServerName") or d.get("mcpConfigServerName") or d.get("mcpToolName"))
        return evt("outil_debut", id_appel=_s(d.get("toolCallId")), outil=_s(d.get("toolName")),
                   categorie=categorie_outil(_s(d.get("toolName")), mcp), parent=_s(d.get("parentToolCallId")))
    if t == "tool.execution_complete":
        err = d.get("error") if isinstance(d.get("error"), dict) else {}
        shell = d.get("shellExecution") if isinstance(d.get("shellExecution"), dict) else {}
        return evt("outil_fin", id_appel=_s(d.get("toolCallId")), succes=d.get("success") is True,
                   code=_s(err.get("code")), message=_s(err.get("message")) or "",
                   code_sortie=_entier_signe(shell.get("exitCode")), parent=_s(d.get("parentToolCallId")))
    if t == "skill.invoked":
        contenu = d.get("content")
        return evt("skill", nom=_s(d.get("name")) or "",
                   sha256=sha256_texte(contenu) if isinstance(contenu, str) and contenu else None,
                   origine=ORIGINES_SKILL.get(_s(d.get("source")) or "", "inconnue"),
                   declencheur=DECLENCHEURS_SKILL.get(_s(d.get("trigger")) or "", "inconnu"))
    if t == "subagent.started":
        return evt("sous_agent_debut", id_appel=_s(d.get("toolCallId")), nom=_s(d.get("agentName")) or "")
    if t in ("subagent.completed", "subagent.failed"):
        return evt("sous_agent_fin", id_appel=_s(d.get("toolCallId")), nom=_s(d.get("agentName")) or "",
                   succes=t == "subagent.completed", annule=d.get("cancelled") is True,
                   duree_ms=_entier(d.get("durationMs")), tokens=_entier(d.get("totalTokens")))
    if t == "subagent.selected":
        return evt("agent_choisi", nom=_s(d.get("agentName")) or "")
    if t == "subagent.deselected":
        return evt("agent_retire")
    if t == "permission.requested":
        return evt("permission_demandee", id_requete=_s(d.get("requestId")))
    if t == "permission.completed":
        res = d.get("result") if isinstance(d.get("result"), dict) else {}
        genre = _s(res.get("kind")) or ""
        refus = REFUS_PERMISSION.get(genre) or ("autre" if genre.startswith("denied") else None)
        return evt("permission_reponse", id_requete=_s(d.get("requestId")),
                   id_appel=_s(d.get("toolCallId")), refus=refus)
    if t == "assistant.usage":
        return evt("usage", tokens=(_entier(d.get("inputTokens")) or 0) + (_entier(d.get("outputTokens")) or 0),
                   parent=_s(d.get("parentToolCallId")))
    if t == "session.error":
        return evt("erreur_session", type_erreur=_s(d.get("errorType")) or "",
                   message=_s(d.get("message")) or "", code_http=_entier(d.get("statusCode")))
    if t == "abort":
        return evt("interruption", raison=_s(d.get("reason")) or "")
    if t == "session.compaction_complete":
        return evt("compaction", succes=d.get("success") is True)
    if t == "session.task_complete":
        resultat = {"completed": "completee", "continue": "continuer", "blocked": "bloquee"}
        return evt("tache", resultat=resultat.get(_s(d.get("outcome")) or "", "inconnue"))
    if t == "model.call_failure":
        return evt("echec_modele")
    return None


def _s(v) -> str | None:
    return v if isinstance(v, str) and v else None


def _entier(v) -> int | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v < 0:
        return None
    return int(min(v, 10**12))


def _entier_signe(v) -> int | None:
    if isinstance(v, bool) or not isinstance(v, int):
        return None
    return v


def _version(v) -> str | None:
    m = re.match(r"(\d{1,4})\.(\d{1,4})\.(\d{1,6})", v) if isinstance(v, str) else None
    return ".".join(m.groups()) if m else None


def _date(v) -> datetime | None:
    if not isinstance(v, str) or not v:
        return None
    texte = v.strip()
    if texte.endswith(("Z", "z")):
        texte = texte[:-1] + "+00:00"
    texte = re.sub(r"\.(\d{6})\d+", r".\1", texte)  # Python 3.10 : 6 décimales au plus
    try:
        d = datetime.fromisoformat(texte)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
