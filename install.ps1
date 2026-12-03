<#
  Installs marktplaats-monitor on Windows 10 or 11. No Docker, no admin rights, nothing outside
  your own user folder.

  Open PowerShell (Start menu, type PowerShell, press Enter), paste this and press Enter:

    powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/jasp-nerd/marktplaats-monitor/main/install.ps1 | iex"

  What it does, in order:
    1. installs uv (https://docs.astral.sh/uv/), the tool that fetches Python and
       marktplaats-monitor, if you don't have it yet
    2. installs marktplaats-monitor with its own private copy of Python
    3. sets it to start by itself when you sign in (a switch in its Settings)
    4. starts it in the background and opens the dashboard in your browser

  Run the same command again to update. To remove it (your searches are kept):

    powershell -ExecutionPolicy ByPass -c '$env:MARKTPLAATS_MONITOR_UNINSTALL=1; irm https://raw.githubusercontent.com/jasp-nerd/marktplaats-monitor/main/install.ps1 | iex'

  Downloaded as a file, it also takes switches:
    .\install.ps1 [-Uninstall] [-Autostart] [-NoAutostart] [-NoBrowser]

  Environment variables, for anyone scripting this:
    MARKTPLAATS_MONITOR_AUTOSTART=yes|no   start at sign-in (the default) / never
    MARKTPLAATS_MONITOR_NO_BROWSER=1       don't open the dashboard at the end
    MARKTPLAATS_MONITOR_UNINSTALL=1        same as -Uninstall
    MARKTPLAATS_MONITOR_DATA_DIR=...       where the database and log live
    MARKTPLAATS_MONITOR_WEB_PORT=...       dashboard port, if 8090 is taken
    MARKTPLAATS_MONITOR_PACKAGE=...        what to install (see $PackageSpec below)
    UV_NO_MODIFY_PATH=1              leave your PATH setting alone

  This file is plain ASCII on purpose: Windows PowerShell 5.1 can garble anything else
  when it arrives through irm.
#>
param(
    [switch]$Uninstall,
    [switch]$Autostart,
    [switch]$NoAutostart,
    [switch]$NoBrowser
)

# Everything lives in functions and only the last line runs anything, so a download cut off
# halfway can never run half an install. Nothing here calls `exit`: under `irm | iex` that
# would close the user's PowerShell window along with the error message.

function Get-VbConfig {
    # Where marktplaats-monitor comes from: the latest release on PyPI. Set MARKTPLAATS_MONITOR_PACKAGE
    # to install something else, such as a GitHub archive of an unreleased branch.
    $spec = 'marktplaats-monitor'
    if ($env:MARKTPLAATS_MONITOR_PACKAGE) { $spec = $env:MARKTPLAATS_MONITOR_PACKAGE }

    $dataDir = Join-Path $env:LOCALAPPDATA 'marktplaats-monitor'
    if ($env:MARKTPLAATS_MONITOR_DATA_DIR) { $dataDir = $env:MARKTPLAATS_MONITOR_DATA_DIR }

    $port = '8090'
    if ($env:MARKTPLAATS_MONITOR_WEB_PORT) { $port = $env:MARKTPLAATS_MONITOR_WEB_PORT }

    # Always set on Windows; the fallback only keeps a stripped-down profile from crashing.
    $startup = [Environment]::GetFolderPath('Startup')
    if (-not $startup) { $startup = $dataDir }

    $scriptUrl = 'https://raw.githubusercontent.com/jasp-nerd/marktplaats-monitor/main/install.ps1'
    return [pscustomobject]@{
        PackageSpec = $spec
        DataDir     = $dataDir
        DbPath      = Join-Path $dataDir 'app.db'
        LogPath     = Join-Path $dataDir 'marktplaats-monitor.log'
        Launcher    = Join-Path $dataDir 'start-marktplaats-monitor.ps1'
        Shortcut    = Join-Path $startup 'marktplaats-monitor.lnk'
        Port        = $port
        Url         = "http://localhost:$port"
        # Checked at 127.0.0.1: Windows tries IPv6 first for localhost, and a refused ::1
        # takes about two seconds, longer than each check waits.
        ProbeUrl    = "http://127.0.0.1:$port"
        ScriptUrl   = $scriptUrl
    }
}

function Write-VbStep([string]$Text) { Write-Host $Text }

# Runs a native command and hides what it prints. Windows PowerShell 5.1 turns redirected
# stderr into errors, which 'Stop' would treat as fatal, so the preference is relaxed here.
function Invoke-VbQuiet([string]$Exe, [string[]]$Arguments) {
    $ErrorActionPreference = 'Continue'
    & $Exe @Arguments 2>&1 | Out-Null
}

# What a program prints, read as the UTF-8 it is. Windows PowerShell 5.1 would read it in
# the console's code page, and a user folder with an umlaut in its name came back as a path
# that doesn't exist.
function Get-VbOutput([string]$Exe, [string[]]$Arguments) {
    $before = [Console]::OutputEncoding
    try {
        [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
        return ((& $Exe @Arguments) | Out-String).Trim()
    } finally {
        [Console]::OutputEncoding = $before
    }
}

# A value placed inside single quotes in a generated PowerShell file.
function ConvertTo-VbLiteral([string]$Text) { return "'" + ($Text -replace "'", "''") + "'" }

# --- uv ------------------------------------------------------------------------------

function Find-VbUv {
    $cmd = Get-Command uv.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $candidates = @()
    if ($env:UV_INSTALL_DIR) { $candidates += (Join-Path $env:UV_INSTALL_DIR 'uv.exe') }
    $candidates += (Join-Path $env:USERPROFILE '.local\bin\uv.exe')
    $candidates += (Join-Path $env:USERPROFILE '.cargo\bin\uv.exe')
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    return $null
}

function Get-VbUv {
    $uv = Find-VbUv
    if ($uv) { return $uv }
    Write-VbStep 'Installing uv, the helper that downloads Python and marktplaats-monitor for you...'
    # In a separate PowerShell, so uv's installer can't change anything in this session.
    & powershell.exe -NoProfile -ExecutionPolicy ByPass -Command 'irm https://astral.sh/uv/install.ps1 | iex' | Out-Host
    $uv = Find-VbUv
    if (-not $uv) { throw 'uv could not be installed (see the messages above).' }
    return $uv
}

# --- Starting at sign-in ----------------------------------------------------------------

# No question: starting at sign-in is what nearly everyone wants, and it is a switch in
# the dashboard's Settings, where there is room to explain it. Someone who switched it off
# there (the launcher is there, its Startup shortcut isn't) keeps that choice on update.
function Test-VbWantAutostart($S, [string]$Setting, [bool]$Already) {
    if ($Setting -match '^(yes|1|true)$') { return $true }
    if ($Setting -match '^(no|0|false)$') { return $false }
    $switchedOff = $Already -and (Test-Path -LiteralPath $S.Launcher) -and -not (Test-Path -LiteralPath $S.Shortcut)
    return -not $switchedOff
}

# --- Stopping and starting ------------------------------------------------------------

# Finds the running app: uv's small marktplaats-monitor.exe launcher, the Python it starts, and
# the hidden cmd.exe that writes its log. Matched on the command line, because the Python
# process itself is the shared interpreter uv downloaded.
function Get-VbProcess {
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.ProcessId -ne $PID -and $_.CommandLine -and (
            $_.Name -eq 'marktplaats-monitor.exe' -or
            (($_.Name -like 'python*.exe' -or $_.Name -eq 'cmd.exe') -and
             $_.CommandLine -like '*marktplaats?monitor*run*')
        )
    }
}

function Stop-VbApp {
    $procs = @(Get-VbProcess)
    foreach ($proc in $procs) {
        Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
    }
    if ($procs.Count -gt 0) { Start-Sleep -Seconds 2 }
}

function Test-VbPortInUse([string]$Port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $attempt = $client.BeginConnect('127.0.0.1', [int]$Port, $null, $null)
        return ($attempt.AsyncWaitHandle.WaitOne(700) -and $client.Connected)
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

# The launcher is what both the Startup shortcut and this installer run. It starts the app
# with no window, writing everything it prints to the log, and keeps that log from growing
# without limit. cmd.exe does the log redirection because it writes the text as-is, where
# Windows PowerShell 5.1 would turn it into UTF-16.
#
# It also stays, hidden, for as long as the app runs, because of updates. The app cannot
# replace its own files while it runs (Windows locks them), so when the dashboard's Update
# button is pressed the app exits with code 75 and the launcher runs the upgrade with
# nothing running, then starts it again. Any other exit, or a 75 within ten seconds of
# starting, ends the launcher too, so a broken start can never loop.
function Write-VbLauncher($S, [string]$Exe, [string]$Uv) {
    $exeQ = ConvertTo-VbLiteral $Exe
    $uvQ = ConvertTo-VbLiteral $Uv
    $dirQ = ConvertTo-VbLiteral $S.DataDir
    $dbQ = ConvertTo-VbLiteral $S.DbPath
    $logQ = ConvertTo-VbLiteral $S.LogPath
    $portQ = ConvertTo-VbLiteral $S.Port
    $content = @"
# Starts marktplaats-monitor in the background, and again after an update. Written by
# install.ps1; started hidden by marktplaats-monitor itself (the Startup shortcut, the icon,
# marktplaats-monitor start). Running the installer again rewrites this file.
`$exe = $exeQ
`$uv = $uvQ
`$log = $logQ
`$updating = Join-Path $dirQ 'marktplaats-monitor.updating'
`$env:MARKTPLAATS_MONITOR_DB_PATH = $dbQ
`$env:MARKTPLAATS_MONITOR_WEB_PORT = $portQ
`$env:MARKTPLAATS_MONITOR_SUPERVISED = 'windows-launcher'
if ((Test-Path -LiteralPath `$log) -and ((Get-Item -LiteralPath `$log).Length -gt 5MB)) {
    Move-Item -LiteralPath `$log -Destination "`$log.old" -Force
}
`$command = '/d /s /c ""' + `$exe + '" run >> "' + `$log + '" 2>&1"'
`$upgrade = '/d /s /c ""' + `$uv + '" tool upgrade marktplaats-monitor --no-progress --color never >> "' + `$log + '" 2>&1"'
while (`$true) {
    `$started = Get-Date
    `$app = Start-Process -FilePath `$env:ComSpec -ArgumentList `$command -WorkingDirectory $dirQ -WindowStyle Hidden -PassThru
    # Reading the handle now is what keeps ExitCode readable after it exits (PowerShell 5.1).
    `$null = `$app.Handle
    `$app.WaitForExit()
    if (`$app.ExitCode -ne 75 -or ((Get-Date) - `$started).TotalSeconds -lt 10) { break }
    # Tells `marktplaats-monitor open` (the icon) to wait rather than start a second copy meanwhile.
    Set-Content -LiteralPath `$updating -Value 'updating'
    Start-Process -FilePath `$env:ComSpec -ArgumentList `$upgrade -WorkingDirectory $dirQ -WindowStyle Hidden -Wait
    Remove-Item -LiteralPath `$updating -Force -ErrorAction SilentlyContinue
}
"@
    # UTF-8 with a byte order mark: the only way Windows PowerShell 5.1 reads a non-ASCII
    # user name in these paths correctly.
    [IO.File]::WriteAllText($S.Launcher, $content, (New-Object System.Text.UTF8Encoding $true))
}

# Through pythonw, for the same reason as the Startup shortcut below.
function Start-VbApp($S, [string]$Pythonw) {
    $env:MARKTPLAATS_MONITOR_DB_PATH = $S.DbPath
    Start-Process -FilePath $Pythonw -ArgumentList '-m marktplaats_monitor start --login' -WorkingDirectory $S.DataDir
}

# A shortcut in the Startup folder needs no admin rights, unlike a scheduled task that runs
# at sign-in, and it is easy to find and remove by hand. It runs pythonw, which has no
# window, rather than the launcher itself: Windows 11 opens PowerShell in Windows Terminal,
# which ignores -WindowStyle Hidden, so a window would show at every sign-in and closing it
# would stop marktplaats-monitor. `start --login` starts the launcher hidden, unless it was stopped.
# The app writes the same shortcut when it is switched on in Settings (control.py).
function New-VbStartupShortcut($S, [string]$Pythonw) {
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($S.Shortcut)
    $link.TargetPath = $Pythonw
    $link.Arguments = '-m marktplaats_monitor start --login'
    $link.WorkingDirectory = $S.DataDir
    $link.Description = 'marktplaats-monitor: alerts for new Marktplaats listings'
    $link.Save()
}

# marktplaats-monitor answers on /healthz once it is up: 200 when healthy, 503 until the first
# check has run. Either means it started; anything else on the port does not count.
function Wait-VbDashboard($S) {
    for ($i = 0; $i -lt 45; $i++) {
        try {
            $response = Invoke-WebRequest -UseBasicParsing -Uri "$($S.ProbeUrl)/healthz" -TimeoutSec 2
            if ($response.Content -match '"alive"') { return $true }
        } catch {
            $status = $null
            if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode }
            if ($status -eq 503) { return $true }
        }
        Start-Sleep -Seconds 1
    }
    return $false
}

