#!/usr/bin/env bash
# Lance une exécution de session-retro sous verrou flock : une seule à la fois.
# Utilisé par le timer systemd et par la tâche planifiée Windows (wsl.exe).
set -euo pipefail

DOSSIER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG="${SESSION_RETRO_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/session-retro/config.env}"

lire_config() {  # lire_config CLE : valeur dans config.env, sans exécuter le fichier
  [ -f "$CONFIG" ] || return 0
  sed -n -E "s/^[[:space:]]*(export[[:space:]]+)?$1[[:space:]]*=[[:space:]]*//p" "$CONFIG" \
    | tail -n 1 \
    | sed -E 's/\r$//; s/[[:space:]]+$//; s/^"([^"]*)"$/\1/; s/^'\''([^'\'']*)'\''$/\1/'
}

ETAT="${SESSION_RETRO_STATE_DIR:-$(lire_config SESSION_RETRO_STATE_DIR)}"
ETAT="${ETAT:-${XDG_STATE_HOME:-$HOME/.local/state}/session-retro}"
ETAT="${ETAT/#\~/$HOME}"
mkdir -p "$ETAT"
chmod 700 "$ETAT"

# Un service planifié n'a pas le PATH d'un shell interactif : install.sh mémorise
# les dossiers de copilot et de node dans SESSION_RETRO_EXTRA_PATH.
EXTRA_PATH="${SESSION_RETRO_EXTRA_PATH:-$(lire_config SESSION_RETRO_EXTRA_PATH)}"
export PATH="${EXTRA_PATH:+$EXTRA_PATH:}$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin${PATH:+:$PATH}"

# -n : ne pas attendre ; -E 0 : si une exécution tourne déjà, sortir sans erreur.
exec flock -n -E 0 "$ETAT/session-retro.lock" \
  env SESSION_RETRO_LOCK_HELD=1 python3 "$DOSSIER/session_retro.py" "$@"
