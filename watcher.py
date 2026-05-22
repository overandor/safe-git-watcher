#!/usr/bin/env python3
"""
Safe Git Watcher
Watches configured directories and pushes changes to GitHub.

Safety features:
  - Explicit allowlist only (no blanket scanning)
  - Blocks known secret/credential file patterns
  - Respects .gitignore in watched directories
  - Scans commit contents for high-risk secret keywords
  - Debounced commits (batches rapid changes)
  - Dry-run mode for testing
"""

import fnmatch
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from threading import Lock, Timer
from typing import Dict, List, Optional, Set

from ledger import MembraLedger

try:
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer
except ImportError as exc:  # pragma: no cover
    raise SystemExit("Missing dependency: pip install watchdog") from exc

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

DEFAULT_IGNORE_PATTERNS: List[str] = [
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "*.pyc",
    "*.pyo",
    ".env",
    ".env.*",
    "*.key",
    "*.pem",
    "*.pfx",
    "*.p12",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "*.keystore",
    "*.jks",
    ".DS_Store",
    "Thumbs.db",
    "*.swp",
    "*.swo",
    "*~",
    ".idea",
    ".vscode",
    ".gradle",
    "build/",
    "dist/",
    ".next",
    ".nuxt",
    "coverage/",
    "*.log",
    "*.tmp",
    "*.temp",
    "*.pid",
    "*.sock",
    ".npm",
    ".yarn",
    ".pnpm-store",
]

LEDGER_PATH = Path(__file__).with_name("membra_ledger.jsonl")
EVENTS_PATH = Path(__file__).with_name("membra_events.jsonl")

SECRET_KEYWORD_PATTERNS: List[str] = [
    r"api[_\-]?key\s*[=:]\s*['\"\w]+",
    r"private[_\-]?key\s*[=:]\s*['\"\w]+",
    r"secret\s*[=:]\s*['\"\w]+",
    r"password\s*[=:]\s*['\"\w]+",
    r"token\s*[=:]\s*['\"\w]+",
    r"credentials\s*[=:]\s*['\"\w]+",
    r"-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
    r"AKIA[0-9A-Z]{16}",  # AWS key id shape
    r"ghp_[A-Za-z0-9_]{36}",  # GitHub PAT shape
    r"glpat-[A-Za-z0-9_\-]{20,}",  # GitLab PAT shape
]

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

@dataclass
class WatchedDir:
    path: str
    remote_url: str = ""
    branch: str = "main"
    in_place: bool = True  # True = git repo already exists (or init inside)
    ignore: List[str] = field(default_factory=list)


@dataclass
class Config:
    watched_directories: List[WatchedDir] = field(default_factory=list)
    global_ignore: List[str] = field(default_factory=lambda: DEFAULT_IGNORE_PATTERNS.copy())
    secret_patterns: List[str] = field(default_factory=lambda: SECRET_KEYWORD_PATTERNS.copy())
    debounce_seconds: float = 60.0
    max_batch_minutes: float = 5.0
    dry_run: bool = False
    log_file: str = "watcher.log"

    @classmethod
    def from_json(cls, p: Path) -> "Config":
        with open(p, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        watched = [WatchedDir(**d) for d in raw.get("watched_directories", [])]
        return cls(
            watched_directories=watched,
            global_ignore=raw.get("global_ignore", DEFAULT_IGNORE_PATTERNS.copy()),
            secret_patterns=raw.get("secret_patterns", SECRET_KEYWORD_PATTERNS.copy()),
            debounce_seconds=raw.get("debounce_seconds", 60.0),
            max_batch_minutes=raw.get("max_batch_minutes", 5.0),
            dry_run=raw.get("dry_run", False),
            log_file=raw.get("log_file", "watcher.log"),
        )

    def to_json(self, p: Path) -> None:
        d = asdict(self)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=2)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def setup_logging(log_file: str) -> logging.Logger:
    logger = logging.getLogger("safe_git_watcher")
    logger.setLevel(logging.INFO)
    if logger.hasHandlers():
        logger.handlers.clear()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    fh = logging.FileHandler(log_file)
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    logger.addHandler(ch)
    return logger


def git_ok(*args, cwd: str, check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["git", *args]
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=check)


def is_ignored(rel_path: str, patterns: List[str]) -> bool:
    parts = Path(rel_path).parts
    for pat in patterns:
        for part in parts:
            if fnmatch.fnmatch(part, pat):
                return True
        if fnmatch.fnmatch(rel_path, pat):
            return True
        if fnmatch.fnmatch(Path(rel_path).name, pat):
            return True
    return False


def read_gitignore_patterns(root: Path) -> List[str]:
    patterns = []
    gi = root / ".gitignore"
    if gi.exists():
        for line in gi.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                patterns.append(line)
    return patterns


