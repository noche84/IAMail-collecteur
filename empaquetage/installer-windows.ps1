# Installe IAMail pour l'utilisateur courant sur Windows : exécutable + config prête +
# démarrage automatique CACHÉ (aucune fenêtre, aucun terminal) + raccourci cockpit.
# AUCUN droit administrateur requis. Relancer le script = mise à jour (la config et la
# base sont gardées).
#
#   powershell -ExecutionPolicy Bypass -File installer-windows.ps1 [-Cle <clé Mistral>]
#              [-Adresses a@x.be,b@x.be] [-Source auto|outlook|thunderbird] [chemin\iamail.exe]
#
# Ou double-clic sur installer-windows.cmd (même dossier).
#
# Ce fichier DOIT rester en UTF-8 AVEC BOM : sans BOM, Windows PowerShell 5 le lit en ANSI
# et l'octet 0x94 d'un tiret « — » devient un guillemet qui ferme les chaînes.
#
# - Source « auto » : Outlook classique s'il est installé (agent COM : relève + retour-mail),
#   sinon Thunderbird (profils détectés). Le nouvel Outlook n'est pas pilotable : voir le
#   message en fin d'installation.
# - Clé IA : -Cle, sinon la variable IAMAIL_MISTRAL_KEY, sinon un fichier cle-ia.txt posé à
#   côté du script (pratique pour un partage réseau : un seul endroit pour les 18 postes).
#   Sans clé, le tri se fait par les règles seules.
# - Adresses : -Adresses, sinon détectées dans Outlook au premier passage du compagnon.
param(
  [Parameter(Position = 0)][string]$Exe,
  [string]$Cle,
  [string[]]$Adresses,
  [ValidateSet("auto", "outlook", "thunderbird")][string]$Source = "auto"
)
$ErrorActionPreference = "Stop"
$ici = $PSScriptRoot
$utf8 = New-Object System.Text.UTF8Encoding $false     # JSON sans BOM
# PowerShell 5 : sans cela, ConvertTo-Json écrit un tableau en {"value":[…],"Count":n}.
Remove-TypeData System.Array -ErrorAction SilentlyContinue

if (-not $Exe) {
  # Release GitHub (à plat) : iamail-windows-x64.exe à côté du script ; sinon le dépôt.
  $Exe = @((Join-Path $ici "iamail-windows-x64.exe"), (Join-Path $ici "iamail.exe"),
    (Join-Path $ici "..\compagnon\dist\iamail.exe")) |
    Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $Exe -or -not (Test-Path $Exe)) {
  Write-Error "Exécutable introuvable (iamail-windows-x64.exe à côté de ce script).`nTélécharge-le depuis la release GitHub, ou construis-le : construire-windows.ps1"
  exit 1
}

$base = Join-Path $env:LOCALAPPDATA "IAMail"
$archive = Join-Path $env:USERPROFILE "IAMail\Archive"
New-Item -ItemType Directory -Force -Path $base, $archive | Out-Null

# ── Exécutable ───────────────────────────────────────────────────────────────
# Mise à jour : Windows refuse de remplacer un .exe en cours d'exécution → on arrête
# d'abord le compagnon déjà installé (il est relancé, caché, à la fin du script).
$cible = Join-Path $base "iamail.exe"
Get-Process -Name iamail -ErrorAction SilentlyContinue |
  Where-Object { $_.Path -eq $cible } |
  ForEach-Object { Write-Host "• Arrêt du compagnon en cours (PID $($_.Id))"; Stop-Process -Id $_.Id -Force }
Start-Sleep -Milliseconds 800
Copy-Item $Exe $cible -Force
Unblock-File $cible -ErrorAction SilentlyContinue      # téléchargé : marque « Internet » retirée
Write-Host "• Exécutable installé : $cible"

# ── Source des mails ─────────────────────────────────────────────────────────
$outlookClassique = Test-Path "Registry::HKEY_CLASSES_ROOT\Outlook.Application\CLSID"
$nouvelOutlook = $false
try { $nouvelOutlook = $null -ne (Get-AppxPackage -Name "Microsoft.OutlookForWindows" -ErrorAction SilentlyContinue) } catch { }
$tbBoites = @()
if (Test-Path (Join-Path $env:APPDATA "Thunderbird\Profiles")) {
  $tbBoites = @(Get-ChildItem (Join-Path $env:APPDATA "Thunderbird\Profiles") -Directory |
    ForEach-Object {
      Get-ChildItem (Join-Path $_.FullName "ImapMail\*\INBOX") -File -ErrorAction SilentlyContinue
      Get-ChildItem (Join-Path $_.FullName "Mail\*\Inbox") -File -ErrorAction SilentlyContinue
    } | ForEach-Object { $_.FullName })
}
if ($Source -eq "auto") {
  $Source = if ($outlookClassique) { "outlook" } elseif ($tbBoites.Count) { "thunderbird" } else { "outlook" }
}
Write-Host "• Source des mails : $Source"

