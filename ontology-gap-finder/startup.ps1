<#
.SYNOPSIS
    Start the Ontology Gap Finder UI on a Windows machine (server, VM or laptop)
    so other team members can open it at http://<machine-name>:<port>.

.DESCRIPTION
    - Installs ODBC Driver 18 for SQL Server if missing (needed for "Execute in Fabric";
      needs an elevated shell the first time). Skip with -SkipOdbc.
    - Creates .venv and installs requirements.txt (first run, or with -Reinstall).
    - Checks that .env exists (LLM settings).
    - Listens on 0.0.0.0:<Port> so the UI is reachable from other machines.
    - Optionally opens the Windows Firewall port (needs an elevated shell).

    Azure App Service runs Python only on Linux: use startup.sh there.
    This script is for Windows hosts (Azure VM, on-prem server, local machine).

.EXAMPLE
    .\startup.ps1
    .\startup.ps1 -Port 8000 -OpenFirewall
    .\startup.ps1 -LocalOnly           # only this machine can open the UI
    .\startup.ps1 -SkipOdbc            # do not check / install the ODBC driver

    For "Execute in Fabric" locally, also run `az login` once (FABRIC_PREFER_CLI_CREDENTIAL=true).
#>
[CmdletBinding()]
param(
    [int]$Port = 8000,
    [switch]$LocalOnly,
    [switch]$Reinstall,
    [switch]$OpenFirewall,
    [string]$DataDir = "",
    [switch]$SkipOdbc
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

# --- ODBC Driver 18 for SQL Server ---------------------------------------------
# Same approach as Fabric-Flow-Platform/startup.ps1 (registry check + silent MSI),
# using ODBC Driver 18 (x64). A failure only disables "Execute in Fabric".
$OdbcDriverName = "ODBC Driver 18 for SQL Server"
$OdbcMsiUrl = "https://go.microsoft.com/fwlink/?linkid=2280794"   # msodbcsql 18, x64

function Test-OdbcDriver18 {
    $names = @()
    foreach ($key in @("HKLM:\SOFTWARE\ODBC\ODBCINST.INI\ODBC Drivers")) {
        if (Test-Path $key) { $names += (Get-ItemProperty $key).PSObject.Properties.Name }
    }
    return ($names -contains $OdbcDriverName)
}

if (-not $SkipOdbc) {
    if (Test-OdbcDriver18) {
        Write-Host "[startup] $OdbcDriverName is installed"
    } else {
        $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
            [Security.Principal.WindowsBuiltInRole]::Administrator)
        if (-not $isAdmin) {
            Write-Warning "[startup] $OdbcDriverName is missing. Re-run this script once as Administrator to install it (Execute in Fabric will not work until then)."
        } else {
            try {
                $msi = Join-Path $env:TEMP "msodbcsql18.msi"
                Write-Host "[startup] Downloading $OdbcDriverName"
                $ProgressPreference = "SilentlyContinue"
                Invoke-WebRequest -Uri $OdbcMsiUrl -OutFile $msi -UseBasicParsing
                Write-Host "[startup] Installing $OdbcDriverName (silent)"
                $proc = Start-Process -FilePath msiexec.exe -Wait -PassThru -NoNewWindow `
                    -ArgumentList "/i `"$msi`" /quiet /norestart IACCEPTMSODBCSQLLICENSETERMS=YES"
                Remove-Item $msi -Force -ErrorAction SilentlyContinue
                if ($proc.ExitCode -eq 0 -or $proc.ExitCode -eq 3010) {
                    Write-Host "[startup] $OdbcDriverName installed"
                } else {
                    Write-Warning "[startup] ODBC installer exit code $($proc.ExitCode); Execute in Fabric may not work."
                }
            } catch {
                Write-Warning "[startup] ODBC Driver install failed: $_"
            }
        }
    }
}

# --- Python environment -------------------------------------------------------
$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "[startup] Creating virtual environment (.venv)"
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($null -ne $py) { & py -3 -m venv .venv } else { & python -m venv .venv }
    if (-not (Test-Path $venvPython)) { throw "Could not create .venv. Install Python 3.11+ and retry." }
    $Reinstall = $true
}
if ($Reinstall) {
    Write-Host "[startup] Installing requirements"
    & $venvPython -m pip install --upgrade pip
    & $venvPython -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "pip install failed." }
}

& $venvPython -c "import pyodbc; print('[startup] pyodbc', pyodbc.version, 'drivers:', pyodbc.drivers())"

# --- Configuration ------------------------------------------------------------
if (-not (Test-Path (Join-Path $PSScriptRoot ".env"))) {
    Write-Warning "[startup] .env not found. Copy .env.example to .env and fill in the LLM settings (the UI starts, but Run will fail)."
}

# Optional: keep uploaded ontologies and results outside the app folder.
if ($DataDir -ne "") {
    $env:ONTOLOGY_DIR = Join-Path $DataDir "ontology"
    $env:RESULTS_DIR = Join-Path $DataDir "results"
    New-Item -ItemType Directory -Force -Path $env:ONTOLOGY_DIR, $env:RESULTS_DIR | Out-Null
}

# --- Network ------------------------------------------------------------------
if ($LocalOnly) { $env:HOST = "127.0.0.1" } else { $env:HOST = "0.0.0.0" }
$env:PORT = "$Port"
$env:GRADIO_ANALYTICS_ENABLED = "False"

if ($OpenFirewall) {
    $ruleName = "Ontology Gap Finder ($Port)"
    if ($null -eq (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)) {
        Write-Host "[startup] Opening inbound TCP $Port in Windows Firewall"
        New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow | Out-Null
    }
}

Write-Host "[startup] Ontology Gap Finder on $($env:HOST):$Port"
if (-not $LocalOnly) {
    Write-Host "[startup] Team URL: http://$($env:COMPUTERNAME):$Port"
}
& $venvPython main.py
exit $LASTEXITCODE
