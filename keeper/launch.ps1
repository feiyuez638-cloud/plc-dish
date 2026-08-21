# Petri dish launcher - runs silently in the background.
#
# Deliberately ASCII-only. Windows PowerShell 5.1 reads a BOM-less UTF-8 file as
# ANSI, which mangles any non-ASCII text; the previous .bat died exactly that way
# (cmd.exe parsed UTF-8 Chinese comments as GBK and swallowed whole command lines,
# so even `echo` and `set` reported "not an internal or external command").
# Nothing here is shown to the user, so English costs nothing.

$ErrorActionPreference = 'SilentlyContinue'

$Root     = 'C:\Users\Honerable\Workspace\plc-dish'
$Python   = Join-Path $Root '.venv\Scripts\pythonw.exe'   # pythonw = no console window
$PythonC  = Join-Path $Root '.venv\Scripts\python.exe'
$WebApp   = Join-Path $Root 'keeper\web.py'
$SetupSh  = '/mnt/c/Users/Honerable/Workspace/plc-dish/dish/wsl-setup.sh'
$PanelUrl = 'http://127.0.0.1:8848'
$DeskUrl  = 'http://127.0.0.1:6080/vnc.html'
$LogFile  = Join-Path $Root 'logs\launcher.log'

function Write-Log($msg) {
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $msg" | Out-File $LogFile -Append -Encoding utf8
}

function Test-Port($url, $timeoutSec = 5) {
    try {
        $r = Invoke-WebRequest -Uri $url -TimeoutSec $timeoutSec -UseBasicParsing
        return $r.StatusCode -eq 200
    } catch { return $false }
}

Write-Log '--- launcher start ---'

# 1. Container + desktop. One probe covers dockerd, the container and the socat
#    forward: if 6080 answers, all three are alive.
if (-not (Test-Port $DeskUrl 6)) {
    Write-Log 'desktop port down, running wsl-setup.sh'
    Start-Process -FilePath 'wsl.exe' `
        -ArgumentList '-d','Ubuntu-24.04','-u','root','--','bash',$SetupSh `
        -WindowStyle Hidden -Wait
    Start-Sleep -Seconds 3
    Write-Log ("desktop after setup: " + (Test-Port $DeskUrl 8))
} else {
    Write-Log 'desktop already up'
}

# 2. Panel service. pythonw.exe keeps it windowless; fall back to a hidden
#    python.exe if the venv has no pythonw.
if (-not (Test-Port "$PanelUrl/api/state" 4)) {
    Write-Log 'panel down, starting web.py'
    if (Test-Path $Python) {
        Start-Process -FilePath $Python -ArgumentList $WebApp `
            -WorkingDirectory $Root -WindowStyle Hidden
    } else {
        Start-Process -FilePath $PythonC -ArgumentList $WebApp `
            -WorkingDirectory $Root -WindowStyle Hidden
    }
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 500
        if (Test-Port "$PanelUrl/api/state" 3) { break }
    }
    Write-Log ("panel after start: " + (Test-Port "$PanelUrl/api/state" 3))
} else {
    Write-Log 'panel already up'
}

# 3. Open the panel in app mode: no address bar, no tab strip - looks like a
#    standalone program rather than a browser tab.
$chrome = "$env:ProgramFiles\Google\Chrome\Application\chrome.exe"
$edge   = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"

if (Test-Path $chrome) {
    Start-Process $chrome "--app=$PanelUrl --window-size=1560,1000"
} elseif (Test-Path $edge) {
    Start-Process $edge "--app=$PanelUrl --window-size=1560,1000"
} else {
    Start-Process $PanelUrl
}

Write-Log '--- launcher done ---'
