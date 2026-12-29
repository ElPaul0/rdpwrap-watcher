# RDPWrap Watcher

Portable Python app that keeps RDPWrap supported for the `termsrv.dll` version actually running on the machine. It reads the installed ini first, then Seba's latest ini, then a folder where you can drop an ini found by hand, then open pull requests that mention the version.

Designed to run directly inside your RDPWrap folder on a Windows VM (next to `rdpwrap.ini` and `RDPWInst.exe`).

---

## What it does

After a Windows update, RDPWrap needs an ini section for the fixed file version of `termsrv.dll` (for example `10.0.26100.9818`, not the descriptive FileVersion string). On each run the watcher:

1. Reads that numeric version from `C:\Windows\System32\termsrv.dll`
2. Looks for `[version]` and `[version-SLInit]` in the **installed** ini (`C:\Program Files\RDP Wrapper\rdpwrap.ini`, or the ini next to the `rdpwrap.dll` registered for TermService)
3. If both sections are there, it stops. A different hash from Seba's file is not a reason to replace a working ini
4. Otherwise it downloads Seba's latest ini. If that file contains both sections, it installs it and restarts RDPWrap
5. Otherwise it looks in the `manual update` folder for an `.ini` you dropped there
6. Otherwise it downloads `rdpwrap.ini` from each open pull request that mentions this version, installs it with the same apply/rollback check, and keeps failed PRs for trace
7. If nothing matches, it searches open issues and pull requests on `sebaxakerhtc/rdpwrap.ini` and sends an ntfy message with the links and the PR test results

---

## Requirements

- **Windows** (server VM)
- **Python 3** installed
- **Administrator rights** for `setup` (RDPWInst + scheduled tasks)
- Network access to GitHub and your ntfy server

---

## Installation

### 1. Copy files into the RDPWrap folder

Your RDPWrap folder should look like this:

```
C:\RDPWrap\                     ← example path
├── rdpwrap.ini
├── RDPWInst.exe
├── rdpwrap-watcher.bat
├── requirements.txt
├── config.yaml.example
└── rdpwrap_watcher\
    ├── __init__.py
    ├── __main__.py
    ├── cli.py
    ├── config.py
    ├── ntfy.py
    ├── scheduler.py
    └── watcher.py
```

> **Important**: always run commands **from this folder** (where `rdpwrap.ini` and `RDPWInst.exe` live).

### 2. Install Python dependencies (one time)

Open PowerShell or CMD in the RDPWrap folder:

```powershell
pip install -r requirements.txt
```

Dependencies: `pyyaml`, `requests`.

### 3. Initial setup (as administrator)

Right-click PowerShell → **Run as administrator**, then:

```powershell
cd C:\RDPWrap
.\rdpwrap-watcher.bat setup
```

Setup will:
- create `config.yaml` (if missing)
- generate `run-watcher.bat` (script used by the scheduler)
- install **2 Windows scheduled tasks**:
  - **RDPWrapWatcher-Startup** → 5 min after each boot
  - **RDPWrapWatcher-Daily** → every day at 03:00

### 4. Configure ntfy

After setup, configure your notification topic:

```powershell
.\rdpwrap-watcher.bat config-set ntfy-url https://your-ntfy-server/your-topic
.\rdpwrap-watcher.bat config-set ntfy-user your-username
.\rdpwrap-watcher.bat config-set ntfy-password your-password
```

Credentials are stored locally in `config.yaml` (gitignored). They are not included in the repository.

---

## Commands

All commands go through the `.bat` launcher or Python directly:

```powershell
.\rdpwrap-watcher.bat <command>
# or
python -m rdpwrap_watcher <command>
```

| Command | Description |
|---|---|
| `setup` | Create config + install scheduled tasks |
| `run` | **Immediate** one-shot check. Always sends the unsupported-version ntfy |
| `run --scheduled` | Same check, but does not repeat that ntfy for a version already reported |
| `run --no-notify` | Same, without ntfy notifications |
| `run --force` | Reinstall even if the installed ini already lists this termsrv version |
| `notify [message]` | Send an ntfy notification. Without a message, sends a test |
| `config-show` | Show current configuration |
| `config-set <key> <value>` | Update a setting |
| `uninstall` | Remove scheduled tasks |
| `-h` | Show the command reminder |

`run-watcher.bat` is the script used by Task Scheduler. With no arguments it runs the scheduled check. It also accepts:

```powershell
.\run-watcher.bat -h
.\run-watcher.bat notify
.\run-watcher.bat notify "RDP is back"
```

