<#
Corral Light on Windows, through WSL2 (Windows Subsystem for Linux).

  irm https://raw.githubusercontent.com/cvp1/corral-light/master/install-windows.ps1 | iex

With options (Windows PowerShell 5.1 or PowerShell 7, a normal - not admin - window):

  & ([scriptblock]::Create((irm https://raw.githubusercontent.com/cvp1/corral-light/master/install-windows.ps1))) -Lanes claude,codex

Corral Light is a Linux program. This script gives it a Linux to run in and
then runs the ordinary Linux installer (install.sh) inside it:

  1. WSL2           installed if missing (asks for admin once; Windows then
                    needs a restart - run the same line again afterwards)
  2. Ubuntu         installed if missing; you create a Linux user + password
  3. systemd        switched on in that distro, so the hub runs as a service
  4. keep-alive     WSL stops a distro once no Windows program holds it open;
                    a hidden 'sleep' holds it open while you are signed in
                    (Startup folder entry, started now too)
  5. install.sh     the Linux installer, unchanged: it asks its two questions,
                    signs you in to each assistant, and opens the wall in your
                    Windows browser
  6. check          that Windows reaches the hub on http://127.0.0.1:<port>/
  7. Start menu     a "Corral Light" entry that opens the wall, already paired

Run it again any time: every step checks before it changes anything.
-Uninstall runs install.sh --uninstall in the distro and removes the Windows
entries; WSL and the distro are left in place (they may hold other work).

Notes for editors (each was a real Windows PowerShell 5.1 trap):
  - Plain ASCII only: 5.1 reads a BOM-less file in the local code page.
  - Interactive wsl.exe calls stay at the top level. Inside a function whose
    result is used, PowerShell captures the native output and the Linux
    installer's prompts disappear.
  - Never pass "" or an argument containing a double quote to a native
    program (5.1 drops the first and mangles the second). Shell work goes to
    the distro as a script file instead (Save-DistroScript).
  - Start-Process -ArgumentList does not quote array items with spaces; the
    keep-alive's arguments have none.
  - Die throws rather than exits: under 'irm | iex', exit closes the window.
#>
param(
    [string]$Distro = "Ubuntu",
    [string]$Lanes = "",
    [string]$Ref = "master",
    [int]$Port = 8098,
    [switch]$Yes,
    [switch]$SkipLogins,
    [switch]$Uninstall
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = "Stop"

$Repo = "cvp1/corral-light"
$AppDir = Join-Path $env:LOCALAPPDATA "CorralLight"
$KeepLnk = Join-Path ([Environment]::GetFolderPath("Startup")) "Corral Light (keep running).lnk"
$OpenLnk = Join-Path ([Environment]::GetFolderPath("Programs")) "Corral Light.lnk"
$Wsl = Join-Path $env:SystemRoot "System32\wsl.exe"
$KeepMarker = "CORRAL_KEEPALIVE=1"
# wsl.exe writes UTF-16 unless asked for UTF-8; older builds ignore the ask,
# so Read-Wsl strips the NULs as well.
$env:WSL_UTF8 = "1"

function Say([string]$m)  { Write-Host "  $m" }
function Ok([string]$m)   { Write-Host "  + $m" -ForegroundColor Green }
function Warn([string]$m) { Write-Host "  ! $m" -ForegroundColor Yellow }
function Step([string]$m) { Write-Host ""; Write-Host "== $m" -ForegroundColor Cyan }
function Die([string]$m, [string]$hint = "") {
    Write-Host ""; Write-Host "  x $m" -ForegroundColor Red
    if ($hint) { Write-Host "    $hint" }
    Write-Host "    Run the same command again once that is fixed; finished steps are skipped."
    throw "Corral Light install stopped: $m"
}

function Read-Wsl {
    # Run wsl.exe NON-interactively; return @(exitcode, text). Continue, not
    # Stop: 5.1 turns redirected native stderr into a terminating error.
    param([string[]]$WslArgs)
    $ErrorActionPreference = "Continue"
    $out = & $Wsl @WslArgs 2>&1 | Out-String
    return @($LASTEXITCODE, ($out -replace "`0", "").Trim())
}

function Write-LfFile([string]$Path, [string]$Text) {
    # LF endings, UTF-8 without BOM: sh reads it as written.
    $dir = Split-Path $Path -Parent
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    [IO.File]::WriteAllText($Path, ($Text -replace "`r`n", "`n"), (New-Object Text.UTF8Encoding $false))
}

function Save-DistroScript([string]$Name, [string]$Text) {
    # Write a script for the distro and return its Linux path. The caller runs
    # it at the top level: & $Wsl -d $Distro --exec sh $path
    $f = Join-Path $AppDir "$Name.sh"
    Write-LfFile $f $Text
    $r = Read-Wsl @("-d", $Distro, "--exec", "wslpath", "-a", $f)
    if ($r[0] -ne 0 -or -not $r[1].StartsWith("/")) { Die "could not translate $f into a Linux path: $($r[1])" }
    return $r[1]
}

function New-Shortcut([string]$Path, [string]$Script, [string]$Description) {
    $ps = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    $l = (New-Object -ComObject WScript.Shell).CreateShortcut($Path)
    $l.TargetPath = $ps
    $l.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Script`""
    $l.WindowStyle = 7   # minimized: the hidden window may flash for a moment
    $l.Description = $Description
    $l.WorkingDirectory = $AppDir
    $l.Save()
}

function Get-KeepAlive {
    @(Get-CimInstance Win32_Process -Filter "Name = 'wsl.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains($KeepMarker) })
}

# -- helper scripts the shortcuts run ------------------------------------------
# keepalive.ps1: one hidden wsl.exe running sleep, findable again by the
# marker in its command line, so a second start is a no-op.
$KeepPs1 = @'
param([string]$Distro = "__DISTRO__")
$env:WSL_UTF8 = "1"
$wsl = Join-Path $env:SystemRoot "System32\wsl.exe"
$running = @(Get-CimInstance Win32_Process -Filter "Name = 'wsl.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains("__MARKER__") })
if ($running.Count -eq 0) {
    Start-Process -FilePath $wsl -WindowStyle Hidden `
        -ArgumentList @("-d", $Distro, "--exec", "/usr/bin/env", "__MARKER__", "sleep", "infinity")
}
'@

# open.ps1: hold the distro open, wait for the hub, open the wall paired
# (corral-light launch hands the URL to the Windows browser).
$OpenPs1 = @'
param([string]$Distro = "__DISTRO__")
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
& (Join-Path $here "keepalive.ps1") -Distro $Distro
$wsl = Join-Path $env:SystemRoot "System32\wsl.exe"
& $wsl -d $Distro --exec bash -lc 'for i in $(seq 1 45); do $HOME/.local/bin/corral-light launch && exit 0; sleep 1; done; exit 1'
'@

# -- input checks: these values reach a shell inside the distro ---------------
if ($Lanes -and $Lanes -notmatch '^[a-z]+(,[a-z]+)*$') { Die "-Lanes takes a comma list like claude,codex,grok,gemini" }
if ($Ref -notmatch '^[A-Za-z0-9._/-]+$') { Die "-Ref must be a branch, tag or commit name" }
if ($Distro -notmatch '^[A-Za-z0-9._-]+$') { Die "-Distro must be a WSL distro name like Ubuntu" }
if ($Port -lt 1024 -or $Port -gt 65535) { Die "-Port must be 1024-65535" }

if ($Uninstall) {
    Step "Removing Corral Light"
    $r = Read-Wsl @("-d", $Distro, "--exec", "test", "-x", "/usr/bin/bash")
    if ($r[0] -eq 0) {
        & $Wsl -d $Distro --exec bash -lc 'f=$HOME/tools/corral-light/install.sh; if [ -f $f ]; then bash $f --uninstall; else echo no Corral Light checkout here; fi'
    } else { Say "$Distro is not reachable - nothing to run there" }
    Get-KeepAlive | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    foreach ($p in @($KeepLnk, $OpenLnk, $AppDir)) {
        if (Test-Path $p) { Remove-Item -Recurse -Force $p; Ok "removed $p" }
    }
    Say "WSL and the $Distro distro were left in place."
    return
}

Write-Host "Corral Light for Windows (WSL2)   distro: $Distro   ref: $Ref"

# -- 1. Windows and WSL --------------------------------------------------------
Step "Checking Windows"
$build = [Environment]::OSVersion.Version.Build
if ($build -lt 19041) { Die "Windows build $build is too old for WSL2." "Windows 10 version 2004 (build 19041) or Windows 11 is needed." }
Ok "Windows build $build"
if (-not (Test-Path $Wsl)) { Die "wsl.exe is missing from System32." }

$st = Read-Wsl @("--status")
if ($st[0] -ne 0 -and $st[1] -notmatch "Default Version") {
    Step "Installing WSL (Windows asks for permission once)"
    $proc = Start-Process -FilePath $Wsl -ArgumentList @("--install", "--no-distribution") -Verb RunAs -Wait -PassThru
    if ($proc.ExitCode -ne 0) {
        # Older inbox wsl.exe has no --no-distribution; plain --install adds Ubuntu.
        $proc = Start-Process -FilePath $Wsl -ArgumentList @("--install") -Verb RunAs -Wait -PassThru
        if ($proc.ExitCode -ne 0) { Die "wsl --install failed (exit $($proc.ExitCode))." "Check that virtualization is on in the BIOS/UEFI settings." }
    }
    Ok "WSL installed"
    Write-Host ""
    Write-Host "  Restart Windows now, then run the same command again to finish." -ForegroundColor Yellow
    return
}
Ok "WSL is installed"
[void](Read-Wsl @("--set-default-version", "2"))

# -- 2. the distro -------------------------------------------------------------
Step "Linux distro: $Distro"
$ls = Read-Wsl @("--list", "--quiet")
$have = @()
if ($ls[0] -eq 0) { $have = @($ls[1] -split "\r?\n" | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }
if ($have -notcontains $Distro) {
    Say "Installing $Distro (a few minutes). When it asks, create a Linux user name and"
    Say "password (the password is for 'sudo' inside Linux). If you land at a Linux"
    Say "prompt afterwards, type  exit  and this script carries on."
    & $Wsl --install -d $Distro
    if ($LASTEXITCODE -ne 0) { Die "wsl --install -d $Distro failed." "See 'wsl --list --online' for names, then pass -Distro <name>." }
    $ls = Read-Wsl @("--list", "--quiet")
    $have = @($ls[1] -split "\r?\n" | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    if ($have -notcontains $Distro) { Die "$Distro did not register." "Open '$Distro' from the Start menu once to finish its setup, then run this again." }
    Ok "$Distro installed"
} else { Ok "$Distro already installed" }

$ver = Read-Wsl @("--list", "--verbose")
$row = @($ver[1] -split "\r?\n" | Where-Object { $_ -match "^\s*\*?\s*$([regex]::Escape($Distro))\s" }) | Select-Object -First 1
if ($row -and (($row.Trim() -split "\s+")[-1] -eq "1")) {
    Say "converting $Distro to WSL2 (a few minutes)"
    & $Wsl --set-version $Distro 2
    if ($LASTEXITCODE -ne 0) { Die "could not convert $Distro to WSL2." }
}
Ok "$Distro runs on WSL2"

# A distro whose first-run setup was skipped starts as root: create the user.
$uid = Read-Wsl @("-d", $Distro, "--exec", "id", "-u")
if ($uid[0] -eq 0 -and $uid[1] -eq "0") {
    $suggest = ($env:USERNAME.ToLower() -replace '[^a-z0-9_-]', '')
    $name = Read-Host "  $Distro starts as root. Linux user name to create (e.g. $suggest)"
    if ($name -notmatch '^[a-z_][a-z0-9_-]{0,31}$') { Die "'$name' is not a valid Linux user name." }
    $mk = @'
set -e
adduser --gecos '' __NAME__
usermod -aG sudo __NAME__
f=/etc/wsl.conf; touch "$f"
if grep -Eq '^\[user\]' "$f"; then
  sed -i '/^\[user\]/,/^\[/{/^default[[:space:]]*=/d}' "$f"
  sed -i '/^\[user\]/a default=__NAME__' "$f"
else
  printf '\n[user]\ndefault=__NAME__\n' >> "$f"
fi
'@
    $lin = Save-DistroScript "make-user" ($mk -replace "__NAME__", $name)
    & $Wsl -d $Distro -u root --exec sh $lin
    if ($LASTEXITCODE -ne 0) { Die "creating the user $name failed." }
    [void](Read-Wsl @("--terminate", $Distro))
    $uid = Read-Wsl @("-d", $Distro, "--exec", "id", "-u")
}
if ($uid[0] -ne 0 -or $uid[1] -eq "0") { Die "$Distro does not start as a normal user ($($uid[1]))." "Open '$Distro' from the Start menu once, create your user, then run this again." }
Ok "$Distro starts as your Linux user"

# -- 3. systemd ----------------------------------------------------------------
Step "systemd (runs the hub as a service)"
$sysd = @'
set -e
f=/etc/wsl.conf
touch "$f"
if grep -Eq '^[[:space:]]*systemd[[:space:]]*=[[:space:]]*true' "$f"; then exit 0; fi
if grep -Eq '^[[:space:]]*systemd[[:space:]]*=' "$f"; then
  sed -i -E 's/^[[:space:]]*systemd[[:space:]]*=.*/systemd=true/' "$f"
elif grep -Eq '^\[boot\]' "$f"; then
  sed -i '/^\[boot\]/a systemd=true' "$f"
else
  printf '\n[boot]\nsystemd=true\n' >> "$f"
fi
'@
$pid1 = Read-Wsl @("-d", $Distro, "--exec", "cat", "/proc/1/comm")
if ($pid1[1] -ne "systemd") {
    $lin = Save-DistroScript "systemd" $sysd
    & $Wsl -d $Distro -u root --exec sh $lin
    if ($LASTEXITCODE -ne 0) { Die "could not edit /etc/wsl.conf in $Distro." }
    Get-KeepAlive | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    [void](Read-Wsl @("--terminate", $Distro))
    Start-Sleep -Seconds 3
    $pid1 = Read-Wsl @("-d", $Distro, "--exec", "cat", "/proc/1/comm")
    if ($pid1[1] -ne "systemd") { Die "systemd did not start in $Distro (PID 1 is '$($pid1[1])')." "Run 'wsl --update' (WSL 0.67.6 or newer is needed), then this again." }
    Ok "systemd switched on"
} else { Ok "systemd already on" }

# -- 4. keep-alive -------------------------------------------------------------
Step "Keeping $Distro running while you are signed in"
$KeepFile = Join-Path $AppDir "keepalive.ps1"
$OpenFile = Join-Path $AppDir "open.ps1"
Write-LfFile $KeepFile (($KeepPs1 -replace "__DISTRO__", $Distro) -replace "__MARKER__", $KeepMarker)
Write-LfFile $OpenFile ($OpenPs1 -replace "__DISTRO__", $Distro)
New-Shortcut $KeepLnk $KeepFile "Keeps the WSL distro that runs Corral Light awake"
# Through powershell.exe -ExecutionPolicy Bypass: the default policy refuses
# to run a .ps1 from disk (the shortcuts call it the same way).
& (Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe") -NoProfile -ExecutionPolicy Bypass -File $KeepFile -Distro $Distro
Start-Sleep -Seconds 2
if ((Get-KeepAlive).Count -gt 0) { Ok "keep-alive running (the Startup folder starts it at each sign-in)" }
else { Warn "keep-alive did not start; the hub stops a few seconds after the last WSL window closes" }

# -- 5. the Linux installer ----------------------------------------------------
Step "Running the Linux installer inside $Distro"
$flags = @("--port", "$Port")
if ($Lanes) { $flags += @("--lanes", $Lanes) }
if ($Yes) { $flags += "--yes" }
if ($SkipLogins) { $flags += "--skip-logins" }
$run = @"
set -e
export CORRAL_LIGHT_REF='$Ref'
cd "`$HOME"
if ! command -v curl >/dev/null 2>&1; then echo 'curl is missing; installing it (asks for your Linux password)'; sudo apt-get install -y curl; fi
curl -fsSL 'https://raw.githubusercontent.com/$Repo/$Ref/install.sh' -o "`$HOME/.corral-install.sh"
exec bash "`$HOME/.corral-install.sh" $($flags -join ' ')
"@
$lin = Save-DistroScript "run-install" $run
& $Wsl -d $Distro --exec sh $lin
$rc = $LASTEXITCODE
if ($rc -ne 0) { Die "the Linux installer stopped (exit $rc)." "The lines above say why; its log is ~/.local/share/corral-light/install.log inside $Distro." }

# -- 6. can Windows reach it? --------------------------------------------------
Step "Checking Windows can reach the hub"
$reached = $false
foreach ($i in 1..20) {
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 "http://127.0.0.1:$Port/health"
        if ($resp.StatusCode -eq 200) { $reached = $true; break }
    } catch { $null = $_ }   # not answering yet: retry
    Start-Sleep -Seconds 1
}
if ($reached) { Ok "http://127.0.0.1:$Port/ answers from Windows" }
else {
    Warn "Windows cannot reach http://127.0.0.1:$Port/ although the hub runs inside $Distro."
    Say  "WSL's localhost forwarding is off or blocked. Fix: put these two lines in"
    Say  "%UserProfile%\.wslconfig"
    Say  "  [wsl2]"
    Say  "  networkingMode=mirrored"
    Say  "then run 'wsl --shutdown' and this script again."
}

# -- 7. Start menu -------------------------------------------------------------
New-Shortcut $OpenLnk $OpenFile "Open Corral Light in your browser, already paired"
Ok "Start menu: Corral Light"

Write-Host ""
if ($reached) { Write-Host "Ready. Open Corral Light from the Start menu any time." -ForegroundColor Green }
else { Write-Host "Installed, but not yet reachable from Windows - see above." -ForegroundColor Yellow }
Say "Linux shell:  wsl -d $Distro      Health: wsl -d $Distro -- ~/.local/bin/corral-light doctor"
Say "Update:       run the same command again.   Remove: add -Uninstall"
