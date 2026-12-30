# SaySo installer step: Python runtime + packages + Telegram TinyASR model.
# Run by the installer (per-user, no admin). Re-runnable: finished steps are skipped.
#   -AppDir      install folder (holds the *.py files)
#   -SkipModel   do not download the TinyASR model (tests)
#   -Minimal     dictation only: the assistant stays off until it is turned on in the settings
# Log: <AppDir>\bootstrap.log. Exit code 0 = ready.
param([Parameter(Mandatory = $true)][string]$AppDir, [switch]$SkipModel, [switch]$Minimal)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$log = Join-Path $AppDir 'bootstrap.log'
function Step($msg) {
    "$(Get-Date -Format s) $msg" | Add-Content $log -Encoding utf8
    Set-Content (Join-Path $AppDir 'setup_step.txt') $msg -Encoding ascii  # the installer shows it as its status line
}
# Native tools (uv, python) write progress to stderr; in Windows PowerShell 5.1 with 'Stop' that would abort
# the script. Run them with 'Continue', log everything, and judge only by the exit code.
function Run([string]$exe, [string[]]$argv) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $exe @argv 2>&1 | ForEach-Object { "$_" } | Add-Content $log -Encoding utf8 } finally { $ErrorActionPreference = $old }
    return $LASTEXITCODE
}

try {
    Step "start: $AppDir"
    # 1. uv (Python manager): the user's own if present, else a private copy in <app>\tools
    $uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
    if (-not $uv) {
        $tools = Join-Path $AppDir 'tools'
        $uv = Join-Path $tools 'uv.exe'
        if (-not (Test-Path $uv)) {
            New-Item -ItemType Directory -Force $tools | Out-Null
            $zip = Join-Path $env:TEMP "uv-$([guid]::NewGuid()).zip"
            Step 'downloading uv'
            Invoke-WebRequest 'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip' -OutFile $zip
            Expand-Archive $zip -DestinationPath $tools -Force
            Remove-Item $zip -Force
        }
    }
    Step "uv: $uv"

    # 2. Python 3.12 + venv (uv keeps its own Python; nothing is installed system-wide)
    $py = Join-Path $AppDir '.venv\Scripts\python.exe'
    $healthy = (Test-Path $py) -and (Test-Path (Join-Path $AppDir '.venv\pyvenv.cfg')) -and ((Run $py @('-c', 'import sys')) -eq 0)
    if (-not $healthy) {
        foreach ($d in (Join-Path $AppDir 'tools\python'), (Join-Path $AppDir '.venv')) {
            if (Test-Path $d) { Step "removing the incomplete $d"; Remove-Item $d -Recurse -Force }
        }
        $env:UV_PYTHON_INSTALL_DIR = Join-Path $AppDir 'tools\python'
        Run $uv @('python', 'install', '3.12', '--no-bin', '--no-registry') | Out-Null
        $real = Get-ChildItem $env:UV_PYTHON_INSTALL_DIR -Directory -Filter 'cpython-3.12*' -ErrorAction SilentlyContinue |
                Where-Object { -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) } |
                ForEach-Object { Join-Path $_.FullName 'python.exe' } | Where-Object { Test-Path $_ } | Select-Object -First 1
        if (-not $real) { throw 'python 3.12 was not installed' }
        Step "python: $real"
        if ((Run $real @('-m', 'venv', (Join-Path $AppDir '.venv'))) -ne 0 -or -not (Test-Path $py)) { throw 'venv was not created' }
        $cfg = Join-Path $AppDir '.venv\pyvenv.cfg'
        (Get-Content $cfg) -replace '^home = .*$', ('home = ' + (Split-Path $real)) | Set-Content $cfg -Encoding ascii
    }

    # 3. packages
    Step 'installing packages'
    if ((Run $py @('-m', 'pip', 'install', '--disable-pip-version-check', '-r', (Join-Path $AppDir 'requirements.txt'))) -ne 0) { throw 'pip install failed' }
    if ((Run $py @('-c', 'import sounddevice, onnxruntime, numpy')) -ne 0) { throw 'packages do not import' }

    # 4. setup type into settings, then download TinyASR (~36 MB from GitHub)
    $setup = if ($Minimal) { 'minimal' } else { 'full' }
    if ((Run $py @((Join-Path $AppDir 'sayso_cli.py'), 'setup', $setup)) -ne 0) { throw 'settings were not written' }
    if (-not $SkipModel) {
        for ($try = 1; ; $try++) {
            Step "downloading the speech model (attempt $try)"
            $rc = Run $py @((Join-Path $AppDir 'sayso_cli.py'), 'download', 'tinyasr')
            if ($rc -eq 0 -and (Get-Content $log -Tail 1) -notmatch '"error"') { break }
            if ($try -ge 4) { throw 'model download failed' }
            Start-Sleep -Seconds (10 * $try)
        }
    }
    Step 'done'
    exit 0
} catch {
    Step "FAIL $($_.Exception.Message)"
    exit 1
}
