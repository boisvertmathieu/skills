#!/usr/bin/env python3
"""session-retro : rétrospective quotidienne des sessions GitHub Copilot CLI.

Usage :
  session_retro.py                 analyse les sessions terminées et envoie les constats
  session_retro.py --dry-run       analyse (appelle le modèle) et affiche la charge OTLP, sans
                                   rien envoyer ni enregistrer
  session_retro.py --extraire      affiche les dossiers remis au modèle, sans l'appeler
  session_retro.py --status        affiche l'état local (dernière exécution, file, compteurs)

Options : --config CHEMIN, --session ID, --max-sessions N, --max-tokens N, --json.
Rien de ce que ce programme affiche ou journalise ne contient de texte de session.
"""

from __future__ import annotations

import argparse
import getpass
import json
import secrets
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from retro import VERSION  # noqa: E402
from retro import config as conf  # noqa: E402
from retro import copilot_format as fmt  # noqa: E402
from retro import findings as fnd  # noqa: E402
from retro import modele, otlp  # noqa: E402
from retro.etat import DejaEnCours, Etat, FileAttente, maintenant_iso, verrou  # noqa: E402
from retro.extracteur import extraire  # noqa: E402
from retro.validation import ErreurValidation, valider_def  # noqa: E402

SKILL_MD = Path(__file__).resolve().parents[1] / "SKILL.md"


def journal(message: str) -> None:
    print(f"session-retro: {message}", file=sys.stderr)


def principal(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="session_retro.py", description="Rétro des sessions Copilot CLI (métadonnées seulement).")
    p.add_argument("--config", help="chemin du fichier de configuration")
    p.add_argument("--dry-run", action="store_true", help="analyse sans envoyer ni enregistrer ; affiche la charge OTLP")
    p.add_argument("--extraire", action="store_true", help="affiche les dossiers remis au modèle, sans l'appeler")
    p.add_argument("--status", action="store_true", help="affiche l'état local")
    p.add_argument("--json", action="store_true", help="avec --status : sortie JSON")
    p.add_argument("--session", help="limite l'analyse à une session (identifiant Copilot)")
    p.add_argument("--max-sessions", type=int, help="plafond de sessions pour cette exécution")
    p.add_argument("--max-tokens", type=int, help="plafond de tokens pour cette exécution")
    p.add_argument("--version", action="version", version=f"session-retro {VERSION}")
    args = p.parse_args(argv)

    try:
        cfg = conf.charger(conf.chemin_config(args.config))
    except conf.ErreurConfig as e:
        journal(f"configuration invalide : {e}")
        return 2
    if args.max_sessions is not None:
        cfg["plafonds"]["sessions_par_execution"] = max(0, args.max_sessions)
    if args.max_tokens is not None:
        cfg["plafonds"]["tokens_par_execution"] = max(0, args.max_tokens)
    dossier = conf.dossier_etat()

    if args.status:
        return afficher_statut(cfg, dossier, args.json, conf.chemin_config(args.config))
    lecture_seule = args.dry_run or args.extraire
    try:
        if lecture_seule:
            return executer(cfg, dossier, args)
        with verrou(dossier):
            return executer(cfg, dossier, args)
    except DejaEnCours:
        journal("une exécution est déjà en cours ; rien à faire")
        return 0


