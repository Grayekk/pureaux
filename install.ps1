# PureAux - instalacja i aktualizacja jedna komenda (cmd albo PowerShell):
#
#   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Grayekk/pureaux/main/install.ps1 | iex"
#
# Co robi: pobiera najnowsze wydanie z GitHuba, wypakowuje PureAux do
# %LOCALAPPDATA%\Programs\PureAux, dodaje skrot w menu Start i na pulpicie, uruchamia aplikacje.
# Bez uprawnien administratora, nic poza tymi miejscami.
# Ponowne uruchomienie = aktualizacja do najnowszej wersji (ustawienia i profil szumu zostaja).

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # szybsze pobieranie w Windows PowerShell 5.1
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$repo = 'Grayekk/pureaux'
$dir  = if ($env:PUREAUX_DIR) { $env:PUREAUX_DIR } else { Join-Path $env:LOCALAPPDATA 'Programs\PureAux' }
$exe  = Join-Path $dir 'PureAux.exe'

Write-Host ''
Write-Host '  PureAux - instalacja / installing' -ForegroundColor Cyan
Write-Host ''

# 1) najnowsze wydanie
$release = Invoke-RestMethod "https://api.github.com/repos/$repo/releases/latest" -Headers @{ 'User-Agent' = 'PureAux-installer' }
$asset = $release.assets | Where-Object { $_.name -eq 'PureAux.zip' } | Select-Object -First 1
if (-not $asset) { throw "Nie znaleziono PureAux.zip w wydaniu $($release.tag_name)." }
Write-Host "  Wersja / version: $($release.tag_name)"

$zip = Join-Path $env:TEMP "PureAux-$($release.tag_name).zip"
Write-Host '  Pobieranie / downloading (~65 MB)...'
Invoke-WebRequest $asset.browser_download_url -OutFile $zip -UseBasicParsing

# 2) zamknij zainstalowana kopie (aktualizacja) i wypakuj na czysto
Get-Process PureAux -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path -like "$dir*" } |
    Stop-Process -Force
Start-Sleep -Milliseconds 800
if (Test-Path (Join-Path $dir '_internal')) { Remove-Item (Join-Path $dir '_internal') -Recurse -Force }
New-Item -ItemType Directory -Force $dir | Out-Null
Expand-Archive $zip -DestinationPath $dir -Force
Remove-Item $zip -ErrorAction SilentlyContinue
if (-not (Test-Path $exe)) { throw "Brak $exe po wypakowaniu." }
Write-Host "  Zainstalowano / installed: $exe"

# 3) skroty: menu Start i pulpit
$shell = New-Object -ComObject WScript.Shell
$links = @((Join-Path ([Environment]::GetFolderPath('Programs')) 'PureAux.lnk'))
if (-not $env:PUREAUX_NO_DESKTOP) { $links += (Join-Path ([Environment]::GetFolderPath('Desktop')) 'PureAux.lnk') }
foreach ($lnk in $links) {
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = $exe
    $s.WorkingDirectory = $dir
    $s.IconLocation = "$exe,0"
    $s.Description = 'PureAux - clean sound from AUX'
    $s.Save()
}
Write-Host '  Skroty / shortcuts: OK'

# 4) start
if (-not $env:PUREAUX_NO_START) {
    Start-Process $exe -WorkingDirectory $dir
    Write-Host ''
    Write-Host '  Gotowe! / Done!' -ForegroundColor Cyan
}
Write-Host ''
