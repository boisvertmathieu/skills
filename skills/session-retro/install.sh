#!/usr/bin/env bash
# Installe (ou met à jour) session-retro pour l'utilisateur courant. Idempotent : peut être
# relancé sans risque ; la configuration, la clé HMAC, l'état et la file existants sont gardés.
#
# Usage : ./install.sh [--equipe CODE] [--equipes a,b,c] [--endpoint URL] [--encodage json|protobuf]
#                      [--modele NOM] [--heure HH:MM] [--planif auto|systemd|windows|aucune]
#                      [--distro NOM] [--demander-jeton]
set -euo pipefail

SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COPILOT_DIR="${COPILOT_HOME:-$HOME/.copilot}"
DEST="$COPILOT_DIR/skills/session-retro"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/session-retro"
ETAT_DIR="${SESSION_RETRO_ETAT:-${XDG_STATE_HOME:-$HOME/.local/state}/session-retro}"
UNITES_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

EQUIPE="" EQUIPES="" ENDPOINT="" ENCODAGE="" MODELE="" HEURE="12:15" PLANIF="auto"
DISTRO="${WSL_DISTRO_NAME:-}" DEMANDER_JETON=0

die() { echo "install.sh : $*" >&2; exit 1; }
info() { echo "• $*"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --equipe) EQUIPE="${2:?}"; shift 2 ;;
    --equipes) EQUIPES="${2:?}"; shift 2 ;;
    --endpoint) ENDPOINT="${2:?}"; shift 2 ;;
    --encodage) ENCODAGE="${2:?}"; shift 2 ;;
    --modele) MODELE="${2:?}"; shift 2 ;;
    --heure) HEURE="${2:?}"; shift 2 ;;
    --planif) PLANIF="${2:?}"; shift 2 ;;
    --distro) DISTRO="${2:?}"; shift 2 ;;
    --demander-jeton) DEMANDER_JETON=1; shift ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) die "option inconnue : $1" ;;
  esac
done

[[ "$HEURE" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] || die "--heure attend HH:MM"
case "$PLANIF" in auto|systemd|windows|aucune) ;; *) die "--planif : auto, systemd, windows ou aucune" ;; esac

# 1. Prérequis
command -v python3 >/dev/null || die "python3 est requis"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || die "Python 3.10 ou plus récent est requis"
command -v flock >/dev/null || die "flock (util-linux) est requis"
COPILOT_BIN="$(command -v copilot || true)"
[ -n "$COPILOT_BIN" ] || echo "! copilot introuvable dans le PATH : renseignez modele.commande dans la configuration"

# 2. Fichiers du skill
umask 077
if [ "$SOURCE" != "$DEST" ]; then
  case "$DEST" in */skills/session-retro) ;; *) die "destination inattendue : $DEST" ;; esac
  mkdir -p "$DEST"
  for element in SKILL.md README.md install.sh uninstall.sh schema scripts config planification; do
    rm -rf "${DEST:?}/$element"
    cp -R "$SOURCE/$element" "$DEST/$element"
  done
  find "$DEST" -name '__pycache__' -type d -prune -exec rm -rf {} +
  chmod -R u+rwX,go-rwx "$DEST"
  chmod +x "$DEST/scripts/lancer.sh" "$DEST/scripts/session_retro.py" "$DEST/install.sh" "$DEST/uninstall.sh"
  info "skill copié dans $DEST"
else
  info "skill déjà en place dans $DEST"
fi

# 3. Configuration (jamais écrasée ; seules les options passées sont appliquées)
mkdir -p "$CONFIG_DIR" "$ETAT_DIR"
chmod 700 "$CONFIG_DIR" "$ETAT_DIR"
if [ ! -f "$CONFIG_DIR/config.json" ]; then
  cp "$DEST/config/config.example.json" "$CONFIG_DIR/config.json"
  info "configuration créée : $CONFIG_DIR/config.json"
fi
EQUIPE="$EQUIPE" EQUIPES="$EQUIPES" ENDPOINT="$ENDPOINT" ENCODAGE="$ENCODAGE" MODELE="$MODELE" \
COPILOT_BIN="$COPILOT_BIN" CONFIG="$CONFIG_DIR/config.json" python3 - <<'PY'
import json, os
chemin = os.environ["CONFIG"]
cfg = json.load(open(chemin, encoding="utf-8"))
e = os.environ
if e["EQUIPES"]:
    cfg["equipes"] = [x.strip() for x in e["EQUIPES"].split(",") if x.strip()]
