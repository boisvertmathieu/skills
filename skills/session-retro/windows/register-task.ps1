# Planification de repli sous WSL : tache Windows qui lance run.sh via wsl.exe.
# Appele par scripts/install.sh et scripts/uninstall.sh. Fichier volontairement en ASCII
# (Windows PowerShell 5.1 lit les fichiers sans BOM comme ANSI).
param(
  [Parameter(Mandatory = $true)][string]$Distro,
  [string]$Script = "",
  [string]$Heure = "12:40",
  [string]$Nom = "session-retro",
  [switch]$Supprimer
)
$ErrorActionPreference = "Stop"

if ($Supprimer) {
  Unregister-ScheduledTask -TaskName $Nom -Confirm:$false -ErrorAction SilentlyContinue
  exit 0
}
if (-not $Script) { throw "Parametre -Script requis" }

$argumentsWsl = '-d "{0}" -- /bin/bash "{1}"' -f $Distro, $Script
$action = New-ScheduledTaskAction -Execute "wsl.exe" -Argument $argumentsWsl
$declencheur = New-ScheduledTaskTrigger -Daily -At $Heure
# StartWhenAvailable : rattrape l'execution manquee (equivalent de Persistent=true).
$parametres = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $Nom -Action $action -Trigger $declencheur -Settings $parametres `
  -Principal $principal -Description "session-retro: retrospective quotidienne des sessions Copilot CLI" -Force | Out-Null
Write-Output "Tache Windows '$Nom' enregistree ($Heure, distribution $Distro)."
