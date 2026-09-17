# Build phx/board_live as a release and run it as a Windows SERVICE.
#
#   .\deploy\board_live_service.ps1            # build, (re)install, start
#   .\deploy\board_live_service.ps1 -SkipBuild # reinstall the existing build
#   .\deploy\board_live_service.ps1 -Remove    # stop and unregister
#
# MUST RUN ELEVATED. Registering a Windows service needs admin; nothing else
# here does.
#
# WHY A SERVICE AND NOT A SCHEDULED TASK.
# On 2026-09-15 the box rebooted at 09:31 and nobody logged in until 19:14, and
# the live feed was simply gone for those ten hours -- nothing started it,
# because docs/live_ui.md said to run `mix phx.server` by hand. The first fix
# was a scheduled task at boot. This is the better one: erlsrv is Erlang's OWN
# Windows service wrapper (it ships in erts), so the BEAM is supervised by the
# Service Control Manager the way it would be by systemd on Linux -- boot
# start, and SCM's recovery policy rather than Task Scheduler's three strikes.
#
# OTP's supervision tree covers everything INSIDE the VM: ParlaySocket dropping
# its socket, Archive crashing on a bad write, the Matcher dying -- all
# restarted by BoardLive.Supervisor without anyone noticing. What no runtime
# can do is restart itself once the OS has killed it. That layer is this file.
#
# ENV VARS ARE PASSED EXPLICITLY, WHICH IS THE WHOLE TRICK.
# PARLAY_API_KEY lives in the USER environment (set once, by hand). A Windows
# service does NOT get the user's profile environment -- it gets the system
# block. So a service installed the obvious way starts perfectly, serves the
# dashboard, listens on both ports, and never connects to ParlayAPI, because
# ParlaySocket reads System.get_env("PARLAY_API_KEY") and finds nothing. Every
# check would be green while the feed was dead -- the exact failure shape this
# whole exercise exists to stop. So the values are read HERE, at install time,
# and baked into the service definition with erlsrv -env.
#
# That puts the two secrets in the service's registry entry under HKLM, which
# is readable by administrators and SYSTEM. On a single-admin box that is
# comparable to where they already live (HKCU, readable by this user), but it
# is a real difference and worth knowing rather than discovering.

param([switch]$Remove, [switch]$SkipBuild)

$ErrorActionPreference = "Stop"

$Root       = Split-Path -Parent $PSScriptRoot
$AppDir     = Join-Path $Root "phx\board_live"
$RelDir     = Join-Path $AppDir "_build\prod\rel\board_live"
$LaunCher   = Join-Path $RelDir "bin\board_live.bat"
$Mix        = "C:\tools\elixir\bin\mix.bat"
# RELEASE_NAME_RELEASE_NAME, the name bin\board_live.bat's own install command
# hands to erlsrv. Restated here because we have to stop/set/start it, and
# guessing it wrong fails in the confusing direction: a second service.
$ServiceName = "board_live_board_live"

