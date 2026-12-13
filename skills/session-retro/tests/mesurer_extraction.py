"""Micro-mesure reproductible sans Copilot ni OTLP.

Depuis le dossier du skill : PYTHONPATH=scripts python3 tests/mesurer_extraction.py
Pour comparer deux révisions, faire varier PYTHONPATH, pas le corpus.
"""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from timeit import repeat

import extract
from modele import Fait, SessionLue


def session(n, agent="task"):
    debut = datetime(2026, 1, 1, tzinfo=timezone.utc)
    faits = []
    for i in range(n):
        appel = str(i)
        t = debut + timedelta(seconds=i * 6)
        faits.extend((
            Fait("agent_debut", t, None, {"nom": agent, "appel": appel}),
            Fait("outil", t + timedelta(seconds=1), appel, {"nom": "view", "succes": True}),
            Fait("outil", t + timedelta(seconds=2), appel, {"nom": "bash", "succes": i % 17 != 0}),
            Fait("agent_fin", t + timedelta(seconds=3), None, {"appel": appel, "succes": True}),
        ))
    return SessionLue("test", debut, faits[-1].horodatage, True, None, faits)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--definitions", action="store_true", help="inclure le rapprochement, cache chaud")
    args = parser.parse_args()
    options = {}
    if args.definitions:
        from definitions import Catalogue
        options["catalogue"] = Catalogue(Path(__file__).parent / "fixtures/pertinence/github")
    for n in (500, 1000, 2000):
        corpus = session(n, "synthese" if args.definitions else "task")
        cible, = extract.extraire(corpus, **options).cibles
        if args.definitions:
            assert cible.definition["etat"] == "actuelle"
        assert cible.compteurs["invocations"] == n
        assert cible.compteurs["appels_outils"] == 2 * n
        assert cible.compteurs["echecs_outils"] == (n + 16) // 17
        temps = repeat(lambda: extract.extraire(corpus, **options), repeat=7, number=1)
        print(f"{n} délégations, {len(corpus.faits)} faits : médiane {median(temps) * 1000:.2f} ms")
