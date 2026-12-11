"""Génère les fixtures synthétiques de session-retro (données fictives)."""
import json, sys
from pathlib import Path

racine = Path(sys.argv[1])
etat = racine / "session-state"

def ts(minute, seconde=0, ms=0):
    return f"2026-11-02T09:{minute:02d}:{seconde:02d}.{ms:03d}Z"

def ecrire(identifiant, evenements, lignes_brutes=()):
    dossier = etat / identifiant
    dossier.mkdir(parents=True, exist_ok=True)
    precedent = None
    lignes = []
    for i, (type_, horodatage, data, extra) in enumerate(evenements):
        ev = {"type": type_, "data": data, "id": f"{identifiant[:8]}-0000-4000-8000-{i:012d}",
              "timestamp": horodatage, "parentId": precedent}
        ev.update(extra)
        precedent = ev["id"]
        lignes.append(json.dumps(ev, ensure_ascii=False))
    for position, brute in lignes_brutes:
        lignes.insert(position, brute)
    (dossier / "events.jsonl").write_text("\n".join(lignes) + "\n", encoding="utf-8")
    (dossier / "workspace.yaml").write_text(f"id: {identifiant}\nsummary: Session fictive\n", encoding="utf-8")

CWD = "/home/alice/projets/projet-confidentiel"
contexte = {"cwd": CWD, "gitRoot": CWD, "repository": "exemple/projet-confidentiel", "branch": "feature/secret"}
contenu_skill = "---\nname: generateur-tests\ndescription: Génère des tests unitaires.\n---\nLance pytest-gen sur le module.\n"

# Session A : skill personnel en échec, puis sous-agent explore réussi.
A = "11111111-1111-4111-8111-111111111111"
ecrire(A, [
    ("session.start", ts(14, 3, 120), {"sessionId": A, "version": 1, "producer": "copilot-agent", "copilotVersion": "1.0.124",
        "startTime": ts(14, 3, 120), "selectedModel": "modele-synthetique", "context": contexte}, {}),
    ("user.message", ts(14, 10), {"content": f"Écris les tests du module de paiement dans {CWD}/src/paiement.py"}, {}),
    ("assistant.message", ts(14, 15), {"messageId": "m1", "content": "J'utilise le skill de génération de tests."}, {}),
    ("skill.invoked", ts(14, 16), {"name": "generateur-tests", "path": "/home/alice/.copilot/skills/generateur-tests/SKILL.md",
        "source": "personal-copilot", "trigger": "agent-invoked", "content": contenu_skill}, {}),
    ("tool.execution_start", ts(14, 20), {"toolCallId": "t1", "toolName": "bash", "arguments": {"command": "pytest-gen src/paiement.py"}}, {}),
    ("tool.execution_complete", ts(14, 22), {"toolCallId": "t1", "success": False, "error": {"message": "bash: pytest-gen: command not found"}}, {}),
    ("tool.execution_start", ts(14, 30), {"toolCallId": "t2", "toolName": "bash", "arguments": {"command": "TOKEN=ghp_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA pytest-gen"}}, {}),
    ("tool.execution_complete", ts(14, 31), {"toolCallId": "t2", "success": False,
        "error": {"message": "pytest-gen: command not found (TOKEN=ghp_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA)"}}, {}),
    ("assistant.usage", ts(14, 32), {"model": "modele-synthetique", "inputTokens": 1200, "outputTokens": 300}, {}),
    ("assistant.message", ts(14, 40), {"messageId": "m2", "content": "def test_paiement_refuse():\n    assert deployer('prod', mot_de_passe='hunter2')"}, {}),
    ("assistant.message_delta", ts(14, 41), {"messageId": "m2", "deltaContent": "texte éphémère"}, {"ephemeral": True}),
    ("user.message", ts(15, 0), {"content": "Il faut d'abord installer pytest-gen, c'est écrit nulle part. Écris-moi à alice@example.com"}, {}),
    ("assistant.message", ts(15, 5), {"messageId": "m3", "content": "Je délègue l'exploration du dépôt."}, {}),
    ("subagent.started", ts(15, 6), {"toolCallId": "t3", "agentName": "explore", "agentDisplayName": "Explore",
        "agentDescription": "Exploration du code"}, {}),
    ("tool.execution_start", ts(15, 10), {"toolCallId": "t4", "toolName": "grep", "arguments": {"pattern": "paiement"}}, {"agentId": "agent-7f3a"}),
    ("tool.execution_complete", ts(15, 12), {"toolCallId": "t4", "success": True}, {"agentId": "agent-7f3a"}),
    ("assistant.usage", ts(15, 20), {"model": "modele-synthetique", "inputTokens": 500, "outputTokens": 100}, {"agentId": "agent-7f3a"}),
    ("subagent.completed", ts(15, 48), {"toolCallId": "t3", "agentName": "explore", "agentDisplayName": "Explore",
        "durationMs": 42000, "totalTokens": 650, "totalToolCalls": 3}, {}),
    ("user.message", ts(16, 0), {"content": "parfait, merci"}, {}),
    ("session.shutdown", ts(16, 30), {"shutdownType": "routine", "sessionStartTime": 1793610843120, "totalApiDurationMs": 5000,
        "modelMetrics": {}, "codeChanges": {"linesAdded": 0, "linesRemoved": 0, "filesModified": []}}, {}),
], lignes_brutes=[(12, '{"type": "tool.execution_start", "data": ')])

