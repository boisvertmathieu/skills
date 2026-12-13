#!/usr/bin/env python3
"""Orchestrateur de session-retro.

Une exécution :
1. vide la file d'export locale vers le collecteur OTLP (s'il répond) ;
2. choisit les sessions Copilot CLI terminées et pas encore analysées ;
3. pour chacune : extraction déterministe, classification via Copilot,
   validation stricte, mise en file des findings ;
4. vide de nouveau la file.

Plafonds : nombre de sessions et budget de tokens par exécution, taille du
résumé par session. Idempotence : une session analysée ne l'est plus jamais et
un finding accepté par le collecteur n'est plus renvoyé.

Options :
  --dry-run            appelle Copilot et affiche la charge sans envoi OTLP ni marquage
  --rapport            produit un rapport local détaillé (sans export OTLP ni marquage)
  --lister             liste localement les sessions Copilot CLI récentes
  --heures N           limite aux sessions actives dans les N dernières heures
  --inclure-analysees  avec --dry-run ou --rapport, inclut les sessions déjà analysées
  --inclure-en-cours   avec --dry-run ou --rapport, inclut les sessions encore en cours
  --status             affiche l'état local et quitte
  --digest ID          affiche le résumé local d'une session (aucun appel au modèle)
"""
from __future__ import annotations

import argparse
try:
    import fcntl
except ImportError:  # Windows : délégation vers WSL avant toute pose de verrou
    fcntl = None  # type: ignore[assignment]
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config as configuration  # noqa: E402
import copilot_format  # noqa: E402
import extract  # noqa: E402
import llm  # noqa: E402
import otlp  # noqa: E402
from modele import SessionDisque  # noqa: E402
from pseudo import ErreurCle, Pseudonymiseur, identifiant_dev, lire_cle  # noqa: E402
from state import STATUTS_FINAUX, ErreurEtat, Etat, iso, maintenant  # noqa: E402
from validate import MOTIF_NOM, charger_schema, schema_avec_noms, valider  # noqa: E402

CODE_OK, CODE_ERREUR, CODE_CONFIG, CODE_FUITE = 0, 1, 2, 3
MARGE_SORTIE_TOKENS = 1500  # réponse du modèle, ajoutée à l'estimation du prompt
LIMITES_SANS_EXTRAITS = "Types indisponibles sans extrait utilisateur : " + ", ".join(llm.TYPES_AVEC_EXTRAIT)


def heure(date: Optional[datetime]) -> str:
    date = (date or maintenant()).astimezone(timezone.utc)
    return iso(date.replace(minute=0, second=0, microsecond=0))


def journal(message: str) -> None:
    print(message, file=sys.stderr)


_VARS_CHEMIN_WSL = frozenset({
    "SESSION_RETRO_CONFIG",
    "SESSION_RETRO_STATE_DIR",
    "SESSION_RETRO_COPILOT_HOME",
    "SESSION_RETRO_COPILOT_BIN",
    "SESSION_RETRO_HMAC_KEY_FILE",
    "SESSION_RETRO_OTLP_HEADERS_FILE",
    "SESSION_RETRO_OTLP_CA_FILE",
    "SESSION_RETRO_NOMS_AUTORISES_FILE",
})
_MOTIF_UNC_WSL = re.compile(r"^(?:\\\\|//)wsl(?:\.localhost|\$)[\\/]([^\\/]+)([\\/].*)$", re.I)
_MOTIF_LECTEUR_WIN = re.compile(r"^([A-Za-z]):[\\/](.*)$")


def _est_chemin_windows(valeur: str) -> bool:
    return bool(_MOTIF_LECTEUR_WIN.match(valeur) or _MOTIF_UNC_WSL.match(valeur))


def _distro_depuis_unc(chemin: Path) -> str:
    m = _MOTIF_UNC_WSL.match(str(chemin))
    return m.group(1) if m else ""


