# Setting up the new box

For the ThinkCentre M720q arriving **2026-09-10**. Budget ~45 minutes, most of
it waiting on downloads.

The short version: `git clone` gets you the code and **none** of the data. The
archive, the secrets and the browser profile are all gitignored, and the
browser profile in particular represents months of accumulated DataDome trust
that cannot be re-earned on demand. `deploy/migrate.ps1` moves them.

---

## Before you unbox: export from the laptop

```powershell
cd C:\algo_sports_betting
.\deploy\migrate.ps1 -Export -To E:\        # a USB drive with 1GB+ free
```

~370 MB. It checkpoints the SQLite WAL first — copying `board.db` while a WAL
is outstanding silently leaves the newest writes behind, which is precisely the
data worth copying.

> **The bundle is plaintext secrets**: API keys, the ntfy HMAC signing secret,
> a Kalshi private key, and a browser profile that is logged into your
> PrizePicks account. Anyone holding that drive holds the account. Wipe it once
> step 7 passes.

---

## On the new box

### 1. Windows

Set the timezone to **US Central** — the 5PM scan, the slate cutoff and every
scheduled task assume it.

Then **Settings → System → Power → Screen and sleep → *When plugged in, put my
device to sleep after: Never***. A sleeping box misses the 17:00 scrape, and
`daily.py` will happily run tomorrow against a stale board.

Confirm it says **Windows 11 Pro** under Settings → System → About. Home cannot
host Remote Desktop, which is how you reach a headless box in a closet. If it
says Home, upgrade before going further.

### 2. Software

```powershell
winget install Git.Git
winget install Python.Python.3.12
winget install Google.Chrome
```

**Chrome is not optional.** The scraper launches Playwright with
`channel="chrome"` — real Chrome, not the bundled Chromium — because DataDome
fails the bundled one.

### 3. Code

```powershell
cd C:\
git clone https://github.com/MattSeminaro1/algo_sports_betting.git
cd algo_sports_betting
```

Keep the path as `C:\algo_sports_betting`. Nothing hardcodes it, but every
scheduled task is registered with an absolute path and the docs assume it.