if e["EQUIPE"]:
    cfg["equipe"] = e["EQUIPE"]
    if cfg.get("equipes") in (None, [], ["a-valider"]):
        cfg["equipes"] = []  # la valeur gabarit est remplacée, pas complétée
    if e["EQUIPE"] not in cfg["equipes"]:
        cfg["equipes"].append(e["EQUIPE"])
if e["ENDPOINT"]:
    cfg.setdefault("otlp", {})["endpoint"] = e["ENDPOINT"]
if e["ENCODAGE"]:
    cfg.setdefault("otlp", {})["encodage"] = e["ENCODAGE"]
if e["MODELE"]:
    cfg.setdefault("modele", {})["nom"] = e["MODELE"]
commande = cfg.setdefault("modele", {}).get("commande", ["copilot"])
if e["COPILOT_BIN"] and commande in (["copilot"], "copilot"):
    cfg["modele"]["commande"] = [e["COPILOT_BIN"]]  # systemd et wsl.exe n'ont pas le PATH du shell
tmp = chemin + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(cfg, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
os.replace(tmp, chemin)
PY
chmod 600 "$CONFIG_DIR/config.json"

# 4. Jeton d'ingestion (facultatif ; jamais passé en argument ni affiché)
if [ "$DEMANDER_JETON" = 1 ]; then
  [ -t 0 ] || die "--demander-jeton exige un terminal"
  read -rsp "Jeton d'ingestion OTLP (laisser vide pour garder l'actuel) : " JETON; echo
  if [ -n "$JETON" ]; then
    printf '%s\n' "$JETON" > "$CONFIG_DIR/jeton"
    chmod 600 "$CONFIG_DIR/jeton"
    info "jeton enregistré dans $CONFIG_DIR/jeton (0600)"
  fi
  unset JETON
fi

# 5. Clé HMAC locale (créée une seule fois) et vérification de la configuration
SCRIPTS_DIR="$DEST/scripts" SESSION_RETRO_ETAT="$ETAT_DIR" python3 -c '
import os, sys
sys.path.insert(0, os.environ["SCRIPTS_DIR"])
from pathlib import Path
from retro.config import charger_cle
charger_cle(Path(os.environ["SESSION_RETRO_ETAT"]))'
info "clé HMAC locale : $ETAT_DIR/cle-hmac (0600, ne quitte jamais le poste)"
SESSION_RETRO_ETAT="$ETAT_DIR" python3 "$DEST/scripts/session_retro.py" --config "$CONFIG_DIR/config.json" --status >/dev/null \
  || die "configuration invalide : corrigez $CONFIG_DIR/config.json puis relancez"

# 6. Planification
systemd_dispo() { command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; }
windows_dispo() { command -v powershell.exe >/dev/null && command -v wslpath >/dev/null && [ -n "$DISTRO" ]; }
if [ "$PLANIF" = auto ]; then
  if systemd_dispo; then PLANIF=systemd; elif windows_dispo; then PLANIF=windows; else PLANIF=aucune; fi
fi
case "$PLANIF" in
  systemd)
    systemd_dispo || die "systemd utilisateur indisponible (WSL : systemd=true dans /etc/wsl.conf)"
    mkdir -p "$UNITES_DIR"
    sed "s#@SKILL_DIR@#$DEST#g" "$DEST/planification/session-retro.service" > "$UNITES_DIR/session-retro.service"
    sed "s#@HEURE@#$HEURE#g" "$DEST/planification/session-retro.timer" > "$UNITES_DIR/session-retro.timer"
    systemctl --user daemon-reload
    systemctl --user enable --now session-retro.timer >/dev/null
    info "minuteur systemd actif : tous les jours vers $HEURE (Persistent=true)"
    ;;
  windows)
    windows_dispo || die "repli Windows indisponible (powershell.exe, wslpath ou nom de distribution manquant)"
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w "$DEST/planification/tache-windows.ps1")" \
      -Action Installer -Distro "$DISTRO" -Lanceur "$DEST/scripts/lancer.sh" -Heure "$HEURE" | tr -d '\r'
    ;;
  aucune)
    echo "! aucune planification installée : lancez $DEST/scripts/lancer.sh à la main ou relancez avec --planif"
    ;;
esac

echo
echo "session-retro est installé. Vérifiez l'état avec :"
echo "  python3 $DEST/scripts/session_retro.py --status"
echo "Un essai sans rien envoyer : python3 $DEST/scripts/session_retro.py --dry-run"