def scan_for_secrets(file_path: Path, compiled_patterns: List[re.Pattern]) -> List[str]:
    hits = []
    try:
        text = file_path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return hits
    for pat in compiled_patterns:
        for m in pat.finditer(text):
            snippet = m.group(0)[:60]
            hits.append(f"{file_path.name}: {snippet}...")
    return hits


def write_membra_event(data: dict) -> None:
    with open(EVENTS_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(data, separators=(",", ":")) + "\n")


class SecretScanner:
    def __init__(self, patterns: List[str]):
        self.compiled = [re.compile(p, re.IGNORECASE) for p in patterns]

    def check_staged(self, repo_path: str) -> List[str]:
        hits = []
        proc = git_ok("diff", "--cached", "--name-only", cwd=repo_path, check=False)
        if proc.returncode != 0:
            return hits
        for rel in proc.stdout.strip().splitlines():
            if not rel:
                continue
            fp = Path(repo_path) / rel
            hits.extend(scan_for_secrets(fp, self.compiled))
        return hits


# ---------------------------------------------------------------------------
# Watcher core
# ---------------------------------------------------------------------------

class DebouncedBatch:
    def __init__(self, cfg: Config, wd: WatchedDir, logger: logging.Logger, scanner: SecretScanner, ledger: Optional[MembraLedger] = None):
        self.cfg = cfg
        self.wd = wd
        self.logger = logger
        self.scanner = scanner
        self.ledger = ledger
        self.lock = Lock()
        self.timer: Optional[Timer] = None
        self.pending: Set[str] = set()
        self.first_event_time: Optional[float] = None
        self.last_flush: float = 0.0

    def _repo_path(self) -> str:
        return self.wd.path

    def _ensure_git_repo(self) -> bool:
        repo = self._repo_path()
        git_dir = Path(repo) / ".git"
        if not git_dir.exists():
            self.logger.info("Initializing git repo at %s", repo)
            git_ok("init", cwd=repo)
            git_ok("config", "user.email", "watcher@localhost", cwd=repo)
            git_ok("config", "user.name", "SafeGitWatcher", cwd=repo)
            if self.wd.remote_url:
                git_ok("remote", "add", "origin", self.wd.remote_url, cwd=repo, check=False)
        return True

    def _stage_changes(self) -> bool:
        repo = self._repo_path()
        # Stage all changes
        git_ok("add", "-A", cwd=repo)
        # Check if anything is staged
        proc = git_ok("diff", "--cached", "--quiet", cwd=repo, check=False)
        return proc.returncode != 0  # 1 means there are staged changes

    def _commit_and_push(self) -> Optional[str]:
        repo = self._repo_path()
        if not self._ensure_git_repo():
            return None

        has_staged = self._stage_changes()
        if not has_staged:
            self.logger.info("No changes to commit for %s", repo)
            return None

        # Safety: scan staged files for secrets
        hits = self.scanner.check_staged(repo)
        if hits:
            self.logger.error("SECRET DETECTED in staged files for %s — aborting commit", repo)
            for h in hits:
                self.logger.error("  %s", h)
            # Unstage to avoid leaving sensitive data staged
            git_ok("reset", "HEAD", cwd=repo)
            return None

        ts = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
        msg = f"auto-backup: {ts}"

        if self.cfg.dry_run:
            self.logger.info("[DRY RUN] Would commit in %s with message: %s", repo, msg)
            git_ok("reset", "HEAD", cwd=repo)
            # Still record a dry-run event to the ledger for visibility
            if self.ledger:
                self.ledger.append({
                    "type": "dry_run",
                    "directory": repo,
                    "message": msg,
                    "files": [],
                })
            return None

        self.logger.info("Committing changes in %s", repo)
        git_ok("commit", "-m", msg, cwd=repo)

        # Capture commit hash
        proc = git_ok("rev-parse", "HEAD", cwd=repo, check=False)
        commit_hash = proc.stdout.strip() if proc.returncode == 0 else None

        if self.wd.remote_url:
            branch = self.wd.branch
            self.logger.info("Pushing %s to origin/%s", repo, branch)
            push = git_ok("push", "origin", branch, cwd=repo, check=False)
            if push.returncode != 0:
                # Try to set upstream if branch doesn't exist remotely
                git_ok("push", "-u", "origin", branch, cwd=repo, check=False)
        else:
            self.logger.info("No remote_url configured for %s — commit kept local", repo)

        return commit_hash

    def notify(self, rel_path: str) -> None:
        with self.lock:
            self.pending.add(rel_path)
            now = time.time()
            if self.first_event_time is None:
                self.first_event_time = now

            # Cancel existing timer
            if self.timer:
                self.timer.cancel()

            # Decide whether to flush now based on max_batch_minutes
            elapsed_since_first = now - self.first_event_time
            max_batch_sec = self.cfg.max_batch_minutes * 60
            if elapsed_since_first >= max_batch_sec:
                self._flush()
                return

            # Otherwise schedule flush after debounce
            self.timer = Timer(self.cfg.debounce_seconds, self._flush)
            self.timer.daemon = True
            self.timer.start()

    def _flush(self) -> None:
        with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            self.first_event_time = None
            files = list(self.pending)
            self.pending.clear()

        if not files:
            return

        self.logger.info("Flushing batch for %s (%d file events)", self.wd.path, len(files))
        commit_hash = None
        try:
            commit_hash = self._commit_and_push()
        except subprocess.CalledProcessError as exc:
            self.logger.error("Git operation failed for %s: %s", self.wd.path, exc.stderr or exc.stdout or str(exc))
        except Exception as exc:
            self.logger.error("Unexpected error for %s: %s", self.wd.path, exc)

        # Record on Membra network ledger
        event_data = {
            "type": "commit" if commit_hash else ("dry_run" if self.cfg.dry_run else "error"),
            "directory": self.wd.path,
            "files": files,
            "commit_hash": commit_hash,
            "message": f"batch flush: {len(files)} files",
        }
        write_membra_event(event_data)
        if self.ledger:
            self.ledger.append(event_data)


