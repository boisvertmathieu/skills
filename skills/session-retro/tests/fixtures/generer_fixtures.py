#!/usr/bin/env python3
"""Génère les fixtures synthétiques de tests/fixtures/copilot-home.

Aucune donnée réelle : tout est inventé. Les valeurs de SECRETS_PLANTES sont semées dans
les textes, chemins, arguments et sorties d'outils pour le test anti-fuite. Les tests génèrent
ces fixtures à la volée dans un dossier temporaire (rien n'est versionné) ; pour les inspecter :
python3 tests/fixtures/generer_fixtures.py
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

ICI = Path(__file__).resolve().parent
HOME = ICI / "copilot-home"

CWD_SECRET = "/home/dev/projets/client-secret/app"
# Faux secrets assemblés à l'exécution, pour que les scanners de secrets ne les signalent pas.
FAUX_JETON_GITHUB = "ghp" + "_FAUXJETON0123456789abcdefABCDEF0123"
FAUSSE_CLE_AWS = "AK" + "IAFAUSSECLE1234567"
SECRETS_PLANTES = [
    FAUX_JETON_GITHUB,
    FAUSSE_CLE_AWS,
    "motdepasse=Hunter2!",
    "client-secret",
    "def calcul_taxe(montant):",
    "SELECT * FROM clients",
    "dev.secret@exemple.com",
    "outil-interne-confidentiel",
    "11111111-1111-4111-8111-111111111111",
    "22222222-2222-4222-8222-222222222222",
]

S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
S3 = "33333333-3333-4333-8333-333333333333"
S4 = "44444444-4444-4444-8444-444444444444"
S5 = "55555555-5555-4555-8555-555555555555"


class Journal:
    def __init__(self, debut: str):
        self.lignes: list[str] = []
        self.n = 0
        self.debut = debut
        self.precedent = None

    def ev(self, type_: str, data: dict, *, agent: str | None = None, **enveloppe) -> dict:
        self.n += 1
        ident = f"00000000-0000-4000-8000-{self.n:012d}"
        e = {"id": ident, "timestamp": f"{self.debut}:{self.n:02d}.000Z", "parentId": self.precedent,
             "type": type_, "data": data}
        if agent:
            e["agentId"] = agent
        e.update(enveloppe)
        self.precedent = ident
        self.lignes.append(json.dumps(e, ensure_ascii=False))
        return e

    def outil(self, id_appel: str, nom: str, ok: bool, *, args=None, sortie="", erreur=None, code=None,
              parent=None, agent=None):
        self.ev("tool.execution_start", {"toolCallId": id_appel, "toolName": nom, "arguments": args or {},
                                         **({"parentToolCallId": parent} if parent else {})}, agent=agent)
        fin = {"toolCallId": id_appel, "success": ok, **({"parentToolCallId": parent} if parent else {})}
        if ok:
            fin["result"] = {"content": sortie}
        else:
            fin["error"] = {"message": erreur or "erreur"}
        if code is not None:
            fin["shellExecution"] = {"exitCode": code}
        self.ev("tool.execution_complete", fin, agent=agent)

    def ecrire(self, chemin: Path, tronquer: str | None = None):
        chemin.parent.mkdir(parents=True, exist_ok=True)
        texte = "\n".join(self.lignes) + "\n"
        if tronquer:
            texte += tronquer
        chemin.write_text(texte, encoding="utf-8")


def debut(j: Journal, sid: str, cwd: str):
    j.ev("session.start", {"sessionId": sid, "version": 1, "producer": "copilot-agent",
                           "copilotVersion": "1.0.124", "startTime": f"{j.debut}:00.000Z",
                           "selectedModel": "modele-fictif", "context": {"cwd": cwd, "gitRoot": cwd}})


def fin(j: Journal, cwd: str):
    j.ev("session.shutdown", {"shutdownType": "routine", "totalApiDurationMs": 4200, "sessionStartTime": 0,
                              "codeChanges": {"filesModified": [f"{cwd}/taxe.py"], "linesAdded": 3, "linesRemoved": 1},
                              "modelMetrics": {}})


def workspace(dossier: Path, sid: str, cwd: str, quand: str):
    (dossier / "workspace.yaml").write_text(
        f"id: {sid}\ncwd: {cwd}\nclient_name: github/cli\nuser_named: false\nsummary: Corriger {cwd}\n"
        f"created_at: {quand}:00.000Z\nupdated_at: {quand}:59.000Z\n", encoding="utf-8")


def session_1():
    """Skill de projet qui bute sur des commandes, puis correction de l'utilisateur."""
    j = Journal("2026-12-01T14:00")
    debut(j, S1, CWD_SECRET)
    j.ev("user.message", {"content": f"Corrige calcul_taxe dans {CWD_SECRET}, motdepasse=Hunter2!"})
    j.ev("assistant.turn_start", {"turnId": "1"})
    j.ev("skill.invoked", {"name": "qa-test-cases", "path": f"{CWD_SECRET}/.github/skills/qa/SKILL.md",
                           "content": "---\nname: qa-test-cases\n---\nNe jamais afficher " + FAUX_JETON_GITHUB,
                           "source": "project", "trigger": "agent-invoked"})
    j.outil("t1", "bash", False, args={"command": f"pytest {CWD_SECRET} --token {FAUX_JETON_GITHUB}"},
            erreur="bash: pytest: command not found", code=127)
    j.outil("t2", "bash", False, args={"command": "python -m pytest"},
            erreur=f"No such file or directory: {CWD_SECRET}/tests", code=2)
    j.outil("t3", "bash", False, args={"command": "make test"}, erreur="AssertionError: SELECT * FROM clients", code=1)
    j.outil("t4", "view", True, args={"path": f"{CWD_SECRET}/taxe.py"}, sortie="def calcul_taxe(montant):\n    return montant")
    j.ev("assistant.usage", {"model": "modele-fictif", "inputTokens": 12000, "outputTokens": 800})
    j.ev("assistant.message", {"content": "J'ai trouvé def calcul_taxe(montant): …"})
    j.ev("user.message", {"content": "Non, c'est pas ça, recommence. Clé " + FAUSSE_CLE_AWS})
    j.outil("t5", "edit", True, args={"path": f"{CWD_SECRET}/taxe.py", "new": "def calcul_taxe(montant):"})
    j.outil("t6", "bash", True, args={"command": "make test"}, sortie="ok", code=0)
    j.ev("assistant.usage", {"model": "modele-fictif", "inputTokens": 9000, "outputTokens": 600})
    fin(j, CWD_SECRET)
    d = HOME / "session-state" / S1
    j.ecrire(d / "events.jsonl")
    workspace(d, S1, CWD_SECRET, "2026-12-01T14:00")
    (d / "plan.md").write_text("Plan secret : SELECT * FROM clients\n", encoding="utf-8")