# Session B : aucune cible.
B = "22222222-2222-4222-8222-222222222222"
ecrire(B, [
    ("session.start", ts(20), {"sessionId": B, "version": 1, "producer": "copilot-agent", "copilotVersion": "1.0.124",
        "startTime": ts(20), "context": contexte}, {}),
    ("user.message", ts(20, 5), {"content": "Quelle heure est-il ?"}, {}),
    ("assistant.message", ts(20, 8), {"messageId": "m1", "content": "Je n'ai pas d'horloge."}, {}),
    ("session.shutdown", ts(21), {"shutdownType": "routine", "sessionStartTime": 1793611200000, "totalApiDurationMs": 100,
        "modelMetrics": {}, "codeChanges": {"linesAdded": 0, "linesRemoved": 0, "filesModified": []}}, {}),
])

# Session C : agent personnalisé choisi, sous-agent task en échec, refus de permission, interruption.
C = "33333333-3333-4333-8333-333333333333"
ecrire(C, [
    ("session.start", ts(30), {"sessionId": C, "version": 1, "producer": "copilot-agent", "copilotVersion": "1.0.124",
        "startTime": ts(30), "context": contexte}, {}),
    ("subagent.selected", ts(30, 2), {"agentName": "revue-securite", "agentDisplayName": "Revue sécurité", "tools": None}, {}),
    ("user.message", ts(30, 10), {"content": "Vérifie la config, le mot de passe est password=Sup3rS3cret!"}, {}),
    ("permission.completed", ts(30, 20), {"requestId": "p1", "result": {"kind": "denied-interactively-by-user"}}, {}),
    ("subagent.started", ts(30, 30), {"toolCallId": "t9", "agentName": "task", "agentDisplayName": "Task", "agentDescription": "Tâche"}, {}),
    ("tool.execution_complete", ts(30, 35), {"toolCallId": "t10", "success": False, "error": {"message": "AKIAABCDEFGHIJKLMNOP refusé"}}, {"agentId": "t9"}),
    ("subagent.failed", ts(30, 39), {"toolCallId": "t9", "agentName": "task", "agentDisplayName": "Task",
        "error": "Command failed: curl https://user:pa55@interne.example.invalid/api", "durationMs": 9000, "totalTokens": 1200, "totalToolCalls": 2}, {}),
    ("abort", ts(30, 50), {"reason": "user_initiated"}, {}),
    ("session.error", ts(31), {"errorType": "requete", "message": "Request failed with token sk-ABCDEFGHIJKLMNOPQRSTUV"}, {}),
])

agents = racine / "agents"
agents.mkdir(parents=True, exist_ok=True)
(agents / "revue-securite.agent.md").write_text(
    "---\nname: revue-securite\ndescription: Revue de sécurité fictive.\n---\nVérifie les secrets et les permissions.\n", encoding="utf-8")
(racine / "mcp-config.json").write_text(json.dumps({"mcpServers": {
    "serveur-interne": {"type": "http", "url": "https://mcp.example.invalid"},
    "outils-locaux": {"type": "local", "command": "outils-mcp"}}}, indent=2) + "\n", encoding="utf-8")
