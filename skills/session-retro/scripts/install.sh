#!/usr/bin/env bash
# Installation idempotente de session-retro : on peut la relancer sans risque.
#
#   bash scripts/install.sh [--planificateur auto|systemd|windows|aucun] [--heure HH:MM]
#                           [--sur-place] [--destination DOSSIER] [--cle-hmac FICHIER]
#
# 1. copie le skill dans les skills personnels de Copilot CLI (sauf --sur-place) ;
# 2. crée ~/.config/session-retro (config.env, otlp-headers, noms-autorises.txt, hmac.key) en mode 600 ;
# 3. planifie l'exécution quotidienne : timer systemd utilisateur, sinon tâche Windows via wsl.exe ;
# 4. affiche l'état.
set -euo pipefail

SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/session-retro"
PLANIFICATEUR="auto"
HEURE="12:40"
SUR_PLACE=0
DESTINATION="${COPILOT_HOME:-$HOME/.copilot}/skills/session-retro"
CLE_SOURCE=""

usage() { sed -n '2,/^[^#]/s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"; }
erreur() { echo "erreur : $*" >&2; exit 1; }
info() { echo "• $*"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --planificateur) PLANIFICATEUR="${2:?}"; shift 2 ;;
    --heure) HEURE="${2:?}"; shift 2 ;;
    --sur-place) SUR_PLACE=1; shift ;;
    --destination) DESTINATION="${2:?}"; shift 2 ;;
    --cle-hmac) CLE_SOURCE="${2:?}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) erreur "option inconnue : $1 (voir --help)" ;;
  esac
done

case "$PLANIFICATEUR" in auto|systemd|windows|aucun) ;; *) erreur "--planificateur : auto, systemd, windows ou aucun" ;; esac
[[ "$HEURE" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] || erreur "--heure attend HH:MM"

trouver_binaire() {
  local nom="$1" chemin dossier
  if chemin="$(command -v "$nom" 2>/dev/null)"; then
    printf '%s\n' "$chemin"
    return 0
  fi
  for dossier in \
    "$HOME/.local/bin" \
    "$HOME/.npm-global/bin" \
    "$HOME/.npm-packages/bin" \
    "$HOME/.npm/bin" \
    "$HOME/bin" \
    "$HOME/.volta/bin" \
    "$HOME/.bun/bin" \
    "$HOME/.local/share/pnpm" \
    "$HOME/.local/share/fnm/aliases/default/bin" \
    "$HOME/.local/share/mise/shims" \
    "$HOME/.asdf/shims" \
    "/home/linuxbrew/.linuxbrew/bin"; do
    if [ -x "$dossier/$nom" ] && [ ! -d "$dossier/$nom" ]; then
      printf '%s\n' "$dossier/$nom"
      return 0
    fi
  done
  if [ -d "$HOME/.nvm/versions/node" ]; then
    while IFS= read -r dossier; do
      if [ -x "$dossier/$nom" ] && [ ! -d "$dossier/$nom" ]; then
        printf '%s\n' "$dossier/$nom"
        return 0
      fi
    done < <(python3 - "$HOME/.nvm/versions/node" <<'PY'
import re, sys
from pathlib import Path
racine = Path(sys.argv[1])
try:
    versions = [p for p in racine.iterdir() if (p / "bin").is_dir()]
except OSError:
    versions = []
versions.sort(key=lambda p: (tuple(int(n) for n in re.findall(r"[0-9]+", p.name)), p.name), reverse=True)
for p in versions:
    print(p / "bin")
PY
    )
  fi
  return 1
}

# --- Prérequis
command -v python3 >/dev/null || erreur "python3 introuvable"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || erreur "python3 3.8 ou plus requis"
command -v flock >/dev/null || erreur "flock introuvable (paquet util-linux)"
if [ -n "$CLE_SOURCE" ]; then
  [ -f "$CLE_SOURCE" ] || erreur "clé introuvable : $CLE_SOURCE"
  python3 - "$CLE_SOURCE" <<'PY' || erreur "clé HMAC invalide ou trop courte dans $CLE_SOURCE (minimum 32 caractères)"
import sys
from pathlib import Path
try:
    cle = Path(sys.argv[1]).read_text(encoding="utf-8-sig").strip()
except (OSError, UnicodeDecodeError):
    sys.exit(1)
sys.exit(0 if len(cle) >= 32 else 1)
PY
fi
COPILOT_BIN="$(trouver_binaire copilot || true)"
[ -n "$COPILOT_BIN" ] || echo "avertissement : copilot introuvable dans le PATH ; renseignez SESSION_RETRO_COPILOT_BIN." >&2

# --- 1. Copie du skill
if [ "$SUR_PLACE" -eq 1 ]; then
  DESTINATION="$SOURCE"
  MODE="sur-place"
else
  MODE="copie"
  case "$DESTINATION" in */session-retro) ;; *) erreur "la destination doit se terminer par /session-retro" ;; esac
  if [ "$(cd "$SOURCE" && pwd -P)" != "$(mkdir -p "$DESTINATION" && cd "$DESTINATION" && pwd -P)" ]; then
    TEMPORAIRE="$DESTINATION.installation"
    rm -rf "$TEMPORAIRE"
    cp -R "$SOURCE" "$TEMPORAIRE"
    find "$TEMPORAIRE" -name '__pycache__' -type d -prune -exec rm -rf {} +
    rm -rf "$DESTINATION"
    mv "$TEMPORAIRE" "$DESTINATION"
  fi
  info "skill installé dans $DESTINATION"