### 4. Python

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.lock.txt
.\.venv\Scripts\python -m playwright install chromium
```

**Use the lock file, not `requirements.txt`.** The whole risk of moving
machines is whether DataDome still trusts you, and Playwright's version is part
of the browser fingerprint it judges. `requirements.txt` carries `>=` ranges
and would resolve to whatever shipped since — changing the one variable you
were trying to hold constant. The lock pins the exact versions that have been
passing the bot check since August.

That last line is easy to miss: `pip install playwright` installs the library,
not the browsers, and the failure shows up much later as a missing-executable
error that says nothing about this step.

### 5. Restore the data

```powershell
.\deploy\migrate.ps1 -Import -To E:\
```

Refuses to overwrite an existing non-empty `board.db`, so running it twice
cannot eat the archive.

### 6. Sign in once, by hand

```powershell
.\.venv\Scripts\python -m batch_pickem.scrape --league MLB
```

A Chrome window opens using the restored profile. **Watch it.**

- Board loads, rows print → the DataDome trust survived the move. Done.
- A login page or a captcha → the profile did not carry over. Sign in manually
  in that window, leave it a minute, close it, and re-run. Trust rebuilds over
  a few days; the scrape may be flaky until then.

This is also the answer to "do you need my PrizePicks login": **no.** There is
no password field anywhere in this project. The profile *is* the credential —
`prizepicks.py` issues API calls from inside a page that browser already
trusts, and the cookies ride along. Never put the password in a config file.

### 7. Verify

```powershell
.\.venv\Scripts\python -m run.doctor
```

Expect `All checks passed` except scheduled tasks, which the
next step fixes. Anything marked **FAIL** must be fixed before continuing —
each one prints its own fix line.

### 8. Register the jobs

```powershell
.\install_tasks.ps1          # elevated PowerShell
```

It verifies against Task Scheduler afterwards rather than trusting its own
output — six tasks once printed "registered" without existing.

Expect every task in `install_tasks.ps1` to verify. Then start the always-on services without logging out:

```powershell
Start-ScheduledTask -TaskName 'algo - agent daemon'
```

The Elixir app (phx/board_live: the UI plus the extension's capture relay
on 8788) is a Windows service, installed separately:

```powershell
.\deploy\board_live_service.ps1   # elevated
.\deploy\register_deploy_task.ps1 # elevated, once: lets agents redeploy it
```

After the second, later builds ship without an admin shell: `run.pulse`
deploys committed, tested `phx/board_live` code on its own, and
`.\.venv\Scripts\python -m run.deploy` does it on demand.

### 9. Prove the pipeline end to end

```powershell
.\.venv\Scripts\python -m run.sync_games --days 2
.\.venv\Scripts\python -m run.settle_outcomes --days 1
.\.venv\Scripts\python -m run.measure
```

`measure` should print ~31,500 graded legs and standard tier near 49.7%. If it
prints an empty archive, the import did not land — re-check step 5.

---

## Retire the laptop

Only after step 9 passes:

1. Disable the laptop's tasks so two machines are not scraping one account:
   ```powershell
   Get-ScheduledTask -TaskName 'algo - *' | Disable-ScheduledTask
   Disable-ScheduledTask -TaskName 'PrizePicks Daily 5PM CT'
   ```
2. Wipe the USB bundle.
3. Leave the laptop's `data/` alone for a fortnight as a backup.

**Do not run both machines against the account at once.** Two headed Chrome
sessions hitting DataDome from one residential IP is exactly the pattern it
looks for.

---

## Then set up backup

The archive is the one asset here money cannot recreate — a quote not recorded
on Tuesday cannot be bought back on Wednesday. At ~250 GB/year compacted,
Backblaze B2 runs about **$1.50/month**.

```powershell
winget install restic.restic
restic -r b2:your-bucket:algo init
restic -r b2:your-bucket:algo backup C:\algo_sports_betting\data --exclude mlb_cache
```

Exclude `mlb_cache` — 80 MB of API responses that regenerate on first run.

---

## The daily rhythm, once it is running

| time | job | notes |
|---|---|---|
| 03:00 | compact events | gzips finished partitions, 14.5x measured |
| 08:00 | coverage audit | studies mappings, commits its own changes |
| 09:00 | account batch | balances, entries, ledger. **Disabled since 2026-10-14** (DataDome block) |
| 10:00 | **sync games** | schedule → games. Nothing links before this |
| 10:20 | **settle outcomes** | box scores → what actually happened |
| 17:00 | daily scan | board (ParlayAPI while `board_source` is `parlayapi`, else the scrape) + match + report |
| 17:10 | **snapshot lines** | book consensus. **MUST be pre-game** |
| 18:30 | watchdog | alerts when any of the above goes quiet |

These are the load-bearing few, not the full set: `install_tasks.ps1` registers
twenty-four (`run/doctor.py`'s `EXPECTED_TASKS`), all listed in
[`docs/USER_GUIDE.md`](../docs/USER_GUIDE.md). The ordering is not stylistic —
see [`docs/PIPELINE.md`](../docs/PIPELINE.md).

The one that fails silently is **snapshot lines**: `linestore` refuses a quote
taken after first pitch, so if that job ever drifts past the games it stores
nothing while exiting 0 every night. `run.watchdog`'s `check_closing_lines`
exists solely to notice.

---

## If something breaks

```powershell
.\.venv\Scripts\python -m run.doctor          # what is wrong
.\.venv\Scripts\python -m run.watchdog --dry-run   # what has gone quiet
.\.venv\Scripts\python -m pytest -q           # the full suite: 3,573 tests on 2026-11-01
```
