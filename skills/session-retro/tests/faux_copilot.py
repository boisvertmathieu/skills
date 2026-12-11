#!/usr/bin/env python3
"""Faux `copilot` pour les tests : imite `copilot -p` sans réseau.

- journalise ses arguments (dont le prompt) dans $FAUX_COPILOT_JOURNAL ;
- crée, comme le vrai CLI, une session dans $COPILOT_HOME/session-state/<--session-id>/
  avec le dossier de travail -C, pour vérifier que la rétro ignore ses propres sessions ;
- écrit le fichier --usage-output-file ;
- répond selon $FAUX_COPILOT_SCENARIO : valide (défaut), malforme, champ_en_trop,
  texte_libre, code_injecte, erreur_sans_signal, echec.
"""

import json
import os
import sys
from pathlib import Path


def valeur(option: str) -> str | None:
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == option and i + 1 < len(args):
            return args[i + 1]
    return None


def dossier_du_prompt(prompt: str) -> dict:
    partie = prompt.split("## Dossier à classer", 1)[1]
    bloc = partie.split("```json", 1)[1].split("```", 1)[0]
    return json.loads(bloc)


def reponse_valide(dossier: dict) -> dict:
    negatifs_session = set(dossier["session"]["indices"]) & {"ERREUR_SESSION", "FIN_ANORMALE", "TACHE_BLOQUEE"}
    findings = []
    for c in dossier["cibles"]:
        indices = set(c["indices"])
        negatif = c["echecs_outils"] > 0 or negatifs_session or indices & {
            "ECHECS_REPETES", "TAUX_ECHEC_ELEVE", "PERMISSION_REFUSEE", "INVOCATION_ECHOUEE", "INVOCATION_ANNULEE",
            "CORRECTION_UTILISATEUR", "INTERRUPTION_UTILISATEUR", "RELANCES_MULTIPLES"}
        if negatif:
            findings.append({"cible_id": c["cible_id"], "type": "erreur", "categorie": "outils",
                             "suggestions": ["DOCUMENTER_GESTION_ERREURS", "VERIFIER_PREREQUIS"],
                             "severite": "moyenne", "confiance": 0.8})
        elif indices & {"PREMIER_ESSAI", "SANS_ECHEC"}:
            findings.append({"cible_id": c["cible_id"], "type": "bon_coup", "categorie": "delegation",
                             "suggestions": ["CONSERVER_PRATIQUE"], "severite": "info", "confiance": 0.7})
    return {"version": "1.0", "findings": findings}


def main() -> int:
    prompt = valeur("-p") or ""
    id_session = valeur("--session-id")
    usage = valeur("--usage-output-file")
    dossier_travail = valeur("-C") or os.getcwd()
    journal = os.environ.get("FAUX_COPILOT_JOURNAL")
    if journal:
        with open(journal, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}, ensure_ascii=False) + "\n")
    home = Path(os.environ.get("COPILOT_HOME", Path.home() / ".copilot"))
    if id_session:
        d = home / "session-state" / id_session
        d.mkdir(parents=True, exist_ok=True)
        evenements = [
            {"type": "session.start", "timestamp": "2026-12-10T12:00:00.000Z", "data": {
                "sessionId": id_session, "copilotVersion": "1.0.124", "startTime": "2026-12-10T12:00:00.000Z",
                "context": {"cwd": dossier_travail}}},
            {"type": "user.message", "timestamp": "2026-12-10T12:00:01.000Z", "data": {"content": "prompt"}},
            {"type": "session.shutdown", "timestamp": "2026-12-10T12:00:02.000Z", "data": {"shutdownType": "routine"}},
        ]
        (d / "events.jsonl").write_text("\n".join(json.dumps(e) for e in evenements) + "\n", encoding="utf-8")
    if usage:
        Path(usage).write_text(json.dumps({"inputTokens": 1000, "outputTokens": 50}), encoding="utf-8")

    scenario = os.environ.get("FAUX_COPILOT_SCENARIO", "valide")
    if scenario == "echec":
        print("erreur simulée", file=sys.stderr)
        return 1
    dossier = dossier_du_prompt(prompt)
    rep = reponse_valide(dossier)
    if scenario == "malforme":
        print('{"version": "1.0", "findings": [')
    elif scenario == "champ_en_trop":
        rep["findings"][0]["explication"] = "La commande pytest /home/dev/projets/client-secret a échoué"
        print(json.dumps(rep))
    elif scenario == "texte_libre":
        print("Voici mon analyse :\n" + json.dumps(rep))
    elif scenario == "code_injecte":
        rep["findings"][0]["suggestions"] = ["rm -rf /"]
        print(json.dumps(rep))
    elif scenario == "erreur_sans_signal":
        for c in dossier["cibles"]:
            if "PREMIER_ESSAI" in c["indices"] and c["echecs_outils"] == 0:
                rep["findings"] = [{"cible_id": c["cible_id"], "type": "erreur", "categorie": "outils",
                                    "suggestions": ["LIMITER_ITERATIONS"], "severite": "faible", "confiance": 0.9}]
        print(json.dumps(rep))
    else:
        print("```json\n" + json.dumps(rep, indent=1) + "\n```")
    return 0


if __name__ == "__main__":
    sys.exit(main())