fi
chmod +x "$DESTINATION/scripts/install.sh" "$DESTINATION/scripts/uninstall.sh" \
  "$DESTINATION/scripts/run.sh" "$DESTINATION/scripts/session_retro.py" "$DESTINATION/scripts/validate.py"

# --- 2. Configuration (rien n'est écrasé)
umask 077
mkdir -p "$CONFIG_DIR"
chmod 700 "$CONFIG_DIR"

definir_cle() {  # definir_cle FICHIER CLE VALEUR : remplace ou ajoute la ligne CLE=VALEUR
  python3 - "$1" "$2" "$3" <<'PY'
import re, sys
chemin, cle, valeur = sys.argv[1:]
with open(chemin, encoding="utf-8-sig") as fichier:
    lignes = fichier.read().splitlines()
motif = re.compile(r"^\s*(export\s+)?" + re.escape(cle) + r"\s*=")
sortie, trouve = [], False
for ligne in lignes:
    if motif.match(ligne):
        if not trouve:
            sortie.append(f"{cle}={valeur}")
        trouve = True
    else:
        sortie.append(ligne)
if not trouve:
    sortie.append(f"{cle}={valeur}")
with open(chemin, "w", encoding="utf-8") as fichier:
    fichier.write("\n".join(sortie) + "\n")
PY
}
valeur_cle() {  # valeur_cle FICHIER CLE
  sed -n -E "1s/^"$'\xef\xbb\xbf'"//; s/^[[:space:]]*(export[[:space:]]+)?$2[[:space:]]*=[[:space:]]*//p" "$1" \
    | tail -n 1 \
    | sed -E 's/\r$//; s/[[:space:]]+$//; s/^"([^"]*)"$/\1/; s/^'\''([^'\'']*)'\''$/\1/'
}

CONFIG="$CONFIG_DIR/config.env"
if [ ! -f "$CONFIG" ]; then
  cp "$DESTINATION/config/config.example.env" "$CONFIG"
  info "configuration créée : $CONFIG (endpoint OTLP fictif à remplacer)"
fi
chmod 600 "$CONFIG"
if [ -n "$COPILOT_BIN" ] && [ "$(valeur_cle "$CONFIG" SESSION_RETRO_COPILOT_BIN)" = "copilot" ]; then
  definir_cle "$CONFIG" SESSION_RETRO_COPILOT_BIN "$COPILOT_BIN"
fi
EXTRA="$(valeur_cle "$CONFIG" SESSION_RETRO_EXTRA_PATH)"
for outil in copilot node; do
  if chemin="$(trouver_binaire "$outil" 2>/dev/null)"; then
    dossier="$(dirname "$chemin")"
    case ":$EXTRA:" in *":$dossier:"*) ;; *) EXTRA="${EXTRA:+$EXTRA:}$dossier" ;; esac
  fi
done
[ -z "$EXTRA" ] || definir_cle "$CONFIG" SESSION_RETRO_EXTRA_PATH "$EXTRA"

if [ ! -f "$CONFIG_DIR/otlp-headers" ]; then
  printf '%s\n' "# En-têtes HTTP de l'export OTLP, un « Nom=valeur » par ligne. Exemple :" \
    "# Authorization=Bearer <jeton>" > "$CONFIG_DIR/otlp-headers"
fi
chmod 600 "$CONFIG_DIR/otlp-headers"
if [ ! -f "$CONFIG_DIR/noms-autorises.txt" ]; then
  printf '%s\n' "# Noms d'agents et de skills autorisés en clair, un par ligne (voir le README)." > "$CONFIG_DIR/noms-autorises.txt"
fi
chmod 600 "$CONFIG_DIR/noms-autorises.txt"

