# PureAux - odinstalowanie (cmd albo PowerShell):
#
#   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Grayekk/pureaux/main/uninstall.ps1 | iex"
#
# Usuwa aplikacje z %LOCALAPPDATA%\Programs\PureAux, skroty (menu Start, pulpit) i ustawienia (%APPDATA%\PureAux).
# Nagrania w Dokumentach zostaja.

$ErrorActionPreference = 'SilentlyContinue'
$dir = if ($env:PUREAUX_DIR) { $env:PUREAUX_DIR } else { Join-Path $env:LOCALAPPDATA 'Programs\PureAux' }

Write-Host ''
Write-Host '  PureAux - odinstalowanie / uninstalling' -ForegroundColor Cyan

Get-Process PureAux | Where-Object { $_.Path -and $_.Path -like "$dir*" } | Stop-Process -Force
Start-Sleep -Milliseconds 800
Remove-Item $dir -Recurse -Force
Remove-Item (Join-Path ([Environment]::GetFolderPath('Programs')) 'PureAux.lnk') -Force
Remove-Item (Join-Path ([Environment]::GetFolderPath('Desktop')) 'PureAux.lnk') -Force
Remove-Item (Join-Path $env:APPDATA 'PureAux') -Recurse -Force
# wpis z listy aplikacji Windows (gdy instalowano przez PureAux-Setup.exe)
if (-not $env:PUREAUX_DIR) { Remove-Item 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{B7C6B0F4-3E0B-4B0E-9C57-6D1F0A5E8C21}_is1' -Recurse -Force }

Write-Host '  Gotowe / Done. Nagrania w Dokumentach zostaly / recordings in Documents were kept.' -ForegroundColor Cyan
Write-Host ''