def session_2():
    """Délégation réussie à un agent personnel, permission refusée, skill hors catalogue."""
    cwd = "/home/dev/projets/autre"
    j = Journal("2026-12-02T09:30")
    debut(j, S2, cwd)
    j.ev("user.message", {"content": "Fais une revue de sécurité, contact dev.secret@exemple.com"})
    j.ev("tool.execution_start", {"toolCallId": "t1", "toolName": "task", "arguments": {"prompt": "revue"}})
    j.ev("subagent.started", {"toolCallId": "t1", "agentName": "revue-securite", "agentDisplayName": "Revue",
                              "agentDescription": "Relit le code de client-secret"})
    j.outil("t2", "view", True, parent="t1", agent="ag-1", sortie="SELECT * FROM clients")
    j.outil("t3", "grep", True, parent="t1", agent="ag-1", sortie="motdepasse=Hunter2!")
    j.outil("t4", "view", True, parent="t1", agent="ag-1")
    j.ev("assistant.usage", {"model": "modele-fictif", "inputTokens": 5000, "outputTokens": 400,
                             "parentToolCallId": "t1"}, agent="ag-1")
    j.ev("subagent.completed", {"toolCallId": "t1", "agentName": "revue-securite", "agentDisplayName": "Revue",
                                "durationMs": 95000, "totalTokens": 6000, "totalToolCalls": 3})
    j.ev("tool.execution_complete", {"toolCallId": "t1", "success": True, "result": {"content": "rapport"}})
    j.ev("tool.execution_start", {"toolCallId": "t5", "toolName": "bash", "arguments": {"command": "curl https://interne"}})
    j.ev("permission.requested", {"requestId": "p1", "permissionRequest": {"kind": "shell", "fullCommandText": "curl https://interne"}})
    j.ev("permission.completed", {"requestId": "p1", "toolCallId": "t5", "result": {"kind": "denied-interactively-by-user"}})
    j.ev("tool.execution_complete", {"toolCallId": "t5", "success": False, "error": {"message": "Permission denied by user"}})
    j.ev("skill.invoked", {"name": "outil-interne-confidentiel", "path": "/home/dev/.copilot/skills/x/SKILL.md",
                           "content": "secret interne", "source": "personal-copilot", "trigger": "user-invoked"})
    j.outil("t6", "bash", True, args={"command": "echo ok"}, code=0)
    j.ev("assistant.usage", {"model": "modele-fictif", "inputTokens": 8000, "outputTokens": 500})
    j.ev("session.task_complete", {"outcome": "completed", "success": True, "summary": "Revue de client-secret faite"})
    fin(j, cwd)
    d = HOME / "session-state" / S2
    j.ecrire(d / "events.jsonl")
    workspace(d, S2, cwd, "2026-12-02T09:30")
    agents = HOME / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "revue-securite.agent.md").write_text(
        "---\ndescription: Relit le code pour trouver des problèmes de sécurité.\ntools: [read, search]\n---\n"
        "Tu es un relecteur de sécurité.\n", encoding="utf-8")


