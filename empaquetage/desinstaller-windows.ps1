# Retire IAMail (démarrage auto + exécutable). Conserve config, base et archive.
# Enregistré en UTF-8 AVEC BOM (Windows PowerShell 5).
$ErrorActionPreference = "SilentlyContinue"
$startup = [Environment]::GetFolderPath("Startup")
$progs   = [Environment]::GetFolderPath("Programs")
$base = Join-Path $env:LOCALAPPDATA "IAMail"
# D'abord le démarrage automatique, puis arrêt du compagnon en boucle : juste après une
# installation, le lanceur caché (wscript) peut encore démarrer iamail.exe une seconde
# plus tard, et l'exécutable autonome tourne en deux processus (lanceur + programme).
Remove-Item (Join-Path $startup "IAMail.lnk") -Force
$calme = 0
for ($i = 0; $i -lt 30 -and $calme -lt 3; $i++) {
  $p = @(Get-Process iamail -ErrorAction SilentlyContinue)
  if ($p.Count) { $p | Stop-Process -Force; $calme = 0 } else { $calme++ }
  Start-Sleep -Milliseconds 700
}
Remove-Item (Join-Path $progs "Cockpit IAMail.lnk") -Force
Remove-Item (Join-Path ([Environment]::GetFolderPath("Desktop")) "Cockpit IAMail.lnk") -Force
Remove-Item (Join-Path $base "iamail.exe") -Force
Remove-Item (Join-Path $base "demarrer-cache.vbs") -Force
Write-Host "✅ IAMail désinstallé. Config conservée dans $base."
