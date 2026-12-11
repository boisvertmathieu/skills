#!/usr/bin/env bash
# Désinstalle session-retro pour l'utilisateur courant. Idempotent.
#
# Usage : ./uninstall.sh [--purger] [--distro NOM]
#   par défaut : retire la planification et les fichiers du skill ; garde la configuration,
#                la clé HMAC, l'état et la file (une réinstallation reprend sans doublon) ;
#   --purger   : supprime aussi la configuration, le jeton, la clé HMAC, l'état et la file.
set -euo pipefail

COPILOT_DIR="${COPILOT_HOME:-$HOME/.copilot}"
DEST="$COPILOT_DIR/skills/session-retro"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/session-retro"
ETAT_DIR="${SESSION_RETRO_ETAT:-${XDG_STATE_HOME:-$HOME/.local/state}/session-retro}"
UNITES_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
PURGER=0
DISTRO="${WSL_DISTRO_NAME:-}"

while [ $# -gt 0 ]; do
  case "$1" in
    --purger) PURGER=1; shift ;;
    --distro) DISTRO="${2:?}"; shift 2 ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) echo "uninstall.sh : option inconnue : $1" >&2; exit 1 ;;
  esac
done

# 1. systemd
if command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; then
  systemctl --user disable --now session-retro.timer >/dev/null 2>&1 || true
  systemctl --user stop session-retro.service >/dev/null 2>&1 || true
fi
rm -f "$UNITES_DIR/session-retro.timer" "$UNITES_DIR/session-retro.service"
if command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; then
  systemctl --user daemon-reload || true
fi
echo "• planification systemd retirée (si présente)"

# 2. Tâche Windows (repli)
if command -v powershell.exe >/dev/null; then
  powershell.exe -NoProfile -Command \
    "if (Get-ScheduledTask -TaskName 'session-retro' -ErrorAction SilentlyContinue) { Unregister-ScheduledTask -TaskName 'session-retro' -Confirm:\$false }" \
    >/dev/null 2>&1 || echo "! tâche Windows « session-retro » non retirée : supprimez-la dans le Planificateur de tâches"
  echo "• tâche Windows retirée (si présente)"
fi

# 3. Fichiers du skill
case "$DEST" in */skills/session-retro) rm -rf "${DEST:?}" ;; esac
echo "• fichiers du skill retirés de $DEST"

# 4. Données locales
if [ "$PURGER" = 1 ]; then
  case "$CONFIG_DIR" in */session-retro) rm -rf "${CONFIG_DIR:?}" ;; esac
  case "$ETAT_DIR" in */session-retro) rm -rf "${ETAT_DIR:?}" ;; esac
  echo "• configuration, jeton, clé HMAC, état et file supprimés"
else
  echo "• conservés : $CONFIG_DIR (configuration, jeton) et $ETAT_DIR (clé HMAC, état, file)"
  echo "  pour tout supprimer : ./uninstall.sh --purger"
fi
