"""Atomic, power-off-safe JSON records (protocol section 9)."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def write_atomic(path: Path, data: dict[str, Any]) -> None:
    """temp file + fsync + rename + directory fsync: the record is either complete or absent."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    dfd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def read(path: Path) -> dict[str, Any] | None:
    """A complete record, or None if absent or unreadable (an unreadable record is redone)."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def slug(task_id: str) -> str:
    return task_id.replace("/", "-").lower()


def gen_path(run: Path, rnd: int, task_id: str, kind: str) -> Path:
    return run / "gen" / f"r{rnd}" / slug(task_id) / f"{kind}.json"


def score_path(run: Path, rnd: int, task_id: str, job: str) -> Path:
    return run / "score" / f"r{rnd}" / slug(task_id) / f"{job}.json"
