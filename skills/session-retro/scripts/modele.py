"""Modèle normalisé d'une session, indépendant du format de l'agent.

copilot_format.py est le seul module qui connaît le format sur disque de
Copilot CLI. Il le traduit en objets de ce module ; le reste du code
(extracteur, orchestrateur) ne voit que ces objets.

Genres de faits (Fait.genre) et champs utilisés :
- debut                : modele
- fin                  : normale (bool)
- message_utilisateur  : texte
- message_assistant    : texte, a_texte (bool, défaut True), agent, rang
- skill                : nom, origine, declenchement, agent, chemin_declare, empreinte (comparaison locale)
- agent_debut          : nom, appel, instance (facultatif), agent
- agent_fin            : nom, appel, instance (facultatif), succes, annule, duree_ms, tokens, appels_outils, texte (erreur), rang
- agent_selection      : nom          (agent personnalisé choisi pour la session principale)
- agent_deselection    : —
- outil                : nom, appel, succes (bool ou None), texte (erreur), agent ; au lancement si connu.
                         rang_debut et rang_fin (facultatifs) distinguent appels successifs et parallèles.
- permission           : accordee (bool), agent
- interruption         : utilisateur (bool, uniquement si l'origine est explicite)
- erreur               : texte
- usage                : tokens, agent
- compaction           : —
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

GENRES = {
    "debut", "fin", "message_utilisateur", "message_assistant", "skill", "agent_debut", "agent_fin",
    "agent_selection", "agent_deselection", "outil", "permission", "interruption", "erreur", "usage",
    "compaction",
}

# Valeurs normalisées.
ORIGINES = ("integre", "personnel", "projet", "plugin", "distant", "inconnue")
DECLENCHEMENTS = ("utilisateur", "agent", "contexte", "inconnu")


@dataclass
class Fait:
    genre: str
    horodatage: Optional[datetime]
    # agent : identifiant d'instance du sous-agent qui a produit le fait, None pour l'agent principal.
    agent: Optional[str] = None
    champs: Dict[str, Any] = field(default_factory=dict)

    def get(self, cle: str, defaut: Any = None) -> Any:
        return self.champs.get(cle, defaut)


@dataclass
class SessionDisque:
    """Une session trouvée sur disque, avant lecture de son contenu."""

    identifiant: str
    dossier: Path
    derniere_modification: Optional[datetime]
    creation: Optional[datetime] = None


@dataclass
class SessionLue:
    identifiant: str
    debut: Optional[datetime]
    derniere_activite: Optional[datetime]
    terminee: bool
    repertoire_travail: Optional[str]
    faits: List[Fait]
    lignes_illisibles: int = 0
    # Origine des agents, résolue par le module de format (nom -> origine).
    agents_connus: Dict[str, str] = field(default_factory=dict)
