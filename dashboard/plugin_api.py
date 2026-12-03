"""Backend for the desktop status-bar chip.

The agent half writes a small ``status.json`` next to the plugin whenever the phase or the
effective model changes. This route only reads that file: no credentials, no config writes.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter

router = APIRouter()
_SNAPSHOT = Path(__file__).resolve().parent.parent / "status.json"


@router.get("/status")
async def status() -> dict:
    try:
        payload = json.loads(_SNAPSHOT.read_text(encoding="utf-8-sig"))
        return payload if isinstance(payload, dict) else {"reason": "unknown"}
    except (OSError, ValueError):
        return {"reason": "unknown", "shown": "", "active": "", "phase": "idle"}
