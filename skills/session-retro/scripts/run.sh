#!/usr/bin/env bash
# Lance une exécution de session-retro sous verrou flock : une seule à la fois.
# Utilisé par le timer systemd et par la tâche planifiée Windows (wsl.exe).
set -euo pipefail

DOSSIER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

etendre_tilde() {
  case "$1" in
    "~")   printf '%s\n' "$HOME" ;;
    "~/"*) printf '%s\n' "$HOME/${1#\~/}" ;;
    *)     printf '%s\n' "$1" ;;
  esac
}

CONFIG="$(etendre_tilde "${SESSION_RETRO_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/session-retro/config.env}")"

lire_config() {  # lire_config CLE : valeur dans config.env, sans exécuter le fichier
  [ -f "$CONFIG" ] || return 0
  sed -n -E "1s/^"$'\xef\xbb\xbf'"//; s/^[[:space:]]*(export[[:space:]]+)?$1[[:space:]]*=[[:space:]]*//p" "$CONFIG" \
    | tail -n 1 \
    | sed -E 's/\r$//; s/[[:space:]]+$//; s/^"([^"]*)"$/\1/; s/^'\''([^'\'']*)'\''$/\1/'
}

ETAT="${SESSION_RETRO_STATE_DIR:-$(lire_config SESSION_RETRO_STATE_DIR)}"
ETAT="${ETAT:-${XDG_STATE_HOME:-$HOME/.local/state}/session-retro}"
ETAT="$(etendre_tilde "$ETAT")"
mkdir -p "$ETAT"
chmod 700 "$ETAT"

# Un service planifié n'a pas le PATH d'un shell interactif : install.sh mémorise
# les dossiers de copilot et de node dans SESSION_RETRO_EXTRA_PATH.
EXTRA_PATH="${SESSION_RETRO_EXTRA_PATH:-$(lire_config SESSION_RETRO_EXTRA_PATH)}"
if [ -n "$EXTRA_PATH" ]; then
  EXTRA_EXP=""
  IFS=':' read -r -a _EXTRA_SEGMENTS <<< "$EXTRA_PATH"
  for _seg in "${_EXTRA_SEGMENTS[@]}"; do
    [ -n "$_seg" ] || continue
    _seg="$(etendre_tilde "$_seg")"
    EXTRA_EXP="${EXTRA_EXP:+$EXTRA_EXP:}$_seg"
  done
  EXTRA_PATH="$EXTRA_EXP"
fi
export PATH="${EXTRA_PATH:+$EXTRA_PATH:}$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin${PATH:+:$PATH}"

# -n : ne pas attendre ; -E 0 : si une exécution tourne déjà, sortir sans erreur.
exec flock -n -E 0 "$ETAT/session-retro.lock" \
  env SESSION_RETRO_LOCK_HELD=1 python3 "$DOSSIER/session_retro.py" "$@"
