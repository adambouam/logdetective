# Installs logdetective for the current Windows user. No administrator rights needed.
#   install.bat              install or update (double-click works)
#   install.bat -Uninstall   remove everything it installed
#
# Uses Python 3.11+ if the machine has it. If not, it downloads a private copy with uv
# (https://docs.astral.sh/uv) into its own folder.
# LOGDETECTIVE_NO_PATH=1 leaves the user's PATH alone.
# LOGDETECTIVE_PRIVATE_PYTHON=1 always uses the private copy.
param([switch]$Uninstall)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Source = Split-Path -Parent $MyInvocation.MyCommand.Path
$App = Join-Path $env:LOCALAPPDATA 'logdetective'
$Bin = Join-Path $App 'bin'
$Launcher = Join-Path $Bin 'logdetective.cmd'
$Pyz = Join-Path $App 'logdetective.pyz'
$Ours = Join-Path $App '.installed-by-logdetective'  # lets -Uninstall clean up after a failed install too

function Get-UserPath {
    # Read without expanding, so entries such as %USERPROFILE%\bin survive a rewrite.
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
    $value = $key.GetValue('Path', '', 'DoNotExpandEnvironmentNames')
    $key.Close()
    return [string]$value
}
function Set-UserPath([string]$Value) {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
    $key.SetValue('Path', $Value, 'ExpandString')
    $key.Close()
    # Changing any variable this way tells running programs to reload the environment.
    [Environment]::SetEnvironmentVariable('LOGDETECTIVE_REFRESH', '1', 'User')
    [Environment]::SetEnvironmentVariable('LOGDETECTIVE_REFRESH', $null, 'User')
}
function Invoke-Quiet([string]$Program, [string[]]$Arguments) {
    # Windows PowerShell turns any stderr output into an error unless told otherwise.
    $ErrorActionPreference = 'Continue'
    $output = & $Program @Arguments 2>&1 | ForEach-Object { "$_" }
    return [pscustomobject]@{ Ok = ($LASTEXITCODE -eq 0); Output = ($output -join "`n") }
}
function Test-Python([string]$Program) {
    $code = 'import sys, json, ssl, zipapp, zlib; print(getattr(sys, ''_base_executable'', None) or sys.executable) if sys.version_info >= (3, 11) else sys.exit(1)'
    try { $result = Invoke-Quiet $Program @('-I', '-c', $code) } catch { return $null }
    if ($result.Ok -and (Test-Path -LiteralPath $result.Output.Trim())) { return $result.Output.Trim() }
    return $null
}
function Find-PrivatePython {
    Get-ChildItem -Path (Join-Path $App 'python\*\python.exe') -ErrorAction SilentlyContinue |
        ForEach-Object { Test-Python $_.FullName } | Where-Object { $_ } | Select-Object -First 1
}
function Find-Python {
    if ($env:LOGDETECTIVE_PRIVATE_PYTHON -eq '1') { return Find-PrivatePython }
    # Look installs up in the registry (PEP 514). Running "py" or the WindowsApps "python"
    # could install a Python as a side effect, so those are never started.
    $roots = 'HKCU:\Software\Python\PythonCore', 'HKLM:\Software\Python\PythonCore'
    $candidates = @(Get-ChildItem -Path $roots -ErrorAction SilentlyContinue | ForEach-Object {
        $key = $_.OpenSubKey('InstallPath')
        if ($key) {
            $exe = $key.GetValue('ExecutablePath')
            if (-not $exe -and $key.GetValue('')) { $exe = Join-Path $key.GetValue('') 'python.exe' }
            $exe
            $key.Close()
        }
    })
    $candidates += @(Get-Command python, python3 -All -CommandType Application -ErrorAction SilentlyContinue |
        ForEach-Object { $_.Source } | Where-Object { $_ -notlike '*\WindowsApps\*' })
    foreach ($exe in $candidates) {
        if ($exe -and (Test-Path -LiteralPath $exe)) {
            $found = Test-Python $exe
            if ($found) { return $found }
        }
    }
    return Find-PrivatePython
}
function Get-PrivatePython([string]$Temp) {
    Write-Host 'Downloading a private copy of Python (about 25 MB)...'
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $script = Join-Path $Temp 'uv.ps1'
    Invoke-WebRequest -UseBasicParsing 'https://astral.sh/uv/install.ps1' -OutFile $script
    $env:UV_UNMANAGED_INSTALL = Join-Path $Temp 'uv'
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $App 'python'
    $env:UV_CACHE_DIR = Join-Path $Temp 'cache'
    $env:UV_PYTHON_INSTALL_BIN = '0'
    $env:UV_PYTHON_INSTALL_REGISTRY = '0'
    $step = Invoke-Quiet 'powershell' @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $script)
    if ($step.Ok) {
        $step = Invoke-Quiet (Join-Path $Temp 'uv\uv.exe') @('python', 'install', '--no-config', '3.13')
    }
    if (-not $step.Ok) { throw "could not download Python:`n$($step.Output)" }
    return Find-PrivatePython
}

if ($Uninstall) {
    if ((Test-Path -LiteralPath $Pyz) -or (Test-Path -LiteralPath $Ours)) { Remove-Item -LiteralPath $App -Recurse -Force }
    $old = Get-UserPath
    $new = (($old -split ';') | Where-Object { $_ -ne $Bin }) -join ';'
    if ($new -ne $old) { Set-UserPath $new }
    Write-Host 'logdetective was removed.'
    exit 0
}

$Temp = Join-Path ([IO.Path]::GetTempPath()) ('logdetective-' + [Guid]::NewGuid().ToString('N'))
try {
    if (-not (Test-Path -LiteralPath (Join-Path $Source 'logdetective\cli.py'))) {
        throw 'run this from the logdetective project folder'
    }
    New-Item -ItemType Directory -Force -Path $App, $Bin, $Temp | Out-Null
    New-Item -ItemType File -Force -Path $Ours | Out-Null
    $python = Find-Python
    if (-not $python) { $python = Get-PrivatePython $Temp }
    if (-not $python) { throw 'could not get Python. Install Python 3.11+ from python.org and run this again.' }
    Write-Host "Using Python at $python"

    $build = Invoke-Quiet $python @('-I', (Join-Path $Source 'scripts\build_pyz.py'), $Pyz)
    if (-not $build.Ok) { throw $build.Output }
    "@echo off`r`n`"$python`" -I `"%~dp0..\logdetective.pyz`" %*" |
        Out-File -LiteralPath $Launcher -Encoding oem

    Write-Host 'Checking the installation with the built-in demo...'
    $check = Invoke-Quiet $Launcher @('demo', '--out', (Join-Path $Temp 'demo'))
    if (-not $check.Ok) { throw "the self-check failed:`n$($check.Output)" }

    $next = 'logdetective'
    if ($env:LOGDETECTIVE_NO_PATH -eq '1') {
        $next = "`"$Launcher`""
    } elseif (((Get-UserPath) -split ';') -notcontains $Bin) {
        Set-UserPath ((Get-UserPath).TrimEnd(';') + ';' + $Bin).TrimStart(';')
        Write-Host 'Added logdetective to your PATH. Open a new terminal to use it.'
    }
    Write-Host "`nlogdetective is installed and working. Start it with: $next"
} catch {
    Write-Host "Error: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
} finally {
    if (Test-Path -LiteralPath $Temp) { Remove-Item -LiteralPath $Temp -Recurse -Force }
}