class SafeEventHandler(FileSystemEventHandler):
    def __init__(self, cfg: Config, wd: WatchedDir, logger: logging.Logger, scanner: SecretScanner, ledger: Optional[MembraLedger] = None):
        self.cfg = cfg
        self.wd = wd
        self.logger = logger
        self.batch = DebouncedBatch(cfg, wd, logger, scanner, ledger)
        self.ignore_patterns = set(cfg.global_ignore) | set(wd.ignore)
        self.gitignore_patterns = read_gitignore_patterns(Path(wd.path))
        self.all_ignores = list(self.ignore_patterns) + self.gitignore_patterns

    def _should_handle(self, src_path: str) -> bool:
        rel = os.path.relpath(src_path, self.wd.path)
        if is_ignored(rel, self.all_ignores):
            return False
        # Skip hidden files by default unless explicitly allowed
        if any(part.startswith(".") for part in Path(rel).parts[:-1]):
            return False
        if Path(rel).name.startswith(".") and not rel.startswith(".git"):
            return False
        return True

    def on_any_event(self, event):
        src = getattr(event, "src_path", "")
        if not src:
            return
        if self._should_handle(src):
            rel = os.path.relpath(src, self.wd.path)
            self.batch.notify(rel)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

CONFIG_PATH = Path(__file__).with_suffix(".json")


def generate_config(path: Path) -> None:
    example = Config(
        watched_directories=[
            WatchedDir(
                path=str(Path.home() / "Projects" / "my-app"),
                remote_url="https://github.com/YOURUSER/my-app.git",
                branch="auto-backup",
            ),
            WatchedDir(
                path=str(Path.home() / "Documents" / "notes"),
                remote_url="https://github.com/YOURUSER/notes-backup.git",
                branch="main",
            ),
        ],
        dry_run=True,
    )
    example.to_json(path)
    print(f"Created example config: {path}")
    print("Edit it, set your directories / remotes, and run again.")


def main() -> int:
    if not CONFIG_PATH.exists():
        generate_config(CONFIG_PATH)
        return 0

    cfg = Config.from_json(CONFIG_PATH)
    logger = setup_logging(cfg.log_file)
    logger.info("Safe Git Watcher starting (dry_run=%s)", cfg.dry_run)

    if not cfg.watched_directories:
        logger.error("No watched_directories configured in %s", CONFIG_PATH)
        return 1

    scanner = SecretScanner(cfg.secret_patterns)
    ledger = MembraLedger(LEDGER_PATH)
    observers: List[Observer] = []

    for wd in cfg.watched_directories:
        p = Path(wd.path).expanduser().resolve()
        if not p.exists():
            logger.error("Watched path does not exist: %s", p)
            continue
        wd.path = str(p)
        handler = SafeEventHandler(cfg, wd, logger, scanner, ledger)
        obs = Observer()
        obs.schedule(handler, str(p), recursive=True)
        obs.start()
        observers.append(obs)
        logger.info("Watching %s -> %s", p, wd.remote_url or "(local only)")

    if not observers:
        logger.error("No valid observers started")
        return 1

    logger.info("Running. Press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        for obs in observers:
            obs.stop()
        for obs in observers:
            obs.join()
        logger.info("Stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