# --- The two things this script does --------------------------------------------------

function Uninstall-VbApp($S) {
    Write-VbStep 'Removing marktplaats-monitor...'
    Stop-VbApp
    Remove-Item -LiteralPath $S.Shortcut -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $S.Launcher -Force -ErrorAction SilentlyContinue
    $uv = Find-VbUv
    if ($uv) {
        # The Start menu and desktop icons go first, while the program that made them is there.
        $exe = Join-Path (Get-VbOutput $uv @('tool', 'dir', '--bin')) 'marktplaats-monitor.exe'
        if (Test-Path -LiteralPath $exe) {
            $env:MARKTPLAATS_MONITOR_DB_PATH = $S.DbPath
            & $exe shortcuts --remove *> $null
        }
        Invoke-VbQuiet $uv @('tool', 'uninstall', 'marktplaats-monitor')
    }
    [Environment]::SetEnvironmentVariable('MARKTPLAATS_MONITOR_DB_PATH', $null, 'User')
    Write-Host ''
    Write-Host 'marktplaats-monitor is removed.'
    Write-Host 'Your searches and settings are still here, in case you come back:'
    Write-Host "  $($S.DataDir)"
    Write-Host 'Delete that folder if you want them gone too.'
    Write-Host 'uv, the helper used to install it, is still there for other tools. To remove it as well:'
    Write-Host '  https://docs.astral.sh/uv/getting-started/installation/#uninstallation'
}

