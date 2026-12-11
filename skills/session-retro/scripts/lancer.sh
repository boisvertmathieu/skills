#!/usr/bin/env bash
# Lanceur planifié de session-retro : charge l'environnement local, prend le verrou flock
# (une seule exécution à la fois) et lance l'orchestrateur. Utilisé par systemd et par la
# tâche Windows (wsl.exe). Si une exécution est déjà en cours, sort sans erreur.
set -euo pipefail

ICI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/session-retro"
ETAT="${SESSION_RETRO_ETAT:-${XDG_STATE_HOME:-$HOME/.local/state}/session-retro}"

# Variables facultatives (HTTPS_PROXY, NO_PROXY, NODE_EXTRA_CA_CERTS, COPILOT_HOME…) :
# systemd et wsl.exe ne chargent pas le profil du shell.
if [ -f "$CONFIG_DIR/env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$CONFIG_DIR/env"
  set +a
fi

mkdir -p "$ETAT"
chmod 700 "$ETAT"
PYTHON="${SESSION_RETRO_PYTHON:-python3}"
exec flock -n -E 0 "$ETAT/verrou" "$PYTHON" "$ICI/session_retro.py" "$@"