CLE="$CONFIG_DIR/hmac.key"
if [ -n "$CLE_SOURCE" ]; then
  [ -f "$CLE_SOURCE" ] || erreur "clé introuvable : $CLE_SOURCE"
  if [ -f "$CLE" ] && ! cmp -s "$CLE_SOURCE" "$CLE"; then
    erreur "une autre clé HMAC existe déjà ($CLE) : la remplacer change tous les pseudonymes. Supprimez-la d'abord si c'est voulu."
  fi
  install -m 600 "$CLE_SOURCE" "$CLE"
elif [ ! -f "$CLE" ]; then
  python3 -c 'import secrets; print(secrets.token_hex(32))' > "$CLE"
  info "clé HMAC générée : $CLE"
fi
chmod 600 "$CLE"
printf 'mode=%s\ndestination=%s\n' "$MODE" "$DESTINATION" > "$CONFIG_DIR/installation"

# --- 3. Planification
RUN_SH="$DESTINATION/scripts/run.sh"
systemd_utilisable() { command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; }
source "$SOURCE/scripts/planification.sh"

installer_systemd() {
  local unites="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  mkdir -p "$unites"
  python3 - "$DESTINATION/systemd/session-retro.service" "$unites/session-retro.service" "$RUN_SH" "$DESTINATION" <<'PY'
import sys
src, dst, run_sh, dossier = sys.argv[1:]
with open(src, encoding="utf-8") as fichier:
    contenu = fichier.read()
contenu = contenu.replace("@RUN_SH@", run_sh).replace("@DOSSIER_SKILL@", dossier)
with open(dst, "w", encoding="utf-8") as fichier:
    fichier.write(contenu)
PY
  python3 - "$DESTINATION/systemd/session-retro.timer" "$unites/session-retro.timer" "$HEURE" <<'PY'
import sys
src, dst, heure = sys.argv[1:]
with open(src, encoding="utf-8") as fichier:
    contenu = fichier.read().replace("@HEURE@", heure)
with open(dst, "w", encoding="utf-8") as fichier:
    fichier.write(contenu)
PY
  systemctl --user daemon-reload
  systemctl --user enable --now session-retro.timer >/dev/null
  echo "timer systemd utilisateur session-retro.timer (quotidien, $HEURE)" > "$CONFIG_DIR/planificateur"
  info "timer systemd activé (quotidien vers $HEURE, Persistent=true)"
}
installer_windows() {
  powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass \
    -File "$(wslpath -w "$DESTINATION/windows/register-task.ps1")" \
    -Distro "${WSL_DISTRO_NAME:?WSL_DISTRO_NAME absent}" -Utilisateur "$(id -un)" -Script "$RUN_SH" -Heure "$HEURE"
  echo "tâche Windows session-retro via wsl.exe (quotidienne, $HEURE)" > "$CONFIG_DIR/planificateur"
  info "tâche planifiée Windows enregistrée (quotidienne à $HEURE, rattrapage au démarrage)"
}
retirer_systemd() {
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now session-retro.timer >/dev/null 2>&1 || true
  fi
  rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/session-retro."{service,timer}
}

# Seul le choix explicite « aucun » demande de retirer une planification antérieure.
# Un échec de détection automatique (p. ex. hors session systemd) ne le demande pas.
if [ "$PLANIFICATEUR" = "aucun" ] && [ -f "$CONFIG_DIR/planificateur" ]; then
  retirer_windows
  retirer_systemd
elif [ "$PLANIFICATEUR" = "auto" ]; then
  if systemd_utilisable; then PLANIFICATEUR="systemd"
  elif windows_utilisable; then PLANIFICATEUR="windows"
  elif [ -f "$CONFIG_DIR/planificateur" ]; then PLANIFICATEUR="conserver"
  else PLANIFICATEUR="aucun"; fi
fi
case "$PLANIFICATEUR" in
  systemd) systemd_utilisable || erreur "systemd utilisateur indisponible (sous WSL : [boot] systemd=true dans /etc/wsl.conf)"
           retirer_windows; installer_systemd ;;
  windows) windows_utilisable || erreur "planificateur Windows indisponible (WSL et powershell.exe requis)"
           retirer_systemd; installer_windows ;;
  conserver) info "planification antérieure non vérifiable, état conservé" ;;
  aucun)   echo "aucun planificateur : lancez $RUN_SH vous-même, ou par cron." > "$CONFIG_DIR/planificateur"
           info "aucune planification installée" ;;
esac

# --- 4. État
echo
python3 "$DESTINATION/scripts/session_retro.py" --status