def executer(cfg: dict, dossier: Path, args) -> int:
    lecture_seule = args.dry_run or args.extraire
    maintenant = datetime.now(timezone.utc)
    cle = conf.charger_cle(dossier, creer=not lecture_seule)
    if cle is None:
        journal("aucune clé HMAC (installation non faite) : clé temporaire pour cet essai")
        cle = secrets.token_bytes(32)
    etat = Etat(dossier)
    file = FileAttente(dossier)
    bilan = {"sessions_vues": 0, "analysees": 0, "constats": 0, "rejets_modele": 0, "envoyes": 0,
             "lots_abandonnes": 0, "tokens": 0, "arret": None}

    if not lecture_seule:
        bilan["lots_abandonnes"] = file.purger(cfg["file_attente"]["lots_max"], cfg["file_attente"]["age_max_jours"])
        vider_file(cfg, file, etat, bilan)

    home = fmt.copilot_home(cfg["sessions"]["copilot_home"])
    bac_a_sable = str((dossier / "bac-a-sable").resolve())
    dev = conf.pseudonyme(cle, "dev", getpass.getuser())
    consignes = modele.instructions(SKILL_MD)
    serveurs_mcp = fmt.serveurs_mcp_utilisateur(home)
    catalogue = conf.noms_permis(cfg)
    integres = set(cfg["catalogue"]["agents_integres"])
    tentatives_max = cfg["modele"]["tentatives_par_session"]
    age_max = timedelta(days=cfg["sessions"]["age_max_jours"])
    budget = cfg["plafonds"]["tokens_par_execution"]
    plafond_session = cfg["plafonds"]["tokens_par_session"]
    charge_essai: list[dict] = []
    dossiers_extraits: list[dict] = []

    refs = sorted(fmt.lister_sessions(home), key=lambda r: r.mtime)
    for ref in refs:
        if args.session and ref.id != args.session:
            continue
        pseudo = conf.pseudonyme(cle, "session", ref.id)
        force = bool(args.session) and lecture_seule  # --session ne contourne l'état qu'en essai
        if not force and etat.a_ignorer(pseudo, tentatives_max):
            continue
        if not force and maintenant - datetime.fromtimestamp(ref.mtime, tz=timezone.utc) > age_max:
            continue
        if bilan["analysees"] >= cfg["plafonds"]["sessions_par_execution"]:
            bilan["arret"] = "plafond_sessions"
            break
        session = fmt.lire_session(ref)
        if session.cwd and _meme_chemin(session.cwd, bac_a_sable):
            if not lecture_seule:
                etat.ajouter_interne(pseudo)
            continue
        if not force and not fmt.est_terminee(session, maintenant, cfg["sessions"]["inactivite_heures"]):
            continue
        bilan["sessions_vues"] += 1
        extraction = extraire(session, home, catalogue=catalogue, agents_integres=integres,
                              inclure_principal=cfg["sessions"]["inclure_agent_principal"])
        try:
            valider_def(extraction.dossier, "dossier.schema.json")
        except ErreurValidation as e:
            journal(f"dossier refusé par le garde-fou ({e}) ; session ignorée")
            if not lecture_seule:
                etat.marquer(pseudo, "abandonnee")
            continue
        if not extraction.dossier["cibles"]:
            if not lecture_seule:
                etat.marquer(pseudo, "sans_cible")
            continue
        if args.extraire:
            dossiers_extraits.append(extraction.dossier)
            bilan["analysees"] += 1
            continue
        prompt = modele.construire_prompt(consignes, extraction.dossier)
        estimation = modele.estimer_tokens(prompt)
        if estimation > plafond_session:
            if not lecture_seule:
                etat.marquer(pseudo, "trop_grosse")
            continue
        if estimation > budget:
            bilan["arret"] = "plafond_tokens"
            break
        bilan["analysees"] += 1
        try:
            reponse = modele.appeler(cfg["modele"], prompt, dossier, serveurs_mcp)
        except modele.PromptTropGros:
            if not lecture_seule:
                etat.marquer(pseudo, "trop_grosse")
            continue
        except modele.ErreurModele as e:
            journal(str(e))
            bilan["arret"] = "modele_indisponible"
            break
        if not lecture_seule:
            etat.ajouter_interne(conf.pseudonyme(cle, "session", reponse.id_session))
        budget -= reponse.tokens
        bilan["tokens"] += reponse.tokens
        try:
            jugements = fnd.controler(fnd.lire_reponse(reponse.texte), extraction.dossier)
            constats = fnd.assembler(jugements, extraction, cle=cle, id_session=ref.id, dev=dev, cfg=cfg,
                                     version_skill=VERSION, quand=maintenant,
                                     repli=datetime.fromtimestamp(ref.mtime, tz=timezone.utc))
            if constats:
                otlp.preparer(constats, cfg)  # garde-fou anti-fuite avant toute écriture
        except ErreurValidation as e:
            journal(f"réponse du modèle rejetée : {e}")
            bilan["rejets_modele"] += 1
            if not lecture_seule:
                etat.marquer(pseudo, "reponse_invalide", tentative=True)
                etat.incrementer("reponses_rejetees")
            continue
        bilan["constats"] += len(constats)
        if lecture_seule:
            charge_essai.extend(constats)
        elif constats:
            file.ajouter(pseudo, constats)
            etat.marquer(pseudo, "en_file", tentative=True)
        else:
            etat.marquer(pseudo, "sans_constat", tentative=True)
        if not lecture_seule:
            etat.sauvegarder()  # une interruption ne fait pas réanalyser ce qui est déjà en file

    if args.extraire:
        print(json.dumps(dossiers_extraits, ensure_ascii=False, indent=2))
        _resume(bilan)
        return 0
    if args.dry_run:
        charge, _, _ = otlp.preparer(charge_essai, cfg) if charge_essai else ({"resourceLogs": []}, b"", "")
        print(json.dumps(charge, ensure_ascii=False, indent=2))
        _resume(bilan)
        return 0

    vider_file(cfg, file, etat, bilan)
    etat.donnees["derniere_execution"] = {"le": maintenant_iso(maintenant), **{k: v for k, v in bilan.items()}}
    etat.incrementer("executions")
    etat.incrementer("constats", bilan["constats"])
    etat.purger()
    etat.sauvegarder()
    _resume(bilan)
    return 0


