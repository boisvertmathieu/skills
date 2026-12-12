"""Micro-mesure reproductible de l'extracteur seul, sans I/O, Copilot ni OTLP.

Depuis le dossier du skill : PYTHONPATH=scripts python3 tests/mesurer_extraction.py
Pour comparer deux révisions, faire varier PYTHONPATH, pas le corpus.
"""
from datetime import datetime, timedelta, timezone
from statistics import median
from timeit import repeat

import extract
from modele import Fait, SessionLue


def session(n):
    debut = datetime(2026, 1, 1, tzinfo=timezone.utc)
    faits = []
    for i in range(n):
        appel = str(i)
        t = debut + timedelta(seconds=i * 6)
        faits.extend((
            Fait("agent_debut", t, None, {"nom": "task", "appel": appel}),
            Fait("outil", t + timedelta(seconds=1), appel, {"nom": "view", "succes": True}),
            Fait("outil", t + timedelta(seconds=2), appel, {"nom": "bash", "succes": i % 17 != 0}),
            Fait("agent_fin", t + timedelta(seconds=3), None, {"appel": appel, "succes": True}),
        ))
    return SessionLue("test", debut, faits[-1].horodatage, True, None, faits)


if __name__ == "__main__":
    for n in (500, 1000, 2000):
        corpus = session(n)
        cible, = extract.extraire(corpus).cibles
        assert cible.compteurs["invocations"] == n
        assert cible.compteurs["appels_outils"] == 2 * n
        assert cible.compteurs["echecs_outils"] == (n + 16) // 17
        temps = repeat(lambda: extract.extraire(corpus), repeat=7, number=1)
        print(f"{n} délégations, {len(corpus.faits)} faits : médiane {median(temps) * 1000:.2f} ms")