def session_3():
    """Session sans événement de fin (encore ouverte) : à ne pas analyser."""
    j = Journal("2026-12-03T10:00")
    debut(j, S3, "/home/dev/projets/encours")
    j.ev("user.message", {"content": "travail en cours"})
    j.outil("t1", "view", True)
    d = HOME / "session-state" / S3
    j.ecrire(d / "events.jsonl")


def session_4():
    """Relecture de point de contrôle, type inconnu et dernière ligne tronquée."""
    j = Journal("2026-12-04T08:00")
    debut(j, S4, "/home/dev/projets/x")
    j.ev("user.message", {"content": "lance les tests"})
    j.outil("t1", "bash", False, erreur="Timed out after 600s", code=124)
    j.ev("tool.execution_start", {"toolCallId": "t1", "toolName": "bash"}, checkpoint=True)
    j.ev("tool.execution_complete", {"toolCallId": "t1", "success": False, "error": {"message": "x"}}, checkpoint=True)
    j.ev("futur.evenement_inconnu", {"champ": "valeur"})
    j.ev("abort", {"reason": "user_initiated"})
    fin(j, "/home/dev/projets/x")
    d = HOME / "session-state" / S4
    j.ecrire(d / "events.jsonl", tronquer='{"type":"tool.execution_sta')


def session_5():
    """Ancien format « à plat » : session-state/<id>.jsonl."""
    j = Journal("2026-12-05T16:00")
    debut(j, S5, "/home/dev/projets/ancien")
    j.ev("user.message", {"content": "bonjour"})
    j.outil("t1", "grep", True)
    j.outil("t2", "view", True)
    j.outil("t3", "edit", True)
    fin(j, "/home/dev/projets/ancien")
    j.ecrire(HOME / "session-state" / f"{S5}.jsonl")


def generer(destination: Path) -> Path:
    """Écrit les fixtures dans `destination` (remplacée si elle existe)."""
    global HOME
    HOME = destination
    if HOME.exists():
        shutil.rmtree(HOME)
    session_1()
    session_2()
    session_3()
    session_4()
    session_5()
    verrous = HOME / "session-state" / ".session-operation-locks"
    verrous.mkdir(parents=True, exist_ok=True)
    (verrous / f"{S3}.lock").write_text("", encoding="utf-8")
    (HOME / "mcp-config.json").write_text(json.dumps({"mcpServers": {"serveur-interne": {"command": "x"}}}),
                                          encoding="utf-8")
    return HOME


def main():
    print(f"fixtures écrites dans {generer(ICI / 'copilot-home')}")


if __name__ == "__main__":
    main()