# ── Configuration ────────────────────────────────────────────────────────────
$cfg = Join-Path $base "config.json"
$aRefaire = -not (Test-Path $cfg)
if (-not $aRefaire) {
  # Une config d'une ancienne version (copie de l'exemple Linux : /home/…) est inutilisable
  # sous Windows : on la met de côté et on en refait une propre.
  try {
    $ancienne = [IO.File]::ReadAllText($cfg) | ConvertFrom-Json
    if ("$($ancienne.dossier_destination)".StartsWith("/")) { $aRefaire = $true }
  } catch { $aRefaire = $true }
  if ($aRefaire) {
    Move-Item $cfg "$cfg.ancienne" -Force
    Write-Host "• Ancienne config inutilisable sous Windows, gardée dans config.json.ancienne"
  }
}
if ($aRefaire) {
  $exemple = @((Join-Path $ici "config.exemple.json"), (Join-Path $ici "..\compagnon\config.exemple.json")) |
    Where-Object { Test-Path $_ } | Select-Object -First 1
  if (-not $exemple) { Write-Error "config.exemple.json introuvable à côté du script."; exit 1 }
  $c = [IO.File]::ReadAllText($exemple, $utf8) | ConvertFrom-Json
  $c.collecteur = $Source
  $c.dossier_staging = Join-Path $base "Entree"
  $c.dossier_destination = $archive
  $c.base_sqlite = Join-Path $base "iamail_index.sqlite3"
  $c.mbox_sources = @($tbBoites)
  $c.mes_adresses = @($Adresses | Where-Object { $_ } | ForEach-Object { $_.Trim().ToLower() })
  $c.ia.fournisseur = "mistral"          # sans clé : tri par les règles, signalé au cockpit
  $c.ia.cle = ""                         # la clé vit dans la variable d'environnement
  [IO.File]::WriteAllText($cfg, ($c | ConvertTo-Json -Depth 8), $utf8)
  Write-Host "• Config créée : $cfg"
} else {
  Write-Host "• Config existante gardée : $cfg"
}

# ── Clé IA ───────────────────────────────────────────────────────────────────
if (-not $Cle) { $Cle = $env:IAMAIL_MISTRAL_KEY }
$fichierCle = Join-Path $ici "cle-ia.txt"
if (-not $Cle -and (Test-Path $fichierCle)) { $Cle = ([IO.File]::ReadAllText($fichierCle)).Trim() }
if ($Cle) {
  [Environment]::SetEnvironmentVariable("MISTRAL_API_KEY", $Cle, "User")
  $env:MISTRAL_API_KEY = $Cle            # pour le compagnon lancé à la fin de ce script
  Write-Host "• Clé Mistral enregistrée (variable utilisateur MISTRAL_API_KEY)"
} elseif (-not [Environment]::GetEnvironmentVariable("MISTRAL_API_KEY", "User")) {
  Write-Host "• Pas de clé IA : le tri se fera par les règles seules (relancer avec -Cle pour l'IA)"
}

# ── Démarrage caché ──────────────────────────────────────────────────────────
$vbs = Join-Path $base "demarrer-cache.vbs"
@"
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = "$base"
sh.Run """$cible"" --config ""$cfg"" service", 0, False
"@ | Set-Content -Encoding ASCII $vbs

$startup = [Environment]::GetFolderPath("Startup")
$ws = New-Object -ComObject WScript.Shell
$lnk = $ws.CreateShortcut((Join-Path $startup "IAMail.lnk"))
$lnk.TargetPath = "wscript.exe"
$lnk.Arguments = """$vbs"""
$lnk.WindowStyle = 7
$lnk.Description = "IAMail — compagnon de tri des emails"
$lnk.Save()
Write-Host "• Démarrage automatique (caché) installé dans le dossier Démarrage"

$progs = [Environment]::GetFolderPath("Programs")
$lnk2 = $ws.CreateShortcut((Join-Path $progs "Cockpit IAMail.lnk"))
$lnk2.TargetPath = "http://127.0.0.1:8740/"
$lnk2.Description = "Ouvrir le cockpit IAMail"
$lnk2.Save()
$bureau = [Environment]::GetFolderPath("Desktop")
Copy-Item (Join-Path $progs "Cockpit IAMail.lnk") (Join-Path $bureau "Cockpit IAMail.lnk") -Force

Start-Process wscript.exe -ArgumentList "`"$vbs`""
Write-Host "`n✅ Installé. Le compagnon tourne (caché) et démarrera à chaque ouverture de session."
Write-Host "   Cockpit : http://127.0.0.1:8740/  (icône « Cockpit IAMail » sur le bureau)"
Write-Host "   Première ouverture : le cockpit demande la fonction de la personne (⚙ Réglages)."
if ($Source -eq "outlook" -and -not $outlookClassique) {
  if ($nouvelOutlook) {
    Write-Host "`n⚠ Seul le NOUVEL Outlook est présent : il ne se pilote pas (pas de COM)."
    Write-Host "  Repasser à Outlook classique : dans le nouvel Outlook, bascule « Nouvel Outlook »"
    Write-Host "  en haut à droite → désactiver ; ou installer Outlook classique (Microsoft 365)."
  } else {
    Write-Host "`n⚠ Outlook classique introuvable sur ce poste : la relève attendra qu'il le soit."
  }
}
if ($Source -eq "outlook") {
  Write-Host "   Outlook doit rester ouvert : c'est lui qui fournit les mails (aucun accès serveur)."
}
