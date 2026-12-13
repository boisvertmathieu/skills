#!/usr/bin/env bash
# Désinstallation idempotente de session-retro : on peut la relancer sans risque.
#
#   bash scripts/uninstall.sh [--purger]
#
# Retire la planification (timer systemd, tâche Windows) et la copie installée du skill.
# Par défaut, la configuration et la clé HMAC sont conservées, pour qu'une réinstallation
# garde les mêmes pseudonymes. --purger supprime aussi la configuration, la clé, l'état
# local et la file d'export (les findings non envoyés sont alors perdus).
set -euo pipefail

CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/session-retro"
ETAT_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/session-retro"
PURGER=0

while [ $# -gt 0 ]; do
  case "$1" in
    --purger) PURGER=1; shift ;;
    -h|--help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "erreur : option inconnue : $1" >&2; exit 1 ;;
  esac
done
info() { echo "• $*"; }

etendre_tilde() {
  case "$1" in
    "~")   printf '%s\n' "$HOME" ;;
    "~/"*) printf '%s\n' "$HOME/${1#\~/}" ;;
    *)     printf '%s\n' "$1" ;;
  esac
}

MODE=""
DESTINATION=""
if [ -f "$CONFIG_DIR/installation" ]; then
  MODE="$(sed -n 's/^mode=//p' "$CONFIG_DIR/installation")"
  DESTINATION="$(sed -n 's/^destination=//p' "$CONFIG_DIR/installation")"
fi
if [ -n "${SESSION_RETRO_STATE_DIR:-}" ]; then
  ETAT_DIR="$(etendre_tilde "$SESSION_RETRO_STATE_DIR")"
elif [ -f "$CONFIG_DIR/config.env" ]; then
  ETAT_CONFIG="$(sed -n -E "1s/^"$'\xef\xbb\xbf'"//; s/^[[:space:]]*(export[[:space:]]+)?SESSION_RETRO_STATE_DIR[[:space:]]*=[[:space:]]*//p" "$CONFIG_DIR/config.env" | tail -n 1 | sed -E 's/\r$//; s/[[:space:]]+$//; s/^"([^"]*)"$/\1/; s/^'\''([^'\'']*)'\''$/\1/')"
  [ -z "$ETAT_CONFIG" ] || ETAT_DIR="$(etendre_tilde "$ETAT_CONFIG")"
fi

# --- Ne pas effacer l'installation si la tâche Windows peut encore la lancer.
SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$SOURCE/scripts/planification.sh"
if [ -f "$CONFIG_DIR/planificateur" ]; then
  retirer_windows
fi

# --- Timer systemd
if command -v systemctl >/dev/null 2>&1; then
  systemctl --user disable --now session-retro.timer >/dev/null 2>&1 || true
fi
UNITES="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
if [ -f "$UNITES/session-retro.timer" ] || [ -f "$UNITES/session-retro.service" ]; then
  rm -f "$UNITES/session-retro.timer" "$UNITES/session-retro.service"
  systemctl --user daemon-reload >/dev/null 2>&1 || true
  info "timer systemd retiré"
fi

rm -f "$CONFIG_DIR/planificateur"

# --- Copie du skill (jamais un dossier installé « sur place »)
if [ "$MODE" = "copie" ] && [ -n "$DESTINATION" ] && [ -d "$DESTINATION" ]; then
  case "$DESTINATION" in
    */session-retro) rm -rf -- "$DESTINATION"; info "skill retiré de $DESTINATION" ;;
    *) echo "avertissement : destination inattendue, non supprimée : $DESTINATION" >&2 ;;
  esac
fi
rm -f "$CONFIG_DIR/installation"

# --- Données locales
if [ "$PURGER" -eq 1 ]; then
  normaliser_chemin() {
    if command -v realpath >/dev/null 2>&1; then
      realpath -m -- "$1" 2>/dev/null || printf '%s\n' "$1"
    else
      printf '%s\n' "$1" | sed -E 's#/*$##'
    fi
  }
  HOME_NORM="$(normaliser_chemin "$HOME")"
  for cible_purge in "$CONFIG_DIR" "$ETAT_DIR"; do
    cible_norm="$(normaliser_chemin "$cible_purge")"
    case "$cible_purge" in
      ""|"."|".."|"/"|"$HOME"|"$HOME/")
        echo "avertissement : chemin non purgé par sécurité : $cible_purge" >&2
        continue ;;
    esac
    case "$cible_norm" in
      ""|"/"|"$HOME"|"$HOME_NORM")
        echo "avertissement : chemin non purgé par sécurité : $cible_purge" >&2 ;;
      *)
        rm -rf -- "$cible_purge" ;;
    esac
  done
  info "configuration, clé HMAC, état et file d'export supprimés"
else
  info "conservés : $CONFIG_DIR (configuration, clé HMAC) et $ETAT_DIR (état, file). --purger pour tout supprimer."
fi
