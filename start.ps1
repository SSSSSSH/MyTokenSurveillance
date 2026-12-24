<#
    start.ps1 - Windows PowerShell start script for MyTokenSurveillance.

    - Creates a virtualenv in .venv on first run (if missing).
    - Installs/updates dependencies from requirements.txt.
    - Starts the FastAPI app with uvicorn.

    Usage:
        .\start.ps1               # start on 127.0.0.1:8000 (or HOST/PORT from .env)
        .\start.ps1 -Reload       # start with auto-reload for development
#>

param(
    [switch]$Reload
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

$VenvPath = Join-Path $ProjectRoot ".venv"
$VenvPython = Join-Path $VenvPath "Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Host "Creating virtual environment in .venv ..."
    try {
        python -m venv $VenvPath 2>$null
    } catch {
        # `python -m venv` failing (e.g. no venv module) throws a terminating
        # NativeCommandError under $ErrorActionPreference = "Stop" even with
        # stderr redirected -- swallow it here so the system-python fallback
        # below still runs instead of aborting the whole script.
    }
}

if (Test-Path $VenvPython) {
    $PythonExe = $VenvPython
} else {
    # `python -m venv` is unavailable (e.g. a Windows embeddable Python
    # distribution with no venv module). Fall back to the system
    # interpreter directly rather than failing the whole script.
    Write-Warning "Could not create/find a .venv virtual environment -- falling back to the system 'python' on PATH."
    $PythonExe = "python"
}

Write-Host "Installing dependencies ..."
& $PythonExe -m pip install --upgrade pip --quiet
& $PythonExe -m pip install -r requirements.txt --quiet

$EnvFile = Join-Path $ProjectRoot ".env"
if (-not (Test-Path $EnvFile)) {
    Write-Host "No .env found -- copying .env.example. Fill in real credentials before relying on real collectors."
    Copy-Item (Join-Path $ProjectRoot ".env.example") $EnvFile
}

# Load simple KEY=VALUE lines from .env into the process environment so
# HOST/PORT (read below) and every collector's credentials are available.
Get-Content $EnvFile | ForEach-Object {
    $line = $_.Trim()
    if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
        $parts = $line.Split("=", 2)
        [System.Environment]::SetEnvironmentVariable($parts[0].Trim(), $parts[1].Trim())
    }
}

$BindHost = if ($env:HOST) { $env:HOST } else { "127.0.0.1" }
$BindPort = if ($env:PORT) { $env:PORT } else { "8000" }

$UvicornArgs = @("-m", "uvicorn", "backend.main:app", "--host", $BindHost, "--port", $BindPort)
if ($Reload) {
    $UvicornArgs += "--reload"
}

Write-Host "Starting MyTokenSurveillance on http://${BindHost}:${BindPort} ..."
& $PythonExe @UvicornArgs