### Examples

```powershell
# Manual check right now
.\rdpwrap-watcher.bat run

# Send a test ntfy notification
.\run-watcher.bat notify

# Force reinstall even if the version is already present in the installed ini
.\rdpwrap-watcher.bat run --force

# Show config
.\rdpwrap-watcher.bat config-show

# Change daily check time (recreates scheduled tasks)
.\rdpwrap-watcher.bat config-set schedule-time 04:30 --reinstall-tasks

# Change startup delay after Windows boot
.\rdpwrap-watcher.bat config-set startup-delay 10 --reinstall-tasks

# Change source URL
.\rdpwrap-watcher.bat config-set source-url https://raw.githubusercontent.com/sebaxakerhtc/rdpwrap.ini/master/rdpwrap.ini

# Configure ntfy
.\rdpwrap-watcher.bat config-set ntfy-url https://your-ntfy-server/your-topic
.\rdpwrap-watcher.bat config-set ntfy-user your-username
.\rdpwrap-watcher.bat config-set ntfy-password your-password

# Remove scheduled tasks
.\rdpwrap-watcher.bat uninstall
```

### Available `config-set` keys

| CLI key | YAML setting | Description |
|---|---|---|
| `source-url` | `source_url` | Raw URL of the remote ini file |
| `schedule-time` | `schedule_time` | Daily check time (`HH:MM`) |
| `startup-delay` | `startup_delay_minutes` | Minutes after boot before check |
| `reinstall-wait` | `reinstall_wait_seconds` | Pause between uninstall and reinstall |
| `installed-ini` | `installed_ini` | Installed ini path. Empty = auto-detect |
| `manual-dir` | `manual_dir` | Folder for ini files dropped by hand |
| `pr-dir` | `pr_dir` | Folder where tested PR ini files are kept |
| `github-repo` | `github_repo` | Repo searched when Seba has no section |
| `listen-port` | `listen_port` | Port that must accept a connection after an update |
| `listen-timeout` | `listen_timeout_seconds` | How long to wait for that port |
| `ntfy-url` | `ntfy.url` | ntfy topic URL |
| `ntfy-user` | `ntfy.user` | ntfy username |
| `ntfy-password` | `ntfy.password` | ntfy password |

> Add `--reinstall-tasks` after changing schedule time or startup delay to update scheduled tasks.

---

## Configuration (`config.yaml`)

Created automatically on `setup`. See `config.yaml.example` for the full template.

```yaml
source_url: https://raw.githubusercontent.com/sebaxakerhtc/rdpwrap.ini/master/rdpwrap.ini
local_ini: rdpwrap.ini
rdpwinst: RDPWInst.exe
schedule_time: "03:00"
startup_delay_minutes: 5
reinstall_wait_seconds: 5
installed_ini: ""
manual_dir: "manual update"
pr_dir: "pr update"
github_repo: sebaxakerhtc/rdpwrap.ini
listen_port: 3389
listen_timeout_seconds: 15
state_file: state.yaml
ntfy:
  url: https://your-ntfy-server/your-topic
  user: your-username
  password: your-password
task_names:
  startup: RDPWrapWatcher-Startup
  daily: RDPWrapWatcher-Daily
```

You can edit this file manually or via `config-set` / `config-show`.

> **Note**: always use the GitHub **raw** URL (`raw.githubusercontent.com/...`), not the `blob/` URL which returns HTML.

---

## How it works

On each run (manual or scheduled):

```
Read the fixed version of termsrv.dll
        ↓
Both sections in the installed ini? ──→ ntfy (medium) → Done
        ↓ No
Download Seba's latest ini
        ↓
Both sections in Seba's ini? ──→ install, restart, check port 3389
        ↓ No
.ini dropped in "manual update"?
        ↓ Yes, and it contains this version
Install it. Full ini replaces the current file.
A partial ini (only the two sections) is merged into Seba's file.
        ↓
Port 3389 accepts a connection?
   No ──→ restore the previous ini, reinstall, rename the drop "(échec) ..."
   Yes ──→ rename the drop "(traité) ..." → ntfy (high)
        ↓ Nothing to apply
Download rdpwrap.ini from open pull requests that mention this version
        ↓
Same install / port 3389 / rollback check as a manual drop
        ↓
Failed PR kept as "(échec) PR-123.ini" and skipped until the PR head changes
        ↓ First PR that listens stays installed → ntfy (high)
        ↓ None worked
Search open GitHub issues and pull requests
        ↓
ntfy with the links and the PR test results (high). Scheduled runs send this once per version.
```

