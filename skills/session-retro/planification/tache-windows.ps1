<#
  Repli de planification : tâche quotidienne du Planificateur de tâches Windows qui lance
  session-retro dans WSL. Appelé par install.sh (ou à la main) depuis Windows PowerShell.

  -Action Installer  : crée ou remplace la tâche « session-retro » (idempotent)
  -Action Retirer    : supprime la tâche si elle existe (idempotent)

  À VALIDER sur les postes : droit de créer une tâche utilisateur (GPO), politique
  d'exécution des scripts (install.sh passe -ExecutionPolicy Bypass) et bref affichage
  d'une console au lancement de wsl.exe.
#>
param(
  [ValidateSet("Installer", "Retirer")] [string] $Action = "Installer",
  [string] $Distro = "",
  [string] $Lanceur = "",
  [string] $Heure = "12:15",
  [string] $NomTache = "session-retro"
)
$ErrorActionPreference = "Stop"

if ($Action -eq "Retirer") {
  if (Get-ScheduledTask -TaskName $NomTache -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $NomTache -Confirm:$false
    Write-Output "Tâche $NomTache supprimée."
  } else {
    Write-Output "Tâche $NomTache absente : rien à faire."
  }
  exit 0
}

if (-not $Distro -or -not $Lanceur) { throw "-Distro et -Lanceur sont requis pour installer." }
$arguments = "-d `"$Distro`" --exec `"$Lanceur`""
$action = New-ScheduledTaskAction -Execute "wsl.exe" -Argument $arguments
$declencheur = New-ScheduledTaskTrigger -Daily -At $Heure
# StartWhenAvailable : rattrape l'exécution manquée (équivalent de Persistent=true).
$reglages = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 45) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $NomTache -Action $action -Trigger $declencheur -Settings $reglages `
  -Principal $principal -Description "Rétro quotidienne des sessions Copilot CLI (session-retro, WSL)" -Force | Out-Null
Write-Output "Tâche $NomTache installée : tous les jours à $Heure, distribution $Distro."
