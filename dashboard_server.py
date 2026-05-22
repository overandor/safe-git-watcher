#!/usr/bin/env python3
"""
Membra Operations Dashboard Server
Serves a web UI + REST API to oversee agent file operations and the Membra ledger.
"""

import json
import os
import subprocess
from datetime import datetime, timezone
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ledger import MembraLedger

# ---------------------------------------------------------------------------
# Config / paths (mirror watcher.py)
# ---------------------------------------------------------------------------
WATCHER_DIR = Path(__file__).parent.resolve()
CONFIG_PATH = WATCHER_DIR / "watcher.json"
LEDGER_PATH = WATCHER_DIR / "membra_ledger.jsonl"
EVENTS_PATH = WATCHER_DIR / "membra_events.jsonl"
LOG_PATH = WATCHER_DIR / "watcher.log"
STATIC_DIR = WATCHER_DIR / "static"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_config():
    if not CONFIG_PATH.exists():
        return {"watched_directories": []}
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def git_log(repo_path: str, n: int = 20):
    try:
        proc = subprocess.run(
            ["git", "log", f"-{n}", "--pretty=format:%H|%ci|%s"],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return []
        commits = []
        for line in proc.stdout.strip().splitlines():
            parts = line.split("|", 2)
            if len(parts) == 3:
                commits.append({
                    "hash": parts[0][:12],
                    "full_hash": parts[0],
                    "timestamp": parts[1],
                    "message": parts[2],
                })
        return commits
    except Exception:
        return []


def git_status(repo_path: str):
    try:
        proc = subprocess.run(
            ["git", "status", "--short"],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False,
        )
        changes = 0
        for line in proc.stdout.strip().splitlines():
            if line.strip():
                changes += 1
        proc2 = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False,
        )
        branch = proc2.stdout.strip() if proc2.returncode == 0 else "unknown"
        return {"branch": branch, "uncommitted_changes": changes}
    except Exception:
        return {"branch": "unknown", "uncommitted_changes": 0}


def recent_events(limit: int = 100):
    events = []
    if not EVENTS_PATH.exists():
        return events
    with open(EVENTS_PATH, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                events.append(json.loads(line))
    return events[-limit:]


def tail_log(n: int = 50):
    lines = []
    if not LOG_PATH.exists():
        return lines
    with open(LOG_PATH, "r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            lines.append(line.rstrip("\n"))
    return lines[-n:]


# ---------------------------------------------------------------------------
# API routes
# ---------------------------------------------------------------------------

ledger = MembraLedger(LEDGER_PATH)


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _json_response(self, data, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode("utf-8"))

    def _serve_file(self, path: Path, content_type: str):
        if not path.exists():
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        with open(path, "rb") as fh:
            self.wfile.write(fh.read())

    def do_GET(self):
        parsed = urlparse(self.path)
        route = parsed.path
        params = parse_qs(parsed.query)

        if route == "/" or route == "/index.html":
            self._serve_file(STATIC_DIR / "index.html", "text/html")
            return

        if route.startswith("/static/"):
            rel = Path(route.lstrip("/"))
            # Security: stay inside STATIC_DIR
            target = (WATCHER_DIR / rel).resolve()
            if not str(target).startswith(str(STATIC_DIR.resolve())):
                self.send_error(403)
                return
            ext = target.suffix
            ctype = {
                ".js": "application/javascript",
                ".css": "text/css",
                ".png": "image/png",
                ".svg": "image/svg+xml",
            }.get(ext, "text/plain")
            self._serve_file(target, ctype)
            return

        if route == "/api/status":
            cfg = load_config()
            dirs = cfg.get("watched_directories", [])
            dir_stats = []
            for d in dirs:
                p = Path(d["path"]).expanduser().resolve()
                st = git_status(str(p)) if p.exists() else {"branch": "missing", "uncommitted_changes": 0}
                st["path"] = str(p)
                st["remote_url"] = d.get("remote_url", "")
                dir_stats.append(st)
            self._json_response({
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "watched_directories": dir_stats,
                "ledger": ledger.stats(),
                "recent_log_lines": tail_log(20),
            })
            return

        if route == "/api/ledger":
            limit = int(params.get("limit", ["100"])[0])
            offset = int(params.get("offset", ["0"])[0])
            self._json_response({
                "blocks": ledger.get_chain(limit=limit, offset=offset),
                "stats": ledger.stats(),
            })
            return

        if route == "/api/events":
            limit = int(params.get("limit", ["100"])[0])
            self._json_response({"events": recent_events(limit)})
            return

        if route == "/api/commits":
            repo = params.get("dir", [""])[0]
            n = int(params.get("n", ["20"])[0])
            if not repo or not Path(repo).exists():
                self._json_response({"commits": []})
                return
            self._json_response({"commits": git_log(repo, n)})
            return

        if route == "/api/log":
            n = int(params.get("n", ["100"])[0])
            self._json_response({"lines": tail_log(n)})
            return

        self.send_error(404)


def run_server(port: int = 8765):
    server = HTTPServer(("0.0.0.0", port), DashboardHandler)
    print(f"Membra Dashboard at http://localhost:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down dashboard.")
        server.shutdown()


if __name__ == "__main__":
    import sys
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    run_server(port)