def _chemin_windows_vers_wsl(chemin: Path, distro: str = "") -> str:
    """Convertit un chemin Windows en chemin WSL (via wslpath, sinon repli /mnt/<lecteur>)."""
    brut = str(chemin)
    unc = _MOTIF_UNC_WSL.match(brut)
    if unc:
        return unc.group(2).replace("\\", "/")
    commande = ["wsl.exe", *(["-d", distro] if distro else []), "--exec", "wslpath", "-a", brut]
    try:
        res = subprocess.run(
            commande, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    lecteur = _MOTIF_LECTEUR_WIN.match(brut)
    if lecteur:
        return f"/mnt/{lecteur.group(1).lower()}/{lecteur.group(2).replace(chr(92), '/')}"
    return brut.replace("\\", "/")


def _env_vers_wsl(env: Dict[str, str], distro: str = "") -> Dict[str, str]:
    """Transmet uniquement les variables SESSION_RETRO_* (hors WSL_DISTRO) via WSLENV."""
    sortie = dict(env)
    existantes = [
        e for e in sortie.get("WSLENV", "").split(":")
        if e and not e.split("/", 1)[0].upper().startswith(("OTEL_", "COPILOT_OTEL_", "SESSION_RETRO_"))
    ]
    for cle in sorted(sortie):
        if cle.startswith("SESSION_RETRO_") and cle != "SESSION_RETRO_WSL_DISTRO":
            if cle in _VARS_CHEMIN_WSL and _est_chemin_windows(sortie[cle]):
                sortie[cle] = _chemin_windows_vers_wsl(Path(sortie[cle]), distro)
            existantes.append(cle)
    if existantes:
        sortie["WSLENV"] = ":".join(existantes)
    elif "WSLENV" in sortie:
        del sortie["WSLENV"]
    return sortie


def _deleguer_wsl(argv: List[str], script: Optional[Path] = None, distro: Optional[str] = None) -> int:
    """Exécute session_retro.py dans WSL afin d'utiliser la session GitHub Copilot de l'utilisateur."""
    script_resolu = (
        Path(__file__).resolve()
        if script is None
        else (script if _est_chemin_windows(str(script)) else script.resolve())
    )
    distribution = (
        distro if distro is not None else os.environ.get("SESSION_RETRO_WSL_DISTRO", "").strip()
    ) or _distro_depuis_unc(script_resolu)
    if distribution.startswith("-"):
        journal("SESSION_RETRO_WSL_DISTRO invalide.")
        return CODE_CONFIG
    cible = _chemin_windows_vers_wsl(script_resolu, distribution)
    commande = ["wsl.exe", *(["-d", distribution] if distribution else []), "--exec", "python3", "-X", "utf8", cible, *argv]
    try:
        resultat = subprocess.run(commande, env=_env_vers_wsl(dict(os.environ), distribution), check=False)
        return resultat.returncode
    except FileNotFoundError:
        journal("wsl.exe introuvable : exécutez session-retro dans WSL.")
        return CODE_CONFIG
    except OSError as exc:
        journal(f"impossible de lancer WSL : {exc}")
        return CODE_CONFIG


class Verrou:
    """Verrou exclusif non bloquant (le wrapper run.sh pose aussi un flock)."""

    def __init__(self, chemin: Path):
        self.chemin = chemin
        self.fichier = None

    def __enter__(self) -> bool:
        if os.environ.get("SESSION_RETRO_LOCK_HELD") == "1" or fcntl is None:
            return True
        self.chemin.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.fichier = open(self.chemin, "a+")
        try:
            fcntl.flock(self.fichier.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def __exit__(self, *_: Any) -> None:
        if self.fichier is not None:
            self.fichier.close()


class Execution:
    def __init__(
        self,
        cfg: configuration.Config,
        dry_run: bool,
        max_sessions: int,
        max_tokens: int,
        *,
        heures: Optional[int] = None,
        inclure_analysees: bool = False,
        inclure_en_cours: bool = False,
        rapport: bool = False,
    ):
        self.cfg = cfg
        self.dry_run = dry_run
        self.rapport = rapport
        self.max_sessions = max_sessions
        self.max_tokens = max_tokens
        self.heures = heures
        self.inclure_analysees = inclure_analysees and dry_run
        self.inclure_en_cours = inclure_en_cours and dry_run
        self.etat = Etat(cfg.dossier_etat)
        self.file = otlp.File(cfg.dossier_etat / "file")
        self.travail = cfg.dossier_etat / "travail"
        self._travail_resolu = self.travail.resolve()
        self.racine = copilot_format.racine_copilot(cfg.texte("SESSION_RETRO_COPILOT_HOME"))
        self.noms_autorises = set(cfg.noms_autorises()) | set(copilot_format.AGENTS_INTEGRES) | set(copilot_format.SKILLS_INTEGRES)
        self.schema = schema_avec_noms(charger_schema(), self.noms_autorises)
        chemin_cle = cfg.chemin("SESSION_RETRO_HMAC_KEY_FILE")
        if rapport and not chemin_cle.exists():
            # --rapport reste strictement local et n'exporte jamais en OTLP.
            cle = secrets.token_bytes(32)
        else:
            cle = lire_cle(chemin_cle)
        self.pseudo = Pseudonymiseur(cle)
        self.id_dev = self.pseudo.dev(identifiant_dev(cfg.texte("SESSION_RETRO_DEV_ID_SOURCE")))
        self.bilan: Dict[str, int] = {
            "sessions_lues": 0, "sessions_analysees": 0, "sessions_sans_cible": 0, "sessions_en_echec": 0,
            "sessions_en_cours": 0, "sessions_reportees": 0, "cibles_analysees": 0, "appels_modele": 0,
            "reponses_validees": 0, "tokens_estimes": 0,
            "sessions_abandonnees": 0, "erreurs_copilot": 0, "lots_purges": 0,
            "findings": 0, "tokens": 0, "exportes": 0, "lots_rejetes": 0,
        }
        self.findings_dry_run: List[Dict[str, Any]] = []
        self.constats_locaux: List[Dict[str, Any]] = []
        self.cibles_vues: Dict[Tuple[str, str], int] = {}
        self.sessions_deja_analysees: int = 0
        self.sessions_ignorees_plafond: int = 0
        self.derniere_erreur_copilot: str = ""

    def _limite_fenetre(self) -> datetime:
        if self.heures is not None:
            return maintenant() - timedelta(hours=self.heures)
        return maintenant() - timedelta(days=self.cfg.entier("SESSION_RETRO_LOOKBACK_DAYS"))

    # --- sélection
    def candidates(self, forcer: Optional[str] = None) -> List[SessionDisque]:
        sessions = copilot_format.lister_sessions(self.racine)
        if forcer is not None:
            return [s for s in sessions if s.identifiant == forcer]
        limite = self._limite_fenetre()
        max_tentatives = self.cfg.entier("SESSION_RETRO_MAX_TENTATIVES_ANALYSE")
        self.sessions_deja_analysees = 0
        retenues: List[SessionDisque] = []
        for s in sessions:
            if self.etat.est_analyse(s.identifiant):
                continue
            if s.derniere_modification is not None and s.derniere_modification < limite:
                continue
            if not self.inclure_analysees and not self.etat.a_traiter(s.identifiant, max_tentatives):
                self.sessions_deja_analysees += 1
                continue
            retenues.append(s)
        retenues.sort(key=lambda s: (s.derniere_modification or maintenant(), s.identifiant))
        # L'appel en panne reste admissible, mais ne bloque pas les autres à chaque passage.
        apres = self.etat.donnees["reprendre_apres"]
        if apres and not self.dry_run and self.max_sessions > 0 and self.heures is None:
            self.etat.donnees["reprendre_apres"] = None
            for i, session in enumerate(retenues):
                if session.identifiant == apres:
                    return retenues[i + 1:] + retenues[:i + 1]
        return retenues

    def terminee(self, lue: Any) -> bool:
        if lue.terminee:
            return True
        if lue.derniere_activite is None:
            return False
        return maintenant() - lue.derniere_activite >= timedelta(hours=self.cfg.entier("SESSION_RETRO_IDLE_HOURS"))

    def est_session_analyse(self, lue: Any) -> bool:
        repertoire = lue.repertoire_travail or ""
        if not repertoire:
            return False
        try:
            Path(repertoire).resolve().relative_to(self._travail_resolu)
            return True
        except (OSError, ValueError, RuntimeError):
            return False

    # --- construction d'un finding
    def nom_exporte(self, nom: str) -> str:
        nom = nom.strip().lower()
        return nom if nom in self.noms_autorises and MOTIF_NOM.match(nom) else "autre"

    def finding(self, extraction: extract.Extraction, cible: extract.Cible, brut: Dict[str, Any]) -> Dict[str, Any]:
        id_session = self.pseudo.session(extraction.identifiant_session)
        nom_hmac = self.pseudo.nom(cible.type, cible.nom)
        return {
            "version_schema": "1.0",
            "id_finding": self.pseudo.finding(extraction.identifiant_session, cible.type, cible.nom, brut["type"], brut["categorie"]),
            "id_session": id_session,
            "id_dev": self.id_dev,
            "date_session": heure(extraction.debut),
            "date_analyse": heure(None),
            "cible": {
                "type": cible.type,
                "nom": self.nom_exporte(cible.nom),
                "nom_hmac": nom_hmac,
                "origine": cible.origine if cible.origine in ("integre", "personnel", "projet", "plugin", "distant") else "inconnue",
                "declenchement": cible.declenchement,
                "sha256": None,
            },
            "type": brut["type"],
            "categorie": brut["categorie"],
            "suggestions": list(brut["suggestions"]),
            "severite": brut["severite"],
            "confiance": round(float(brut["confiance"]), 2),
            "compteurs": {k: min(1_000_000_000, max(0, int(cible.compteurs[k]))) for k in extract.COMPTEURS},
        }

    # --- analyse
    def compter_appel(self, tokens: Optional[int], estimation: int) -> None:
        self.bilan["appels_modele"] += 1
        if tokens is None:
            self.bilan["tokens_estimes"] += estimation
            tokens = estimation
        self.bilan["tokens"] += tokens

    def classer(self, extraction: extract.Extraction, consignes: str) -> Tuple[List[Tuple[str, Dict[str, Any]]], List[str]]:
        """Conserve la référence locale à côté du constat validé, sans jamais l'exporter."""
        lots = extract.digests_bornes(extraction, self.cfg.extraits, self.cfg.entier("SESSION_RETRO_MAX_TOKENS_SESSION"),
                                      llm.octets_disponibles(consignes))
        prompts = [llm.construire_prompt(consignes, digest) for digest, _ in lots]
        estimations = [extract.estimer_tokens(p) + MARGE_SORTIE_TOKENS for p in prompts]
        if self.bilan["tokens"] + sum(estimations) > self.max_tokens:
            raise extract.BudgetInsuffisant("plafond de tokens insuffisant pour la session complète")

        par_ref = {c.ref: c for c in extraction.cibles}
        resultats: List[Tuple[str, Dict[str, Any]]] = []
        for (digest, _), prompt, estimation in zip(lots, prompts, estimations):
            if self.bilan["tokens"] + estimation > self.max_tokens:
                raise extract.BudgetInsuffisant("plafond de tokens atteint après mesure de l'usage")
            cibles = {c["ref"]: c for c in digest["cibles"]}
            identifiant = str(uuid.uuid4())
            self.etat.noter_analyse(identifiant)
            self.etat.sauvegarder()  # exclure cet appel même en cas d'arrêt brutal
            try:
                resultat = llm.analyser(
                    prompt, set(cibles), self.schema, identifiant,
                    binaire=self.cfg.texte("SESSION_RETRO_COPILOT_BIN"), racine=self.racine,
                    modele=self.cfg.modele, niveau_fusion=self.cfg.niveau_fusion,
                    dossier_travail=self.travail, delai_s=self.cfg.entier("SESSION_RETRO_LLM_TIMEOUT_S"),
                    extra_path=self.cfg.texte("SESSION_RETRO_EXTRA_PATH"),
                )
            except llm.ErreurAnalyse as exc:
                if exc.lance:
                    self.compter_appel(exc.tokens, estimation)
                raise
            self.compter_appel(resultat.tokens, estimation)
            if resultat.erreurs or resultat.sortie is None:
                return [], resultat.erreurs or ["réponse absente"]
            for brut in resultat.sortie["findings"]:
                if not llm.constat_etaye(brut, cibles[brut["cible"]]):
                    return [], [f"constat non étayé par les indices de sa cible ({brut['type']}/{brut['categorie']})"]
                finding = self.finding(extraction, par_ref[brut["cible"]], brut)
                erreurs = valider(finding, self.schema)
                if erreurs:
                    return [], erreurs
                resultats.append((brut["cible"], finding))
            self.bilan["reponses_validees"] += 1
        return resultats, []

    def analyser(self, candidates: List[SessionDisque], forcer: bool) -> None:
        consignes = llm.consignes_classification()
        analysees = 0
        self.sessions_ignorees_plafond = 0
        for idx, disque in enumerate(candidates):
            if analysees >= self.max_sessions:
                self.sessions_ignorees_plafond = len(candidates) - idx
                break
            try:
                lue = copilot_format.lire_session(disque, self.racine, self.cfg.extraits)
            except OSError:
                self.bilan["sessions_reportees"] += 1
                journal("session illisible, ignorée pour cette exécution.")
                continue
            self.bilan["sessions_lues"] += 1
            if self.est_session_analyse(lue):
                self.etat.noter_analyse(lue.identifiant)
                continue
            if not forcer and not self.inclure_en_cours and not self.terminee(lue):
                self.bilan["sessions_en_cours"] += 1
                continue
            extraction = extract.extraire(lue, self.cfg.extraits)
            if not extraction.cibles:
                self.bilan["sessions_sans_cible"] += 1
                if not self.dry_run:
                    self.etat.marquer(lue.identifiant, "sans_cible")
                continue
            avant = self.bilan["appels_modele"]
            try:
                resultats, erreurs = self.classer(extraction, consignes)
            except llm.ErreurAnalyse as exc:
                # Une panne du CLI peut toucher toutes les sessions. Ne pas épuiser
                # leurs tentatives ni répéter un appel voué à l'échec pour chacune.
                self.bilan["erreurs_copilot"] += 1
                self.bilan["sessions_reportees"] += 1
                self.derniere_erreur_copilot = str(exc)
                if exc.lance and not self.dry_run and not forcer and self.heures is None:
                    self.etat.donnees["reprendre_apres"] = lue.identifiant
                journal(f"classification suspendue : {exc}. Session reportée, aucune tentative décomptée.")
                break
            except extract.BudgetInsuffisant as exc:
                self.bilan["sessions_reportees"] += 1
                journal(f"session reportée : {exc}.")
                if self.bilan["appels_modele"] > avant:
                    analysees += 1
                if self.max_tokens - self.bilan["tokens"] < extract.estimer_tokens(consignes) + MARGE_SORTIE_TOKENS:
                    break
                continue
            analysees += 1
            if erreurs:
                self.bilan["sessions_en_echec"] += 1
                journal(f"session rejetée ({len(erreurs)} erreur(s)) : {erreurs[0]}")
                precedent = self.etat.statut(lue.identifiant) or {}
                if not self.dry_run and precedent.get("statut") not in STATUTS_FINAUX:
                    statut = self.etat.marquer_echec(lue.identifiant, self.cfg.entier("SESSION_RETRO_MAX_TENTATIVES_ANALYSE"))
                    if statut == "abandonnee":
                        self.bilan["sessions_abandonnees"] += 1
                    self.etat.sauvegarder()
                continue
            findings = [finding for _, finding in resultats]
            self.bilan["sessions_analysees"] += 1
            self.bilan["cibles_analysees"] += len(extraction.cibles)
            self.bilan["findings"] += len(findings)
            if self.dry_run:
                self.findings_dry_run.extend(findings)
                for cible in extraction.cibles:
                    cle_cible = (cible.type, cible.nom)
                    self.cibles_vues[cle_cible] = self.cibles_vues.get(cle_cible, 0) + 1
                par_ref = {c.ref: c for c in extraction.cibles}
                for ref, finding in resultats:
                    cible = par_ref[ref]
                    self.constats_locaux.append({
                        "session": lue.identifiant,
                        "date_session": finding["date_session"],
                        "cible_type": cible.type,
                        "cible_nom": cible.nom,
                        "cible_origine": cible.origine,
                        "cible_declenchement": cible.declenchement,
                        "categorie": finding["categorie"],
                        "type": finding["type"],
                        "severite": finding["severite"],
                        "confiance": finding["confiance"],
                        "suggestions": list(finding["suggestions"]),
                        "compteurs": dict(cible.compteurs),
                        "signaux": dict(cible.signaux),
                    })
                continue
            if findings:
                self.file.ajouter(findings, self.pseudo.session(lue.identifiant))
            self.etat.marquer(lue.identifiant, "analysee", findings=len(findings))
            self.etat.sauvegarder()

    # --- export
    def noter_purge(self, nombre: int, motif: str) -> None:
        if nombre:
            self.bilan["lots_purges"] += nombre
            journal(f"file : {nombre} lot(s) non exporté(s) supprimé(s) ({motif}).")

    def vider_file(self) -> Optional[otlp.ResultatEnvoi]:
        self.noter_purge(self.file.purger_expires(self.cfg.entier("SESSION_RETRO_QUEUE_MAX_DAYS")), "expiration")
        if configuration.est_endpoint_fictif(self.cfg.texte("SESSION_RETRO_OTLP_ENDPOINT")):
            return None
        dernier = None
        try:
            configuration.hote_otlp(self.cfg.endpoint_logs())
            entetes = self.cfg.entetes_otlp()
            if not otlp.MOTIF_SERVICE.fullmatch(self.cfg.texte("SESSION_RETRO_SERVICE_NAME")):
                raise ValueError
        except (OSError, ValueError):
            journal("export reporté : vérifier destination HTTPS, service et fichier d'en-têtes OTLP privé.")
            return otlp.ResultatEnvoi(False, True, "configuration OTLP invalide")
        for chemin in self.file.fichiers():
            try:
                lot = self.file.lire(chemin)
                if any(valider(f, self.schema) for f in lot):
                    raise ValueError
                findings = [f for f in lot if not self.etat.deja_exporte(f["id_finding"])]
                if not findings:
                    chemin.unlink()
                    continue
                charge = otlp.charge_logs(findings, self.cfg.texte("SESSION_RETRO_SERVICE_NAME"), configuration.VERSION)
                if otlp.verifier_charge(charge, self.schema):
                    raise ValueError
            except (OSError, ValueError, KeyError, RecursionError, OverflowError):
                journal("lot non conforme, mis de côté.")
                self.bilan["lots_rejetes"] += 1
                self.file.rejeter(chemin)
                continue
            corps = json.dumps(charge, ensure_ascii=True, separators=(",", ":")).encode("ascii")
            dernier = otlp.envoyer(
                self.cfg.endpoint_logs(), corps, entetes,
                delai_s=self.cfg.entier("SESSION_RETRO_OTLP_TIMEOUT_S"),
                tentatives=self.cfg.entier("SESSION_RETRO_OTLP_TENTATIVES"),
                fichier_ca=self.cfg.texte("SESSION_RETRO_OTLP_CA_FILE"),
                compression=self.cfg.texte("SESSION_RETRO_OTLP_COMPRESSION"),
            )
            if dernier.succes:
                for finding in findings:
                    self.etat.noter_exporte(finding["id_finding"])
                self.bilan["exportes"] += len(findings)
                chemin.unlink()
                self.etat.sauvegarder()
            elif dernier.reprendre:
                journal(f"export reporté : {dernier.message}")
                break
            else:
                self.bilan["lots_rejetes"] += 1
                journal(f"export non confirmé, fichier mis de côté : {dernier.message}")
                self.file.rejeter(chemin)
        return dernier


def _modele_affiche(cfg: configuration.Config) -> str:
    modele = cfg.modele
    niveau = cfg.niveau_fusion
    if not modele:
        return "défaut Copilot CLI"
    if modele == "fusion" and niveau:
        return f"{modele} {niveau}"
    return modele


def afficher_statut(cfg: configuration.Config) -> int:
    etat = Etat(cfg.dossier_etat)
    file = otlp.File(cfg.dossier_etat / "file")
    for cle_secret in ("SESSION_RETRO_HMAC_KEY_FILE", "SESSION_RETRO_OTLP_HEADERS_FILE"):
        avert = configuration.verifier_permissions(cfg.chemin(cle_secret))
        if avert:
            journal(f"avertissement : {avert}")
    statuts: Dict[str, int] = {}
    for entree in etat.donnees["sessions"].values():
        statuts[entree.get("statut", "?")] = statuts.get(entree.get("statut", "?"), 0) + 1
    fichiers, en_attente = file.compter()
    rejets = len(list(file.rejets.glob("*.json"))) if file.rejets.is_dir() else 0
    try:
        hote = configuration.hote_otlp(cfg.endpoint_logs())
    except ValueError:
        hote = "invalide (export suspendu)"
    print(f"session-retro {configuration.VERSION}")
    print(f"Dossier d'état : {cfg.dossier_etat}")
    print(f"Collecteur OTLP : {hote}" + (" (valeur fictive, export désactivé)" if configuration.est_endpoint_fictif(hote) else ""))
    print(f"Modèle : {_modele_affiche(cfg)}")
    print("Extraits transmis à Copilot : " + ("oui" if cfg.extraits else "non"))
    if not cfg.extraits:
        print(LIMITES_SANS_EXTRAITS)
    derniere = etat.donnees.get("derniere_execution")
    if derniere:
        print(f"Dernière exécution : {derniere.get('le')} ({'simulation' if derniere.get('dry_run') else 'réelle'})")
        print("  " + ", ".join(f"{k} {v}" for k, v in sorted(derniere.get("bilan", {}).items())))
    else:
        print("Dernière exécution : aucune")
    print("Sessions : " + (", ".join(f"{k} {v}" for k, v in sorted(statuts.items())) or "aucune"))
    print(f"File d'export : {fichiers} fichier(s), {en_attente} finding(s) en attente ; {rejets} rejet(s)")
    print(f"Findings acceptés par le collecteur : {len(etat.donnees['exportes'])}")
    print(f"Planification : {planification(cfg)}")
    return CODE_OK


def lister_sessions_locales(cfg: configuration.Config, heures: Optional[int]) -> int:
    """Aperçu local des sessions Copilot CLI récentes (aucun réseau, aucun texte de session)."""
    etat = Etat(cfg.dossier_etat)
    racine = copilot_format.racine_copilot(cfg.texte("SESSION_RETRO_COPILOT_HOME"))
    travail = (cfg.dossier_etat / "travail").resolve()
    limite = (maintenant() - timedelta(hours=heures)) if heures is not None else (
        maintenant() - timedelta(days=cfg.entier("SESSION_RETRO_LOOKBACK_DAYS"))
    )
    inactivite = timedelta(hours=cfg.entier("SESSION_RETRO_IDLE_HOURS"))
    sessions = [
        s for s in copilot_format.lister_sessions(racine)
        if not etat.est_analyse(s.identifiant)
        and (s.derniere_modification is None or s.derniere_modification >= limite)
    ]
    sessions.sort(key=lambda s: (s.derniere_modification or datetime.min.replace(tzinfo=timezone.utc), s.identifiant), reverse=True)
    lignes = []
    for disque in sessions:
        try:
            lue = copilot_format.lire_session(disque, racine, extraits=False)
        except OSError:
            journal("session illisible ignorée.")
            continue
        repertoire = lue.repertoire_travail or ""
        if repertoire:
            try:
                Path(repertoire).resolve().relative_to(travail)
                continue
            except (OSError, ValueError, RuntimeError):
                pass
        terminee = lue.terminee or (lue.derniere_activite is not None and maintenant() - lue.derniere_activite >= inactivite)
        extraction = extract.extraire(lue, extraits=False)
        statut = (etat.statut(lue.identifiant) or {}).get("statut", "nouvelle")
        horodatage = iso(lue.derniere_activite or disque.derniere_modification or maintenant())
        cibles = ", ".join(f"{c.type}:{' '.join(c.nom.split())}" for c in extraction.cibles) or "aucune cible"
        lignes.append(f"{lue.identifiant}  {horodatage}  {'terminee' if terminee else 'en_cours':8s}  {statut:10s}  {cibles}")
    fenetre = f"{heures} dernières heures" if heures is not None else f"{cfg.entier('SESSION_RETRO_LOOKBACK_DAYS')} derniers jours"
    print(f"Sessions Copilot CLI ({fenetre}) : {len(lignes)}")
    for ligne in lignes:
        print(ligne)
    return CODE_OK


def formater_rapport_local(execution: Execution, heures: Optional[int], session_cible: Optional[str] = None) -> str:
    """Rapport local lisible pour rétroaction sur les agents et skills (jamais exporté en OTLP)."""
    if session_cible is not None:
        fenetre = f"session {' '.join(session_cible.split()).replace('`', chr(39))[:8]}"
    elif heures is not None:
        fenetre = f"{heures} dernières heures"
    else:
        fenetre = f"{execution.cfg.entier('SESSION_RETRO_LOOKBACK_DAYS')} derniers jours"
    catalogue = llm.catalogue_suggestions()
    ordre_cat = {"erreur": 0, "amelioration": 1, "bon_coup": 2}
    ordre_sev = {"critique": 0, "elevee": 1, "moyenne": 2, "faible": 3, "info": 4}
    bilan = execution.bilan
    modele_md = _modele_affiche(execution.cfg).replace("`", "'")
    lignes = [
        f"# Rétrospective locale session-retro ({fenetre})",
        "",
        f"- Modèle : `{modele_md}` (local uniquement, aucun export OTLP)",
        f"- Sessions lues : {bilan['sessions_lues']} | analysées : {bilan['sessions_analysees']} | sans cible : {bilan['sessions_sans_cible']} | en cours : {bilan['sessions_en_cours']} | reportées : {bilan['sessions_reportees']} | rejetées : {bilan['sessions_en_echec']}",
        f"- Constats validés : {bilan['findings']} (erreurs : {sum(1 for c in execution.constats_locaux if c['categorie'] == 'erreur')}, améliorations : {sum(1 for c in execution.constats_locaux if c['categorie'] == 'amelioration')}, bons coups : {sum(1 for c in execution.constats_locaux if c['categorie'] == 'bon_coup')})",
    ]
    if bilan["erreurs_copilot"] > 0:
        detail = f" ({execution.derniere_erreur_copilot})" if execution.derniere_erreur_copilot else ""
        lignes.append(
            f"- **Rapport incomplet** : {bilan['erreurs_copilot']} erreur(s) Copilot CLI "
            f"ont interrompu la classification{detail}."
        )
    if execution.sessions_deja_analysees > 0:
        lignes.append(
            f"- Sessions déjà traitées sur la période : {execution.sessions_deja_analysees} ignorée(s) "
            "(ajoutez `--inclure-analysees` pour les inclure dans le rapport local)."
        )
    if bilan["sessions_en_cours"] > 0:
        lignes.append(
            f"- Sessions en cours : {bilan['sessions_en_cours']} ignorée(s) "
            f"(sans arrêt explicite ni {execution.cfg.entier('SESSION_RETRO_IDLE_HOURS')} h d'inactivité) ; "
            "ajoutez `--inclure-en-cours` pour les inclure dans le rapport local "
            "(ou utilisez `--lister` puis `--session <id> --rapport`)."
        )
    if execution.sessions_ignorees_plafond > 0:
        lignes.append(
            f"- Plafond `--max-sessions` ({execution.max_sessions}) atteint : "
            f"{execution.sessions_ignorees_plafond} session(s) candidate(s) non examinée(s) "
            "(augmentez `--max-sessions` pour un rapport complet)."
        )
    if not execution.cfg.extraits:
        lignes.append(f"- Note : {LIMITES_SANS_EXTRAITS}")
    if not execution.constats_locaux:
        lignes.append("")
        lignes.append("Aucun constat validé sur la période sélectionnée.")
        if execution.cibles_vues:
            vues = ", ".join(
                f"{t} `{' '.join(n.split()).replace('`', chr(39))}` ({nb} session(s))"
                for (t, n), nb in sorted(execution.cibles_vues.items())
            )
            lignes.append(f"- Cibles analysées sans constat notable : {vues}")
        return "\n".join(lignes)

    par_cible: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    actions_correctives: Counter = Counter()
    cibles_par_action: Dict[str, List[str]] = {}
    gravite_par_action: Dict[str, int] = {}
    for constat in execution.constats_locaux:
        par_cible.setdefault((constat["cible_type"], constat["cible_nom"]), []).append(constat)
        if constat["categorie"] in ("erreur", "amelioration"):
            nom_affiche = f"{constat['cible_type']}:{' '.join(constat['cible_nom'].split()).replace('`', chr(39))}"
            sev = ordre_sev[constat["severite"]]
            for code in constat["suggestions"]:
                actions_correctives[code] += 1
                gravite_par_action[code] = min(gravite_par_action.get(code, 99), sev)
                if nom_affiche not in cibles_par_action.setdefault(code, []):
                    cibles_par_action[code].append(nom_affiche)

    if actions_correctives:
        lignes.append("")
        lignes.append("## Synthèse des actions prioritaires")
        for code, nb in sorted(actions_correctives.items(), key=lambda kv: (-kv[1], gravite_par_action[kv[0]], kv[0])):
            sens = f" — {catalogue[code]}" if code in catalogue else ""
            concernees = ", ".join(f"`{c}`" for c in sorted(cibles_par_action[code]))
            lignes.append(f"- `{code}` ({nb}x, {concernees}){sens}")

    for (type_cible, nom_cible), elements in sorted(
        par_cible.items(),
        key=lambda kv: (min(ordre_cat[x["categorie"]] for x in kv[1]), min(ordre_sev[x["severite"]] for x in kv[1]), kv[0]),
    ):
        nom_propre = " ".join(nom_cible.split()).replace("`", "'")
        lignes.append("")
        lignes.append(f"## {type_cible} `{nom_propre}` ({len(elements)} constat(s))")
        elements.sort(key=lambda x: (ordre_cat[x["categorie"]], ordre_sev[x["severite"]], -x["confiance"], x["date_session"]))
        for c in elements:
            sid_propre = " ".join(c["session"].split()).replace("`", "'")[:8]
            lignes.append(
                f"- **[{c['categorie']}]** `{c['type']}` — sévérité `{c['severite']}`, confiance `{c['confiance']:.2f}` "
                f"(session `{sid_propre}`, {c['date_session']}, origine `{c['cible_origine']}`, déclenchement `{c['cible_declenchement']}`)"
            )
            if c["suggestions"]:
                details = [f"`{code}` ({catalogue[code]})" if code in catalogue else f"`{code}`" for code in c["suggestions"]]
                lignes.append("  - Suggestions : " + " ; ".join(details))
            cpt = c["compteurs"]
            lignes.append(
                f"  - Compteurs : invocations={cpt['invocations']}, outils={cpt['appels_outils']}, "
                f"echecs_outils={cpt['echecs_outils']}, refus_permission={cpt['refus_permission']}, "
                f"messages_utilisateur={cpt['messages_utilisateur']}, interruptions={cpt['interruptions']}, "
                f"erreurs={cpt['erreurs']}, duree_s={cpt['duree_s']}, tokens={cpt['tokens']}"
            )
            if c["signaux"]:
                sig = ", ".join(f"{k}={v}" for k, v in sorted(c["signaux"].items()))
                lignes.append(f"  - Signaux locaux : {sig}")
    sans_constat = sorted(set(execution.cibles_vues) - set(par_cible))
    if sans_constat:
        lignes.append("")
        vues = ", ".join(
            f"{t} `{' '.join(n.split()).replace('`', chr(39))}` ({execution.cibles_vues[(t, n)]} session(s))"
            for t, n in sans_constat
        )
        lignes.append(f"Cibles analysées sans constat notable : {vues}")
    return "\n".join(lignes)


def planification(cfg: Optional[configuration.Config] = None) -> str:
    dossier_cfg = (cfg.dossier_configuration if cfg and cfg.dossier_configuration else configuration.dossier_config())
    marqueur = dossier_cfg / "planificateur"
    try:
        etat = marqueur.read_text(encoding="utf-8-sig").strip() if marqueur.is_file() else ""
    except (OSError, UnicodeDecodeError):
        etat = ""
    if shutil.which("systemctl"):
        try:
            sortie = subprocess.run(
                ["systemctl", "--user", "show", "session-retro.timer", "--property=ActiveState,NextElapseUSecRealtime"],
                capture_output=True, text=True, timeout=5, check=False,
            ).stdout
            valeurs = dict(l.split("=", 1) for l in sortie.splitlines() if "=" in l)
            if valeurs.get("ActiveState") == "active":
                timer = f"timer systemd actif, prochaine exécution {valeurs.get('NextElapseUSecRealtime') or 'inconnue'}"
                return f"{timer}. {etat}" if "Windows" in etat else timer
        except (OSError, subprocess.SubprocessError):
            pass
    return etat or "aucune détectée"


def main(argv: Optional[List[str]] = None) -> int:
    arguments_bruts = sys.argv[1:] if argv is None else list(argv)
    if sys.platform == "win32":
        return _deleguer_wsl(arguments_bruts)

    parser = argparse.ArgumentParser(description="Rétrospective des sessions Copilot CLI, exportée en logs OTLP.")
    parser.add_argument("--dry-run", action="store_true", help="appeler Copilot et afficher la charge sans export OTLP ni marquage")
    parser.add_argument("--rapport", action="store_true", help="produire un rapport local détaillé (modèle Copilot, sans export OTLP ni marquage)")
    parser.add_argument("--lister", action="store_true", help="lister localement les sessions Copilot CLI récentes (sans appel au modèle ni OTLP)")
    parser.add_argument("--status", action="store_true", help="afficher l'état local et quitter")
    parser.add_argument("--digest", metavar="ID", help="afficher le résumé local d'une session, sans appel au modèle")
    parser.add_argument("--session", metavar="ID", help="analyser seulement cette session (même si elle est récente)")
    parser.add_argument("--heures", type=int, help="limiter aux sessions actives dans les N dernières heures (ex. 24)")
    parser.add_argument("--inclure-analysees", action="store_true", help="avec --dry-run ou --rapport, inclure les sessions déjà analysées")
    parser.add_argument("--inclure-en-cours", action="store_true", help="avec --dry-run ou --rapport, inclure les sessions encore actives ou sans arrêt explicite")
    parser.add_argument("--max-sessions", type=int, help="plafond de sessions analysées pour cette exécution")
    parser.add_argument("--max-tokens", type=int, help="plafond de tokens pour cette exécution")
    args = parser.parse_args(arguments_bruts)

    if args.heures is not None and args.heures < 1:
        journal("--heures doit être strictement positif.")
        return CODE_CONFIG
    if args.max_sessions is not None and args.max_sessions < 0:
        journal("--max-sessions doit être positif ou nul.")
        return CODE_CONFIG
    if args.max_tokens is not None and args.max_tokens < 0:
        journal("--max-tokens doit être positif ou nul.")
        return CODE_CONFIG
    modes_actifs = [
        drapeau for drapeau, actif in (
            ("--status", args.status),
            ("--lister", args.lister),
            ("--digest", args.digest is not None),
            ("--dry-run", args.dry_run),
            ("--rapport", args.rapport),
        ) if actif
    ]
    if len(modes_actifs) > 1:
        journal(f"options exclusives combinées ({', '.join(modes_actifs)}) : choisissez un seul mode.")
        return CODE_CONFIG
    if args.session is not None and (args.status or args.lister or args.digest is not None):
        journal("--session ne peut pas être combiné avec --status, --lister ou --digest.")
        return CODE_CONFIG
    if args.inclure_analysees and not (args.dry_run or args.rapport):
        journal("--inclure-analysees est réservé à --dry-run ou --rapport pour préserver l'idempotence OTLP.")
        return CODE_CONFIG
    if args.inclure_en_cours and not (args.dry_run or args.rapport):
        journal("--inclure-en-cours est réservé à --dry-run ou --rapport pour éviter d'exporter des sessions incomplètes.")
        return CODE_CONFIG

    try:
        cfg = configuration.charger()
    except configuration.ErreurConfig as exc:
        journal(str(exc))
        return CODE_CONFIG
    if args.status:
        configuration.avertir(cfg)
        try:
            return afficher_statut(cfg)
        except ErreurEtat as exc:
            journal(str(exc))
            return CODE_CONFIG

    if args.lister:
        if args.heures is None and cfg.entier("SESSION_RETRO_LOOKBACK_DAYS") < 1:
            journal("SESSION_RETRO_LOOKBACK_DAYS doit être strictement positif.")
            return CODE_CONFIG
        if cfg.entier("SESSION_RETRO_IDLE_HOURS") < 0:
            journal("SESSION_RETRO_IDLE_HOURS doit être positif ou nul.")
            return CODE_CONFIG
        try:
            return lister_sessions_locales(cfg, args.heures)
        except ErreurEtat as exc:
            journal(str(exc))
            return CODE_CONFIG

    if args.digest is not None:
        racine = copilot_format.racine_copilot(cfg.texte("SESSION_RETRO_COPILOT_HOME"))
        sessions = [s for s in copilot_format.lister_sessions(racine) if s.identifiant == args.digest]
        if not sessions:
            journal("session introuvable")
            return CODE_ERREUR
        try:
            lue = copilot_format.lire_session(sessions[0], racine, cfg.extraits)
        except OSError:
            journal("session illisible")
            return CODE_ERREUR
        extraction = extract.extraire(lue, cfg.extraits)
        try:
            lots = extract.digests_bornes(extraction, cfg.extraits, cfg.entier("SESSION_RETRO_MAX_TOKENS_SESSION"),
                                          llm.octets_disponibles(llm.consignes_classification()))
        except extract.BudgetInsuffisant as exc:
            journal(str(exc))
            return CODE_CONFIG
        sortie = [{"tokens_estimes": t, "digest": d} for d, t in lots]
        print(json.dumps(sortie[0] if len(sortie) == 1 else {"lots": sortie}, ensure_ascii=False, indent=2))
        return CODE_OK

    if args.heures is None and args.session is None and cfg.entier("SESSION_RETRO_LOOKBACK_DAYS") < 1:
        journal("SESSION_RETRO_LOOKBACK_DAYS doit être strictement positif.")
        return CODE_CONFIG
    max_sessions = args.max_sessions if args.max_sessions is not None else cfg.entier("SESSION_RETRO_MAX_SESSIONS")
    max_tokens = args.max_tokens if args.max_tokens is not None else cfg.entier("SESSION_RETRO_MAX_TOKENS_RUN")
    if max_sessions < 0 or max_tokens < 0:
        journal("SESSION_RETRO_MAX_SESSIONS et SESSION_RETRO_MAX_TOKENS_RUN doivent être positifs ou nuls.")
        return CODE_CONFIG
    if cfg.entier("SESSION_RETRO_IDLE_HOURS") < 0:
        journal("SESSION_RETRO_IDLE_HOURS doit être positif ou nul.")
        return CODE_CONFIG
    if (cfg.entier("SESSION_RETRO_LLM_TIMEOUT_S") < 1 or cfg.entier("SESSION_RETRO_OTLP_TIMEOUT_S") < 1
            or cfg.entier("SESSION_RETRO_OTLP_TENTATIVES") < 1
            or cfg.entier("SESSION_RETRO_MAX_TENTATIVES_ANALYSE") < 1 or cfg.entier("SESSION_RETRO_MAX_TOKENS_SESSION") < 1):
        journal("les délais, tentatives et plafond de résumé doivent être strictement positifs.")
        return CODE_CONFIG

    mode_local = args.dry_run or args.rapport
    with Verrou(cfg.dossier_etat / "session-retro.lock") as acquis:
        if not acquis:
            journal("une autre exécution est en cours : abandon.")
            return CODE_OK
        try:
            execution = Execution(
                cfg, mode_local,
                max_sessions,
                max_tokens,
                heures=args.heures,
                inclure_analysees=args.inclure_analysees,
                inclure_en_cours=args.inclure_en_cours,
                rapport=args.rapport,
            )
        except ErreurCle as exc:
            journal(f"{exc} — lancez scripts/install.sh pour créer la configuration.")
            return CODE_CONFIG
        except (ErreurEtat, configuration.ErreurConfig) as exc:
            journal(str(exc))
            return CODE_CONFIG
        configuration.avertir(cfg, ignorer_endpoint_fictif=args.rapport)

        candidates = execution.candidates(args.session)
        if args.session is not None and not candidates:
            journal("session introuvable")
            return CODE_ERREUR
        max_fichiers = cfg.entier("SESSION_RETRO_QUEUE_MAX_FILES")
        if not mode_local and (max_fichiers < 1 or cfg.entier("SESSION_RETRO_QUEUE_MAX_DAYS") < 1):
            journal("les plafonds de rétention de la file doivent être strictement positifs.")
            return CODE_CONFIG

        resultat = None if mode_local else execution.vider_file()
        execution.analyser(candidates, args.session is not None)
        if not mode_local:
            if not (resultat and resultat.reprendre):
                resultat = execution.vider_file() or resultat
            execution.noter_purge(execution.file.limiter(max_fichiers), "plafond de fichiers")

        if args.rapport:
            print(formater_rapport_local(execution, args.heures, args.session))
        elif args.dry_run:
            charge = otlp.charge_logs(execution.findings_dry_run, cfg.texte("SESSION_RETRO_SERVICE_NAME"), configuration.VERSION)
            erreurs = otlp.verifier_charge(charge, execution.schema)
            if erreurs:
                journal("charge non conforme : " + erreurs[0])
                return CODE_FUITE
            print(json.dumps(charge, ensure_ascii=False, indent=2))
        execution.etat.donnees["derniere_execution"] = {"le": iso(maintenant()), "dry_run": mode_local, "bilan": execution.bilan}
        execution.etat.purger()
        execution.etat.sauvegarder()
        if not cfg.extraits:
            journal(LIMITES_SANS_EXTRAITS)
        journal(
            "bilan : " + ", ".join(f"{k} {v}" for k, v in execution.bilan.items())
            + (f" ; export : {otlp.resultat_texte(resultat)}" if not mode_local else " ; simulation, aucun envoi OTLP")
        )
    return CODE_ERREUR if execution.bilan["erreurs_copilot"] else CODE_OK


if __name__ == "__main__":
    sys.exit(main())
