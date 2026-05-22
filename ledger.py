#!/usr/bin/env python3
"""
Membra Ledger
Append-only hash-chained JSONL ledger for recording agent operations.
Each entry (block) references the previous hash, forming an immutable chain.
"""

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


class MembraLedger:
    def __init__(self, path: Optional[Path] = None):
        if path is None:
            path = Path(__file__).with_name("membra_ledger.jsonl")
        self.path = path
        self._lock = threading.Lock()
        self._ensure_exists()

    def _ensure_exists(self) -> None:
        if not self.path.exists():
            self.path.write_text("", encoding="utf-8")

    def _compute_hash(self, block: Dict[str, Any]) -> str:
        payload = json.dumps(block, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _last_block(self) -> Optional[Dict[str, Any]]:
        if not self.path.exists() or self.path.stat().st_size == 0:
            return None
        with open(self.path, "r", encoding="utf-8") as fh:
            last = None
            for line in fh:
                line = line.strip()
                if line:
                    last = json.loads(line)
            return last

    def append(self, data: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            last = self._last_block()
            index = (last["index"] + 1) if last else 0
            previous_hash = last["hash"] if last else "0" * 64
            block = {
                "index": index,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "previous_hash": previous_hash,
                "data": data,
            }
            block["hash"] = self._compute_hash(block)
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(block, separators=(",", ":")) + "\n")
            return block

    def get_chain(self, limit: Optional[int] = None, offset: int = 0) -> List[Dict[str, Any]]:
        blocks: List[Dict[str, Any]] = []
        if not self.path.exists():
            return blocks
        with open(self.path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    blocks.append(json.loads(line))
        if offset:
            blocks = blocks[offset:]
        if limit is not None:
            blocks = blocks[-limit:] if limit > 0 else blocks
        return blocks

    def get_latest(self) -> Optional[Dict[str, Any]]:
        return self._last_block()

    def stats(self) -> Dict[str, Any]:
        last = self._last_block()
        return {
            "block_height": last["index"] + 1 if last else 0,
            "latest_hash": last["hash"] if last else None,
            "latest_timestamp": last["timestamp"] if last else None,
            "ledger_file": str(self.path),
            "ledger_bytes": self.path.stat().st_size if self.path.exists() else 0,
        }

    def validate(self) -> bool:
        with self._lock:
            if not self.path.exists():
                return True
            previous_hash = "0" * 64
            with open(self.path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    block = json.loads(line)
                    stored_hash = block.pop("hash")
                    computed = self._compute_hash(block)
                    if computed != stored_hash:
                        return False
                    if block["previous_hash"] != previous_hash:
                        return False
                    previous_hash = stored_hash
            return True
