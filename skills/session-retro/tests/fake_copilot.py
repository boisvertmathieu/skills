#!/usr/bin/env python3
"""Faux `copilot` pour les tests : imite `copilot -p` sans réseau ni modèle.

FAKE_COPILOT_MODE choisit la réponse :
  valide       findings conformes (erreur si la cible a échoué, bon coup sinon)
  vide         {"version": "1.0", "findings": []}
  bloc         réponse valide entourée d'un bloc ```json
  injection    réponse valide + clé « commentaire » qui recopie un secret
  prose        texte avant le JSON
  texte_libre  code de suggestion inventé (texte libre)
  ref_inconnue cible absente du résumé
  echec        code de sortie 1
  lent         délai dépassé après écriture du relevé
FAKE_COPILOT_JOURNAL : fichier où chaque appel ajoute une ligne JSON (arguments sans le prompt).
"""
import json
import os
import re
import sys
import time


def main() -> int:
    arguments = sys.argv[1:]
    prompt = arguments[arguments.index("-p") + 1]
    autres = arguments[:arguments.index("-p")] + arguments[arguments.index("-p") + 2:]
    journal = os.environ.get("FAKE_COPILOT_JOURNAL")
    if journal:
        with open(journal, "a", encoding="utf-8") as fichier:
            fichier.write(json.dumps({"arguments": autres, "taille_prompt": len(prompt)}) + "\n")

    if "--usage-output-file" in autres:
        chemin = autres[autres.index("--usage-output-file") + 1]
        usage = {"inputTokens": 1000, "outputTokens": 200}
        with open(chemin, "w", encoding="utf-8") as fichier:
            json.dump({"models": {"m": usage}, "agents": {"main": usage}}, fichier)

    mode = os.environ.get("FAKE_COPILOT_MODE", "valide")
    if mode == "lent":
        time.sleep(5)
    if mode == "echec":
        print("erreur simulée", file=sys.stderr)
        return 1

    blocs = re.findall(r"```json\n(.*?)\n```", prompt, re.S)
    digest = json.loads(blocs[-1])
    findings = []
    for cible in digest["cibles"]:
        compteurs = cible["compteurs"]
        if compteurs["echecs_outils"] or compteurs["erreurs"] or compteurs["refus_permission"]:
            findings.append({"cible": cible["ref"], "type": "echec_execution", "categorie": "erreur",
                             "suggestions": ["PREREQUIS_A_DOCUMENTER"], "severite": "moyenne", "confiance": 0.8})
        else:
            findings.append({"cible": cible["ref"], "type": "reussite_directe", "categorie": "bon_coup",
                             "suggestions": ["PRATIQUE_A_CONSERVER"], "severite": "info", "confiance": 0.7})
    sortie = {"version": "1.0", "findings": findings}
    if mode == "vide":
        sortie["findings"] = []
    elif mode == "injection":
        sortie["findings"][0]["commentaire"] = "le jeton est ghp_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    elif mode == "texte_libre":
        sortie["findings"][0]["suggestions"] = ["Installer pytest-gen dans /home/alice"]
    elif mode == "ref_inconnue":
        sortie["findings"][0]["cible"] = "c99"

    texte = json.dumps(sortie, ensure_ascii=False)
    if mode == "bloc":
        texte = f"```json\n{texte}\n```"
    elif mode == "prose":
        texte = f"Voici mon analyse :\n{texte}"
    print(texte)
    return 0


if __name__ == "__main__":
    sys.exit(main())
