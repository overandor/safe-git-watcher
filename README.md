# Safe Git Watcher

A macOS/Linux daemon that watches **only** configured directories and safely pushes changes to GitHub.

## Safety layers

1. **Explicit allowlist** — only directories in `watcher.json` are watched.
2. **Ignore patterns** — `.env`, `*.key`, `node_modules`, `.venv`, secrets, etc. are never committed.
3. **Gitignore respect** — existing `.gitignore` rules in watched directories are honored.
4. **Content scanning** — staged files are scanned for secret keywords (AWS keys, GitHub PATs, private keys, etc.). If found, the commit is aborted.
5. **Debounced commits** — changes are batched and committed only after a quiet period (default 60s), preventing spam.
6. **Dry-run mode** — test without pushing anything.

## Quick start

```bash
cd /Users/alep/Downloads/safe_git_watcher
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Generate an example config
python3 watcher.py
```

This creates `watcher.json` in the same folder. Edit it:

```json
{
  "watched_directories": [
    {
      "path": "/Users/alep/Projects/my-app",
      "remote_url": "https://github.com/YOURUSER/my-app.git",
      "branch": "auto-backup",
      "in_place": true,
      "ignore": []
    }
  ],
  "debounce_seconds": 60,
  "max_batch_minutes": 5,
  "dry_run": false,
  "log_file": "watcher.log"
}
```

Set `dry_run: true` first to test. Then run:

```bash
python3 watcher.py
```

## Authentication

The script uses the `git` CLI. Make sure your GitHub credentials are cached (HTTPS) or use SSH:

```bash
# Cache HTTPS credentials in macOS keychain
git config --global credential.helper osxkeychain
```

Or configure SSH keys and use an `ssh://` remote URL.

## Run 24/7

Use `launchd` (macOS) or `systemd` (Linux).

### macOS launchd example

Create `~/Library/LaunchAgents/com.user.safegitwatcher.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.user.safegitwatcher</string>
    <key>ProgramArguments</key>
    <array>
        <string>/Users/alep/Downloads/safe_git_watcher/.venv/bin/python3</string>
        <string>/Users/alep/Downloads/safe_git_watcher/watcher.py</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/Users/alep/Downloads/safe_git_watcher/watcher.log</string>
    <key>StandardErrorPath</key>
    <string>/Users/alep/Downloads/safe_git_watcher/watcher.log</string>
</dict>
</plist>
```

Load it:

```bash
launchctl load ~/Library/LaunchAgents/com.user.safegitwatcher.plist
```

## What it does NOT do

- It does **not** watch your entire machine.
- It does **not** auto-create GitHub repos.
- It does **not** commit files that match secret patterns.
- It does **not** bypass `.gitignore`.