def vider_file(cfg: dict, file: FileAttente, etat: Etat, bilan: dict) -> None:
    """Envoie les lots en attente, du plus ancien au plus récent. Hors ligne : ils restent en file."""
    if not cfg["otlp"]["endpoint"]:
        return
    jeton = conf.lire_jeton(cfg)
    for chemin in file.lots():
        lot = file.lire(chemin)
        try:
            if lot is None:
                raise ErreurValidation("lot illisible")
            permis = conf.noms_permis(cfg)
            for constat in lot["findings"]:
                fnd.valider_constat(constat, cfg, permis)
            _, corps, type_contenu = otlp.preparer(lot["findings"], cfg)
        except ErreurValidation as e:
            journal(f"lot en file rejeté par le validateur : {e}")
            file.rejeter(chemin)
            continue
        resultat = otlp.envoyer(corps, type_contenu, cfg, jeton)
        if resultat.statut == "ok":
            file.retirer(chemin)
            bilan["envoyes"] += len(lot["findings"]) - resultat.rejetes
            etat.incrementer("constats_envoyes", len(lot["findings"]) - resultat.rejetes)
            if isinstance(lot.get("session"), str):
                etat.marquer(lot["session"], "envoyee")
        elif resultat.statut == "rejete":
            journal(f"lot refusé par le récepteur (HTTP {resultat.code_http}) ; déplacé dans rejets/")
            file.rejeter(chemin)
        else:
            raison = "authentification refusée" if resultat.statut == "auth" else "récepteur injoignable"
            journal(f"envoi interrompu ({raison}, HTTP {resultat.code_http}) ; les lots restent en file")
            break
    etat.sauvegarder()


def afficher_statut(cfg: dict, dossier: Path, en_json: bool, chemin_cfg: Path) -> int:
    etat = Etat(dossier)
    file = FileAttente(dossier)
    lots = file.lots()
    par_statut: dict[str, int] = {}
    for s in etat.donnees["sessions"].values():
        par_statut[s["statut"]] = par_statut.get(s["statut"], 0) + 1
    home = fmt.copilot_home(cfg["sessions"]["copilot_home"])
    statut = {
        "version": VERSION,
        "configuration": str(chemin_cfg),
        "configuration_presente": chemin_cfg.is_file(),
        "equipe": cfg["equipe"],
        "encodage": cfg["otlp"]["encodage"],
        "endpoint_configure": bool(cfg["otlp"]["endpoint"]),
        "jeton_present": conf.lire_jeton(cfg) is not None,
        "cle_hmac_presente": (dossier / "cle-hmac").is_file(),
        "copilot_home": str(home),
        "sessions_sur_disque": len(fmt.lister_sessions(home)),
        "sessions_suivies": par_statut,
        "sessions_internes": len(etat.donnees["internes"]),
        "file_attente": len(lots),
        "rejets": file.nombre_rejets(),
        "derniere_execution": etat.donnees["derniere_execution"],
        "totaux": etat.donnees["totaux"],
        "minuteur_systemd": _minuteur(),
    }
    if en_json:
        print(json.dumps(statut, ensure_ascii=False, indent=2))
        return 0
    print(f"session-retro {VERSION}")
    print(f"  configuration     : {statut['configuration']}{'' if statut['configuration_presente'] else ' (absente : valeurs par défaut)'}")
    print(f"  équipe            : {statut['equipe']} ; encodage {statut['encodage']} ; "
          f"endpoint {'configuré' if statut['endpoint_configure'] else 'ABSENT'} ; "
          f"jeton {'présent' if statut['jeton_present'] else 'absent'}")
    print(f"  clé HMAC          : {'présente' if statut['cle_hmac_presente'] else 'ABSENTE (lancer install.sh)'}")
    print(f"  Copilot           : {statut['copilot_home']} ({statut['sessions_sur_disque']} sessions sur disque)")
    print(f"  sessions suivies  : {', '.join(f'{k} {v}' for k, v in sorted(par_statut.items())) or 'aucune'}")
    print(f"  file d'attente    : {statut['file_attente']} lot(s) ; rejets : {statut['rejets']}")
    d = statut["derniere_execution"]
    if d:
        print(f"  dernière exécution: {d['le']} ; analysées {d['analysees']} ; constats {d['constats']} ; "
              f"envoyés {d['envoyes']} ; réponses rejetées {d['rejets_modele']} ; arrêt {d['arret'] or 'aucun'}")
    else:
        print("  dernière exécution: jamais")
    print(f"  minuteur systemd  : {statut['minuteur_systemd']}")
    return 0


def _minuteur() -> str:
    if not shutil.which("systemctl"):
        return "systemctl absent"
    try:
        r = subprocess.run(["systemctl", "--user", "is-active", "session-retro.timer"], capture_output=True,
                           text=True, timeout=5)
        return r.stdout.strip() or "inconnu"
    except (OSError, subprocess.SubprocessError):
        return "inconnu"


def _meme_chemin(a: str, b: str) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


def _resume(bilan: dict) -> None:
    journal(" ; ".join(f"{k} {v}" for k, v in bilan.items() if v not in (None, 0)) or "rien à faire")


if __name__ == "__main__":
    sys.exit(principal())
