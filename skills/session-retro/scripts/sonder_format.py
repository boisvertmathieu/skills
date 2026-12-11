#!/usr/bin/env python3
"""Sonde la STRUCTURE des sessions Copilot CLI locales, sans en montrer le contenu.

Affiche : l'arborescence de ~/.copilot (niveau 1), les fichiers des sessions les plus récentes,
les types d'événements avec les chemins de leurs champs et le type de chaque valeur, le schéma
SQLite de session-store.db et d'un session.db. Les seules valeurs affichées sont des énumérations
courtes de quelques champs connus (type, trigger, source, kind…) ; jamais de texte, de chemin,
d'identifiant, de nom d'agent ni de nom d'outil MCP. Relisez la sortie avant de la partager.

Usage : python3 sonder_format.py [--copilot-home DOSSIER] [--sessions N]
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sqlite3
from pathlib import Path

# Champs dont la valeur est affichée si elle a la forme d'une énumération courte.
CHAMPS_ENUM = {"type", "trigger", "source", "status", "role", "kind", "success", "shutdownType", "errorType",
               "outcome", "reason", "toolName", "code", "mode", "phase"}
FORME_ENUM = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,39}")


def decrire(valeur, cle: str | None) -> str:
    if valeur is None:
        return "null"
    if isinstance(valeur, bool):
        return f"bool={str(valeur).lower()}" if cle in CHAMPS_ENUM else "bool"
    if isinstance(valeur, (int, float)):
        return type(valeur).__name__
    if cle in CHAMPS_ENUM and FORME_ENUM.fullmatch(valeur):
        return "=" + valeur
    return f"str[{len(valeur) // 10 * 10}+]" if valeur else "str[vide]"


def parcourir(valeur, chemin: str, sortie, cle: str | None = None) -> None:
    if isinstance(valeur, dict):
        for k, v in valeur.items():
            parcourir(v, f"{chemin}.{k}" if chemin else k, sortie, k)
    elif isinstance(valeur, list):
        sortie[chemin + "[]"].add(f"liste")
        for v in valeur[:5]:
            parcourir(v, chemin + "[]", sortie, cle)
    else:
        sortie[chemin].add(decrire(valeur, cle))


def schema_sqlite(chemin: Path) -> list[str]:
    try:
        con = sqlite3.connect(f"file:{chemin}?mode=ro", uri=True, timeout=10)
        try:
            return [sql + ";" for (sql,) in con.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")]
        finally:
            con.close()
    except sqlite3.Error as e:
        return [f"-- illisible : {type(e).__name__}"]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--copilot-home", default=os.environ.get("COPILOT_HOME") or str(Path.home() / ".copilot"))
    p.add_argument("--sessions", type=int, default=5)
    args = p.parse_args()
    home = Path(args.copilot_home).expanduser()
    if not home.is_dir():
        print(f"dossier introuvable : {home}")
        return 1

    print("## Dossier Copilot (niveau 1)")
    for e in sorted(home.iterdir()):
        print(f"  {'d' if e.is_dir() else 'f'} {e.name}" + ("" if e.is_dir() else f" ({e.stat().st_size} o)"))

    etat = home / "session-state"
    entrees = [e for e in etat.iterdir() if not e.name.startswith(".")] if etat.is_dir() else []
    recentes = sorted(entrees, key=lambda e: e.stat().st_mtime, reverse=True)[:args.sessions]
    print(f"\n## session-state : {len(entrees)} entrées ; {len(recentes)} plus récentes")
    par_type: dict[str, dict] = collections.defaultdict(lambda: collections.defaultdict(set))
    nombres: collections.Counter = collections.Counter()
    lignes_invalides = 0
    session_db = None
    for d in recentes:
        print(f"  {'d' if d.is_dir() else 'f'} <id de {len(d.stem)} caractères>{d.suffix}")
        if d.is_dir():
            for f in sorted(d.iterdir()):
                n = sum(1 for _ in f.rglob("*")) if f.is_dir() else f.stat().st_size
                print(f"      {'d' if f.is_dir() else 'f'} {f.name} ({n} {'entrées' if f.is_dir() else 'o'})")
                if f.suffix in (".yaml", ".yml"):
                    cles = [ligne.split(":")[0] for ligne in f.read_text(errors="replace").splitlines()
                            if ligne[:1].isalpha() and ":" in ligne]
                    print(f"        clés : {cles}")
                if f.name == "session.db" and session_db is None:
                    session_db = f
        journal = d / "events.jsonl" if d.is_dir() else d
        if journal.is_file() and journal.suffix == ".jsonl":
            with journal.open(encoding="utf-8", errors="replace") as fh:
                for ligne in fh:
                    try:
                        evt = json.loads(ligne)
                    except ValueError:
                        lignes_invalides += 1
                        continue
                    if not isinstance(evt, dict):
                        continue
                    data = evt.get("data")
                    if isinstance(data, dict) and data.get("mcpServerName") and "toolName" in data:
                        data = dict(data, toolName="<outil-mcp>")  # noms d'outils MCP masqués
                        evt = dict(evt, data=data)
                    t = evt.get("type") if isinstance(evt.get("type"), str) else "?"
                    t = t if FORME_ENUM.fullmatch(t) else "?"
                    nombres[t] += 1
                    parcourir(evt, "", par_type[t])

    print(f"\n## Événements : types, chemins de champs, types de valeurs ({lignes_invalides} lignes illisibles)")
    for t, n in nombres.most_common():
        print(f"  [{t}] x{n}")
        for chemin in sorted(par_type[t]):
            valeurs = sorted(par_type[t][chemin])
            suite = f" (+{len(valeurs) - 15})" if len(valeurs) > 15 else ""
            print(f"      {chemin}: {', '.join(valeurs[:15])}{suite}")

    for titre, chemin in (("session-store.db", home / "session-store.db"), ("session.db (une session)", session_db)):
        if chemin and chemin.is_file():
            print(f"\n## {titre} : .schema")
            for sql in schema_sqlite(chemin):
                print("  " + sql.replace("\n", "\n  "))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
