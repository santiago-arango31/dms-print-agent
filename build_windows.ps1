<#
    Construye el agente para Windows y, si hay Inno Setup, su instalador.

    Salida:
      dist\WMSPrintAgent\WMSPrintAgent.exe   (ejecutable + dependencias)
      dist\CET-Agente-Setup-<version>.exe    (instalador, si hay Inno Setup)

    Uso:
      .\build_windows.ps1
      .\build_windows.ps1 -CertThumbprint "A1B2..."   # firma con signtool

    Sobre la firma: sin certificado, Windows SmartScreen muestra «editor
    desconocido» y el operario tiene que dar «Más información → Ejecutar de
    todas formas». Funciona, pero es exactamente el diálogo que enseña a la
    gente a ignorar advertencias. El certificado es un trámite externo; el
    guion ya lo aplica en cuanto exista.
#>
[CmdletBinding()]
param(
    [string]$CertThumbprint = $env:WMS_AGENT_CERT_THUMBPRINT,
    [string]$TimestampUrl   = "http://timestamp.digicert.com"
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

# La versión sale de agent.py: un solo sitio donde cambiarla.
$version = (Select-String -Path "agent.py" -Pattern '^VERSION\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
Write-Host "-> Agente version $version"

if (-not (Test-Path "venv")) {
    Write-Host "-> Creando entorno virtual"
    python -m venv venv
}
& ".\venv\Scripts\Activate.ps1"

Write-Host "-> Instalando dependencias de compilacion"
python -m pip install --upgrade pip | Out-Null
pip install -r requirements-build.txt

Write-Host "-> Limpiando compilacion anterior"
Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue

Write-Host "-> PyInstaller"
pyinstaller agent-windows.spec --noconfirm

$exe = "dist\WMSPrintAgent\WMSPrintAgent.exe"
if (-not (Test-Path $exe)) { throw "PyInstaller no produjo $exe" }

if ($CertThumbprint) {
    Write-Host "-> Firmando el ejecutable"
    signtool sign /sha1 $CertThumbprint /fd SHA256 /tr $TimestampUrl /td SHA256 $exe
} else {
    Write-Warning "Sin certificado: el ejecutable sale SIN FIRMAR y SmartScreen avisara al operario."
}

$iscc = Get-Command iscc.exe -ErrorAction SilentlyContinue
if ($iscc) {
    Write-Host "-> Inno Setup"
    & $iscc.Source "/DAppVersion=$version" "installer.iss"
    $setup = "dist\CET-Agente-Setup-$version.exe"
    if ($CertThumbprint -and (Test-Path $setup)) {
        Write-Host "-> Firmando el instalador"
        signtool sign /sha1 $CertThumbprint /fd SHA256 /tr $TimestampUrl /td SHA256 $setup
    }
    Write-Host ""
    Write-Host "Listo: $setup"
} else {
    Write-Warning "Inno Setup (iscc.exe) no esta en el PATH: se construyo el ejecutable pero no el instalador."
    Write-Host "Instalalo desde https://jrsoftware.org/isdl.php y vuelve a correr este guion."
}
