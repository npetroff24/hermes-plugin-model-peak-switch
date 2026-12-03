"""Backend for the desktop status-bar chip.

The agent half writes a small ``status.json`` in the plugin-data root whenever the phase or the
effective model changes. This route only reads that file: no credentials, no config writes.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter

router = APIRouter()


def _snapshot_path() -> Path:
    """Per-plugin data root; fall back to the old in-tree path for pre-3.0.3 snapshots."""
    try:
        from plugins.plugin_storage import plugin_data_dir
        return plugin_data_dir("model-peak-switch") / "status.json"
    except Exception:
        return Path(__file__).resolve().parent.parent / "status.json"


@router.get("/status")
async def status() -> dict:
    try:
        payload = json.loads(_snapshot_path().read_text(encoding="utf-8-sig"))
        return payload if isinstance(payload, dict) else {"reason": "unknown"}
    except (OSError, ValueError):
        return {"reason": "unknown", "shown": "", "active": "", "phase": "idle"}
