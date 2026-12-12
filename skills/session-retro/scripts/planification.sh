#!/usr/bin/env bash
# Fonctions communes à l'installation et à la désinstallation sous WSL.
est_wsl() { [ -n "${WSL_DISTRO_NAME:-}" ] || grep -qi microsoft /proc/version 2>/dev/null; }
windows_utilisable() { est_wsl && command -v powershell.exe >/dev/null 2>&1 && command -v wslpath >/dev/null 2>&1; }

retirer_windows() {
  local marqueur="$CONFIG_DIR/planificateur" script message
  if windows_utilisable; then
    if script="$(wslpath -w "$SOURCE/windows/register-task.ps1")" &&
       powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$script" -Supprimer >/dev/null; then
      return 0
    fi
  elif ! grep -q 'Windows' "$marqueur" 2>/dev/null; then
    return 0
  fi
  message="Retrait non confirmé de la tâche Windows session-retro. Vérifiez le Planificateur de tâches."
  printf '%s\n' "$message" >&2
  printf '%s\n' "$message" > "$marqueur"
  return 1
}