function Install-VbApp($S, [string]$AutostartSetting, [bool]$OpenBrowser) {
    New-Item -ItemType Directory -Force -Path $S.DataDir | Out-Null
    $uv = Get-VbUv
    $exe = Join-Path (Get-VbOutput $uv @('tool', 'dir', '--bin')) 'marktplaats-monitor.exe'
    # The tool's own Python, whose pythonw runs without a window.
    $pythonw = Join-Path (Get-VbOutput $uv @('tool', 'dir')) 'marktplaats-monitor\Scripts\pythonw.exe'

    $already = Test-Path -LiteralPath $exe
    if ($already) {
        Write-VbStep 'marktplaats-monitor is already installed. Updating it to the newest version...'
    } else {
        Write-VbStep 'Installing marktplaats-monitor. The first time this also downloads Python (about 30 MB),'
        Write-VbStep 'so give it a minute...'
    }
    # A running copy keeps its files locked, and the update would fail halfway.
    Stop-VbApp

    # --managed-python: a Python that uv looks after itself, so another Python on this PC
    # can never break the install. --reinstall-package: the archive URL never changes, so
    # without it a re-run would keep the old copy.
    & $uv tool install --quiet --upgrade --reinstall-package marktplaats-monitor --managed-python --python 3.13 $S.PackageSpec
    if ($LASTEXITCODE -ne 0) { throw 'The download or install failed (see the messages above).' }
    if (-not (Test-Path -LiteralPath $exe)) { throw "The install finished, but $exe is missing." }

    if (-not $env:UV_NO_MODIFY_PATH) { Invoke-VbQuiet $uv @('tool', 'update-shell') }
    # So `marktplaats-monitor status` typed in any new window reads the same database as the copy
    # running in the background.
    [Environment]::SetEnvironmentVariable('MARKTPLAATS_MONITOR_DB_PATH', $S.DbPath, 'User')
    $version = Get-VbOutput $exe @('--version')

    if (Test-VbPortInUse $S.Port) {
        Write-Host ''
        Write-Host "Something else is already using port $($S.Port) on this PC (maybe an older copy running in"
        Write-Host 'Docker?). Stop it, or choose another port by running this in PowerShell first:'
        Write-Host '  $env:MARKTPLAATS_MONITOR_WEB_PORT = 8001'
        Write-Host 'and then the install command again.'
        throw "Port $($S.Port) is taken."
    }

    $autostarted = Test-VbWantAutostart $S $AutostartSetting $already
    Write-VbLauncher $S $exe $uv
    # Installing (or updating) is asking for it to run, even if it was stopped before.
    Remove-Item -LiteralPath (Join-Path $S.DataDir 'marktplaats-monitor.stopped') -Force -ErrorAction SilentlyContinue
    if ($autostarted) {
        New-VbStartupShortcut $S $pythonw
        Write-Host 'It starts by itself whenever you sign in (switch that off in Settings, General).'
    } else {
        Remove-Item -LiteralPath $S.Shortcut -Force -ErrorAction SilentlyContinue
    }
    Start-VbApp $S $pythonw

    Write-Host ''
    if (-not (Wait-VbDashboard $S)) {
        throw "It installed, but didn't start. The log may say why: $($S.LogPath)"
    }
    if ($already) {
        Write-Host "Updated and running: $version" -ForegroundColor Green
    } else {
        Write-Host "All done. $version is running." -ForegroundColor Green
    }
    # The icons that open it again later: the Start menu and the desktop.
    $env:MARKTPLAATS_MONITOR_DB_PATH = $S.DbPath
    & $exe shortcuts *> $null
    $icon = ($LASTEXITCODE -eq 0)
    if ($OpenBrowser) { Start-Process $S.Url }

    Write-Host ''
    Write-Host "  Dashboard:     $($S.Url)"
    Write-Host "  Your data:     $($S.DataDir)"
    Write-Host "  Log file:      $($S.LogPath)"
    Write-Host ''
    if ($already) {
        Write-Host 'Your searches and alert settings are as you left them.'
    } else {
        Write-Host 'Next: in the dashboard, choose where alerts go (Telegram, Discord, or one of the'
        Write-Host 'other options), then paste a Marktplaats or 2dehands search.'
    }
    Write-Host 'Alerts arrive while this PC is on, awake and online: in Settings, System, Power,'
    Write-Host 'set "Make my device sleep" to Never while plugged in.'
    Write-Host ''
    Write-Host "Closing the browser doesn't stop it. To get back to the dashboard later:"
    if ($icon) {
        Write-Host '  open marktplaats-monitor from the Start menu or the icon on your desktop,'
        Write-Host '  or type marktplaats-monitor in a new PowerShell window.'
    } else {
        Write-Host '  type marktplaats-monitor in a new PowerShell window.'
    }
    Write-Host ''
    Write-Host '  Stop:          marktplaats-monitor stop   (or Settings, Stop marktplaats-monitor; it stays stopped'
    Write-Host '                 until you open it again)'
    Write-Host '  Log:           marktplaats-monitor logs'
    Write-Host "  Update:        the dashboard's Update button, or run the install command again"
    if (-not $autostarted) {
        Write-Host '                 (not started at sign-in: after a restart, open it again)'
    }
    Write-Host "  Uninstall:     powershell -ExecutionPolicy ByPass -c '`$env:MARKTPLAATS_MONITOR_UNINSTALL=1; irm $($S.ScriptUrl) | iex'"
}