if (-not ([Security.Principal.WindowsPrincipal] `
          [Security.Principal.WindowsIdentity]::GetCurrent()
         ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  throw "must run elevated -- registering a Windows service needs admin"
}

# NEVER call a native exe as `& $exe args 2>&1` under ErrorActionPreference
# Stop. Windows PowerShell 5.1 wraps each stderr line in a NativeCommandError
# and turns it into a TERMINATING error, whatever the exit code. That is not
# hypothetical: the first real run of this script died on `erlsrv stop` for a
# service that did not exist yet -- which is the normal state on a FIRST
# INSTALL, so the installer worked only on machines where it had already
# succeeded once.
#
# Exit code is the only thing worth judging, so this reads that and lets the
# caller say whether a non-zero one is fatal.
function Invoke-Erlsrv {
  param([Parameter(Mandatory)][string[]]$Arguments, [switch]$Tolerate)

  $prev = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    $out = (& $script:erlsrv @Arguments 2>&1 | Out-String).Trim()
    $code = $LASTEXITCODE
  } finally {
    $ErrorActionPreference = $prev
  }
  if (-not $Tolerate -and $code -ne 0) {
    throw "erlsrv $($Arguments -join ' ') failed (exit $code): $out"
  }
  return $out
}

# THE ERLSRV NAME IS NOT THE WINDOWS SERVICE NAME, and assuming otherwise is
# why the first install half-completed.
#
# `erlsrv add board_live_board_live` registers a Windows service whose NAME is
# generated (board_live_board01dd459522141cd0 here) and whose DISPLAY name is
# the erlsrv name. So erlsrv commands take "board_live_board_live", while
# Set-Service and sc.exe need the generated one -- and passing the erlsrv name
# to Set-Service fails with "The specified service does not exist as an
# installed service" while the service is sitting right there.
#
# Resolved by DisplayName rather than guessed, because the generated name
# embeds a machine-specific suffix and will differ on any other box.
function Get-WindowsServiceName {
  $svc = Get-Service -ErrorAction SilentlyContinue |
         Where-Object { $_.DisplayName -eq $ServiceName } |
         Select-Object -First 1
  if (-not $svc) {
    throw ("no Windows service with display name '$ServiceName' -- erlsrv add " +
           "did not register one. Check: erlsrv list")
  }
  return $svc.Name
}

function Get-Erlsrv {
  # Prefer the erts INSIDE the release: it is the one the service will run, and
  # a mismatched erlsrv against a different ERTS is a class of problem nobody
  # should have to debug at 3am.
  $bundled = Get-ChildItem -Path $RelDir -Filter "erlsrv.exe" -Recurse `
             -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($bundled) { return $bundled.FullName }
  $found = Get-ChildItem -Path "C:\Program Files\Erlang OTP" -Filter "erlsrv.exe" `
           -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($found) { return $found.FullName }
  throw "erlsrv.exe not found -- is Erlang/OTP installed?"
}

if ($Remove) {
  $script:erlsrv = Get-Erlsrv
  Invoke-Erlsrv -Arguments @("stop", $ServiceName) -Tolerate | Out-Null
  Invoke-Erlsrv -Arguments @("remove", $ServiceName) | Out-Null
  "removed $ServiceName"
  return
}

# ---------------------------------------------------------------- secrets
# Read BEFORE building, so a missing one fails in two seconds rather than
# after a four-minute release build.
$secrets = @{}
foreach ($name in @("PARLAY_API_KEY", "SECRET_KEY_BASE")) {
  $v = [Environment]::GetEnvironmentVariable($name, "User")
  if (-not $v) { $v = [Environment]::GetEnvironmentVariable($name, "Machine") }
  if (-not $v) {
    throw ("$name is not set in the User or Machine environment. The service " +
           "cannot inherit it from a logged-in session, so it must exist here " +
           "before install. Generate one with: mix phx.gen.secret")
  }
  $secrets[$name] = $v
}

$script:erlsrv = Get-Erlsrv

# ---------------------------------------------------------- stop BEFORE build
# ORDER MATTERS, and getting it wrong half-bricks the release. A running BEAM
# holds erts-*/bin/*.dll and beam.smp.exe OPEN on Windows, so
# `mix release --overwrite` cannot delete them: the build fails, or worse,
# partially writes a release that then will not boot. Stopping after the build
# -- which is what this script did first -- is exactly backwards.
# -Tolerate: on a FIRST install there is no service to stop, and that is not
# an error. This exact call is what killed the installer on its first real run.
Invoke-Erlsrv -Arguments @("stop", $ServiceName) -Tolerate | Out-Null
Start-Sleep -Seconds 2

# A HAND-STARTED copy is not the service's to stop, and it holds the same two
# ports AND the same files. Reported rather than killed: something on 8788
# might be a `mix phx.server` someone is actively debugging, and blind
# Stop-Process by port is how you take out the wrong thing on a machine that
# runs several BEAMs.
#
# This also guards something sharper than a port clash. The ParlayAPI key
# allows ONE collector: a second session is refused outright and takes zero
# rows (see prediction/parlay_ws.py, "ONE COLLECTOR PER KEY"). Two copies of
# this app running does not mean double capture, it means capture stops.
$held = @(4000, 8788 | Where-Object {
  Get-NetTCPConnection -LocalPort $_ -State Listen -ErrorAction SilentlyContinue
})
if ($held) {
  throw ("port(s) $($held -join ', ') are still held after stopping the " +
         "service -- something started by hand is using them (a terminal " +
         "running ``mix phx.server``, or a release started with " +
         "bin\board_live.bat start). Close it, then re-run this script. " +
         "Do not leave both running: the ParlayAPI key permits one collector " +
         "and a second session is refused entirely.")
}

# ---------------------------------------------------------------- build
if (-not $SkipBuild) {
  Push-Location $AppDir
  try {
    $env:MIX_ENV = "prod"
    # assets.deploy runs `compile` first (see mix.exs) so LiveView's colocated
    # CSS exists before tailwind tries to import it.
    & $Mix "assets.deploy"
    if ($LASTEXITCODE -ne 0) { throw "mix assets.deploy failed" }
    & $Mix "release" "--overwrite"
    if ($LASTEXITCODE -ne 0) { throw "mix release failed" }
  } finally { Pop-Location }
}

if (-not (Test-Path $LaunCher)) { throw "no release at $LaunCher -- build first" }

# ---------------------------------------------------------------- install
# RELEASE_TMP OUTSIDE _build, and this is a time bomb if you skip it.
#
# sys.config carries RUNTIME_CONFIG=true, so board_live.bat copies it to
# <RELEASE_TMP>\board_live-<vsn>-<time>-<random>.runtime.config and bakes THAT
# EXACT PATH into the service's -args -config. RELEASE_TMP defaults to
# <release>\tmp, which `mix release --overwrite` deletes -- the directory is
# absent right now, which is how this was found.
#
# This script reinstalls after every build, so it self-heals. But anyone who
# runs a bare `mix release --overwrite` by hand orphans the baked path, and the
# service then fails to boot FOREVER, in a restart loop, for a reason nothing
# on screen explains. Putting the file outside _build removes the trap instead
# of documenting it.
$env:RELEASE_TMP = "C:\ProgramData\board_live\tmp"
New-Item -ItemType Directory -Force -Path $env:RELEASE_TMP | Out-Null

# The launcher's own `install` builds the -args/-boot string, which is long,
# version-specific, and not worth reproducing here. It registers the service
# with the RELEASE_* env only; ours are added immediately after.
$prev = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
  $installOut = (& $LaunCher install 2>&1 | Out-String).Trim()
  $installCode = $LASTEXITCODE
} finally { $ErrorActionPreference = $prev }
if ($installCode -ne 0) {
  throw "board_live.bat install failed (exit $installCode): $installOut"
}

# PHX_SERVER is not optional: a release does NOT start the endpoint without it
# (see the note at the top of config/runtime.exs). Without it the service runs,
# the archive fills, and nothing ever answers on 4000 or 8788.
$envArgs = @(
  "PHX_SERVER=true"
  "PORT=4000"
  "PHX_HOST=mattspc.tail16be59.ts.net"
  # Explicit, because :repo_root is otherwise resolved AT COMPILE TIME and
  # baked into the .beam -- correct only for as long as the build directory
  # and the run directory agree.
  "REPO_ROOT=$Root"
  "PARLAY_API_KEY=$($secrets['PARLAY_API_KEY'])"
  "SECRET_KEY_BASE=$($secrets['SECRET_KEY_BASE'])"
)

# Layer 4, and optional. BoardLive.Health pings this every 60s and the external
# service alerts when the pings STOP -- which is the only signal in this repo
# that survives the machine losing power, since every other check runs on the
# box it is checking. Passed through only when set, so the app can tell the
# difference between "healthy" and "nobody armed this" rather than silently
# looking covered.
# Optional too: tailnet logins allowed to queue agent-daemon instructions from
# the Control tab (BoardLiveWeb.TailscaleIdentity). Unset = the form is
# read-only for everyone, which is the safe failure.
$opsLogins = [Environment]::GetEnvironmentVariable("OPS_ALLOWED_LOGINS", "User")
if (-not $opsLogins) { $opsLogins = [Environment]::GetEnvironmentVariable("OPS_ALLOWED_LOGINS", "Machine") }
if ($opsLogins) { $envArgs += "OPS_ALLOWED_LOGINS=$opsLogins" }

$deadman = [Environment]::GetEnvironmentVariable("DEADMAN_URL", "User")
if (-not $deadman) { $deadman = [Environment]::GetEnvironmentVariable("DEADMAN_URL", "Machine") }
if ($deadman) {
  $envArgs += "DEADMAN_URL=$deadman"
  "dead man's switch: armed"
} else {
  "dead man's switch: NOT configured (set DEADMAN_URL in the User environment)"
}
$setArgs = @("set", $ServiceName)
# -env MERGES per variable rather than replacing the list (which is why the
# documented way to REMOVE one is `-env VAR` with no `=`). So the RELEASE_ROOT
# / RELEASE_COOKIE / RELEASE_SYS_CONFIG entries that `install` just wrote
# survive this call, and omitting -args leaves the boot string untouched.
foreach ($e in $envArgs) { $setArgs += @("-env", $e) }
# restart, not restart_always: restart_always fights you when you deliberately
# stop the service, which turns every maintenance window into a wrestling match.
$setArgs += @("-onfail", "restart")
# WHERE THE OUTPUT GOES. Without -debugtype, erlsrv captures nothing and the
# BEAM's own pre-logger output -- boot failures, a bad -config, the crash dump
# banner -- is written to a console that does not exist and is simply lost.
# Tonight's HTTP 530 was diagnosed entirely from console output; as a service,
# that diagnosis would have been impossible. `reuse` keeps one log file rather
# than a new one per start. Application-level Logger output is handled
# separately, by the file handler in config/prod.exs.
$setArgs += @("-debugtype", "reuse")
$setArgs += @("-workdir", "C:\ProgramData\board_live")
Invoke-Erlsrv -Arguments $setArgs | Out-Null

# erlsrv registers manual-start; boot start is the entire point of this file.
# DELAYED-auto, not plain Automatic: plain auto starts before the network
# stack has settled, and ParlaySocket dials out during init. The reconnect
# backoff would cover it, but a guaranteed-failed first connect on every boot
# is a self-inflicted error in the logs and one more thing to discount when
# reading them.
$winName = Get-WindowsServiceName
Set-Service -Name $winName -StartupType Automatic
& sc.exe config $winName start= delayed-auto | Out-Null

# SCM's own recovery, on top of erlsrv's -onfail. Belt and braces, and they
# cover different things: -onfail is erlsrv noticing the VM exited, this is
# Windows noticing the SERVICE died (including erlsrv itself). reset=0 means
# the failure count never decays, so a process that dies every few hours still
# gets restarted the tenth time rather than being quietly given up on -- which
# is precisely how a feed goes dark for a day without anyone being told.
& sc.exe failure $winName reset= 0 actions= restart/5000/restart/15000/restart/60000 | Out-Null

Invoke-Erlsrv -Arguments @("start", $ServiceName) | Out-Null

# ---------------------------------------------------------------- verify
# Against the PORTS, not the service state. "Running" means the VM is up, which
# is a weaker claim than "the thing is working" -- a wedged BEAM is Running
# too. This is the same reason run/doctor.py probes ports rather than reading
# task states.
$deadline = (Get-Date).AddSeconds(90)
$up = @{}
while ((Get-Date) -lt $deadline -and $up.Count -lt 2) {
  foreach ($port in 4000, 8788) {
    if ($up.ContainsKey($port)) { continue }
    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
      $up[$port] = $true
    }
  }
  if ($up.Count -lt 2) { Start-Sleep -Seconds 3 }
}

""
if ($up.Count -eq 2) {
  "$ServiceName is running -- 4000 (dashboard) and 8788 (relay) both listening"
  "start type: Automatic, so it comes back at boot with nobody logged in"
} else {
  $missing = @(4000, 8788 | Where-Object { -not $up.ContainsKey($_) })
  # NOT `erlsrv readlog` -- that action does not exist in erts 17.0.6
  # ("action readlog not implemented"), and sending a reader to a dead command
  # while they are already debugging a failed start is its own small cruelty.
  throw ("service started but port(s) $($missing -join ', ') never opened." +
         "`n  erlsrv output : C:\ProgramData\board_live  (-debugtype reuse)" +
         "`n  app log       : data\logs\board_live.log" +
         "`n  service state : Get-Service $winName")
}
