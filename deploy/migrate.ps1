<#
.SYNOPSIS
  Move this install's un-committed state to a new machine.

.DESCRIPTION
  Everything that matters here is gitignored, because it is either a secret or
  irreplaceable:

    config.local.json   API keys, ntfy topics, the HMAC command secret
    *.pem               the Kalshi private key config.local.json points at
    data/board.db       the archive: 31k graded legs, identity, closing lines
    data/events/        the append-only tick log
    data/raw/           raw board payloads -- backfill re-reads these, and a
                        better parser makes them MORE valuable over time
    .browser_profile/   months of accumulated DataDome trust

  A `git clone` on the new box gets you the code and none of that.

  Uses robocopy rather than Compress-Archive: 1,300+ files including a Chrome
  profile, and robocopy is resumable, preserves timestamps, and does not choke
  on locked files the way a zip does.

.EXAMPLE
  # On the LAPTOP, with a USB drive at E:
  .\deploy\migrate.ps1 -Export -To E:\

  # On the NEW BOX, after cloning the repo
  .\deploy\migrate.ps1 -Import -From E:\
#>
[CmdletBinding(DefaultParameterSetName = 'Export')]
param(
    [Parameter(ParameterSetName = 'Export', Mandatory = $true)][switch]$Export,
    [Parameter(ParameterSetName = 'Import', Mandatory = $true)][switch]$Import,
    [Parameter(ParameterSetName = 'Export', Mandatory = $true)]
    [Parameter(ParameterSetName = 'Import', Mandatory = $true)]
    [string]$To,
    [switch]$WhatIfOnly
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Bundle = 'algo_migration'

# Ordered by how badly it hurts to lose. mlb_cache is deliberately absent: 80MB
# of API responses that regenerate on first run, and copying it just makes the
# migration slower for nothing.
$Items = @(
    @{ Path = 'config.local.json'; Kind = 'file'; Why = 'API keys, ntfy topics, HMAC secret' }
    @{ Path = 'data\board.db';     Kind = 'file'; Why = 'THE ARCHIVE -- graded legs, identity, closing lines' }
    @{ Path = 'data\events';       Kind = 'dir';  Why = 'append-only tick log' }
    @{ Path = 'data\raw';          Kind = 'dir';  Why = 'raw board payloads -- backfill re-reads these' }
    @{ Path = 'data\reports';      Kind = 'dir';  Why = 'daily reports' }
    @{ Path = 'data\logs';         Kind = 'dir';  Why = 'run history the watchdog reads' }
    @{ Path = 'data\bet_log.jsonl'; Kind = 'file'; Why = 'placed bets and results' }
    @{ Path = '.browser_profile';  Kind = 'dir';  Why = 'DataDome trust -- months to rebuild' }
)

function Write-Head($t) { ""; "=== $t ==="; }

function Invoke-Robo($src, $dst) {
    if ($WhatIfOnly) { "    [dry-run] $src -> $dst"; return }
    # /MIR mirrors, /NFL /NDL /NJH /NJS quieten it, /R:2 /W:2 so a locked file
    # fails fast instead of retrying a million times.
    robocopy $src $dst /MIR /NFL /NDL /NJH /NJS /NP /R:2 /W:2 | Out-Null
    # robocopy returns a bitmask; 0-7 are success, 8+ are real failures.
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed ($LASTEXITCODE): $src" }
    $global:LASTEXITCODE = 0
}

function Checkpoint-Db {
    # A SQLite WAL holds committed transactions that are not yet in the .db
    # file. Copy board.db without folding the WAL in and you silently arrive on
    # the new machine missing the most recent writes -- which is exactly the
    # data you cared about copying.
    $py = Join-Path $Root '.venv\Scripts\python.exe'
    if (-not (Test-Path $py)) { "  no venv; skipping WAL checkpoint"; return }
    if ($WhatIfOnly) { "  [dry-run] would checkpoint the WAL into board.db"; return }
    Push-Location $Root
    try {
        $r = & $py -c "from shared import db; print(db.checkpoint())" 2>&1
        "  checkpointed: $r"
    } catch {
        "  WARNING: checkpoint failed ($_). Stop every process using board.db and re-run."
    } finally { Pop-Location }
}

function Get-PemPath {
    # config.local.json points at a private key by path. It lives outside the
    # tracked tree and is trivially forgotten -- and the Kalshi client simply
    # fails on the new box with a missing-file error that says nothing about
    # migration.
    $cfg = Join-Path $Root 'config.local.json'
    if (-not (Test-Path $cfg)) { return $null }
    $p = (Get-Content $cfg -Raw | ConvertFrom-Json).kalshi_private_key_path
    if (-not $p) { return $null }
    if ([System.IO.Path]::IsPathRooted($p)) { return $p }
    return (Join-Path $Root $p)
}

if ($Export) {
    Write-Head "Preparing"
    Checkpoint-Db

    $dest = Join-Path $To $Bundle
    Write-Head "Exporting to $dest"
    if (-not $WhatIfOnly) { New-Item -ItemType Directory -Force $dest | Out-Null }

    $total = 0
    foreach ($i in $Items) {
        $src = Join-Path $Root $i.Path
        if (-not (Test-Path $src)) { "  {0,-24} absent, skipped" -f $i.Path; continue }
        $dst = Join-Path $dest $i.Path
        if ($i.Kind -eq 'dir') {
            $sz = (Get-ChildItem $src -Recurse -File -EA SilentlyContinue | Measure-Object Length -Sum).Sum
            Invoke-Robo $src $dst
        } else {
            $sz = (Get-Item $src).Length
            if (-not $WhatIfOnly) {
                New-Item -ItemType Directory -Force (Split-Path $dst) | Out-Null
                Copy-Item $src $dst -Force
            }
        }
        $total += $sz
        "  {0,-24} {1,8:N1} MB   {2}" -f $i.Path, ($sz / 1MB), $i.Why
    }

    $pem = Get-PemPath
    if ($pem -and (Test-Path $pem)) {
        $dst = Join-Path $dest 'secrets'
        if (-not $WhatIfOnly) {
            New-Item -ItemType Directory -Force $dst | Out-Null
            Copy-Item $pem (Join-Path $dst (Split-Path $pem -Leaf)) -Force
        }
        "  {0,-24} {1,8:N1} MB   Kalshi private key (config points at it)" -f 'secrets\*.pem', ((Get-Item $pem).Length / 1MB)
    } elseif ($pem) {
        "  WARNING: config names a private key at '$pem' but it is not there."
    }

    Write-Head "Done"
    "  {0:N0} MB staged at {1}" -f ($total / 1MB), $dest
    ""
    "  This bundle contains PLAINTEXT SECRETS -- API keys, the ntfy HMAC secret,"
    "  a private key, and a logged-in browser profile. Treat the drive"
    "  accordingly, and wipe it once the new box is verified."
    ""
    "  Next: deploy\SETUP.md on the new machine."
}

if ($Import) {
    $src = Join-Path $To $Bundle
    if (-not (Test-Path $src)) { throw "no bundle at $src -- run -Export first" }

    Write-Head "Importing from $src"
    foreach ($i in $Items) {
        $s = Join-Path $src $i.Path
        if (-not (Test-Path $s)) { "  {0,-24} not in bundle, skipped" -f $i.Path; continue }
        $d = Join-Path $Root $i.Path
        # Refuse to clobber an existing archive. On a fresh box this never
        # fires; run it twice by accident on a live one and it would mirror
        # away whatever had accumulated since the export.
        if ((Test-Path $d) -and $i.Path -eq 'data\board.db') {
            $existing = (Get-Item $d).Length
            if ($existing -gt 0) {
                "  {0,-24} ALREADY EXISTS ({1:N1} MB) -- skipped." -f $i.Path, ($existing / 1MB)
                "      Delete it first if you really mean to overwrite the archive."
                continue
            }
        }
        if ($i.Kind -eq 'dir') { Invoke-Robo $s $d }
        else {
            if (-not $WhatIfOnly) {
                New-Item -ItemType Directory -Force (Split-Path $d) | Out-Null
                Copy-Item $s $d -Force
            }
        }
        "  {0,-24} restored" -f $i.Path
    }

    $pemDir = Join-Path $src 'secrets'
    if (Test-Path $pemDir) {
        $pem = Get-PemPath
        if ($pem) {
            if (-not $WhatIfOnly) {
                New-Item -ItemType Directory -Force (Split-Path $pem) | Out-Null
                Get-ChildItem $pemDir -File | ForEach-Object { Copy-Item $_.FullName $pem -Force }
            }
            "  {0,-24} restored to {1}" -f 'secrets\*.pem', $pem
        }
    }

    Write-Head "Next"
    "  1. python -m venv .venv;  .\.venv\Scripts\pip install -r requirements.txt"
    "  2. .\.venv\Scripts\python.exe -m run.doctor        <- verifies everything"
    "  3. .\install_tasks.ps1                             <- registers the jobs"
}