The dropped file stays in `manual update` either way. The new name is what stops the next run from trying it again. A file that does not contain the current version is left unchanged.

Applying an ini runs `RDPWInst.exe -u -k`, then `-i`, then writes the chosen ini over the installed file (the installer extracts its own bundled ini) and restarts TermService. If port 3389 does not open, the previous ini is put back and RDPWrap is reinstalled again.

---

## ntfy notifications

| Situation | Priority | Meaning |
|---|---|---|
| Current version already in the installed ini | **medium** (3) | Nothing to do |
| Seba, manual, or PR ini applied, port 3389 open | **high** (4) | Action completed |
| Version missing from Seba, links to issues and PRs | **high** (4) | Automatic PR tests failed or none matched; drop an ini in `manual update` |
| Manual or PR ini failed and the previous one was restored | **max** (5) | That drop or PR was bad |
| Error (network, RDPWInst, version unreadable, etc.) | **max** (5) | Manual intervention needed |

A scheduled run (`run --scheduled`, which is what the task launcher uses) sends the "version not supported" ntfy once per termsrv version. `run` by itself sends it every time. Re-run `setup` after updating the program so the scheduled tasks pick up `--scheduled`.

Notifications are skipped if `ntfy.url` is not configured.

---

## Windows scheduled tasks

Check them in **Task Scheduler** (`taskschd.msc`):

| Name | Trigger | Privileges |
|---|---|---|
| `RDPWrapWatcher-Startup` | At startup, +5 min delay | Highest |
| `RDPWrapWatcher-Daily` | Daily at 03:00 | Highest |

Both tasks run `run-watcher.bat`, generated automatically during setup.

To remove them: `.\rdpwrap-watcher.bat uninstall`

Quick check from PowerShell:

```powershell
Get-ScheduledTask -TaskName "RDPWrapWatcher-*" | Format-Table TaskName, State
```

---

## Troubleshooting

### Setup fails on scheduled tasks
→ Re-run PowerShell **as administrator**.

### `RDPWInst.exe not found`
→ Make sure you are in the RDPWrap folder and `RDPWInst.exe` is present.

### No ntfy notification
→ Check that ntfy is configured: `.\rdpwrap-watcher.bat config-show`
→ Verify your ntfy server is reachable from the VM.
→ Test manually: `.\run-watcher.bat notify`
→ A repeated "version not supported" alert is skipped on scheduled runs. `run` without `--scheduled` sends it again.

### Where to put an ini found in a GitHub issue
→ The watcher now tries open pull requests by itself. A manual file is still useful when the ini is only posted in an issue.
→ Save it in the `manual update` folder, next to `rdpwrap.ini`, and run `.\rdpwrap-watcher.bat run`.
→ The file must contain `[your.version]` and `[your.version-SLInit]`.
→ After the attempt the file is still there, renamed `(traité) ...` or `(échec) ...`.
→ Tested pull requests are kept the same way in the `pr update` folder, for example `(échec) PR-729.ini`.

### Force a check without notifications (debug)
```powershell
python -m rdpwrap_watcher run --no-notify
```

### Use a different RDPWrap folder
```powershell
python -m rdpwrap_watcher run --dir "D:\Path\To\RDPWrap"
```

### View scheduled task history
→ Task Scheduler → Task Scheduler Library → right-click the task → **History**.

---

## Project files

| File | Role |
|---|---|
| `rdpwrap-watcher.bat` | Main launcher |
| `rdpwrap_watcher/` | Python watcher code |
| `config.yaml` | Active config (created on setup, gitignored) |
| `config.yaml.example` | Reference template |
| `run-watcher.bat` | Generated script for the scheduler |
| `requirements.txt` | pip dependencies |

---

## Quick reference

```powershell
# First time
pip install -r requirements.txt
.\rdpwrap-watcher.bat setup          # run as admin
.\rdpwrap-watcher.bat config-set ntfy-url https://your-ntfy-server/your-topic
.\rdpwrap-watcher.bat config-set ntfy-user your-username
.\rdpwrap-watcher.bat config-set ntfy-password your-password

# Manual check
.\rdpwrap-watcher.bat run

# Test ntfy, or show the command reminder
.\run-watcher.bat notify
.\run-watcher.bat -h

# View / update config
.\rdpwrap-watcher.bat config-show
.\rdpwrap-watcher.bat config-set schedule-time 03:00 --reinstall-tasks

# Remove everything
.\rdpwrap-watcher.bat uninstall
```
