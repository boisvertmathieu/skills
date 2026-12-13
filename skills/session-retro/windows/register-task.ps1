# Planification de repli sous WSL : tache Windows qui lance run.sh via wsl.exe.
# Appele par scripts/install.sh et scripts/uninstall.sh. Fichier volontairement en ASCII
# (Windows PowerShell 5.1 lit les fichiers sans BOM comme ANSI).
param(
  [string]$Distro = "",
  [string]$Utilisateur = "",
  [string]$Script = "",
  [string]$Heure = "12:40",
  [string]$Nom = "session-retro",
  [switch]$Supprimer
)
$ErrorActionPreference = "Stop"

if (-not $Nom -or $Nom -match '[\\/*?"<>|\[\]\r\n]') { throw "Parametre -Nom invalide" }

if ($Supprimer) {
  # Une enumeration reussie sans correspondance confirme aussi une suppression anterieure.
  # Un dossier '\' sans tache leve ObjectNotFound (CmdletizationQuery_NotFound*) ;
  # toute autre erreur (acces refuse, commande ou service indisponible) doit echouer.
  function Test-ErreurTacheAbsente {
    param($Erreur)
    return (
      $Erreur.CategoryInfo.Category -eq [System.Management.Automation.ErrorCategory]::ObjectNotFound -and
      $Erreur.Exception -isnot [System.Management.Automation.CommandNotFoundException] -and
      $Erreur.FullyQualifiedErrorId -like 'CmdletizationQuery_NotFound*'
    )
  }
  function Test-TacheRetro {
    try {
      $taches = @(Get-ScheduledTask -TaskPath '\' -ErrorAction Stop)
      foreach ($tache in $taches) {
        if ($tache.TaskName -eq $Nom) { return $true }
      }
      return $false
    } catch {
      if (Test-ErreurTacheAbsente $_) {
        return $false
      }
      throw
    }
  }
  if (Test-TacheRetro) {
    try {
      Unregister-ScheduledTask -TaskPath '\' -TaskName $Nom -Confirm:$false -ErrorAction Stop
    } catch {
      if (-not (Test-ErreurTacheAbsente $_)) { throw }
    }
    if (Test-TacheRetro) { throw "La tache Windows existe toujours." }
  }
  exit 0
}
if (-not $Distro) { throw "Parametre -Distro requis" }
if (-not $Script) { throw "Parametre -Script requis" }
foreach ($val in @($Distro, $Utilisateur, $Script)) {
  if ($val -match '["\r\n]') { throw "Parametre invalide (caractere non autorise)" }
}

if ($Utilisateur) {
  $argumentsWsl = '-d "{0}" -u "{1}" --exec /bin/bash "{2}"' -f $Distro, $Utilisateur, $Script
} else {
  $argumentsWsl = '-d "{0}" --exec /bin/bash "{1}"' -f $Distro, $Script
}
$action = New-ScheduledTaskAction -Execute "wsl.exe" -Argument $argumentsWsl
$declencheur = New-ScheduledTaskTrigger -Daily -At $Heure
# StartWhenAvailable : rattrape l'execution manquee (equivalent de Persistent=true).
$parametres = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)
$identite = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $identite -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskPath '\' -TaskName $Nom -Action $action -Trigger $declencheur -Settings $parametres `
  -Principal $principal -Description "session-retro: retrospective quotidienne des sessions Copilot CLI" -Force | Out-Null
Write-Output "Tache Windows '$Nom' enregistree ($Heure, distribution $Distro)."
