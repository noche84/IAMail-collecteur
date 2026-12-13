@echo off
rem IAMail : installation (ou mise a jour) pour l'utilisateur connecte, sans droits admin.
rem Double-clic. Les fichiers de la release doivent etre dans ce meme dossier :
rem   iamail-windows-x64.exe, installer-windows.ps1, config.exemple.json
rem   (+ facultatif cle-ia.txt contenant la cle Mistral).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0installer-windows.ps1" %*
echo.
pause
