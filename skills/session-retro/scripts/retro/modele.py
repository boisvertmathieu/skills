"""Appel du modèle par `copilot -p`, avec le minimum de permissions.

Le prompt ne contient que les instructions de SKILL.md et le dossier de métadonnées
(validé contre schema/dossier.schema.json avant l'appel). Attention : `copilot -p`
s'exécute sur le poste, mais l'inférence a lieu chez GitHub Copilot ; c'est pourquoi le
dossier ne contient aucun texte de session.

Options de Copilot CLI 1.0.124 vérifiées par `copilot --help` dans un environnement
isolé (l'analyse réelle, avec authentification, reste À VALIDER) :
  --available-tools=        aucun outil visible par le modèle
  --deny-tool=…             refus explicites (shell, write, read, url, memory) : gagnent sur tout
  --disable-builtin-mcps    coupe github-mcp-server et githubiq
  --disable-mcp-server N    coupe chaque serveur MCP de l'utilisateur
  --no-custom-instructions  ignore AGENTS.md et apparentés
  --no-ask-user, --disallow-temp-dir, --sync-session=off, --no-auto-update
  --session-id UUID         identifie la session d'analyse, exclue ensuite de la rétro
  --usage-output-file F     tokens réellement consommés
  -s                        réponse seule, sans statistiques
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

MARQUE_DEBUT = "<!-- debut-instructions-classification -->"
MARQUE_FIN = "<!-- fin-instructions-classification -->"
TAILLE_MAX_ARGUMENT = 120_000  # Linux : MAX_ARG_STRLEN = 128 Kio par argument


class ErreurModele(RuntimeError):
    pass


class PromptTropGros(ErreurModele):
    pass


@dataclass
class ReponseModele:
    texte: str
    tokens: int
    tokens_mesures: bool
    id_session: str


def instructions(skill_md: Path) -> str:
    texte = skill_md.read_text(encoding="utf-8")
    debut, fin = texte.find(MARQUE_DEBUT), texte.find(MARQUE_FIN)
    if debut < 0 or fin < debut:
        raise ErreurModele("SKILL.md : marqueurs des instructions de classification introuvables")
    return texte[debut + len(MARQUE_DEBUT):fin].strip()


def construire_prompt(consignes: str, dossier: dict) -> str:
    return (
        f"{consignes}\n\n## Dossier à classer\n\n```json\n"
        f"{json.dumps(dossier, ensure_ascii=False, separators=(',', ':'), sort_keys=True)}\n```\n\n"
        "Réponds uniquement avec l'objet JSON conforme à `reponse_modele`, sans aucun autre texte."
    )


def estimer_tokens(texte: str) -> int:
    return math.ceil(len(texte) / 3.5)


def commande(cfg_modele: dict, prompt: str, id_session: str, bac_a_sable: Path, fichier_usage: Path,
             serveurs_mcp: list[str]) -> list[str]:
    cmd = list(cfg_modele["commande"]) + [
        "-p", prompt, "-s",
        "--available-tools=",
        "--deny-tool=shell", "--deny-tool=write", "--deny-tool=read", "--deny-tool=url", "--deny-tool=memory",
        "--disable-builtin-mcps", "--no-custom-instructions", "--no-ask-user", "--disallow-temp-dir",
        "--sync-session=off", "--no-auto-update", "--stream", "off", "--no-color", "--log-level", "none",
        "--session-id", id_session, "--usage-output-file", str(fichier_usage), "-C", str(bac_a_sable),
    ]
    for nom in serveurs_mcp:
        cmd += ["--disable-mcp-server", nom]
    if cfg_modele.get("nom"):
        cmd += ["--model", cfg_modele["nom"]]
    return cmd


def appeler(cfg_modele: dict, prompt: str, dossier_etat: Path, serveurs_mcp: list[str]) -> ReponseModele:
    if len(prompt.encode("utf-8")) > TAILLE_MAX_ARGUMENT:
        raise PromptTropGros("prompt trop gros pour un argument de ligne de commande")
    bac_a_sable = dossier_etat / "bac-a-sable"
    bac_a_sable.mkdir(parents=True, exist_ok=True, mode=0o700)
    id_session = str(uuid.uuid4())
    fichier_usage = dossier_etat / f"usage-{id_session}.json"
    env = dict(os.environ, NO_COLOR="1")
    env.pop("SESSION_RETRO_CONFIG", None)
    try:
        proc = subprocess.run(
            commande(cfg_modele, prompt, id_session, bac_a_sable, fichier_usage, serveurs_mcp),
            cwd=bac_a_sable, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=cfg_modele.get("delai_s", 240),
        )
    except FileNotFoundError as e:
        raise ErreurModele("commande copilot introuvable (modele.commande)") from e
    except subprocess.TimeoutExpired as e:
        raise ErreurModele("délai dépassé pour copilot -p") from e
    finally:
        tokens_mesures = _lire_usage(fichier_usage)
        try:
            fichier_usage.unlink()
        except OSError:
            pass
    if proc.returncode != 0:
        # Le message d'erreur de copilot n'est pas journalisé : il pourrait citer le prompt.
        raise ErreurModele(f"copilot -p a échoué (code {proc.returncode})")
    sortie = proc.stdout or ""
    if tokens_mesures is not None:
        return ReponseModele(sortie, tokens_mesures, True, id_session)
    return ReponseModele(sortie, estimer_tokens(prompt) + estimer_tokens(sortie), False, id_session)


def _lire_usage(chemin: Path) -> int | None:
    """Total des tokens d'entrée et de sortie. À VALIDER : structure exacte du fichier ;
    on accepte {inputTokens, outputTokens} à la racine, ou sous « usage » / « totals »."""
    try:
        donnees = json.loads(chemin.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    for noeud in (donnees, donnees.get("usage") if isinstance(donnees, dict) else None,
                  donnees.get("totals") if isinstance(donnees, dict) else None):
        if isinstance(noeud, dict):
            entree, sortie = noeud.get("inputTokens"), noeud.get("outputTokens")
            if isinstance(entree, int) and isinstance(sortie, int):
                return entree + sortie
    return None


def extraire_json(texte: str) -> str:
    """Accepte un objet JSON seul, éventuellement dans un bloc ```json ; rien d'autre."""
    t = texte.strip()
    if t.startswith("```"):
        lignes = t.splitlines()
        if len(lignes) >= 2 and lignes[-1].strip() == "```" and lignes[0].strip() in ("```", "```json"):
            t = "\n".join(lignes[1:-1]).strip()
    return t
