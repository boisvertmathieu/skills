"""Classe les sessions annotées sans export OTLP. Faux Copilot par défaut."""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "scripts"))

import config  # noqa: E402
import copilot_format  # noqa: E402
import extract  # noqa: E402
import llm  # noqa: E402
from evaluer_classification import constats_fermes  # noqa: E402
from pseudo import generer_cle  # noqa: E402
from session_retro import Execution  # noqa: E402
from validate import charger_json_strict  # noqa: E402


def produire(lignes, racine, execution):
    sessions = {s.identifiant: s for s in copilot_format.lister_sessions(racine)}
    consignes = llm.consignes_classification()
    panne = False
    for numero, ligne in enumerate(lignes, 1):
        if not ligne.strip():
            continue
        try:
            cas = charger_json_strict(ligne)
            disque = sessions.pop(cas["session"])  # une seule annotation par session
            attendus = constats_fermes(cas["attendus"], execution.schema)
        except (ValueError, KeyError, TypeError, RecursionError):
            raise ValueError(f"annotation invalide à la ligne {numero}") from None
        lue = copilot_format.lire_session(disque, racine, execution.cfg.extraits)
        extraction = extract.extraire(lue, execution.cfg.extraits, execution.catalogue)
        refs = {c.ref for c in extraction.cibles}
        if not refs or any(ref not in refs for ref, _, _ in attendus):
            raise ValueError(f"cible absente à la ligne {numero}")
        # Ne recopier ni l'identifiant, ni les champs libres des annotations.
        resultat = {"attendus": list(attendus.values()), "statut": "reportee"}
        if not panne:
            try:
                constats, erreurs = execution.classer(extraction, consignes)
            except llm.ErreurAnalyse as exc:
                print(f"Classification suspendue à la ligne {numero} ({exc}).", file=sys.stderr)
                panne = True
            except extract.BudgetInsuffisant:
                pass
            else:
                if erreurs:
                    resultat["statut"] = "rejetee"
                else:
                    resultat["statut"] = "analysee"
                    resultat["obtenus"] = [{"cible": ref, "type": f["type"], "categorie": f["categorie"],
                                            "suggestions": f["suggestions"]}
                                           for ref, f in constats]
        yield resultat


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("annotations", type=Path)
    parser.add_argument("--racine", type=Path, default=TESTS / "fixtures/copilot-home")
    parser.add_argument("--github", type=Path, default=TESTS / "fixtures/github",
                        help="dossier de définitions du corpus, isolé du profil utilisateur")
    parser.add_argument("--copilot", default=str(TESTS / "fake_copilot.py"),
                        help="binaire à appeler, un vrai Copilot transmet les résumés au service de modèles")
    parser.add_argument("--copilot-home", type=Path, default=None,
                        help="COPILOT_HOME pour l'authentification CLI (défaut : dossier temporaire isolé)")
    parser.add_argument("--modele", default=config.DEFAUTS["SESSION_RETRO_MODEL"])
    parser.add_argument("--niveau-fusion", default=config.DEFAUTS["SESSION_RETRO_FUSION_TIER"])
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as dossier:
        cle = Path(dossier) / "hmac.key"
        generer_cle(cle)
        cfg = config.Config({
            "SESSION_RETRO_HMAC_KEY_FILE": str(cle), "SESSION_RETRO_STATE_DIR": dossier,
            "SESSION_RETRO_COPILOT_BIN": args.copilot,
            "SESSION_RETRO_COPILOT_HOME": str(args.copilot_home or dossier),
            "SESSION_RETRO_GITHUB_HOME": str(args.github.resolve()),
            "SESSION_RETRO_DEFINITION_EXCERPTS": os.environ.get(
                "SESSION_RETRO_DEFINITION_EXCERPTS", config.DEFAUTS["SESSION_RETRO_DEFINITION_EXCERPTS"]),
            "SESSION_RETRO_MODEL": args.modele, "SESSION_RETRO_FUSION_TIER": args.niveau_fusion,
            "SESSION_RETRO_DEV_ID_SOURCE": "user",
            "SESSION_RETRO_EXCERPTS": os.environ.get("SESSION_RETRO_EXCERPTS", config.DEFAUTS["SESSION_RETRO_EXCERPTS"]),
            "SESSION_RETRO_NOMS_AUTORISES_FILE": str(Path(dossier) / "noms"),
        })
        execution = Execution(cfg, dry_run=True, max_sessions=cfg.entier("SESSION_RETRO_MAX_SESSIONS"),
                              max_tokens=cfg.entier("SESSION_RETRO_MAX_TOKENS_RUN"))
        try:
            with args.annotations.open(encoding="utf-8-sig") as fichier:
                resultats = list(produire(fichier, args.racine, execution))
        except ValueError as exc:
            parser.error(str(exc))
        for resultat in resultats:
            print(json.dumps(resultat))


if __name__ == "__main__":
    main()
