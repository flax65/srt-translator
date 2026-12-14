#!/usr/bin/env python3
"""Memorizza i percorsi SFTP trovati/scansionati in un file JSON."""

import json
import time
from pathlib import Path

PATHS_FILE = Path.home() / ".config" / "biografie_paths.json"


def load_paths():
    try:
        d = json.loads(PATHS_FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            d.setdefault("paths", [])
            d.setdefault("last", {})
            return d
    except Exception:
        pass
    return {"paths": [], "last": {}}


def save_paths(data):
    try:
        PATHS_FILE.parent.mkdir(parents=True, exist_ok=True)
        PATHS_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def remember_path(path, host=None, mode=None, **extra):
    """Aggiunge/aggiorna un percorso nella lista (dedup) e imposta 'last'."""
    d = load_paths()
    entry = {"path": path, "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    if host:
        entry["host"] = host
    if mode:
        entry["mode"] = mode
    entry.update(extra)
    d["paths"] = [p for p in d.get("paths", []) if p.get("path") != path]
    d["paths"].insert(0, entry)
    d["paths"] = d["paths"][:200]
    d["last"] = entry
    save_paths(d)
    return entry


def forget_path(path):
    d = load_paths()
    d["paths"] = [p for p in d.get("paths", []) if p.get("path") != path]
    save_paths(d)