function Invoke-VbInstaller([bool]$UninstallSwitch, [bool]$AutostartSwitch, [bool]$NoAutostartSwitch, [bool]$NoBrowserSwitch) {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    # GitHub and astral.sh only speak TLS 1.2 or newer; older Windows 10 builds don't offer
    # it to scripts by default.
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    try {
        $S = Get-VbConfig
        if ($UninstallSwitch -or $env:MARKTPLAATS_MONITOR_UNINSTALL) {
            Uninstall-VbApp $S
            return
        }
        $autostartSetting = 'default'
        if ($env:MARKTPLAATS_MONITOR_AUTOSTART) { $autostartSetting = $env:MARKTPLAATS_MONITOR_AUTOSTART }
        if ($AutostartSwitch) { $autostartSetting = 'yes' }
        if ($NoAutostartSwitch) { $autostartSetting = 'no' }
        $openBrowser = -not ($NoBrowserSwitch -or $env:MARKTPLAATS_MONITOR_NO_BROWSER)
        Install-VbApp $S $autostartSetting $openBrowser
    } catch {
        Write-Host ''
        Write-Host "Sorry, that didn't work: $($_.Exception.Message)" -ForegroundColor Red
        Write-Host "If you're stuck, open an issue and paste everything above:"
        Write-Host '  https://github.com/jasp-nerd/marktplaats-monitor/issues/new/choose'
    }
}

Invoke-VbInstaller ([bool]$Uninstall) ([bool]$Autostart) ([bool]$NoAutostart) ([bool]$NoBrowser)
